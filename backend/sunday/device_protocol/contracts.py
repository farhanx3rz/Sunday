"""Strict wire contracts for the outbound-only device channel.

These messages deliberately contain no executable payload.  A worker can only
receive an allowlisted tool id with validated JSON arguments and a short lease.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator

PROTOCOL_VERSION = "1.0"
ALLOWED_FIXTURE_TOOLS = {"worker.diagnostics"}
MOBILE_NODE_CAPABILITIES = frozenset({"mobile.notify", "mobile.share_intake", "mobile.clipboard_handoff"})
ALLOWED_PROTOCOL_TOOLS = set(ALLOWED_FIXTURE_TOOLS) | set(MOBILE_NODE_CAPABILITIES)
MAX_ARGUMENT_BYTES = 16 * 1024


def register_protocol_tool(tool_id: str) -> None:
    """Allowlist a registered paired_device tool ID in the device wire protocol."""
    if tool_id and tool_id.strip():
        ALLOWED_PROTOCOL_TOOLS.add(tool_id.strip())


class ProtocolMessage(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    protocol_version: Literal["1.0"] = PROTOCOL_VERSION
    message_id: UUID = Field(default_factory=uuid4)
    correlation_id: UUID
    issued_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class CapabilityStatus(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    capability: str = Field(..., min_length=1, max_length=128)
    healthy: bool = True
    version: str = Field(default="1", min_length=1, max_length=32)
    details: dict[str, Any] = Field(default_factory=dict)


class DeviceEnvironment(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    os_name: str = Field(default="windows", min_length=1, max_length=64)
    user_home: str = Field(..., min_length=1, max_length=512)
    desktop: str | None = Field(default=None, max_length=512)
    downloads: str | None = Field(default=None, max_length=512)
    documents: str | None = Field(default=None, max_length=512)
    cwd: str | None = Field(default=None, max_length=512)
    drives: list[str] = Field(default_factory=list, max_length=32)


class DeviceHello(ProtocolMessage):
    message_type: Literal["device.hello"] = "device.hello"
    device_id: UUID
    credential_epoch: int = Field(ge=1)
    worker_version: str = Field(min_length=1, max_length=64)
    os_version: str = Field(default="windows", min_length=1, max_length=128)
    session_id: int | None = Field(default=None, ge=0)
    interactive_session: bool = Field(default=True)
    capabilities: list[str] = Field(default_factory=lambda: ["worker.diagnostics"], max_length=128)
    environment: DeviceEnvironment | None = None


class DeviceHeartbeat(ProtocolMessage):
    message_type: Literal["device.heartbeat"] = "device.heartbeat"
    device_id: UUID
    credential_epoch: int = Field(ge=1)
    capabilities: list[str] = Field(default_factory=list, max_length=128)
    active_invocation_ids: list[UUID] = Field(default_factory=list, max_length=16)


class DeviceTaskEnvelope(ProtocolMessage):
    message_type: Literal["device.task"] = "device.task"
    schema_version: str = Field(default="1.0", min_length=1, max_length=16)
    account_id: UUID
    device_id: UUID
    dispatch_id: UUID
    lease_id: UUID
    task_id: UUID
    invocation_id: UUID
    tool_id: str = Field(default="worker.diagnostics", min_length=1, max_length=128)
    tool_version: str = Field(default="1", min_length=1, max_length=32)
    arguments: dict[str, Any] = Field(default_factory=dict)
    proposal_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    idempotency_key: UUID
    credential_epoch: int = Field(ge=1)
    expires_at: datetime
    deadline: datetime | None = None
    cancellation_version: int = Field(ge=1)
    target_binding: str = Field(default="local:diagnostics", min_length=1, max_length=255)
    approval_receipt: str | None = Field(default=None, max_length=255)
    required_capability: str = Field(default="worker.diagnostics", min_length=1, max_length=128)
    data_classification: Literal["public", "internal", "sensitive", "private"] = "internal"
    idempotent: bool = True
    autonomy_mode: Literal["restricted", "full_autonomy"] = "restricted"

    @field_validator("tool_id", "required_capability")
    @classmethod
    def check_allowlisted_tool(cls, value: str) -> str:
        if value not in ALLOWED_PROTOCOL_TOOLS:
            raise ValueError(f"tool '{value}' is not allowlisted for paired_device execution")
        return value

    @field_validator("arguments")
    @classmethod
    def bound_arguments(cls, value: dict[str, Any]) -> dict[str, Any]:
        import json
        if len(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()) > MAX_ARGUMENT_BYTES:
            raise ValueError("arguments exceed protocol size limit")
        return value


class DeviceTaskAck(ProtocolMessage):
    message_type: Literal["device.ack"] = "device.ack"
    device_id: UUID
    dispatch_id: UUID
    lease_id: UUID
    invocation_id: UUID


class DeviceTaskProgress(ProtocolMessage):
    message_type: Literal["device.progress"] = "device.progress"
    device_id: UUID
    dispatch_id: UUID
    lease_id: UUID
    invocation_id: UUID
    stage: str = Field(..., min_length=1, max_length=64)
    percent: int = Field(default=0, ge=0, le=100)
    detail: str = Field(default="", max_length=512)


class DeviceTaskResult(ProtocolMessage):
    message_type: Literal["device.result"] = "device.result"
    device_id: UUID
    dispatch_id: UUID
    lease_id: UUID
    invocation_id: UUID
    success: bool
    summary: str = Field(max_length=1024)
    evidence: dict[str, Any] = Field(default_factory=dict)


class DeviceResultAck(ProtocolMessage):
    message_type: Literal["device.result_ack"] = "device.result_ack"
    device_id: UUID
    dispatch_id: UUID
    lease_id: UUID
    invocation_id: UUID
    result_message_id: UUID


class DeviceTaskReject(ProtocolMessage):
    message_type: Literal["device.reject"] = "device.reject"
    device_id: UUID
    dispatch_id: UUID
    lease_id: UUID
    invocation_id: UUID
    reason: str = Field(max_length=256)


class DeviceCancel(ProtocolMessage):
    message_type: Literal["device.cancel"] = "device.cancel"
    device_id: UUID
    dispatch_id: UUID
    lease_id: UUID
    invocation_id: UUID
    cancellation_version: int = Field(ge=1)
    reason: str = Field(default="user_cancelled", max_length=256)


class DeviceCapabilityReport(ProtocolMessage):
    message_type: Literal["device.capability_report"] = "device.capability_report"
    device_id: UUID
    credential_epoch: int = Field(ge=1)
    worker_version: str = Field(min_length=1, max_length=64)
    os_version: str = Field(default="windows", min_length=1, max_length=128)
    session_id: int | None = Field(default=None, ge=0)
    interactive_session: bool = Field(default=True)
    capabilities: list[CapabilityStatus] = Field(default_factory=list, max_length=128)


class DeviceStreamSignal(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    message_type: Literal["device.stream_signal"] = "device.stream_signal"
    protocol_version: Literal["1.0"] = PROTOCOL_VERSION
    request_id: str = Field(..., min_length=1, max_length=128)
    device_id: UUID
    action: Literal["status", "offer", "session_diag", "session_update", "session_close", "control_state", "stop"]
    payload: dict[str, Any] = Field(default_factory=dict)


class DeviceStreamSignalReply(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    message_type: Literal["device.stream_signal_reply"] = "device.stream_signal_reply"
    protocol_version: Literal["1.0"] = PROTOCOL_VERSION
    request_id: str = Field(..., min_length=1, max_length=128)
    device_id: UUID
    ok: bool = True
    status_code: int = Field(default=200, ge=100, le=599)
    data: dict[str, Any] = Field(default_factory=dict)
    error: str | None = Field(default=None, max_length=1024)


DeviceInboundMessage = (
    DeviceHello
    | DeviceHeartbeat
    | DeviceTaskAck
    | DeviceTaskProgress
    | DeviceTaskResult
    | DeviceTaskReject
    | DeviceCapabilityReport
    | DeviceStreamSignalReply
)

_INBOUND_PARSERS: dict[str, type[ProtocolMessage]] = {
    "device.hello": DeviceHello,
    "device.heartbeat": DeviceHeartbeat,
    "device.ack": DeviceTaskAck,
    "device.progress": DeviceTaskProgress,
    "device.result": DeviceTaskResult,
    "device.reject": DeviceTaskReject,
    "device.capability_report": DeviceCapabilityReport,
}


def parse_inbound_device_message(payload: dict[str, Any]) -> ProtocolMessage | DeviceStreamSignalReply:
    """Validate an untrusted worker-to-cloud message against closed protocol contracts."""
    kind = payload.get("message_type")
    if kind == "device.stream_signal_reply":
        return DeviceStreamSignalReply.model_validate(payload)
    model = _INBOUND_PARSERS.get(str(kind))
    if model is None:
        raise ValueError(f"unsupported device message: {kind!r}")
    return model.model_validate(payload)


def export_protocol_schemas() -> dict[str, dict[str, Any]]:
    """Return JSON schemas for all versioned Cloud<->Worker protocol contracts."""
    models = (
        DeviceEnvironment,
        DeviceHello,
        DeviceHeartbeat,
        DeviceTaskEnvelope,
        DeviceTaskAck,
        DeviceTaskProgress,
        DeviceTaskResult,
        DeviceResultAck,
        DeviceTaskReject,
        DeviceCancel,
        DeviceCapabilityReport,
        DeviceStreamSignal,
        DeviceStreamSignalReply,
    )
    return {model.__name__: model.model_json_schema() for model in models}
