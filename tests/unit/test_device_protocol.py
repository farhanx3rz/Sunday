from datetime import datetime, timedelta, timezone
from uuid import uuid4
import pytest
from pydantic import ValidationError

from sunday.device_protocol.contracts import (
    ALLOWED_FIXTURE_TOOLS,
    CapabilityStatus,
    DeviceCapabilityReport,
    DeviceTaskEnvelope,
    DeviceTaskProgress,
    export_protocol_schemas,
    parse_inbound_device_message,
)


def envelope(**overrides):
    data = dict(correlation_id=uuid4(), account_id=uuid4(), device_id=uuid4(), dispatch_id=uuid4(), lease_id=uuid4(), task_id=uuid4(), invocation_id=uuid4(), proposal_hash="a" * 64, idempotency_key=uuid4(), credential_epoch=1, expires_at=datetime.now(timezone.utc) + timedelta(minutes=1), cancellation_version=1)
    data.update(overrides)
    return DeviceTaskEnvelope(**data)


def test_protocol_rejects_unknown_fields_and_versions():
    with pytest.raises(ValidationError): envelope(protocol_version="2.0")
    with pytest.raises(ValidationError): envelope(untrusted_payload="shell")


def test_protocol_rejects_unregistered_tool():
    with pytest.raises(ValidationError): envelope(tool_id="shell.execute")
    with pytest.raises(ValidationError): envelope(required_capability="shell.execute")


def test_protocol_progress_capability_report_and_schema_export():
    assert ALLOWED_FIXTURE_TOOLS == {"worker.diagnostics"}
    env = envelope(target_binding="local:diagnostics", approval_receipt="appr-1", idempotent=False)
    assert env.idempotent is False
    assert env.approval_receipt == "appr-1"

    progress = parse_inbound_device_message({
        "correlation_id": str(uuid4()),
        "message_type": "device.progress",
        "device_id": str(uuid4()),
        "dispatch_id": str(uuid4()),
        "lease_id": str(uuid4()),
        "invocation_id": str(uuid4()),
        "stage": "running",
        "percent": 50,
        "detail": "collecting diagnostics",
    })
    assert isinstance(progress, DeviceTaskProgress)
    assert progress.percent == 50

    cap = parse_inbound_device_message({
        "correlation_id": str(uuid4()),
        "message_type": "device.capability_report",
        "device_id": str(uuid4()),
        "credential_epoch": 1,
        "worker_version": "0.2.0",
        "os_version": "Windows-11",
        "session_id": 1,
        "interactive_session": True,
        "capabilities": [CapabilityStatus(capability="worker.diagnostics", healthy=True).model_dump()],
    })
    assert isinstance(cap, DeviceCapabilityReport)
    schemas = export_protocol_schemas()
    for name in (
        "DeviceHello",
        "DeviceHeartbeat",
        "DeviceTaskEnvelope",
        "DeviceTaskAck",
        "DeviceTaskProgress",
        "DeviceTaskResult",
        "DeviceTaskReject",
        "DeviceCancel",
        "DeviceCapabilityReport",
    ):
        assert name in schemas
