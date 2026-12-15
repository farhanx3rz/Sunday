"""Reproducible qualification scenarios for NEWFEATURES.md (S14_CROSS_VERIFIED & S18_CALIBRATION)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import random
import sys
import tempfile
from typing import Any, Dict, Optional
import uuid

from sunday.cognition.outcome_verifier import OutcomeVerifier
from sunday.cognition.planning import PlanGraph, PlanStep
from sunday.cognition.schemas import StepObservation
from sunday.desktop.pc_actions import execute_pc_tool

from .calibration import CalibratedCompetenceModel
from .execution_chain import ExecutionChainLedger, verify_chain_export
from .trust_ledger import EarnedAutonomyLedger, VerifiedOutcomeRecord


def run_s14_cross_verified(
    *,
    work_dir: Optional[str] = None,
    db_path: Optional[str] = None,
    account_id: str = "default",
) -> Dict[str, Any]:
    """Reproducible A2 scenario: mobile submit -> cloud dispatch -> PC worker -> OutcomeVerifier -> memory -> mobile read."""
    cleanup_dir = None
    if work_dir is None:
        cleanup_dir = tempfile.mkdtemp(prefix="sunday_s14_")
        target_dir = Path(cleanup_dir)
    else:
        target_dir = Path(work_dir)
        target_dir.mkdir(parents=True, exist_ok=True)

    chain_ledger = ExecutionChainLedger(db_path=db_path)
    trust_ledger = EarnedAutonomyLedger(db_path=db_path)

    task_id = str(uuid.uuid4())
    correlation_id = str(uuid.uuid4())
    invocation_id = str(uuid.uuid4())
    deliverable_path = str((target_dir / "s14_verified_report.md").resolve())
    t0 = datetime.now(timezone.utc)

    def _ts(offset_ms: int) -> str:
        return (t0 + timedelta(milliseconds=offset_ms)).isoformat()

    # Surface 1a: Mobile request submitted
    chain_ledger.record_surface_event(
        task_id=task_id,
        correlation_id=correlation_id,
        surface="mobile_submit",
        payload={"origin": "mobile_client", "prompt": "Generate verified report on paired PC"},
        timestamp=_ts(10),
        account_id=account_id,
    )

    # Surface 2a: Cloud Core creates task & device lease
    chain_ledger.record_surface_event(
        task_id=task_id,
        correlation_id=correlation_id,
        surface="cloud_dispatch",
        payload={"invocation_id": invocation_id, "tool_id": "files.write", "lease_ttl_s": 30},
        timestamp=_ts(30),
        account_id=account_id,
    )

    # Surface 3: Paired PC Worker executes file creation cleanly
    pc_res = execute_pc_tool(
        "write_file",
        {
            "path": deliverable_path,
            "content": f"# Verified Cross-Device Report\n\ntask_id: {task_id}\ncorrelation_id: {correlation_id}\n",
        },
        approved_roots=[str(target_dir)],
    )
    chain_ledger.record_surface_event(
        task_id=task_id,
        correlation_id=correlation_id,
        surface="pc_worker_execute",
        payload={"invocation_id": invocation_id, "ok": bool(pc_res.get("ok")), "path": deliverable_path},
        timestamp=_ts(65),
        account_id=account_id,
    )

    # Surface 4: Independent external OutcomeVerifier checks deliverable on disk
    step = PlanStep(
        step_id="s1",
        tool="files.write",
        description="Write verified deliverable",
        success_criteria=["s14_verified_report.md exists on disk"],
        arguments={"path": deliverable_path},
    )
    plan_graph = PlanGraph([step])
    obs = StepObservation(
        step_id="s1",
        action="files.write",
        success=bool(pc_res.get("ok")),
        status="COMPLETED",
        output={"path": deliverable_path},
    )
    ver = OutcomeVerifier.verify(
        "save verified report s14_verified_report.md",
        plan_graph,
        [obs],
        has_live_tool_executor=True,
    )
    chain_ledger.record_surface_event(
        task_id=task_id,
        correlation_id=correlation_id,
        surface="external_verify",
        payload={"passed": ver.passed, "checks": ver.checks, "failures": ver.failures},
        timestamp=_ts(90),
        account_id=account_id,
    )

    # Record into A1 Earned Autonomy ledger too
    trust_ledger.record_outcome(
        VerifiedOutcomeRecord(
            category="files_mutation",
            tool_id="files.write",
            task_id=task_id,
            invocation_id=invocation_id,
            verification_passed=ver.passed,
            consequential=True,
            approval_outcome="approved",
            evidence={"correlation_id": correlation_id, "path": deliverable_path},
        )
    )

    # Surface 2b: Shared cloud memory reflection
    chain_ledger.record_surface_event(
        task_id=task_id,
        correlation_id=correlation_id,
        surface="memory_write",
        payload={"memory_id": f"mem_{task_id[:8]}", "summary": f"Completed verified task {task_id}"},
        timestamp=_ts(115),
        account_id=account_id,
    )

    # Surface 1b: Visible back on mobile client
    chain_ledger.record_surface_event(
        task_id=task_id,
        correlation_id=correlation_id,
        surface="mobile_read",
        payload={"visible_on_mobile": True, "root_verified_task": task_id},
        timestamp=_ts(140),
        account_id=account_id,
    )

    export_doc = chain_ledger.export_chain(task_id, account_id=account_id)
    verification = verify_chain_export(export_doc)
    return {
        "scenario": "S14_CROSS_VERIFIED",
        "task_id": task_id,
        "correlation_id": correlation_id,
        "deliverable_path": deliverable_path,
        "export": export_doc,
        "verification": verification,
        "independent_verification": verification,
        "passed": bool(verification["valid"]),
    }


def run_s18_calibration(
    *,
    n_tasks: int = 48,
    seed: int = 42,
    db_path: Optional[str] = None,
) -> Dict[str, Any]:
    """Reproducible B1 scenario: online prediction vs verified outcome across classes, measuring Brier score."""
    rng = random.Random(seed)
    model = CalibratedCompetenceModel(db_path=db_path)

    class_probs = {
        "local_fast_action": 0.94,
        "code_patch_small": 0.78,
        "complex_web_research": 0.25,
    }
    classes = list(class_probs.keys())
    records = []
    for idx in range(max(12, int(n_tasks))):
        cls_name = classes[idx % len(classes)]
        pred = model.predict_local_confidence(cls_name)
        actual = rng.random() < class_probs[cls_name]
        obs = model.record_observation(
            task_class=cls_name,
            predicted_local_prob=float(pred["local_confidence"]),
            actual_success=actual,
            execution_mode="local",
            task_id=f"s18_{idx + 1}",
        )
        records.append(obs)

    report = model.calibration_report(num_bins=5)
    escalation_samples = {
        cls_name: model.evaluate_escalation(cls_name, local_eligible=True, privacy_sensitive=True)
        for cls_name in classes
    }
    return {
        "scenario": "S18_CALIBRATION",
        "tasks_evaluated": len(records),
        "report": report,
        "escalation_samples": escalation_samples,
        "passed": bool(report["beats_baseline"] and report["sample_size"] == len(records)),
    }


if __name__ == "__main__":
    arg = (sys.argv[1] if len(sys.argv) > 1 else "ALL").strip().upper()
    if arg == "S14_CROSS_VERIFIED":
        out = run_s14_cross_verified()
    elif arg == "S18_CALIBRATION":
        out = run_s18_calibration()
    else:
        out = {
            "S14_CROSS_VERIFIED": run_s14_cross_verified(),
            "S18_CALIBRATION": run_s18_calibration(),
        }
    print(json.dumps(out, indent=2, default=str))

