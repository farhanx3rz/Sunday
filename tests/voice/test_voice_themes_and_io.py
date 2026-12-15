"""Tests for Voice UI themes and pluggable Voice I/O providers (Pillar 1)."""

from fastapi.testclient import TestClient


def test_voice_io_providers_and_wake_config_themes(monkeypatch, tmp_path):
    monkeypatch.setenv("SUNDAY_WAKE_CONFIG_FILE", str(tmp_path / "wake_config.json"))
    from sunday.voice import voice_session_manager
    from sunday.voice.io_providers import list_voice_io_providers

    providers = list_voice_io_providers()
    theme_ids = {t["id"] for t in providers["themes"]}
    assert theme_ids == {"sunday_orb", "jarvis_hud", "talking_dot", "notch_bar", "typing_cursor"}
    assert {s["id"] for s in providers["stt"]} == {"faster_whisper", "vosk_local", "openai_whisper", "web_speech"}
    assert {t["id"] for t in providers["tts"]} == {"kokoro_local", "elevenlabs", "os_system", "openai_realtime"}
    assert {w["id"] for w in providers["wake"]} == {"host_vad_whisper", "vosk_offline", "push_to_talk", "web_speech"}

    updated = voice_session_manager.update_wake_config(
        {
            "orb_theme": "jarvis_hud",
            "stt_engine": "vosk_local",
            "tts_engine": "os_system",
            "wake_engine": "vosk_offline",
        }
    )
    assert updated["orb_theme"] == "jarvis_hud"
    assert updated["stt_engine"] == "vosk_local"
    assert updated["tts_engine"] == "os_system"
    assert updated["wake_engine"] == "vosk_offline"

    # Invalid values are ignored safely without corrupting persisted choices
    unchanged = voice_session_manager.update_wake_config(
        {"orb_theme": "unknown_theme", "stt_engine": "bogus_stt"}
    )
    assert unchanged["orb_theme"] == "jarvis_hud"
    assert unchanged["stt_engine"] == "vosk_local"


def test_voice_io_providers_endpoint(monkeypatch):
    import importlib

    app_mod = importlib.import_module("sunday.api.app")

    with TestClient(app_mod.app) as client:
        res = client.get("/voice/io-providers")
        assert res.status_code == 200
        data = res.json()
        assert len(data["themes"]) == 5
        assert len(data["stt"]) == 4
        assert len(data["tts"]) == 4
        assert len(data["wake"]) == 4

        ev = client.get("/voice/wake-events?since=0")
        assert ev.status_code == 200
        ev_data = ev.json()
        assert "orb_theme" in ev_data
        assert "stt_engine" in ev_data
        assert "tts_engine" in ev_data
        assert "wake_engine" in ev_data
        assert "live_call_mode" in ev_data

        live_res = client.post(
            "/voice/live-stream",
            json={"transcript": "Sunday what time is it", "awake": True, "execute_actions": False, "include_screen": False},
        )
        assert live_res.status_code == 200
        assert '"type": "done"' in live_res.text

        from sunday.core.security import token_store

        ds_tok = token_store.generate_token("voice-test-desktop", scope="desktop")
        ds_unauth = client.post("/voice/desktop-session", json={"authenticated": True})
        assert ds_unauth.status_code == 401
        ds_on = client.post(
            "/voice/desktop-session",
            json={"authenticated": True},
            headers={"Authorization": f"Bearer {ds_tok}"},
        )
        assert ds_on.status_code == 200
        assert ds_on.json()["desktop_authenticated"] is True
        ds_off = client.post(
            "/voice/desktop-session",
            json={"authenticated": False},
            headers={"Authorization": f"Bearer {ds_tok}"},
        )
        assert ds_off.status_code == 200
        assert ds_off.json()["desktop_authenticated"] is False
