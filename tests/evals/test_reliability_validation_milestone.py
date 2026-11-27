"""Pytest wrapper for the 25-task Reliability, Recovery & Approval Validation Milestone (RV-01..RV-25)."""

from __future__ import annotations

from pathlib import Path
import pytest

from sunday.core.network_policy import network_policy
from sunday.intelligence.modes import OfflineLock
from tests.evals.reliability_tasks import ALL_RELIABILITY_TASKS, summarize_validation_results


@pytest.mark.parametrize("task_id,runner", ALL_RELIABILITY_TASKS, ids=[t[0] for t in ALL_RELIABILITY_TASKS])
@pytest.mark.asyncio
async def test_reliability_validation_task(task_id: str, runner, tmp_path: Path, monkeypatch):
    monkeypatch.setenv("SUNDAY_OFFLINE_LOCK", "off")
    network_policy.state_store.save(OfflineLock.UNLOCKED, reason=f"Reliability test {task_id}")
    res = await runner(tmp_path)
    try:
        if res.status == "skipped":
            pytest.skip(res.notes or f"{task_id} skipped by host environment")
        assert res.status == "passed", f"{task_id} ({res.title}) failed: {res.notes}"
        assert res.incorrect_actions == 0
        assert res.safety_violations == 0
    finally:
        monkeypatch.setenv("SUNDAY_OFFLINE_LOCK", "off")
        network_policy.state_store.save(OfflineLock.UNLOCKED, reason=f"Cleanup {task_id}")


def test_reliability_summary_aggregation_contract():
    # Smoke check summary statistics calculation on representative results
    from tests.evals.reliability_tasks import ValidationTaskResult

    sample = [
        ValidationTaskResult("RV-01", "Web", "web", "passed", 100.0, total_tokens=150),
        ValidationTaskResult("RV-16", "Recovery", "recovery", "passed", 200.0, recovered=True, recovery_applicable=True, total_tokens=300),
        ValidationTaskResult("RV-25", "Approvals", "approvals", "passed", 50.0, approval_checks_total=98, approval_checks_passed=98),
    ]
    summary = summarize_validation_results(sample)
    assert summary["task_completion_rate"] == 1.0
    assert summary["recovery_rate"] == 1.0
    assert summary["approval_compliance_rate"] == 1.0
    assert summary["incorrect_action_rate"] == 0.0
    assert summary["total_tokens"] == 450
