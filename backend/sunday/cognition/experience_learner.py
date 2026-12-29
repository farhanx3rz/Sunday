"""Closed-loop experience learning store for Sunday.

Learns durably from canonical ExecutionEvents and post-task reflections:
- Tracks mistakes with lifecycle (`active` -> `mitigated` -> `resolved`), re-activating on regression.
- Reinforces verified successes (strictly excluding `not_verified` completions).
- Redacts secrets, enforces `account_id` isolation, and deduplicates by `(account_id, event_id)`.
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import re
import sqlite3
import threading
from typing import Any, Dict, List, Optional, Sequence
import uuid

from pydantic import BaseModel, Field

from sunday.core.audit import redact_secrets

logger = logging.getLogger("sunday.cognition.experience_learner")

_STOPWORDS = frozenset({
    "the", "and", "for", "with", "that", "this", "from", "into", "your", "have",
    "what", "when", "where", "which", "would", "could", "should", "about", "please",
    "sunday", "make", "sure", "using", "there", "their", "then", "than", "also",
})

_FAILURE_GUIDANCE_MAP: Dict[str, str] = {
    "validation_error": "Validate required argument names, types, and non-empty values against the tool contract before invoking.",
    "permission_denied": "Check approved workspace roots, required permissions, and Offline Lock state before invoking.",
    "timeout": "Narrow the operation scope, split into smaller steps, or use a bounded timeout before retrying.",
    "verification_failed": "Verify expected deliverables or post-conditions directly on disk/runtime before marking complete.",
    "non_zero_exit": "Inspect stderr and exit code from the failed command and adjust arguments instead of repeating the same call.",
    "sandbox_unavailable": "Verify Docker/sandbox runtime availability before dispatching isolated coding tasks.",
    "tool_error": "Inspect the tool error details and prerequisite dependencies before retrying with adjusted parameters.",
    "invalid_recommendation": "Ensure cognitive cycle ends with a valid canonical status recommendation.",
}


def _clean_text(value: str, max_len: int = 320) -> str:
    redacted = str(redact_secrets(value or "") or "").strip()
    return redacted[:max_len]


def _extract_keywords(text: str, extra: Sequence[str] = (), limit: int = 12) -> List[str]:
    tokens = re.findall(r"[a-z0-9_.\-]{3,}", (text or "").lower())
    seen: set[str] = set()
    out: List[str] = []
    for item in [*extra, *tokens]:
        tok = str(item or "").strip().lower()
        if not tok or tok in _STOPWORDS or tok in seen:
            continue
        seen.add(tok)
        out.append(tok[:48])
        if len(out) >= limit:
            break
    return out


class ExperienceLesson(BaseModel):
    """One durable lesson learned from verified execution outcomes or task reflections."""

    lesson_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    account_id: str = Field(default="default")
    lesson_type: str = Field(...)  # "mistake" | "success"
    status: str = Field(default="active")  # "active" | "mitigated" | "resolved"
    capability_id: str = Field(default="general")
    tool_id: Optional[str] = Field(default=None)
    failure_category: str = Field(default="none")
    pattern_key: str = Field(...)
    title: str = Field(...)
    guidance: str = Field(...)
    occurrence_count: int = Field(default=1, ge=1)
    reinforcement_count: int = Field(default=0, ge=0)
    consecutive_failures: int = Field(default=0, ge=0)
    consecutive_successes: int = Field(default=0, ge=0)
    confidence: float = Field(default=0.6, ge=0.0, le=1.0)
    keywords: List[str] = Field(default_factory=list)
    evidence_event_ids: List[str] = Field(default_factory=list)
    first_seen_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    last_seen_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    resolved_at: Optional[datetime] = Field(default=None)


class LearningSummary(BaseModel):
    """Account-scoped summary of Sunday's learned mistakes and verified successes."""

    total_lessons: int = 0
    active_mistakes: int = 0
    mitigated_mistakes: int = 0
    resolved_mistakes: int = 0
    proven_successes: int = 0
    top_recurring_failure_categories: Dict[str, int] = Field(default_factory=dict)
    recent_mistakes: List[ExperienceLesson] = Field(default_factory=list)
    recent_successes: List[ExperienceLesson] = Field(default_factory=list)


class ExperienceLearningStore:
    """Thread-safe SQLite WAL store for closed-loop learning from mistakes and successes."""

    def __init__(self, db_path: Optional[str | Path] = None) -> None:
        raw = db_path or os.environ.get("SUNDAY_EXPERIENCE_LEARNING_DB") or (
            Path(__file__).resolve().parents[3] / "sunday_experience_learning.db"
        )
        self.db_path = Path(raw)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        return conn

    def _init_schema(self) -> None:
        with self._lock:
            with self._connect() as conn:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS experience_lessons (
                        lesson_id TEXT PRIMARY KEY,
                        account_id TEXT NOT NULL,
                        lesson_type TEXT NOT NULL,
                        status TEXT NOT NULL,
                        capability_id TEXT NOT NULL,
                        tool_id TEXT,
                        failure_category TEXT NOT NULL,
                        pattern_key TEXT NOT NULL,
                        title TEXT NOT NULL,
                        guidance TEXT NOT NULL,
                        occurrence_count INTEGER NOT NULL DEFAULT 1,
                        reinforcement_count INTEGER NOT NULL DEFAULT 0,
                        consecutive_failures INTEGER NOT NULL DEFAULT 0,
                        consecutive_successes INTEGER NOT NULL DEFAULT 0,
                        confidence REAL NOT NULL DEFAULT 0.6,
                        keywords_json TEXT NOT NULL DEFAULT '[]',
                        evidence_event_ids_json TEXT NOT NULL DEFAULT '[]',
                        first_seen_at TEXT NOT NULL,
                        last_seen_at TEXT NOT NULL,
                        resolved_at TEXT,
                        UNIQUE(account_id, lesson_type, pattern_key)
                    )
                    """
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS ix_exp_lessons_acct_cap ON experience_lessons(account_id, capability_id, lesson_type, status)"
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS ingested_outcome_events (
                        account_id TEXT NOT NULL,
                        event_id TEXT NOT NULL,
                        ingested_at TEXT NOT NULL,
                        PRIMARY KEY (account_id, event_id)
                    )
                    """
                )
                conn.commit()

    @staticmethod
    def _row_to_lesson(row: sqlite3.Row) -> ExperienceLesson:
        return ExperienceLesson(
            lesson_id=row["lesson_id"],
            account_id=row["account_id"],
            lesson_type=row["lesson_type"],
            status=row["status"],
            capability_id=row["capability_id"],
            tool_id=row["tool_id"],
            failure_category=row["failure_category"],
            pattern_key=row["pattern_key"],
            title=row["title"],
            guidance=row["guidance"],
            occurrence_count=int(row["occurrence_count"]),
            reinforcement_count=int(row["reinforcement_count"]),
            consecutive_failures=int(row["consecutive_failures"]),
            consecutive_successes=int(row["consecutive_successes"]),
            confidence=float(row["confidence"]),
            keywords=json.loads(row["keywords_json"] or "[]"),
            evidence_event_ids=json.loads(row["evidence_event_ids_json"] or "[]"),
            first_seen_at=datetime.fromisoformat(row["first_seen_at"]),
            last_seen_at=datetime.fromisoformat(row["last_seen_at"]),
            resolved_at=datetime.fromisoformat(row["resolved_at"]) if row["resolved_at"] else None,
        )

    def _upsert_mistake_locked(
        self,
        conn: sqlite3.Connection,
        *,
        account_id: str,
        capability_id: str,
        tool_id: Optional[str],
        failure_category: str,
        pattern_key: str,
        title: str,
        guidance: str,
        keywords: List[str],
        event_id: Optional[str],
        now_iso: str,
    ) -> ExperienceLesson:
        clean_title = _clean_text(title, 200)
        clean_guidance = _clean_text(guidance, 360)
        existing = conn.execute(
            """
            SELECT * FROM experience_lessons
            WHERE account_id = ? AND lesson_type = 'mistake' AND pattern_key = ?
            LIMIT 1
            """,
            (account_id, pattern_key),
        ).fetchone()
        if existing is None:
            lid = str(uuid.uuid4())
            ev_ids = [event_id] if event_id else []
            conn.execute(
                """
                INSERT INTO experience_lessons (
                    lesson_id, account_id, lesson_type, status, capability_id, tool_id,
                    failure_category, pattern_key, title, guidance, occurrence_count,
                    reinforcement_count, consecutive_failures, consecutive_successes,
                    confidence, keywords_json, evidence_event_ids_json,
                    first_seen_at, last_seen_at, resolved_at
                ) VALUES (?, ?, 'mistake', 'active', ?, ?, ?, ?, ?, ?, 1, 0, 1, 0, 0.7, ?, ?, ?, ?, NULL)
                """,
                (
                    lid, account_id, capability_id, tool_id, failure_category,
                    pattern_key, clean_title, clean_guidance,
                    json.dumps(keywords), json.dumps(ev_ids), now_iso, now_iso,
                ),
            )
            row = conn.execute("SELECT * FROM experience_lessons WHERE lesson_id = ?", (lid,)).fetchone()
            return self._row_to_lesson(row)

        occ = int(existing["occurrence_count"]) + 1
        cons_fail = int(existing["consecutive_failures"]) + 1
        conf = round(min(0.98, 0.60 + 0.08 * occ), 4)
        merged_kw = list(dict.fromkeys([*json.loads(existing["keywords_json"] or "[]"), *keywords]))[:16]
        ev_ids = json.loads(existing["evidence_event_ids_json"] or "[]")
        if event_id and event_id not in ev_ids:
            ev_ids = [*ev_ids, event_id][-20:]
        conn.execute(
            """
            UPDATE experience_lessons
            SET status = 'active',
                title = ?,
                guidance = ?,
                occurrence_count = ?,
                consecutive_failures = ?,
                consecutive_successes = 0,
                confidence = ?,
                keywords_json = ?,
                evidence_event_ids_json = ?,
                last_seen_at = ?,
                resolved_at = NULL
            WHERE lesson_id = ?
            """,
            (
                clean_title, clean_guidance, occ, cons_fail, conf,
                json.dumps(merged_kw), json.dumps(ev_ids), now_iso, existing["lesson_id"],
            ),
        )
        row = conn.execute("SELECT * FROM experience_lessons WHERE lesson_id = ?", (existing["lesson_id"],)).fetchone()
        return self._row_to_lesson(row)

    def _upsert_success_locked(
        self,
        conn: sqlite3.Connection,
        *,
        account_id: str,
        capability_id: str,
        tool_id: Optional[str],
        pattern_key: str,
        title: str,
        guidance: str,
        keywords: List[str],
        event_id: Optional[str],
        now_iso: str,
    ) -> ExperienceLesson:
        clean_title = _clean_text(title, 200)
        clean_guidance = _clean_text(guidance, 360)
        existing = conn.execute(
            """
            SELECT * FROM experience_lessons
            WHERE account_id = ? AND lesson_type = 'success' AND pattern_key = ?
            LIMIT 1
            """,
            (account_id, pattern_key),
        ).fetchone()
        if existing is None:
            lid = str(uuid.uuid4())
            ev_ids = [event_id] if event_id else []
            conn.execute(
                """
                INSERT INTO experience_lessons (
                    lesson_id, account_id, lesson_type, status, capability_id, tool_id,
                    failure_category, pattern_key, title, guidance, occurrence_count,
                    reinforcement_count, consecutive_failures, consecutive_successes,
                    confidence, keywords_json, evidence_event_ids_json,
                    first_seen_at, last_seen_at, resolved_at
                ) VALUES (?, ?, 'success', 'active', ?, ?, 'none', ?, ?, ?, 1, 1, 0, 1, 0.63, ?, ?, ?, ?, NULL)
                """,
                (
                    lid, account_id, capability_id, tool_id,
                    pattern_key, clean_title, clean_guidance,
                    json.dumps(keywords), json.dumps(ev_ids), now_iso, now_iso,
                ),
            )
            row = conn.execute("SELECT * FROM experience_lessons WHERE lesson_id = ?", (lid,)).fetchone()
            return self._row_to_lesson(row)

        occ = int(existing["occurrence_count"]) + 1
        reinf = int(existing["reinforcement_count"]) + 1
        cons_succ = int(existing["consecutive_successes"]) + 1
        conf = round(min(0.98, 0.55 + 0.08 * reinf), 4)
        merged_kw = list(dict.fromkeys([*json.loads(existing["keywords_json"] or "[]"), *keywords]))[:16]
        ev_ids = json.loads(existing["evidence_event_ids_json"] or "[]")
        if event_id and event_id not in ev_ids:
            ev_ids = [*ev_ids, event_id][-20:]
        conn.execute(
            """
            UPDATE experience_lessons
            SET occurrence_count = ?,
                reinforcement_count = ?,
                consecutive_failures = 0,
                consecutive_successes = ?,
                confidence = ?,
                keywords_json = ?,
                evidence_event_ids_json = ?,
                last_seen_at = ?
            WHERE lesson_id = ?
            """,
            (
                occ, reinf, cons_succ, conf,
                json.dumps(merged_kw), json.dumps(ev_ids), now_iso, existing["lesson_id"],
            ),
        )
        row = conn.execute("SELECT * FROM experience_lessons WHERE lesson_id = ?", (existing["lesson_id"],)).fetchone()
        return self._row_to_lesson(row)

    def _mitigate_matching_mistakes_locked(
        self,
        conn: sqlite3.Connection,
        *,
        account_id: str,
        capability_id: str,
        tool_id: Optional[str],
        now_iso: str,
    ) -> None:
        rows = conn.execute(
            """
            SELECT * FROM experience_lessons
            WHERE account_id = ? AND lesson_type = 'mistake'
              AND capability_id = ? AND status IN ('active', 'mitigated')
            """,
            (account_id, capability_id),
        ).fetchall()
        for row in rows:
            row_tool = row["tool_id"]
            if tool_id and row_tool and row_tool != tool_id:
                continue
            reinf = int(row["reinforcement_count"]) + 1
            cons_succ = int(row["consecutive_successes"]) + 1
            new_status = "resolved" if cons_succ >= 3 else "mitigated"
            resolved_at = now_iso if new_status == "resolved" else None
            conn.execute(
                """
                UPDATE experience_lessons
                SET status = ?,
                    reinforcement_count = ?,
                    consecutive_failures = 0,
                    consecutive_successes = ?,
                    last_seen_at = ?,
                    resolved_at = ?
                WHERE lesson_id = ?
                """,
                (new_status, reinf, cons_succ, now_iso, resolved_at, row["lesson_id"]),
            )

    def ingest_canonical_event(self, event: Any) -> Optional[ExperienceLesson]:
        """Learn idempotently from one canonical server-derived ExecutionEvent."""
        acct = str(getattr(event, "account_id", "default") or "default").strip() or "default"
        event_id = str(getattr(event, "event_id", "") or "").strip()
        cap_id = str(getattr(event, "capability_id", None) or getattr(event, "tool_id", None) or "general").strip()
        tool_id = getattr(event, "tool_id", None)
        tool_str = str(tool_id).strip() if tool_id else None

        ver_st = getattr(getattr(event, "verification_status", None), "value", str(getattr(event, "verification_status", "not_verified"))).lower()
        ex_st = getattr(getattr(event, "execution_status", None), "value", str(getattr(event, "execution_status", "failed"))).lower()
        fail_cat = getattr(getattr(event, "failure_category", None), "value", str(getattr(event, "failure_category", "none"))).lower()
        ev_refs = [str(r) for r in (getattr(event, "evidence_references", None) or [])[:3]]
        now_iso = datetime.now(timezone.utc).isoformat()

        with self._lock:
            with self._connect() as conn:
                if event_id:
                    already = conn.execute(
                        "SELECT 1 FROM ingested_outcome_events WHERE account_id = ? AND event_id = ? LIMIT 1",
                        (acct, event_id),
                    ).fetchone()
                    if already is not None:
                        return None
                    conn.execute(
                        "INSERT INTO ingested_outcome_events(account_id, event_id, ingested_at) VALUES (?, ?, ?)",
                        (acct, event_id, now_iso),
                    )

                # Normal governance pauses or cancellations are not mistakes or verified successes
                if ex_st in {"waiting_approval", "cancelled", "interrupted"} or fail_cat == "approval_required":
                    conn.commit()
                    return None

                if ver_st == "failed" or ex_st in {"failed", "blocked"}:
                    eff_cat = fail_cat if fail_cat and fail_cat != "none" else "tool_error"
                    base_guide = _FAILURE_GUIDANCE_MAP.get(
                        eff_cat,
                        "Inspect failure evidence and adjust approach before retrying.",
                    )
                    ref_note = f" Evidence: {'; '.join(ev_refs)}" if ev_refs else ""
                    target_label = tool_str or cap_id
                    title = f"{target_label} failed ({eff_cat})"
                    guidance = f"{base_guide}{ref_note}"
                    pattern_key = f"{cap_id}:{tool_str or '*'}:{eff_cat}"
                    keywords = _extract_keywords(
                        f"{cap_id} {tool_str or ''} {eff_cat}",
                        extra=[cap_id, eff_cat, *([tool_str] if tool_str else [])],
                    )
                    lesson = self._upsert_mistake_locked(
                        conn,
                        account_id=acct,
                        capability_id=cap_id,
                        tool_id=tool_str,
                        failure_category=eff_cat,
                        pattern_key=pattern_key,
                        title=title,
                        guidance=guidance,
                        keywords=keywords,
                        event_id=event_id or None,
                        now_iso=now_iso,
                    )
                    conn.commit()
                    return lesson

                # Strictly require BOTH completed execution and verified pass
                if ex_st == "completed" and ver_st == "passed":
                    target_label = tool_str or cap_id
                    pattern_key = f"{cap_id}:{tool_str or '*'}:verified_success"
                    title = f"{target_label} verified reliable"
                    guidance = f"Verified execution of {target_label} succeeded; reuse this validated pattern."
                    keywords = _extract_keywords(
                        f"{cap_id} {tool_str or ''}",
                        extra=[cap_id, *([tool_str] if tool_str else [])],
                    )
                    lesson = self._upsert_success_locked(
                        conn,
                        account_id=acct,
                        capability_id=cap_id,
                        tool_id=tool_str,
                        pattern_key=pattern_key,
                        title=title,
                        guidance=guidance,
                        keywords=keywords,
                        event_id=event_id or None,
                        now_iso=now_iso,
                    )
                    self._mitigate_matching_mistakes_locked(
                        conn,
                        account_id=acct,
                        capability_id=cap_id,
                        tool_id=tool_str,
                        now_iso=now_iso,
                    )
                    conn.commit()
                    return lesson

                conn.commit()
                return None

    def record_task_reflection(
        self,
        *,
        account_id: str = "default",
        task_id: str,
        user_request: str,
        capability_ids: Sequence[str],
        tools_used: Sequence[str],
        success: bool,
        verification_status: str = "not_verified",
        failure_reason: Optional[str] = None,
        replan_count: int = 0,
        duration_ms: float = 0.0,
    ) -> Optional[ExperienceLesson]:
        """Record a task-level reflection lesson after task completion or failure."""
        acct = str(account_id or "default").strip() or "default"
        caps = [str(c).strip() for c in capability_ids if str(c).strip()] or ["reasoning.cognitive_brain"]
        primary_cap = caps[0]
        tools = [str(t).strip() for t in tools_used if str(t).strip()]
        primary_tool = tools[0] if tools else None
        ver_norm = str(verification_status or "not_verified").strip().lower()
        now_iso = datetime.now(timezone.utc).isoformat()
        keywords = _extract_keywords(
            user_request,
            extra=[*caps, *tools],
        )
        kw_slug = "_".join(keywords[:3]) or "general"

        with self._lock:
            with self._connect() as conn:
                if not success or ver_norm == "failed":
                    clean_reason = _clean_text(failure_reason or "task failed without passing verification", 220)
                    title = f"Task failure on {primary_cap}: {clean_reason[:80]}"
                    guidance = f"Avoid repeating failure ({clean_reason}). Verify prerequisites and outputs before completing."
                    lesson = self._upsert_mistake_locked(
                        conn,
                        account_id=acct,
                        capability_id=primary_cap,
                        tool_id=primary_tool,
                        failure_category="task_failure",
                        pattern_key=f"task:{primary_cap}:{kw_slug}:failure",
                        title=title,
                        guidance=guidance,
                        keywords=keywords,
                        event_id=f"task:{task_id}",
                        now_iso=now_iso,
                    )
                    conn.commit()
                    return lesson

                if success and ver_norm == "passed":
                    replan_note = f" (succeeded after {replan_count} replan)" if replan_count > 0 else " (first-pass verified)"
                    title = f"Verified task pattern on {primary_cap}{replan_note}"
                    guidance = (
                        f"Verified workflow using {', '.join(tools[:4]) if tools else primary_cap} "
                        f"completed in {round(duration_ms)}ms{replan_note}."
                    )
                    lesson = self._upsert_success_locked(
                        conn,
                        account_id=acct,
                        capability_id=primary_cap,
                        tool_id=primary_tool,
                        pattern_key=f"task:{primary_cap}:{kw_slug}:success",
                        title=title,
                        guidance=guidance,
                        keywords=keywords,
                        event_id=f"task:{task_id}",
                        now_iso=now_iso,
                    )
                    self._mitigate_matching_mistakes_locked(
                        conn,
                        account_id=acct,
                        capability_id=primary_cap,
                        tool_id=primary_tool,
                        now_iso=now_iso,
                    )
                    conn.commit()
                    return lesson
                return None

    def record_user_feedback(
        self,
        *,
        account_id: str = "default",
        rating: str,
        feedback_text: str,
        capability_id: str = "conversation.core",
        tool_id: Optional[str] = None,
        task_id: Optional[str] = None,
        user_request: str = "",
    ) -> Optional[ExperienceLesson]:
        """Record explicit user feedback (positive, negative, or correction) as a durable lesson."""
        acct = str(account_id or "default").strip() or "default"
        norm_rating = str(rating or "").strip().lower()
        if norm_rating not in {"positive", "negative", "correction"}:
            raise ValueError(f"Unsupported feedback rating '{rating}'")
        clean_fb = _clean_text(feedback_text, 280)
        if not clean_fb:
            return None
        cap = str(capability_id or "conversation.core").strip().lower() or "conversation.core"
        t_id = str(tool_id).strip() if tool_id else None
        keywords = _extract_keywords(f"{user_request} {clean_fb}", extra=[cap, *( [t_id] if t_id else [] )])
        kw_slug = "_".join(keywords[:3]) or "general"
        now_iso = datetime.now(timezone.utc).isoformat()
        ev_id = f"feedback:{task_id}" if task_id else None

        with self._lock:
            with self._connect() as conn:
                if norm_rating in {"negative", "correction"}:
                    fail_cat = "user_feedback_correction" if norm_rating == "correction" else "semantic_error"
                    title = f"User {norm_rating} on {cap}: {clean_fb[:80]}"
                    guidance = f"Apply user feedback ({clean_fb}). Verify output matches user intent before completing."
                    lesson = self._upsert_mistake_locked(
                        conn,
                        account_id=acct,
                        capability_id=cap,
                        tool_id=t_id,
                        failure_category=fail_cat,
                        pattern_key=f"feedback:{cap}:{kw_slug}",
                        title=title,
                        guidance=guidance,
                        keywords=keywords,
                        event_id=ev_id,
                        now_iso=now_iso,
                    )
                else:
                    title = f"User-confirmed pattern on {cap}: {clean_fb[:80]}"
                    guidance = f"User confirmed positive outcome ({clean_fb})."
                    lesson = self._upsert_success_locked(
                        conn,
                        account_id=acct,
                        capability_id=cap,
                        tool_id=t_id,
                        pattern_key=f"feedback:{cap}:{kw_slug}:positive",
                        title=title,
                        guidance=guidance,
                        keywords=keywords,
                        event_id=ev_id,
                        now_iso=now_iso,
                    )
                    self._mitigate_matching_mistakes_locked(
                        conn,
                        account_id=acct,
                        capability_id=cap,
                        tool_id=t_id,
                        now_iso=now_iso,
                    )
                conn.commit()
                return lesson

    def record_site_pattern(
        self,
        *,
        account_id: str = "default",
        domain: str,
        action: str,
        locator_hint: str,
        success: bool,
        failure_reason: Optional[str] = None,
    ) -> Optional[ExperienceLesson]:
        """Persist per-site browser interaction outcomes so repeated visits reuse working patterns."""
        acct = str(account_id or "default").strip() or "default"
        clean_domain = re.sub(r"^https?://", "", str(domain or "").strip().lower()).split("/")[0].split(":")[0]
        clean_action = str(action or "interact").strip().lower()
        clean_hint = _clean_text(locator_hint, 160)
        if not clean_domain or not clean_hint:
            return None
        keywords = _extract_keywords(f"{clean_domain} {clean_action} {clean_hint}", extra=[clean_domain, clean_action, "browser.automation"])
        kw_slug = "_".join(keywords[:3]) or "site"
        now_iso = datetime.now(timezone.utc).isoformat()
        tool_id = f"browser.{clean_action}"

        with self._lock:
            with self._connect() as conn:
                if success:
                    lesson = self._upsert_success_locked(
                        conn,
                        account_id=acct,
                        capability_id="browser.automation",
                        tool_id=tool_id,
                        pattern_key=f"site:{clean_domain}:{clean_action}:{kw_slug}",
                        title=f"Proven site pattern on {clean_domain} ({clean_action})",
                        guidance=f"Use {clean_hint} for {clean_action} on {clean_domain}.",
                        keywords=keywords,
                        event_id=None,
                        now_iso=now_iso,
                    )
                    self._mitigate_matching_mistakes_locked(
                        conn,
                        account_id=acct,
                        capability_id="browser.automation",
                        tool_id=tool_id,
                        now_iso=now_iso,
                    )
                else:
                    clean_err = _clean_text(failure_reason or "interaction failed", 180)
                    lesson = self._upsert_mistake_locked(
                        conn,
                        account_id=acct,
                        capability_id="browser.automation",
                        tool_id=tool_id,
                        failure_category="site_pattern_failure",
                        pattern_key=f"site:{clean_domain}:{clean_action}:{kw_slug}",
                        title=f"Site issue on {clean_domain} ({clean_action})",
                        guidance=f"Avoid fragile pattern {clean_hint} on {clean_domain} ({clean_err}); re-snapshot before acting.",
                        keywords=keywords,
                        event_id=None,
                        now_iso=now_iso,
                    )
                conn.commit()
                return lesson

    def list_lessons(
        self,
        *,
        account_id: str = "default",
        lesson_type: Optional[str] = None,
        status: Optional[str] = None,
        capability_id: Optional[str] = None,
        limit: int = 50,
    ) -> List[ExperienceLesson]:
        acct = str(account_id or "default").strip() or "default"
        clauses = ["account_id = ?"]
        params: List[Any] = [acct]
        if lesson_type:
            clauses.append("lesson_type = ?")
            params.append(lesson_type.strip().lower())
        if status:
            clauses.append("status = ?")
            params.append(status.strip().lower())
        if capability_id:
            clauses.append("capability_id = ?")
            params.append(capability_id.strip().lower())
        params.append(max(1, int(limit)))
        where_sql = " AND ".join(clauses)
        with self._lock:
            with self._connect() as conn:
                rows = conn.execute(
                    f"SELECT * FROM experience_lessons WHERE {where_sql} ORDER BY last_seen_at DESC LIMIT ?",
                    params,
                ).fetchall()
        return [self._row_to_lesson(r) for r in rows]

    def get_relevant_lessons(
        self,
        *,
        account_id: str = "default",
        query: str = "",
        capability_ids: Optional[Sequence[str]] = None,
        tool_ids: Optional[Sequence[str]] = None,
        include_resolved: bool = False,
        limit: int = 6,
    ) -> List[ExperienceLesson]:
        all_lessons = self.list_lessons(account_id=account_id, limit=200)
        cap_set = {str(c).strip().lower() for c in (capability_ids or []) if str(c).strip()}
        tool_set = {str(t).strip().lower() for t in (tool_ids or []) if str(t).strip()}
        q_tokens = set(_extract_keywords(query, limit=20))

        scored: List[tuple[float, ExperienceLesson]] = []
        for lesson in all_lessons:
            if not include_resolved and lesson.lesson_type == "mistake" and lesson.status == "resolved":
                continue
            score = 0.0
            if lesson.capability_id.lower() in cap_set:
                score += 4.0
            if lesson.tool_id and lesson.tool_id.lower() in tool_set:
                score += 4.0
            if q_tokens:
                overlap = len(q_tokens & {k.lower() for k in lesson.keywords})
                score += 1.5 * overlap
            if lesson.lesson_type == "mistake" and lesson.status == "active":
                score += 3.0 + min(2.0, 0.4 * lesson.consecutive_failures)
            elif lesson.lesson_type == "mistake" and lesson.status == "mitigated":
                score += 1.0
            elif lesson.lesson_type == "success":
                score += min(2.0, 0.3 * lesson.reinforcement_count)
            if cap_set or tool_set or q_tokens:
                has_match = (
                    lesson.capability_id.lower() in cap_set
                    or (lesson.tool_id and lesson.tool_id.lower() in tool_set)
                    or bool(q_tokens & {k.lower() for k in lesson.keywords})
                )
                if not has_match:
                    continue
            scored.append((score, lesson))

        scored.sort(key=lambda pair: (pair[0], pair[1].last_seen_at), reverse=True)
        return [lesson for _, lesson in scored[:max(1, int(limit))]]

    def get_summary(self, account_id: str = "default") -> LearningSummary:
        lessons = self.list_lessons(account_id=account_id, limit=300)
        mistakes = [l for l in lessons if l.lesson_type == "mistake"]
        successes = [l for l in lessons if l.lesson_type == "success"]
        fail_cats: Dict[str, int] = {}
        for m in mistakes:
            if m.status != "resolved" and m.failure_category and m.failure_category != "none":
                fail_cats[m.failure_category] = fail_cats.get(m.failure_category, 0) + m.occurrence_count
        return LearningSummary(
            total_lessons=len(lessons),
            active_mistakes=sum(1 for m in mistakes if m.status == "active"),
            mitigated_mistakes=sum(1 for m in mistakes if m.status == "mitigated"),
            resolved_mistakes=sum(1 for m in mistakes if m.status == "resolved"),
            proven_successes=len(successes),
            top_recurring_failure_categories=dict(sorted(fail_cats.items(), key=lambda kv: kv[1], reverse=True)[:5]),
            recent_mistakes=mistakes[:5],
            recent_successes=successes[:5],
        )

    @staticmethod
    def format_lessons_for_prompt(lessons: Sequence[ExperienceLesson], *, max_chars: int = 1200) -> str:
        if not lessons:
            return ""
        lines: List[str] = ["Relevant Lessons from Past Runs:"]
        for l in lessons:
            tag = f"MISTAKE ({l.status}, x{l.occurrence_count})" if l.lesson_type == "mistake" else f"PROVEN (x{l.reinforcement_count})"
            lines.append(f"- [{tag}] {l.title}: {l.guidance}")
        out = "\n".join(lines)
        return out[:max_chars]


_default_store: Optional[ExperienceLearningStore] = None
_store_lock = threading.Lock()
_wired_consumers: set[tuple[int, int]] = set()


def get_experience_learning_store() -> ExperienceLearningStore:
    global _default_store
    with _store_lock:
        if _default_store is None:
            _default_store = ExperienceLearningStore()
        return _default_store


def reset_experience_learning_store() -> None:
    global _default_store
    with _store_lock:
        _default_store = None
        _wired_consumers.clear()


def wire_self_awareness_consumers(
    *,
    publisher: Optional[Any] = None,
    experience_store: Optional[ExperienceLearningStore] = None,
    competence_model: Optional[Any] = None,
    autonomy_ledger: Optional[Any] = None,
) -> Dict[str, bool]:
    """Idempotently subscribe experience learning, B1 calibration, and A1 trust ledger to canonical outcomes."""
    from sunday.autonomy.calibration import get_competence_model
    from sunday.autonomy.trust_ledger import get_autonomy_ledger
    from sunday.core.execution_events import get_outcome_publisher

    pub = publisher or get_outcome_publisher()
    exp = experience_store or get_experience_learning_store()
    b1 = competence_model or get_competence_model()
    a1 = autonomy_ledger or get_autonomy_ledger()

    status: Dict[str, bool] = {}
    targets = (
        ("experience_learning", exp, lambda ev: exp.ingest_canonical_event(ev)),
        ("calibrated_competence", b1, lambda ev: b1.ingest_canonical_event(ev)),
        ("earned_autonomy", a1, lambda ev: a1.ingest_canonical_event(ev)),
    )
    with _store_lock:
        for name, target_obj, handler in targets:
            key = (id(pub), id(target_obj))
            if key in _wired_consumers:
                status[name] = False
                continue

            def _safe_cb(ev: Any, _fn: Any = handler, _name: str = name) -> None:
                try:
                    _fn(ev)
                except Exception as exc:
                    logger.debug("Self-awareness consumer '%s' skipped event: %s", _name, exc)

            pub.subscribe(_safe_cb)
            _wired_consumers.add(key)
            status[name] = True
    return status
