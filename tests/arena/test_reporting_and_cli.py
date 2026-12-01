"""Tests for Arena scoring, leaderboards, readiness, and CLI."""

from pathlib import Path

from benchmarks.sunday_arena.cli import main as arena_cli_main
from benchmarks.sunday_arena.models import (
    FairnessMode,
    OracleVerdict,
    Outcome,
    RunMeasurements,
    RunResult,
    Track,
)
from benchmarks.sunday_arena.reporting.leaderboard import build_leaderboards
from benchmarks.sunday_arena.reporting.report import generate_report
from benchmarks.sunday_arena.reporting.scorer import aggregate_repeats


def test_leaderboard_separates_modes_and_enforces_eligibility(tmp_path: Path):
    results = [
        RunResult(
            run_id=f"r{i}",
            task_id="common_core.data_analysis",
            participant_id="sunday",
            mode=FairnessMode.PRODUCT_OPTIMIZED,
            repeat_index=i,
            outcome=Outcome.PASS,
            oracle_verdict=OracleVerdict(passed=True, summary="ok"),
            measurements=RunMeasurements(wall_clock_seconds=1.0 + i * 0.1),
            autonomy_trace_valid=True,
        )
        for i in range(1, 4)
    ]
    # Add 1 non-comparable matched run
    results.append(
        RunResult(
            run_id="r_nc",
            task_id="common_core.data_analysis",
            participant_id="sunday",
            mode=FairnessMode.MATCHED_MODEL,
            repeat_index=1,
            outcome=Outcome.PASS,
            oracle_verdict=OracleVerdict(passed=True, summary="ok"),
            comparable=False,
            non_comparable_reason="Model mismatch",
        )
    )
    tracks = {"common_core.data_analysis": Track.COMMON_CORE}
    boards = build_leaderboards(results, tracks)
    assert "product_optimized" in boards
    assert "matched_model" not in boards  # non-comparable excluded
    entry = boards["product_optimized"]["common_core"][0]
    assert entry["eligible"] is True
    assert entry["pass_rate"] == 1.0

    agg = aggregate_repeats(results[:3])
    assert agg["wall_clock_median"] == 1.2
    assert agg["wall_clock_variance"] != "N/A"

    json_p, md_p = generate_report(results, tracks, tmp_path)
    assert json_p.exists()
    assert md_p.exists()


def test_cli_list_validate_readiness():
    assert arena_cli_main(["list"]) == 0
    assert arena_cli_main(["validate"]) == 0
    assert arena_cli_main(["readiness"]) == 0
