"""Tests for the 4-pillar multi-model intelligence orchestration layer:
1. Resilient Fallback + Cooldowns / Quota Tracking
2. Stage- & Modality-Aware Capability Routing
3. Collaborative Multi-Model Stacking (Analyst -> Lead Specialist)
4. Adaptive Privacy- & Complexity-Aware Local/Cloud Routing
"""

from __future__ import annotations

import pytest

from sunday.intelligence.credentials import CredentialResolver
from sunday.intelligence.model_catalog import HealthStatus, ModelCapability, ModelEntry, ModelHealth
from sunday.intelligence.model_gateway import ModelGateway
from sunday.intelligence.providers.base import GenerationResult, RateLimitError


def _register_stacked_models(gw: ModelGateway) -> None:
    gw.register_model(
        ModelEntry(
            id="ollama:qwen3.5-9b:latest",
            name="qwen3.5-9b:latest",
            provider="ollama",
            capabilities=[
                ModelCapability.TEXT_GENERATION,
                ModelCapability.STREAMING,
                ModelCapability.CODE,
                ModelCapability.TOOL_CALLING,
            ],
            is_local=True,
            health=ModelHealth.HEALTHY,
            health_status=HealthStatus.AVAILABLE,
        )
    )
    gw.sync_deepseek_models("flash")
    gw.sync_gemini_models()
    gw.sync_grok_models()


@pytest.mark.asyncio
async def test_deepseek_flash_only_default_and_explicit_pro(monkeypatch):
    gw = ModelGateway()
    monkeypatch.setattr(CredentialResolver, "has_api_key", classmethod(lambda cls, p: p == "deepseek"))

    entries_default = gw.sync_deepseek_models()
    assert [e.name for e in entries_default] == ["deepseek-chat"]
    assert [e.name for e in gw.catalog.list_by_provider("deepseek")] == ["deepseek-chat"]

    entries_pro = gw.sync_deepseek_models("pro")
    assert [e.name for e in entries_pro] == ["deepseek-reasoner"]
    assert [e.name for e in gw.catalog.list_by_provider("deepseek")] == ["deepseek-reasoner"]


@pytest.mark.asyncio
async def test_pillar1_resilient_fallback_and_cooldown_deprioritization(monkeypatch):
    gw = ModelGateway()
    monkeypatch.setattr(
        CredentialResolver,
        "has_api_key",
        classmethod(lambda cls, p: p in {"deepseek", "gemini"}),
    )
    gw.sync_deepseek_models("flash")
    gw.sync_gemini_models()
    gw.preferences.preferred_provider = "deepseek"
    gw.preferences.preferred_model = "deepseek-chat"
    gw.preferences.provider_priority = ["deepseek", "gemini"]
    gw.preferences.allow_cloud_fallback = True
    gw.preferences.prefer_local = False

    async def fail_rate_limit(*args, **kwargs):
        raise RateLimitError("429 Rate limit reached for DeepSeek", provider="deepseek")

    async def succeed_gemini(*args, **kwargs):
        return GenerationResult(
            text="Recovered via Google Gemini",
            model=kwargs.get("model", "gemini-2.5-flash"),
            provider="gemini",
        )

    monkeypatch.setattr(gw.registry.get("deepseek"), "generate", fail_rate_limit)
    monkeypatch.setattr(gw.registry.get("gemini"), "generate", succeed_gemini)

    res = await gw.generate(
        prompt="Write a short Python sorting helper",
        provider="auto",
        operating_mode="online",
        offline_lock="unlocked",
    )
    assert res.provider == "gemini"
    assert res.text == "Recovered via Google Gemini"

    # DeepSeek is now in rate-limit cooldown so next routing decision proactively avoids it
    assert gw.cooldown_manager.is_in_cooldown("deepseek") is True
    next_decision = gw.route(
        prompt="Write a short Python sorting helper",
        operating_mode="online",
        offline_lock="unlocked",
    )
    assert next_decision.selected_provider == "gemini"

    # Quota exhaustion excludes provider entirely when healthy alternatives exist
    gw.cooldown_manager.record_failure(
        "gemini",
        "gemini-2.5-flash",
        RuntimeError("insufficient_quota: billing quota exceeded"),
    )
    monkeypatch.setattr(
        CredentialResolver,
        "has_api_key",
        classmethod(lambda cls, p: p in {"deepseek", "gemini", "grok"}),
    )
    gw.sync_grok_models()
    quota_decision = gw.route(
        prompt="Summarize the latest diagnostics",
        operating_mode="online",
        offline_lock="unlocked",
    )
    assert quota_decision.selected_provider == "grok"
    assert "gemini:gemini-2.5-flash" in quota_decision.rejected_candidates


@pytest.mark.asyncio
async def test_pillar2_stage_and_capability_routing(monkeypatch):
    gw = ModelGateway()
    monkeypatch.setattr(
        CredentialResolver,
        "has_api_key",
        classmethod(lambda cls, p: p in {"deepseek", "gemini", "grok"}),
    )
    _register_stacked_models(gw)
    gw.preferences.preferred_provider = "deepseek"
    gw.preferences.preferred_model = "deepseek-chat"
    gw.preferences.provider_priority = ["deepseek", "gemini", "grok"]

    # Vision routes to Gemini or Grok (DeepSeek has no VISION)
    vision_decision = gw.route(
        prompt="Inspect this screenshot",
        hints={"has_images": True, "category": "vision", "required_capabilities": ["vision"]},
        operating_mode="online",
        offline_lock="unlocked",
    )
    assert vision_decision.selected_provider in {"gemini", "grok"}

    # PLAN stage / coding routes to DeepSeek
    plan_decision = gw.route(
        prompt="Refactor authentication module and fix traceback",
        hints={"cognitive_stage": "PLAN", "category": "coding", "required_capabilities": ["structured_output", "tool_calling", "code"]},
        operating_mode="online",
        offline_lock="unlocked",
    )
    assert plan_decision.selected_provider == "deepseek"
    assert plan_decision.selected_model == "deepseek-chat"

    # Long-context SYNTHESIZE stage routes to Gemini (1M context window + synthesize affinity)
    # when no provider is hard-pinned in ONLINE mode (explicit ONLINE preference now carries +85/+40).
    gw.preferences.preferred_provider = None
    gw.preferences.preferred_model = None
    synth_decision = gw.route(
        prompt="Synthesize this full document repository " + ("word " * 7000),
        hints={"cognitive_stage": "SYNTHESIZE", "category": "summarization"},
        operating_mode="online",
        offline_lock="unlocked",
    )
    assert synth_decision.selected_provider == "gemini"


@pytest.mark.asyncio
async def test_pillar3_collaborative_multi_model_stacking(monkeypatch):
    gw = ModelGateway()
    monkeypatch.setattr(
        CredentialResolver,
        "has_api_key",
        classmethod(lambda cls, p: p in {"deepseek", "gemini"}),
    )
    _register_stacked_models(gw)
    gw.preferences.preferred_provider = "deepseek"
    gw.preferences.preferred_model = "deepseek-chat"
    gw.preferences.provider_priority = ["deepseek", "gemini"]
    gw.preferences.enable_collaborative_stacking = True

    calls: list[tuple[str, str]] = []

    async def gemini_analyst(*args, **kwargs):
        calls.append(("gemini", kwargs.get("model", "")))
        return GenerationResult(
            text="Stage A Analyst Brief: The screenshot shows a TypeError in auth.py line 42.",
            model=kwargs.get("model", "gemini-2.5-flash"),
            provider="gemini",
        )

    async def deepseek_specialist(*args, **kwargs):
        calls.append(("deepseek", kwargs.get("model", "")))
        prompt_text = kwargs.get("prompt") or (args[0] if args else "")
        assert "Stage A Analyst Brief" in prompt_text
        return GenerationResult(
            text="Stage B Specialist Patch: Guard against None token in auth.py.",
            model=kwargs.get("model", "deepseek-chat"),
            provider="deepseek",
        )

    monkeypatch.setattr(gw.registry.get("gemini"), "generate", gemini_analyst)
    monkeypatch.setattr(gw.registry.get("deepseek"), "generate", deepseek_specialist)

    res = await gw.generate(
        prompt="Inspect this error screenshot and write the Python fix",
        provider="auto",
        operating_mode="online",
        offline_lock="unlocked",
        hints={
            "has_images": True,
            "category": "vision",
            "allow_collaborative_stack": True,
        },
    )
    assert res.provider == "deepseek"
    assert "Stage B Specialist Patch" in res.text
    assert [c[0] for c in calls] == ["gemini", "deepseek"]
    assert res.metadata and "collaboration" in res.metadata
    assert len(res.metadata["collaboration"]["steps"]) == 2


@pytest.mark.asyncio
async def test_pillar4_adaptive_local_cloud_routing_in_auto_mode(monkeypatch):
    gw = ModelGateway()
    monkeypatch.setattr(
        CredentialResolver,
        "has_api_key",
        classmethod(lambda cls, p: p in {"deepseek", "gemini"}),
    )
    _register_stacked_models(gw)
    gw.preferences.prefer_local = True
    gw.preferences.adaptive_complexity_routing = True
    gw.preferences.allow_cloud_for_sensitive = False

    # 1. Sensitive data stays strictly local regardless of complexity
    sensitive_decision = gw.route(
        prompt="Audit my password and SSN secret key architecture refactor",
        hints={"requires_specialist": True},
        operating_mode="auto",
        offline_lock="unlocked",
    )
    assert sensitive_decision.is_local is True
    assert sensitive_decision.selected_provider == "ollama"

    # 2. Routine lightweight prompt stays local for speed & zero cost
    routine_decision = gw.route(
        prompt="Say hello",
        operating_mode="auto",
        offline_lock="unlocked",
    )
    assert routine_decision.is_local is True
    assert routine_decision.selected_provider == "ollama"

    # 3. High-complexity public specialist coding task escalates to DeepSeek in AUTO mode
    complex_decision = gw.route(
        prompt="Refactor and debug this multi-step algorithm architecture traceback",
        hints={"category": "coding", "requires_specialist": True},
        operating_mode="auto",
        offline_lock="unlocked",
    )
    assert complex_decision.is_local is False
    assert complex_decision.selected_provider == "deepseek"


@pytest.mark.asyncio
async def test_single_provider_multi_key_stacking_and_automatic_key_rotation(tmp_path, monkeypatch):
    import httpx
    from sunday.intelligence.providers.openai_compatible import DeepSeekProvider

    monkeypatch.setenv("SUNDAY_CREDENTIALS_FILE", str(tmp_path / "creds.enc"))
    CredentialResolver.set_api_key("deepseek", "sk-deepseek-key-1", append=False)
    CredentialResolver.set_api_key("deepseek", "sk-deepseek-key-2", append=True)

    meta = CredentialResolver.get_stacked_keys_metadata("deepseek")
    assert len(meta) == 2
    assert meta[0]["is_primary"] is True
    assert meta[1]["is_primary"] is False
    assert CredentialResolver.get_all_api_keys("deepseek") == ["sk-deepseek-key-1", "sk-deepseek-key-2"]

    used_auth_headers: list[str] = []

    class _FakeResponse:
        def __init__(self, status_code: int, payload: dict):
            self.status_code = status_code
            self._payload = payload
            self.headers: dict[str, str] = {}
            self.text = str(payload)

        def json(self):
            return self._payload

        def raise_for_status(self):
            if self.status_code >= 400:
                raise httpx.HTTPStatusError("err", request=None, response=self)

    class _FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def post(self, url, json=None, headers=None):
            auth = (headers or {}).get("Authorization", "")
            used_auth_headers.append(auth)
            if "sk-deepseek-key-1" in auth:
                return _FakeResponse(429, {"error": {"message": "Rate limit exceeded"}})
            return _FakeResponse(
                200,
                {
                    "choices": [{"message": {"content": "Succeeded with stacked key 2"}, "finish_reason": "stop"}],
                    "usage": {"total_tokens": 12},
                },
            )

    monkeypatch.setattr(httpx, "AsyncClient", _FakeAsyncClient)

    provider = DeepSeekProvider()
    provider.max_retries = 0
    res = await provider.generate("Hello", model="deepseek-chat")
    assert res.text == "Succeeded with stacked key 2"
    assert used_auth_headers == ["Bearer sk-deepseek-key-1", "Bearer sk-deepseek-key-2"]
    # Key 2 was promoted to primary after Key 1 hit 429
    assert CredentialResolver.get_api_key("deepseek") == "sk-deepseek-key-2"

    # Removing key-1 leaves key-2 intact
    assert CredentialResolver.delete_api_key("deepseek", key_id="key-1") is True
    assert CredentialResolver.get_all_api_keys("deepseek") == ["sk-deepseek-key-2"]


def test_grok_vision_and_deepseek_fast_tier_metadata():
    from sunday.intelligence.providers.openai_compatible import DeepSeekProvider, GrokProvider

    vision_caps = GrokProvider.infer_capabilities("grok-2-vision-1212")
    assert ModelCapability.VISION in vision_caps
    assert DeepSeekProvider.infer_metadata("deepseek-chat")["fast_tier"] is True
    assert DeepSeekProvider.infer_metadata("deepseek-reasoner")["reasoning"] is True
