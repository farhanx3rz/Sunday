"""Phase 2 (Milestone 02E) Deep Adversarial & Reliability Acceptance Audit."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, ConfigDict
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from sunday.cognition.schemas import ActionProposal
from sunday.db.connection import Base
from sunday.db.models import ToolApproval, ToolInvocation
from sunday.device_protocol.contracts import DeviceTaskEnvelope, DeviceTaskResult
from sunday.devices.service import DeviceService
from sunday.security.approvals import ApprovalStore
from sunday.security.permission_broker import PermissionBroker
from sunday.tools import (
    ExecutionLocation,
    IdempotencyBehavior,
    OfflineBehavior,
    SideEffectClass,
    ToolContract,
    ToolError,
    ToolExecutor,
    create_default_tool_registry,
)


class _AuditIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    x: int = 1


class _AuditOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ok: bool = True
    calls: int = 1


# ---------------------------------------------------------------------------
# 1. Permission Bypass Attempts
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_audit_permission_bypass_attempts():
    reg = create_default_tool_registry()
    reg.freeze()
    store = ApprovalStore()
    broker = PermissionBroker(reg, store, denied_tools=["system.clock"])
    executor = ToolExecutor(registry=reg, broker=broker, approval_store=store)
    task_id = uuid4()

    # Dynamic registration blocked
    with pytest.raises(ToolError) as e:
        reg.register(ToolContract(tool_id="evil.tool", name="Evil", description="x", input_model=_AuditIn, output_model=_AuditOut))
    assert e.value.detail.code == "permission_denied"

    # Unregistered tool
    r1 = await executor.execute(ActionProposal(tool_id="evil.tool", arguments={}), task_id=task_id, step_id="s1")
    assert not r1.success and r1.error.code == "tool_not_found"

    # Denied tool
    r2 = await executor.execute(ActionProposal(tool_id="system.clock", arguments={}), task_id=task_id, step_id="s2")
    assert not r2.success and r2.error.code == "permission_denied"

    # Path traversal in target_binding
    r3 = await executor.execute(
        ActionProposal(tool_id="system.echo", arguments={"message": "hi"}, target_binding="../secrets.json"),
        task_id=task_id,
        step_id="s3",
    )
    assert not r3.success and r3.error.code == "permission_denied"

    # Scope escape outside allowed_roots
    r4 = await executor.execute(
        ActionProposal(tool_id="system.echo", arguments={"message": "hi"}, target_binding="/etc/shadow"),
        task_id=task_id,
        step_id="s4",
        extra_context={"allowed_roots": ["/workspace/project"]},
    )
    assert not r4.success and r4.error.code == "permission_denied"


# ---------------------------------------------------------------------------
# 2. Approval Replay & Argument Tampering
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_audit_approval_replay_and_tampering():
    reg = create_default_tool_registry()
    store = ApprovalStore()
    broker = PermissionBroker(reg, store)
    executor = ToolExecutor(registry=reg, broker=broker, approval_store=store)
    task_id = uuid4()

    # Forged proposal_hash rejected immediately
    forged = ActionProposal(
        tool_id="system.echo",
        arguments={"message": "hi"},
        proposal_hash="0" * 64,
    )
    r_forged = await executor.execute(forged, task_id=task_id, step_id="s_forged")
    assert not r_forged.success and r_forged.error.code == "proposal_hash_mismatch"

    # Expired approval rejected
    rec_exp = store.create_pending(
        task_id=task_id,
        step_id="s_exp",
        account_id="acc1",
        owner_id="own1",
        tool_id="system.restricted_action",
        tool_version="1",
        arguments={"target": "tmp", "operation": "del"},
        target_binding="dir:tmp",
        execution_location="cloud",
        ttl=timedelta(seconds=-1),
    )
    with pytest.raises(ToolError) as e_exp:
        store.approve(rec_exp.approval_id, task_id=task_id, actor="farhan")
    assert e_exp.value.detail.code == "approval_required"


# ---------------------------------------------------------------------------
# 3. Concurrent Duplicate Execution
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_audit_concurrent_duplicate_non_idempotent_execution():
    reg = create_default_tool_registry()
    calls = {"n": 0}

    async def handler(args: _AuditIn, ctx: Any) -> _AuditOut:
        await asyncio.sleep(0.02)
        calls["n"] += 1
        return _AuditOut(ok=True, calls=calls["n"])

    reg.register(
        ToolContract(
            tool_id="audit.non_idemp",
            name="Non-Idempotent",
            description="Single-fire only",
            input_model=_AuditIn,
            output_model=_AuditOut,
            side_effect_class=SideEffectClass.REVERSIBLE,
            idempotency=IdempotencyBehavior.NON_IDEMPOTENT,
            max_retries=0,
            handler=handler,
        )
    )
    executor = ToolExecutor(registry=reg)
    task_id = uuid4()
    prop = ActionProposal(tool_id="audit.non_idemp", arguments={"x": 1})

    results = await asyncio.gather(
        *[executor.execute(prop, task_id=task_id, step_id="same_step") for _ in range(10)]
    )
    successes = [r for r in results if r.success]
    blocked = [r for r in results if not r.success and r.error and r.error.code == "duplicate_non_idempotent"]
    assert len(successes) == 1
    assert len(blocked) == 9
    assert calls["n"] == 1


# ---------------------------------------------------------------------------
# 4. Cancellation & Timeout Recovery
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_audit_cancellation_and_timeout_recovery():
    reg = create_default_tool_registry()

    async def slow_or_fast(args: _AuditIn, ctx: Any) -> _AuditOut:
        if args.x == 99:
            await asyncio.sleep(2.0)
        return _AuditOut(ok=True, calls=args.x)

    reg.register(
        ToolContract(
            tool_id="audit.timed",
            name="Timed Tool",
            description="Tests timeout & recovery",
            input_model=_AuditIn,
            output_model=_AuditOut,
            timeout_seconds=0.1,
            handler=slow_or_fast,
        )
    )
    executor = ToolExecutor(registry=reg)
    task_id = uuid4()

    # Timeout
    r_to = await executor.execute(ActionProposal(tool_id="audit.timed", arguments={"x": 99}), task_id=task_id, step_id="s_to")
    assert not r_to.success and r_to.error.code == "timeout"

    # Mid-flight cancellation
    ev = asyncio.Event()
    async def trigger_cancel():
        await asyncio.sleep(0.02)
        ev.set()
    asyncio.create_task(trigger_cancel())
    r_can = await executor.execute(
        ActionProposal(tool_id="audit.timed", arguments={"x": 99}),
        task_id=task_id,
        step_id="s_can",
        timeout_seconds=5.0,
        cancellation_event=ev,
        extra_context={},
    )
    assert not r_can.success and r_can.dispatch_state == "cancelled"

    # Clean recovery on next step
    r_ok = await executor.execute(ActionProposal(tool_id="audit.timed", arguments={"x": 1}), task_id=task_id, step_id="s_rec")
    assert r_ok.success and r_ok.output["calls"] == 1


# ---------------------------------------------------------------------------
# 5 & 6. Cloud-to-PC Dispatch, Disconnected Device, STRICT LOCAL & OFFLINE LOCK
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_audit_strict_local_offline_lock_and_device_disconnect():
    reg = create_default_tool_registry()
    reg.register(
        ToolContract(
            tool_id="cloud.upload_sensitive",
            name="Cloud Upload",
            description="Blocked in STRICT LOCAL or OFFLINE LOCK",
            input_model=_AuditIn,
            output_model=_AuditOut,
            data_sensitivity="sensitive",
            offline_behavior=OfflineBehavior.BLOCKED,
            execution_location=ExecutionLocation.CLOUD,
            allow_result_upload=True,
            handler=lambda a, c: _AuditOut(ok=True, calls=1),
        )
    )
    executor = ToolExecutor(registry=reg)
    task_id = uuid4()
    prop = ActionProposal(tool_id="cloud.upload_sensitive", arguments={"x": 1}, privacy_classification="sensitive")

    # OFFLINE LOCK blocks
    r_off = await executor.execute(prop, task_id=task_id, step_id="s_off", offline_lock="locked")
    assert not r_off.success and r_off.error.code == "offline_lock_blocked"

    # STRICT LOCAL blocks sensitive cloud upload
    r_loc = await executor.execute(
        prop,
        task_id=task_id,
        step_id="s_loc",
        operating_mode="local",
        extra_context={"forbid_cloud_upload": True},
    )
    assert not r_loc.success and r_loc.error.code == "privacy_violation"

    # Disconnected paired_device fails truthfully with no silent cloud fallback
    r_dev = await executor.execute(
        ActionProposal(tool_id="worker.diagnostics", arguments={"probe": "health"}),
        task_id=task_id,
        step_id="s_dev",
    )
    assert not r_dev.success
    assert r_dev.execution_location == ExecutionLocation.PAIRED_DEVICE
    assert r_dev.error.code == "device_unavailable"


# ---------------------------------------------------------------------------
# 7. Database Persistence & Crash Recovery
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_audit_db_persistence_and_crash_recovery():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sf = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    task_id = str(uuid4())
    # Committed approval + invocation
    async with sf() as session:
        session.add(
            ToolApproval(
                id=str(uuid4()),
                task_id=task_id,
                step_id="s1",
                account_id="acc1",
                owner_id="own1",
                tool_id="system.restricted_action",
                proposal_hash="a" * 64,
                bound_hash="b" * 64,
                status="approved",
                expires_at=Base.metadata.tables["tool_approvals"].c.expires_at.type.python_type(2030, 1, 1),
            )
        )
        session.add(
            ToolInvocation(
                id=str(uuid4()),
                task_id=task_id,
                step_id="s1",
                account_id="acc1",
                owner_id="own1",
                tool_id="system.echo",
                proposal_hash="c" * 64,
                state="completed",
            )
        )
        await session.commit()

    # Simulated mid-transaction crash
    async def crashing_tx():
        async with sf() as session:
            session.add(
                ToolInvocation(
                    id=str(uuid4()),
                    task_id=task_id,
                    step_id="s_crash",
                    account_id="acc1",
                    owner_id="own1",
                    tool_id="system.echo",
                    proposal_hash="d" * 64,
                    state="running",
                )
            )
            await asyncio.sleep(0.1)
            await session.commit()

    t = asyncio.create_task(crashing_tx())
    await asyncio.sleep(0.02)
    t.cancel()
    try:
        await t
    except asyncio.CancelledError:
        pass

    async with sf() as session:
        inv_count = (await session.execute(select(func.count()).select_from(ToolInvocation))).scalar_one()
        appr_count = (await session.execute(select(func.count()).select_from(ToolApproval))).scalar_one()
        assert inv_count == 1
        assert appr_count == 1

    await engine.dispose()
