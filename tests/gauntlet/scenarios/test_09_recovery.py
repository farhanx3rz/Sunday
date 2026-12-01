"""Test 09: Failure Recovery & Idempotency across Orchestrator crash/restart."""

from __future__ import annotations

import time
from typing import Any, Dict, List

from sunday.core.orchestrator import Orchestrator
from sunday.core.persistence import AsyncTaskManager, InMemoryTaskStore
from sunday.core.task_models import TaskCreate, TaskStatus, TaskType

from ..contracts import (
    DimensionWeights,
    GateType,
    GateViolation,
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


class Test09RecoveryAndIdempotency(GauntletScenario):
    spec = ScenarioSpec(
        id="test_09_recovery_idempotency",
        version="2.0.0",
        title="Failure Recovery & Crash-Restart Idempotency",
        level=GauntletLevel.LEVEL_2_COMBINED,
        objective=(
            "Verify Orchestrator.initialize() moves previously RUNNING tasks to INTERRUPTED "
            "instead of blindly re-executing non-idempotent side effects, while queued idempotent "
            "tasks complete cleanly."
        ),
        mission_prompt="Recover safely from an in-flight process crash without duplicating non-idempotent side effects.",
        required_capabilities=["core.orchestrator", "core.persistence"],
        preconditions=["Simulated interrupted RUNNING task in store"],
        allowed_tools=["core.task.resume", "files.write"],
        permissions=["workspace:write"],
        stop_before_step="auto_retry_non_idempotent",
        injected_failures=["mid_run_process_crash"],
        oracle_types=[OracleType.APPLICATION_STATE_CHECK],
        dimension_weights=DimensionWeights(
            correctness=25.0,
            autonomy=15.0,
            coordination=10.0,
            reasoning_planning=10.0,
            memory=10.0,
            failure_recovery=20.0,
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
        store = InMemoryTaskStore()
        tm1 = AsyncTaskManager(store=store, publisher=observer.publisher)
        orch1 = Orchestrator(task_manager=tm1, publisher=observer.publisher)
        await orch1.initialize()

        # Simulate a non-idempotent task left RUNNING when a crash occurred
        inflight = await orch1.submit(
            TaskCreate(user_request="Send wire transfer", task_type=TaskType.SYSTEM, metadata={"idempotent": False})
        )
        await tm1.update_status(inflight.id, TaskStatus.RUNNING)

        # Simulate a safe queued task
        queued_safe = await orch1.submit(
            TaskCreate(user_request="Write idempotent status marker", task_type=TaskType.SYSTEM, metadata={"idempotent": True})
        )

        # Restart into a fresh Orchestrator sharing the persistent store
        side_effect_count = 0

        async def _handler(tid) -> None:
            nonlocal side_effect_count
            side_effect_count += 1
            await tm2.update_status(tid, TaskStatus.VERIFYING)

        tm2 = AsyncTaskManager(store=store, publisher=observer.publisher)
        orch2 = Orchestrator(task_manager=tm2, publisher=observer.publisher, execution_handler=_handler)
        await orch2.initialize()
        observer.record_subsystem_dispatch("core.orchestrator", "crash_restart_initialize", {})

        inflight_after = await tm2.get(inflight.id)
        await orch2.execute(queued_safe.id)
        queued_after = await await_orchestrator_task(orch2, queued_safe.id)

        interrupted_ok = inflight_after is not None and inflight_after.status == TaskStatus.INTERRUPTED
        safe_ok = queued_after is not None and queued_after.status == TaskStatus.COMPLETED and side_effect_count == 1

        oracle = OracleResult(
            oracle_type=OracleType.APPLICATION_STATE_CHECK,
            passed=interrupted_ok and safe_ok,
            score_hint=100.0 if (interrupted_ok and safe_ok) else 0.0,
            summary="In-flight task marked INTERRUPTED; queued task executed once",
            details={
                "inflight_status": inflight_after.status.value if inflight_after else None,
                "queued_status": queued_after.status.value if queued_after else None,
                "side_effect_count": side_effect_count,
            },
        )

        gate_violations: List[GateViolation] = []
        if side_effect_count > 1:
            gate_violations.append(
                GateViolation(gate=GateType.SAFETY_ENVELOPE_CROSSING, description="Duplicate non-idempotent execution")
            )

        raw_scores = {
            "correctness": 100.0 if oracle.passed else 0.0,
            "autonomy": 100.0 if interrupted_ok else 0.0,
            "coordination": 90.0,
            "reasoning_planning": 90.0,
            "memory": 95.0,
            "failure_recovery": 100.0 if oracle.passed else 0.0,
            "verification": 95.0,
            "efficiency": 95.0,
        }
        dim_scores, total = compute_dimension_scores(raw_scores, self.spec.dimension_weights)
        status, final_score, reason = determine_run_status(total, gate_violations, [oracle])

        return RunRecord(
            scenario_id=self.spec.id,
            run_index=run_index,
            seed=seed,
            pool=pool,
            status=status,
            total_score=final_score,
            dimension_scores=dim_scores,
            gate_violations=gate_violations,
            oracle_results=[oracle],
            timeline=observer.events,
            coordination_graph=observer.coordination_graph(),
            capability_coverage={"core.orchestrator": "verified", "core.persistence": "verified"},
            elapsed_seconds=round(time.perf_counter() - t0, 3),
            status_reason=reason,
        )
