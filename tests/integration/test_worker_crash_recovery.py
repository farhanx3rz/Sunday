"""End-to-end PostgreSQL & WorkerRuntime crash-recovery and device lifecycle tests."""
from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
from uuid import UUID, uuid4

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import func, select

worker_root = Path(__file__).parents[2] / "apps" / "pc-worker"
sys.path.insert(0, str(worker_root))

from sunday.api.app import _account_id, app
from sunday.core.security import token_store
from sunday.db.connection import get_session_factory
from sunday.db.models import DeviceDispatch, DispatchReceipt, Task
from sunday.device_protocol.contracts import (
    CapabilityStatus,
    DeviceCancel,
    DeviceCapabilityReport,
    DeviceTaskProgress,
    DeviceTaskReject,
)
from sunday.devices.repository import SqlDeviceRepository
from sunday_worker.cache import DurableEncryptedResultCache
from sunday_worker.config import WorkerConfig
from sunday_worker.main import WorkerRuntime


def _make_config(device_id: UUID, epoch: int, cache_path: Path) -> WorkerConfig:
    return WorkerConfig(
        cloud_url="wss://cloud.example.test/devices/connect",
        device_id=str(device_id),
        credential_epoch=epoch,
        worker_version="0.2.0",
        cache_path=cache_path,
    )


@pytest.mark.asyncio
async def test_worker_crash_recovery_all_five_stages_postgresql(tmp_path: Path) -> None:
    if not os.environ.get("SUNDAY_DATABASE_URL", "").startswith("postgresql"):
        pytest.skip("requires authenticated PostgreSQL SUNDAY_DATABASE_URL")

    repo = SqlDeviceRepository(get_session_factory())
    account = uuid4()
    challenge_id, secret, _ = await repo.create_challenge(account)
    device, credential = await repo.enroll(account, challenge_id, secret, "Crash Recovery PC")
    device_id = UUID(str(device.id))
    sessions = get_session_factory()

    async def new_task(label: str) -> UUID:
        tid = uuid4()
        async with sessions() as session, session.begin():
            session.add(Task(id=str(tid), user_request=label, task_type="query", status="created", task_metadata="{}", version=1, cancelled=False))
        return tid

    # ------------------------------------------------------------------
    # Stage 1: Crash BEFORE execution (pending dispatch reconciled on reconnect)
    # ------------------------------------------------------------------
    t1 = await new_task("stage-1-before-execution")
    env1 = await repo.create_fixture_dispatch(account, device_id, t1, "1" * 64, uuid4())
    reconciled = await repo.list_reconcilable_dispatches(account, device_id)
    assert any(item.dispatch_id == env1.dispatch_id for item in reconciled)

    # ------------------------------------------------------------------
    # Stage 2a: Crash DURING execution (non-idempotent -> NEVER auto-replayed)
    # ------------------------------------------------------------------
    t2 = await new_task("stage-2a-non-idempotent-crash")
    env2 = await repo.create_fixture_dispatch(account, device_id, t2, "2" * 64, uuid4(), idempotent=False)
    cache_path_2 = tmp_path / "cache2.enc"
    key_2 = Fernet.generate_key()
    exec_calls_2 = 0

    def crashing_non_idempotent(tool_id: str, worker_id: str, proto: str) -> dict:
        nonlocal exec_calls_2
        exec_calls_2 += 1
        raise RuntimeError("simulated worker crash mid-execution")

    cache2a = DurableEncryptedResultCache(cache_path_2, fernet_key=key_2)
    runtime2a = WorkerRuntime(_make_config(device_id, 1, cache_path_2), cache=cache2a, executor=crashing_non_idempotent)
    sent2a: list[dict] = []

    async def send2a(msg: dict) -> None:
        sent2a.append(msg)

    # Emulate pre-execution persisted before abrupt process death (skip exception capture)
    cache2a.record_pre_execution(env2, {"message_type": "device.ack"})
    exec_calls_2 += 1  # side effect started before process died

    # Worker restarts and reconnects: must NEVER re-execute non-idempotent op!
    restarted_calls_2 = 0

    def restarted_exec_2(tool_id: str, worker_id: str, proto: str) -> dict:
        nonlocal restarted_calls_2
        restarted_calls_2 += 1
        return {"should_never_run": True}

    cache2b = DurableEncryptedResultCache(cache_path_2, fernet_key=key_2)
    runtime2b = WorkerRuntime(_make_config(device_id, 1, cache_path_2), cache=cache2b, executor=restarted_exec_2)
    sent2b: list[dict] = []

    async def send2b(msg: dict) -> None:
        sent2b.append(msg)

    await runtime2b.on_connected(send2b)
    # Also simulate Cloud Core re-delivering the envelope on reconnect
    await runtime2b.handle_message(env2.model_dump(mode="json"), send2b)
    assert restarted_calls_2 == 0, "Non-idempotent operation must NEVER be auto-replayed on crash recovery!"
    failure_results = [m for m in sent2b if m.get("message_type") == "device.result"]
    assert len(failure_results) == 2  # once flushed on reconnect, once returned cleanly on redelivery
    assert failure_results[0]["success"] is False
    assert failure_results[0]["evidence"]["reason"] == "crash_recovery_outcome_unknown_non_idempotent"

    # Server accepts the failure report and stays in failed state on duplicate
    from sunday.device_protocol.contracts import DeviceTaskResult
    for fr in failure_results:
        await repo.accept_result(device, DeviceTaskResult.model_validate(fr))
    async with sessions() as session:
        d2 = await session.get(DeviceDispatch, str(env2.dispatch_id))
        assert d2 and d2.state == "failed"

    # ------------------------------------------------------------------
    # Stage 2b: Crash DURING execution (idempotent=True -> safe retry)
    # ------------------------------------------------------------------
    t2b = await new_task("stage-2b-idempotent-crash")
    env2b = await repo.create_fixture_dispatch(account, device_id, t2b, "3" * 64, uuid4(), idempotent=True)
    cache_path_2b = tmp_path / "cache2b.enc"
    key_2b = Fernet.generate_key()
    cache_idemp_pre = DurableEncryptedResultCache(cache_path_2b, fernet_key=key_2b)
    cache_idemp_pre.record_pre_execution(env2b, {"message_type": "device.ack"})

    cache_idemp_restarted = DurableEncryptedResultCache(cache_path_2b, fernet_key=key_2b)
    assert cache_idemp_restarted.get_record(str(env2b.idempotency_key))["state"] == "interrupted_safe_to_retry"
    idemp_calls = 0

    def idemp_exec(tool_id: str, worker_id: str, proto: str) -> dict:
        nonlocal idemp_calls
        idemp_calls += 1
        return {"ok": True, "retry": "safe"}

    runtime_idemp = WorkerRuntime(_make_config(device_id, 1, cache_path_2b), cache=cache_idemp_restarted, executor=idemp_exec)
    sent_idemp: list[dict] = []

    async def send_idemp(msg: dict) -> None:
        sent_idemp.append(msg)

    await runtime_idemp.handle_message(env2b.model_dump(mode="json"), send_idemp)
    assert idemp_calls == 1
    res_idemp = next(m for m in sent_idemp if m.get("message_type") == "device.result")
    assert res_idemp["success"] is True

    # ------------------------------------------------------------------
    # Stage 3 & 4 & 5: Crash AFTER execution BEFORE upload / after upload / duplicate delivery
    # ------------------------------------------------------------------
    t3 = await new_task("stage-3-4-5-after-execution")
    env3 = await repo.create_fixture_dispatch(account, device_id, t3, "4" * 64, uuid4(), idempotent=True)
    cache_path_3 = tmp_path / "cache3.enc"
    key_3 = Fernet.generate_key()
    calls_3 = 0

    def exec_3(tool_id: str, worker_id: str, proto: str) -> dict:
        nonlocal calls_3
        calls_3 += 1
        return {"worker_id": worker_id, "step": "once"}

    class DropSendAfterPersist(Exception):
        pass

    cache3a = DurableEncryptedResultCache(cache_path_3, fernet_key=key_3)
    runtime3a = WorkerRuntime(_make_config(device_id, 1, cache_path_3), cache=cache3a, executor=exec_3)

    async def drop_on_result(msg: dict) -> None:
        if msg.get("message_type") == "device.ack":
            from sunday.device_protocol.contracts import DeviceTaskAck
            await repo.accept_ack(device, DeviceTaskAck.model_validate(msg))
        elif msg.get("message_type") == "device.result":
            raise DropSendAfterPersist("simulated crash right before WebSocket upload")

    await runtime3a.handle_message(env3.model_dump(mode="json"), drop_on_result)
    assert calls_3 == 1
    assert len(cache3a.pending_uploads()) == 1

    # Restart worker after crash: must flush stored result with identical message_id WITHOUT re-executing tool
    cache3b = DurableEncryptedResultCache(cache_path_3, fernet_key=key_3)
    runtime3b = WorkerRuntime(_make_config(device_id, 1, cache_path_3), cache=cache3b, executor=exec_3)
    reconciled_msgs: list[dict] = []

    async def send3b(msg: dict) -> None:
        reconciled_msgs.append(msg)
        if msg.get("message_type") == "device.result":
            await repo.accept_result(device, DeviceTaskResult.model_validate(msg))

    await runtime3b.on_connected(send3b)
    # Duplicate redelivery of the same envelope must also NOT re-execute the tool
    await runtime3b.handle_message(env3.model_dump(mode="json"), send3b)
    assert calls_3 == 1, "Tool must execute exactly once despite crash before upload and duplicate delivery!"
    results3 = [m for m in reconciled_msgs if m.get("message_type") == "device.result"]
    assert len(results3) == 2
    assert results3[0]["message_id"] == results3[1]["message_id"]

    async with sessions() as session:
        d3 = await session.get(DeviceDispatch, str(env3.dispatch_id))
        rcount = await session.scalar(select(func.count()).select_from(DispatchReceipt).where(DispatchReceipt.dispatch_id == str(env3.dispatch_id)))
        assert d3 and d3.state == "returned"
        assert rcount == 2  # 1 Ack + 1 deduplicated Result


@pytest.mark.asyncio
async def test_device_rotation_cancellation_progress_reject_and_scope_postgresql() -> None:
    if not os.environ.get("SUNDAY_DATABASE_URL", "").startswith("postgresql"):
        pytest.skip("requires authenticated PostgreSQL SUNDAY_DATABASE_URL")

    token_store.clear()
    owner_a_token = token_store.generate_token("owner-a-devices")
    owner_b_token = token_store.generate_token("owner-b-devices")
    auth_a = token_store.validate_token(owner_a_token)
    account_a = _account_id(auth_a)

    client_a = TestClient(app, headers={"Authorization": f"Bearer {owner_a_token}"})
    client_b = TestClient(app, headers={"Authorization": f"Bearer {owner_b_token}"})

    # Pair via HTTP API under Owner A
    ch = client_a.post("/devices/pairing-challenges")
    assert ch.status_code == 200
    ch_data = ch.json()

    enrolled = client_a.post(
        "/devices/enroll",
        json={"challenge_id": ch_data["challenge_id"], "challenge": ch_data["challenge"], "name": "OwnerA-PC"},
    )
    assert enrolled.status_code == 200
    dev_id = enrolled.json()["device_id"]
    cred_v1 = enrolled.json()["credential"]
    assert enrolled.json()["credential_epoch"] == 1

    # Cross-account isolation: Owner B cannot rotate or revoke Owner A's device
    assert client_b.post(f"/devices/{dev_id}/rotate-credential").status_code == 404
    assert client_b.post(f"/devices/{dev_id}/revoke").status_code == 404
    assert dev_id not in [d["id"] for d in client_b.get("/devices").json()["devices"]]

    # Rotate credential via API
    rot = client_a.post(f"/devices/{dev_id}/rotate-credential")
    assert rot.status_code == 200
    rot_data = rot.json()
    assert rot_data["credential_epoch"] == 2
    cred_v2 = rot_data["credential"]
    assert cred_v2 != cred_v1

    repo = SqlDeviceRepository(get_session_factory())
    with pytest.raises(ValueError):
        await repo.authenticate(UUID(dev_id), cred_v1, 1)
    device_v2 = await repo.authenticate(UUID(dev_id), cred_v2, 2)

    # Progress, capability report, and cancel workflow in PostgreSQL
    await repo.update_capabilities(
        device_v2,
        DeviceCapabilityReport(
            correlation_id=UUID(dev_id),
            device_id=UUID(dev_id),
            credential_epoch=2,
            worker_version="0.2.0",
            capabilities=[CapabilityStatus(capability="worker.diagnostics", healthy=True)],
        ),
    )
    devices_listed = client_a.get("/devices").json()["devices"]
    mine = next(d for d in devices_listed if d["id"] == dev_id)
    assert mine["worker_version"] == "0.2.0"
    assert mine["capabilities"][0]["capability_id"] == "worker.diagnostics"

    sessions = get_session_factory()
    task_id = uuid4()
    async with sessions() as session, session.begin():
        session.add(Task(id=str(task_id), user_request="cancel-progress-test", task_type="query", status="created", task_metadata="{}", version=1, cancelled=False))

    disp_resp = client_a.post(
        f"/devices/{dev_id}/fixture-dispatch",
        json={"task_id": str(task_id), "proposal_hash": "e" * 64, "idempotency_key": str(uuid4())},
    )
    assert disp_resp.status_code == 200
    disp_json = disp_resp.json()

    await repo.accept_progress(
        device_v2,
        DeviceTaskProgress(
            correlation_id=UUID(disp_json["dispatch_id"]),
            device_id=UUID(dev_id),
            dispatch_id=UUID(disp_json["dispatch_id"]),
            lease_id=UUID(disp_json["lease_id"]),
            invocation_id=UUID(disp_json["invocation_id"]),
            stage="running",
            percent=60,
        ),
    )

    cancel_resp = client_a.post(
        f"/devices/{dev_id}/dispatches/{disp_json['dispatch_id']}/cancel",
        json={"reason": "operator_aborted"},
    )
    assert cancel_resp.status_code == 200
    assert cancel_resp.json()["state"] == "cancelled"
    assert cancel_resp.json()["cancellation_version"] == 2

    # Separate dispatch rejected by worker
    task_id_2 = uuid4()
    async with sessions() as session, session.begin():
        session.add(Task(id=str(task_id_2), user_request="reject-test", task_type="query", status="created", task_metadata="{}", version=1, cancelled=False))
    disp_2 = client_a.post(
        f"/devices/{dev_id}/fixture-dispatch",
        json={"task_id": str(task_id_2), "proposal_hash": "f" * 64, "idempotency_key": str(uuid4())},
    ).json()
    await repo.accept_reject(
        device_v2,
        DeviceTaskReject(
            correlation_id=UUID(disp_2["dispatch_id"]),
            device_id=UUID(dev_id),
            dispatch_id=UUID(disp_2["dispatch_id"]),
            lease_id=UUID(disp_2["lease_id"]),
            invocation_id=UUID(disp_2["invocation_id"]),
            reason="unsupported target",
        ),
    )
    dispatches = client_a.get(f"/devices/{dev_id}/dispatches").json()["dispatches"]
    by_id = {d["id"]: d for d in dispatches}
    assert by_id[disp_2["dispatch_id"]]["state"] == "rejected"
    assert by_id[disp_2["dispatch_id"]]["rejection_reason"] == "unsupported target"

    # Protocol schemas endpoint
    schema_resp = client_a.get("/devices/protocol/schemas")
    assert schema_resp.status_code == 200
    assert "DeviceTaskProgress" in schema_resp.json()["schemas"]
