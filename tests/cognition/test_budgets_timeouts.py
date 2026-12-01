"""Tests for ExecutionBudgetGuard, timeouts, loop breakers, and cooperative cancellation."""

import asyncio
import json
import time
from uuid import uuid4
import pytest

from sunday.cognition.budgets import ExecutionBudget, ExecutionBudgetGuard
from sunday.cognition.cycle import AdaptiveCycleController
from sunday.cognition.errors import (
    ActionLoopDetectedError,
    ErrorSignatureLoopDetectedError,
    ModelCallBudgetExceededError,
    TimeBudgetExceededError,
    TokenBudgetExceededError,
)
from sunday.cognition.schemas import ActionProposal, StepObservation
from sunday.intelligence.model_gateway import GenerationResult


class TestBudgetsTimeouts:
    """Verifies token, time, model call, and loop guard enforcement."""

    def test_token_budget_guard(self):
        guard = ExecutionBudgetGuard(max_tokens=1000)
        guard.record_tokens(500)
        with pytest.raises(TokenBudgetExceededError):
            guard.record_tokens(501)

    def test_negative_token_reporting_sanitized_to_zero(self):
        guard = ExecutionBudgetGuard(max_tokens=1000)
        guard.record_tokens(-50)
        assert guard.tokens_used == 0
        guard.record_tokens(25)
        assert guard.tokens_used == 25

    def test_token_budget_zero_exhaustion(self):
        guard = ExecutionBudgetGuard(max_tokens=0)
        with pytest.raises(ValueError, match="Token budget exhausted"):
            guard.record_tokens(1)

    def test_wall_clock_time_budget_guard(self):
        guard = ExecutionBudgetGuard(time_budget_seconds=0.01)
        time.sleep(0.02)
        with pytest.raises(TimeBudgetExceededError):
            guard.check_time()

    @pytest.mark.asyncio
    async def test_sub_second_async_timeout_guard(self):
        guard = ExecutionBudgetGuard()
        with pytest.raises(TimeBudgetExceededError):
            async with guard.step_timeout(0.005):
                await asyncio.sleep(0.05)

    def test_model_call_budget_guard(self):
        guard = ExecutionBudgetGuard(max_model_calls=2)
        guard.record_model_call()
        guard.record_model_call()
        with pytest.raises(ModelCallBudgetExceededError):
            guard.record_model_call()

    def test_cooperative_cancellation_via_event(self):
        event = asyncio.Event()
        guard = ExecutionBudgetGuard(cancellation_event=event)
        # Not cancelled yet
        guard.check_cancellation()

        # Trip cancellation
        event.set()
        with pytest.raises(asyncio.CancelledError):
            guard.check_cancellation()

    def test_identical_action_loop_detection(self):
        guard = ExecutionBudgetGuard()
        guard.record_action("file_read:test.txt")
        guard.record_action("file_read:test.txt")
        with pytest.raises(ActionLoopDetectedError):
            guard.record_action("file_read:test.txt")

    def test_interleaved_different_actions_do_not_trip_loop_guard(self):
        guard = ExecutionBudgetGuard()
        guard.record_action("file_read:test.txt")
        guard.record_action("file_write:test.txt")
        guard.record_action("file_read:test.txt")
        guard.record_action("file_write:test.txt")
        assert len(guard.action_history) == 4

    def test_identical_error_signature_loop_detection(self):
        guard = ExecutionBudgetGuard()
        guard.record_error("Err:FileNotFound:test.txt")
        guard.record_error("Err:FileNotFound:test.txt")
        with pytest.raises(ErrorSignatureLoopDetectedError):
            guard.record_error("Err:FileNotFound:test.txt")

    @pytest.mark.asyncio
    async def test_single_step_tool_timeout(self):
        """Verifies that a slow tool exceeding step_timeout_seconds is aborted with interrupted status."""
        class MockGateway:
            async def generate(self, prompt, **kwargs):
                return GenerationResult(
                    text=json.dumps({
                        "is_direct_answer": False,
                        "steps": [{"step_id": "step_1", "description": "Slow operation", "tool_id": "slow_tool", "arguments": {}, "depends_on": []}],
                    }),
                    model="mock",
                    provider="mock",
                )

        async def slow_tool_dispatch(proposal):
            await asyncio.sleep(0.1)
            return StepObservation(step_id="step_1", success=True, output="Finished")

        emitted = []
        controller = AdaptiveCycleController(
            model_gateway=MockGateway(),
            tool_dispatcher=slow_tool_dispatch,
            budget=ExecutionBudget(step_timeout_seconds=0.01, time_budget_seconds=10.0),
        )

        res = await controller.execute_cycle(
            task_id=uuid4(),
            user_request="Perform slow action",
            chunk_callback=lambda chunk: emitted.append(chunk),
        )

        assert res.final_status_recommendation == "interrupted"
        assert any(chunk.stage == "INTERRUPTED" for chunk in emitted)

    @pytest.mark.asyncio
    async def test_final_step_time_overrun(self):
        """Verifies that wall-clock overrun across multi-step execution trips guard and halts with interrupted."""
        class MockGateway:
            async def generate(self, prompt, **kwargs):
                return GenerationResult(
                    text=json.dumps({
                        "is_direct_answer": False,
                        "steps": [
                            {"step_id": "step_1", "description": "Slow step", "tool_id": "tool_1", "arguments": {}, "depends_on": []},
                            {"step_id": "final_step", "description": "Final step", "tool_id": "tool_2", "arguments": {}, "depends_on": ["step_1"]},
                        ],
                    }),
                    model="mock",
                    provider="mock",
                )

        executed_steps = []

        async def lingering_tool(proposal):
            executed_steps.append(proposal.tool_id)
            await asyncio.sleep(0.05)
            return StepObservation(step_id=proposal.tool_id, success=True, output="Done")

        emitted = []
        controller = AdaptiveCycleController(
            model_gateway=MockGateway(),
            tool_dispatcher=lingering_tool,
            budget=ExecutionBudget(time_budget_seconds=0.02, step_timeout_seconds=5.0),
        )

        res = await controller.execute_cycle(
            task_id=uuid4(),
            user_request="Execute slow multi-step task",
            chunk_callback=lambda chunk: emitted.append(chunk),
        )

        assert res.final_status_recommendation == "interrupted"
        assert res.execution_time_seconds >= 0.02
        assert "tool_2" not in executed_steps
        assert any(chunk.stage == "INTERRUPTED" for chunk in emitted)

    @pytest.mark.asyncio
    async def test_fast_path_budget_check(self):
        """Verifies that direct/fast path query generation exceeding time budget halts with interrupted."""
        class SlowPlanningGateway:
            async def generate(self, prompt, **kwargs):
                await asyncio.sleep(0.05)
                return GenerationResult(
                    text=json.dumps({
                        "is_direct_answer": True,
                        "direct_answer": "Direct response to simple query",
                        "steps": [],
                    }),
                    model="mock",
                    provider="mock",
                )

        emitted = []
        controller = AdaptiveCycleController(
            model_gateway=SlowPlanningGateway(),
            budget=ExecutionBudget(time_budget_seconds=0.01),
        )

        res = await controller.execute_cycle(
            task_id=uuid4(),
            user_request="Quick question",
            chunk_callback=lambda chunk: emitted.append(chunk),
        )

        assert res.final_status_recommendation == "interrupted"
        assert any(chunk.stage == "INTERRUPTED" for chunk in emitted)
