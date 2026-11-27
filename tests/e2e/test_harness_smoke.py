"""Smoke test verifying the Sunday E2E testing harness fixtures and components.

Exercises DeterministicCognitiveProvider, ConfigurableExecutionPolicy, e2e_db,
e2e_gateway, e2e_policy, and e2e_events to guarantee zero scope mismatch errors,
hermetic execution, and valid Pydantic v2 structured JSON generation.
"""

from __future__ import annotations

import asyncio
import json
from uuid import uuid4

import pytest
from sqlalchemy import text

from sunday.core.events import EventType
from sunday.core.policies import PolicyDecision
from sunday.intelligence.providers.base import TimeoutError as ProviderTimeoutError


@pytest.mark.e2e
@pytest.mark.tier1
class TestHarnessDeterministicProvider:
    """Validate DeterministicCognitiveProvider stage outputs, configuration, and resilience."""

    @pytest.mark.asyncio
    async def test_cognitive_stages_default_structured_responses(self, e2e_gateway):
        gateway, provider = e2e_gateway

        stages = [
            ("UNDERSTAND task requirements", ["category", "goal", "confidence"]),
            ("RECALL relevant context from memory", ["recalled_memories", "context_summary"]),
            ("REASON about solution strategy", ["analysis", "proposed_strategy"]),
            ("PLAN multi-step execution graph", ["plan_id", "steps"]),
            ("EVALUATE step outcome vs success criteria", ["passed", "score", "reasoning"]),
            ("REPLAN following execution failure", ["replan_reason", "attempt", "revised_steps"]),
        ]

        for prompt, expected_keys in stages:
            result = await provider.generate(prompt=prompt, model="qwen3.5-9b:latest")
            assert result.text, f"Empty response for prompt: {prompt}"
            parsed = json.loads(result.text)
            for key in expected_keys:
                assert key in parsed, f"Key '{key}' missing from stage response for prompt '{prompt}'. Got: {parsed}"

    @pytest.mark.asyncio
    async def test_custom_response_mapping_and_queue(self, e2e_gateway):
        _, provider = e2e_gateway

        # Custom response mapping
        provider.set_response("CUSTOM_KEYWORD", {"custom_result": "injected_value"})
        res = await provider.generate(prompt="Execute with CUSTOM_KEYWORD please", model="qwen3.5-9b:latest")
        parsed = json.loads(res.text)
        assert parsed.get("custom_result") == "injected_value"

        # FIFO response queue
        provider.queue_response({"sequence": 1})
        provider.queue_response({"sequence": 2})

        q1 = await provider.generate(prompt="any prompt 1", model="qwen3.5-9b:latest")
        q2 = await provider.generate(prompt="any prompt 2", model="qwen3.5-9b:latest")

        assert json.loads(q1.text).get("sequence") == 1
        assert json.loads(q2.text).get("sequence") == 2

    @pytest.mark.asyncio
    async def test_streaming_and_embeddings(self, e2e_gateway):
        _, provider = e2e_gateway

        # Streaming
        chunks = []
        async for chunk in provider.stream(prompt="PLAN execution", model="qwen3.5-9b:latest"):
            chunks.append(chunk)

        assert len(chunks) >= 3
        assert any(c.done for c in chunks)

        # Deterministic Embeddings
        vecs = await provider.embed(["Sunday cognitive architecture", "Sunday cognitive architecture", "Unrelated text"])
        assert len(vecs) == 3
        assert len(vecs[0]) == 384
        # Same text produces identical embeddings
        assert vecs[0] == vecs[1]
        # Different text produces different embeddings
        assert vecs[0] != vecs[2]

    @pytest.mark.asyncio
    async def test_latency_and_cooperative_cancellation(self, e2e_gateway):
        _, provider = e2e_gateway

        cancel_ev = asyncio.Event()
        cancel_ev.set()  # Already cancelled

        with pytest.raises(asyncio.CancelledError):
            await provider.generate(
                prompt="UNDERSTAND task",
                model="qwen3.5-9b:latest",
                cancellation_event=cancel_ev,
            )

    @pytest.mark.asyncio
    async def test_simulated_timeout(self, e2e_gateway):
        _, provider = e2e_gateway
        provider.set_timeout_simulation(True)

        with pytest.raises(ProviderTimeoutError):
            await provider.generate(prompt="UNDERSTAND task", model="qwen3.5-9b:latest")


@pytest.mark.e2e
@pytest.mark.tier1
class TestHarnessPolicy:
    """Validate ConfigurableExecutionPolicy behavior, tracking, and decision enforcement."""

    def test_configurable_policy_decisions(self, e2e_policy):
        # Default decision is ALLOW
        res = e2e_policy.check_tool("safe_reader")
        assert res.decision == PolicyDecision.ALLOW
        assert not res.requires_approval

        # Custom DENY rule
        e2e_policy.set_tool_decision("format_hard_drive", PolicyDecision.DENY, reason="Forbidden destructive action")
        deny_res = e2e_policy.check_tool("format_hard_drive")
        assert deny_res.decision == PolicyDecision.DENY
        assert "Forbidden" in deny_res.reason

        # Custom REQUIRE_APPROVAL rule
        e2e_policy.set_tool_decision("deploy_service", PolicyDecision.REQUIRE_APPROVAL, reason="Production impact")
        approval_res = e2e_policy.check_tool("deploy_service")
        assert approval_res.decision == PolicyDecision.REQUIRE_APPROVAL
        assert approval_res.requires_approval

        # Proposal inspection recording
        assert e2e_policy.proposal_count == 3
        assert e2e_policy.last_proposal == "deploy_service"


@pytest.mark.e2e
@pytest.mark.tier1
class TestHarnessInfrastructure:
    """Validate Database, ModelGateway integration, and EventPublisher fixtures."""

    @pytest.mark.asyncio
    async def test_dual_mode_db_session(self, e2e_db):
        assert e2e_db.session_factory is not None
        assert e2e_db["url"] is not None

        # Execute query through session factory
        async with e2e_db.session_factory() as session:
            result = await session.execute(text("SELECT 1 AS alive"))
            row = result.scalar()
            assert row == 1

    @pytest.mark.asyncio
    async def test_model_gateway_integration(self, e2e_gateway):
        # Gateway object can be used directly or unpacked
        gateway, provider = e2e_gateway
        assert gateway.provider is provider

        # Gateway route generation
        res = await gateway.generate(
            prompt="UNDERSTAND: What is the weather?",
            provider="ollama",
            model="qwen3.5-9b:latest",
        )
        assert res.text
        data = json.loads(res.text)
        assert data.get("category") == "query"

    def test_event_collection(self, e2e_events):
        publisher, events = e2e_events
        task_id = uuid4()

        publisher.emit(
            type=EventType.TASK_CREATED,
            task_id=task_id,
            payload={"task_name": "Test task"},
        )
        publisher.emit(
            type=EventType.TASK_STARTED,
            task_id=task_id,
            payload={"step": 1},
        )

        assert len(events) == 2
        assert events[0].type == EventType.TASK_CREATED
        assert events[0].task_id == task_id
        assert events[1].type == EventType.TASK_STARTED
