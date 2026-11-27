"""Phase 4 reliability tests for selective hybrid routing, objective escalation, and state preservation."""

from __future__ import annotations

from datetime import datetime, timezone
import importlib
import json
from typing import Any, AsyncIterator, Dict, List, Optional
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import httpx
import pytest

api_module = importlib.import_module("sunday.api.app")
from sunday.cognition.budgets import ExecutionBudget
from sunday.cognition.context import ContextWindowManager
from sunday.cognition.cycle import AdaptiveCycleController
from sunday.cognition.planning import PlanGraph
from sunday.cognition.replanning import BoundedReplanningEngine
from sunday.cognition.schemas import ActionProposal, PlanStep, StepStatus
from sunday.intelligence.health import HealthCheckRecord
from sunday.intelligence.model_catalog import HealthStatus, ModelCapability, ModelCatalog, ModelEntry, ModelHealth
from sunday.intelligence.model_gateway import ModelGateway
from sunday.intelligence.modes import OfflineLock, OperatingMode
from sunday.intelligence.providers.base import MalformedResponseError, ProviderAdapter, ProviderHealth
from sunday.intelligence.providers.openai_compatible import SenseNovaProvider
from sunday.intelligence.router import EscalationStateEnvelope
from sunday.intelligence.types import GenerationResult, StreamChunk


class _ScriptedProvider(ProviderAdapter):
    """Deterministic local provider returning scripted responses and recording calls."""

    def __init__(self, name: str, responses: Optional[List[str]] = None) -> None:
        super().__init__(
            name=name,
            display_name=name,
            base_url="http://127.0.0.1:19999",
            is_local=True,
            supported_capabilities={
                ModelCapability.TEXT_GENERATION,
                ModelCapability.STREAMING,
                ModelCapability.CODE,
                ModelCapability.STRUCTURED_OUTPUT,
                ModelCapability.TOOL_CALLING,
            },
        )
        self._responses = list(responses or ["default ok"])
        self.calls: List[Dict[str, Any]] = []

    async def generate(
        self,
        prompt: str,
        model: str,
        temperature: float = 0.7,
        max_tokens: Optional[int] = None,
        **kwargs: Any,
    ) -> GenerationResult:
        self.calls.append({"prompt": prompt, "model": model, "kwargs": dict(kwargs)})
        text = self._responses.pop(0) if len(self._responses) > 1 else self._responses[0]
        return GenerationResult(
            text=text,
            model=model,
            provider=self.name,
            usage={"prompt_tokens": 20, "completion_tokens": 15, "total_tokens": 35},
        )

    async def stream(
        self,
        prompt: str,
        model: str,
        temperature: float = 0.7,
        max_tokens: Optional[int] = None,
        **kwargs: Any,
    ) -> AsyncIterator[StreamChunk]:
        yield StreamChunk(text=self._responses[0], done=True)

    async def health(self, model: Optional[str] = None) -> ProviderHealth:
        return ProviderHealth(healthy=True, status=HealthStatus.AVAILABLE, message="ok", latency_ms=10.0)

    async def list_models(self) -> List[str]:
        return []


def _build_hybrid_gateway(
    ollama_responses: Optional[List[str]] = None,
    sensenova_responses: Optional[List[str]] = None,
) -> tuple[ModelGateway, _ScriptedProvider, _ScriptedProvider]:
    gw = ModelGateway()
    gw.catalog = ModelCatalog()
    gw.router.catalog = gw.catalog

    ollama = _ScriptedProvider("ollama", ollama_responses or ["qwen primary response"])
    sensenova = _ScriptedProvider("sensenova", sensenova_responses or ["sensenova specialist response"])
    gw.registry.register(ollama, overwrite=True)
    gw.registry.register(sensenova, overwrite=True)

    gw.catalog.register(
        ModelEntry(
            id="ollama:qwen3.5-9b:latest",
            name="qwen3.5-9b:latest",
            provider="ollama",
            capabilities=[
                ModelCapability.TEXT_GENERATION,
                ModelCapability.STREAMING,
                ModelCapability.CODE,
                ModelCapability.STRUCTURED_OUTPUT,
                ModelCapability.TOOL_CALLING,
            ],
            is_local=True,
            health=ModelHealth.HEALTHY,
            health_status=HealthStatus.AVAILABLE,
            context_window=16384,
            estimated_vram_mb=5600,
        )
    )
    gw.catalog.register(
        ModelEntry(
            id="sensenova:SenseNova-Loop-9B",
            name="SenseNova-Loop-9B",
            provider="sensenova",
            capabilities=SenseNovaProvider.infer_capabilities("SenseNova-Loop-9B"),
            is_local=True,
            health=ModelHealth.HEALTHY,
            health_status=HealthStatus.AVAILABLE,
            context_window=8192,
            estimated_vram_mb=4200,
            metadata=SenseNovaProvider.infer_metadata("SenseNova-Loop-9B"),
        )
    )

    now = datetime.now(timezone.utc)
    for prov_name, latency in (("ollama", 18.0), ("sensenova", 35.0)):
        gw.health_monitor._cache[prov_name] = HealthCheckRecord(
            provider=prov_name,
            status=HealthStatus.AVAILABLE,
            healthy=True,
            message="healthy",
            latency_ms=latency,
            checked_at=now,
            last_success_at=now,
        )

    return gw, ollama, sensenova


class TestPhase4HybridRouting:
    """Tests Qwen universal primary routing and SenseNova explicit specialist routing."""

    def test_universal_qwen_primary_selection_across_domains(self):
        gw, _, _ = _build_hybrid_gateway()
        domain_cases = [
            ("Summarize how HTTP/2 multiplexing works.", None),
            ("Refactor this python function to fix async deadlocks.", {"category": "coding"}),
            ("Analyze multi-step architecture trade-offs and root cause.", {"category": "reasoning"}),
            ("Execute file inventory and tool call verification.", {"requires_tools": True}),
        ]

        for prompt, hints in domain_cases:
            decision = gw.router.route(
                prompt=prompt,
                hints=hints,
                operating_mode=OperatingMode.LOCAL,
                offline_lock=OfflineLock.UNLOCKED,
            )
            assert decision.selected_provider == "ollama"
            assert decision.selected_model == "qwen3.5-9b:latest"
            assert decision.is_local is True

    def test_specialist_selection_routes_to_sensenova(self):
        gw, _, _ = _build_hybrid_gateway()
        specialist_cases = [
            ("@sensenova analyze edge cases in this finite state machine", None),
            ("Provide a formal proof for Pareto optimality across these 4 clusters.", None),
            ("Check this numerical bound.", {"specialist": True}),
            ("Evaluate state transition invariants.", {"task_profile": "formal_math"}),
        ]

        for prompt, hints in specialist_cases:
            decision = gw.router.route(
                prompt=prompt,
                hints=hints,
                operating_mode=OperatingMode.LOCAL,
                offline_lock=OfflineLock.UNLOCKED,
            )
            assert decision.selected_provider == "sensenova"
            assert decision.selected_model == "SenseNova-Loop-9B"
            assert decision.is_local is True


class TestObjectiveEscalationAndRecovery:
    """Tests objective failure-triggered escalation in both directions and state preservation."""

    @pytest.mark.asyncio
    async def test_qwen_to_sensenova_on_invalid_json_trigger(self):
        gw, ollama, sensenova = _build_hybrid_gateway(
            ollama_responses=["I think the output is {not valid json"],
            sensenova_responses=['{"status": "recovered", "steps": [1, 2]}'],
        )

        res = await gw.generate(
            prompt="Return structured deployment plan JSON.",
            provider="auto",
            operating_mode="local",
            offline_lock="unlocked",
            hints={"require_json": True},
        )
        assert res.provider == "sensenova"
        assert res.model == "SenseNova-Loop-9B"
        assert json.loads(res.text)["status"] == "recovered"
        assert len(ollama.calls) == 1
        assert len(sensenova.calls) == 1
        assert "invalid_structured_response" in sensenova.calls[0]["prompt"]

    @pytest.mark.asyncio
    async def test_qwen_to_sensenova_on_validation_and_explicit_request(self):
        gw1, _, sn1 = _build_hybrid_gateway(
            ollama_responses=["candidate lacking token"],
            sensenova_responses=["candidate containing VERIFIED_PROOF"],
        )
        res1 = await gw1.generate(
            prompt="Generate verification output",
            provider="auto",
            operating_mode="local",
            offline_lock="unlocked",
            hints={"validator": lambda txt: ("VERIFIED_PROOF" in txt, "Missing VERIFIED_PROOF marker")},
        )
        assert res1.provider == "sensenova"
        assert "VERIFIED_PROOF" in res1.text
        assert len(sn1.calls) == 1

        gw2, _, sn2 = _build_hybrid_gateway(
            ollama_responses=["Unable to certify bound cleanly [ESCALATE_SPECIALIST]"],
            sensenova_responses=["Certified formal bound: O(n log n)"],
        )
        res2 = await gw2.generate(
            prompt="Certify worst-case time complexity",
            provider="auto",
            operating_mode="local",
            offline_lock="unlocked",
        )
        assert res2.provider == "sensenova"
        assert "O(n log n)" in res2.text
        assert len(sn2.calls) == 1

    @pytest.mark.asyncio
    async def test_reverse_escalation_sensenova_to_qwen_con01_recovery(self):
        # Mirrors CON-01 audit: specialist misses numeric VRAM constraints -> escalates to Qwen
        gw, ollama, sensenova = _build_hybrid_gateway(
            sensenova_responses=["Allocation looks good conceptually with plenty of GPU headroom."],
            ollama_responses=["Verified VRAM budget: total 16GB, active 10.0GB, free headroom 5.4GB."],
        )

        res = await gw.generate(
            prompt="Check VRAM budget for deployment",
            provider="auto",
            operating_mode="local",
            offline_lock="unlocked",
            hints={
                "specialist": True,
                "required_constraints": ["16gb", "10.0gb", "5.4gb"],
            },
        )
        assert res.provider == "ollama"
        assert res.model == "qwen3.5-9b:latest"
        assert "10.0gb" in res.text.lower()
        assert len(sensenova.calls) == 1
        assert len(ollama.calls) == 1
        assert "unsatisfied_constraint" in ollama.calls[0]["prompt"]

    @pytest.mark.asyncio
    async def test_escalation_does_not_loop_when_both_fail_objective_trigger(self):
        gw, ollama, sensenova = _build_hybrid_gateway(
            ollama_responses=["bad json primary"],
            sensenova_responses=["still bad json specialist"],
        )

        res = await gw.generate(
            prompt="Produce strict JSON",
            provider="auto",
            operating_mode="local",
            offline_lock="unlocked",
            hints={"require_json": True},
        )
        assert len(ollama.calls) == 1
        assert len(sensenova.calls) == 1
        assert res.provider == "ollama"
        traces = gw.get_routing_history(limit=5)
        assert any(t["outcome"] == "failed" and t["selected_provider"] == "sensenova" for t in traces)

    @pytest.mark.asyncio
    async def test_escalation_state_envelope_preserves_completed_steps(self):
        completed = [
            {"step_id": str(i), "description": f"Completed step {i}", "status": "completed", "result": f"artifact_{i}"}
            for i in range(1, 13)
        ]
        envelope = EscalationStateEnvelope(
            task_id="long-horizon-20",
            original_prompt="Execute 20-step migration pipeline",
            constraints=["16gb VRAM limit", "strict JSON schema"],
            completed_steps=completed,
            failed_step={"step_id": "13", "action": "serialize_manifest", "error": "Invalid JSON key"},
            remaining_steps=[{"step_id": str(i), "description": f"Pending step {i}"} for i in range(14, 21)],
            failure_reason="Step 13 schema validation failed",
            escalation_trigger="invalid_structured_response",
        )

        gw, _, sensenova = _build_hybrid_gateway(
            ollama_responses=["{invalid json output"],
            sensenova_responses=['{"step_id": "13", "manifest_valid": true}'],
        )
        res = await gw.generate(
            prompt="Continue step 13",
            provider="auto",
            operating_mode="local",
            offline_lock="unlocked",
            hints={"require_json": True, "escalation_state": envelope},
        )
        assert res.provider == "sensenova"
        sent_prompt = sensenova.calls[0]["prompt"]
        assert "DO NOT REPEAT COMPLETED STEPS" in sent_prompt
        assert "artifact_1" in sent_prompt
        assert "artifact_12" in sent_prompt
        assert "Step 13 schema validation failed" in sent_prompt
        assert "Pending step 20" in sent_prompt

    @pytest.mark.asyncio
    async def test_adaptive_cycle_replan_builds_state_envelope(self):
        controller = AdaptiveCycleController(budget=ExecutionBudget(max_replans=5))
        step1 = PlanStep(
            step_id="1",
            description="Scan project root",
            tool="files.list_directory",
            arguments={"path": "."},
            status=StepStatus.COMPLETED,
            result=["src", "tests"],
            success_criteria=["Listed root"],
        )
        step2 = PlanStep(
            step_id="2",
            description="Run migration validator",
            proposed_action=ActionProposal(tool_id="data.transform", arguments={"mode": "strict"}),
            tool="data.transform",
            arguments={"mode": "strict"},
            depends_on=["1"],
            status=StepStatus.FAILED,
            success_criteria=["Validated"],
        )
        step3 = PlanStep(
            step_id="3",
            description="Write final report",
            tool="files.write",
            arguments={"path": "out.txt"},
            depends_on=["2"],
            status=StepStatus.PENDING,
            success_criteria=["Written"],
        )
        graph = PlanGraph([step1, step2, step3])
        ctx_mgr = ContextWindowManager()
        replan_engine = BoundedReplanningEngine(max_replans=5)
        from sunday.cognition.budgets import ExecutionBudgetGuard

        guard = ExecutionBudgetGuard(budget=ExecutionBudget())

        async def noop_emit(_chunk: Any) -> None:
            return None

        new_graph = await controller._replan_step(
            plan_graph=graph,
            failed_step=step2,
            error_reason="Schema mismatch on step 2",
            replanning_engine=replan_engine,
            guard=guard,
            context_mgr=ctx_mgr,
            emit=noop_emit,
            user_request="Validate migration and write report",
            constraints=["Preserve step 1 output"],
        )

        env = controller._last_escalation_envelope
        assert env is not None
        assert len(env.completed_steps) == 1
        assert env.completed_steps[0]["step_id"] == "1"
        assert env.failed_step is not None
        assert env.failed_step["step_id"] == "2"
        assert len(env.remaining_steps) == 1
        assert env.remaining_steps[0]["step_id"] == "3"
        assert ctx_mgr.get_block("Escalation State Envelope") is not None
        assert new_graph.steps["1"].status == StepStatus.COMPLETED


class TestSenseNovaReasoningContentAndDirectChat:
    """Tests reasoning_content fallback parsing and direct chat route resolution."""

    @pytest.mark.asyncio
    async def test_sensenova_extracts_reasoning_content_when_content_empty(self):
        provider = SenseNovaProvider(base_url="http://127.0.0.1:8008/v1")

        fake_resp = MagicMock(spec=httpx.Response)
        fake_resp.status_code = 200
        fake_resp.headers = {}
        fake_resp.raise_for_status = MagicMock()
        fake_resp.json.return_value = {
            "choices": [
                {
                    "message": {
                        "role": "assistant",
                        "content": "",
                        "reasoning_content": "Looped step-by-step derivation result: 42",
                    },
                    "finish_reason": "length",
                }
            ],
            "usage": {"prompt_tokens": 10, "completion_tokens": 25, "total_tokens": 35},
        }

        mock_client = AsyncMock()
        mock_client.__aenter__.return_value = mock_client
        mock_client.__aexit__.return_value = False
        mock_client.post.return_value = fake_resp

        with patch("httpx.AsyncClient", return_value=mock_client):
            res = await provider.generate(prompt="Solve X", model="SenseNova-Loop-9B")

        assert res.text == "Looped step-by-step derivation result: 42"
        assert res.provider == "sensenova"

    @pytest.mark.asyncio
    async def test_sensenova_raises_malformed_when_both_content_and_reasoning_missing(self):
        provider = SenseNovaProvider(base_url="http://127.0.0.1:8008/v1")

        fake_resp = MagicMock(spec=httpx.Response)
        fake_resp.status_code = 200
        fake_resp.headers = {}
        fake_resp.raise_for_status = MagicMock()
        fake_resp.json.return_value = {
            "choices": [{"message": {"role": "assistant", "content": None}, "finish_reason": "stop"}]
        }

        mock_client = AsyncMock()
        mock_client.__aenter__.return_value = mock_client
        mock_client.__aexit__.return_value = False
        mock_client.post.return_value = fake_resp

        with patch("httpx.AsyncClient", return_value=mock_client):
            with pytest.raises(MalformedResponseError):
                await provider.generate(prompt="Solve X", model="SenseNova-Loop-9B")

    @pytest.mark.asyncio
    async def test_direct_conversation_route_supports_sensenova_model(self):
        assert "SenseNova-Loop-9B" in api_module._CONVERSATION_MODELS
        payload = api_module.ConversationRequest(message="Derive invariant", model="SenseNova-Loop-9B")
        prov, model, is_local, _, _, _, err = await api_module._resolve_conversation_route(
            gateway=object(),
            payload=payload,
            images_b64=[],
        )
        assert err is None
        assert prov == "sensenova"
        assert model == "SenseNova-Loop-9B"
        assert is_local is True
