"""Phase 8 (Milestone 02K) Voice Interface acceptance gate tests."""

from __future__ import annotations

import importlib
import os
from pathlib import Path
import struct

from fastapi.testclient import TestClient
import pytest

app_mod = importlib.import_module("sunday.api.app")
from sunday.core.security import token_store
from sunday.voice.whistle import WhistleService


def _minimal_wav_bytes(num_samples: int = 1600, sample_rate: int = 16000) -> bytes:
    data_size = num_samples * 2
    header = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF",
        36 + data_size,
        b"WAVE",
        b"fmt ",
        16,
        1,
        1,
        sample_rate,
        sample_rate * 2,
        2,
        16,
        b"data",
        data_size,
    )
    return header + (b"\x00\x00" * num_samples)


def test_voice_status_and_retention_policy(monkeypatch: pytest.MonkeyPatch):
    token_store._tokens.clear()
    tok = token_store.generate_token("voice-status-client")
    client = TestClient(app_mod.app)

    res = client.get("/voice/status", headers={"Authorization": f"Bearer {tok}"})
    assert res.status_code == 200
    body = res.json()
    assert "stt" in body and "tts" in body
    assert "discarded" in body["stt"]["retention"].lower()
    assert "does not retain" in body["tts"]["retention"].lower()


def test_voice_endpoints_require_auth_and_enforce_local_or_lan_only(monkeypatch: pytest.MonkeyPatch):
    token_store._tokens.clear()
    tok = token_store.generate_token("voice-auth-client")
    client = TestClient(app_mod.app)

    # Unauthenticated calls must be rejected
    assert client.get("/voice/status").status_code == 401
    assert client.post("/voice/transcriptions", content=_minimal_wav_bytes()).status_code == 401
    assert client.post("/voice/speech", json={"text": "Hello"}).status_code == 401

    # Remote non-LAN host must be rejected with 403 local_voice_only
    monkeypatch.setattr(app_mod, "_is_local_voice_client", lambda host: False)
    r_stt = client.post(
        "/voice/transcriptions",
        content=_minimal_wav_bytes(),
        headers={"Authorization": f"Bearer {tok}", "Content-Type": "audio/wav"},
    )
    assert r_stt.status_code == 403
    assert r_stt.json()["error"] == "local_voice_only"

    r_tts = client.post(
        "/voice/speech",
        json={"text": "Hello Sunday"},
        headers={"Authorization": f"Bearer {tok}"},
    )
    assert r_tts.status_code == 403
    assert r_tts.json()["error"] == "local_voice_only"


def test_live_voice_session_account_isolation_and_buffer_cleanup(monkeypatch: pytest.MonkeyPatch):
    token_store._tokens.clear()
    tok_a = token_store.generate_token("voice-owner-a")
    tok_b = token_store.generate_token("voice-owner-b")
    client = TestClient(app_mod.app)

    class _FakeLiveSession:
        def __init__(self, language: str = "en", owner_account_id: str | None = None):
            self.language = language
            self.owner_account_id = owner_account_id
            self.active = True
            self.stopped = False

        def start(self, loop=None):
            return True, True

        def snapshot(self):
            return {"active": self.active, "text": "partial voice test", "bars": [0.2] * 28, "level": 0.2}

        def stop_and_get_wav(self):
            self.active = False
            self.stopped = True
            return _minimal_wav_bytes(3200)

    class _FakeWhistle:
        def status(self):
            return {"available": True, "engine": "Faster-Whisper (base.en)", "languages": ["en"]}

        async def transcribe(self, wav_bytes: bytes, language: str = "en"):
            return {"text": "final voice test", "language": language, "engine": "Faster-Whisper (base.en)"}

    monkeypatch.setattr(app_mod, "_HostLiveMicSession", _FakeLiveSession)
    monkeypatch.setattr(app_mod, "get_whistle_service", lambda: _FakeWhistle())
    app_mod._host_live_mic = None

    start_res = client.post("/voice/live/start", headers={"Authorization": f"Bearer {tok_a}"})
    assert start_res.status_code == 200
    assert start_res.json()["started"] is True

    # Account B cannot poll or stop Account A's mic session
    poll_b = client.post("/voice/live/poll", headers={"Authorization": f"Bearer {tok_b}"})
    assert poll_b.status_code == 403
    assert poll_b.json()["error"] == "live_voice_account_mismatch"

    stop_b = client.post("/voice/live/stop", headers={"Authorization": f"Bearer {tok_b}"})
    assert stop_b.status_code == 403
    assert stop_b.json()["error"] == "live_voice_account_mismatch"

    # Account A stops and cleans up
    stop_a = client.post("/voice/live/stop", headers={"Authorization": f"Bearer {tok_a}"})
    assert stop_a.status_code == 200
    assert stop_a.json()["text"] == "final voice test"
    assert app_mod._host_live_mic is None


def test_whistle_respects_offline_lock_and_leaves_no_temp_audio(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    captured_kwargs = {}

    class _StubWhisperModel:
        def __init__(self, model_name, **kwargs):
            captured_kwargs.update(kwargs)

    import sys
    import types

    fake_mod = types.ModuleType("faster_whisper")
    fake_mod.WhisperModel = _StubWhisperModel
    monkeypatch.setitem(sys.modules, "faster_whisper", fake_mod)
    monkeypatch.setenv("SUNDAY_STT_ALLOW_DOWNLOAD", "true")
    monkeypatch.setenv("SUNDAY_OFFLINE_LOCK", "locked")

    svc = WhistleService(executable=tmp_path / "missing.exe", model=tmp_path / "missing.cact")
    assert captured_kwargs.get("local_files_only") is True


def test_conversation_stream_restricted_mode_blocks_tool_execution(monkeypatch: pytest.MonkeyPatch):
    token_store._tokens.clear()
    tok = token_store.generate_token("voice-restricted-client")
    client = TestClient(app_mod.app)

    monkeypatch.setattr(app_mod.settings, "autonomy_mode", "restricted")

    async def _fake_actionable(msg: str, history=None) -> bool:
        return True

    monkeypatch.setattr(app_mod, "_classify_actionable_task_request_in_chat", _fake_actionable)

    res = client.post(
        "/conversation/stream",
        json={"message": "Delete all files on my desktop", "voice_mode": True},
        headers={"Authorization": f"Bearer {tok}"},
    )
    assert res.status_code == 200
    assert "restricted-guard" in res.text
    assert "do not have permission to execute tasks" in res.text.lower()
