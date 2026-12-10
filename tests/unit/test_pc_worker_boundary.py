"""PC worker tests prove the execution boundary remains deliberately narrow."""
import sys
from pathlib import Path

import pytest
from cryptography.fernet import Fernet, InvalidToken

sys.path.insert(0, str(Path(__file__).parents[2] / "apps" / "pc-worker"))

from sunday_worker.cache import DurableEncryptedResultCache, EncryptedResultCache
from sunday_worker.config import WorkerConfig
from sunday_worker.dispatcher import execute
from sunday_worker.main import WorkerRuntime
from sunday_worker.security import (
    dpapi_protect,
    dpapi_unprotect,
    ensure_user_session_for_interactive_tool,
    validate_lease,
)
from sunday.device_protocol.contracts import DeviceTaskEnvelope


def test_cloud_url_requires_wss_except_loopback_development():
    with pytest.raises(ValueError, match="WSS"):
        WorkerConfig("ws://example.test/devices/connect", "device", 1).validate()
    WorkerConfig("ws://127.0.0.1:8000/devices/connect", "device", 1).validate()
    WorkerConfig("wss://core.example.test/devices/connect", "device", 1).validate()


def test_worker_has_only_fixture_and_encrypted_bounded_cache():
    with pytest.raises(ValueError, match="unregistered"):
        execute("powershell", "worker", "1.0")
    cache = EncryptedResultCache(Fernet.generate_key(), maximum=1)
    cache.put("one", {"safe": "evidence"})
    cache.put("two", {"safe": "later"})
    assert cache.get("one") is None
    assert cache.get("two") == {"safe": "later"}


def test_worker_reuses_the_server_protocol_contract():
    from datetime import datetime, timedelta, timezone
    from uuid import uuid4

    server = DeviceTaskEnvelope(
        correlation_id=uuid4(), account_id=uuid4(), device_id=uuid4(), dispatch_id=uuid4(),
        lease_id=uuid4(), task_id=uuid4(), invocation_id=uuid4(), proposal_hash="a" * 64,
        idempotency_key=uuid4(), credential_epoch=1,
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=1), cancellation_version=1,
    )
    parsed = DeviceTaskEnvelope.model_validate(server.model_dump(mode="json"))
    assert parsed.dispatch_id == server.dispatch_id


def test_durable_encrypted_cache_tamper_detection_and_crash_recovery(tmp_path: Path):
    from datetime import datetime, timedelta, timezone
    from uuid import uuid4

    cache_file = tmp_path / "worker_cache.enc"
    key = Fernet.generate_key()
    env = DeviceTaskEnvelope(
        correlation_id=uuid4(), account_id=uuid4(), device_id=uuid4(), dispatch_id=uuid4(),
        lease_id=uuid4(), task_id=uuid4(), invocation_id=uuid4(), proposal_hash="b" * 64,
        idempotency_key=uuid4(), credential_epoch=1,
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=2), cancellation_version=1,
        idempotent=False,
    )
    cache1 = DurableEncryptedResultCache(cache_file, maximum=4, fernet_key=key)
    cache1.record_pre_execution(env, {"message_type": "device.ack", "secret_check": "SENTINEL_PLAIN"})

    raw_bytes = cache_file.read_bytes()
    assert b"SENTINEL_PLAIN" not in raw_bytes  # Encrypted on disk

    # Reload simulates worker restart after crash during execution of non-idempotent op
    cache2 = DurableEncryptedResultCache(cache_file, maximum=4, fernet_key=key)
    rec = cache2.get_record(str(env.idempotency_key))
    assert rec is not None
    assert rec["state"] == "interrupted_unknown_outcome"
    assert rec["result_payload"]["success"] is False
    assert rec["result_payload"]["evidence"]["replayed"] is False
    pending = cache2.pending_uploads()
    assert len(pending) == 1

    # Tampered ciphertext must fail closed
    tampered = bytearray(raw_bytes)
    tampered[-10] ^= 0xFF
    cache_file.write_bytes(bytes(tampered))
    with pytest.raises(InvalidToken):
        DurableEncryptedResultCache(cache_file, maximum=4, fernet_key=key)


def test_session_0_guard_and_dpapi_protection(monkeypatch):
    with pytest.raises(PermissionError, match="Session 0 isolation"):
        ensure_user_session_for_interactive_tool("ui.click", session_id=0)
    # Non-interactive diagnostic fixture stays permitted
    ensure_user_session_for_interactive_tool("worker.diagnostics", session_id=0)
    if sys.platform == "win32":
        blob = dpapi_protect(b"sunday-secret-cache-key")
        assert blob != b"sunday-secret-cache-key"
        assert dpapi_unprotect(blob) == b"sunday-secret-cache-key"

    # Verify Linux behavior: explicit session_id=0 still fails closed, None is permitted
    monkeypatch.setattr("sunday_worker.security.sys.platform", "linux")
    with pytest.raises(PermissionError, match="Session 0 isolation"):
        ensure_user_session_for_interactive_tool("ui.click", session_id=0)
    ensure_user_session_for_interactive_tool("ui.click", session_id=None)


def test_expired_deadline_rejected_by_worker_lease_validator():
    from datetime import datetime, timedelta, timezone
    from uuid import uuid4

    env = DeviceTaskEnvelope(
        correlation_id=uuid4(), account_id=uuid4(), device_id=uuid4(), dispatch_id=uuid4(),
        lease_id=uuid4(), task_id=uuid4(), invocation_id=uuid4(), proposal_hash="c" * 64,
        idempotency_key=uuid4(), credential_epoch=1,
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=2),
        deadline=datetime.now(timezone.utc) - timedelta(seconds=5),
        cancellation_version=1,
    )
    with pytest.raises(ValueError, match="expired deadline"):
        validate_lease(env, env.device_id, 1)
