"""Canonical, typed, versioned, durable execution event model and authoritative outcome publisher.

Bridges ToolExecutor / SkillService / Orchestrator -> OutcomeVerifier -> downstream
learning, SelfModel competence, and autonomy consumers without relying on client assertions.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from enum import Enum
import json
import logging
import os
from pathlib import Path
import sqlite3
import threading
from typing import Any, Callable, Dict, List, Optional, Tuple
import uuid

from pydantic import BaseModel, Field

from sunday.cognition.outcome_verifier import VerificationStatus
from sunday.core.audit import redact_secrets

logger = logging.getLogger("sunday.core.execution_events")


class ExecutionStatus(str, Enum):
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"
    WAITING_APPROVAL = "waiting_approval"
    BLOCKED = "blocked"
    PARTIAL = "partial"


class FailureCategory(str, Enum):
    NONE = "none"
    VERIFICATION_FAILED = "verification_failed"
    PERMISSION_DENIED = "permission_denied"
    APPROVAL_REQUIRED = "approval_required"
    VALIDATION_ERROR = "validation_error"
    TIMEOUT = "timeout"
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"
    NON_ZERO_EXIT = "non_zero_exit"
    SANDBOX_UNAVAILABLE = "sandbox_unavailable"
    TOOL_ERROR = "tool_error"
    INVALID_RECOMMENDATION = "invalid_recommendation"
    UNKNOWN = "unknown"


class ExecutionEvent(BaseModel):
    """Canonical server-derived execution & verification outcome event."""

    event_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    schema_version: str = Field(default="1.0")
    account_id: str = Field(default="default")
    owner_id: Optional[str] = Field(default=None)
    task_id: Optional[str] = Field(default=None)
    correlation_id: Optional[str] = Field(default=None)
    invocation_id: Optional[str] = Field(default=None)
    experiment_id: Optional[str] = Field(default=None)
    capability_id: Optional[str] = Field(default=None)
    tool_id: Optional[str] = Field(default=None)
    tool_version: Optional[str] = Field(default=None)
    model_provider: Optional[str] = Field(default=None)
    model_name: Optional[str] = Field(default=None)
    execution_mode: str = Field(default="local")
    started_at: Optional[datetime] = Field(default=None)
    completed_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    duration_ms: float = Field(default=0.0, ge=0.0)
    execution_status: ExecutionStatus = Field(default=ExecutionStatus.FAILED)
    verification_status: VerificationStatus = Field(default=VerificationStatus.NOT_VERIFIED)
    failure_category: FailureCategory = Field(default=FailureCategory.NONE)
    retry_count: int = Field(default=0, ge=0)
    approval_outcome: str = Field(default="not_required")
    evidence_references: List[str] = Field(default_factory=list)
    source_component: str = Field(default="unknown")
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

    def redacted_copy(self) -> "ExecutionEvent":
        clean_refs = [str(redact_secrets(r) or "")[:240] for r in self.evidence_references[:20]]
        return self.model_copy(update={"evidence_references": clean_refs})


class UserFeedbackEvent(BaseModel):
    """User-submitted feedback signal, kept strictly separate from authoritative ExecutionEvent."""

    feedback_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    account_id: str = Field(default="default")
    task_id: Optional[str] = Field(default=None)
    skill_id: Optional[str] = Field(default=None)
    skill_version: Optional[str] = Field(default=None)
    helpful: Optional[bool] = Field(default=None)
    rating: Optional[int] = Field(default=None, ge=1, le=5)
    comment: str = Field(default="")
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class ExecutionEventRepository:
    """Thread-safe, idempotent SQLite WAL repository for canonical execution events."""

    def __init__(
        self,
        db_path: Optional[str | Path] = None,
        *,
        retention_days: int = 90,
    ) -> None:
        raw = db_path or os.environ.get("SUNDAY_EXECUTION_EVENTS_DB") or (
            Path(__file__).resolve().parents[3] / "sunday_execution_events.db"
        )
        self.db_path = Path(raw)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.retention_days = int(retention_days)
        self._lock = threading.RLock()
        self._written_count = 0
        self._duplicate_count = 0
        self._failed_count = 0
        self._replayed_count = 0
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
                    CREATE TABLE IF NOT EXISTS execution_events (
                        event_id TEXT PRIMARY KEY,
                        schema_version TEXT NOT NULL,
                        account_id TEXT NOT NULL,
                        owner_id TEXT,
                        task_id TEXT,
                        correlation_id TEXT,
                        invocation_id TEXT,
                        experiment_id TEXT,
                        capability_id TEXT,
                        tool_id TEXT,
                        tool_version TEXT,
                        model_provider TEXT,
                        model_name TEXT,
                        execution_mode TEXT NOT NULL,
                        started_at TEXT,
                        completed_at TEXT NOT NULL,
                        duration_ms REAL NOT NULL DEFAULT 0.0,
                        execution_status TEXT NOT NULL,
                        verification_status TEXT NOT NULL,
                        failure_category TEXT NOT NULL,
                        retry_count INTEGER NOT NULL DEFAULT 0,
                        approval_outcome TEXT NOT NULL,
                        evidence_references_json TEXT NOT NULL DEFAULT '[]',
                        source_component TEXT NOT NULL,
                        created_at TEXT NOT NULL
                    )
                    """
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS ix_exec_events_account_cap ON execution_events(account_id, capability_id, completed_at)"
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS ix_exec_events_task ON execution_events(task_id)"
                )
                conn.execute(
                    """
                    CREATE UNIQUE INDEX IF NOT EXISTS uq_exec_events_source_invocation
                    ON execution_events(source_component, invocation_id)
                    WHERE invocation_id IS NOT NULL AND invocation_id != ''
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS user_feedback_events (
                        feedback_id TEXT PRIMARY KEY,
                        account_id TEXT NOT NULL,
                        task_id TEXT,
                        skill_id TEXT,
                        skill_version TEXT,
                        helpful INTEGER,
                        rating INTEGER,
                        comment TEXT NOT NULL DEFAULT '',
                        created_at TEXT NOT NULL
                    )
                    """
                )
                conn.commit()

    def append_idempotent(self, event: ExecutionEvent) -> Tuple[ExecutionEvent, bool]:
        """Persist event idempotently by event_id and (source_component, invocation_id).

        Returns (stored_event, inserted_new).
        """
        clean = event.redacted_copy()
        with self._lock:
            try:
                with self._connect() as conn:
                    if clean.invocation_id:
                        existing = conn.execute(
                            """
                            SELECT * FROM execution_events
                            WHERE event_id = ? OR (source_component = ? AND invocation_id = ?)
                            LIMIT 1
                            """,
                            (clean.event_id, clean.source_component, clean.invocation_id),
                        ).fetchone()
                    else:
                        existing = conn.execute(
                            "SELECT * FROM execution_events WHERE event_id = ? LIMIT 1",
                            (clean.event_id,),
                        ).fetchone()
                    if existing is not None:
                        self._duplicate_count += 1
                        return self._row_to_event(existing), False

                    conn.execute(
                        """
                        INSERT INTO execution_events (
                            event_id, schema_version, account_id, owner_id, task_id, correlation_id,
                            invocation_id, experiment_id, capability_id, tool_id, tool_version,
                            model_provider, model_name, execution_mode, started_at, completed_at,
                            duration_ms, execution_status, verification_status, failure_category,
                            retry_count, approval_outcome, evidence_references_json,
                            source_component, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            clean.event_id,
                            clean.schema_version,
                            clean.account_id,
                            clean.owner_id,
                            clean.task_id,
                            clean.correlation_id,
                            clean.invocation_id,
                            clean.experiment_id,
                            clean.capability_id,
                            clean.tool_id,
                            clean.tool_version,
                            clean.model_provider,
                            clean.model_name,
                            clean.execution_mode,
                            clean.started_at.isoformat() if clean.started_at else None,
                            clean.completed_at.isoformat(),
                            float(clean.duration_ms),
                            clean.execution_status.value,
                            clean.verification_status.value,
                            clean.failure_category.value,
                            int(clean.retry_count),
                            clean.approval_outcome,
                            json.dumps(clean.evidence_references, ensure_ascii=False),
                            clean.source_component,
                            clean.created_at.isoformat(),
                        ),
                    )
                    conn.commit()
                    self._written_count += 1
                    return clean, True
            except Exception:
                self._failed_count += 1
                raise

    def record_user_feedback(self, fb: UserFeedbackEvent) -> UserFeedbackEvent:
        clean_comment = str(redact_secrets(fb.comment) or "")[:1000]
        with self._lock:
            with self._connect() as conn:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO user_feedback_events (
                        feedback_id, account_id, task_id, skill_id, skill_version,
                        helpful, rating, comment, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        fb.feedback_id,
                        fb.account_id,
                        fb.task_id,
                        fb.skill_id,
                        fb.skill_version,
                        None if fb.helpful is None else int(bool(fb.helpful)),
                        fb.rating,
                        clean_comment,
                        fb.created_at.isoformat(),
                    ),
                )
                conn.commit()
        return fb.model_copy(update={"comment": clean_comment})

    @staticmethod
    def _row_to_event(row: sqlite3.Row) -> ExecutionEvent:
        return ExecutionEvent(
            event_id=row["event_id"],
            schema_version=row["schema_version"],
            account_id=row["account_id"],
            owner_id=row["owner_id"],
            task_id=row["task_id"],
            correlation_id=row["correlation_id"],
            invocation_id=row["invocation_id"],
            experiment_id=row["experiment_id"],
            capability_id=row["capability_id"],
            tool_id=row["tool_id"],
            tool_version=row["tool_version"],
            model_provider=row["model_provider"],
            model_name=row["model_name"],
            execution_mode=row["execution_mode"],
            started_at=datetime.fromisoformat(row["started_at"]) if row["started_at"] else None,
            completed_at=datetime.fromisoformat(row["completed_at"]),
            duration_ms=float(row["duration_ms"]),
            execution_status=ExecutionStatus(row["execution_status"]),
            verification_status=VerificationStatus(row["verification_status"]),
            failure_category=FailureCategory(row["failure_category"]),
            retry_count=int(row["retry_count"]),
            approval_outcome=row["approval_outcome"],
            evidence_references=json.loads(row["evidence_references_json"] or "[]"),
            source_component=row["source_component"],
            created_at=datetime.fromisoformat(row["created_at"]),
        )

    def query(
        self,
        *,
        account_id: Optional[str] = None,
        capability_id: Optional[str] = None,
        task_id: Optional[str] = None,
        since: Optional[datetime] = None,
        limit: int = 200,
    ) -> List[ExecutionEvent]:
        clauses: List[str] = []
        params: List[Any] = []
        if account_id is not None:
            clauses.append("account_id = ?")
            params.append(str(account_id))
        if capability_id is not None:
            clauses.append("capability_id = ?")
            params.append(str(capability_id))
        if task_id is not None:
            clauses.append("task_id = ?")
            params.append(str(task_id))
        if since is not None:
            clauses.append("completed_at >= ?")
            params.append(since.isoformat())
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(max(1, int(limit)))
        with self._lock:
            with self._connect() as conn:
                rows = conn.execute(
                    f"SELECT * FROM execution_events {where_sql} ORDER BY completed_at DESC LIMIT ?",
                    params,
                ).fetchall()
        return [self._row_to_event(r) for r in rows]

    def replay(
        self,
        *,
        consumer: Callable[[ExecutionEvent], None],
        account_id: Optional[str] = None,
        since: Optional[datetime] = None,
        limit: int = 500,
    ) -> int:
        events = list(reversed(self.query(account_id=account_id, since=since, limit=limit)))
        count = 0
        for ev in events:
            consumer(ev)
            count += 1
        with self._lock:
            self._replayed_count += count
        return count

    def prune_expired(self) -> int:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=self.retention_days)).isoformat()
        with self._lock:
            with self._connect() as conn:
                cur = conn.execute("DELETE FROM execution_events WHERE completed_at < ?", (cutoff,))
                conn.commit()
                return cur.rowcount

    def get_observability(self) -> Dict[str, Any]:
        with self._lock:
            with self._connect() as conn:
                total = conn.execute("SELECT COUNT(*) FROM execution_events").fetchone()[0]
            return {
                "total_stored": int(total),
                "written_count": self._written_count,
                "duplicate_count": self._duplicate_count,
                "failed_count": self._failed_count,
                "replayed_count": self._replayed_count,
                "retention_days": self.retention_days,
            }


class AuthoritativeOutcomePublisher:
    """Single server-side publisher: persists durably first, then notifies consumers."""

    def __init__(self, repository: Optional[ExecutionEventRepository] = None) -> None:
        self.repository = repository or get_execution_event_repository()
        self._lock = threading.RLock()
        self._consumers: List[Callable[[ExecutionEvent], None]] = []

    def subscribe(self, consumer: Callable[[ExecutionEvent], None]) -> None:
        with self._lock:
            if consumer not in self._consumers:
                self._consumers.append(consumer)

    def publish(self, event: ExecutionEvent) -> Tuple[ExecutionEvent, bool]:
        """Persist durably first; only notify downstream consumers if newly persisted."""
        stored, inserted = self.repository.append_idempotent(event)
        if not inserted:
            return stored, False
        with self._lock:
            consumers = list(self._consumers)
        for cb in consumers:
            try:
                cb(stored)
            except Exception as exc:
                logger.warning("Downstream outcome consumer error: %s", exc)
        return stored, True


_default_repo: Optional[ExecutionEventRepository] = None
_default_publisher: Optional[AuthoritativeOutcomePublisher] = None


def get_execution_event_repository() -> ExecutionEventRepository:
    global _default_repo
    if _default_repo is None:
        _default_repo = ExecutionEventRepository()
    return _default_repo


def get_outcome_publisher() -> AuthoritativeOutcomePublisher:
    global _default_publisher
    if _default_publisher is None:
        _default_publisher = AuthoritativeOutcomePublisher(get_execution_event_repository())
    return _default_publisher


def reset_execution_events() -> None:
    global _default_repo, _default_publisher
    _default_repo = None
    _default_publisher = None
