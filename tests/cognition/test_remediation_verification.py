"""Regression tests for Phase 1: OutcomeVerifier, MetacognitiveEvaluator, and Orchestrator fail-closed semantics."""

from __future__ import annotations

import uuid
import pytest

from sunday.cognition.evaluation import MetacognitiveEvaluator
from sunday.cognition.outcome_verifier import (
    OutcomeVerifier,
    VerificationPolicy,
    VerificationStatus,
)
from sunday.cognition.planning import PlanGraph, PlanStep
from sunday.cognition.schemas import CognitiveResult, StepObservation, TaskRecommendation
from sunday.core.orchestrator import Orchestrator
from sunday.core.persistence import AsyncTaskManager, InMemoryTaskStore
from sunday.core.task_models import TaskCreate, TaskStatus, TaskType


def test_outcome_verifier_never_returns_passed_when_skipped_or_empty() -> None:
    pg = PlanGraph([PlanStep(step_id="s1", description="Check", tool="system.clock", arguments={}, success_criteria=["clock returned"])])
    # Unwired executor -> NOT_VERIFIED, never PASSED
    rep_unwired = OutcomeVerifier.verify("check time", pg, [], has_live_tool_executor=False)
    assert rep_unwired.status == VerificationStatus.NOT_VERIFIED
    assert rep_unwired.verified is False
    assert rep_unwired.passed is False
    assert rep_unwired.reason == "live_tool_executor_unavailable"

    # Live executor but 0 matching checks on conversational task -> NOT_VERIFIED, verified=False
    rep_empty = OutcomeVerifier.verify("hello there", pg, [], has_live_tool_executor=True)
    assert rep_empty.status == VerificationStatus.NOT_VERIFIED
    assert rep_empty.verified is False
    assert rep_empty.policy == VerificationPolicy.NOT_REQUIRED

    # Live executor requesting an output file that was never produced -> FAILED
    rep_missing = OutcomeVerifier.verify("write summary into missing_report.md", pg, [], has_live_tool_executor=True)
    assert rep_missing.status == VerificationStatus.FAILED
    assert rep_missing.verified is False
    assert rep_missing.passed is False


def test_metacognitive_evaluator_catches_nested_codes_empty_and_mixed_outputs() -> None:
    # Nested return_code != 0 inside success=True dict fails
    obs_nested = StepObservation(
        step_id="s1",
        action="system.run_command",
        success=True,
        status="COMPLETED",
        output={"result": {"exit_code": 2}, "stdout": "done"},
    )
    ev1 = MetacognitiveEvaluator.evaluate_step("run command", obs_nested)
    assert ev1["passed"] is False
    assert ev1["outcome"] == "FAILURE"

    # Empty dict output fails when criteria requires content/evidence
    obs_empty = StepObservation(step_id="s2", action="files.read_text", success=True, status="COMPLETED", output={})
    ev2 = MetacognitiveEvaluator.evaluate_step("verify file content", obs_empty)
    assert ev2["passed"] is False

    # Structured output with error/mixed signal fails
    obs_mixed = StepObservation(
        step_id="s3",
        action="system.run_command",
        success=True,
        status="COMPLETED",
        output={"return_code": 0, "stdout": "Created temp file", "stderr": "fatal error during write"},
    )
    ev3 = MetacognitiveEvaluator.evaluate_step("create output", obs_mixed)
    assert ev3["passed"] is False

    # Benign "0 errors" does not false-fail
    ev4 = MetacognitiveEvaluator.evaluate_step("run tests", "10 passed, 0 errors")
    assert ev4["passed"] is True

    # HTTP status_code 200 is not treated as a non-zero process return code
    obs_http = StepObservation(
        step_id="s4",
        action="browser.open_url",
        success=True,
        status="COMPLETED",
        output={"status_code": 200, "title": "OK"},
    )
    ev5 = MetacognitiveEvaluator.evaluate_step("open page", obs_http)
    assert ev5["passed"] is True


@pytest.mark.asyncio
async def test_orchestrator_fails_closed_on_unknown_recommendation_and_enforces_transitions() -> None:
    class _WeirdBrain:
        async def process_task(self, *, task_id, user_request, context):
            return CognitiveResult(
                task_id=task_id,
                final_status_recommendation="mystery_status_xyz",
                summary="Unknown outcome",
            )

    mgr = AsyncTaskManager(store=InMemoryTaskStore())
    orch = Orchestrator(task_manager=mgr, brain=_WeirdBrain(), require_cognitive_brain=True)
    task = await mgr.create(TaskCreate(user_request="do work", task_type=TaskType.SYSTEM))
    await mgr.update_status(task.id, TaskStatus.QUEUED)
    await mgr.update_status(task.id, TaskStatus.RUNNING)

    await orch._cognitive_execution_handler(task.id)
    updated = await mgr.get(task.id)
    assert updated is not None
    assert updated.status == TaskStatus.FAILED
    assert "Invalid cognitive recommendation" in (updated.error or "")

    # Illegal transition: WAITING_APPROVAL -> COMPLETED must raise ValueError, not silently no-op
    t2 = await mgr.create(TaskCreate(user_request="approval test", task_type=TaskType.SYSTEM))
    await mgr.update_status(t2.id, TaskStatus.QUEUED)
    await mgr.update_status(t2.id, TaskStatus.RUNNING)
    await mgr.update_status(t2.id, TaskStatus.WAITING_APPROVAL)
    with pytest.raises(ValueError):
        await mgr.update_status(t2.id, TaskStatus.COMPLETED)

    # Cancel sets cancelled=True and is idempotent
    t3 = await mgr.create(TaskCreate(user_request="cancel test", task_type=TaskType.SYSTEM))
    await mgr.update_status(t3.id, TaskStatus.QUEUED)
    c1 = await orch.cancel(t3.id)
    assert c1.status == TaskStatus.CANCELLED
    assert c1.cancelled is True
    c2 = await mgr.update_status(t3.id, TaskStatus.CANCELLED)
    assert c2.status == TaskStatus.CANCELLED
    assert TaskRecommendation.COMPLETED.value == "completed"
