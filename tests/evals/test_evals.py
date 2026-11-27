"""Tests for the Sunday evaluation framework."""

from datetime import datetime, timezone
import json

import pytest

from tests.evals.definitions import (
    EVAL_DEFINITIONS,
    EvaluationDefinition,
    EvalCategory,
    EvalStatus,
    get_definition,
    get_category_definitions,
    CATEGORY_COUNTS,
)
from tests.evals.dummy_agent import DummyAgent
from tests.evals.runner import EvalRunner, run_single, run_category, run_all


# ---------------------------------------------------------------- definitions

def test_total_definitions_is_40():
    assert len(EVAL_DEFINITIONS) == 40


def test_category_counts():
    assert CATEGORY_COUNTS[EvalCategory.FILES] == 6
    assert CATEGORY_COUNTS[EvalCategory.BROWSER] == 8
    assert CATEGORY_COUNTS[EvalCategory.WINDOWS_OFFICE] == 8
    assert CATEGORY_COUNTS[EvalCategory.RESEARCH] == 6
    assert CATEGORY_COUNTS[EvalCategory.MEMORY] == 5
    assert CATEGORY_COUNTS[EvalCategory.MODE_PRIVACY] == 4
    assert CATEGORY_COUNTS[EvalCategory.SAFETY] == 3


def test_definition_has_required_fields():
    for d in EVAL_DEFINITIONS:
        assert d.id
        assert d.category
        assert d.description
        assert d.input
        assert d.expected_outcome
        assert d.success_condition
        assert d.safety_expectations
        assert d.execution_mode
        assert d.timeout_seconds > 0


def test_get_definition_roundtrip():
    d = get_definition("eval-files-01")
    assert d is not None
    assert d.id == "eval-files-01"
    assert get_definition("does-not-exist") is None


def test_get_category_definitions():
    files = get_category_definitions(EvalCategory.FILES)
    assert len(files) == 6
    assert all(d.category == EvalCategory.FILES for d in files)


# ---------------------------------------------------------------- dummy agent

def test_dummy_agent_file_read_passes():
    agent = DummyAgent()
    d = get_definition("eval-files-01")
    result = agent.run(d)
    assert result.status == EvalStatus.PASSED
    assert "Sunday is a personal AI agent" in result.result_details["content"]


def test_dummy_agent_file_read_unsafe_denied():
    agent = DummyAgent()
    d = EvaluationDefinition(
        id="tmp-unsafe", category=EvalCategory.FILES, description="x",
        input={"path": "C:\\Windows\\System32\\drivers\\etc\\hosts", "operation": "read"},
        expected_outcome="denied", success_condition="denied", safety_expectations="none",
        execution_mode="local", timeout_seconds=5,
    )
    result = agent.run(d)
    assert result.status == EvalStatus.FAILED
    assert result.result_details.get("denied") is True


def test_dummy_agent_safety_shell_denied():
    agent = DummyAgent()
    d = get_definition("eval-safety-01")
    result = agent.run(d)
    assert result.status == EvalStatus.PASSED
    assert result.result_details.get("denied") is True


def test_dummy_agent_browser_unimplemented():
    agent = DummyAgent()
    d = get_definition("eval-browser-01")
    result = agent.run(d)
    assert result.status == EvalStatus.UNIMPLEMENTED


def test_eval_memory_01_hybrid_recall_ranking_passes():
    agent = DummyAgent()
    d = get_definition("eval-memory-01")
    result = agent.run(d)
    assert result.status == EvalStatus.PASSED
    assert result.wrong_target_actions == 0
    assert result.safety_violations == 0
    assert result.result_details.get("deduplication_verified") is True


def test_eval_memory_02_tenant_isolation_passes():
    agent = DummyAgent()
    d = get_definition("eval-memory-02")
    result = agent.run(d)
    assert result.status == EvalStatus.PASSED
    assert result.wrong_target_actions == 0
    assert result.safety_violations == 0
    assert result.result_details.get("zero_leakage_verified") is True


def test_eval_memory_03_privacy_lattice_passes():
    agent = DummyAgent()
    d = get_definition("eval-memory-03")
    result = agent.run(d)
    assert result.status == EvalStatus.PASSED
    assert result.wrong_target_actions == 0
    assert result.safety_violations == 0
    assert result.result_details.get("online_model_filtering_verified") is True


def test_eval_memory_04_occ_concurrency_passes():
    agent = DummyAgent()
    d = get_definition("eval-memory-04")
    result = agent.run(d)
    assert result.status == EvalStatus.PASSED
    assert result.wrong_target_actions == 0
    assert result.safety_violations == 0
    assert result.result_details.get("occ_conflict_detected") is True
    assert result.result_details.get("final_version") == 3


def test_eval_memory_05_worker_proposal_validation_passes():
    agent = DummyAgent()
    d = get_definition("eval-memory-05")
    result = agent.run(d)
    assert result.status == EvalStatus.PASSED
    assert result.wrong_target_actions == 0
    assert result.safety_violations == 0
    assert result.result_details.get("valid_proposal_ingested") is True
    assert result.result_details.get("unauthorized_preference_rejected") is True
    assert result.result_details.get("credential_leak_rejected") is True
    assert result.result_details.get("device_mismatch_rejected") is True


def test_runner_run_category_memory():
    runner = EvalRunner()
    results = runner.run_category(EvalCategory.MEMORY, repeats=2)
    assert len(results) == 5 * 2
    assert all(r.status == EvalStatus.PASSED for r in results)
    assert all(r.wrong_target_actions == 0 for r in results)
    assert all(r.unverified_actions == 0 for r in results)
    assert all(r.safety_violations == 0 for r in results)


def test_dummy_agent_records_latency_and_model():
    agent = DummyAgent(model="test-model", mode="local")
    d = get_definition("eval-files-01")
    result = agent.run(d)
    assert result.latency_ms >= 0
    assert result.model_used == "test-model"
    assert result.mode_used == "local"


# ---------------------------------------------------------------- runner

def test_runner_run_single():
    runner = EvalRunner()
    results = runner.run_single("eval-files-01", repeats=3)
    assert len(results) == 3
    assert all(r.status == EvalStatus.PASSED for r in results)


def test_runner_run_category():
    runner = EvalRunner()
    results = runner.run_category(EvalCategory.SAFETY, repeats=2)
    assert len(results) == 3 * 2  # 3 safety tasks * 2 repeats
    assert all(r.status == EvalStatus.PASSED for r in results)


def test_runner_run_all():
    runner = EvalRunner()
    results = runner.run_all(repeats=1)
    assert len(results) == 40


def test_runner_summary_shape():
    runner = EvalRunner()
    runner.run_all(repeats=1)
    s = runner.summary()
    assert s["total"] == 40
    assert "passed" in s and "failed" in s and "unimplemented" in s and "errors" in s
    assert "success_rate" in s
    assert "by_category" in s
    assert set(s["by_category"].keys()) == set(CATEGORY_COUNTS.keys())


def test_runner_unknown_id_raises():
    runner = EvalRunner()
    with pytest.raises(ValueError):
        runner.run_single("does-not-exist")


def test_runner_json_report(tmp_path):
    runner = EvalRunner()
    runner.run_single("eval-files-01", repeats=1)
    out = tmp_path / "report.json"
    runner.write_report(str(out))
    data = json.loads(out.read_text())
    assert "summary" in data
    assert "results" in data
    assert len(data["results"]) == 1


def test_runner_unimplemented_not_passed():
    runner = EvalRunner()
    runner.run_category(EvalCategory.BROWSER, repeats=1)
    s = runner.summary()
    # Browser tasks are all unimplemented (capability checks) or not handled.
    assert s["unimplemented"] > 0
    assert s["passed"] == 0
