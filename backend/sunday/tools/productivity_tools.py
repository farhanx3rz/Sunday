"""Interactive user checkpoint (system.ask_user), Email (IMAP/SMTP), and Calendar tools."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import email as py_email
from email.header import decode_header
import imaplib
import json
import logging
import os
from pathlib import Path
import re
import smtplib
from email.message import EmailMessage
from typing import Any, Dict, List, Optional
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

from sunday.files.parsers import scan_untrusted_document_text
from sunday.tools.contracts import (
    ExecutionLocation,
    IdempotencyBehavior,
    OfflineBehavior,
    SideEffectClass,
    ToolContext,
    ToolContract,
    ToolError,
)
from sunday.tools.registry import ToolRegistry

logger = logging.getLogger("sunday.tools.productivity")


# ---------------------------------------------------------------------------
# 1. Interactive Checkpoint Tool: system.ask_user
# ---------------------------------------------------------------------------

class AskUserInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str = Field(..., min_length=1, max_length=2000)
    options: List[str] = Field(default_factory=list, max_length=12)
    items: List[Dict[str, Any]] = Field(default_factory=list, max_length=50)
    context_summary: str = Field(default="", max_length=2000)


class AskUserOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    awaiting_user_input: bool = True
    question: str
    options: List[str] = Field(default_factory=list)
    items: List[Dict[str, Any]] = Field(default_factory=list)
    context_summary: str = ""


async def _handle_ask_user(args: AskUserInput, _ctx: ToolContext) -> AskUserOutput:
    return AskUserOutput(
        awaiting_user_input=True,
        question=args.question.strip(),
        options=[str(o).strip() for o in args.options if str(o).strip()],
        items=list(args.items),
        context_summary=args.context_summary.strip(),
    )


# ---------------------------------------------------------------------------
# 2. Email Tools (IMAP/SMTP with untrusted content quarantine)
# ---------------------------------------------------------------------------

class EmailListUnreadInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    days: int = Field(default=3, ge=1, le=60)
    limit: int = Field(default=20, ge=1, le=50)
    folder: str = Field(default="INBOX", min_length=1, max_length=64)


class EmailMessageSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")
    uid: str
    sender: str
    subject: str
    date: str
    snippet: str
    quarantined_body: str
    links: List[str] = Field(default_factory=list)
    tainted: bool = True
    advisory_warnings: List[str] = Field(default_factory=list)


class EmailListOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    folder: str
    messages: List[EmailMessageSummary] = Field(default_factory=list)
    total: int = 0
    tainted: bool = True


class EmailListNewslettersInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    days: int = Field(default=30, ge=1, le=180)
    limit: int = Field(default=25, ge=1, le=50)


class EmailCreateDraftInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    to: str = Field(..., min_length=3, max_length=320)
    subject: str = Field(..., min_length=1, max_length=500)
    body: str = Field(..., min_length=1, max_length=16000)


class EmailDraftOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    draft_id: str
    to: str
    subject: str
    saved_to_drafts: bool = True


class EmailSendInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    to: str = Field(..., min_length=3, max_length=320)
    subject: str = Field(..., min_length=1, max_length=500)
    body: str = Field(..., min_length=1, max_length=16000)


class EmailSendOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sent: bool
    to: str
    subject: str


class EmailUnsubscribeInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sender: str = Field(..., min_length=3, max_length=320)
    unsubscribe_target: str = Field(..., min_length=4, max_length=1024)


class EmailUnsubscribeOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sender: str
    unsubscribed: bool
    method: str


def _get_imap_config() -> tuple[str, int, str, str]:
    host = (os.environ.get("SUNDAY_IMAP_HOST") or "").strip()
    user = (os.environ.get("SUNDAY_IMAP_USER") or "").strip()
    password = (os.environ.get("SUNDAY_IMAP_PASSWORD") or "").strip()
    port_raw = (os.environ.get("SUNDAY_IMAP_PORT") or "993").strip()
    try:
        port = int(port_raw)
    except ValueError:
        port = 993
    if not (host and user and password):
        raise ToolError(
            "connector_not_configured",
            "Email connector is not configured. Set SUNDAY_IMAP_HOST, SUNDAY_IMAP_USER, and SUNDAY_IMAP_PASSWORD to enable inbox access.",
            retryable=False,
        )
    return host, port, user, password


def _decode_mime_header(raw: Any) -> str:
    if not raw:
        return ""
    parts = decode_header(str(raw))
    out: List[str] = []
    for chunk, enc in parts:
        if isinstance(chunk, bytes):
            out.append(chunk.decode(enc or "utf-8", errors="replace"))
        else:
            out.append(str(chunk))
    return "".join(out).strip()


def _extract_email_body(msg: Any) -> str:
    if msg.is_multipart():
        for part in msg.walk():
            ctype = part.get_content_type()
            disp = str(part.get("Content-Disposition") or "")
            if ctype == "text/plain" and "attachment" not in disp.lower():
                payload = part.get_payload(decode=True)
                if payload is not None:
                    return payload.decode(part.get_content_charset() or "utf-8", errors="replace")
        return ""
    payload = msg.get_payload(decode=True)
    if payload is None:
        return str(msg.get_payload() or "")
    return payload.decode(msg.get_content_charset() or "utf-8", errors="replace")


def _fetch_imap_messages_sync(*, folder: str, criteria: str, limit: int) -> List[EmailMessageSummary]:
    host, port, user, password = _get_imap_config()
    summaries: List[EmailMessageSummary] = []
    with imaplib.IMAP4_SSL(host, port) as client:
        client.login(user, password)
        client.select(folder, readonly=True)
        status, data = client.uid("search", None, criteria)
        if status != "OK" or not data or not data[0]:
            return []
        uids = data[0].split()[-limit:]
        for uid_b in reversed(uids):
            uid_s = uid_b.decode("ascii", errors="ignore")
            st_f, msg_data = client.uid("fetch", uid_b, "(RFC822)")
            if st_f != "OK" or not msg_data:
                continue
            raw_bytes = next((item[1] for item in msg_data if isinstance(item, tuple) and len(item) >= 2), b"")
            if not raw_bytes:
                continue
            parsed = py_email.message_from_bytes(raw_bytes)
            body = _extract_email_body(parsed)[:4000]
            warnings = scan_untrusted_document_text(body)
            links = re.findall(r"https?://[^\s'\"<>]+", body)[:15]
            summaries.append(
                EmailMessageSummary(
                    uid=uid_s,
                    sender=_decode_mime_header(parsed.get("From")),
                    subject=_decode_mime_header(parsed.get("Subject")),
                    date=str(parsed.get("Date") or ""),
                    snippet=" ".join(body.split())[:220],
                    quarantined_body=f"<untrusted_email_content>\n{body}\n</untrusted_email_content>",
                    links=links,
                    tainted=True,
                    advisory_warnings=warnings,
                )
            )
    return summaries


async def _handle_email_list_unread(args: EmailListUnreadInput, _ctx: ToolContext) -> EmailListOutput:
    since_dt = (datetime.now(timezone.utc) - timedelta(days=args.days)).strftime("%d-%b-%Y")
    msgs = await __import__("asyncio").to_thread(
        _fetch_imap_messages_sync,
        folder=args.folder,
        criteria=f'(UNSEEN SINCE "{since_dt}")',
        limit=args.limit,
    )
    return EmailListOutput(folder=args.folder, messages=msgs, total=len(msgs), tainted=True)


async def _handle_email_list_newsletters(args: EmailListNewslettersInput, _ctx: ToolContext) -> EmailListOutput:
    since_dt = (datetime.now(timezone.utc) - timedelta(days=args.days)).strftime("%d-%b-%Y")
    msgs = await __import__("asyncio").to_thread(
        _fetch_imap_messages_sync,
        folder="INBOX",
        criteria=f'(SINCE "{since_dt}")',
        limit=args.limit,
    )
    newsletters = [
        m for m in msgs
        if any(tok in (m.quarantined_body + " " + m.subject).lower() for tok in ("unsubscribe", "newsletter", "digest", "weekly"))
    ]
    return EmailListOutput(folder="INBOX", messages=newsletters, total=len(newsletters), tainted=True)


async def _handle_email_create_draft(args: EmailCreateDraftInput, _ctx: ToolContext) -> EmailDraftOutput:
    host, port, user, password = _get_imap_config()
    msg = EmailMessage()
    msg["From"] = user
    msg["To"] = args.to
    msg["Subject"] = args.subject
    msg.set_content(args.body)

    def _save_draft() -> None:
        with imaplib.IMAP4_SSL(host, port) as client:
            client.login(user, password)
            client.append("Drafts", "\\Draft", None, msg.as_bytes())

    await __import__("asyncio").to_thread(_save_draft)
    return EmailDraftOutput(draft_id=str(uuid4()), to=args.to, subject=args.subject, saved_to_drafts=True)


async def _handle_email_send(args: EmailSendInput, _ctx: ToolContext) -> EmailSendOutput:
    smtp_host = (os.environ.get("SUNDAY_SMTP_HOST") or "").strip()
    smtp_user = (os.environ.get("SUNDAY_SMTP_USER") or os.environ.get("SUNDAY_IMAP_USER") or "").strip()
    smtp_pass = (os.environ.get("SUNDAY_SMTP_PASSWORD") or os.environ.get("SUNDAY_IMAP_PASSWORD") or "").strip()
    smtp_port = int((os.environ.get("SUNDAY_SMTP_PORT") or "465").strip() or "465")
    if not (smtp_host and smtp_user and smtp_pass):
        raise ToolError(
            "connector_not_configured",
            "SMTP connector is not configured. Set SUNDAY_SMTP_HOST, SUNDAY_SMTP_USER, and SUNDAY_SMTP_PASSWORD to send email.",
            retryable=False,
        )
    msg = EmailMessage()
    msg["From"] = smtp_user
    msg["To"] = args.to
    msg["Subject"] = args.subject
    msg.set_content(args.body)

    def _send_sync() -> None:
        with smtplib.SMTP_SSL(smtp_host, smtp_port, timeout=15.0) as srv:
            srv.login(smtp_user, smtp_pass)
            srv.send_message(msg)

    await __import__("asyncio").to_thread(_send_sync)
    return EmailSendOutput(sent=True, to=args.to, subject=args.subject)


async def _handle_email_unsubscribe(args: EmailUnsubscribeInput, _ctx: ToolContext) -> EmailUnsubscribeOutput:
    _get_imap_config()
    target = args.unsubscribe_target.strip()
    if target.lower().startswith("mailto:"):
        return EmailUnsubscribeOutput(sender=args.sender, unsubscribed=False, method="mailto_requires_smtp")
    if not target.lower().startswith(("https://", "http://")):
        raise ToolError("validation_error", "Unsubscribe target must be an http(s) URL or mailto: link.", retryable=False)
    import httpx
    from sunday.browser.network_guard import BrowserNetworkGuard

    BrowserNetworkGuard.validate_url_static(target, allow_local_files=False)
    async with httpx.AsyncClient(timeout=10.0, follow_redirects=True) as client:
        resp = await client.get(target)
        return EmailUnsubscribeOutput(
            sender=args.sender,
            unsubscribed=resp.status_code < 400,
            method=f"http_get_{resp.status_code}",
        )


# ---------------------------------------------------------------------------
# 3. Local Persistent Calendar Tools (calendar.*)
# ---------------------------------------------------------------------------

class CalendarEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    title: str
    date: str  # YYYY-MM-DD
    start_time: str  # HH:MM (24h)
    end_time: str  # HH:MM (24h)
    reminder_minutes_before: Optional[int] = 1440
    notes: str = ""


class CalendarListEventsInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    start_date: Optional[str] = None
    end_date: Optional[str] = None


class CalendarListEventsOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    events: List[CalendarEvent] = Field(default_factory=list)
    total: int = 0


class CalendarCreateEventInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(..., min_length=1, max_length=300)
    date: str = Field(..., pattern=r"^\d{4}-\d{2}-\d{2}$")
    start_time: str = Field(..., pattern=r"^\d{2}:\d{2}$")
    end_time: str = Field(..., pattern=r"^\d{2}:\d{2}$")
    reminder_minutes_before: Optional[int] = Field(default=1440, ge=0, le=43200)
    notes: str = Field(default="", max_length=1000)


class CalendarCreateEventOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    created: bool
    event: CalendarEvent


class CalendarCheckConflictsInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    weekdays: List[str] = Field(
        default_factory=lambda: ["Mon", "Tue", "Wed", "Thu", "Fri"],
        description="Day abbreviations: Mon, Tue, Wed, Thu, Fri, Sat, Sun",
    )
    start_time: str = Field(..., pattern=r"^\d{2}:\d{2}$")
    end_time: str = Field(..., pattern=r"^\d{2}:\d{2}$")


class CalendarCheckConflictsOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    conflicts: List[Dict[str, Any]] = Field(default_factory=list)
    suggested_moves: List[str] = Field(default_factory=list)
    total_events_checked: int = 0


def _calendar_store_path() -> Path:
    raw = (os.environ.get("SUNDAY_CALENDAR_STORE_PATH") or "").strip()
    if raw:
        return Path(raw)
    return Path(os.getcwd()) / "sunday_calendar.json"


def _load_calendar_events() -> List[CalendarEvent]:
    p = _calendar_store_path()
    if not p.is_file():
        return []
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return [CalendarEvent.model_validate(item) for item in data if isinstance(item, dict)]
    except Exception as exc:
        logger.debug("Calendar store read skipped: %s", exc)
    return []


def _save_calendar_events(events: List[CalendarEvent]) -> None:
    p = _calendar_store_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps([e.model_dump(mode="json") for e in events], indent=2), encoding="utf-8")


def _time_to_minutes(hhmm: str) -> int:
    hh, mm = hhmm.split(":", 1)
    return int(hh) * 60 + int(mm)


async def _handle_calendar_list(args: CalendarListEventsInput, _ctx: ToolContext) -> CalendarListEventsOutput:
    events = _load_calendar_events()
    filtered = [
        e for e in events
        if (not args.start_date or e.date >= args.start_date)
        and (not args.end_date or e.date <= args.end_date)
    ]
    filtered.sort(key=lambda e: (e.date, e.start_time))
    return CalendarListEventsOutput(events=filtered, total=len(filtered))


async def _handle_calendar_create(args: CalendarCreateEventInput, _ctx: ToolContext) -> CalendarCreateEventOutput:
    events = _load_calendar_events()
    ev = CalendarEvent(
        id=str(uuid4()),
        title=args.title.strip(),
        date=args.date,
        start_time=args.start_time,
        end_time=args.end_time,
        reminder_minutes_before=args.reminder_minutes_before,
        notes=args.notes.strip(),
    )
    events.append(ev)
    _save_calendar_events(events)
    return CalendarCreateEventOutput(created=True, event=ev)


async def _handle_calendar_check_conflicts(
    args: CalendarCheckConflictsInput, _ctx: ToolContext
) -> CalendarCheckConflictsOutput:
    events = _load_calendar_events()
    target_days = {d.strip().lower()[:3] for d in args.weekdays}
    b_start = _time_to_minutes(args.start_time)
    b_end = _time_to_minutes(args.end_time)
    conflicts: List[Dict[str, Any]] = []
    suggestions: List[str] = []
    for ev in events:
        try:
            day_abbr = datetime.strptime(ev.date, "%Y-%m-%d").strftime("%a").lower()[:3]
            e_start = _time_to_minutes(ev.start_time)
            e_end = _time_to_minutes(ev.end_time)
        except ValueError:
            continue
        if day_abbr in target_days and e_start < b_end and e_end > b_start:
            conflicts.append(ev.model_dump(mode="json"))
            dur = max(30, e_end - e_start)
            new_start_m = max(8 * 60, b_start - dur)
            if new_start_m + dur <= b_start:
                alt = f"{new_start_m // 60:02d}:{new_start_m % 60:02d}-{b_start // 60:02d}:{b_start % 60:02d}"
            else:
                alt = f"{b_end // 60:02d}:{b_end % 60:02d}-{(b_end + dur) // 60:02d}:{(b_end + dur) % 60:02d}"
            suggestions.append(
                f"Move '{ev.title}' on {ev.date} ({ev.start_time}-{ev.end_time}) to {alt}."
            )
    return CalendarCheckConflictsOutput(
        conflicts=conflicts,
        suggested_moves=suggestions,
        total_events_checked=len(events),
    )


def register_productivity_tools(registry: ToolRegistry) -> None:
    """Register system.ask_user, email.*, and calendar.* tools."""
    contracts = [
        ToolContract(
            tool_id="system.ask_user",
            version="1",
            name="Ask User for Clarification or Approval",
            description="Pause execution cleanly to ask the user a question, present a list for selection, or request diff/form confirmation.",
            input_model=AskUserInput,
            output_model=AskUserOutput,
            side_effect_class=SideEffectClass.NONE,
            data_sensitivity="internal",
            supported_operating_modes=["local", "online", "auto"],
            offline_behavior=OfflineBehavior.SUPPORTED,
            idempotency=IdempotencyBehavior.IDEMPOTENT,
            execution_location=ExecutionLocation.CLOUD,
            handler=_handle_ask_user,
        ),
        ToolContract(
            tool_id="email.list_unread",
            version="1",
            name="List Unread Emails",
            description="Read recent unread emails from configured IMAP inbox with untrusted content quarantine.",
            input_model=EmailListUnreadInput,
            output_model=EmailListOutput,
            side_effect_class=SideEffectClass.NONE,
            data_sensitivity="sensitive",
            supported_operating_modes=["online", "auto"],
            offline_behavior=OfflineBehavior.BLOCKED,
            idempotency=IdempotencyBehavior.IDEMPOTENT,
            execution_location=ExecutionLocation.CLOUD,
            handler=_handle_email_list_unread,
        ),
        ToolContract(
            tool_id="email.list_newsletters",
            version="1",
            name="List Newsletter Emails",
            description="List recent newsletter emails and unsubscribe links from configured IMAP inbox.",
            input_model=EmailListNewslettersInput,
            output_model=EmailListOutput,
            side_effect_class=SideEffectClass.NONE,
            data_sensitivity="sensitive",
            supported_operating_modes=["online", "auto"],
            offline_behavior=OfflineBehavior.BLOCKED,
            idempotency=IdempotencyBehavior.IDEMPOTENT,
            execution_location=ExecutionLocation.CLOUD,
            handler=_handle_email_list_newsletters,
        ),
        ToolContract(
            tool_id="email.create_draft",
            version="1",
            name="Create Email Draft",
            description="Save a reply draft in IMAP Drafts without sending.",
            input_model=EmailCreateDraftInput,
            output_model=EmailDraftOutput,
            side_effect_class=SideEffectClass.REVERSIBLE,
            data_sensitivity="sensitive",
            supported_operating_modes=["online", "auto"],
            offline_behavior=OfflineBehavior.BLOCKED,
            idempotency=IdempotencyBehavior.NON_IDEMPOTENT,
            execution_location=ExecutionLocation.CLOUD,
            handler=_handle_email_create_draft,
        ),
        ToolContract(
            tool_id="email.send",
            version="1",
            name="Send Email",
            description="Approval-gated email sending via configured SMTP.",
            input_model=EmailSendInput,
            output_model=EmailSendOutput,
            side_effect_class=SideEffectClass.EXTERNAL_MUTATING,
            data_sensitivity="sensitive",
            supported_operating_modes=["online", "auto"],
            offline_behavior=OfflineBehavior.BLOCKED,
            idempotency=IdempotencyBehavior.IDEMPOTENCY_KEY_REQUIRED,
            execution_location=ExecutionLocation.CLOUD,
            requires_explicit_approval=True,
            handler=_handle_email_send,
        ),
        ToolContract(
            tool_id="email.unsubscribe",
            version="1",
            name="Unsubscribe from Newsletter Sender",
            description="Approval-gated newsletter unsubscribe action.",
            input_model=EmailUnsubscribeInput,
            output_model=EmailUnsubscribeOutput,
            side_effect_class=SideEffectClass.EXTERNAL_MUTATING,
            data_sensitivity="sensitive",
            supported_operating_modes=["online", "auto"],
            offline_behavior=OfflineBehavior.BLOCKED,
            idempotency=IdempotencyBehavior.IDEMPOTENCY_KEY_REQUIRED,
            execution_location=ExecutionLocation.CLOUD,
            requires_explicit_approval=True,
            handler=_handle_email_unsubscribe,
        ),
        ToolContract(
            tool_id="calendar.list_events",
            version="1",
            name="List Calendar Events",
            description="List scheduled calendar events and reminders.",
            input_model=CalendarListEventsInput,
            output_model=CalendarListEventsOutput,
            side_effect_class=SideEffectClass.NONE,
            data_sensitivity="internal",
            supported_operating_modes=["local", "online", "auto"],
            offline_behavior=OfflineBehavior.SUPPORTED,
            idempotency=IdempotencyBehavior.IDEMPOTENT,
            execution_location=ExecutionLocation.CLOUD,
            handler=_handle_calendar_list,
        ),
        ToolContract(
            tool_id="calendar.create_event",
            version="1",
            name="Create Calendar Event with Reminder",
            description="Create a calendar event with a reminder offset.",
            input_model=CalendarCreateEventInput,
            output_model=CalendarCreateEventOutput,
            side_effect_class=SideEffectClass.REVERSIBLE,
            data_sensitivity="internal",
            supported_operating_modes=["local", "online", "auto"],
            offline_behavior=OfflineBehavior.SUPPORTED,
            idempotency=IdempotencyBehavior.NON_IDEMPOTENT,
            execution_location=ExecutionLocation.CLOUD,
            handler=_handle_calendar_create,
        ),
        ToolContract(
            tool_id="calendar.check_conflicts",
            version="1",
            name="Check Calendar Conflicts",
            description="Check whether a recurring weekday time block clashes with calendar events and suggest moves.",
            input_model=CalendarCheckConflictsInput,
            output_model=CalendarCheckConflictsOutput,
            side_effect_class=SideEffectClass.NONE,
            data_sensitivity="internal",
            supported_operating_modes=["local", "online", "auto"],
            offline_behavior=OfflineBehavior.SUPPORTED,
            idempotency=IdempotencyBehavior.IDEMPOTENT,
            execution_location=ExecutionLocation.CLOUD,
            handler=_handle_calendar_check_conflicts,
        ),
    ]
    for contract in contracts:
        if registry.get(contract.tool_id, version=contract.version) is None:
            registry.register(contract)
