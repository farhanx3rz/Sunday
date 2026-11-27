"""Integration tests for Cognitive Core orchestration seam (Feature 21).

Validates:
1. End-to-end task execution with Orchestrator + Worker + CognitiveBrain handler.
2. Authority preservation: Orchestrator retains sole authority over TaskStatus transitions.
3. Policy check and veto handling: absolute veto (DENY) fails task; REQUIRE_APPROVAL pauses for human review.
4. Operational progress streaming: emits TASK_PROGRESS events with zero private CoT leakage.
5. Error containment and cooperative cancellation.
"""

from __future__ import annotations

import asyncio
from datetime import datetime
import json
from typing import Any, AsyncIterator, Callable, Dict, List, Optional
from uuid import UUID, uuid4

import pytest

from sunday.cognition.brain import CognitiveBrain, DefaultCognitiveBrain
from sunday.cognition.budgets import ExecutionBudget
from sunday.cognition.errors import PrivateCoTLeakageError
from sunday.cognition.schemas import (
    ActionProposal,
    CognitiveResult,
    CognitiveThoughtChunk,
    PlanStep,
    StepStatus,
)
from sunday.core.events import Event, EventPublisher, EventType
from sunday.core.orchestrator import Orchestrator
from sunday.core.persistence import AsyncTaskManager, InMemoryTaskStore
from sunday.core.policies import ApprovalDecision, ExecutionPolicy, PolicyDecision
from sunday.core.task_models import Task, TaskCreate, TaskStatus, TaskType
from sunday.core.worker import Worker
from sunday.intelligence.model_gateway import GenerationResult


class MockCognitiveBrain(CognitiveBrain):
    """Deterministic mock brain returning controlled CognitiveResult recommendations."""

    def __init__(
        self,
        recommendation: str = "completed",
        summary: str = "Mock cognitive execution completed successfully",
        steps: Optional[List[PlanStep]] = None,
        verification_evidence: Optional[Dict[str, Any]] = None,
        chunks_to_stream: Optional[List[CognitiveThoughtChunk]] = None,
        raise_exception: Optional[Exception] = None,
    ) -> None:
        self.recommendation = recommendation
        self.summary = summary
        self.steps = steps or [
            PlanStep(
                step_id="step-1",
                description="Analyze user request",
                status=StepStatus.COMPLETED,
                result="Identified research intent",
            ),
            PlanStep(
                step_id="step-2",
                description="Execute search",
                status=StepStatus.COMPLETED,
                result="Found 3 matching documents",
            ),
        ]
        self.verification_evidence = verification_evidence or {
            "verified": True,
            "evidence": "Output matches criteria",
        }
        self.chunks_to_stream = chunks_to_stream or []
        self.raise_exception = raise_exception
        self.event_publisher: Optional[EventPublisher] = None
        self.invoked = False
        self.last_task_id: Optional[UUID] = None
        self.last_user_request: Optional[str] = None
        self.last_context: Optional[Dict[str, Any]] = None

    async def process_task(
        self,
        task_id: UUID,
        user_request: str,
        context: Optional[Dict[str, Any]] = None,
        timeout_seconds: Optional[float] = None,
        cancellation_event: Optional[asyncio.Event] = None,
    ) -> CognitiveResult:
        self.invoked = True
        self.last_task_id = task_id
        self.last_user_request = user_request
        self.last_context = context

        if self.raise_exception is not None:
            raise self.raise_exception

        # Stream configured chunks if publisher is available
        if self.event_publisher is not None:
            for chunk in self.chunks_to_stream:
                self.event_publisher.emit(
                    type=EventType.TASK_PROGRESS,
                    task_id=task_id,
                    payload=chunk.model_dump(mode="json"),
                    source="sunday.cognition.brain",
                )

        return CognitiveResult(
            task_id=task_id,
            final_status_recommendation=self.recommendation,
            summary=self.summary,
            steps_executed=self.steps,
            verification_evidence=self.verification_evidence,
            total_tokens_used=120,
            total_model_calls=2,
            execution_time_seconds=0.15,
            replan_attempts=0,
        )

    async def stream_reasoning(
        self,
        task_id: UUID,
        user_request: str,
        context: Optional[Dict[str, Any]] = None,
        timeout_seconds: Optional[float] = None,
        cancellation_event: Optional[asyncio.Event] = None,
    ) -> AsyncIterator[CognitiveThoughtChunk]:
        for chunk in self.chunks_to_stream:
            yield chunk


class ConfigurablePolicy(ExecutionPolicy):
    """Policy that allows controlling task and tool approval decisions."""

    def __init__(self, task_decision: PolicyDecision = PolicyDecision.ALLOW, reason: str = ""):
        self.task_decision = task_decision
        self.reason = reason
        self.tool_decisions: Dict[str, ApprovalDecision] = {}

    def set_tool_rule(self, tool_name: str, decision: PolicyDecision, reason: str = ""):
        self.tool_decisions[tool_name] = ApprovalDecision(decision=decision, reason=reason)

    def check_task(self, task_type: Any, context: Optional[Dict[str, Any]] = None) -> ApprovalDecision:
        return ApprovalDecision(decision=self.task_decision, reason=self.reason)

    def check_tool(self, tool_name: Any, context: Optional[Dict[str, Any]] = None) -> ApprovalDecision:
        name = getattr(tool_name, "tool_name", getattr(tool_name, "tool_id", str(tool_name)))
        return self.tool_decisions.get(name, ApprovalDecision(decision=PolicyDecision.ALLOW))


# ===========================================================================
# 1. Cognitive Orchestrator Execution Tests
# ===========================================================================

@pytest.mark.asyncio
class TestCognitiveOrchestratorExecution:
    """Validate end-to-end execution of tasks via CognitiveBrain seam."""

    async def test_orchestrator_cognitive_seam_happy_path_execution(self):
        brain = MockCognitiveBrain(recommendation="completed", summary="Task completed fully")
        orch = Orchestrator(brain=brain)

        task = await orch.submit(
            TaskCreate(
                user_request="Perform market research on renewable energy",
                task_type=TaskType.RESEARCH,
                metadata={"account_id": "acc-123"},
            )
        )
        assert task.status == TaskStatus.QUEUED

        executed = await orch.execute(task.id)
        assert executed is True

        # Wait for worker background execution to complete
        for _ in range(50):
            t = await orch.get(task.id)
            if t.status in {TaskStatus.COMPLETED, TaskStatus.FAILED}:
                break
            await asyncio.sleep(0.02)

        final_task = await orch.get(task.id)
        assert final_task.status == TaskStatus.COMPLETED
        assert final_task.result == "Task completed fully"
        assert len(final_task.metadata["plan_steps"]) == 2
        assert final_task.metadata["verification_evidence"]["verified"] is True
        assert final_task.metadata["total_tokens_used"] == 120
        assert brain.invoked is True
        assert brain.last_context.get("account_id") == "acc-123"

    async def test_orchestrator_preserves_task_status_authority(self):
        """Verify CognitiveBrain does not mutate Task.status directly; Orchestrator retains sole authority."""
        store = InMemoryTaskStore()
        task_mgr = AsyncTaskManager(store=store)

        class BoundaryEnforcingBrain(CognitiveBrain):
            def __init__(self):
                self.observed_status_during_cycle = None

            async def process_task(self, task_id, user_request, context=None, **kwargs):
                # The brain only observes task_id and parameters; it cannot mutate TaskStatus
                # TaskStatus in store must be RUNNING while brain executes
                current = await task_mgr.get(task_id)
                self.observed_status_during_cycle = current.status
                return CognitiveResult(
                    task_id=task_id,
                    final_status_recommendation="completed",
                    summary="Brain proposed completion",
                )

            async def stream_reasoning(self, *args, **kwargs):
                if False:
                    yield None

        brain = BoundaryEnforcingBrain()
        orch = Orchestrator(task_manager=task_mgr, store=store, brain=brain)

        task = await orch.submit(TaskCreate(user_request="Authority boundary test", task_type=TaskType.QUERY))
        await orch.execute(task.id)

        for _ in range(50):
            t = await orch.get(task.id)
            if t.status == TaskStatus.COMPLETED:
                break
            await asyncio.sleep(0.02)

        assert brain.observed_status_during_cycle == TaskStatus.RUNNING
        final_task = await orch.get(task.id)
        assert final_task.status == TaskStatus.COMPLETED

    async def test_orchestrator_cognitive_seam_failure_recommendation(self):
        brain = MockCognitiveBrain(
            recommendation="failed",
            summary="Reasoning cycle detected unsolvable contradictory constraints",
        )
        orch = Orchestrator(brain=brain)

        task = await orch.submit(TaskCreate(user_request="Contradictory request", task_type=TaskType.QUERY))
        await orch.execute(task.id)

        for _ in range(50):
            t = await orch.get(task.id)
            if t.status in {TaskStatus.FAILED, TaskStatus.COMPLETED}:
                break
            await asyncio.sleep(0.02)

        final_task = await orch.get(task.id)
        assert final_task.status == TaskStatus.FAILED
        assert "contradictory constraints" in final_task.error

    async def test_orchestrator_cognitive_seam_waiting_approval_recommendation(self):
        brain = MockCognitiveBrain(
            recommendation="waiting_approval",
            summary="Step requires human approval before proceeding",
        )
        orch = Orchestrator(brain=brain)

        task = await orch.submit(TaskCreate(user_request="Potentially dangerous query", task_type=TaskType.QUERY))
        await orch.execute(task.id)

        for _ in range(50):
            t = await orch.get(task.id)
            if t.status == TaskStatus.WAITING_APPROVAL:
                break
            await asyncio.sleep(0.02)

        final_task = await orch.get(task.id)
        assert final_task.status == TaskStatus.WAITING_APPROVAL
        assert orch.running_count == 0

    async def test_orchestrator_cognitive_seam_interrupted_recommendation(self):
        brain = MockCognitiveBrain(
            recommendation="interrupted",
            summary="Execution paused due to external dependency downtime",
        )
        orch = Orchestrator(brain=brain)

        task = await orch.submit(TaskCreate(user_request="Dependency paused request", task_type=TaskType.QUERY))
        await orch.execute(task.id)

        for _ in range(50):
            t = await orch.get(task.id)
            if t.status == TaskStatus.INTERRUPTED:
                break
            await asyncio.sleep(0.02)

        final_task = await orch.get(task.id)
        assert final_task.status == TaskStatus.INTERRUPTED
        assert orch.running_count == 0

    async def test_orchestrator_handler_selection_hierarchy(self):
        """Hierarchy: explicit execution_handler > brain._cognitive_execution_handler > _default_handler."""
        custom_called = False
        async def custom_handler(tid: UUID) -> None:
            nonlocal custom_called
            custom_called = True
            await orch_custom.task_manager.update_status(tid, TaskStatus.VERIFYING)
            await orch_custom.task_manager.update_status(tid, TaskStatus.COMPLETED)

        brain = MockCognitiveBrain(recommendation="completed")

        # Case 1: Both execution_handler and brain provided -> execution_handler wins
        orch_custom = Orchestrator(execution_handler=custom_handler, brain=brain)
        task1 = await orch_custom.submit(TaskCreate(user_request="Test 1", task_type=TaskType.QUERY))
        await orch_custom.execute(task1.id)
        await asyncio.sleep(0.05)
        assert custom_called is True
        assert brain.invoked is False

        # Case 2: Only brain provided -> brain wins
        orch_brain = Orchestrator(brain=brain)
        task2 = await orch_brain.submit(TaskCreate(user_request="Test 2", task_type=TaskType.QUERY))
        await orch_brain.execute(task2.id)
        await asyncio.sleep(0.05)
        assert brain.invoked is True

        # Case 3: Neither provided -> _default_handler wins
        orch_default = Orchestrator()
        task3 = await orch_default.submit(TaskCreate(user_request="Test 3", task_type=TaskType.QUERY))
        await orch_default.execute(task3.id)
        await asyncio.sleep(0.05)
        final_task3 = await orch_default.get(task3.id)
        assert final_task3.status == TaskStatus.COMPLETED

    async def test_cognitive_handler_exception_contained_and_marks_task_failed(self):
        brain = MockCognitiveBrain(raise_exception=RuntimeError("Unrecoverable inference crash"))
        orch = Orchestrator(brain=brain)

        task = await orch.submit(TaskCreate(user_request="Failing request", task_type=TaskType.QUERY))
        await orch.execute(task.id)
        await asyncio.sleep(0.05)

        final_task = await orch.get(task.id)
        assert final_task.status == TaskStatus.FAILED
        assert "Unrecoverable inference crash" in final_task.error
        assert orch.running_count == 0


# ===========================================================================
# 2. Policy Veto and Approval Tests
# ===========================================================================

@pytest.mark.asyncio
class TestPolicyVetoAndApprovalInOrchestration:
    """Validate policy enforcement, vetoes, and approval workflows."""

    async def test_policy_deny_at_submission_fails_task_immediately(self):
        policy = ConfigurablePolicy(task_decision=PolicyDecision.DENY, reason="Security policy violation")
        orch = Orchestrator(policy=policy)

        task = await orch.submit(TaskCreate(user_request="Malicious command", task_type=TaskType.SYSTEM))
        assert task.status == TaskStatus.FAILED

        events = await orch.task_manager.get_events(task.id)
        failed_events = [e for e in events if e[0] == EventType.TASK_FAILED.value]
        assert len(failed_events) >= 1

    async def test_policy_require_approval_pauses_task_in_waiting_approval(self):
        policy = ConfigurablePolicy(task_decision=PolicyDecision.REQUIRE_APPROVAL, reason="Sensitive action requires approval")
        orch = Orchestrator(policy=policy)

        task = await orch.submit(TaskCreate(user_request="Modify infrastructure", task_type=TaskType.SYSTEM))
        assert task.status == TaskStatus.WAITING_APPROVAL

        # Calling execute on WAITING_APPROVAL task must be refused
        executed = await orch.execute(task.id)
        assert executed is False

    async def test_approval_flow_resumes_task_execution(self):
        policy = ConfigurablePolicy(task_decision=PolicyDecision.REQUIRE_APPROVAL, reason="Requires review")
        brain = MockCognitiveBrain(recommendation="completed", summary="Executed after approval")
        orch = Orchestrator(policy=policy, brain=brain)

        task = await orch.submit(TaskCreate(user_request="Approved task", task_type=TaskType.AUTOMATION))
        assert task.status == TaskStatus.WAITING_APPROVAL

        # Admin approves task
        approved = await orch.approve(task.id)
        assert approved.status == TaskStatus.QUEUED

        # Now execution proceeds normally
        executed = await orch.execute(task.id)
        assert executed is True

        for _ in range(50):
            t = await orch.get(task.id)
            if t.status == TaskStatus.COMPLETED:
                break
            await asyncio.sleep(0.02)

        final_task = await orch.get(task.id)
        assert final_task.status == TaskStatus.COMPLETED
        assert final_task.result == "Executed after approval"

    async def test_action_proposal_hash_tampering_fails_verification(self):
        proposal = ActionProposal(
            action_id="prop-1",
            tool_name="delete_account",
            arguments={"user_id": "u-42"},
            side_effect=True,
        )
        canonical_hash = proposal.canonical_proposal_hash
        assert canonical_hash is not None

        # Modifying arguments produces a mismatch
        tampered_proposal = ActionProposal(
            action_id="prop-1",
            tool_name="delete_account",
            arguments={"user_id": "u-999"},
            side_effect=True,
        )
        assert tampered_proposal.canonical_proposal_hash != canonical_hash


# ===========================================================================
# 3. Event Emission & Zero CoT Privacy Tests
# ===========================================================================

@pytest.mark.asyncio
class TestEventEmissionAndZeroCoTPrivacy:
    """Validate canonical lifecycle events and strict zero private CoT leakage."""

    async def test_full_lifecycle_event_emission(self):
        events: List[Event] = []
        publisher = EventPublisher()
        publisher.subscribe(events.append)

        chunk1 = CognitiveThoughtChunk(
            step_id="step-1",
            stage="understand",
            action_summary="Analyzing query semantics",
        )
        chunk2 = CognitiveThoughtChunk(
            step_id="step-2",
            stage="act",
            action_summary="Executing search API call",
        )

        brain = MockCognitiveBrain(
            recommendation="completed",
            chunks_to_stream=[chunk1, chunk2],
        )
        orch = Orchestrator(publisher=publisher, brain=brain)

        task = await orch.submit(TaskCreate(user_request="Event tracking request", task_type=TaskType.QUERY))
        await orch.execute(task.id)

        for _ in range(50):
            t = await orch.get(task.id)
            if t.status == TaskStatus.COMPLETED:
                break
            await asyncio.sleep(0.02)

        event_types = [e.type for e in events]
        assert EventType.TASK_CREATED in event_types
        assert EventType.TASK_QUEUED in event_types
        assert EventType.TASK_STARTED in event_types
        assert EventType.TASK_PROGRESS in event_types
        assert EventType.TASK_VERIFYING in event_types
        assert EventType.TASK_COMPLETED in event_types

    async def test_operational_progress_zero_cot_leakage(self):
        """Verify emitted task.progress events never leak prohibited chain-of-thought tokens."""
        events: List[Event] = []
        publisher = EventPublisher()
        publisher.subscribe(events.append)

        safe_chunk = CognitiveThoughtChunk(
            step_id="s1",
            stage="act",
            action_summary="Executing read-only database query for metrics",
            tool_result_summary="Retrieved 5 summary records",
            verification_outcome="Passed threshold checks",
        )

        brain = MockCognitiveBrain(
            recommendation="completed",
            chunks_to_stream=[safe_chunk],
        )
        orch = Orchestrator(publisher=publisher, brain=brain)

        task = await orch.submit(TaskCreate(user_request="Metrics query", task_type=TaskType.QUERY))
        await orch.execute(task.id)

        for _ in range(50):
            t = await orch.get(task.id)
            if t.status == TaskStatus.COMPLETED:
                break
            await asyncio.sleep(0.02)

        progress_events = [e for e in events if e.type == EventType.TASK_PROGRESS]
        assert len(progress_events) >= 1

        prohibited_markers = [
            "<think>",
            "</think>",
            "<thought>",
            "</thought>",
            "chain_of_thought",
            "reasoning_content",
            "system_prompt",
        ]

        for p_evt in progress_events:
            payload_str = json.dumps(p_evt.payload)
            for marker in prohibited_markers:
                assert marker not in payload_str, f"Forbidden CoT marker '{marker}' found in progress event: {payload_str}"

    async def test_private_cot_leakage_prevented_by_field_validator(self):
        """Attempting to construct CognitiveThoughtChunk with private CoT tokens raises PrivateCoTLeakageError."""
        with pytest.raises(PrivateCoTLeakageError):
            CognitiveThoughtChunk(
                step_id="1",
                stage="reason",
                action_summary="<think>internal scratchpad details</think>",
            )

        with pytest.raises(PrivateCoTLeakageError):
            CognitiveThoughtChunk(
                step_id="2",
                stage="act",
                tool_result_summary="chain_of_thought output exposed",
            )


# ===========================================================================
# 4. Cancellation and Concurrency Tests
# ===========================================================================

@pytest.mark.asyncio
class TestCancellationAndConcurrency:
    """Validate task cancellation and bounded concurrency."""

    async def test_task_cancellation_while_queued(self):
        orch = Orchestrator()
        task = await orch.submit(TaskCreate(user_request="To be cancelled", task_type=TaskType.QUERY))
        assert task.status == TaskStatus.QUEUED

        cancelled = await orch.cancel(task.id)
        assert cancelled.status == TaskStatus.CANCELLED

        # Execution should be rejected
        executed = await orch.execute(task.id)
        assert executed is False

    async def test_worker_bounded_concurrency_with_cognitive_tasks(self):
        slow_event = asyncio.Event()

        class SlowBrain(CognitiveBrain):
            async def process_task(self, *args, **kwargs):
                await slow_event.wait()
                return CognitiveResult(task_id=uuid4(), final_status_recommendation="completed")

            async def stream_reasoning(self, *args, **kwargs):
                if False:
                    yield None

        brain = SlowBrain()
        orch = Orchestrator(brain=brain)
        # Default worker max_concurrency is 4

        tasks = []
        for i in range(4):
            t = await orch.submit(TaskCreate(user_request=f"Slow task {i}", task_type=TaskType.QUERY))
            ok = await orch.execute(t.id)
            assert ok is True
            tasks.append(t)

        # 5th task should exceed max_concurrency
        t5 = await orch.submit(TaskCreate(user_request="Excess task", task_type=TaskType.QUERY))
        ok5 = await orch.execute(t5.id)
        assert ok5 is False
        assert orch.running_count == 4

        # Release slow tasks
        slow_event.set()
        await asyncio.sleep(0.05)
