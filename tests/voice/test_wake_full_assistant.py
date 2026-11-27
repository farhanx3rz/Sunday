"""End-to-end tests for Sunday wake-word full-assistant voice entry point & Permission Broker."""

from __future__ import annotations

import importlib
from pathlib import Path
from typing import Any, Dict

import pytest
from fastapi.testclient import TestClient

from sunday.api.routers.intelligence import _optional_loopback_wake_auth
from sunday.channels.gateway import ChannelGateway
from sunday.core.security import require_auth
from sunday.desktop.fast_actor import get_host_wake_monitor, parse_wake_utterance
from sunday.devices.push import get_push_service
from sunday.voice import voice_session_manager

app_mod = importlib.import_module("sunday.api.app")


@pytest.fixture()
def voice_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Provide an isolated FastAPI TestClient with restored settings and session state."""
    old_mode = getattr(app_mod.settings, "operating_mode", "local")
    old_autonomy = getattr(app_mod.settings, "autonomy_mode", "restricted")
    old_override = app_mod.app.dependency_overrides.get(require_auth)
    old_wake_override = app_mod.app.dependency_overrides.get(_optional_loopback_wake_auth)

    app_mod.settings.operating_mode = "local"
    app_mod.settings.autonomy_mode = "restricted"
    monkeypatch.setenv("SUNDAY_RESTRICTED_ROOTS", str(tmp_path))
    auth_stub = lambda: {
        "sub": "voice-owner",
        "account_id": "voice-owner",
    }
    app_mod.app.dependency_overrides[require_auth] = auth_stub
    app_mod.app.dependency_overrides[_optional_loopback_wake_auth] = auth_stub

    mon = get_host_wake_monitor()
    mon._awake_until = 0.0
    monkeypatch.setattr(mon, "speak_text", lambda *a, **kw: False)
    voice_session_manager.reset_session("voice-orb")

    client = TestClient(app_mod.app)
    try:
        yield client, tmp_path
    finally:
        mon._awake_until = 0.0
        voice_session_manager.reset_session("voice-orb")
        app_mod.settings.operating_mode = old_mode
        app_mod.settings.autonomy_mode = old_autonomy
        if old_override is None:
            app_mod.app.dependency_overrides.pop(require_auth, None)
        else:
            app_mod.app.dependency_overrides[require_auth] = old_override
        if old_wake_override is None:
            app_mod.app.dependency_overrides.pop(_optional_loopback_wake_auth, None)
        else:
            app_mod.app.dependency_overrides[_optional_loopback_wake_auth] = old_wake_override


def test_parse_wake_rejects_incidental_mentions_and_detects_interrupts() -> None:
    for incidental in [
        "Let's meet on Sunday",
        "Last Sunday was fun",
        "Sunday morning brunch sounds great",
    ]:
        parsed = parse_wake_utterance(incidental)
        assert parsed["wake_detected"] is False
        assert parsed["incidental_mention"] is True

    directed = parse_wake_utterance("Sunday, create a reminder to review PRs")
    assert directed["wake_detected"] is True
    assert directed["incidental_mention"] is False
    assert "reminder" in directed["command"].lower()

    stop_cmd = parse_wake_utterance("Sunday stop talking")
    assert stop_cmd["interrupt_explicit"] is True

    approve_cmd = parse_wake_utterance("yes approve")
    assert approve_cmd["approval_response"] == "approve"
    reject_cmd = parse_wake_utterance("no cancel that")
    assert reject_cmd["approval_response"] == "reject"


def test_background_audio_and_third_party_speech_never_activate_or_execute(voice_client) -> None:
    client, tmp_path = voice_client
    victim = tmp_path / "important.txt"
    victim.write_text("keep me", encoding="utf-8")

    # 1. Incidental mention of "Sunday"
    r1 = client.post(
        "/voice/fast-assist",
        json={"transcript": "Let's meet on Sunday morning", "base_dir": str(tmp_path)},
    )
    assert r1.status_code == 200
    assert r1.json()["action"] == "ignore_background_audio"

    # 2. Low-SNR background noise even with wake word
    r2 = client.post(
        "/voice/fast-assist",
        json={
            "transcript": "Sunday delete important.txt",
            "snr_db": 4.0,
            "vad_confidence": 0.3,
            "base_dir": str(tmp_path),
        },
    )
    assert r2.status_code == 200
    assert r2.json()["action"] == "ignore_background_audio"

    # 3. Low STT confidence
    r3 = client.post(
        "/voice/fast-assist",
        json={
            "transcript": "Sunday delete important.txt",
            "stt_confidence": 0.25,
            "base_dir": str(tmp_path),
        },
    )
    assert r3.status_code == 200
    assert r3.json()["action"] == "ignore_background_audio"

    # 4. Third-party speech while dormant
    r4 = client.post(
        "/voice/fast-assist",
        json={"transcript": "Hey Mom, pass the water please", "base_dir": str(tmp_path)},
    )
    assert r4.status_code == 200
    assert r4.json()["action"] == "ignore_background_audio"
    assert victim.exists()


def test_permission_broker_approval_rejection_and_readonly_hard_block(voice_client) -> None:
    client, tmp_path = voice_client
    secret_file = tmp_path / "secret.txt"
    secret_file.write_text("do not delete without approval", encoding="utf-8")

    # Request deletion -> must ask for approval first, file untouched
    r_req = client.post(
        "/voice/fast-assist",
        json={"transcript": "Sunday delete secret.txt", "base_dir": str(tmp_path)},
    )
    assert r_req.status_code == 200
    data_req = r_req.json()
    assert data_req["requires_approval"] is True
    assert data_req["approval_id"]
    assert data_req["bound_hash"]
    assert secret_file.exists()

    # Reject via follow-up without repeating wake word -> file still intact
    r_no = client.post(
        "/voice/fast-assist",
        json={"transcript": "cancel", "awake": True, "base_dir": str(tmp_path)},
    )
    assert r_no.status_code == 200
    assert r_no.json()["action"] == "voice_approval_rejected"
    assert secret_file.exists()

    # Re-request deletion, then approve via follow-up -> verified hash consumed & file deleted
    r_req2 = client.post(
        "/voice/fast-assist",
        json={"transcript": "Sunday delete secret.txt", "base_dir": str(tmp_path)},
    )
    assert r_req2.status_code == 200
    assert r_req2.json()["requires_approval"] is True

    r_yes = client.post(
        "/voice/fast-assist",
        json={"transcript": "approve", "awake": True, "base_dir": str(tmp_path)},
    )
    assert r_yes.status_code == 200
    assert r_yes.json()["action"] == "voice_approval_executed"
    assert not secret_file.exists()

    # Restricted shell command requires approval
    r_cmd = client.post(
        "/voice/fast-assist",
        json={"transcript": "Sunday run command echo hello", "base_dir": str(tmp_path)},
    )
    assert r_cmd.status_code == 200
    assert r_cmd.json()["requires_approval"] is True

    # Read-only policy hard blocks mutating command without creating an approval bypass
    r_ro = client.post(
        "/voice/fast-assist",
        json={
            "transcript": "Sunday run command echo unsafe",
            "read_only": True,
            "awake": True,
            "base_dir": str(tmp_path),
        },
    )
    assert r_ro.status_code == 200
    ro_data = r_ro.json()
    assert ro_data["requires_approval"] is False
    assert ro_data["decision"] == "deny"


def test_full_assistant_capabilities_followups_documents_folders_tasks_and_mobile(
    voice_client, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, tmp_path = voice_client

    # 1. Create spreadsheet + verify multi-turn pronoun follow-up ("that file")
    r_csv = client.post(
        "/voice/fast-assist",
        json={
            "transcript": "Sunday create a spreadsheet budget.csv with Item,Amount\nCoffee,5",
            "base_dir": str(tmp_path),
        },
    )
    assert r_csv.status_code == 200
    d_csv = r_csv.json()
    assert d_csv["action"] == "create_spreadsheet"
    assert (tmp_path / "budget.csv").exists()

    # Organize folder follow-up without wake word while awake
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    (inbox / "notes.md").write_text("# Notes", encoding="utf-8")
    (inbox / "data.csv").write_text("a,b\n1,2\n", encoding="utf-8")

    r_org = client.post(
        "/voice/fast-assist",
        json={"transcript": "organize the folder inbox", "awake": True, "base_dir": str(tmp_path)},
    )
    assert r_org.status_code == 200
    d_org = r_org.json()
    assert d_org["action"] == "organize_folder"
    assert d_org["execution"]["moved_count"] == 2
    assert (inbox / "Documents" / "notes.md").exists()
    assert (inbox / "Spreadsheets" / "data.csv").exists()

    # 2. Tasks / Reminders create & list without repeating wake word
    r_task = client.post(
        "/voice/fast-assist",
        json={"transcript": "remind me to buy batteries", "awake": True},
    )
    assert r_task.status_code == 200
    assert r_task.json()["action"] == "task_created"
    assert r_task.json()["task_id"]

    r_list = client.post(
        "/voice/fast-assist",
        json={"transcript": "list my tasks", "awake": True},
    )
    assert r_list.status_code == 200
    assert r_list.json()["action"] == "tasks_listed"
    assert any("batteries" in t["request"].lower() for t in r_list.json()["tasks"])

    # 3. Workflows listing
    r_wf = client.post(
        "/voice/fast-assist",
        json={"transcript": "list my workflows", "awake": True},
    )
    assert r_wf.status_code == 200
    assert r_wf.json()["action"] == "workflows_listed"

    # 4. Connected services outbound message is gated by Permission Broker, then sends via ChannelGateway
    gw = ChannelGateway()
    monkeypatch.setattr("sunday.channels.gateway.get_channel_gateway", lambda: gw)
    r_msg = client.post(
        "/voice/fast-assist",
        json={"transcript": "send a message on telegram to alice saying Hello", "awake": True},
    )
    assert r_msg.status_code == 200
    assert r_msg.json()["requires_approval"] is True

    r_msg_ok = client.post(
        "/voice/fast-assist",
        json={"transcript": "approve", "awake": True},
    )
    assert r_msg_ok.status_code == 200
    assert r_msg_ok.json()["action"] == "voice_approval_executed"
    assert r_msg_ok.json()["execution"]["result"]["payload"]["text"] == "Hello"
    assert gw._outbound_log[-1]["text"] == "Hello"

    # 5. PC -> Mobile push notification coordination
    push_svc = get_push_service()
    push_svc.register_subscription(
        device_id="mobile-primary",
        account_id="voice-owner",
        platform="android",
        endpoint_or_token="fcm://tok",
    )
    r_push = client.post(
        "/voice/fast-assist",
        json={"transcript": "notify my phone saying Build finished", "awake": True},
    )
    assert r_push.status_code == 200
    assert r_push.json()["action"] == "mobile_notified"

    # 6. Memory remember + barge-in interrupt
    r_mem = client.post(
        "/voice/fast-assist",
        json={"transcript": "remember that deploy window is Fridays", "awake": True},
    )
    assert r_mem.status_code == 200
    assert r_mem.json()["action"] == "memory_saved"
    assert len(voice_session_manager.get_history("voice-orb")) >= 2

    r_barge = client.post("/voice/barge-in", json={"session_id": "voice-orb", "reason": "stop"})
    assert r_barge.status_code == 200
    assert r_barge.json()["ready_for_listen"] is True

    r_stop = client.post("/voice/fast-assist", json={"transcript": "Sunday stop talking", "awake": True})
    assert r_stop.status_code == 200
    assert r_stop.json()["action"] == "voice_interrupted"


def test_startup_requires_password_ignores_disk_token_and_logout_locks_voice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stale_file = tmp_path / "desktop_auth.json"
    stale_file.write_text('{"token":"stale-plaintext-tok","token_name":"desktop"}', encoding="utf-8")
    monkeypatch.setattr(voice_session_manager, "_desktop_auth_file", staticmethod(lambda: stale_file))
    voice_session_manager.clear_desktop_authenticated()

    # Stale disk file must be purged and NEVER auto-authenticate the desktop session
    assert not stale_file.exists()
    assert voice_session_manager.is_desktop_authenticated() is False

    # Even if recreated manually on disk, is_desktop_authenticated stays False
    stale_file.write_text('{"token":"forged-disk-tok","token_name":"desktop"}', encoding="utf-8")
    assert voice_session_manager.is_desktop_authenticated() is False

    client = TestClient(app_mod.app)
    r_locked = client.post("/voice/fast-assist", json={"transcript": "Sunday what are my memories?"})
    assert r_locked.status_code == 200
    locked_data = r_locked.json()
    assert locked_data["requires_auth"] is True
    assert locked_data["open_app"] is True
    assert locked_data["action"] == "open_app_auth"

    tok = app_mod.token_store.generate_token("desktop", scope="desktop")
    try:
        r_val = client.post("/auth/validate", json={"token": tok})
        assert r_val.status_code == 200
        assert voice_session_manager.is_desktop_authenticated() is True

        r_out = client.post("/auth/logout", headers={"Authorization": f"Bearer {tok}"})
        assert r_out.status_code == 200
        assert r_out.json()["logged_out"] is True
        assert voice_session_manager.is_desktop_authenticated() is False
        assert not stale_file.exists()

        r_relocked = client.post("/voice/fast-assist", json={"transcript": "Sunday open Downloads"})
        assert r_relocked.status_code == 200
        assert r_relocked.json()["requires_auth"] is True
    finally:
        voice_session_manager.clear_desktop_authenticated()
        app_mod.token_store._tokens.clear()
