"""Conversation SSE is a thin authenticated ModelGateway surface, not task intake."""

import importlib
import sys

import pytest
from fastapi.testclient import TestClient

from sunday.api.app import app
from sunday.core.security import token_store
from sunday.intelligence.types import StreamChunk

api_module = importlib.import_module("sunday.api.app")


@pytest.fixture
def auth_client():
    token_store._tokens.clear()
    token = token_store.generate_token("conversation_test")
    client = TestClient(app)
    client.headers.update({"Authorization": f"Bearer {token}"})
    return client


class StreamingGateway:
    def __init__(self):
        self.calls = []

    async def stream(self, **kwargs):
        self.calls.append(kwargs)
        yield StreamChunk(text="Hello", done=False)
        yield StreamChunk(text=" world.", done=True)


def test_conversation_stream_uses_gateway_and_preserves_bounded_history(auth_client, monkeypatch):
    gateway = StreamingGateway()
    monkeypatch.setattr(api_module, "get_model_gateway", lambda: gateway)
    response = auth_client.post("/conversation/stream", json={
        "message": "How are you?", "model": "qwen3.5-9b:latest",
        "history": [{"role": "user", "content": "Earlier question"}, {"role": "assistant", "content": "Earlier answer"}],
    })
    assert response.status_code == 200
    assert '"text": "Hello"' in response.text
    assert '"type": "done"' in response.text
    call = gateway.calls[0]
    assert call["provider"] == "ollama"
    assert call["model"] == "qwen3.5-9b:latest"
    assert call["think"] is False
    assert "Earlier question" in call["prompt"]
    assert "How are you?" in call["prompt"]


def test_conversation_stream_rejects_unregistered_models(auth_client):
    response = auth_client.post("/conversation/stream", json={"message": "hello", "model": "cloud-provider"})
    assert response.status_code == 400
    assert response.json()["error"] == "unsupported_conversation_model"


def test_conversation_stream_requires_bearer_authentication():
    token_store._tokens.clear()
    response = TestClient(app).post("/conversation/stream", json={"message": "hello"})
    assert response.status_code == 401


def test_conversation_history_is_request_scoped(auth_client, monkeypatch):
    """The server must not retain one caller's submitted turns for another call."""
    gateway = StreamingGateway()
    monkeypatch.setattr(api_module, "get_model_gateway", lambda: gateway)

    first = auth_client.post("/conversation/stream", json={
        "message": "first live message",
        "history": [{"role": "user", "content": "only-first-history"}],
    })
    second = auth_client.post("/conversation/stream", json={
        "message": "second live message",
        "history": [{"role": "assistant", "content": "only-second-history"}],
    })

    assert first.status_code == second.status_code == 200
    assert len(gateway.calls) == 2
    assert "only-first-history" in gateway.calls[0]["prompt"]
    assert "only-second-history" not in gateway.calls[0]["prompt"]
    assert "only-second-history" in gateway.calls[1]["prompt"]
    assert "only-first-history" not in gateway.calls[1]["prompt"]


def test_conversation_auto_routes_image_to_vision_model_within_local_mode(auth_client, monkeypatch, tmp_path):
    """Attached/pasted image auto-routes to a local vision model when operating_mode is LOCAL."""
    from sunday.core.config import reset_settings, settings
    from sunday.intelligence.model_catalog import HealthStatus, ModelCapability, ModelEntry, ModelHealth
    from sunday.intelligence.model_gateway import ModelGateway
    from sunday.intelligence.providers.ollama import OllamaProvider

    monkeypatch.setenv("SUNDAY_CREDENTIALS_FILE", str(tmp_path / "creds.enc"))
    monkeypatch.setenv("SUNDAY_SECURITY_STATE_FILE", str(tmp_path / "sec.json"))
    reset_settings()
    settings.operating_mode = "local"
    settings.offline_lock = "unlocked"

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
            metadata={"reasoning": True},
        )
    )
    gw.register_model(
        ModelEntry(
            id="ollama:hf.co/bartowski/UI-TARS-2B-SFT-GGUF:Q4_K_M",
            name="hf.co/bartowski/UI-TARS-2B-SFT-GGUF:Q4_K_M",
            provider="ollama",
            capabilities=[ModelCapability.TEXT_GENERATION, ModelCapability.STREAMING, ModelCapability.VISION],
            is_local=True,
            health=ModelHealth.HEALTHY,
            health_status=HealthStatus.AVAILABLE,
        )
    )

    stream_calls = []

    async def fake_ollama_stream(self, prompt, model, temperature=0.7, max_tokens=None, **kwargs):
        stream_calls.append({"prompt": prompt, "model": model, "images": kwargs.get("images")})
        yield StreamChunk(text="Screenshot shows a terminal window.", done=True)

    monkeypatch.setattr(OllamaProvider, "stream", fake_ollama_stream)
    monkeypatch.setattr(api_module, "get_model_gateway", lambda: gw)

    resp = auth_client.post(
        "/conversation/stream",
        json={
            "message": "What is in this screenshot?",
            "model": "auto",
            "attachments": [
                {
                    "name": "clipboard-image.png",
                    "mime_type": "image/png",
                    "kind": "image",
                    "data_base64": "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=",
                }
            ],
        },
    )
    assert resp.status_code == 200
    assert '"type": "route"' in resp.text
    assert "UI-TARS-2B-SFT-GGUF" in resp.text
    assert len(stream_calls) == 1
    assert stream_calls[0]["model"] == "hf.co/bartowski/UI-TARS-2B-SFT-GGUF:Q4_K_M"
    assert stream_calls[0]["images"] == ["iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="]

    reset_settings()


def test_conversation_manual_non_vision_model_auto_switches_to_vision_within_online_mode(auth_client, monkeypatch, tmp_path):
    """When ONLINE mode is active and a non-vision model is selected, image attachment auto-routes to online vision."""
    from sunday.core import config as config_module
    from sunday.intelligence.credentials import CredentialResolver
    from sunday.intelligence.model_catalog import HealthStatus, ModelCapability, ModelEntry, ModelHealth
    from sunday.intelligence.model_gateway import ModelGateway
    from sunday.intelligence.providers.openai_compatible import GrokProvider

    monkeypatch.setenv("SUNDAY_CREDENTIALS_FILE", str(tmp_path / "creds.enc"))
    monkeypatch.setenv("SUNDAY_SECURITY_STATE_FILE", str(tmp_path / "sec.json"))
    config_module.reset_settings()
    CredentialResolver.set_api_key("grok", "xai-test-vision-key-12345678")
    config_module.settings.operating_mode = "online"
    config_module.settings.offline_lock = "unlocked"

    gw = ModelGateway()
    gw.register_model(
        ModelEntry(
            id="ollama:hf.co/bartowski/UI-TARS-2B-SFT-GGUF:Q4_K_M",
            name="hf.co/bartowski/UI-TARS-2B-SFT-GGUF:Q4_K_M",
            provider="ollama",
            capabilities=[ModelCapability.TEXT_GENERATION, ModelCapability.STREAMING, ModelCapability.VISION],
            is_local=True,
            health=ModelHealth.HEALTHY,
            health_status=HealthStatus.AVAILABLE,
        )
    )

    grok_calls = []

    async def fake_grok_stream(self, prompt, model, temperature=0.7, max_tokens=None, **kwargs):
        from sunday.intelligence.providers.openai_compatible import _build_user_content
        grok_calls.append({"model": model, "content": _build_user_content(prompt, kwargs.get("images"))})
        yield StreamChunk(text="Analyzed online image.", done=True)

    monkeypatch.setattr(GrokProvider, "stream", fake_grok_stream)
    monkeypatch.setattr(api_module, "get_model_gateway", lambda: gw)

    resp = auth_client.post(
        "/conversation/stream",
        json={
            "message": "Inspect this diagram",
            "model": "grok-3-mini",
            "provider": "grok",
            "attachments": [
                {
                    "name": "arch.png",
                    "mime_type": "image/png",
                    "kind": "image",
                    "data_base64": "AAAA",
                }
            ],
        },
    )
    assert resp.status_code == 200
    assert "grok-2-vision-1212" in resp.text or "grok-2-latest" in resp.text
    assert len(grok_calls) == 1
    assert grok_calls[0]["model"] in {"grok-2-vision-1212", "grok-2-latest"}
    assert isinstance(grok_calls[0]["content"], list)
    assert grok_calls[0]["content"][1]["type"] == "image_url"

    config_module.reset_settings()


def test_conversation_file_attachment_and_reasoning_route(auth_client, monkeypatch, tmp_path):
    """Attached files are injected into prompt and reasoning hint selects a reasoning-capable model locally."""
    from sunday.core.config import reset_settings, settings
    from sunday.intelligence.model_catalog import HealthStatus, ModelCapability, ModelEntry, ModelHealth
    from sunday.intelligence.model_gateway import ModelGateway
    from sunday.intelligence.providers.ollama import OllamaProvider

    monkeypatch.setenv("SUNDAY_CREDENTIALS_FILE", str(tmp_path / "creds.enc"))
    monkeypatch.setenv("SUNDAY_SECURITY_STATE_FILE", str(tmp_path / "sec.json"))
    reset_settings()
    settings.operating_mode = "local"
    settings.offline_lock = "locked"

    gw = ModelGateway()
    gw.register_model(
        ModelEntry(
            id="ollama:devstral-small-2:latest",
            name="devstral-small-2:latest",
            provider="ollama",
            capabilities=[ModelCapability.TEXT_GENERATION, ModelCapability.STREAMING, ModelCapability.CODE],
            is_local=True,
            health=ModelHealth.HEALTHY,
            health_status=HealthStatus.AVAILABLE,
            metadata={"reasoning": False},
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
            metadata={"reasoning": True},
        )
    )

    calls = []

    async def fake_stream(self, prompt, model, temperature=0.7, max_tokens=None, **kwargs):
        calls.append({"prompt": prompt, "model": model})
        yield StreamChunk(text="Proof verified.", done=True)

    monkeypatch.setattr(OllamaProvider, "stream", fake_stream)
    monkeypatch.setattr(api_module, "get_model_gateway", lambda: gw)

    resp = auth_client.post(
        "/conversation/stream",
        json={
            "message": "Prove this lemma step by step",
            "model": "auto",
            "task_hint": "reasoning",
            "attachments": [
                {
                    "name": "proof.txt",
                    "mime_type": "text/plain",
                    "kind": "file",
                    "text_content": "Let n be a prime integer > 2.",
                }
            ],
        },
    )
    assert resp.status_code == 200
    assert len(calls) == 1
    assert calls[0]["model"] == "qwen3.5-9b:latest"
    assert "[Attached File: proof.txt (text/plain)]" in calls[0]["prompt"]
    assert "Let n be a prime integer > 2." in calls[0]["prompt"]

    reset_settings()


@pytest.mark.skipif(sys.platform != "win32", reason="Requires Windows WinRT OCR")
def test_conversation_ocr_hands_off_extracted_image_text_to_qwen(auth_client, monkeypatch, tmp_path):
    """When an attached image contains readable text in LOCAL mode, OCR extracts it and sends it to qwen to answer."""
    import base64
    import io
    from PIL import Image, ImageDraw
    from sunday.core.config import reset_settings, settings
    from sunday.intelligence.model_catalog import HealthStatus, ModelCapability, ModelEntry, ModelHealth
    from sunday.intelligence.model_gateway import ModelGateway
    from sunday.intelligence.providers.ollama import OllamaProvider

    monkeypatch.setenv("SUNDAY_CREDENTIALS_FILE", str(tmp_path / "creds.enc"))
    monkeypatch.setenv("SUNDAY_SECURITY_STATE_FILE", str(tmp_path / "sec.json"))
    monkeypatch.setenv("SUNDAY_DISABLED_MODELS_FILE", str(tmp_path / "disabled_models.json"))
    reset_settings()
    settings.operating_mode = "local"
    settings.offline_lock = "unlocked"

    # Generate an image with crisp question text
    img = Image.new("RGB", (480, 120), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    draw.text((20, 45), "Question 1: What is 12 + 30?", fill=(0, 0, 0))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    img_b64 = base64.b64encode(buf.getvalue()).decode("ascii")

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
            metadata={"reasoning": True},
        )
    )
    gw.register_model(
        ModelEntry(
            id="ollama:hf.co/bartowski/UI-TARS-2B-SFT-GGUF:Q4_K_M",
            name="hf.co/bartowski/UI-TARS-2B-SFT-GGUF:Q4_K_M",
            provider="ollama",
            capabilities=[ModelCapability.TEXT_GENERATION, ModelCapability.STREAMING, ModelCapability.VISION],
            is_local=True,
            health=ModelHealth.HEALTHY,
            health_status=HealthStatus.AVAILABLE,
        )
    )

    stream_calls = []

    async def fake_stream(self, prompt, model, temperature=0.7, max_tokens=None, **kwargs):
        stream_calls.append({"prompt": prompt, "model": model, "images": kwargs.get("images")})
        yield StreamChunk(text="42", done=True)

    monkeypatch.setattr(OllamaProvider, "stream", fake_stream)
    monkeypatch.setattr(api_module, "get_model_gateway", lambda: gw)

    resp = auth_client.post(
        "/conversation/stream",
        json={
            "message": "",
            "model": "auto",
            "attachments": [
                {
                    "name": "math.png",
                    "mime_type": "image/png",
                    "kind": "image",
                    "data_base64": img_b64,
                }
            ],
        },
    )
    assert resp.status_code == 200
    assert "qwen3.5-9b:latest" in resp.text
    assert '"extracted_image_text"' in resp.text
    assert len(stream_calls) == 1
    assert stream_calls[0]["model"] == "qwen3.5-9b:latest"
    assert stream_calls[0]["images"] is None
    assert "Question 1" in stream_calls[0]["prompt"]
    assert "30" in stream_calls[0]["prompt"]

    reset_settings()


def test_catalog_disable_local_model_excludes_from_routing_and_respects_declared_capabilities(auth_client, monkeypatch, tmp_path):
    """Users can disable a local model via PUT /models/catalog/toggle, and Ollama declared caps govern VISION."""
    from sunday.core.config import reset_settings, settings
    from sunday.intelligence.model_catalog import HealthStatus, ModelCapability, ModelEntry, ModelHealth
    from sunday.intelligence.model_gateway import ModelGateway
    from sunday.intelligence.providers.ollama import OllamaProvider

    # Verify GUI grounding models (ui-tars*) do not claim TEXT_GENERATION and respect declared VISION caps
    caps_no_vision = OllamaProvider.infer_capabilities(
        "ui-tars-1.5-7b:latest",
        declared_caps=["tools", "completion"],
        family="qwen2vl",
    )
    assert ModelCapability.VISION not in caps_no_vision
    assert ModelCapability.TEXT_GENERATION not in caps_no_vision

    caps_with_vision = OllamaProvider.infer_capabilities(
        "hf.co/bartowski/UI-TARS-2B-SFT-GGUF:Q4_K_M",
        declared_caps=["completion", "vision"],
        family="qwen2vl",
    )
    assert ModelCapability.VISION in caps_with_vision
    assert ModelCapability.TEXT_GENERATION not in caps_with_vision

    disabled_file = tmp_path / "disabled_models.json"
    monkeypatch.setenv("SUNDAY_CREDENTIALS_FILE", str(tmp_path / "creds.enc"))
    monkeypatch.setenv("SUNDAY_SECURITY_STATE_FILE", str(tmp_path / "sec.json"))
    monkeypatch.setenv("SUNDAY_DISABLED_MODELS_FILE", str(disabled_file))
    reset_settings()
    settings.operating_mode = "local"
    settings.offline_lock = "unlocked"

    gw = ModelGateway()
    gw.register_model(
        ModelEntry(
            id="ollama:ui-tars-1.5-7b:latest",
            name="ui-tars-1.5-7b:latest",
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
    monkeypatch.setattr(api_module, "get_model_gateway", lambda: gw)

    toggle_resp = auth_client.put(
        "/models/catalog/toggle",
        json={"model_id": "ollama:ui-tars-1.5-7b:latest", "enabled": False},
    )
    assert toggle_resp.status_code == 200
    assert toggle_resp.json()["model"]["enabled"] is False
    assert disabled_file.exists()

    # Router excludes disabled model
    decision = gw.route("Hello", operating_mode="local", offline_lock="unlocked")
    assert decision.selected_model == "qwen3.5-9b:latest"
    assert "disabled in catalog" in decision.rejected_candidates.get("ollama:ui-tars-1.5-7b:latest", "").lower()

    # Manual conversation attempt against disabled model returns 400 model_disabled
    conv_resp = auth_client.post(
        "/conversation/stream",
        json={"message": "Hi", "model": "ui-tars-1.5-7b:latest"},
    )
    assert conv_resp.status_code == 400
    assert conv_resp.json()["error"] == "model_disabled"

    # Persistence: a new ModelGateway loads disabled state automatically
    gw2 = ModelGateway()
    gw2.register_model(
        ModelEntry(
            id="ollama:ui-tars-1.5-7b:latest",
            name="ui-tars-1.5-7b:latest",
            provider="ollama",
            capabilities=[ModelCapability.TEXT_GENERATION],
            is_local=True,
        )
    )
    assert gw2.catalog.get("ollama:ui-tars-1.5-7b:latest").enabled is False

    # Routing diagnostic/text tasks classifies as coding and prefers devstral/qwen over specialized UI-TARS models
    gw3 = ModelGateway()
    devstral_entry = ModelEntry(
        id="ollama:devstral-small-2:latest",
        name="devstral-small-2:latest",
        provider="ollama",
        capabilities=OllamaProvider.infer_capabilities("devstral-small-2:latest", ["completion", "vision", "tools"], "mistral3"),
        metadata=OllamaProvider.infer_metadata("devstral-small-2:latest", ["completion", "vision", "tools"]),
        is_local=True,
        health=ModelHealth.HEALTHY,
        health_status=HealthStatus.AVAILABLE,
        enabled=True,
    )
    gw3.register_model(devstral_entry)
    gw3.register_model(
        ModelEntry(
            id="ollama:hf.co/bartowski/UI-TARS-2B-SFT-GGUF:Q4_K_M",
            name="hf.co/bartowski/UI-TARS-2B-SFT-GGUF:Q4_K_M",
            provider="ollama",
            capabilities=caps_with_vision,
            metadata=OllamaProvider.infer_metadata("hf.co/bartowski/UI-TARS-2B-SFT-GGUF:Q4_K_M", ["completion", "vision"]),
            is_local=True,
            health=ModelHealth.HEALTHY,
            health_status=HealthStatus.AVAILABLE,
        )
    )
    gw3.register_model(
        ModelEntry(
            id="ollama:qwen3.5-9b:latest",
            name="qwen3.5-9b:latest",
            provider="ollama",
            capabilities=OllamaProvider.infer_capabilities("qwen3.5-9b:latest", ["tools", "thinking", "completion"], "qwen35"),
            metadata=OllamaProvider.infer_metadata("qwen3.5-9b:latest", ["tools", "thinking", "completion"]),
            is_local=True,
            health=ModelHealth.HEALTHY,
            health_status=HealthStatus.AVAILABLE,
        )
    )
    enabled_diag_decision = gw3.route("Analyze repository diagnostics and propose a safe patch", operating_mode="local", offline_lock="unlocked")
    assert enabled_diag_decision.task_category == "coding"
    assert enabled_diag_decision.selected_model in {"devstral-small-2:latest", "qwen3.5-9b:latest"}
    assert "UI-TARS-2B-SFT-GGUF" not in enabled_diag_decision.selected_model

    gw3.catalog.set_enabled("ollama:devstral-small-2:latest", False)
    diag_decision = gw3.route("Analyze repository diagnostics and propose a safe patch", operating_mode="local", offline_lock="unlocked")
    assert diag_decision.task_category == "coding"
    assert diag_decision.selected_model == "qwen3.5-9b:latest"
    assert "ollama:hf.co/bartowski/UI-TARS-2B-SFT-GGUF:Q4_K_M" in diag_decision.rejected_candidates

    reset_settings()


def test_autonomy_modes_api_chat_execution_and_team_collaboration(auth_client, monkeypatch, tmp_path):
    """Verify /system/modes autonomy toggling, restricted chat refusal, full_autonomy chat execution, and AUTO Team Mode."""
    import asyncio
    import os
    from uuid import uuid4
    from sunday.core.config import reset_settings, settings
    from sunday.intelligence.model_gateway import GenerationResult
    from sunday.cognition.brain import DefaultCognitiveBrain
    from sunday.cognition.schemas import StepObservation
    from sunday.core.policies import ApprovalDecision, ExecutionPolicy, PolicyDecision

    monkeypatch.setenv("SUNDAY_CREDENTIALS_FILE", str(tmp_path / "creds.enc"))
    monkeypatch.setenv("SUNDAY_SECURITY_STATE_FILE", str(tmp_path / "sec.json"))
    monkeypatch.setenv("SUNDAY_RUNTIME_ROUTING_FILE", str(tmp_path / "runtime_routing.json"))
    monkeypatch.delenv("SUNDAY_AUTONOMY_MODE", raising=False)
    reset_settings()

    # 1. GET /system/modes and PUT /system/modes toggling restricted <-> full_autonomy
    get_res = auth_client.get("/system/modes")
    assert get_res.status_code == 200
    assert get_res.json()["autonomy_mode"] == "restricted"
    assert get_res.json()["available_autonomy_modes"] == ["restricted", "full_autonomy"]

    bad_put = auth_client.put("/system/modes", json={"autonomy_mode": "invalid"})
    assert bad_put.status_code == 400

    put_full = auth_client.put("/system/modes", json={"autonomy_mode": "full_autonomy"})
    assert put_full.status_code == 200
    assert put_full.json()["autonomy_mode"] == "full_autonomy"

    put_rest = auth_client.put("/system/modes", json={"autonomy_mode": "restricted"})
    assert put_rest.status_code == 200
    assert put_rest.json()["autonomy_mode"] == "restricted"

    # 2. Restricted mode: asking Sunday Chat to execute a task explicitly states lack of permission
    chat_refusal = auth_client.post(
        "/conversation/stream",
        json={"message": "List all files in the workspace directory"},
    )
    assert chat_refusal.status_code == 200
    assert "do not have permission" in chat_refusal.text.lower()
    assert "restricted" in chat_refusal.text.lower()

    # 3. Full Autonomy mode: Sunday Chat executes task via Orchestrator and streams outcome
    auth_client.put("/system/modes", json={"autonomy_mode": "full_autonomy"})

    class FakeTaskObj:
        def __init__(self, status="completed", result="Listed workspace cleanly", metadata=None):
            self.id = uuid4()
            self.status = status
            self.result = result
            self.error = None
            self.metadata = metadata or {}

    class FakeOrchestrator:
        def __init__(self):
            self.worker = type("W", (), {"_running": {}})()
            self.tasks = {}

        async def submit(self, task_create):
            t = FakeTaskObj(metadata={"autonomy_mode": task_create.metadata.get("autonomy_mode")})
            self.tasks[t.id] = t
            return t

        async def execute(self, task_id):
            return True

        async def get(self, task_id):
            return self.tasks.get(task_id)

    fake_oc = FakeOrchestrator()
    monkeypatch.setattr(api_module, "get_orchestrator", lambda: fake_oc)

    chat_exec = auth_client.post(
        "/conversation/stream",
        json={"message": "List all files in the workspace directory"},
    )
    assert chat_exec.status_code == 200
    assert "Full Autonomy mode" in chat_exec.text
    assert "Listed workspace cleanly" in chat_exec.text

    # 4. Team Mode (AUTO + Full Autonomy): runs local Ollama scout before final planning call
    class TeamGateway:
        def __init__(self):
            self.calls = []
            self.registry = None

        async def generate(self, prompt, provider="ollama", **kwargs):
            self.calls.append({"provider": provider, "prompt": prompt})
            if len(self.calls) == 1:
                assert provider == "ollama"
                return GenerationResult(
                    text="Local analysis: suspected bug in cycle.py step normalization.",
                    model="qwen3.5-9b:latest",
                    provider="ollama",
                    usage={"total_tokens": 40},
                )
            assert "[Local Model Scout Analysis & Bug Report]" in prompt
            assert "suspected bug in cycle.py" in prompt
            return GenerationResult(
                text='{"is_direct_answer": true, "direct_answer": "Team completed analysis and bug fix plan.", "goal": "Analyze bug", "steps": []}',
                model="qwen3.5-9b:latest",
                provider="ollama",
                usage={"total_tokens": 60},
            )

    team_gw = TeamGateway()
    brain = DefaultCognitiveBrain(model_gateway=team_gw)
    team_res = asyncio.run(
        brain.process_task(
            uuid4(),
            "Analyze the codebase for bugs",
            context={"operating_mode": "auto", "autonomy_mode": "full_autonomy", "offline_lock": "unlocked"},
        )
    )
    assert team_res.final_status_recommendation == "completed"
    assert len(team_gw.calls) == 2
    assert team_res.verification_evidence["team_collaboration"]["mode"] == "auto_full_autonomy_team"
    assert "suspected bug in cycle.py" in team_res.verification_evidence["team_collaboration"]["local_scout_report"]

    os.environ.pop("SUNDAY_AUTONOMY_MODE", None)
    reset_settings()
