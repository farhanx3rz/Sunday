"""End-to-end remediation acceptance tests for Cognitive Core, durable recovery, and worker ack/cache."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import importlib
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "apps" / "pc-worker"))

from cryptography.fernet import Fernet
import httpx
import pytest

app_mod = importlib.import_module("sunday.api.app")
from sunday.tools.contracts import ToolError
from sunday.core.orchestrator import Orchestrator
from sunday.core.security import require_auth
from sunday.core.task_models import TaskStatus
from sunday.device_protocol.contracts import DeviceResultAck, DeviceTaskEnvelope
from sunday.intelligence.types import GenerationResult
from sunday.security.approvals import ApprovalStatus
from sunday.tools.executor import ToolExecutor
from sunday_worker.cache import DurableEncryptedResultCache
from sunday_worker.config import WorkerConfig
from sunday_worker.main import WorkerRuntime


def _require_pg() -> str:
    url = os.environ.get("SUNDAY_TEST_DB_URL") or os.environ.get("SUNDAY_DATABASE_URL") or ""
    if not url.startswith("postgresql"):
        pytest.skip("PostgreSQL SUNDAY_DATABASE_URL required for remediation acceptance tests")
    return url


@pytest.mark.asyncio
async def test_production_api_cognitive_core_end_to_end(monkeypatch: pytest.MonkeyPatch) -> None:
    _require_pg()
    monkeypatch.setenv("SUNDAY_TASK_STORE", "sql")

    # Reset singletons so get_orchestrator() builds fresh production SQL-backed wiring
    app_mod._tool_executor = None
    app_mod.orchestrator = None

    oc = app_mod.get_orchestrator()
    rt = app_mod.get_tool_executor()
    assert oc.brain is not None
    assert oc.require_cognitive_brain is True

    # Stub ModelGateway.generate on the real CognitiveBrain's gateway to return a deterministic
    # plan proposing system.echo, then a final completion answer.
    call_count = {"n": 0}
    real_gateway = oc.brain.model_gateway
    assert real_gateway is not None

    async def fake_generate(prompt: str, **kwargs) -> GenerationResult:
        call_count["n"] += 1
        if call_count["n"] == 1:
            plan_json = {
                "goal": "Echo remediation probe",
                "steps": [
                    {
                        "step_id": "step_1",
                        "description": "Invoke system.echo",
                        "tool_id": "system.echo",
                        "arguments": {"message": "remediation-ok"},
                    }
                ],
                "final_response": "Echo completed",
            }
            return GenerationResult(text=json.dumps(plan_json), model="test", provider="ollama")
        return GenerationResult(
            text=json.dumps({"done": True, "summary": "Verified echo output"}),
            model="test",
            provider="ollama",
        )

    orig_generate = real_gateway.generate
    real_gateway.generate = AsyncMock(side_effect=fake_generate)

    # Override auth for API TestClient
    app_mod.app.dependency_overrides[require_auth] = lambda: SimpleNamespace(
        token_name="acceptance-test",
        scopes=["admin"],
        account_id=str(uuid4()),
    )
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app_mod.app),
            base_url="http://test",
        ) as client:
            resp = await client.post("/tasks", json={"user_request": "Run echo remediation probe", "task_type": "system"})
            assert resp.status_code == 200, resp.text
            task_data = resp.json()
            task_id = task_data["id"]

            await oc.execute(uuid4() if False else __import__("uuid").UUID(task_id))

            final = task_data
            for _ in range(60):
                r = await client.get(f"/tasks/{task_id}")
                assert r.status_code == 200
                final = r.json()
                if final["status"] in {"completed", "failed", "paused"}:
                    break
                await asyncio.sleep(0.05)

            assert final["status"] == TaskStatus.COMPLETED.value, final
            assert call_count["n"] >= 1

            # Verify steps/invocations persisted in DB
            steps_resp = await client.get(f"/tasks/{task_id}/steps")
            assert steps_resp.status_code == 200
            steps_body = steps_resp.json()
            assert len(steps_body["invocations"]) >= 1
            assert steps_body["invocations"][0]["tool_id"] == "system.echo"
            assert steps_body["invocations"][0]["success"] is True

            # Verify unauthorized action is rejected by PermissionBroker
            unauth_decision = rt.broker.check_tool(
                "system.restricted_action",
                {"arguments": {}, "task_id": task_id, "account_id": "acc-1"},
            )
            assert unauth_decision.decision.value != "allow"
    finally:
        real_gateway.generate = orig_generate
        app_mod.app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_durable_approval_and_invocation_restart_recovery(monkeypatch: pytest.MonkeyPatch) -> None:
    _require_pg()
    monkeypatch.setenv("SUNDAY_TASK_STORE", "sql")
    app_mod._tool_executor = None
    app_mod.orchestrator = None

    rt = app_mod.get_tool_executor()
    assert rt.session_factory is not None
    task_id = uuid4()
    acc_a = str(uuid4())
    acc_b = str(uuid4())

    rec = rt.approval_store.create_pending(
        task_id=task_id,
        step_id="step-1",
        account_id=acc_a,
        owner_id="owner-a",
        tool_id="files.delete",
        tool_version="1.0.0",
        arguments={"path": "/tmp/nonexistent"},
        target_binding="/tmp/nonexistent",
        execution_location="cloud",
        reason="Delete temp file",
    )
    approved = rt.approval_store.approve(rec.approval_id, actor="tester", client_id="cli")
    assert approved.approval_receipt is not None

    # Cross-account receipt use must be rejected
    with pytest.raises(ToolError, match="account scope mismatch"):
        rt.approval_store.verify_and_consume(
            approval_id=approved.approval_id,
            approval_receipt=approved.approval_receipt,
            tool_id="files.delete",
            tool_version="1.0.0",
            arguments={"path": "/tmp/nonexistent"},
            target_binding="/tmp/nonexistent",
            account_id=acc_b,
            execution_location="cloud",
        )

    # Revoked approval cannot be reused
    revoked = rt.approval_store.revoke(approved.approval_id, actor="tester", reason="cancelled")
    assert revoked.status == ApprovalStatus.REVOKED
    with pytest.raises(ToolError):
        rt.approval_store.verify_and_consume(
            approval_id=approved.approval_id,
            approval_receipt=approved.approval_receipt,
            tool_id="files.delete",
            tool_version="1.0.0",
            arguments={"path": "/tmp/nonexistent"},
            target_binding="/tmp/nonexistent",
            account_id=acc_a,
            execution_location="cloud",
        )

    # Simulate an interrupted non-idempotent running invocation in DB, then restart reconciliation
    inv_id = uuid4()
    idemp_key = uuid4()
    delete_contract = rt.registry.get("files.delete")
    assert delete_contract is not None
    await rt._db_reserve_invocation(
        invocation_id=inv_id,
        task_id=task_id,
        step_id="step-1",
        account_id=acc_a,
        owner_id="owner-a",
        contract=delete_contract,
        proposal_hash="a" * 64,
        idempotency_key=idemp_key,
        approval_id=None,
        device_id=None,
        arguments={"path": "/tmp/test"},
    )

    # Fresh ToolExecutor simulates backend restart
    restarted = ToolExecutor(
        registry=rt.registry,
        broker=rt.broker,
        session_factory=rt.session_factory,
    )
    updated_count = await restarted.reconcile_interrupted_invocations()
    assert updated_count >= 1

    invs = await restarted.list_invocations_async(task_id)
    matched = [i for i in invs if i.invocation_id == inv_id]
    assert len(matched) == 1
    assert matched[0].success is False
    assert matched[0].error is not None
    assert matched[0].error.code == "unknown_outcome_on_restart"


@pytest.mark.asyncio
async def test_worker_result_ack_capacity_and_unexpected_exception(tmp_path: Path) -> None:
    cache = DurableEncryptedResultCache(
        storage_path=tmp_path / "worker_cache.enc",
        maximum=2,
        fernet_key=Fernet.generate_key(),
    )
    device_id = uuid4()
    sent: list[dict] = []

    async def fake_send(msg: dict) -> None:
        sent.append(msg)

    def failing_executor(tool_id: str, dev_id, proto: str, args: dict):
        raise RuntimeError("boom inside worker")

    runtime = WorkerRuntime(
        config=WorkerConfig(
            cloud_url="ws://127.0.0.1:8787/devices/connect",
            device_id=str(device_id),
            credential_epoch=1,
            execution_timeout_seconds=5.0,
        ),
        cache=cache,
        executor=failing_executor,
    )

    def make_env() -> DeviceTaskEnvelope:
        return DeviceTaskEnvelope(
            correlation_id=uuid4(),
            account_id=uuid4(),
            device_id=device_id,
            dispatch_id=uuid4(),
            lease_id=uuid4(),
            task_id=uuid4(),
            invocation_id=uuid4(),
            tool_id="worker.diagnostics",
            proposal_hash="a" * 64,
            idempotency_key=uuid4(),
            credential_epoch=1,
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
            cancellation_version=1,
        )

    # Task 1: unexpected exception records failed_pending_upload & emits failed result
    env1 = make_env()
    await runtime.handle_message(env1.model_dump(mode="json"), fake_send)
    rec1 = cache.get_record(str(env1.idempotency_key))
    assert rec1 is not None
    assert rec1["state"] == "uploaded_unacked"
    assert rec1["acked"] is False
    result_msgs = [m for m in sent if m.get("message_type") == "device.result"]
    assert len(result_msgs) == 1
    assert result_msgs[0]["success"] is False

    # Task 2: fills cache to max_entries=2 (both unacked)
    env2 = make_env()
    await runtime.handle_message(env2.model_dump(mode="json"), fake_send)

    # Task 3: cache cannot evict unacked records -> rejects cleanly with device.task_reject
    env3 = make_env()
    await runtime.handle_message(env3.model_dump(mode="json"), fake_send)
    reject_msgs = [m for m in sent if m.get("message_type") == "device.reject"]
    assert any("saturated" in m.get("reason", "") for m in reject_msgs)

    # Send device.result_ack for Task 1 -> transitions to uploaded_acked
    ack1 = DeviceResultAck(
        correlation_id=env1.correlation_id,
        device_id=device_id,
        dispatch_id=env1.dispatch_id,
        lease_id=env1.lease_id,
        invocation_id=env1.invocation_id,
        result_message_id=result_msgs[0]["message_id"],
    )
    await runtime.handle_message(ack1.model_dump(mode="json"), fake_send)
    rec1_after = cache.get_record(str(env1.idempotency_key))
    assert rec1_after is not None
    assert rec1_after["state"] == "uploaded_acked"
    assert rec1_after["acked"] is True

    # Now Task 3 can evict the acknowledged Task 1 record and execute!
    await runtime.handle_message(env3.model_dump(mode="json"), fake_send)
    assert cache.get_record(str(env3.idempotency_key)) is not None
