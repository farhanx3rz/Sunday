"""Tests for Dual Intelligence mode, encrypted provider credentials, Grok validation, and secret redaction."""

import importlib
from datetime import datetime, timezone
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from sunday.core.audit import redact_secrets
from sunday.core.config import reset_settings, settings
from sunday.core.security import token_store
from sunday.intelligence.credentials import CredentialResolver, EncryptedCredentialStore
from sunday.intelligence.health import HealthCheckRecord
from sunday.intelligence.model_catalog import HealthStatus, ModelCapability, ModelEntry
from sunday.intelligence.modes import OfflineLock, OperatingMode
from sunday.intelligence.providers.base import ProviderHealth
from sunday.intelligence.providers.openai_compatible import GrokProvider

api_module = importlib.import_module("sunday.api.app")


@pytest.fixture
def isolated_env(tmp_path, monkeypatch):
    creds_file = tmp_path / "provider_creds.enc"
    sec_file = tmp_path / "security_state.json"
    monkeypatch.setenv("SUNDAY_CREDENTIALS_FILE", str(creds_file))
    monkeypatch.setenv("SUNDAY_SECURITY_STATE_FILE", str(sec_file))
    api_key_envs = (
        "SUNDAY_GROK_API_KEY", "GROK_API_KEY", "XAI_API_KEY",
        "SUNDAY_DEEPSEEK_API_KEY", "DEEPSEEK_API_KEY",
        "SUNDAY_GEMINI_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY",
        "SUNDAY_NVIDIA_API_KEY", "NVIDIA_API_KEY", "NVAPI_KEY",
        "SUNDAY_OPENAI_API_KEY", "OPENAI_API_KEY",
        "SUNDAY_ANTHROPIC_API_KEY", "ANTHROPIC_API_KEY",
        "SUNDAY_OMNIROUTE_API_KEY", "OMNIROUTE_API_KEY",
        "SUNDAY_OLLAMA_API_KEY", "OLLAMA_API_KEY",
        "OPENROUTER_API_KEY", "MINIMAX_API_KEY",
    )
    secret_attrs = (
        "grok_api_key", "deepseek_api_key", "gemini_api_key", "nvidia_api_key",
        "openai_api_key", "anthropic_api_key", "omniroute_api_key", "ollama_api_key",
    )
    for env_key in api_key_envs:
        monkeypatch.delenv(env_key, raising=False)
    from sunday.core import config as sunday_config
    for attr in secret_attrs:
        if hasattr(sunday_config.secret_settings, attr):
            monkeypatch.setattr(sunday_config.secret_settings, attr, "")
    reset_settings()
    for attr in secret_attrs:
        if hasattr(sunday_config.secret_settings, attr):
            monkeypatch.setattr(sunday_config.secret_settings, attr, "")
    settings.operating_mode = "local"
    settings.offline_lock = "unlocked"
    api_module._model_gateway = None
    yield {"creds_file": creds_file, "sec_file": sec_file}
    api_module._model_gateway = None
    reset_settings()
    for attr in secret_attrs:
        if hasattr(sunday_config.secret_settings, attr):
            monkeypatch.setattr(sunday_config.secret_settings, attr, "")
    settings.operating_mode = "local"
    settings.offline_lock = "unlocked"


@pytest.fixture
def auth_client(isolated_env):
    token_store._tokens.clear()
    token = token_store.generate_token("dual_intel_test")
    client = TestClient(app=api_module.app)
    client.headers.update({"Authorization": f"Bearer {token}"})
    return client


def test_redact_secrets_masks_xai_tokens():
    raw = "xai-AbCdEfGh1234567890"
    exact = redact_secrets(raw)
    assert exact is not None
    assert exact != raw
    assert "..." in exact
    assert "AbCdEfGh123456" not in exact

    embedded = redact_secrets(f"Request failed using key {raw} against /v1/models")
    assert embedded is not None
    assert raw not in embedded
    assert "***REDACTED***" in embedded


def test_encrypted_credential_store_and_resolver(isolated_env):
    raw_key = "xai-secret-grok-key-9876543210"
    CredentialResolver.set_api_key("grok", raw_key)

    creds_file = isolated_env["creds_file"]
    assert creds_file.exists()
    raw_disk_content = creds_file.read_text(encoding="utf-8")
    assert raw_key not in raw_disk_content

    assert CredentialResolver.has_api_key("grok") is True
    assert CredentialResolver.get_api_key("grok") == raw_key

    masked = CredentialResolver.get_masked_key("grok")
    assert masked is not None
    assert raw_key not in masked
    assert masked.endswith("3210")

    # Separate store instance reading same encrypted file succeeds
    store = EncryptedCredentialStore()
    assert store.get_key("grok") == raw_key

    assert CredentialResolver.delete_api_key("grok") is True
    assert CredentialResolver.has_api_key("grok") is False
    assert CredentialResolver.get_api_key("grok") is None


def test_provider_config_connect_deepseek_flash_default_and_pro_explicit(auth_client, monkeypatch):
    from sunday.intelligence.providers.openai_compatible import DeepSeekProvider

    monkeypatch.setattr(
        DeepSeekProvider,
        "health",
        AsyncMock(
            return_value=ProviderHealth(
                healthy=True,
                status=HealthStatus.AVAILABLE,
                message="Connected to DeepSeek",
                latency_ms=25.0,
            )
        ),
    )

    resp = auth_client.post(
        "/models/providers/config",
        json={"provider": "deepseek", "api_key": "sk-deepseek-test-123456", "activate_online": True},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["active_provider"] == "deepseek"
    assert data["active_model"] == "deepseek-chat"
    gw = api_module.get_model_gateway()
    assert [m.name for m in gw.catalog.list_by_provider("deepseek")] == ["deepseek-chat"]

    resp_pro = auth_client.post(
        "/models/providers/config",
        json={
            "provider": "deepseek",
            "api_key": "sk-deepseek-test-123456",
            "preferred_model": "pro",
            "activate_online": True,
        },
    )
    assert resp_pro.status_code == 200
    assert resp_pro.json()["active_model"] == "deepseek-reasoner"
    assert [m.name for m in gw.catalog.list_by_provider("deepseek")] == ["deepseek-reasoner"]


def test_provider_config_rejects_invalid_grok_key_and_preserves_local_mode(auth_client, monkeypatch):
    monkeypatch.setattr(
        GrokProvider,
        "health",
        AsyncMock(
            return_value=ProviderHealth(
                healthy=False,
                status=HealthStatus.AUTHENTICATION_FAILURE,
                message="Invalid xAI credentials for key xai-invalid-1234567890",
            )
        ),
    )

    resp = auth_client.post(
        "/models/providers/config",
        json={"provider": "grok", "api_key": "xai-invalid-1234567890", "activate_online": True},
    )
    assert resp.status_code == 401
    assert "xai-invalid-1234567890" not in resp.text
    assert CredentialResolver.has_api_key("grok") is False

    modes = auth_client.get("/system/modes").json()
    assert modes["mode"] == "local"
    assert modes["online_ready"] is False


def test_provider_config_rejects_when_offline_lock_active(auth_client):
    lock_resp = auth_client.put(
        "/system/modes",
        json={"offline_lock": "locked", "reason": "Strict offline security test"},
    )
    assert lock_resp.status_code == 200

    resp = auth_client.post(
        "/models/providers/config",
        json={"provider": "grok", "api_key": "xai-valid-1234567890", "activate_online": True},
    )
    assert resp.status_code == 409
    assert CredentialResolver.has_api_key("grok") is False


def test_provider_config_connect_grok_and_delete_reverts_to_local(auth_client, monkeypatch):
    secret_key = "xai-live-grok-secret-99998888"

    monkeypatch.setattr(
        GrokProvider,
        "health",
        AsyncMock(
            return_value=ProviderHealth(
                healthy=True,
                status=HealthStatus.AVAILABLE,
                message="Connected to Grok (xAI)",
                latency_ms=42.0,
            )
        ),
    )
    monkeypatch.setattr(
        GrokProvider,
        "list_models",
        AsyncMock(return_value=["grok-3-mini", "grok-3"]),
    )

    initial_cfg = auth_client.get("/models/providers/config").json()
    assert initial_cfg["online_ready"] is False
    grok_init = next(p for p in initial_cfg["providers"] if p["id"] == "grok")
    deepseek_init = next(p for p in initial_cfg["providers"] if p["id"] == "deepseek")
    gemini_init = next(p for p in initial_cfg["providers"] if p["id"] == "gemini")
    assert grok_init["configured"] is False
    assert grok_init["implemented"] is True
    assert deepseek_init["implemented"] is True
    assert gemini_init["implemented"] is True

    connect_resp = auth_client.post(
        "/models/providers/config",
        json={"provider": "grok", "api_key": secret_key, "activate_online": True},
    )
    assert connect_resp.status_code == 200
    assert secret_key not in connect_resp.text

    data = connect_resp.json()
    assert data["mode"] == "online"
    assert data["online_ready"] is True
    assert data["active_provider"] == "grok"
    assert data["active_model"] in {"grok-3-mini", "grok-3"}

    grok_cfg = next(p for p in data["providers"] if p["id"] == "grok")
    assert grok_cfg["configured"] is True
    assert grok_cfg["masked_key"] is not None
    assert secret_key not in grok_cfg["masked_key"]
    assert grok_cfg["masked_key"].endswith("8888")

    status_data = auth_client.get("/system/status").json()
    assert status_data["mode"] == "online"
    assert status_data["online_ready"] is True
    assert status_data["active_provider"] == "grok"

    models_data = auth_client.get("/models").json()
    grok_models = [m for m in models_data["models"] if m["provider"] == "grok"]
    assert [m["name"] for m in grok_models] == ["grok-3-mini", "grok-3"]

    # Router prioritizes Grok over a healthy local model in ONLINE mode
    gw = api_module.get_model_gateway()
    local_entry = ModelEntry(
        id="ollama:qwen3.5-9b:latest",
        name="qwen3.5-9b:latest",
        provider="ollama",
        capabilities=[ModelCapability.TEXT_GENERATION, ModelCapability.STREAMING],
        is_local=True,
    )
    gw.catalog.register(local_entry)
    now_utc = datetime.now(timezone.utc)
    gw.health_monitor._cache["ollama"] = HealthCheckRecord(
        provider="ollama",
        status=HealthStatus.AVAILABLE,
        healthy=True,
        message="Local Ollama healthy",
        checked_at=now_utc,
        last_success_at=now_utc,
    )
    gw.preferences.preferred_provider = None
    gw.preferences.preferred_model = None
    decision = gw.router.route(
        prompt="Explain distributed consensus algorithms",
        operating_mode=OperatingMode.ONLINE,
        offline_lock=OfflineLock.UNLOCKED,
    )
    assert decision.selected_provider == "grok"
    assert "Cloud execution prioritized in ONLINE mode" in decision.reason

    # Deleting the key removes Grok models and reverts ONLINE -> LOCAL automatically
    del_resp = auth_client.delete("/models/providers/config/grok")
    assert del_resp.status_code == 200
    del_data = del_resp.json()
    assert del_data["online_ready"] is False
    assert del_data["mode"] == "local"
    assert CredentialResolver.has_api_key("grok") is False

    post_del_models = auth_client.get("/models").json()
    assert all(m["provider"] != "grok" for m in post_del_models["models"])


def test_per_mode_routing_embedding_exclusion_and_live_voice_isolation(auth_client, monkeypatch):
    """Per-mode routing honors local/online/auto selections, excludes embedding models, and isolates /voice/live/*."""
    gw = api_module.get_model_gateway()
    gw.catalog.register(
        ModelEntry(
            id="ollama:nomic-embed-text:latest",
            name="nomic-embed-text:latest",
            provider="ollama",
            capabilities=[ModelCapability.EMBEDDING],
            is_local=True,
        )
    )
    gw.catalog.register(
        ModelEntry(
            id="ollama:ui-tars-1.5-7b:latest",
            name="ui-tars-1.5-7b:latest",
            provider="ollama",
            capabilities=[ModelCapability.VISION, ModelCapability.STREAMING],
            is_local=True,
        )
    )
    gw.catalog.register(
        ModelEntry(
            id="ollama:qwen3.5-9b:latest",
            name="qwen3.5-9b:latest",
            provider="ollama",
            capabilities=[
                ModelCapability.TEXT_GENERATION,
                ModelCapability.STREAMING,
                ModelCapability.TOOL_CALLING,
                ModelCapability.STRUCTURED_OUTPUT,
            ],
            is_local=True,
        )
    )

    # Attempting to set an embedding model as local_preferred_model is ignored
    pref_resp = auth_client.put(
        "/models/routing/preferences",
        json={"local_preferred_provider": "ollama", "local_preferred_model": "nomic-embed-text:latest"},
    )
    assert pref_resp.status_code == 200
    status_data = auth_client.get("/system/status").json()
    assert status_data["mode"] == "local"
    assert status_data["active_provider"] == "ollama"
    assert status_data["active_model"] == "qwen3.5-9b:latest"
    assert status_data["mode_routing"]["local"]["model"] == "qwen3.5-9b:latest"

    # ModelRouter excludes embedding-only models on text generation tasks
    decision = gw.router.route(
        prompt="Summarize local folder structure",
        operating_mode=OperatingMode.LOCAL,
        offline_lock=OfflineLock.UNLOCKED,
    )
    assert decision.selected_model == "qwen3.5-9b:latest"
    assert "Embedding-only model" in decision.rejected_candidates.get("ollama:nomic-embed-text:latest", "")

    # Active live voice session cannot be polled or stopped by a different account
    fake_sess = api_module._HostLiveMicSession(language="en", owner_account_id="00000000-0000-0000-0000-000000000099")
    fake_sess.active = True
    monkeypatch.setattr(api_module, "_host_live_mic", fake_sess)
    try:
        poll_resp = auth_client.post("/voice/live/poll")
        stop_resp = auth_client.post("/voice/live/stop")
        assert poll_resp.status_code == 403
        assert poll_resp.json()["error"] == "live_voice_account_mismatch"
        assert stop_resp.status_code == 403
        assert stop_resp.json()["error"] == "live_voice_account_mismatch"
    finally:
        monkeypatch.setattr(api_module, "_host_live_mic", None)

    # Cloud profile enforces strict per-token multi-tenant isolation by default (outside pytest guard too)
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.delenv("SUNDAY_SHARED_PERSONAL_ACCOUNT", raising=False)
    monkeypatch.setenv("SUNDAY_PROFILE", "cloud")

    class _Tok:
        def __init__(self, tid: str) -> None:
            self.id = tid

    assert api_module._account_id(_Tok("tok-alpha")) != api_module._account_id(_Tok("tok-beta"))
    monkeypatch.setenv("SUNDAY_PROFILE", "local")
    assert api_module._account_id(_Tok("tok-alpha")) == api_module._account_id(_Tok("tok-beta"))
