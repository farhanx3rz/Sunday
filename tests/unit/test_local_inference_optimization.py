"""Unit tests for local inference optimization: single-model memory guard and tiered routing."""

from __future__ import annotations

import json
import pytest

from sunday.intelligence.health import HealthCheckRecord, HealthMonitor
from sunday.intelligence.model_catalog import HealthStatus, ModelCapability, ModelCatalog, ModelEntry, ModelHealth
from sunday.intelligence.modes import OfflineLock, OperatingMode
from sunday.intelligence.providers.ollama import OllamaProvider
from sunday.intelligence.registry import ProviderRegistry
from sunday.intelligence.router import ModelRouter, RoutingPreferences
from sunday.intelligence.task_classifier import PrivacyLevel


def _make_tiered_router(*, prefer_fast: bool = False) -> ModelRouter:
    cat = ModelCatalog()
    reg = ProviderRegistry()
    reg.register(OllamaProvider(), overwrite=True)
    hm = HealthMonitor()
    hm._cache["ollama"] = HealthCheckRecord(
        provider="ollama",
        healthy=True,
        status=HealthStatus.AVAILABLE,
        latency_ms=25.0,
    )

    cat.register(
        ModelEntry(
            id="ollama:qwen3.5-9b:latest",
            name="qwen3.5-9b:latest",
            provider="ollama",
            capabilities=[
                ModelCapability.TEXT_GENERATION,
                ModelCapability.STREAMING,
                ModelCapability.CODE,
                ModelCapability.TOOL_CALLING,
                ModelCapability.STRUCTURED_OUTPUT,
            ],
            is_local=True,
            health=ModelHealth.HEALTHY,
            health_status=HealthStatus.AVAILABLE,
            context_window=16384,
            estimated_vram_mb=5500,
            metadata={"reasoning": True, "parameter_size": "9.0B"},
        )
    )
    cat.register(
        ModelEntry(
            id="ollama:qwen3:4b",
            name="qwen3:4b",
            provider="ollama",
            capabilities=[
                ModelCapability.TEXT_GENERATION,
                ModelCapability.STREAMING,
                ModelCapability.CODE,
                ModelCapability.TOOL_CALLING,
                ModelCapability.STRUCTURED_OUTPUT,
            ],
            is_local=True,
            health=ModelHealth.HEALTHY,
            health_status=HealthStatus.AVAILABLE,
            context_window=16384,
            estimated_vram_mb=3000,
            metadata={"reasoning": True, "parameter_size": "4.0B"},
        )
    )
    return ModelRouter(
        catalog=cat,
        registry=reg,
        health_monitor=hm,
        preferences=RoutingPreferences(prefer_local=True, prefer_fast=prefer_fast),
    )


def test_tiered_local_routing_simple_to_4b_and_complex_to_9b():
    router = _make_tiered_router(prefer_fast=False)

    # Lightweight/simple general summarization -> compact 4B fast-tier model
    simple_decision = router.route(
        "Summarize these 3 short meeting bullets cleanly.",
        hints={"category": "summarization", "privacy_level": "private"},
        operating_mode=OperatingMode.AUTO,
        offline_lock=OfflineLock.UNLOCKED,
    )
    assert simple_decision.selected_provider == "ollama"
    assert simple_decision.selected_model == "qwen3:4b"
    assert simple_decision.is_local is True
    assert simple_decision.privacy_level == PrivacyLevel.PRIVATE

    # Complex planning / multi-step coding -> retain full 9B model
    complex_decision = router.route(
        "Investigate project_copy test failures, refactor pricing bug across modules, and verify pytest passes.",
        hints={"category": "coding", "cognitive_stage": "PLAN", "privacy_level": "private"},
        operating_mode=OperatingMode.AUTO,
        offline_lock=OfflineLock.UNLOCKED,
    )
    assert complex_decision.selected_provider == "ollama"
    assert complex_decision.selected_model == "qwen3.5-9b:latest"
    assert complex_decision.is_local is True


def test_uitars_payload_sets_short_keep_alive_and_single_model_guard(monkeypatch):
    monkeypatch.setenv("SUNDAY_OLLAMA_SINGLE_MODEL_MODE", "1")
    prov = OllamaProvider()
    vlm_payload = prov._build_payload(
        prompt="Locate Save button",
        model="hf.co/bartowski/UI-TARS-2B-SFT-GGUF:Q4_K_M",
        stream=False,
        kwargs={"images": ["aGVsbG8="]},
    )
    assert vlm_payload.get("keep_alive") == "0"

    qwen_payload = prov._build_payload(
        prompt="Plan tasks",
        model="qwen3:4b",
        stream=False,
        kwargs={"think": False},
    )
    assert "keep_alive" not in qwen_payload


@pytest.mark.asyncio
async def test_ollama_provider_unloads_previous_heavy_model_on_switch(monkeypatch):
    monkeypatch.setenv("SUNDAY_OLLAMA_SINGLE_MODEL_MODE", "1")
    prov = OllamaProvider(base_url="http://127.0.0.1:11434")
    posted_payloads: list[dict] = []

    class _FakeResp:
        def __init__(self, payload: dict) -> None:
            self.status_code = 200
            self._payload = payload
            self.text = json.dumps(payload)

        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict:
            return self._payload

    class _FakeClient:
        def __init__(self, *args, **kwargs) -> None:
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def post(self, url: str, json: dict | None = None, **kwargs):
            posted_payloads.append({"url": url, "json": dict(json or {})})
            if str(url).endswith("/api/embed"):
                return _FakeResp({"embeddings": [[0.1, 0.2, 0.3]]})
            return _FakeResp({"response": "ok", "done": True, "done_reason": "stop", "eval_count": 5})

    monkeypatch.setattr("sunday.intelligence.providers.ollama.httpx.AsyncClient", _FakeClient)

    await prov.generate(prompt="First call", model="qwen3.5-9b:latest")
    assert len(posted_payloads) == 1
    assert posted_payloads[0]["json"]["model"] == "qwen3.5-9b:latest"
    assert prov._active_model == "qwen3.5-9b:latest"

    # Switching to qwen3:4b must first unload qwen3.5-9b:latest with keep_alive=0
    await prov.generate(prompt="Second call", model="qwen3:4b")
    assert len(posted_payloads) == 3
    assert posted_payloads[1]["json"] == {"model": "qwen3.5-9b:latest", "keep_alive": 0}
    assert posted_payloads[2]["json"]["model"] == "qwen3:4b"
    assert prov._active_model == "qwen3:4b"

    # Switching to embedding model must NOT evict active heavy generation model
    await prov.embed(["hello world"], model="nomic-embed-text:latest")
    assert prov._active_model == "qwen3:4b"


def test_qwen3_4b_profile_caps_num_ctx_to_prevent_kv_spill():
    prov = OllamaProvider(base_url="http://127.0.0.1:11434")
    fast_payload = prov._build_payload(prompt="Summarize short bullets", model="qwen3:4b", stream=False, kwargs={})
    heavy_payload = prov._build_payload(prompt="Plan full DAG", model="qwen3.5-9b:latest", stream=False, kwargs={})

    assert fast_payload["options"]["num_ctx"] == 4096
    assert fast_payload["options"]["num_predict"] == 1024
    assert heavy_payload["options"]["num_ctx"] == 16384
    assert heavy_payload["options"]["num_predict"] == 2048


@pytest.mark.asyncio
async def test_ollama_generate_steps_down_num_ctx_on_runner_crash_retry(monkeypatch):
    prov = OllamaProvider(base_url="http://127.0.0.1:11434")
    posted_payloads: list[dict] = []

    class _FakeResp:
        def __init__(self, status_code: int, payload: dict) -> None:
            self.status_code = status_code
            self._payload = payload
            self.text = "" if status_code < 400 else str(payload.get("error") or "")

        def raise_for_status(self) -> None:
            if self.status_code >= 400:
                raise RuntimeError(f"HTTP {self.status_code}")

        def json(self) -> dict:
            return self._payload

    class _FakeClient:
        def __init__(self, *args, **kwargs) -> None:
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def post(self, url: str, json: dict | None = None, **kwargs):
            import copy

            posted_payloads.append({"url": url, "json": copy.deepcopy(json or {})})
            if len(posted_payloads) == 1:
                return _FakeResp(
                    500,
                    {"error": "model runner has unexpectedly stopped, this may be due to resource limitations"},
                )
            return _FakeResp(200, {"response": "recovered", "done": True, "done_reason": "stop", "eval_count": 3})

    async def _fast_sleep(_seconds: float) -> None:
        return None

    monkeypatch.setattr("sunday.intelligence.providers.ollama.httpx.AsyncClient", _FakeClient)
    monkeypatch.setattr("sunday.intelligence.providers.ollama.asyncio.sleep", _fast_sleep)

    res = await prov.generate(prompt="Hello", model="qwen3.5-9b:latest")
    assert res.text == "recovered"
    assert len(posted_payloads) == 2
    assert posted_payloads[0]["json"]["options"]["num_ctx"] == 16384
    assert posted_payloads[1]["json"]["options"]["num_ctx"] == 4096

