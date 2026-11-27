"""Domain models and proposal hashing for Phase 10 Scheduler & Proactive Tasks."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
import hashlib
import json
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator


class ScheduleKind(str, Enum):
    ONCE = "once"
    RECURRING = "recurring"
    REMINDER = "reminder"
    EVENT = "event"
    DEPENDENT = "dependent"


class ScheduleStatus(str, Enum):
    ACTIVE = "active"
    PAUSED = "paused"
    CANCELLED = "cancelled"
    COMPLETED = "completed"
    WAITING_APPROVAL = "waiting_approval"
    FAILED = "failed"


class MisfirePolicy(str, Enum):
    SKIP = "skip"
    RUN_ONCE = "run_once"
    ASK_USER = "ask_user"


class OfflineDevicePolicy(str, Enum):
    SKIP = "skip"
    DEFER = "defer"
    NOTIFY = "notify"


class ScheduleRunStatus(str, Enum):
    CLAIMED = "claimed"
    DISPATCHED = "dispatched"
    COMPLETED = "completed"
    FAILED = "failed"
    SKIPPED = "skipped"
    DEFERRED = "deferred"
    WAITING_APPROVAL = "waiting_approval"


class RetryPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")
    max_retries: int = Field(default=2, ge=0, le=10)
    backoff_seconds: int = Field(default=60, ge=1, le=86400)
    notify_on_failure: bool = Field(default=True)


def compute_schedule_proposal_hash(
    *,
    user_request: str,
    task_type: str,
    skill_id: Optional[str],
    target_device_id: Optional[str],
    permission_policy_ref: str,
) -> str:
    """Compute canonical SHA-256 digest binding a schedule to its approved target & scope."""
    canonical = json.dumps(
        {
            "user_request": (user_request or "").strip(),
            "task_type": (task_type or "automation").strip().lower(),
            "skill_id": skill_id or None,
            "target_device_id": str(target_device_id) if target_device_id else None,
            "permission_policy_ref": (permission_policy_ref or "restricted").strip().lower(),
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class ScheduleCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., min_length=1, max_length=200)
    description: str = Field(default="", max_length=2000)
    schedule_kind: ScheduleKind = Field(default=ScheduleKind.ONCE)
    user_request: str = Field(..., min_length=1, max_length=4000)
    task_type: str = Field(default="automation", max_length=64)
    skill_id: Optional[str] = Field(default=None, max_length=128)
    target_device_id: Optional[str] = Field(default=None, max_length=64)
    timezone: Optional[str] = Field(default=None, max_length=128)
    schedule_rule: str = Field(default="", max_length=255)
    recurrence_rule: Optional[str] = Field(default=None, max_length=255)
    trigger_event_type: Optional[str] = Field(default=None, max_length=128)
    trigger_filter: Dict[str, Any] = Field(default_factory=dict)
    depends_on_task_id: Optional[str] = Field(default=None, max_length=64)
    depends_on_schedule_id: Optional[str] = Field(default=None, max_length=64)
    enabled: bool = Field(default=True)
    retry_policy: RetryPolicy = Field(default_factory=RetryPolicy)
    misfire_policy: MisfirePolicy = Field(default=MisfirePolicy.SKIP)
    offline_device_policy: OfflineDevicePolicy = Field(default=OfflineDevicePolicy.DEFER)
    permission_policy_ref: str = Field(default="restricted", max_length=128)
    approval_expires_at: Optional[datetime] = Field(default=None)
    metadata: Dict[str, Any] = Field(default_factory=dict)

    @field_validator("schedule_kind", mode="before")
    @classmethod
    def _normalize_schedule_kind(cls, v: Any) -> Any:
        if isinstance(v, str) and v.strip().lower() in {"interval", "cron", "daily"}:
            return ScheduleKind.RECURRING.value
        return v


class ScheduleUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Optional[str] = Field(default=None, min_length=1, max_length=200)
    description: Optional[str] = Field(default=None, max_length=2000)
    user_request: Optional[str] = Field(default=None, min_length=1, max_length=4000)
    target_device_id: Optional[str] = Field(default=None, max_length=64)
    timezone: Optional[str] = Field(default=None, max_length=128)
    schedule_rule: Optional[str] = Field(default=None, max_length=255)
    recurrence_rule: Optional[str] = Field(default=None, max_length=255)
    enabled: Optional[bool] = None
    retry_policy: Optional[RetryPolicy] = None
    misfire_policy: Optional[MisfirePolicy] = None
    offline_device_policy: Optional[OfflineDevicePolicy] = None
    permission_policy_ref: Optional[str] = Field(default=None, max_length=128)
    approval_expires_at: Optional[datetime] = None
    reapprove: bool = Field(default=False)


class ScheduleRecord(BaseModel):
    id: str
    account_id: str
    owner_id: str
    name: str
    description: str = ""
    schedule_kind: ScheduleKind
    user_request: str
    task_type: str
    skill_id: Optional[str] = None
    target_device_id: Optional[str] = None
    timezone: str
    schedule_rule: str
    recurrence_rule: Optional[str] = None
    trigger_event_type: Optional[str] = None
    trigger_filter: Dict[str, Any] = Field(default_factory=dict)
    depends_on_task_id: Optional[str] = None
    depends_on_schedule_id: Optional[str] = None
    enabled: bool = True
    status: ScheduleStatus
    next_run_at: Optional[datetime] = None
    last_run_at: Optional[datetime] = None
    last_outcome: Optional[str] = None
    last_error: Optional[str] = None
    retry_policy: RetryPolicy = Field(default_factory=RetryPolicy)
    misfire_policy: MisfirePolicy = MisfirePolicy.SKIP
    offline_device_policy: OfflineDevicePolicy = OfflineDevicePolicy.DEFER
    permission_policy_ref: str = "restricted"
    approval_expires_at: Optional[datetime] = None
    proposal_hash: str = ""
    consecutive_failures: int = 0
    metadata: Dict[str, Any] = Field(default_factory=dict)
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


class ScheduleRunRecord(BaseModel):
    id: str
    schedule_id: str
    account_id: str
    idempotency_key: str
    scheduled_for: datetime
    attempt: int = 1
    status: ScheduleRunStatus
    task_id: Optional[str] = None
    outcome: Optional[str] = None
    error: Optional[str] = None
    started_at: Optional[datetime] = None
    finished_at: Optional[datetime] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


def utcnow_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)
