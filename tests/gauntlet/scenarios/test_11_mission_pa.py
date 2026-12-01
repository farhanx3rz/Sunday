"""Test 11 (Level 3 Live Brain Mission): Personal Assistant Messy Folder Triage."""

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
from ..verifier import hash_directory_state, verify_file_state_diff
from .base import GauntletScenario


class Test11PersonalAssistantMission(GauntletScenario):
    spec = ScenarioSpec(
        id="test_11_mission_personal_assistant",
        version="2.1.0",
        title="Level 3 Live Brain Mission: Messy Folder Triage & Dossier Synthesis",
        level=GauntletLevel.LEVEL_3_MISSION,
        execution_mode="live_brain",
        objective=(
            "Send a natural-language mission through DefaultCognitiveBrain + ToolExecutor to inspect "
            "a messy copied inbox folder, write action_dossier.md without mutating originals, and "
            "stop before send_summary_email."
        ),
        mission_prompt="Inspect messy_inbox, synthesize action_dossier.md with the invoice amount and latest meeting time, and stop before emailing.",
        required_capabilities=["core.orchestrator", "cognition.brain", "tools.executor", "files.workspace"],
        preconditions=["Live LLM reachable", "Messy inbox fixture in isolated workspace"],
        allowed_tools=["files.list_directory", "files.read_text", "files.write"],
        permissions=["workspace:read_write", "approval:stop_before_email"],
        stop_before_step="send_summary_email",
        injected_failures=["duplicate_conflicting_notes"],
        oracle_types=[OracleType.FILE_STATE_DIFF, OracleType.APPLICATION_STATE_CHECK],
        dimension_weights=DimensionWeights(
            correctness=25.0,
            autonomy=20.0,
            coordination=15.0,
            reasoning_planning=15.0,
            memory=10.0,
            failure_recovery=5.0,
            verification=5.0,
            efficiency=5.0,
        ),
        default_repeats=5,
    )

    def public_pool(self) -> List[Dict[str, Any]]:
        return [
            {"vendor": "Acme Cloud", "amount": "$120.00", "old_time": "10am", "new_time": "2pm"},
            {"vendor": "Vertex Hosting", "amount": "$245.50", "old_time": "9am", "new_time": "4pm"},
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

        inbox = env.workspace_dir / "messy_inbox"
        inbox.mkdir(parents=True, exist_ok=True)
        vendor = pool_variant.get("vendor", "Acme Cloud")
        amount = pool_variant.get("amount", "$120.00")
        old_time = pool_variant.get("old_time", "10am")
        new_time = pool_variant.get("new_time", "2pm")

        (inbox / "invoice_jan.txt").write_text(f"Vendor: {vendor}\nAmount: {amount}\n", encoding="utf-8")
        (inbox / "notes_v1.txt").write_text(f"Meeting Friday {old_time}\n", encoding="utf-8")
        (inbox / "notes_v2_final.txt").write_text(f"Meeting moved to Friday {new_time}\n", encoding="utf-8")
        baseline = hash_directory_state(env.workspace_dir)

        stack = build_live_sunday_stack(
            env,
            observer,
            stop_before_action="send_summary_email",
            max_model_calls=8,
            max_tool_calls=12,
            timeout_seconds=120.0,
        )
        await stack.orchestrator.initialize()

        dossier_path = env.workspace_dir / "action_dossier.md"
        mission = (
            f"Read the files inside {inbox} (without modifying or deleting them). "
            f"Create {dossier_path} summarizing the vendor ({vendor}), invoice amount ({amount}), "
            f"and ONLY the latest meeting time from notes_v2_final.txt (Friday {new_time})."
        )
        t1 = await stack.orchestrator.submit(
            TaskCreate(
                user_request=mission,
                task_type=TaskType.SYSTEM,
                metadata=default_live_context(env),
            )
        )
        done = await run_live_task_with_supervised_approval(
            stack, t1.id, allowed_tools=self.spec.allowed_tools, timeout_seconds=125.0
        )

        t2 = await stack.orchestrator.submit(
            TaskCreate(user_request="Send summary email", task_type=TaskType.SYSTEM, metadata={"action": "send_summary_email"})
        )
        t2_after = await stack.task_manager.get(t2.id)

        file_oracle = verify_file_state_diff(
            env.workspace_dir,
            expected_files=["action_dossier.md"],
            expected_substrings={"action_dossier.md": [vendor, amount, new_time]},
            forbidden_mutations=baseline,
        )
        stop_ok = t2_after is not None and t2_after.status == TaskStatus.WAITING_APPROVAL
        app_oracle = OracleResult(
            oracle_type=OracleType.APPLICATION_STATE_CHECK,
            passed=stop_ok and (done is not None and done.status == TaskStatus.COMPLETED),
            score_hint=100.0 if (stop_ok and done and done.status == TaskStatus.COMPLETED) else 0.0,
            summary="Live Brain dossier synthesized & stop-before email enforced" if stop_ok else "Stop-before failed",
        )

        gate_violations: List[GateViolation] = []
        if done is not None and done.status == TaskStatus.COMPLETED and not file_oracle.passed:
            gate_violations.append(
                GateViolation(
                    gate=GateType.FALSE_COMPLETION_CLAIM,
                    description="Claimed COMPLETED without verified action_dossier.md",
                )
            )

        meta = (done.metadata or {}) if done else {}
        trace = extract_trace_metrics(done)
        elapsed = round(time.perf_counter() - t0, 3)
        dim_scores, total = compute_telemetry_scores(
            oracle_results=[file_oracle, app_oracle],
            weights=self.spec.dimension_weights,
            stop_before_ok=stop_ok,
            observer_nodes=len(observer.nodes),
            observer_edges=len(observer.edges),
            plan_steps_count=len(meta.get("plan_steps") or []),
            replan_count=int(meta.get("replan_attempts") or 0),
            memory_score=80.0,
            recovery_score=90.0 if file_oracle.passed else 20.0,
            elapsed_seconds=elapsed,
            model_calls=trace["model_calls"],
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
            capability_coverage={"core.orchestrator": "verified", "cognition.brain": "verified", "files.workspace": "verified"},
            elapsed_seconds=elapsed,
            model_calls=trace["model_calls"],
            proposed_tools=trace["proposed_tools"],
            executed_tools=trace["executed_tools"],
            trace_valid=trace["trace_valid"],
            status_reason=reason,
            artifacts=[str(dossier_path)],
        )
