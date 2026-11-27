"""Tests for operational progress streaming and strict zero CoT privacy protection."""

from uuid import uuid4
import pytest

from sunday.cognition.errors import PrivateCoTLeakageError
from sunday.cognition.schemas import CognitiveThoughtChunk
from sunday.core.events import Event, EventPublisher, EventType


class TestCoTPrivacyLeakagePrevention:
    """Verifies that private Chain-of-Thought tokens and scratchpad markers are rejected."""

    def test_think_tags_rejected_in_action_summary(self):
        with pytest.raises(PrivateCoTLeakageError, match="<think>"):
            CognitiveThoughtChunk(
                stage="REASON",
                action_summary="<think>internal hidden scratchpad</think> Planning next step",
            )

    def test_closing_think_tag_rejected(self):
        with pytest.raises(PrivateCoTLeakageError, match="</think>"):
            CognitiveThoughtChunk(
                stage="REASON",
                action_summary="Thinking finished </think> ready to execute",
            )

    def test_thought_tag_rejected(self):
        with pytest.raises(PrivateCoTLeakageError, match="<thought>"):
            CognitiveThoughtChunk(
                stage="REASON",
                action_summary="<thought>private reasoning</thought>",
            )

    def test_chain_of_thought_keyword_rejected(self):
        with pytest.raises(PrivateCoTLeakageError, match="chain_of_thought"):
            CognitiveThoughtChunk(
                stage="PLAN",
                action_summary="Internal chain_of_thought step 1",
            )

    def test_system_prompt_keyword_rejected(self):
        with pytest.raises(PrivateCoTLeakageError, match="system_prompt"):
            CognitiveThoughtChunk(
                stage="UNDERSTAND",
                action_summary="Analyzing system_prompt context",
            )

    def test_clean_operational_summary_accepted(self):
        chunk = CognitiveThoughtChunk(
            stage="REASON",
            action_summary="Decomposing user request into 3 execution steps",
        )
        assert chunk.stage == "REASON"
        assert chunk.action_summary == "Decomposing user request into 3 execution steps"
        assert chunk.message == chunk.action_summary

    def test_leakage_check_across_all_text_fields(self):
        with pytest.raises(PrivateCoTLeakageError):
            CognitiveThoughtChunk(
                stage="OBSERVE",
                action_summary="Valid summary",
                tool_result_summary="Result with <think>hidden</think>",
            )

        with pytest.raises(PrivateCoTLeakageError):
            CognitiveThoughtChunk(
                stage="EVALUATE",
                action_summary="Valid summary",
                verification_outcome="Passed with chain_of_thought check",
            )

        with pytest.raises(PrivateCoTLeakageError):
            CognitiveThoughtChunk(
                stage="INTERRUPTED",
                action_summary="Valid summary",
                pause_or_stop_reason="Stopped due to <thought>error</thought>",
            )

    def test_prohibited_cot_rejected_in_step_id(self):
        with pytest.raises(PrivateCoTLeakageError, match="<think>"):
            CognitiveThoughtChunk(
                stage="PLAN",
                step_id="<think>leaked</think>",
                action_summary="Clean summary",
            )

        with pytest.raises(PrivateCoTLeakageError, match="chain_of_thought"):
            CognitiveThoughtChunk(
                stage="ACT",
                step_id="step_chain_of_thought_1",
                action_summary="Clean summary",
            )

    def test_prohibited_cot_rejected_in_stage(self):
        with pytest.raises(PrivateCoTLeakageError, match="<think>"):
            CognitiveThoughtChunk(
                stage="<think>",
                action_summary="Clean summary",
            )

        with pytest.raises(PrivateCoTLeakageError, match="reasoning_content"):
            CognitiveThoughtChunk(
                stage="reasoning_content",
                action_summary="Clean summary",
            )


class TestProgressEventEmission:
    """Verifies that progress chunks emit clean TaskProgress events."""

    def test_chunk_to_event_publisher(self):
        publisher = EventPublisher()
        emitted_events = []
        publisher.subscribe(lambda evt: emitted_events.append(evt))

        chunk = CognitiveThoughtChunk(
            stage="ACT",
            action_summary="Running tool ls",
            tool_result_summary="files.txt",
        )

        task_id = uuid4()
        publisher.emit(
            type=EventType.TASK_PROGRESS,
            task_id=task_id,
            payload=chunk.model_dump(mode="json"),
        )

        assert len(emitted_events) == 1
        event = emitted_events[0]
        assert event.type == EventType.TASK_PROGRESS
        assert event.task_id == task_id
        assert event.payload["stage"] == "ACT"
        assert event.payload["action_summary"] == "Running tool ls"
        assert event.payload["tool_result_summary"] == "files.txt"

    def test_waiting_for_approval_chunk(self):
        chunk = CognitiveThoughtChunk(
            stage="CHECK_POLICY",
            action_summary="Approval required for database drop",
            waiting_for_approval=True,
            pause_or_stop_reason="Requires administrator approval",
        )
        assert chunk.waiting_for_approval is True
        assert chunk.pause_or_stop_reason == "Requires administrator approval"

    def test_subscriber_resilience(self):
        publisher = EventPublisher()

        def broken_handler(evt: Event):
            raise RuntimeError("Subscriber crashed!")

        received = []
        publisher.subscribe(broken_handler)
        publisher.subscribe(lambda evt: received.append(evt))

        # Broken handler must not prevent event delivery to other subscribers
        publisher.emit(
            type=EventType.TASK_PROGRESS,
            payload={"stage": "PLAN", "action_summary": "Planning"},
        )
        assert len(received) == 1
