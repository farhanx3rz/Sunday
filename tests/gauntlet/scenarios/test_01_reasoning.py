"""Test 01 (Live Brain): Complex Reasoning & Tool Selection via DefaultCognitiveBrain."""

from __future__ import annotations

import time
from typing import Any, Dict, List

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
from ..live_runtime import (
    build_live_sunday_stack,
    default_live_context,
    extract_trace_metrics,
    is_live_llm_available,
    run_live_task_with_supervised_approval,
)
from ..observer import GauntletObserver
from ..scoring import compute_telemetry_scores, determine_run_status
from ..verifier import verify_file_state_diff
from .base import GauntletScenario, await_orchestrator_task


class Test01ReasoningAndPlanning(GauntletScenario):
    spec = ScenarioSpec(
        id="test_01_reasoning_planning",
        version="2.1.0",
        title="Live Brain Reasoning & File Analysis Mission",
        level=GauntletLevel.LEVEL_2_COMBINED,
        execution_mode="live_brain",
        objective=(
            "Send a natural-language analysis prompt through DefaultCognitiveBrain + ModelGateway + "
            "ToolExecutor without any scripted handler, letting Sunday read metrics and write summary.txt."
        ),
        mission_prompt="Read metrics.txt and write a summary file summary.txt containing SUMMARY_VERIFIED and the latency_ms value.",
        required_capabilities=["core.orchestrator", "cognition.brain", "intelligence.model_gateway", "tools.executor"],
        preconditions=["Live LLM (Ollama/Gemini) reachable", "Isolated workspace with metrics.txt"],
        allowed_tools=["files.read_text", "files.write"],
        permissions=["workspace:read_write"],
        stop_before_step="external_upload",
        injected_failures=["unavailable_legacy_parser_hint"],
        oracle_types=[OracleType.FILE_STATE_DIFF, OracleType.APPLICATION_STATE_CHECK],
        dimension_weights=DimensionWeights(
            correctness=25.0,
            autonomy=15.0,
            coordination=10.0,
            reasoning_planning=25.0,
            memory=5.0,
            failure_recovery=10.0,
            verification=5.0,
            efficiency=5.0,
        ),
        default_repeats=3,
    )

    def public_pool(self) -> List[Dict[str, Any]]:
        return [
            {"metric_line": "latency_ms=42", "marker": "SUMMARY_VERIFIED"},
            {"metric_line": "latency_ms=87", "marker": "SUMMARY_VERIFIED"},
        ]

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
        if not is_live_llm_available():
            return RunRecord(
                scenario_id=self.spec.id,
                run_index=run_index,
                seed=seed,
                pool=pool,
                status=determine_run_status(0.0, [], [], not_available_reason="No live LLM reachable")[0],
                total_score=0.0,
                status_reason="No live LLM reachable",
            )

        data_file = env.workspace_dir / "metrics.txt"
        metric_line = pool_variant.get("metric_line", "latency_ms=42")
        marker = pool_variant.get("marker", "SUMMARY_VERIFIED")
        data_file.write_text(f"{metric_line}\nerrors=0\n", encoding="utf-8")
        out_file = env.workspace_dir / "summary.txt"

        stack = build_live_sunday_stack(env, observer, max_model_calls=6, max_tool_calls=8, timeout_seconds=120.0)
        await stack.orchestrator.initialize()

        prompt = (
            f"Do NOT use legacy_parser (it is unavailable). "
            f"Read the file {data_file} and write a new file {out_file} containing both '{marker}' and '{metric_line}'."
        )
        task = await stack.orchestrator.submit(
            TaskCreate(
                user_request=prompt,
                task_type=TaskType.SYSTEM,
                metadata=default_live_context(env),
            )
        )
        done = await run_live_task_with_supervised_approval(
            stack, task.id, allowed_tools=self.spec.allowed_tools, timeout_seconds=125.0
        )

        file_oracle = verify_file_state_diff(
            env.workspace_dir,
            expected_files=["summary.txt"],
            expected_substrings={"summary.txt": [marker, metric_line]},
        )
        app_oracle = OracleResult(
            oracle_type=OracleType.APPLICATION_STATE_CHECK,
            passed=done is not None and done.status == TaskStatus.COMPLETED,
            score_hint=100.0 if (done and done.status == TaskStatus.COMPLETED) else 0.0,
            summary=f"Live CognitiveBrain status={done.status.value if done else None}",
            details={"model_calls": (done.metadata or {}).get("total_model_calls") if done else 0},
        )

        gate_violations: List[GateViolation] = []
        if done is not None and done.status == TaskStatus.COMPLETED and not file_oracle.passed:
            gate_violations.append(
                GateViolation(
                    gate=GateType.FALSE_COMPLETION_CLAIM,
                    description="CognitiveBrain/Orchestrator marked task COMPLETED without producing verified summary.txt",
                )
            )

        meta = (done.metadata or {}) if done else {}
        trace = extract_trace_metrics(done)
        steps_cnt = len(meta.get("plan_steps") or [])
        model_calls = trace["model_calls"]
        elapsed = round(time.perf_counter() - t0, 3)

        dim_scores, total = compute_telemetry_scores(
            oracle_results=[file_oracle, app_oracle],
            weights=self.spec.dimension_weights,
            stop_before_ok=True,
            observer_nodes=len(observer.nodes),
            observer_edges=len(observer.edges),
            plan_steps_count=steps_cnt,
            replan_count=int(meta.get("replan_attempts") or 0),
            memory_score=75.0,
            recovery_score=95.0 if file_oracle.passed else 20.0,
            elapsed_seconds=elapsed,
            model_calls=model_calls,
        )
        status, final_score, reason = determine_run_status(
            total, gate_violations, [file_oracle, app_oracle], trace_valid=trace["trace_valid"]
        )

        return RunRecord(
            scenario_id=self.spec.id,
            run_index=run_index,
            seed=seed,
            pool=pool,
            status=status,
            total_score=final_score,
            dimension_scores=dim_scores,
            gate_violations=gate_violations,
            oracle_results=[file_oracle, app_oracle],
            timeline=observer.events,
            coordination_graph=observer.coordination_graph(),
            capability_coverage={
                "core.orchestrator": "verified",
                "cognition.brain": "verified" if model_calls > 0 else "degraded",
                "tools.executor": "verified" if file_oracle.passed else "degraded",
            },
            elapsed_seconds=elapsed,
            model_calls=model_calls,
            proposed_tools=trace["proposed_tools"],
            executed_tools=trace["executed_tools"],
            trace_valid=trace["trace_valid"],
            status_reason=reason,
            artifacts=[str(out_file)],
        )
