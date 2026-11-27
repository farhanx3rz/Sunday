"""Explicit timezone resolution and DST-safe recurrence calculation (Phase 10)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import os
import re
from typing import List, Optional, Set
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sunday.automation.models import ScheduleKind


# Common Windows TZID -> IANA fallback mapping so Windows host timezones resolve explicitly
_WINDOWS_TZ_MAP = {
    "india standard time": "Asia/Kolkata",
    "eastern standard time": "America/New_York",
    "eastern daylight time": "America/New_York",
    "central standard time": "America/Chicago",
    "mountain standard time": "America/Denver",
    "pacific standard time": "America/Los_Angeles",
    "gmt standard time": "Europe/London",
    "w. europe standard time": "Europe/Berlin",
    "central europe standard time": "Europe/Budapest",
    "tokyo standard time": "Asia/Tokyo",
    "utc": "UTC",
}


def resolve_system_timezone() -> str:
    """Resolve the explicit system/configured IANA timezone name (never blindly assuming UTC)."""
    env_tz = (os.environ.get("SUNDAY_TIMEZONE") or os.environ.get("TZ") or "").strip()
    if env_tz:
        return validate_timezone(env_tz)

    local_tz = datetime.now().astimezone().tzinfo
    key = getattr(local_tz, "key", None)
    if key:
        try:
            ZoneInfo(key)
            return key
        except ZoneInfoNotFoundError:
            pass

    tz_name = (datetime.now().astimezone().tzname() or "").strip()
    mapped = _WINDOWS_TZ_MAP.get(tz_name.lower())
    if mapped:
        return validate_timezone(mapped)
    try:
        if tz_name:
            ZoneInfo(tz_name)
            return tz_name
    except ZoneInfoNotFoundError:
        pass

    offset = datetime.now().astimezone().utcoffset()
    if offset is not None:
        total_mins = int(offset.total_seconds() // 60)
        if total_mins == 0:
            return "UTC"
        # Etc/GMT sign convention is inverted; validate whole-hour Etc/GMT or explicit offset label
        if total_mins % 60 == 0:
            hours = total_mins // 60
            etc = f"Etc/GMT{'-' if hours > 0 else '+'}{abs(hours)}"
            try:
                ZoneInfo(etc)
                return etc
            except ZoneInfoNotFoundError:
                pass
        sign = "+" if total_mins >= 0 else "-"
        abs_m = abs(total_mins)
        return f"UTC{sign}{abs_m // 60:02d}:{abs_m % 60:02d}"
    return "UTC"


def _parse_tz(tz_name: str):
    clean = (tz_name or "").strip()
    if not clean:
        raise ValueError("Timezone must be specified explicitly")
    m = re.fullmatch(r"UTC([+-])(\d{2}):(\d{2})", clean, flags=re.IGNORECASE)
    if m:
        sign = 1 if m.group(1) == "+" else -1
        delta = timedelta(hours=int(m.group(2)), minutes=int(m.group(3))) * sign
        return timezone(delta)
    try:
        return ZoneInfo(clean)
    except ZoneInfoNotFoundError as exc:
        raise ValueError(f"Unknown IANA timezone '{tz_name}'") from exc


def validate_timezone(tz_name: Optional[str]) -> str:
    """Validate and normalize an explicit timezone identifier."""
    target = (tz_name or "").strip() or resolve_system_timezone()
    _parse_tz(target)
    return target


def _parse_cron_field(expr: str, min_val: int, max_val: int, *, allow_seven_as_zero: bool = False) -> Set[int]:
    out: Set[int] = set()
    for part in expr.split(","):
        part = part.strip()
        if not part:
            raise ValueError(f"Empty cron token in '{expr}'")
        step = 1
        if "/" in part:
            base, step_s = part.split("/", 1)
            step = int(step_s)
            if step <= 0:
                raise ValueError(f"Invalid cron step '{part}'")
        else:
            base = part

        if base == "*":
            start, end = min_val, max_val
        elif "-" in base:
            s_str, e_str = base.split("-", 1)
            start, end = int(s_str), int(e_str)
        else:
            start = end = int(base)

        for val in range(start, end + 1, step):
            norm = 0 if (allow_seven_as_zero and val == 7) else val
            if norm < min_val or norm > max_val:
                raise ValueError(f"Cron value {val} out of bounds [{min_val}, {max_val}]")
            out.add(norm)
    if not out:
        raise ValueError(f"Cron field '{expr}' produced no values")
    return out


def _is_nonexistent_local_wall_time(local_dt: datetime, tz) -> bool:
    """Return True if naive wall time falls inside a DST spring-forward gap."""
    if not isinstance(tz, ZoneInfo):
        return False
    aware = local_dt.replace(tzinfo=tz, fold=0)
    roundtrip = aware.astimezone(timezone.utc).astimezone(tz)
    return (
        roundtrip.year != local_dt.year
        or roundtrip.month != local_dt.month
        or roundtrip.day != local_dt.day
        or roundtrip.hour != local_dt.hour
        or roundtrip.minute != local_dt.minute
    )


def _cron_weekday(dt: datetime) -> int:
    # Python Monday=0..Sunday=6 -> Cron Sunday=0, Monday=1..Saturday=6
    return (dt.weekday() + 1) % 7


def next_cron_occurrence(cron_expr: str, tz_name: str, after_utc: datetime) -> datetime:
    """Compute next UTC naive datetime matching 5-field cron expression in explicit timezone."""
    fields = cron_expr.strip().split()
    if len(fields) != 5:
        raise ValueError(f"Cron expression must have 5 fields, got '{cron_expr}'")
    minutes = _parse_cron_field(fields[0], 0, 59)
    hours = _parse_cron_field(fields[1], 0, 23)
    doms = _parse_cron_field(fields[2], 1, 31)
    months = _parse_cron_field(fields[3], 1, 12)
    dows = _parse_cron_field(fields[4], 0, 6, allow_seven_as_zero=True)
    dom_wild = fields[2].strip() == "*"
    dow_wild = fields[4].strip() == "*"

    tz = _parse_tz(tz_name)
    base_utc = after_utc.replace(tzinfo=timezone.utc) if after_utc.tzinfo is None else after_utc.astimezone(timezone.utc)
    local_cursor = base_utc.astimezone(tz).replace(second=0, microsecond=0) + timedelta(minutes=1)
    # Work with naive wall clock components to step predictably across DST transitions
    wall = local_cursor.replace(tzinfo=None)

    for _ in range(366 * 24 * 60):
        if wall.month not in months:
            # Advance to 1st of next month
            if wall.month == 12:
                wall = wall.replace(year=wall.year + 1, month=1, day=1, hour=0, minute=0)
            else:
                wall = wall.replace(month=wall.month + 1, day=1, hour=0, minute=0)
            continue

        dom_match = wall.day in doms
        dow_match = _cron_weekday(wall) in dows
        day_ok = (dom_match and dow_match) if (dom_wild or dow_wild) else (dom_match or dow_match)
        if not day_ok:
            wall = (wall + timedelta(days=1)).replace(hour=0, minute=0)
            continue

        if wall.hour not in hours:
            wall = (wall + timedelta(hours=1)).replace(minute=0)
            continue

        if wall.minute not in minutes:
            wall = wall + timedelta(minutes=1)
            continue

        if _is_nonexistent_local_wall_time(wall, tz):
            wall = wall + timedelta(minutes=1)
            continue

        aware = wall.replace(tzinfo=tz, fold=0)
        candidate_utc = aware.astimezone(timezone.utc)
        if candidate_utc > base_utc:
            return candidate_utc.replace(tzinfo=None)
        wall = wall + timedelta(minutes=1)

    raise ValueError(f"Could not find next occurrence within 1 year for cron '{cron_expr}'")


def _parse_iso_in_tz(iso_str: str, tz_name: str) -> datetime:
    raw = iso_str.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    dt = datetime.fromisoformat(raw)
    if dt.tzinfo is None:
        tz = _parse_tz(tz_name)
        dt = dt.replace(tzinfo=tz, fold=0)
    return dt.astimezone(timezone.utc).replace(tzinfo=None)


def compute_next_run(
    *,
    kind: ScheduleKind,
    schedule_rule: str,
    recurrence_rule: Optional[str],
    tz_name: str,
    after_utc: datetime,
    is_initial: bool = False,
) -> Optional[datetime]:
    """Calculate the next UTC-naive scheduled instant respecting explicit timezone & DST."""
    validate_timezone(tz_name)
    if kind in {ScheduleKind.EVENT, ScheduleKind.DEPENDENT}:
        return None

    if kind in {ScheduleKind.ONCE, ScheduleKind.REMINDER}:
        if not is_initial:
            return None
        rule = (schedule_rule or recurrence_rule or "").strip()
        if not rule:
            raise ValueError(f"{kind.value} schedule requires an ISO timestamp in schedule_rule")
        if rule.lower().startswith("at:"):
            rule = rule[3:].strip()
        return _parse_iso_in_tz(rule, tz_name)

    # Recurring
    rule = (recurrence_rule or schedule_rule or "").strip()
    if not rule:
        raise ValueError("Recurring schedule requires recurrence_rule or schedule_rule")

    lower = rule.lower()
    if lower.startswith("interval:"):
        secs = int(rule.split(":", 1)[1].strip())
        if secs < 5:
            raise ValueError("Recurring interval must be at least 5 seconds")
        base = after_utc.replace(tzinfo=None)
        return base + timedelta(seconds=secs)

    if lower.startswith("daily:"):
        hhmm = rule.split(":", 1)[1].strip()
        parts = hhmm.split(":")
        if len(parts) != 2:
            raise ValueError(f"Invalid daily rule '{rule}', expected daily:HH:MM")
        hr, mn = int(parts[0]), int(parts[1])
        return next_cron_occurrence(f"{mn} {hr} * * *", tz_name, after_utc)

    cron_expr = rule[5:].strip() if lower.startswith("cron:") else rule
    return next_cron_occurrence(cron_expr, tz_name, after_utc)
