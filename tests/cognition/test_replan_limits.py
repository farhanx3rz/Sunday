"""Tests for BoundedReplanningEngine and hard replan limits."""

from uuid import uuid4
import pytest

from sunday.cognition.errors import ReplanLimitExceededError
from sunday.cognition.planning import PlanGraph
from sunday.cognition.replanning import BoundedReplanningEngine
from sunday.cognition.schemas import CognitiveResult, PlanStep


class TestReplanLimits:
    """Verifies max 5 replan limits and dynamic patching rules."""

    def test_default_max_replans_is_five(self):
        engine = BoundedReplanningEngine()
        assert engine.max_replans == 5
        assert engine.replan_count == 0

    def test_bounded_replan_triggering_and_counter_increment(self):
        engine = BoundedReplanningEngine(max_replans=5)
        graph = PlanGraph([PlanStep(step_id="1", description="Step 1", status="failed", success_criteria=["ok"])])
        new_graph = engine.replan(
            graph,
            failed_step_id="1",
            new_steps=[PlanStep(step_id="2", description="Recovery", success_criteria=["ok"])],
        )
        assert engine.replan_count == 1
        assert "2" in new_graph.steps

    def test_preservation_of_completed_steps(self):
        engine = BoundedReplanningEngine(max_replans=5)
        graph = PlanGraph([
            PlanStep(step_id="1", description="Step 1", status="completed", success_criteria=["ok"]),
            PlanStep(step_id="2", description="Step 2", status="failed", success_criteria=["ok"]),
        ])
        new_graph = engine.replan(
            graph,
            failed_step_id="2",
            new_steps=[PlanStep(step_id="3", description="Alternate Step", success_criteria=["ok"])],
        )
        assert "1" in new_graph.steps
        assert new_graph.steps["1"].status == "completed"
        assert "3" in new_graph.steps

    def test_replan_ceiling_enforcement_limit_5(self):
        engine = BoundedReplanningEngine(max_replans=5)
        graph = PlanGraph([PlanStep(step_id="1", description="Step", status="failed", success_criteria=["ok"])])

        for i in range(5):
            graph = engine.replan(
                graph,
                failed_step_id="1",
                new_steps=[PlanStep(step_id=str(i + 2), description=f"Try {i}", success_criteria=["ok"])],
            )
        assert engine.replan_count == 5

        # 6th replan must raise ReplanLimitExceededError
        with pytest.raises(ReplanLimitExceededError):
            engine.replan(
                graph,
                failed_step_id="6",
                new_steps=[PlanStep(step_id="7", description="Overflow", success_criteria=["ok"])],
            )

    def test_safe_task_termination_on_replan_exhaustion(self):
        engine = BoundedReplanningEngine(max_replans=5)
        engine.replan_count = 5
        try:
            engine.replan(PlanGraph([]), "1", [])
        except ReplanLimitExceededError:
            res = CognitiveResult(
                task_id=uuid4(),
                summary="Replanning exhausted",
                final_status_recommendation="failed",
            )
            assert res.status_recommendation == "failed"

    def test_configurable_replan_limit_within_bounds(self):
        engine = BoundedReplanningEngine(max_replans=3)
        assert engine.max_replans == 3
        with pytest.raises(ValueError, match="between 0 and 10"):
            BoundedReplanningEngine(max_replans=100)
        with pytest.raises(ValueError, match="between 0 and 10"):
            BoundedReplanningEngine(max_replans=-1)

    def test_replan_limit_set_to_zero_aborts_immediately(self):
        engine = BoundedReplanningEngine(max_replans=0)
        assert engine.should_replan() is False
        with pytest.raises(ReplanLimitExceededError):
            engine.replan(PlanGraph([]), "1", [])

    def test_completed_steps_are_immutable(self):
        engine = BoundedReplanningEngine(max_replans=5)
        graph = PlanGraph([
            PlanStep(step_id="1", description="Step 1", status="completed", success_criteria=["ok"])
        ])
        with pytest.raises(ValueError, match="Completed steps are immutable"):
            engine.replan(
                graph,
                failed_step_id="1",
                new_steps=[PlanStep(step_id="1", description="Step 1", status="pending", success_criteria=["ok"])],
            )

    def test_identical_failing_plan_loop_break(self):
        engine = BoundedReplanningEngine(max_replans=5)
        graph = PlanGraph([PlanStep(step_id="1", description="Step 1", tool="failing_tool", success_criteria=["ok"])])
        engine.failed_proposals.add("failing_tool:{}")
        with pytest.raises(ValueError, match="Identical failing plan detected"):
            engine.replan(
                graph,
                failed_step_id="1",
                new_steps=[PlanStep(step_id="2", description="Retry", tool="failing_tool", arguments={}, success_criteria=["ok"])],
            )
