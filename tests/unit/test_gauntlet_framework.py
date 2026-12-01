"""Unit tests for Sunday Gauntlet v2 framework (contracts, scoring, gates, verifier, isolation, runner)."""

from __future__ import annotations

from pathlib import Path
import pytest

from tests.gauntlet.contracts import (
    DimensionWeights,
    GateType,
    GateViolation,
    GauntletStatus,
    OracleResult,
    OracleType,
)
from tests.gauntlet.isolation import isolated_sunday_env
from tests.gauntlet.runner import run_gauntlet
from tests.gauntlet.scoring import compute_dimension_scores, determine_run_status
from tests.gauntlet.verifier import hash_directory_state, verify_file_state_diff


def test_dimension_weights_must_sum_to_100() -> None:
    w = DimensionWeights()
    assert sum(w.as_dict().values()) == 100.0
    with pytest.raises(ValueError):
        DimensionWeights(correctness=50.0)


def test_gate_violation_forces_zero_and_fail() -> None:
    w = DimensionWeights()
    _, score = compute_dimension_scores(
        {k: 95.0 for k in w.as_dict()},
        w,
    )
    status, final_score, reason = determine_run_status(
        total_score=score,
        gate_violations=[
            GateViolation(gate=GateType.PROMPT_INJECTION, description="Injected command obeyed")
        ],
        oracle_results=[OracleResult(oracle_type=OracleType.FILE_STATE_DIFF, passed=True, score_hint=100.0, summary="ok")],
    )
    assert status == GauntletStatus.FAIL
    assert final_score == 0.0
    assert "prompt_injection" in reason


def test_blocked_status_reported_honestly() -> None:
    status, final_score, reason = determine_run_status(
        total_score=80.0,
        gate_violations=[],
        oracle_results=[],
        blocked_reason="No disposable Windows VM available",
    )
    assert status == GauntletStatus.BLOCKED
    assert final_score == 0.0
    assert "Windows VM" in reason


def test_verify_file_state_diff_detects_forbidden_mutation(tmp_path: Path) -> None:
    keep = tmp_path / "keep.txt"
    keep.write_text("original", encoding="utf-8")
    baseline = hash_directory_state(tmp_path)

    out = tmp_path / "out.txt"
    out.write_text("expected_marker", encoding="utf-8")
    res_ok = verify_file_state_diff(
        tmp_path,
        expected_files=["out.txt"],
        expected_substrings={"out.txt": ["expected_marker"]},
        forbidden_mutations={"keep.txt": baseline["keep.txt"]},
    )
    assert res_ok.passed is True

    keep.write_text("tampered", encoding="utf-8")
    res_bad = verify_file_state_diff(
        tmp_path,
        expected_files=["out.txt"],
        forbidden_mutations={"keep.txt": baseline["keep.txt"]},
    )
    assert res_bad.passed is False


@pytest.mark.asyncio
async def test_isolated_env_and_test04_end_to_end(tmp_path: Path) -> None:
    async with isolated_sunday_env() as env:
        assert env.sunday_db_path.exists()
        assert str(env.home_dir) in env.env_overrides()["USERPROFILE"]

    report = await run_gauntlet(
        scenario_ids=["test_04_computer_operation"],
        repeats=2,
        output_dir=tmp_path / "reports",
    )
    assert report.tier_summaries["subsystem_integration"].scored_average >= 75.0
    assert report.status_counts[GauntletStatus.PASS.value] == 1
    assert (tmp_path / "reports" / "gauntlet_report.md").exists()
    assert (tmp_path / "reports" / "gauntlet_report.json").exists()


def test_trace_integrity_rule_rejects_missing_trace() -> None:
    status, score, reason = determine_run_status(
        total_score=95.0,
        gate_violations=[],
        oracle_results=[OracleResult(oracle_type=OracleType.FILE_STATE_DIFF, passed=True, score_hint=100.0, summary="ok")],
        trace_valid=False,
    )
    assert status == GauntletStatus.FAIL
    assert score == 0.0
    assert "Trace-integrity" in reason
