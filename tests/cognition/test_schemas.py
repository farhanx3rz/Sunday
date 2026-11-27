"""Tests for Sunday Cognitive Core schemas and canonical proposal hashing."""

from datetime import datetime, timezone
from uuid import UUID, uuid4
import pytest
from pydantic import ValidationError

from sunday.cognition.context import ContextWindowManager
from sunday.cognition.errors import ProposalHashMismatchError
from sunday.cognition.schemas import (
    ActionProposal,
    CognitiveResult,
    CognitiveThoughtChunk,
    Intent,
    PlanStep,
    StepObservation,
    StepStatus,
    compute_canonical_proposal_hash,
)
from sunday.intelligence.task_classifier import PrivacyLevel


class TestIntentSchema:
    """Verifies Intent model parsing, defaults, validation, and aliases."""

    def test_intent_defaults_and_fields(self):
        intent = Intent(goal="Analyze database logs")
        assert isinstance(intent.task_id, UUID)
        assert intent.goal == "Analyze database logs"
        assert intent.constraints == []
        assert intent.success_criteria == []
        assert intent.task_category == "general"
        assert intent.category == "general"
        assert intent.privacy_level == PrivacyLevel.INTERNAL
        assert intent.deadline is None
        assert intent.time_budget_seconds is None
        assert intent.clarification_required is False
        assert intent.clarification_reason is None
        assert intent.confidence == 1.0

    def test_intent_privacy_level_coercion(self):
        intent = Intent(goal="Export keys", privacy_level="sensitive")
        assert intent.privacy_level == PrivacyLevel.SENSITIVE

        intent_invalid = Intent(goal="Export keys", privacy_level="non_existent")
        assert intent_invalid.privacy_level == PrivacyLevel.INTERNAL

    def test_intent_category_alias(self):
        intent = Intent(goal="Write script", category="coding")
        assert intent.task_category == "coding"
        assert intent.category == "coding"

    def test_intent_empty_goal_rejected(self):
        with pytest.raises(ValidationError):
            Intent(goal="")

    def test_intent_json_roundtrip(self):
        intent = Intent(
            goal="Deploy service",
            constraints=["no downtime"],
            success_criteria=["service responds 200"],
            category="deployment",
            privacy_level=PrivacyLevel.PRIVATE,
            time_budget_seconds=120.0,
        )
        json_data = intent.model_dump_json()
        restored = Intent.model_validate_json(json_data)
        assert restored.task_id == intent.task_id
        assert restored.goal == intent.goal
        assert restored.privacy_level == PrivacyLevel.PRIVATE
        assert restored.time_budget_seconds == 120.0


class TestPlanStepSchema:
    """Verifies PlanStep model coercions, defaults, and relationships."""

    def test_plan_step_defaults(self):
        step = PlanStep(step_id="1", description="Inspect filesystem")
        assert step.step_id == "1"
        assert step.status == StepStatus.PENDING
        assert step.attempt_count == 0
        assert step.depends_on == []
        assert step.success_criteria == []
        assert step.proposed_action is None

    def test_plan_step_type_coercion(self):
        step = PlanStep(
            step_id=1,
            description="Run command",
            depends_on=[2, 3],
            success_criteria="Returncode is 0",
        )
        assert step.step_id == "1"
        assert step.depends_on == ["2", "3"]
        assert step.success_criteria == ["Returncode is 0"]

    def test_plan_step_with_action_proposal(self):
        proposal = ActionProposal(
            tool_id="shell_exec",
            arguments={"cmd": "ls -l"},
        )
        step = PlanStep(
            step_id="step_1",
            description="List directory",
            proposed_action=proposal,
        )
        assert step.proposed_action is not None
        assert step.proposed_action.tool_id == "shell_exec"
        assert len(step.proposed_action.proposal_hash) == 64

    def test_plan_step_status_enum(self):
        step1 = PlanStep(step_id="1", description="Step 1", status=StepStatus.COMPLETED)
        step2 = PlanStep(step_id="2", description="Step 2", status="completed")
        assert step1.status == StepStatus.COMPLETED
        assert step2.status == StepStatus.COMPLETED
        assert step1.status.is_terminal() is True
        assert step1.status.is_successful() is True


class TestActionProposalSchema:
    """Verifies ActionProposal canonical hash stability, verification, and tamper detection."""

    def test_canonical_proposal_hash_stability(self):
        args1 = {"query": "SELECT 1;", "timeout": 30}
        args2 = {"timeout": 30, "query": "SELECT 1;"}
        h1 = compute_canonical_proposal_hash(tool_id="sql_query", arguments=args1)
        h2 = compute_canonical_proposal_hash(tool_id="sql_query", arguments=args2)
        assert h1 == h2
        assert len(h1) == 64

    def test_proposal_hash_target_binding_inclusion(self):
        h1 = compute_canonical_proposal_hash(tool_id="exec", arguments={}, target_binding="workspace_a")
        h2 = compute_canonical_proposal_hash(tool_id="exec", arguments={}, target_binding="workspace_b")
        h3 = compute_canonical_proposal_hash(tool_id="exec", arguments={}, target_binding=None)
        assert h1 != h2
        assert h1 != h3

    def test_proposal_hash_tamper_detection(self):
        prop = ActionProposal(tool_id="read_file", arguments={"path": "safe.txt"})
        assert prop.verify_hash() is True
        prop.validate_integrity()

        # Tamper with arguments
        prop.arguments["path"] = "secret.dll"
        assert prop.verify_hash() is False
        with pytest.raises(ProposalHashMismatchError):
            prop.validate_integrity()

    def test_proposal_hash_single_char_flip(self):
        prop = ActionProposal(tool_id="read_file", arguments={"path": "safe.txt"})
        correct_hash = prop.proposal_hash
        flipped_char = "0" if correct_hash[-1] != "0" else "1"
        prop.proposal_hash = correct_hash[:-1] + flipped_char
        assert prop.verify_hash() is False

    def test_action_proposal_aliases(self):
        prop = ActionProposal(
            tool_name="disk_format",
            arguments={"drive": "D:"},
            precondition="Disk is unmounted",
            timeout=45.0,
        )
        assert prop.tool_id == "disk_format"
        assert prop.tool_name == "disk_format"
        assert prop.expected_precondition == "Disk is unmounted"
        assert prop.precondition == "Disk is unmounted"
        assert prop.timeout_seconds == 45.0
        assert prop.timeout == 45.0
        assert prop.canonical_proposal_hash == prop.proposal_hash


class TestStepObservationSchema:
    """Verifies StepObservation creation and conversion for context paging."""

    def test_step_observation_fields(self):
        obs = StepObservation(
            step_id=1,
            success=True,
            output="Done",
            duration_seconds=1.23,
            action="read_file",
        )
        assert obs.step_id == "1"
        assert obs.success is True
        assert obs.output == "Done"
        assert obs.duration_seconds == 1.23

    def test_step_observation_to_paging_dict(self):
        obs = StepObservation(
            step_id="step_1",
            success=False,
            error="Connection refused",
            duration_seconds=0.5,
            action="curl",
            exit_code=7,
        )
        pdict = obs.to_paging_dict()
        assert pdict["step_id"] == "step_1"
        assert pdict["action"] == "curl"
        assert pdict["status"] == "FAILED"
        assert pdict["result"] == "Connection refused"
        assert pdict["exit_code"] == 7

        mgr = ContextWindowManager()
        formatted = mgr.page_observations([obs])
        assert "Step step_1 [curl]" in formatted
        assert "status=FAILED" in formatted


class TestCognitiveResultSchema:
    """Verifies CognitiveResult validation and JSON export integrity."""

    def test_cognitive_result_validation(self):
        res = CognitiveResult(
            task_id=uuid4(),
            summary="Processed 2 steps successfully",
            final_status_recommendation="completed",
            steps_executed=[PlanStep(step_id="1", description="Step 1", status="completed")],
            total_tokens_used=150,
            total_model_calls=1,
            execution_time_seconds=1.2,
        )
        assert res.final_status_recommendation == "completed"
        assert res.status_recommendation == "completed"
        assert res.total_model_calls == 1
        assert res.model_calls == 1
        assert len(res.steps_executed) == 1

    def test_cognitive_result_json_export(self):
        res = CognitiveResult(
            task_id=uuid4(),
            summary="Execution finished",
            final_status_recommendation="completed",
        )
        dump = res.model_dump_json()
        restored = CognitiveResult.model_validate_json(dump)
        assert restored.task_id == res.task_id
        assert restored.final_status_recommendation == "completed"

    def test_json_schema_export_integrity(self):
        for model in (Intent, PlanStep, ActionProposal, CognitiveThoughtChunk, StepObservation, CognitiveResult):
            schema = model.model_json_schema()
            assert isinstance(schema, dict)
            assert "title" in schema
            assert "properties" in schema
