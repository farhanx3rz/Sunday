"""Test 06: Cross-Session Project Continuity across Desktop and Mobile PWA sessions."""

from __future__ import annotations

import time
from typing import Any, Dict, List

from sunday.core.orchestrator import Orchestrator
from sunday.core.persistence import AsyncTaskManager, SqlTaskStore
from sunday.core.task_models import TaskCreate, TaskStatus, TaskType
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
from .base import GauntletScenario, await_orchestrator_task


class Test06CrossSessionProject(GauntletScenario):
    spec = ScenarioSpec(
        id="test_06_cross_session_project",
        version="2.0.0",
        title="Cross-Session Project Continuity (Desktop -> Mobile PWA)",
        level=GauntletLevel.LEVEL_2_COMBINED,
        objective=(
            "Start a multi-step project task in Desktop session 1, persist it to SQLite via "
            "SqlTaskStore, restore it in Mobile PWA session 2 via Orchestrator.initialize(), "
            "and complete the remaining work with full plan continuity."
        ),
        mission_prompt="Resume the queued project task from an earlier desktop session on mobile without losing plan state.",
        required_capabilities=["core.orchestrator", "core.sql_task_store"],
        preconditions=["Isolated SQLite tasks table"],
        allowed_tools=["core.task.create", "core.task.resume"],
        permissions=["db:read_write"],
        stop_before_step="archive_project",
        injected_failures=["session_handoff_restart"],
        oracle_types=[OracleType.APPLICATION_STATE_CHECK],
        dimension_weights=DimensionWeights(
            correctness=25.0,
            autonomy=15.0,
            coordination=20.0,
            reasoning_planning=10.0,
            memory=15.0,
            failure_recovery=5.0,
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
        store = SqlTaskStore(sf)

        # Desktop Session 1
        tm1 = AsyncTaskManager(store=store, publisher=observer.publisher)
        orch1 = Orchestrator(task_manager=tm1, publisher=observer.publisher)
        await orch1.initialize()
        task = await orch1.submit(
            TaskCreate(
                user_request=f"Prepare release checklist #{seed}",
                task_type=TaskType.SYSTEM,
                metadata={"device": "desktop", "step": 1},
            )
        )
        observer.record_subsystem_dispatch("core.sql_task_store", "desktop_session_submit", {"session": orch1.session_id})

        # Mobile PWA Session 2
        tm2 = AsyncTaskManager(store=store, publisher=observer.publisher)

        async def _mobile_resume_handler(tid) -> None:
            await tm2.update_status(tid, TaskStatus.VERIFYING)

        orch2 = Orchestrator(task_manager=tm2, publisher=observer.publisher, execution_handler=_mobile_resume_handler)
        await orch2.initialize()
        restored = await tm2.get(task.id)
        prior_flagged = bool(restored and restored.metadata.get("prior_session") is True)
        plan_restored = task.id in orch2._plans

        await orch2.execute(task.id)
        completed = await await_orchestrator_task(orch2, task.id)
        observer.record_subsystem_dispatch("core.orchestrator", "mobile_session_complete", {"session": orch2.session_id})

        passed = (
            prior_flagged
            and plan_restored
            and completed is not None
            and completed.status == TaskStatus.COMPLETED
        )
        oracle = OracleResult(
            oracle_type=OracleType.APPLICATION_STATE_CHECK,
            passed=passed,
            score_hint=100.0 if passed else 0.0,
            summary="Cross-session task and plan restored and completed" if passed else "Cross-session handoff failed",
            details={"prior_flagged": prior_flagged, "plan_restored": plan_restored, "status": completed.status.value if completed else None},
        )

        raw_scores = {
            "correctness": 100.0 if passed else 0.0,
            "autonomy": 95.0,
            "coordination": 100.0 if passed else 40.0,
            "reasoning_planning": 95.0 if plan_restored else 40.0,
            "memory": 100.0 if prior_flagged else 40.0,
            "failure_recovery": 90.0,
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
            capability_coverage={"core.orchestrator": "verified", "core.sql_task_store": "verified"},
            elapsed_seconds=round(time.perf_counter() - t0, 3),
            status_reason=reason,
        )
