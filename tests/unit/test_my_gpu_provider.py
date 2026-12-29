"""Tests for the My GPU (`my_gpu`) online provider, Modal-compatible endpoints, and security/privacy gates."""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Optional

import httpx
import pytest
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.testclient import TestClient

from sunday.api import runtime
from sunday.api.app import app
from sunday.core.security import TokenRecord, verify_token
from sunday.intelligence.credentials import CredentialResolver, EncryptedCredentialStore
from sunday.intelligence.model_gateway import ModelGateway
from sunday.intelligence.modes import LOCAL_PROVIDERS, OfflineLock, OperatingMode
from sunday.intelligence.providers.openai_compatible import MyGpuProvider, validate_my_gpu_url
from sunday.intelligence.router import OfflineLockBlockedError, PrivacyPolicyViolationError

MODEL_ID = "brutal-ai/qwen3.8-27b-abliterated:q4km"
FAKE_URL = "https://fake-gpu.modal.run"
FAKE_KEY = "mgpu-super-secret-bearer-token-987654321"


class FakeMyGpuServer:
    """In-process OpenAI-compatible fake Modal server wired via httpx.ASGITransport."""

    def __init__(self, expected_key: str = FAKE_KEY, model_id: str = MODEL_ID) -> None:
        self.expected_key = expected_key
        self.model_id = model_id
        self.request_count = 0
        self.paths_hit: List[str] = []
        self.app = FastAPI()
        self._register_routes()

    def _check_auth(self, authorization: Optional[str]) -> None:
        if not authorization or not authorization.startswith("Bearer "):
            raise HTTPException(status_code=401, detail="Missing Bearer token")
        token = authorization[7:].strip()
        if token != self.expected_key:
            raise HTTPException(status_code=401, detail="Invalid API key")

    def _register_routes(self) -> None:
        @self.app.get("/v1/models")
        async def list_models(request: Request, authorization: Optional[str] = Header(default=None)):
            if (request.url.hostname or "").lower() == "fake-gpu.modal.run":
                self.request_count += 1
                self.paths_hit.append("/v1/models")
            self._check_auth(authorization)
            return {"object": "list", "data": [{"id": self.model_id, "object": "model"}]}

        @self.app.post("/v1/chat/completions")
        async def chat_completions(request: Request, authorization: Optional[str] = Header(default=None)):
            if (request.url.hostname or "").lower() == "fake-gpu.modal.run":
                self.request_count += 1
                self.paths_hit.append("/v1/chat/completions")
            self._check_auth(authorization)
            body = await request.json()
            if body.get("stream"):
                async def _sse():
                    for tok in ("Hello ", "from ", "My GPU!"):
                        chunk = {
                            "id": "chatcmpl-test",
                            "object": "chat.completion.chunk",
                            "choices": [{"index": 0, "delta": {"content": tok}, "finish_reason": None}],
                        }
                        yield f"data: {json.dumps(chunk)}\n\n".encode("utf-8")
                    done_chunk = {
                        "id": "chatcmpl-test",
                        "object": "chat.completion.chunk",
                        "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                    }
                    yield f"data: {json.dumps(done_chunk)}\n\n".encode("utf-8")
                    yield b"data: [DONE]\n\n"

                return StreamingResponse(_sse(), media_type="text/event-stream")

            return JSONResponse(
                {
                    "id": "chatcmpl-test",
                    "object": "chat.completion",
                    "model": body.get("model", self.model_id),
                    "choices": [
                        {
                            "index": 0,
                            "message": {"role": "assistant", "content": "Response from fake My GPU"},
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {"prompt_tokens": 5, "completion_tokens": 4, "total_tokens": 9},
                }
            )


@pytest.fixture()
def fake_gpu_env(monkeypatch, tmp_path):
    """Provide an isolated encrypted credential store, ModelGateway, and fake Modal server."""
    cred_file = tmp_path / "provider_credentials.enc"
    sec_file = tmp_path / "sunday_security_state.json"
    monkeypatch.setenv("SUNDAY_CREDENTIALS_FILE", str(cred_file))
    monkeypatch.setenv("SUNDAY_SECURITY_STATE_FILE", str(sec_file))
    monkeypatch.setenv("SUNDAY_VAULT_KEY", "unit-test-vault-master-key-1234567890")
    EncryptedCredentialStore._payload_cache = None

    server = FakeMyGpuServer()
    transport = httpx.ASGITransport(app=server.app)
    orig_async_client = httpx.AsyncClient

    def _patched_async_client(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        kwargs.setdefault("transport", transport)
        return orig_async_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", _patched_async_client)

    from sunday.core.config import settings
    from sunday.core.network_policy import network_policy

    orig_mode = settings.operating_mode
    orig_lock = settings.offline_lock
    settings.operating_mode = "online"
    settings.offline_lock = "unlocked"
    network_policy.state_store.save(OfflineLock.UNLOCKED, reason="test setup", enforcement_level="app_level")

    gw = ModelGateway()
    monkeypatch.setattr(runtime, "_model_gateway", gw)
    app.dependency_overrides[verify_token] = lambda: TokenRecord(
        token_hash="test-hash",
        name="test-user",
        scope="admin",
    )

    yield server, gw, cred_file

    app.dependency_overrides.clear()
    settings.operating_mode = orig_mode
    settings.offline_lock = orig_lock
    EncryptedCredentialStore._payload_cache = None


def test_my_gpu_registration_and_url_validation(fake_gpu_env):
    _, gw, _ = fake_gpu_env
    prov = gw.registry.get("my_gpu")
    assert prov is not None
    assert isinstance(prov, MyGpuProvider)
    assert prov.display_name == "My GPU"
    assert prov.is_local is False
    assert "my_gpu" not in LOCAL_PROVIDERS

    assert prov.timeout >= 180.0
    assert prov._client_timeout().connect >= 30.0

    assert validate_my_gpu_url("https://user--sunday-my-gpu.modal.run/") == "https://user--sunday-my-gpu.modal.run/v1"
    assert validate_my_gpu_url("https://user--sunday-my-gpu.modal.run/v1") == "https://user--sunday-my-gpu.modal.run/v1"

    for bad in ("", "http://insecure.modal.run", "ftp://modal.run", "https://user:pass@modal.run", "not a url"):
        with pytest.raises(ValueError):
            validate_my_gpu_url(bad)


@pytest.mark.asyncio
async def test_my_gpu_connect_encrypt_no_log_and_passive_health(fake_gpu_env, caplog):
    server, gw, cred_file = fake_gpu_env
    client = TestClient(app)

    with caplog.at_level(logging.DEBUG):
        # 1. Rejects non-HTTPS URL
        bad_url_resp = client.post(
            "/models/providers/config",
            json={"provider": "my_gpu", "base_url": "http://insecure.modal.run", "api_key": FAKE_KEY},
        )
        assert bad_url_resp.status_code == 400

        # 2. Rejects wrong API key with 401
        bad_key_resp = client.post(
            "/models/providers/config",
            json={"provider": "my_gpu", "base_url": FAKE_URL, "api_key": "wrong-key-value"},
        )
        assert bad_key_resp.status_code == 401

        # 3. Valid HTTPS URL + key succeeds and discovers model
        ok_resp = client.post(
            "/models/providers/config",
            json={"provider": "my_gpu", "base_url": FAKE_URL, "api_key": FAKE_KEY, "activate_online": True},
        )
        assert ok_resp.status_code == 200
        body = ok_resp.json()
        mg_info = next(p for p in body["providers"] if p["id"] == "my_gpu")
        assert mg_info["name"] == "My GPU"
        assert mg_info["configured"] is True
        assert mg_info["healthy"] is True
        assert MODEL_ID in mg_info["models"]
        assert FAKE_KEY not in json.dumps(body)

        # 4. URL and key are encrypted at rest (neither appears in raw vault bytes)
        raw_vault = cred_file.read_bytes()
        assert FAKE_KEY.encode("utf-8") not in raw_vault
        assert FAKE_URL.encode("utf-8") not in raw_vault

        # 5. Health checks must NEVER wake the GPU
        server.request_count = 0
        rec = await gw.check_health("my_gpu", force_refresh=True, operating_mode="online", offline_lock="unlocked")
        assert rec.healthy is True
        all_recs = await gw.check_all_health(force_refresh=True, operating_mode="online", offline_lock="unlocked")
        assert all_recs["my_gpu"].healthy is True
        health_http = client.get("/models/health?provider=my_gpu&force_refresh=true")
        assert health_http.status_code == 200
        assert health_http.json()["healthy"] is True
        assert server.request_count == 0

        # 6. Non-streaming and streaming generation work against fake server
        res = await gw.generate("Say hi", provider="my_gpu", model=MODEL_ID, operating_mode="online", offline_lock="unlocked")
        assert res.text == "Response from fake My GPU"
        assert res.provider == "my_gpu"

        streamed = []
        async for chunk in gw.stream("Stream hi", provider="my_gpu", model=MODEL_ID, operating_mode="online", offline_lock="unlocked"):
            if chunk.text:
                streamed.append(chunk.text)
        assert "".join(streamed) == "Hello from My GPU!"

        # 7. Primary & Remove endpoints work cleanly
        prim_resp = client.put("/models/providers/config/my_gpu/primary", json={"preferred_model": MODEL_ID, "activate_online": True})
        assert prim_resp.status_code == 200
        assert prim_resp.json()["active_provider"] == "my_gpu"

        del_resp = client.delete("/models/providers/config/my_gpu")
        assert del_resp.status_code == 200
        assert CredentialResolver.has_api_key("my_gpu") is False
        assert CredentialResolver.get_base_url("my_gpu") is None

    # 8. Raw API key never appeared in any log record
    for record in caplog.records:
        assert FAKE_KEY not in record.getMessage()


@pytest.mark.asyncio
async def test_my_gpu_blocked_in_local_mode_offline_lock_and_privacy_filter(fake_gpu_env):
    server, gw, _ = fake_gpu_env
    CredentialResolver.set_api_key("my_gpu", FAKE_KEY)
    CredentialResolver.set_base_url("my_gpu", f"{FAKE_URL}/v1")
    gw.sync_my_gpu_models(selected_model=MODEL_ID)
    server.request_count = 0

    # 1. Blocked in LOCAL mode
    with pytest.raises(PrivacyPolicyViolationError):
        await gw.generate("Hello", provider="my_gpu", model=MODEL_ID, operating_mode="local", offline_lock="unlocked")
    assert server.request_count == 0

    # 2. Blocked under OfflineLock.LOCKED
    with pytest.raises(OfflineLockBlockedError):
        await gw.generate("Hello", provider="my_gpu", model=MODEL_ID, operating_mode="online", offline_lock="locked")
    assert server.request_count == 0

    # 3. Cloud privacy filtering blocks SENSITIVE/PRIVATE prompts
    gw.preferences.allow_cloud_for_sensitive = False
    with pytest.raises(PrivacyPolicyViolationError):
        await gw.generate(
            "My SSN is 123-45-6789",
            provider="my_gpu",
            model=MODEL_ID,
            operating_mode="online",
            offline_lock="unlocked",
            hints={"privacy_level": "sensitive"},
        )
    assert server.request_count == 0


def test_my_gpu_conversation_stream_emits_starting_gpu_status(fake_gpu_env):
    _, gw, _ = fake_gpu_env
    client = TestClient(app)

    connect_resp = client.post(
        "/models/providers/config",
        json={"provider": "my_gpu", "base_url": FAKE_URL, "api_key": FAKE_KEY, "activate_online": True},
    )
    assert connect_resp.status_code == 200

    with client.stream(
        "POST",
        "/conversation/stream",
        json={"message": "Hello there", "provider": "my_gpu", "model": MODEL_ID},
    ) as resp:
        assert resp.status_code == 200
        frames = []
        for line in resp.iter_lines():
            if line.startswith("data: "):
                frames.append(json.loads(line[6:]))

    status_frames = [f for f in frames if f.get("type") == "status"]
    assert any(f.get("provider") == "my_gpu" and f.get("text") == "Starting GPU\u2026" for f in status_frames)
    deltas = "".join(f.get("text", "") for f in frames if f.get("type") == "delta")
    assert "Hello from My GPU!" in deltas
