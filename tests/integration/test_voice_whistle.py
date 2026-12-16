"""Integration proof for the locally installed Whistle speech-to-text runtime."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from sunday.api.app import app
from sunday.core.security import token_store
from sunday.voice import KokoroService, WhistleService


_ROOT = Path(__file__).resolve().parents[2]
_FIXTURE = _ROOT / "docs" / "benchmarks" / "fixtures" / "speech_cmd_1.wav"


@pytest.fixture
def auth_client():
    token_store._tokens.clear()
    token_store._current_token_name = "default"
    token = token_store.generate_token("voice_test")
    client = TestClient(app)
    client.headers.update({"Authorization": f"Bearer {token}"})
    return client


def test_voice_status_reports_verified_local_engines(auth_client):
    response = auth_client.get("/voice/status")
    assert response.status_code == 200
    data = response.json()
    assert data["stt"]["engine"] == WhistleService().status()["engine"]
    assert data["stt"]["available"] is WhistleService().status()["available"]
    assert data["tts"]["engine"] == "Kokoro 82M ONNX"
    assert data["tts"]["available"] is KokoroService().status()["available"]
    if data["tts"]["available"]:
        assert data["tts"]["provider"] == "CPUExecutionProvider"


@pytest.mark.skipif(
    not WhistleService().status()["available"] or not _FIXTURE.is_file(),
    reason="requires the locally installed Cactus Whistle runtime and WAV fixture",
)
def test_voice_transcription_uses_whistle_and_never_retains_upload(auth_client, monkeypatch, tmp_path):
    # Redirect only the temporary file location so the test can prove deletion.
    import sunday.voice.whistle as whistle_module

    original = whistle_module.tempfile.NamedTemporaryFile

    def named_tempfile(*args, **kwargs):
        kwargs["dir"] = tmp_path
        return original(*args, **kwargs)

    monkeypatch.setattr(whistle_module.tempfile, "NamedTemporaryFile", named_tempfile)
    response = auth_client.post(
        "/voice/transcriptions?language=en",
        content=_FIXTURE.read_bytes(),
        headers={"Content-Type": "audio/wav"},
    )
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["text"] == "Open Google Chrome and search for local weather."
    assert data["language"] == "en"
    assert data["words"]
    assert list(tmp_path.iterdir()) == []


def test_voice_transcription_rejects_non_wav_before_runtime(auth_client):
    response = auth_client.post(
        "/voice/transcriptions", content=b"not a wav", headers={"Content-Type": "audio/wav"}
    )
    assert response.status_code == 400
    assert response.json()["error"] == "invalid_voice_recording"


def test_voice_transcription_refuses_non_loopback_client():
    token_store._tokens.clear()
    token = token_store.generate_token("remote_voice_test")
    client = TestClient(app, client=("198.51.100.9", 50000))
    response = client.post(
        "/voice/transcriptions",
        content=b"RIFF\x00\x00\x00\x00WAVE",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "audio/wav"},
    )
    assert response.status_code == 403
    assert response.json()["error"] == "local_voice_only"


def test_kokoro_speech_is_loopback_only_and_returns_wav(auth_client):
    token = token_store.generate_token("remote_kokoro_test")
    remote_client = TestClient(app, client=("198.51.100.10", 50000))
    remote = remote_client.post(
        "/voice/speech", json={"text": "must not leave loopback"}, headers={"Authorization": f"Bearer {token}"}
    )
    assert remote.status_code == 403
    assert remote.json()["error"] == "local_voice_only"

    if not KokoroService().status()["available"]:
        pytest.skip("requires locally installed Kokoro ONNX model and voices bundle")

    response = auth_client.post("/voice/speech", json={"text": "Sunday is online. I am ready when you are."})
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("audio/wav")
    assert response.content[:4] == b"RIFF"
    assert len(response.content) > 1000
