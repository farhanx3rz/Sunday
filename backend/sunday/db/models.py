"""SQLAlchemy ORM models.

SQL records are authoritative. Vector and graph indexes are derived
representations, not the primary source of truth.
"""

import uuid
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from sunday.db.connection import Base


def _uuid() -> str:
    return str(uuid.uuid4())


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None), onupdate=lambda: datetime.now(timezone.utc).replace(tzinfo=None), nullable=False
    )


class AppConfig(Base, TimestampMixin):
    __tablename__ = "app_config"

    id: Mapped[str] = mapped_column(PGUUID(as_uuid=False), primary_key=True, default=_uuid)
    key: Mapped[str] = mapped_column(String(255), unique=True, nullable=False, index=True)
    value: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)


class Conversation(Base, TimestampMixin):
    __tablename__ = "conversations"

    id: Mapped[str] = mapped_column(PGUUID(as_uuid=False), primary_key=True, default=_uuid)
    account_id: Mapped[Optional[str]] = mapped_column(PGUUID(as_uuid=False), nullable=True, index=True)
    owner_id: Mapped[Optional[str]] = mapped_column(PGUUID(as_uuid=False), nullable=True, index=True)
    title: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    messages: Mapped[list["Message"]] = relationship(back_populates="conversation", cascade="all, delete-orphan")


class Message(Base, TimestampMixin):
    __tablename__ = "messages"

    id: Mapped[str] = mapped_column(PGUUID(as_uuid=False), primary_key=True, default=_uuid)
    conversation_id: Mapped[str] = mapped_column(
        PGUUID(as_uuid=False), ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    role: Mapped[str] = mapped_column(String(50), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    metadata_json: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
    conversation: Mapped["Conversation"] = relationship(back_populates="messages")


class Task(Base, TimestampMixin):
    __tablename__ = "tasks"

    id: Mapped[str] = mapped_column(PGUUID(as_uuid=False), primary_key=True, default=_uuid)
    user_request: Mapped[str] = mapped_column(Text, nullable=False)
    task_type: Mapped[str] = mapped_column(String(100), nullable=False, default="unknown")
    status: Mapped[str] = mapped_column(String(50), nullable=False, default="created", index=True)
    parent_task_id: Mapped[Optional[str]] = mapped_column(PGUUID(as_uuid=False), nullable=True, index=True)
    result: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    cancelled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    task_metadata: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)

    events: Mapped[list["TaskEvent"]] = relationship(back_populates="task", cascade="all, delete-orphan")


class TaskEvent(Base, TimestampMixin):
    __tablename__ = "task_events"

    id: Mapped[str] = mapped_column(PGUUID(as_uuid=False), primary_key=True, default=_uuid)
    task_id: Mapped[str] = mapped_column(
        PGUUID(as_uuid=False), ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False, index=True
    )
    event_type: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    payload: Mapped[str] = mapped_column(Text, default="{}", nullable=False)

    task: Mapped["Task"] = relationship(back_populates="events")


class ModelConfig(Base, TimestampMixin):
    __tablename__ = "model_configs"

    id: Mapped[str] = mapped_column(PGUUID(as_uuid=False), primary_key=True, default=_uuid)
    provider: Mapped[str] = mapped_column(String(100), nullable=False)
    model_id: Mapped[str] = mapped_column(String(255), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    config: Mapped[str] = mapped_column(Text, default="{}", nullable=False)


class ProviderConfig(Base, TimestampMixin):
    __tablename__ = "provider_configs"

    id: Mapped[str] = mapped_column(PGUUID(as_uuid=False), primary_key=True, default=_uuid)
    name: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    base_url: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)


class AuditEvent(Base, TimestampMixin):
    __tablename__ = "audit_events"

    id: Mapped[str] = mapped_column(PGUUID(as_uuid=False), primary_key=True, default=_uuid)
    event_type: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    actor: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    target: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    action: Mapped[str] = mapped_column(String(100), nullable=False)
    outcome: Mapped[str] = mapped_column(String(50), nullable=False)
    details: Mapped[str] = mapped_column(Text, default="{}", nullable=False)


class ApiToken(Base, TimestampMixin):
    """Persistent API token registry record."""
    __tablename__ = "api_tokens"

    # Migration 0003 deliberately used a portable VARCHAR(36) primary key.
    # Keep the ORM aligned so PostgreSQL does not bind UUID values to a text
    # comparison when updating authentication usage metadata.
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    client_identity: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    scope: Mapped[str] = mapped_column(String(255), default="desktop", nullable=False)
    expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    revoked: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    revoked_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    last_used_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    use_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    # Multi-device support — added in migration 0004
    device_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True)
    device_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)


class PairingCode(Base):
    """Single-use pairing code for secure first-time device provisioning.

    Only the hash is stored; plaintext is displayed to the operator
    through the backend startup log and never persisted.
    """
    __tablename__ = "pairing_codes"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    code_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    consumed: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    consumed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    client_ip: Mapped[Optional[str]] = mapped_column(String(45), nullable=True)


# Phase 0.5 cloud-authoritative device dispatch records.  The PC worker keeps
# only an encrypted bounded cache; it never writes these canonical records.
class Device(Base, TimestampMixin):
    __tablename__ = "devices"
    id: Mapped[str] = mapped_column(PGUUID(as_uuid=False), primary_key=True, default=_uuid)
    account_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    credential_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    credential_epoch: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    credential_expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    revoked: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    revoked_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    last_seen_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    worker_version: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    os_version: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    session_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    interactive_session: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)


class DeviceCapability(Base, TimestampMixin):
    __tablename__ = "device_capabilities"
    __table_args__ = (UniqueConstraint("device_id", "capability_id", name="uq_device_capability"),)
    id: Mapped[str] = mapped_column(PGUUID(as_uuid=False), primary_key=True, default=_uuid)
    device_id: Mapped[str] = mapped_column(PGUUID(as_uuid=False), ForeignKey("devices.id", ondelete="CASCADE"), nullable=False, index=True)
    capability_id: Mapped[str] = mapped_column(String(128), nullable=False)
    healthy: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class DeviceDispatch(Base, TimestampMixin):
    __tablename__ = "device_dispatches"
    __table_args__ = (UniqueConstraint("device_id", "idempotency_key", name="uq_device_dispatch_idempotency"),)
    id: Mapped[str] = mapped_column(PGUUID(as_uuid=False), primary_key=True, default=_uuid)
    account_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    device_id: Mapped[str] = mapped_column(PGUUID(as_uuid=False), ForeignKey("devices.id"), nullable=False, index=True)
    task_id: Mapped[str] = mapped_column(PGUUID(as_uuid=False), ForeignKey("tasks.id"), nullable=False, index=True)
    invocation_id: Mapped[str] = mapped_column(PGUUID(as_uuid=False), nullable=False, unique=True)
    lease_id: Mapped[str] = mapped_column(PGUUID(as_uuid=False), nullable=False, unique=True)
    proposal_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(PGUUID(as_uuid=False), nullable=False)
    state: Mapped[str] = mapped_column(String(32), nullable=False, default="queued", index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    cancellation_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    result_metadata: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    idempotent: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    rejection_reason: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    progress_metadata: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    payload_hash: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    envelope_metadata: Mapped[Optional[str]] = mapped_column(Text, nullable=True)


class DevicePairingChallenge(Base, TimestampMixin):
    """One-time device enrollment challenge; plaintext is never persisted."""
    __tablename__ = "device_pairing_challenges"
    id: Mapped[str] = mapped_column(PGUUID(as_uuid=False), primary_key=True, default=_uuid)
    account_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    secret_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    consumed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)


class DispatchLease(Base, TimestampMixin):
    """Separates lease lifecycle from canonical task status."""
    __tablename__ = "dispatch_leases"
    id: Mapped[str] = mapped_column(PGUUID(as_uuid=False), primary_key=True, default=_uuid)
    dispatch_id: Mapped[str] = mapped_column(PGUUID(as_uuid=False), ForeignKey("device_dispatches.id", ondelete="CASCADE"), unique=True, nullable=False, index=True)
    device_id: Mapped[str] = mapped_column(PGUUID(as_uuid=False), ForeignKey("devices.id", ondelete="CASCADE"), nullable=False, index=True)
    account_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    cancellation_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    acknowledged_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    completed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)


class DispatchReceipt(Base, TimestampMixin):
    """Deduplicates worker acknowledgement/result message IDs."""
    __tablename__ = "dispatch_receipts"
    id: Mapped[str] = mapped_column(PGUUID(as_uuid=False), primary_key=True)
    dispatch_id: Mapped[str] = mapped_column(PGUUID(as_uuid=False), ForeignKey("device_dispatches.id", ondelete="CASCADE"), nullable=False, index=True)
    receipt_type: Mapped[str] = mapped_column(String(16), nullable=False)


# Phase 2 (Milestone 02E): Hash-bound tool approvals & persisted tool invocations.
class ToolApproval(Base, TimestampMixin):
    __tablename__ = "tool_approvals"

    id: Mapped[str] = mapped_column(PGUUID(as_uuid=False), primary_key=True, default=_uuid)
    task_id: Mapped[str] = mapped_column(PGUUID(as_uuid=False), nullable=False, index=True)
    step_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    account_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    owner_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    tool_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    tool_version: Mapped[str] = mapped_column(String(32), nullable=False, default="1")
    arguments_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    target_binding: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    proposal_hash: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    bound_hash: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending", index=True)
    reason: Mapped[str] = mapped_column(Text, nullable=False, default="")
    approved_by: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    approved_from_client: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    approval_receipt: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    one_time_use: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    decided_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    consumed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)


class ToolInvocation(Base, TimestampMixin):
    __tablename__ = "tool_invocations"
    __table_args__ = (
        UniqueConstraint("task_id", "step_id", "idempotency_key", name="uq_tool_invocation_idempotency"),
    )

    id: Mapped[str] = mapped_column(PGUUID(as_uuid=False), primary_key=True, default=_uuid)
    task_id: Mapped[str] = mapped_column(PGUUID(as_uuid=False), nullable=False, index=True)
    step_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    account_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    owner_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    tool_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    tool_version: Mapped[str] = mapped_column(String(32), nullable=False, default="1")
    execution_location: Mapped[str] = mapped_column(String(32), nullable=False, default="cloud")
    proposal_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    idempotency_key: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    approval_id: Mapped[Optional[str]] = mapped_column(PGUUID(as_uuid=False), nullable=True)
    device_id: Mapped[Optional[str]] = mapped_column(PGUUID(as_uuid=False), nullable=True)
    dispatch_id: Mapped[Optional[str]] = mapped_column(PGUUID(as_uuid=False), nullable=True)
    lease_id: Mapped[Optional[str]] = mapped_column(PGUUID(as_uuid=False), nullable=True)
    state: Mapped[str] = mapped_column(String(32), nullable=False, default="queued", index=True)
    arguments_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    result_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    summary: Mapped[str] = mapped_column(Text, nullable=False, default="")
    exit_code: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    duration_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    retry_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    verified: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    error_code: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)


# Phase 10 (Milestone 02M): Persistent cloud scheduler & proactive automation records.
class Schedule(Base, TimestampMixin):
    __tablename__ = "schedules"

    id: Mapped[str] = mapped_column(PGUUID(as_uuid=False), primary_key=True, default=_uuid)
    account_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    owner_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    schedule_kind: Mapped[str] = mapped_column(String(32), nullable=False, default="once")
    user_request: Mapped[str] = mapped_column(Text, nullable=False)
    task_type: Mapped[str] = mapped_column(String(64), nullable=False, default="automation")
    skill_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    target_device_id: Mapped[Optional[str]] = mapped_column(PGUUID(as_uuid=False), nullable=True, index=True)
    timezone: Mapped[str] = mapped_column(String(128), nullable=False, default="UTC")
    schedule_rule: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    recurrence_rule: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    trigger_event_type: Mapped[Optional[str]] = mapped_column(String(128), nullable=True, index=True)
    trigger_filter_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    depends_on_task_id: Mapped[Optional[str]] = mapped_column(PGUUID(as_uuid=False), nullable=True, index=True)
    depends_on_schedule_id: Mapped[Optional[str]] = mapped_column(PGUUID(as_uuid=False), nullable=True, index=True)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, index=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active", index=True)
    next_run_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True, index=True)
    last_run_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    last_outcome: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    last_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    retry_policy_json: Mapped[str] = mapped_column(
        Text, nullable=False, default='{"max_retries":2,"backoff_seconds":60}'
    )
    misfire_policy: Mapped[str] = mapped_column(String(32), nullable=False, default="skip")
    offline_device_policy: Mapped[str] = mapped_column(String(32), nullable=False, default="defer")
    permission_policy_ref: Mapped[str] = mapped_column(String(128), nullable=False, default="restricted")
    approval_expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    proposal_hash: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    consecutive_failures: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    metadata_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")


class ScheduleRun(Base, TimestampMixin):
    __tablename__ = "schedule_runs"
    __table_args__ = (
        UniqueConstraint("idempotency_key", name="uq_schedule_runs_idempotency_key"),
    )

    id: Mapped[str] = mapped_column(PGUUID(as_uuid=False), primary_key=True, default=_uuid)
    schedule_id: Mapped[str] = mapped_column(
        PGUUID(as_uuid=False), ForeignKey("schedules.id", ondelete="CASCADE"), nullable=False, index=True
    )
    account_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    scheduled_for: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    attempt: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="claimed", index=True)
    task_id: Mapped[Optional[str]] = mapped_column(PGUUID(as_uuid=False), nullable=True, index=True)
    outcome: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    started_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)


# Phase 9 (Milestone 02L): Declarative, versioned, broker-gated skills & workflows.
class Skill(Base, TimestampMixin):
    __tablename__ = "skills"
    __table_args__ = (
        UniqueConstraint("account_id", "skill_id", "version", name="uq_skills_account_skill_version"),
    )

    id: Mapped[str] = mapped_column(PGUUID(as_uuid=False), primary_key=True, default=_uuid)
    account_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    owner_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    skill_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    version: Mapped[str] = mapped_column(String(32), nullable=False, default="1.0.0")
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    source: Mapped[str] = mapped_column(String(32), nullable=False, default="user")
    trust_state: Mapped[str] = mapped_column(String(32), nullable=False, default="untrusted", index=True)
    lifecycle_state: Mapped[str] = mapped_column(String(32), nullable=False, default="discovered", index=True)
    definition_json: Mapped[str] = mapped_column(Text, nullable=False)
    integrity_hash: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, index=True)
    execution_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_executed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    last_reviewed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    last_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)


class ExecutionEventModel(Base):
    """Canonical server-derived execution & verification outcome event."""

    __tablename__ = "execution_events"
    __table_args__ = (
        UniqueConstraint("source_component", "invocation_id", name="uq_exec_events_source_inv"),
    )

    event_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    schema_version: Mapped[str] = mapped_column(String(16), nullable=False, default="1.0")
    account_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    owner_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    task_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, index=True)
    correlation_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, index=True)
    invocation_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    experiment_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    capability_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True, index=True)
    tool_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    tool_version: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    model_provider: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    model_name: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    execution_mode: Mapped[str] = mapped_column(String(32), nullable=False, default="local")
    started_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    completed_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=_utcnow)
    duration_ms: Mapped[float] = mapped_column(nullable=False, default=0.0)
    execution_status: Mapped[str] = mapped_column(String(32), nullable=False)
    verification_status: Mapped[str] = mapped_column(String(32), nullable=False, default="not_verified")
    failure_category: Mapped[str] = mapped_column(String(64), nullable=False, default="none")
    retry_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    approval_outcome: Mapped[str] = mapped_column(String(32), nullable=False, default="not_required")
    evidence_references_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    source_component: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=_utcnow)


class SkillLearningStatModel(Base):
    """Durable account- and version-scoped skill execution statistics."""

    __tablename__ = "skill_learning_stats"

    account_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    skill_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    skill_version: Mapped[str] = mapped_column(String(32), primary_key=True)
    runs: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    successes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    failures: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    verified_passes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    not_verified_runs: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    total_latency_ms: Mapped[float] = mapped_column(nullable=False, default=0.0)
    avg_latency_ms: Mapped[float] = mapped_column(nullable=False, default=0.0)
    success_rate: Mapped[Optional[float]] = mapped_column(nullable=True)
    failure_categories_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    recent_errors_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    feedback_notes_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=_utcnow)


class CodingWorkspaceModel(Base, TimestampMixin):
    """Durable coding orchestrator workspace session metadata."""

    __tablename__ = "coding_workspaces"

    workspace_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    account_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    repo_path: Mapped[str] = mapped_column(Text, nullable=False)
    sandbox_mode: Mapped[str] = mapped_column(String(32), nullable=False, default="governed_local")
    session_json: Mapped[str] = mapped_column(Text, nullable=False)


class CodingDispatchReceiptModel(Base):
    """Durable idempotency receipt for coding orchestrator dispatches."""

    __tablename__ = "coding_dispatch_receipts"

    workspace_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    request_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    account_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    receipt_json: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=_utcnow)


from sunday.memory.models import (
    CapabilityEvent,
    MemoryAccessEvent,
    MemoryEmbedding,
    MemoryItem,
    MemoryRelation,
    MemoryStatus,
    MemoryType,
    PersonalProfileRecord,
    VectorType,
)

__all__ = [
    "TimestampMixin",
    "AppConfig",
    "Conversation",
    "Message",
    "Task",
    "TaskEvent",
    "ModelConfig",
    "ProviderConfig",
    "AuditEvent",
    "ApiToken",
    "PairingCode",
    "Device",
    "DeviceCapability",
    "DeviceDispatch",
    "DevicePairingChallenge",
    "DispatchLease",
    "DispatchReceipt",
    "ToolApproval",
    "ToolInvocation",
    "Schedule",
    "ScheduleRun",
    "Skill",
    "ExecutionEventModel",
    "SkillLearningStatModel",
    "CodingWorkspaceModel",
    "CodingDispatchReceiptModel",
    "MemoryItem",
    "MemoryEmbedding",
    "MemoryRelation",
    "MemoryAccessEvent",
    "MemoryType",
    "MemoryStatus",
    "PersonalProfileRecord",
    "CapabilityEvent",
    "VectorType",
]

