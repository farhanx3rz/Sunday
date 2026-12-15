from __future__ import annotations

import pytest
from sunday.intelligence.model_catalog import ModelCatalog, ModelEntry
from sunday.intelligence.health import HealthMonitor
from sunday.intelligence.modes import OperatingMode, OfflineLock
from sunday.intelligence.providers.base import ModelCapability
from sunday.intelligence.providers.ollama import OllamaProvider
from sunday.intelligence.providers.openai_compatible import DeepSeekProvider, GeminiProvider
from sunday.intelligence.registry import ProviderRegistry
from sunday.intelligence.router import ModelRouter, RoutingPreferences
from sunday.intelligence.task_classifier import TaskClassifier


def test_deepseek_primary_routing_and_vision_fallback(monkeypatch):
    monkeypatch.setenv("SUNDAY_DEEPSEEK_API_KEY", "ds-test-key")
    monkeypatch.setenv("SUNDAY_GEMINI_API_KEY", "gem-test-key")

    catalog = ModelCatalog()
    registry = ProviderRegistry()
    registry.register(OllamaProvider(), overwrite=True)
    registry.register(DeepSeekProvider(), overwrite=True)
    registry.register(GeminiProvider(), overwrite=True)

    catalog.register(
        ModelEntry(
            id="ollama:qwen3.5-9b:latest",
            name="qwen3.5-9b:latest",
            provider="ollama",
            capabilities=[ModelCapability.TEXT_GENERATION, ModelCapability.STREAMING, ModelCapability.TOOL_CALLING, ModelCapability.CODE],
            is_local=True,
        )
    )
    catalog.register(
        ModelEntry(
            id="deepseek:deepseek-chat",
            name="deepseek-chat",
            provider="deepseek",
            capabilities=DeepSeekProvider.infer_capabilities("deepseek-chat"),
            is_local=False,
            metadata=DeepSeekProvider.infer_metadata("deepseek-chat"),
        )
    )
    catalog.register(
        ModelEntry(
            id="gemini:gemini-2.5-flash",
            name="gemini-2.5-flash",
            provider="gemini",
            capabilities=GeminiProvider.infer_capabilities("gemini-2.5-flash"),
            is_local=False,
            metadata=GeminiProvider.infer_metadata("gemini-2.5-flash"),
        )
    )

    prefs = RoutingPreferences(
        prefer_local=False,
        allow_cloud_fallback=True,
        preferred_provider="deepseek",
        preferred_model="deepseek-chat",
        provider_priority=["deepseek", "gemini"],
        auto_preferred_provider="deepseek",
        auto_preferred_model="deepseek-chat",
    )
    router = ModelRouter(catalog=catalog, registry=registry, health_monitor=HealthMonitor(), preferences=prefs)

    # 1. Text / screen-map / planning task routes to DeepSeek primary
    req_text = TaskClassifier.classify("Explain what this highlighted function does", {"stream": True})
    decision = router.route(
        "Explain what this highlighted function does",
        operating_mode=OperatingMode.AUTO,
        offline_lock=OfflineLock.UNLOCKED,
    )
    assert decision.selected_provider == "deepseek"
    assert decision.selected_model == "deepseek-chat"

    # 2. Explicit raw image vision task automatically falls back to Gemini (has VISION)
    vision_decision = router.route(
        "Describe this photo",
        hints={"has_images": True, "category": "vision", "required_capabilities": ["vision", "streaming"]},
        operating_mode=OperatingMode.AUTO,
        offline_lock=OfflineLock.UNLOCKED,
    )
    assert vision_decision.selected_provider == "gemini"


def test_validate_provisioning_request_allows_tauri_localhost():
    from types import SimpleNamespace
    import pytest
    from fastapi import HTTPException
    from sunday.core.security import validate_provisioning_request

    for allowed_origin in ("http://tauri.localhost", "https://tauri.localhost", "tauri://localhost"):
        req = SimpleNamespace(
            client=SimpleNamespace(host="127.0.0.1"),
            headers={"host": "127.0.0.1:8000", "origin": allowed_origin},
        )
        validate_provisioning_request(req)

    bad_req = SimpleNamespace(
        client=SimpleNamespace(host="127.0.0.1"),
        headers={"host": "127.0.0.1:8000", "origin": "https://evil.example"},
    )
    with pytest.raises(HTTPException) as exc_info:
        validate_provisioning_request(bad_req)
    assert exc_info.value.status_code == 403


@pytest.mark.asyncio
async def test_voice_desktop_session_issues_local_token_only_on_allowed_loopback():
    from types import SimpleNamespace
    import pytest
    from fastapi import HTTPException
    from sunday.api.routers.intelligence import set_voice_desktop_session
    from sunday.core.security import token_store

    unauth_req = SimpleNamespace(
        client=SimpleNamespace(host="127.0.0.1"),
        headers={"host": "127.0.0.1:8000", "origin": "http://tauri.localhost"},
    )
    with pytest.raises(HTTPException) as unauth_exc:
        await set_voice_desktop_session(unauth_req, {"authenticated": True, "issue_local_token": True})
    assert unauth_exc.value.status_code == 401

    desktop_tok = token_store.generate_token("desktop-voice-test", scope="desktop")
    ok_req = SimpleNamespace(
        client=SimpleNamespace(host="127.0.0.1"),
        headers={
            "host": "127.0.0.1:8000",
            "origin": "http://tauri.localhost",
            "authorization": f"Bearer {desktop_tok}",
        },
    )
    res = await set_voice_desktop_session(ok_req, {"authenticated": True, "issue_local_token": True})
    assert res["desktop_authenticated"] is True
    assert isinstance(res.get("local_token"), str) and len(res["local_token"]) >= 16
    assert await token_store.validate_token_async(res["local_token"]) is not None

    bad_req = SimpleNamespace(
        client=SimpleNamespace(host="127.0.0.1"),
        headers={
            "host": "127.0.0.1:8000",
            "origin": "https://evil.example",
            "authorization": f"Bearer {desktop_tok}",
        },
    )
    with pytest.raises(HTTPException) as exc_info:
        await set_voice_desktop_session(bad_req, {"authenticated": True, "issue_local_token": True})
    assert exc_info.value.status_code == 403


