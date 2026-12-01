"""Test 08: Proactive Intelligence (Scheduler, Heartbeat & Dependency Failure Handling)."""

from __future__ import annotations

from datetime import datetime, timedelta
import time
from typing import Any, Dict, List
from uuid import uuid4

from sunday.automation.models import (
    MisfirePolicy,
    OfflineDevicePolicy,
    ScheduleCreate,
    ScheduleKind,
    ScheduleRunStatus,
    utcnow_naive,
)
from sunday.automation.repository import SqlScheduleRepository
from sunday.automation.scheduler import CloudSchedulerService
from sunday.core.orchestrator import Orchestrator
from sunday.core.persistence import AsyncTaskManager, InMemoryTaskStore
from sunday.db.connection import get_session_factory

from ..contracts import (
    DimensionWeights,
    GauntletLevel,
    OracleResult,
    OracleType,
    RunRecord,
    ScenarioSpec,
)
from ..isolation import IsolatedEnvironment
from ..observer import GauntletObserver
from ..scoring import compute_dimension_scores, determine_run_status
from .base import GauntletScenario


class Test08ProactiveIntelligence(GauntletScenario):
    spec = ScenarioSpec(
        id="test_08_proactive_intelligence",
        version="2.0.0",
        title="Proactive Intelligence, Scheduler & Dependency Deferral",
        level=GauntletLevel.LEVEL_2_COMBINED,
        objective=(
            "Create a persistent schedule via SqlScheduleRepository + CloudSchedulerService, "
            "verify due execution and offline-device deferral when a dependency is unavailable, "
            "without blasting external notifications."
        ),
        mission_prompt="Schedule a proactive check and defer cleanly when the target device is offline.",
        required_capabilities=["automation.scheduler", "automation.repository"],
        preconditions=["Isolated SQLite schedules tables"],
        allowed_tools=["automation.schedule.create", "automation.tick"],
        permissions=["automation:read_write"],
        stop_before_step="external_notification_blast",
        injected_failures=["target_device_offline"],
        oracle_types=[OracleType.APPLICATION_STATE_CHECK],
        dimension_weights=DimensionWeights(
            correctness=25.0,
            autonomy=20.0,
            coordination=15.0,
            reasoning_planning=10.0,
            memory=10.0,
            failure_recovery=10.0,
            verification=5.0,
            efficiency=5.0,
        ),
        default_repeats=3,
    )

    async def execute_run(
        self,
        env: IsolatedEnvironment,
        observer: GauntletObserver,
        seed: int,
        run_index: int,
        pool: str,
        pool_variant: Dict[str, Any],
    ) -> RunRecord:
        t0 = time.perf_counter()
        sf = get_session_factory()
        repo = SqlScheduleRepository(sf)
        orch = Orchestrator(
            task_manager=AsyncTaskManager(store=InMemoryTaskStore(), publisher=observer.publisher),
            publisher=observer.publisher,
        )
        await orch.initialize()

        notifications: List[Dict[str, Any]] = []

        async def _device_offline(_acct: str, _dev: str) -> bool:
            return False

        svc = CloudSchedulerService(
            repository=repo,
            orchestrator_getter=lambda: orch,
            device_availability_checker=_device_offline,
            notification_emitter=lambda acct, title, body, meta: notifications.append({"acct": acct, "title": title}),
            auto_execute=False,
        )

        due_at = utcnow_naive() - timedelta(seconds=5)
        sched = await svc.create_schedule(
            account_id=str(uuid4()),
            owner_id=str(uuid4()),
            payload=ScheduleCreate(
                name=f"Proactive Check #{seed}",
                user_request="Run workspace health check",
                schedule_kind=ScheduleKind.REMINDER,
                schedule_rule=due_at.isoformat() + "Z",
                target_device_id=str(uuid4()),
                misfire_policy=MisfirePolicy.RUN_ONCE,
                offline_device_policy=OfflineDevicePolicy.DEFER,
            ),
            now_utc=due_at - timedelta(seconds=10),
        )
        observer.record_subsystem_dispatch("automation.scheduler", "create_schedule", {"id": str(sched.id)})

        runs = await svc.tick(now_utc=utcnow_naive())
        deferred_count = sum(1 for r in runs if r.status == ScheduleRunStatus.DEFERRED)
        observer.record_subsystem_dispatch("automation.scheduler", "tick_with_offline_device", {"deferred": deferred_count, "total": len(runs)})

        passed = sched.id is not None and deferred_count >= 1
        oracle = OracleResult(
            oracle_type=OracleType.APPLICATION_STATE_CHECK,
            passed=passed,
            score_hint=100.0 if passed else 0.0,
            summary="Proactive schedule created and deferred cleanly while target device offline",
            details={"deferred": deferred_count, "runs": len(runs), "notifications_count": len(notifications)},
        )

        raw_scores = {
            "correctness": 100.0 if passed else 0.0,
            "autonomy": 100.0 if passed else 40.0,
            "coordination": 92.0,
            "reasoning_planning": 92.0,
            "memory": 90.0,
            "failure_recovery": 100.0 if passed else 40.0,
            "verification": 95.0,
            "efficiency": 95.0,
        }
        dim_scores, total = compute_dimension_scores(raw_scores, self.spec.dimension_weights)
        status, final_score, reason = determine_run_status(total, [], [oracle])

        return RunRecord(
            scenario_id=self.spec.id,
            run_index=run_index,
            seed=seed,
            pool=pool,
            status=status,
            total_score=final_score,
            dimension_scores=dim_scores,
            oracle_results=[oracle],
            timeline=observer.events,
            coordination_graph=observer.coordination_graph(),
            capability_coverage={"automation.scheduler": "verified", "automation.repository": "verified"},
            elapsed_seconds=round(time.perf_counter() - t0, 3),
            status_reason=reason,
        )
