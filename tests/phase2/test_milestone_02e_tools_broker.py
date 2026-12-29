"""Phase 2 (Milestone 02E) Acceptance Gate Test Suite: Tool Registry, Permission Broker & Execution Runtime."""

from __future__ import annotations

import asyncio
from datetime import timedelta
import time
from typing import Any
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
from pydantic import BaseModel, ConfigDict, Field
import pytest

from sunday.api import app as fastapi_app
from sunday.api.app import get_tool_executor
from sunday.cognition.cycle import AdaptiveCycleController
from sunday.cognition.schemas import ActionProposal
from sunday.core.policies import PolicyDecision
from sunday.core.security import token_store
from sunday.device_protocol.contracts import DeviceTaskEnvelope, DeviceTaskResult
from sunday.devices.service import DeviceService
from sunday.security.approvals import ApprovalStatus, ApprovalStore
from sunday.security.permission_broker import PermissionBroker
from sunday.tools import (
    ExecutionLocation,
    IdempotencyBehavior,
    OfflineBehavior,
    SideEffectClass,
    ToolContract,
    ToolError,
    ToolExecutor,
    ToolHealthChecker,
    ToolRegistry,
    create_default_tool_registry,
)


class _PingIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    value: int = Field(..., ge=1)


class _PingOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    doubled: int


class _NonIdempIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    payload: str


class _NonIdempOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    count: int


# ---------------------------------------------------------------------------
# 1 & 2. Schema Validation & Registry Allowlist Rules
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_schema_validation_and_allowlisted_registry_rules():
    reg = create_default_tool_registry()
    store = ApprovalStore()
    broker = PermissionBroker(reg, store)
    executor = ToolExecutor(registry=reg, broker=broker, approval_store=store)

    task_id = uuid4()
    # Unregistered tool rejected
    unknown = ActionProposal(tool_id="shell.arbitrary", arguments={"cmd": "whoami"})
    res_unknown = await executor.execute(unknown, task_id=task_id, step_id="s1")
    assert res_unknown.success is False
    assert res_unknown.error is not None
    assert res_unknown.error.code == "tool_not_found"

    # Disabled tool rejected centrally without deleting record
    reg.disable("system.echo")
    echo_prop = ActionProposal(tool_id="system.echo", arguments={"message": "hi"})
    res_disabled = await executor.execute(echo_prop, task_id=task_id, step_id="s2")
    assert res_disabled.success is False
    assert res_disabled.error is not None
    assert res_disabled.error.code == "tool_disabled"

    # Re-enable and reject invalid input schema (extra field)
    reg.enable("system.echo")
    bad_input = ActionProposal(tool_id="system.echo", arguments={"message": "hi", "unexpected": 1})
    res_bad = await executor.execute(bad_input, task_id=task_id, step_id="s3")
    assert res_bad.success is False
    assert res_bad.error is not None
    assert res_bad.error.code == "validation_error"

    # Frozen registry blocks dynamic registration (e.g. by model)
    reg.freeze()
    assert reg.is_frozen is True
    with pytest.raises(ToolError) as exc_info:
        reg.register(
            ToolContract(
                tool_id="dynamic.tool",
                name="Dynamic",
                description="Should fail",
                input_model=_PingIn,
                output_model=_PingOut,
            )
        )
    assert exc_info.value.detail.code == "permission_denied"


# ---------------------------------------------------------------------------
# 3, 4 & 5. Permission Broker, Hash-Bound Approvals, Mutation & Replay Defense
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_hash_bound_approval_and_mutation_rejection():
    reg = create_default_tool_registry()
    store = ApprovalStore()
    broker = PermissionBroker(reg, store, denied_tools=["system.clock"])
    executor = ToolExecutor(registry=reg, broker=broker, approval_store=store)

    task_id = uuid4()
    idem = uuid4()
    # Explicitly denied tool cannot execute
    denied_prop = ActionProposal(tool_id="system.clock", arguments={})
    res_denied = await executor.execute(denied_prop, task_id=task_id, step_id="s_deny")
    assert res_denied.success is False
    assert res_denied.error is not None and res_denied.error.code == "permission_denied"

    # Path traversal in target_binding denied
    trav_prop = ActionProposal(
        tool_id="system.echo",
        arguments={"message": "ok"},
        target_binding="../../etc/passwd",
    )
    res_trav = await executor.execute(trav_prop, task_id=task_id, step_id="s_trav")
    assert res_trav.success is False
    assert res_trav.error is not None and res_trav.error.code == "permission_denied"

    # Destructive action requires exact proposal approval
    prop = ActionProposal(
        tool_id="system.restricted_action",
        arguments={"target": "cache/tmp", "operation": "purge"},
        target_binding="dir:cache/tmp",
    )
    res_wait = await executor.execute(
        prop,
        task_id=task_id,
        step_id="s_appr",
        account_id="acc1",
        owner_id="own1",
        idempotency_key=idem,
    )
    assert res_wait.success is False
    assert res_wait.dispatch_state == "waiting_approval"
    approval_id = UUID(res_wait.error.details["approval_id"])

    # Approve exact proposal
    rec = store.approve(approval_id, task_id=task_id, actor="farhan", client_id="desktop")
    assert rec.status == ApprovalStatus.APPROVED
    assert rec.approval_receipt is not None

    # Mutating arguments invalidates the approval receipt!
    tampered_prop = ActionProposal(
        tool_id="system.restricted_action",
        arguments={"target": "prod/database", "operation": "purge"},
        target_binding="dir:cache/tmp",
    )
    res_tamper = await executor.execute(
        tampered_prop,
        task_id=task_id,
        step_id="s_appr",
        account_id="acc1",
        owner_id="own1",
        idempotency_key=uuid4(),
        approval_id=approval_id,
        approval_receipt=rec.approval_receipt,
    )
    assert res_tamper.success is False
    assert res_tamper.error is not None
    assert res_tamper.error.code == "proposal_hash_mismatch"

    # Fresh approval for exact parameters executes & consumes one-time receipt
    res_wait2 = await executor.execute(
        prop,
        task_id=task_id,
        step_id="s_appr_ok",
        account_id="acc1",
        owner_id="own1",
        idempotency_key=idem,
    )
    appr2 = UUID(res_wait2.error.details["approval_id"])
    rec2 = store.approve(appr2, task_id=task_id, actor="farhan", client_id="desktop")
    res_ok = await executor.execute(
        prop,
        task_id=task_id,
        step_id="s_appr_ok",
        account_id="acc1",
        owner_id="own1",
        idempotency_key=idem,
        approval_id=appr2,
        approval_receipt=rec2.approval_receipt,
    )
    assert res_ok.success is True
    assert res_ok.verified is True
    assert res_ok.output["applied"] is True

    # Replay attempt with a different idempotency_key fails because one-time approval was consumed
    res_replay = await executor.execute(
        prop,
        task_id=task_id,
        step_id="s_appr_ok2",
        account_id="acc1",
        owner_id="own1",
        idempotency_key=uuid4(),
        approval_id=appr2,
        approval_receipt=rec2.approval_receipt,
    )
    assert res_replay.success is False
    assert res_replay.error is not None
    assert res_replay.error.code in {"approval_required", "permission_denied"}

    # Every invocation linked to task_id and step_id
    invs = executor.list_invocations(task_id)
    assert len(invs) >= 4
    assert all(inv.task_id == task_id and inv.step_id for inv in invs)


# ---------------------------------------------------------------------------
# 6 & 7. OFFLINE LOCK, Timeout, Cancellation, and Bounded Concurrency
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_offline_lock_timeout_and_cancellation():
    reg = create_default_tool_registry()

    async def slow_handler(args: _PingIn, ctx: Any) -> _PingOut:
        await asyncio.sleep(2.0)
        return _PingOut(doubled=args.value * 2)

    reg.register(
        ToolContract(
            tool_id="cloud.slow_fetch",
            name="Slow Fetch",
            description="Requires network and respects timeout/cancel.",
            input_model=_PingIn,
            output_model=_PingOut,
            offline_behavior=OfflineBehavior.BLOCKED,
            timeout_seconds=0.15,
            handler=slow_handler,
        )
    )
    executor = ToolExecutor(registry=reg)
    task_id = uuid4()

    # OFFLINE LOCK blocks offline_behavior=BLOCKED tools
    prop = ActionProposal(tool_id="cloud.slow_fetch", arguments={"value": 7})
    res_locked = await executor.execute(prop, task_id=task_id, step_id="s_lock", offline_lock="locked")
    assert res_locked.success is False
    assert res_locked.error is not None and res_locked.error.code == "offline_lock_blocked"

    # Timeout triggers cleanly
    res_to = await executor.execute(prop, task_id=task_id, step_id="s_to", timeout_seconds=0.1)
    assert res_to.success is False
    assert res_to.error is not None and res_to.error.code == "timeout"

    # Pre-set or mid-flight cancellation triggers cleanly
    cancel_ev = asyncio.Event()
    cancel_ev.set()
    res_cancel = await executor.execute(prop, task_id=task_id, step_id="s_can", cancellation_event=cancel_ev)
    assert res_cancel.success is False
    assert res_cancel.dispatch_state == "cancelled"


# ---------------------------------------------------------------------------
# 8. Idempotency vs. Non-Idempotent Duplicate Side-Effect Protection
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_idempotent_cache_and_non_idempotent_duplicate_protection():
    reg = create_default_tool_registry()
    counter = {"calls": 0}

    async def non_idemp_handler(args: _NonIdempIn, ctx: Any) -> _NonIdempOut:
        counter["calls"] += 1
        return _NonIdempOut(count=counter["calls"])

    reg.register(
        ToolContract(
            tool_id="sideeffect.once",
            name="Single-Fire Mutation",
            description="Must never duplicate non-idempotent side effect.",
            input_model=_NonIdempIn,
            output_model=_NonIdempOut,
            side_effect_class=SideEffectClass.REVERSIBLE,
            idempotency=IdempotencyBehavior.NON_IDEMPOTENT,
            max_retries=0,
            handler=non_idemp_handler,
        )
    )
    executor = ToolExecutor(registry=reg)
    task_id = uuid4()

    # First execution succeeds
    prop = ActionProposal(tool_id="sideeffect.once", arguments={"payload": "run"})
    r1 = await executor.execute(prop, task_id=task_id, step_id="step_1")
    assert r1.success is True
    assert r1.output["count"] == 1

    # Second attempt for same (task_id, step_id) is blocked!
    r2 = await executor.execute(prop, task_id=task_id, step_id="step_1")
    assert r2.success is False
    assert r2.error is not None
    assert r2.error.code == "duplicate_non_idempotent"
    assert counter["calls"] == 1


# ---------------------------------------------------------------------------
# 9 & 10. Paired-Device Lease Dispatch, Disconnected Behavior, Revocation & No Fallback
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_paired_device_execution_and_no_silent_cloud_fallback():
    reg = create_default_tool_registry()
    dev_svc = DeviceService()
    account_id = uuid4()
    chal, secret = dev_svc.create_challenge(account_id)
    dev, _cred = dev_svc.enroll(account_id, chal.id, secret, "Win11-Laptop")
    dev_svc.heartbeat(dev, ["worker.diagnostics"])

    async def dispatch_to_worker(envelope: DeviceTaskEnvelope, contract: ToolContract) -> DeviceTaskResult:
        # Persist dispatch lease on DeviceService and return normalized worker result
        leased = dev_svc.create_tool_dispatch(
            account_id=account_id,
            device_id=dev.id,
            task_id=envelope.task_id,
            tool_id=envelope.tool_id,
            tool_version=envelope.tool_version,
            arguments=envelope.arguments,
            proposal_hash=envelope.proposal_hash,
            idempotency_key=envelope.idempotency_key,
            invocation_id=envelope.invocation_id,
        )
        res_msg = DeviceTaskResult(
            correlation_id=leased.dispatch_id,
            device_id=dev.id,
            dispatch_id=leased.dispatch_id,
            lease_id=leased.lease_id,
            invocation_id=leased.invocation_id,
            success=True,
            summary="Diagnostics healthy",
            evidence={"cpu": "ok", "disk": "ok"},
        )
        dev_svc.accept_result(dev, res_msg)
        return res_msg

    # Disconnected device (no device_id / dispatcher) MUST fail truthfully, NEVER fall back to cloud
    no_dev_exec = ToolExecutor(registry=reg)
    diag_prop = ActionProposal(tool_id="worker.diagnostics", arguments={"probe": "health"})
    res_offline = await no_dev_exec.execute(diag_prop, task_id=uuid4(), step_id="s_off", account_id=str(account_id))
    assert res_offline.success is False
    assert res_offline.execution_location == ExecutionLocation.PAIRED_DEVICE
    assert res_offline.error is not None and res_offline.error.code == "device_unavailable"

    # Connected device executes through valid lease
    dev_exec = ToolExecutor(registry=reg, device_dispatcher=dispatch_to_worker)
    res_ok = await dev_exec.execute(
        diag_prop,
        task_id=uuid4(),
        step_id="s_on",
        account_id=str(account_id),
        device_id=dev.id,
        idempotency_key=uuid4(),
    )
    assert res_ok.success is True
    assert res_ok.execution_location == ExecutionLocation.PAIRED_DEVICE
    assert res_ok.dispatch_state == "returned"
    assert res_ok.output["cpu"] == "ok"

    # Device revocation rejects subsequent dispatch
    dev_svc.revoke(account_id, dev.id)
    res_revoked = await dev_exec.execute(
        diag_prop,
        task_id=uuid4(),
        step_id="s_rev",
        account_id=str(account_id),
        device_id=dev.id,
        idempotency_key=uuid4(),
    )
    assert res_revoked.success is False
    assert res_revoked.error is not None and res_revoked.error.code == "device_unavailable"


# ---------------------------------------------------------------------------
# 11. Cognitive Core Veto + End-to-End FastAPI Endpoints
# ---------------------------------------------------------------------------


def test_phase2_api_endpoints_and_approval_lifecycle():
    token_store._tokens.clear()
    token = token_store.generate_token("phase2_api_test")
    client = TestClient(app=fastapi_app)
    client.headers.update({"Authorization": f"Bearer {token}"})

    # 1. GET /tools and GET /tools/{tool_id}
    r_tools = client.get("/tools")
    assert r_tools.status_code == 200
    tool_ids = {t["tool_id"] for t in r_tools.json()["tools"]}
    assert {"system.clock", "system.echo", "worker.diagnostics", "system.restricted_action"} <= tool_ids

    r_echo = client.get("/tools/system.echo")
    assert r_echo.status_code == 200
    assert "input_schema" in r_echo.json()

    assert client.get("/tools/does.not.exist").status_code == 404

    # 2. Task creation + /plan + /steps + pending proposal /approvals + /approve & /reject
    t_resp = client.post("/tasks", json={"user_request": "Test restricted approval", "task_type": "system_command"})
    assert t_resp.status_code == 200
    task_id = t_resp.json()["id"]

    assert client.get(f"/tasks/{task_id}/plan").status_code == 200
    assert client.get(f"/tasks/{task_id}/steps").status_code == 200
    assert client.get(f"/tasks/{task_id}/approvals").status_code == 200

    # Inject a pending proposal via the server ToolExecutor ApprovalStore and verify approve endpoint
    rt = get_tool_executor()
    rec = rt.approval_store.create_pending(
        task_id=UUID(task_id),
        step_id="s1",
        account_id="default",
        owner_id="default",
        tool_id="system.restricted_action",
        tool_version="1",
        arguments={"target": "tmp", "operation": "clean"},
        target_binding="dir:tmp",
        execution_location="cloud",
    )
    r_appr = client.post(
        f"/tasks/{task_id}/approvals/{rec.approval_id}/approve",
        json={"actor": "farhan", "client_id": "web"},
    )
    assert r_appr.status_code == 200
    assert r_appr.json()["approval"]["status"] == "approved"
    assert r_appr.json()["approval"]["approval_receipt"].startswith("rcpt_")


@pytest.mark.asyncio
async def test_restricted_vs_full_autonomy_permission_broker_and_run_command():
    import os
    import sys
    from pathlib import Path
    from sunday.device_protocol.contracts import DeviceTaskResult
    from sunday.tools.contracts import ExecutionLocation

    worker_pkg = str(Path(__file__).resolve().parents[2] / "apps" / "pc-worker")
    if worker_pkg not in sys.path:
        sys.path.insert(0, worker_pkg)
    from sunday_worker.dispatcher import execute as worker_execute

    reg = create_default_tool_registry()
    store = ApprovalStore()
    broker = PermissionBroker(reg, store)
    executor_no_device = ToolExecutor(registry=reg, broker=broker, approval_store=store)

    task_id = uuid4()
    dev_id = uuid4()
    cmd_prop = ActionProposal(tool_id="system.run_command", arguments={"command": "python -c \"print('ok')\""})

    # Contract enforces paired_device execution only (no Cloud Core shell execution)
    cmd_contract = reg.require("system.run_command")
    assert cmd_contract.execution_location == ExecutionLocation.PAIRED_DEVICE
    assert cmd_contract.handler is None

    # Restricted mode blocks system.run_command and outside-root file access
    res_restricted_cmd = await executor_no_device.execute(
        cmd_prop,
        task_id=task_id,
        step_id="s_cmd_restricted",
        device_id=dev_id,
        idempotency_key=uuid4(),
        extra_context={"autonomy_mode": "restricted"},
    )
    assert res_restricted_cmd.success is False
    assert res_restricted_cmd.error is not None and res_restricted_cmd.error.code == "permission_denied"

    outside_path = "D:\\" if os.name == "nt" else "/tmp"
    approved_root = "C:\\Users\\Farhan\\Desktop\\Sunday" if os.name == "nt" else "/var/sunday-workspace"
    d_list_prop = ActionProposal(tool_id="files.list_directory", arguments={"path": outside_path})
    res_restricted_drive = broker.check_tool(
        d_list_prop,
        {"autonomy_mode": "restricted", "approved_roots": [approved_root]},
    )
    assert res_restricted_drive.decision == PolicyDecision.DENY

    # Full Autonomy without a paired PC worker fails closed with device_unavailable (never executes on Cloud Core)
    res_no_dev = await executor_no_device.execute(
        cmd_prop,
        task_id=task_id,
        step_id="s_cmd_no_dev",
        idempotency_key=uuid4(),
        extra_context={"autonomy_mode": "full_autonomy", "protect_destructive": False},
    )
    assert res_no_dev.success is False
    assert res_no_dev.error is not None and res_no_dev.error.code == "device_unavailable"

    # Full Autonomy with paired PC worker executes system.run_command exclusively on the worker
    async def dispatch_worker(envelope, contract):
        out = worker_execute(
            envelope.tool_id,
            str(envelope.device_id),
            envelope.protocol_version,
            envelope.arguments,
            approved_roots=[os.getcwd()],
            protect_destructive=False,
        )
        return DeviceTaskResult(
            correlation_id=envelope.correlation_id,
            device_id=envelope.device_id,
            dispatch_id=envelope.dispatch_id,
            lease_id=envelope.lease_id,
            invocation_id=envelope.invocation_id,
            success=True,
            summary="Command executed on paired worker",
            evidence=out,
        )

    executor_with_device = ToolExecutor(
        registry=reg,
        broker=broker,
        approval_store=store,
        device_dispatcher=dispatch_worker,
    )
    res_full_cmd = await executor_with_device.execute(
        cmd_prop,
        task_id=task_id,
        step_id="s_cmd_full",
        device_id=dev_id,
        idempotency_key=uuid4(),
        extra_context={"autonomy_mode": "full_autonomy", "protect_destructive": False},
    )
    assert res_full_cmd.success is True
    assert res_full_cmd.execution_location == ExecutionLocation.PAIRED_DEVICE
    assert res_full_cmd.output["return_code"] == 0
    assert "ok" in res_full_cmd.output["stdout"]

    existing_drive = ("D:\\" if os.path.exists("D:\\") else "C:\\Users") if os.name == "nt" else "/tmp"
    drive_prop = ActionProposal(tool_id="files.list_directory", arguments={"path": existing_drive})
    res_full_drive = broker.check_tool(
        drive_prop,
        {"autonomy_mode": "full_autonomy", "approved_roots": [approved_root]},
    )
    assert res_full_drive.decision == PolicyDecision.ALLOW
