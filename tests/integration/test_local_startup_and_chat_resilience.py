"""Integration tests covering local startup provisioning, worker binding, model filtering, and chat stream fallback."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import importlib
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from sunday.cognition.capability_registry import CapabilityRegistry, CapabilityStatus
from sunday.core.config import reset_settings
from sunday.core.health_monitor import SystemHealthMonitor
from sunday.core.security import auth_rate_limiter, _pairing_rate_limiter, token_store
from sunday.db import connection as db_conn
from sunday.db.models import Device, DeviceCapability
from sunday.devices.repository import SqlDeviceRepository
from sunday.intelligence.model_catalog import HealthStatus, ModelCapability, ModelEntry, ModelHealth
from sunday.intelligence.model_gateway import ModelGateway
from sunday.intelligence.providers.base import ProviderError
from sunday.intelligence.providers.ollama import OllamaProvider
from sunday.intelligence.providers.openai_compatible import BonsaiLocalProvider, SenseNovaProvider
from sunday.intelligence.types import StreamChunk

api_module = importlib.import_module("sunday.api.app")


@pytest.mark.asyncio
async def test_ollama_discover_models_skips_unsupported_sensenova_loop(monkeypatch: pytest.MonkeyPatch):
    """Ollama models whose family is sensenova_loop are excluded during discovery."""
    sample_tags = {
        "models": [
            {
                "name": "hf.co/sensenova/SenseNova-Loop-9B-GGUF:Q8_0",
                "size": 10716826727,
                "details": {
                    "family": "sensenova_loop",
                    "families": ["sensenova_loop"],
                    "parameter_size": "9.2B",
                    "quantization_level": "Q8_0",
                    "context_length": 524288,
                },
                "capabilities": ["tools", "thinking", "completion", "vision"],
            },
            {
                "name": "qwen3.5-9b:latest",
                "size": 5627044390,
                "details": {
                    "family": "qwen35",
                    "families": ["qwen35"],
                    "parameter_size": "9.0B",
                    "quantization_level": "Q4_K_M",
                    "context_length": 262144,
                },
                "capabilities": ["tools", "thinking", "completion"],
            },
        ]
    }

    class FakeResp:
        status_code = 200

        def raise_for_status(self):
            return None

        def json(self):
            return sample_tags

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, url, **kwargs):
            return FakeResp()

    monkeypatch.setattr("sunday.intelligence.providers.ollama.httpx.AsyncClient", FakeClient)

    prov = OllamaProvider()
    entries = await prov.discover_models()
    names = [e.name for e in entries]
    assert names == ["qwen3.5-9b:latest"]
    assert all("SenseNova-Loop" not in n for n in names)


@pytest.mark.asyncio
async def test_ollama_discover_models_skips_unsupported_ternary_bonsai(monkeypatch: pytest.MonkeyPatch):
    """Ollama models for Ternary-Bonsai (PQ2_0 unsupported by Ollama GGUF) are excluded during discovery."""
    sample_tags = {
        "models": [
            {
                "name": "hf.co/prism-ml/Ternary-Bonsai-2.5-27B-GGUF:Q2_0",
                "size": 7882612627,
                "details": {
                    "family": "qwen35",
                    "families": ["qwen35"],
                    "parameter_size": "26.9B",
                    "quantization_level": "unknown",
                },
                "capabilities": ["completion", "vision"],
            },
            {
                "name": "qwen3.5-9b:latest",
                "size": 5627044390,
                "details": {
                    "family": "qwen35",
                    "families": ["qwen35"],
                    "parameter_size": "9.0B",
                    "quantization_level": "Q4_K_M",
                    "context_length": 262144,
                },
                "capabilities": ["tools", "thinking", "completion"],
            },
        ]
    }

    class FakeResp:
        status_code = 200

        def raise_for_status(self):
            return None

        def json(self):
            return sample_tags

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, url, **kwargs):
            return FakeResp()

    monkeypatch.setattr("sunday.intelligence.providers.ollama.httpx.AsyncClient", FakeClient)

    prov = OllamaProvider()
    entries = await prov.discover_models()
    names = [e.name for e in entries]
    assert names == ["qwen3.5-9b:latest"]


@pytest.mark.asyncio
async def test_bonsai_local_provider_discovery_health_and_thinking_toggle(monkeypatch: pytest.MonkeyPatch):
    """BonsaiLocalProvider discovers bonsai-2.5-27b, validates health with blob or alias ID, and forwards enable_thinking=False."""
    captured_payloads = []

    class FakeResp:
        def __init__(self, payload: dict):
            self.status_code = 200
            self.text = json.dumps(payload)
            self._payload = payload

        def raise_for_status(self):
            return None

        def json(self):
            return self._payload

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, url, **kwargs):
            return FakeResp(
                {
                    "object": "list",
                    "data": [
                        {
                            "id": r"C:\Users\Farhan\.ollama\models\blobs\sha256-103a11c94324029d8bae3f8152f30bba414730064cfb77438f8589db72e1aa85",
                            "meta": {"n_ctx": 4096},
                        }
                    ],
                }
            )

        async def post(self, url, json=None, **kwargs):
            captured_payloads.append(json)
            return FakeResp(
                {
                    "choices": [{"index": 0, "message": {"role": "assistant", "content": "OK"}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 1, "total_tokens": 11},
                }
            )

    monkeypatch.setattr("sunday.intelligence.providers.openai_compatible.httpx.AsyncClient", FakeClient)

    prov = BonsaiLocalProvider()
    entries = await prov.discover_models()
    assert len(entries) == 1
    assert entries[0].id == "bonsai_local:bonsai-2.5-27b"
    assert entries[0].context_window == 4096
    assert entries[0].metadata.get("reasoning") is True

    h = await prov.health(model="bonsai-2.5-27b")
    assert h.healthy is True

    res = await prov.generate(prompt="Reply OK", model="bonsai-2.5-27b", enable_thinking=False)
    assert res.text == "OK"
    assert captured_payloads[0]["chat_template_kwargs"] == {"enable_thinking": False}
    assert "bonsai-2.5-27b" in api_module._CONVERSATION_MODELS


def test_router_prefers_qwen_for_general_and_excludes_unhealthy_models(monkeypatch: pytest.MonkeyPatch, tmp_path):
    """ModelRouter picks qwen3.5-9b:latest for 'sup' even with alphabetically earlier Ollama models."""
    monkeypatch.setenv("SUNDAY_CREDENTIALS_FILE", str(tmp_path / "creds.enc"))
    monkeypatch.setenv("SUNDAY_SECURITY_STATE_FILE", str(tmp_path / "sec.json"))
    reset_settings()

    gw = ModelGateway()
    gw.register_model(
        ModelEntry(
            id="ollama:aaa-generic:latest",
            name="aaa-generic:latest",
            provider="ollama",
            capabilities=[ModelCapability.TEXT_GENERATION, ModelCapability.STREAMING],
            is_local=True,
            health=ModelHealth.HEALTHY,
            health_status=HealthStatus.AVAILABLE,
        )
    )
    gw.register_model(
        ModelEntry(
            id="ollama:qwen3.5-9b:latest",
            name="qwen3.5-9b:latest",
            provider="ollama",
            capabilities=[ModelCapability.TEXT_GENERATION, ModelCapability.STREAMING],
            is_local=True,
            health=ModelHealth.HEALTHY,
            health_status=HealthStatus.AVAILABLE,
        )
    )

    decision = gw.route(prompt="sup", hints={"stream": True}, operating_mode="local", offline_lock="unlocked")
    assert decision.selected_model == "qwen3.5-9b:latest"

    # Marking qwen unhealthy filters it out cleanly in favor of the remaining healthy candidate
    qwen_entry = gw.catalog.get("ollama:qwen3.5-9b:latest")
    assert qwen_entry is not None
    qwen_entry.health = ModelHealth.UNHEALTHY
    qwen_entry.health_status = HealthStatus.UNAVAILABLE
    fallback_decision = gw.route(prompt="sup", hints={"stream": True}, operating_mode="local", offline_lock="unlocked")
    assert fallback_decision.selected_model == "aaa-generic:latest"
    reset_settings()


@pytest.mark.asyncio
async def test_gateway_stream_sanitizes_ollama_kwargs_and_falls_back_on_arch_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path
):
    """Auto-routed gateway.stream falls back to healthy local SenseNova and marks unloadable model unhealthy."""
    monkeypatch.setenv("SUNDAY_CREDENTIALS_FILE", str(tmp_path / "creds.enc"))
    monkeypatch.setenv("SUNDAY_SECURITY_STATE_FILE", str(tmp_path / "sec.json"))
    reset_settings()

    gw = ModelGateway()
    gw.register_model(
        ModelEntry(
            id="ollama:qwen3.5-9b:latest",
            name="qwen3.5-9b:latest",
            provider="ollama",
            capabilities=[ModelCapability.TEXT_GENERATION, ModelCapability.STREAMING],
            is_local=True,
            health=ModelHealth.HEALTHY,
            health_status=HealthStatus.AVAILABLE,
        )
    )
    gw.register_model(
        ModelEntry(
            id="sensenova:SenseNova-Loop-9B",
            name="SenseNova-Loop-9B",
            provider="sensenova",
            capabilities=[ModelCapability.TEXT_GENERATION, ModelCapability.STREAMING],
            is_local=True,
            health=ModelHealth.HEALTHY,
            health_status=HealthStatus.AVAILABLE,
        )
    )

    async def failing_ollama_stream(self, prompt, model, temperature=0.7, max_tokens=None, **kwargs):
        raise ProviderError("Ollama HTTP 500: unknown model architecture: 'sensenova_loop'", "ollama", retryable=False)
        yield  # pragma: no cover

    captured_sn_kwargs = {}

    async def fake_sensenova_stream(self, prompt, model, temperature=0.7, max_tokens=None, **kwargs):
        captured_sn_kwargs.update(kwargs)
        yield StreamChunk(text="Hey there! What's up?", done=True)

    monkeypatch.setattr(OllamaProvider, "stream", failing_ollama_stream)
    monkeypatch.setattr(SenseNovaProvider, "stream", fake_sensenova_stream)

    chunks = []
    async for ch in gw.stream(
        prompt="sup",
        provider="auto",
        operating_mode="local",
        offline_lock="unlocked",
        keep_alive="30m",
        think=False,
    ):
        chunks.append(ch.text)

    assert "".join(chunks) == "Hey there! What's up?"
    assert "keep_alive" not in captured_sn_kwargs
    assert "think" not in captured_sn_kwargs
    bad_entry = gw.catalog.get("ollama:qwen3.5-9b:latest")
    assert bad_entry is not None and bad_entry.health == ModelHealth.UNHEALTHY
    reset_settings()


def test_conversation_stream_sup_falls_back_before_first_token(monkeypatch: pytest.MonkeyPatch, tmp_path):
    """POST /conversation/stream recovers onto another healthy local model if primary fails before first token."""
    monkeypatch.setenv("SUNDAY_CREDENTIALS_FILE", str(tmp_path / "creds.enc"))
    monkeypatch.setenv("SUNDAY_SECURITY_STATE_FILE", str(tmp_path / "sec.json"))
    reset_settings()
    api_module.settings = __import__("sunday.core.config", fromlist=["settings"]).settings
    api_module.settings.operating_mode = "local"
    api_module.settings.offline_lock = "unlocked"

    token_store._tokens.clear()
    tok = token_store.generate_token("conv_fallback_test")
    client = TestClient(api_module.app)
    client.headers.update({"Authorization": f"Bearer {tok}"})

    gw = ModelGateway()
    gw.register_model(
        ModelEntry(
            id="ollama:qwen3.5-9b:latest",
            name="qwen3.5-9b:latest",
            provider="ollama",
            capabilities=[ModelCapability.TEXT_GENERATION, ModelCapability.STREAMING],
            is_local=True,
            health=ModelHealth.HEALTHY,
            health_status=HealthStatus.AVAILABLE,
        )
    )
    gw.register_model(
        ModelEntry(
            id="sensenova:SenseNova-Loop-9B",
            name="SenseNova-Loop-9B",
            provider="sensenova",
            capabilities=[ModelCapability.TEXT_GENERATION, ModelCapability.STREAMING],
            is_local=True,
            health=ModelHealth.HEALTHY,
            health_status=HealthStatus.AVAILABLE,
        )
    )

    async def failing_ollama_stream(self, prompt, model, temperature=0.7, max_tokens=None, **kwargs):
        raise ProviderError("Ollama HTTP 500: unknown model architecture: 'sensenova_loop'", "ollama", retryable=False)
        yield  # pragma: no cover

    async def ok_sensenova_stream(self, prompt, model, temperature=0.7, max_tokens=None, **kwargs):
        yield StreamChunk(text="Hey! Everything is running.", done=True)

    monkeypatch.setattr(OllamaProvider, "stream", failing_ollama_stream)
    monkeypatch.setattr(SenseNovaProvider, "stream", ok_sensenova_stream)
    monkeypatch.setattr(api_module, "get_model_gateway", lambda: gw)
    monkeypatch.setattr(api_module, "get_memory_bridge", lambda: None)

    resp = client.post("/conversation/stream", json={"message": "sup", "model": "auto"})
    assert resp.status_code == 200
    assert '"type": "error"' not in resp.text
    assert '"text": "Hey! Everything is running."' in resp.text
    assert '"SenseNova-Loop-9B"' in resp.text
    reset_settings()


@pytest.mark.asyncio
async def test_pairing_redeem_rebinds_verified_local_worker_and_health_monitor_handles_sqlite_hex(
    monkeypatch: pytest.MonkeyPatch, tmp_path
):
    """Redeeming a pairing code rebinds only verified Sunday-Local-Worker and SystemHealthMonitor matches SQLite hex IDs."""
    db_file = tmp_path / "rebind_test.db"
    db_url = f"sqlite+aiosqlite:///{db_file}"
    monkeypatch.setenv("SUNDAY_DATABASE_URL", db_url)
    reset_settings()
    api_module.settings = __import__("sunday.core.config", fromlist=["settings"]).settings

    engine = create_async_engine(db_url, echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(db_conn.Base.metadata.create_all)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(db_conn, "get_session_factory", lambda: factory)

    await token_store.init_db(force=True)
    _pairing_rate_limiter.clear()
    auth_rate_limiter.clear()

    local_secret = "verified-local-os-secret-xyz"
    other_secret = "another-tenant-secret-abc"
    monkeypatch.setattr(api_module, "_read_local_os_worker_credential", lambda: local_secret)

    old_acc = uuid4()
    third_acc = uuid4()
    local_dev_id = uuid4()
    revoked_dev_id = uuid4()
    other_dev_id = uuid4()

    try:
        async with factory() as session, session.begin():
            session.add(
                Device(
                    id=local_dev_id.hex,  # SQLite-style hyphenless 32-char hex
                    account_id=str(old_acc),
                    name="Sunday-Local-Worker",
                    credential_hash=hashlib.sha256(local_secret.encode()).hexdigest(),
                    credential_epoch=1,
                    revoked=False,
                    last_seen_at=None,
                )
            )
            session.add(
                Device(
                    id=revoked_dev_id.hex,
                    account_id=str(old_acc),
                    name="Sunday-Local-Worker",
                    credential_hash=hashlib.sha256(local_secret.encode()).hexdigest(),
                    credential_epoch=1,
                    revoked=True,
                )
            )
            session.add(
                Device(
                    id=other_dev_id.hex,
                    account_id=str(third_acc),
                    name="Remote-Tenant-Worker",
                    credential_hash=hashlib.sha256(other_secret.encode()).hexdigest(),
                    credential_epoch=1,
                    revoked=False,
                )
            )
            for cap_id in (
                "files.list_directory",
                "browser.open_url",
                "desktop.list_windows",
                "vision.capture_region",
            ):
                session.add(
                    DeviceCapability(
                        id=str(uuid4()),
                        device_id=local_dev_id.hex,
                        capability_id=cap_id,
                        healthy=True,
                    )
                )

        # Simulate active WebSocket connection stored with canonical hyphenated UUID key
        api_module._device_connections[local_dev_id] = AsyncMock()

        monkeypatch.setenv("SUNDAY_DESKTOP_IPC_SECRET", "test-ipc-secret-resilience")
        client = TestClient(api_module.app)
        gen = client.post(
            "/auth/generate-pairing-code",
            headers={
                "host": "127.0.0.1:8000",
                "origin": "http://127.0.0.1:5173",
                "X-Sunday-Provisioning-Secret": "test-ipc-secret-resilience",
            },
        )
        assert gen.status_code == 200
        code = gen.json()["pairing_code"]

        red = client.post(
            "/auth/redeem-pairing-code",
            json={"pairing_code": code, "device_name": "Fresh Tab", "device_id": str(uuid4())},
            headers={"host": "127.0.0.1:8000", "origin": "http://127.0.0.1:5173"},
        )
        assert red.status_code == 200
        new_token = red.json()["token"]

        new_acc = await api_module._account_id_for_plaintext_token(new_token)
        assert new_acc is not None and str(new_acc) != str(old_acc)

        # Verified active Sunday-Local-Worker rebound; revoked & remote tenant workers untouched
        async with factory() as session:
            loc = await session.get(Device, local_dev_id.hex)
            rev = await session.get(Device, revoked_dev_id.hex)
            rem = await session.get(Device, other_dev_id.hex)
            assert loc is not None and loc.account_id == str(new_acc)
            assert rev is not None and rev.account_id == str(old_acc) and rev.revoked is True
            assert rem is not None and rem.account_id == str(third_acc)

        # Health monitor checks online_ws_ids even with hyphenless SQLite Device.id and last_seen_at=None
        hm = SystemHealthMonitor(cache_ttl_seconds=0.0)
        reg = CapabilityRegistry()
        reg.discover_builtin_capabilities()
        dev_repo = SqlDeviceRepository(factory)
        deps = await hm.check_all(
            force=True,
            session_factory=factory,
            device_repo=dev_repo,
            account_id=new_acc,
            capability_registry=reg,
        )
        for dep_key in ("pc_worker", "file_operations", "browser_runtime", "windows_uia", "vision_runtime"):
            assert deps[dep_key]["healthy"] is True, f"{dep_key} should be healthy: {deps[dep_key]}"
        for cap in reg.list_all():
            if "pc_worker" in cap.dependencies:
                assert cap.status == CapabilityStatus.OPERATIONAL, f"{cap.id} was {cap.status}"
    finally:
        api_module._device_connections.pop(local_dev_id, None)
        db_conn.reset_engine()
        await engine.dispose()
        reset_settings()


@pytest.mark.asyncio
async def test_pairing_helper_json_mode(monkeypatch: pytest.MonkeyPatch, tmp_path, capsys):
    """pairing_helper.ensure_paired(as_json=True) emits structured JSON with device_id and credential_epoch."""
    from sunday.devices import pairing_helper

    db_file = tmp_path / "helper_test.db"
    db_url = f"sqlite+aiosqlite:///{db_file}"
    monkeypatch.setenv("SUNDAY_DATABASE_URL", db_url)
    reset_settings()

    engine = create_async_engine(db_url, echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(db_conn.Base.metadata.create_all)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(pairing_helper, "get_session_factory", lambda: factory)
    monkeypatch.setattr(pairing_helper, "store_device_credential", lambda c: None)
    monkeypatch.setattr(pairing_helper, "get_device_credential", lambda: "")

    try:
        await token_store.init_db(force=True)
        await pairing_helper.ensure_paired(as_json=True)
        captured = capsys.readouterr().out.strip()
        payload = json.loads(captured)
        assert payload["device_id"]
        assert payload["credential_epoch"] == 1
        assert payload["account_id"]
    finally:
        db_conn.reset_engine()
        await engine.dispose()
        reset_settings()
