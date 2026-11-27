"""Phase 10 (Milestone 02M) Cloud Scheduler & Proactive Tasks acceptance tests."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import importlib
from pathlib import Path
from typing import Dict, List
import uuid

from fastapi.testclient import TestClient
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from sunday.automation import (
    CloudSchedulerService,
    MisfirePolicy,
    OfflineDevicePolicy,
    RetryPolicy,
    ScheduleCreate,
    ScheduleKind,
    ScheduleRunStatus,
    ScheduleStatus,
    ScheduleUpdate,
    SqlScheduleRepository,
    compute_next_run,
    next_cron_occurrence,
)
from sunday.core.events import EventType
from sunday.core.orchestrator import Orchestrator
from sunday.core.policies import ApprovalDecision, ExecutionPolicy, PolicyDecision
from sunday.core.security import token_store
from sunday.core.task_models import TaskStatus, TaskType
from sunday.db.connection import Base
from sunday.tools import ExecutionLocation, create_default_tool_registry
from sunday.cognition.capability_registry import CapabilityRegistry

app_mod = importlib.import_module("sunday.api.app")


async def _make_session_factory(db_path: Path):
    url = f"sqlite+aiosqlite:///{db_path.as_posix()}"
    engine = create_async_engine(url, connect_args={"check_same_thread": False})
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    return engine, factory


class _RecordingPolicy(ExecutionPolicy):
    def __init__(self, decision: PolicyDecision = PolicyDecision.ALLOW) -> None:
        self.decision = decision
        self.calls: List[dict] = []

    def check_task(self, task_type: str, context=None) -> ApprovalDecision:
        self.calls.append({"task_type": task_type, "context": dict(context or {})})
        return ApprovalDecision(decision=self.decision, reason="policy_checked")

    def check_tool(self, tool_name: str, context=None) -> ApprovalDecision:
        return ApprovalDecision(decision=self.decision)

    def check_network(self, host: str) -> ApprovalDecision:
        return ApprovalDecision(decision=self.decision)


def test_phase10_timezone_and_dst_transitions():
    # Spring forward in America/New_York: 2026-03-08 02:00 -> 03:00 (EST UTC-5 -> EDT UTC-4)
    before_spring = datetime(2026, 3, 7, 15, 0, 0)  # 10:00 EST on Mar 7
    next_9am_edt = next_cron_occurrence("0 9 * * *", "America/New_York", before_spring)
    # Mar 8 is EDT (UTC-4), so 09:00 America/New_York MUST be 13:00 UTC (never shifted to 14:00 UTC)
    assert next_9am_edt == datetime(2026, 3, 8, 13, 0, 0)

    # Spring forward nonexistent 02:30 AM on Mar 8 skips to Mar 9 02:30 EDT (06:30 UTC)
    before_gap = datetime(2026, 3, 8, 6, 45, 0)  # 01:45 EST
    next_230 = next_cron_occurrence("30 2 * * *", "America/New_York", before_gap)
    assert next_230 == datetime(2026, 3, 9, 6, 30, 0)

    # Fall back in America/New_York: 2026-11-01 02:00 -> 01:00 (EDT UTC-4 -> EST UTC-5)
    # 01:30 occurs twice; fold=0 picks first (05:30 UTC) and advancing from 05:31 UTC moves to Nov 2 01:30 EST (06:30 UTC)
    before_fall = datetime(2026, 11, 1, 5, 0, 0)  # 01:00 EDT
    first_130 = next_cron_occurrence("30 1 * * *", "America/New_York", before_fall)
    assert first_130 == datetime(2026, 11, 1, 5, 30, 0)
    second_130 = next_cron_occurrence("30 1 * * *", "America/New_York", first_130 + timedelta(minutes=1))
    assert second_130 == datetime(2026, 11, 2, 6, 30, 0)

    # Explicit daily:HH:MM preserves wall clock across DST
    daily_next = compute_next_run(
        kind=ScheduleKind.RECURRING,
        schedule_rule="daily:09:00",
        recurrence_rule=None,
        tz_name="America/New_York",
        after_utc=before_spring,
    )
    assert daily_next == datetime(2026, 3, 8, 13, 0, 0)


@pytest.mark.asyncio
async def test_phase10_persistence_across_restart_and_duplicate_prevention(tmp_path: Path):
    db_file = tmp_path / "sched_restart.db"
    engine1, factory1 = await _make_session_factory(db_file)
    acc_id = str(uuid.uuid4())
    dispatched_requests: List[str] = []

    oc1 = Orchestrator()
    sched1 = CloudSchedulerService(
        repository=SqlScheduleRepository(factory1),
        orchestrator_getter=lambda: oc1,
        auto_execute=False,
    )
    base_now = datetime(2026, 11, 23, 10, 0, 0)
    created = await sched1.create_schedule(
        account_id=acc_id,
        owner_id=acc_id,
        payload=ScheduleCreate(
            name="Hourly Check",
            schedule_kind=ScheduleKind.RECURRING,
            user_request="Run hourly diagnostics check",
            timezone="UTC",
            recurrence_rule="interval:3600",
            misfire_policy=MisfirePolicy.RUN_ONCE,
        ),
        now_utc=base_now,
    )
    assert created.next_run_at == base_now + timedelta(hours=1)
    await engine1.dispose()

    # Simulated restart: brand new SQL engine + Orchestrator + CloudSchedulerService over same DB
    engine2, factory2 = await _make_session_factory(db_file)

    async def _exec(tid):
        t = await oc2.get(tid)
        dispatched_requests.append(t.user_request)

    oc2 = Orchestrator(execution_handler=_exec)
    sched2 = CloudSchedulerService(
        repository=SqlScheduleRepository(factory2),
        orchestrator_getter=lambda: oc2,
        auto_execute=True,
    )
    loaded = await sched2.repo.get_schedule(acc_id, created.id)
    assert loaded is not None
    assert loaded.name == "Hourly Check"

    # Simulated 5-hour outage -> recover_on_startup with RUN_ONCE dispatches ONCE, not 5 backlog runs
    after_outage = base_now + timedelta(hours=5)
    actions = await sched2.recover_on_startup(now_utc=after_outage)
    await sched2.drain()
    assert len(actions) == 1
    assert actions[0]["action"] == "run_once"
    assert len(dispatched_requests) == 1

    # Duplicate dispatch prevention on the exact same slot key
    dup = await sched2.repo.try_claim_run(
        schedule_id=created.id,
        account_id=acc_id,
        idempotency_key=f"sched:{created.id}:{(base_now + timedelta(hours=1)).isoformat()}:attempt:1",
        scheduled_for=base_now + timedelta(hours=1),
        attempt=1,
    )
    assert dup is None

    # Concurrent ticks only dispatch once for the next due window
    next_window = after_outage + timedelta(hours=1)
    res_a, res_b = await asyncio.gather(
        sched2.tick(now_utc=next_window),
        sched2.tick(now_utc=next_window),
    )
    await sched2.drain()
    assert len(res_a) + len(res_b) == 1
    assert len(dispatched_requests) == 2
    await engine2.dispose()


@pytest.mark.asyncio
async def test_phase10_misfire_skip_and_ask_user_policies(tmp_path: Path):
    engine, factory = await _make_session_factory(tmp_path / "misfire.db")
    acc_id = str(uuid.uuid4())
    oc = Orchestrator()
    svc = CloudSchedulerService(
        repository=SqlScheduleRepository(factory),
        orchestrator_getter=lambda: oc,
        auto_execute=False,
    )
    t0 = datetime(2026, 11, 23, 8, 0, 0)
    s_skip = await svc.create_schedule(
        account_id=acc_id,
        owner_id=acc_id,
        payload=ScheduleCreate(
            name="Skip Misfire",
            schedule_kind=ScheduleKind.RECURRING,
            user_request="Skip missed slot",
            timezone="UTC",
            recurrence_rule="interval:60",
            misfire_policy=MisfirePolicy.SKIP,
        ),
        now_utc=t0,
    )
    s_ask = await svc.create_schedule(
        account_id=acc_id,
        owner_id=acc_id,
        payload=ScheduleCreate(
            name="Ask Misfire",
            schedule_kind=ScheduleKind.RECURRING,
            user_request="Ask on missed slot",
            timezone="UTC",
            recurrence_rule="interval:60",
            misfire_policy=MisfirePolicy.ASK_USER,
        ),
        now_utc=t0,
    )
    actions = await svc.recover_on_startup(now_utc=t0 + timedelta(minutes=10))
    by_id = {a["schedule_id"]: a["action"] for a in actions}
    assert by_id[s_skip.id] == "skipped"
    assert by_id[s_ask.id] == "ask_user"

    reloaded_skip = await svc.repo.get_schedule(acc_id, s_skip.id)
    reloaded_ask = await svc.repo.get_schedule(acc_id, s_ask.id)
    assert reloaded_skip.next_run_at > t0 + timedelta(minutes=10)
    assert reloaded_ask.status == ScheduleStatus.WAITING_APPROVAL
    assert len(await oc.task_manager.list()) == 0
    await engine.dispose()


@pytest.mark.asyncio
async def test_phase10_offline_device_policies_never_fallback_to_other_machine(tmp_path: Path):
    engine, factory = await _make_session_factory(tmp_path / "devices.db")
    acc_id = str(uuid.uuid4())
    dev_id = str(uuid.uuid4())
    events_seen: List[tuple] = []
    online_state = {"online": False}

    oc = Orchestrator()
    svc = CloudSchedulerService(
        repository=SqlScheduleRepository(factory),
        orchestrator_getter=lambda: oc,
        device_availability_checker=lambda a, d: asyncio.sleep(0, result=online_state["online"]),
        notification_emitter=lambda a, ev, tid, body: events_seen.append((ev, body)),
        auto_execute=False,
        defer_retry_seconds=30,
    )
    t0 = datetime(2026, 11, 23, 9, 0, 0)
    s_skip = await svc.create_schedule(
        account_id=acc_id,
        owner_id=acc_id,
        payload=ScheduleCreate(
            name="Offline Skip",
            schedule_kind=ScheduleKind.ONCE,
            user_request="Run on home PC",
            target_device_id=dev_id,
            timezone="UTC",
            schedule_rule=(t0 + timedelta(seconds=10)).isoformat(),
            offline_device_policy=OfflineDevicePolicy.SKIP,
        ),
        now_utc=t0,
    )
    s_notify = await svc.create_schedule(
        account_id=acc_id,
        owner_id=acc_id,
        payload=ScheduleCreate(
            name="Offline Defer Notify",
            schedule_kind=ScheduleKind.ONCE,
            user_request="Backup on work PC",
            target_device_id=dev_id,
            timezone="UTC",
            schedule_rule=(t0 + timedelta(seconds=10)).isoformat(),
            offline_device_policy=OfflineDevicePolicy.NOTIFY,
        ),
        now_utc=t0,
    )

    await svc.tick(now_utc=t0 + timedelta(seconds=15))
    assert len(await oc.task_manager.list()) == 0
    assert any(ev == EventType.SCHEDULE_SKIPPED.value for ev, _ in events_seen)
    assert any(ev == EventType.SCHEDULE_DEFERRED.value and body.get("notify") is True for ev, body in events_seen)

    # When target device comes back online, the deferred schedule executes on the selected device
    online_state["online"] = True
    runs = await svc.tick(now_utc=t0 + timedelta(seconds=50))
    assert len(runs) == 1
    tasks = await oc.task_manager.list()
    assert len(tasks) == 1
    assert tasks[0].metadata["device_id"] == dev_id
    await engine.dispose()


@pytest.mark.asyncio
async def test_phase10_approval_expiry_proposal_change_and_no_permission_broadening(tmp_path: Path):
    engine, factory = await _make_session_factory(tmp_path / "approval.db")
    acc_id = str(uuid.uuid4())
    policy = _RecordingPolicy(PolicyDecision.ALLOW)
    oc = Orchestrator(policy=policy)
    svc = CloudSchedulerService(
        repository=SqlScheduleRepository(factory),
        orchestrator_getter=lambda: oc,
        autonomy_mode_getter=lambda: "restricted",
        auto_execute=False,
    )
    t0 = datetime(2026, 11, 23, 12, 0, 0)

    # 1. Schedule requesting full_autonomy when runtime is restricted MUST NOT broaden permissions
    s_perm = await svc.create_schedule(
        account_id=acc_id,
        owner_id=acc_id,
        payload=ScheduleCreate(
            name="Permission Clamp",
            schedule_kind=ScheduleKind.ONCE,
            user_request="Inspect local workspace",
            timezone="UTC",
            schedule_rule=(t0 + timedelta(seconds=10)).isoformat(),
            permission_policy_ref="full_autonomy",
        ),
        now_utc=t0,
    )
    runs = await svc.tick(now_utc=t0 + timedelta(seconds=20))
    assert len(runs) == 1
    assert policy.calls[-1]["context"]["autonomy_mode"] == "restricted"

    # 2. Expired approval blocks execution and requires fresh approval
    s_exp = await svc.create_schedule(
        account_id=acc_id,
        owner_id=acc_id,
        payload=ScheduleCreate(
            name="Expiring Approval",
            schedule_kind=ScheduleKind.ONCE,
            user_request="Rotate log archive",
            timezone="UTC",
            schedule_rule=(t0 + timedelta(seconds=30)).isoformat(),
            approval_expires_at=t0 + timedelta(seconds=20),
        ),
        now_utc=t0,
    )
    runs_exp = await svc.tick(now_utc=t0 + timedelta(seconds=35))
    assert len(runs_exp) == 0
    reloaded_exp = await svc.repo.get_schedule(acc_id, s_exp.id)
    assert reloaded_exp.status == ScheduleStatus.WAITING_APPROVAL

    # 3. Mutating user_request without reapprove invalidates proposal_hash and forces approval
    s_mut = await svc.create_schedule(
        account_id=acc_id,
        owner_id=acc_id,
        payload=ScheduleCreate(
            name="Tamper Detection",
            schedule_kind=ScheduleKind.ONCE,
            user_request="Read status report",
            timezone="UTC",
            schedule_rule=(t0 + timedelta(seconds=60)).isoformat(),
        ),
        now_utc=t0,
    )
    await svc.update_schedule(acc_id, s_mut.id, ScheduleUpdate(user_request="Delete all files"))
    runs_mut = await svc.tick(now_utc=t0 + timedelta(seconds=70))
    assert len(runs_mut) == 0
    reloaded_mut = await svc.repo.get_schedule(acc_id, s_mut.id)
    assert reloaded_mut.status == ScheduleStatus.WAITING_APPROVAL
    await engine.dispose()


@pytest.mark.asyncio
async def test_phase10_bounded_retries_and_conditional_event_dependencies(tmp_path: Path):
    engine, factory = await _make_session_factory(tmp_path / "retry_event.db")
    acc_id = str(uuid.uuid4())
    notified: List[tuple] = []
    should_fail = {"fail": True}

    async def _handler(tid):
        if should_fail["fail"]:
            raise RuntimeError("transient network failure")
        await oc.task_manager.update_status(tid, TaskStatus.VERIFYING)

    oc = Orchestrator(execution_handler=_handler)
    svc = CloudSchedulerService(
        repository=SqlScheduleRepository(factory),
        orchestrator_getter=lambda: oc,
        notification_emitter=lambda a, ev, tid, body: notified.append((ev, body)),
        auto_execute=True,
    )
    svc.attach_orchestrator(oc)

    t0 = datetime(2026, 11, 23, 14, 0, 0)
    s_retry = await svc.create_schedule(
        account_id=acc_id,
        owner_id=acc_id,
        payload=ScheduleCreate(
            name="Bounded Retry",
            schedule_kind=ScheduleKind.ONCE,
            user_request="Sync backup",
            timezone="UTC",
            schedule_rule=(t0 + timedelta(seconds=5)).isoformat(),
            retry_policy=RetryPolicy(max_retries=1, backoff_seconds=10, notify_on_failure=True),
        ),
        now_utc=t0,
    )

    # Attempt 1 fails -> schedules 1 bounded retry (+10s)
    await svc.tick(now_utc=t0 + timedelta(seconds=6))
    await svc.drain()
    after_1 = await svc.repo.get_schedule(acc_id, s_retry.id)
    assert after_1.consecutive_failures == 1
    assert after_1.next_run_at is not None

    # Attempt 2 (retry) fails -> exhausts max_retries=1, emits SCHEDULE_FAILED notification, stops retrying
    await svc.tick(now_utc=after_1.next_run_at + timedelta(seconds=1))
    await svc.drain()
    after_2 = await svc.repo.get_schedule(acc_id, s_retry.id)
    assert after_2.status == ScheduleStatus.FAILED
    assert after_2.last_outcome == "retries_exhausted"
    assert any(ev == EventType.SCHEDULE_FAILED.value and body.get("notify") is True for ev, body in notified)

    # Conditional event trigger + dependent schedule chain
    should_fail["fail"] = False
    s_event = await svc.create_schedule(
        account_id=acc_id,
        owner_id=acc_id,
        payload=ScheduleCreate(
            name="On Mode Change",
            schedule_kind=ScheduleKind.EVENT,
            user_request="Audit mode switch",
            timezone="UTC",
            trigger_event_type=EventType.MODE_CHANGED.value,
            trigger_filter={"mode": "online"},
        ),
        now_utc=t0,
    )
    s_dep = await svc.create_schedule(
        account_id=acc_id,
        owner_id=acc_id,
        payload=ScheduleCreate(
            name="Post Audit Followup",
            schedule_kind=ScheduleKind.DEPENDENT,
            user_request="Summarize audit",
            timezone="UTC",
            depends_on_schedule_id=s_event.id,
        ),
        now_utc=t0,
    )

    oc.publisher.emit(
        EventType.MODE_CHANGED,
        payload={"account_id": acc_id, "mode": "online", "event_id": "ev-1"},
    )
    await svc.drain()
    event_runs = await svc.repo.list_runs(acc_id, s_event.id)
    dep_runs = await svc.repo.list_runs(acc_id, s_dep.id)
    assert len(event_runs) == 1
    assert event_runs[0].status == ScheduleRunStatus.COMPLETED
    assert len(dep_runs) == 1
    assert dep_runs[0].status == ScheduleRunStatus.COMPLETED
    await engine.dispose()


def test_phase10_rest_api_crud_pause_resume_cancel_and_multitenant_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    db_file = tmp_path / "api_schedules.db"
    db_url = f"sqlite+aiosqlite:///{db_file.as_posix()}"
    monkeypatch.setenv("SUNDAY_TASK_STORE", "memory")
    monkeypatch.setenv("SUNDAY_DATABASE_URL", db_url)
    monkeypatch.setattr(app_mod.settings, "database_url", db_url)

    from sunday.db.connection import get_session_factory, init_engine, reset_engine
    reset_engine()
    init_engine(db_url)
    factory = get_session_factory()

    async def _init_tables():
        async with factory() as _s:
            async with _s.bind.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)

    asyncio.run(_init_tables())
    app_mod._scheduler_service = None
    app_mod._scheduler_session_factory = None
    token_store._tokens.clear()
    tok_a = token_store.generate_token("sched-tenant-a")
    tok_b = token_store.generate_token("sched-tenant-b")
    hdr_a = {"Authorization": f"Bearer {tok_a}"}
    hdr_b = {"Authorization": f"Bearer {tok_b}"}
    client = TestClient(app_mod.app)

    # Create schedule as Tenant A
    target_time = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    create_res = client.post(
        "/schedules",
        json={
            "name": "Morning Brief",
            "schedule_kind": "reminder",
            "user_request": "Remind me to review logs",
            "timezone": "America/New_York",
            "schedule_rule": target_time,
        },
        headers=hdr_a,
    )
    assert create_res.status_code == 200
    sched = create_res.json()
    sid = sched["id"]
    assert sched["timezone"] == "America/New_York"
    assert sched["status"] == "active"

    # Tenant B cannot inspect, modify, pause, resume, view runs, or delete Tenant A's schedule
    assert client.get("/schedules", headers=hdr_b).json()["schedules"] == []
    assert client.get(f"/schedules/{sid}", headers=hdr_b).status_code == 404
    assert client.patch(f"/schedules/{sid}", json={"name": "Hijack"}, headers=hdr_b).status_code == 404
    assert client.post(f"/schedules/{sid}/pause", headers=hdr_b).status_code == 404
    assert client.post(f"/schedules/{sid}/resume", headers=hdr_b).status_code == 404
    assert client.get(f"/schedules/{sid}/runs", headers=hdr_b).status_code == 404
    assert client.delete(f"/schedules/{sid}", headers=hdr_b).status_code == 404

    # Tenant A pause, resume, runs, edit, cancel
    pause_res = client.post(f"/schedules/{sid}/pause", headers=hdr_a)
    assert pause_res.status_code == 200
    assert pause_res.json()["status"] == "paused"

    resume_res = client.post(f"/schedules/{sid}/resume", headers=hdr_a)
    assert resume_res.status_code == 200
    assert resume_res.json()["status"] == "active"

    runs_res = client.get(f"/schedules/{sid}/runs", headers=hdr_a)
    assert runs_res.status_code == 200
    assert runs_res.json()["runs"] == []

    del_res = client.delete(f"/schedules/{sid}", headers=hdr_a)
    assert del_res.status_code == 200
    assert del_res.json()["status"] == "cancelled"

    # Verify tool & capability registry registration
    reg = create_default_tool_registry()
    sched_tool = reg.get("scheduler.list_schedules")
    assert sched_tool is not None
    assert sched_tool.execution_location == ExecutionLocation.CLOUD

    cap_reg = CapabilityRegistry()
    cap_reg.discover_builtin_capabilities(tool_registry=reg)
    assert cap_reg.get("automation.scheduler") is not None
    reset_engine()
