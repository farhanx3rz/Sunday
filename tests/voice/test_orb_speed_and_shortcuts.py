"""Tests for Atticus-inspired Orb speed optimizations, optional Hold-to-Talk, learned shortcuts, and speculative execution."""

from __future__ import annotations

import asyncio
import importlib
import struct
import time
from types import SimpleNamespace

from fastapi.testclient import TestClient
import pytest

from sunday.core.security import auth_rate_limiter, token_store
import sunday.desktop.fast_actor as fast_actor
from sunday.desktop.learned_shortcuts import LearnedShortcutsStore, parse_named_shortcut
from sunday.voice import WhistleService, voice_session_manager
from sunday.voice.speculative import SpeculativeVoiceEngine


def _make_wav_bytes(samples: int = 1600) -> bytes:
    pcm = b"\x00\x00" * samples
    header = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF",
        36 + len(pcm),
        b"WAVE",
        b"fmt ",
        16,
        1,
        1,
        16000,
        32000,
        2,
        16,
        b"data",
        len(pcm),
    )
    return header + pcm


def test_faster_whisper_fast_mode_uses_greedy_no_word_timestamps() -> None:
    captured_kwargs: list[dict] = []

    class _FakeSeg:
        text = "open brave"
        no_speech_prob = 0.05
        avg_logprob = -0.2
        words = None

    class _FakeModel:
        def transcribe(self, _buf, **kwargs):
            captured_kwargs.append(dict(kwargs))
            return [_FakeSeg()], SimpleNamespace(language="en")

    svc = WhistleService.__new__(WhistleService)
    svc._whisper_model = _FakeModel()
    svc._whisper_model_name = "base.en"

    res_fast = svc._transcribe_faster_whisper(_make_wav_bytes(), "en", fast_mode=True)
    assert res_fast["text"] == "open brave"
    assert res_fast["words"] == []
    assert captured_kwargs[-1]["beam_size"] == 1
    assert captured_kwargs[-1]["best_of"] == 1
    assert captured_kwargs[-1]["word_timestamps"] is False

    res_std = svc._transcribe_faster_whisper(_make_wav_bytes(), "en", fast_mode=False)
    assert res_std["text"] == "open brave"
    assert captured_kwargs[-1]["beam_size"] == 2
    assert captured_kwargs[-1]["word_timestamps"] is True


def test_learned_shortcuts_exact_bag_of_words_app_swap_and_macro(tmp_path) -> None:
    store = LearnedShortcutsStore(path=tmp_path / "skills.json")

    assert store.learn("put notepad on the left", ["put notepad on the left"], "Moved Notepad to left.")
    # Exact match
    hit_exact = store.match("put notepad on the left")
    assert hit_exact is not None
    assert hit_exact["commands"] == ["put notepad on the left"]

    # Filler + reordered words
    hit_fuzzy = store.match("please uh on the left put notepad")
    assert hit_fuzzy is not None
    assert hit_fuzzy["commands"] == ["put notepad on the left"]

    # App-name swap ("notepad" -> "brave")
    hit_swap = store.match("put brave on the left")
    assert hit_swap is not None
    assert hit_swap["commands"] == ["put brave on the left"]
    assert hit_swap["swapped_app"] == ("notepad", "brave")
    assert "brave" in hit_swap["summary"].lower()

    # Deictic & destructive commands must never be auto-learned
    assert store.learn("close this", ["close window"], "Closed.") is False
    assert store.learn("delete my file", ["delete_path foo.txt"], "Deleted.") is False

    # User-defined macro parsing
    macro = parse_named_shortcut("When I say focus mode, open vscode")
    assert macro == ("focus mode", "open vscode")
    assert store.learn("focus mode", ["open vscode"], "Opened VS Code.", user_defined=True)
    assert store.match("focus mode") is not None

    # Unlearn removes shortcut
    assert store.unlearn("focus mode") is True
    assert store.match("focus mode") is None


def test_speculative_engine_commits_on_match_and_cancels_on_divergence() -> None:
    async def _run() -> None:
        engine = SpeculativeVoiceEngine()
        calls = 0

        async def _factory_ok() -> str:
            nonlocal calls
            calls += 1
            await asyncio.sleep(0.01)
            return "Speculative answer ready."

        assert engine.start_ahead("s1", "what is the capital of france", _factory_ok) is True
        res = await engine.commit_or_cancel("s1", "What is the capital of France?")
        assert res == "Speculative answer ready."
        assert calls == 1

        async def _factory_slow() -> str:
            await asyncio.sleep(0.5)
            return "Should be cancelled"

        assert engine.start_ahead("s2", "tell me a joke", _factory_slow) is True
        res_div = await engine.commit_or_cancel("s2", "tell me the weather in Tokyo")
        assert res_div is None

    asyncio.run(_run())


def test_host_wake_monitor_ptt_and_live_steps() -> None:
    mon = fast_actor.HostWakeMonitor()
    mon.start_ptt_capture()
    snap_start = mon.get_events_since(0)
    assert snap_start["ptt_active"] is True

    mon.push_step("Checking shortcuts…")
    snap_step = mon.get_events_since(0)
    assert snap_step["live_steps"] == ["Checking shortcuts…"]

    with mon._lock:
        mon._ptt_chunks.append(b"\x01\x00" * 2000)

    stop_res = mon.stop_ptt_capture()
    assert stop_res["ptt_active"] is False
    assert stop_res["queued_bytes"] == 4000
    queued_item = mon._stt_queue.get_nowait()
    assert len(queued_item) == 3
    assert queued_item[1] is True  # awake_snap
    assert queued_item[2] is True  # skip_vad (zero trailing silence wait)


def test_prewarm_screen_context_cache_hit(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = 0

    def _fake_capture(*, include_screenshot_b64: bool = True, include_controls: bool = True):
        nonlocal calls
        calls += 1
        return {
            "window_title": "Editor",
            "app_name": "VS Code",
            "process_name": "Code.exe",
            "screen_width": 1920,
            "screen_height": 1080,
            "visible_windows": ["Editor"],
            "tabs": [],
            "controls": [],
            "screenshot_b64": "ZmFrZQ==" if include_screenshot_b64 else None,
            "capture_ms": 5.0,
        }

    monkeypatch.setattr(fast_actor, "capture_fast_screen_context", _fake_capture)
    with fast_actor._PREWARM_LOCK:
        fast_actor._PREWARM_CACHE = None
        fast_actor._PREWARM_INFLIGHT = None

    try:
        fast_actor.prewarm_screen_context(force=True)
        ctx = fast_actor.get_prewarmed_screen_context(max_age_s=5.0, wait_s=1.0)
        assert ctx is not None
        assert ctx["app_name"] == "VS Code"
        assert calls == 1
    finally:
        with fast_actor._PREWARM_LOCK:
            fast_actor._PREWARM_CACHE = None
            fast_actor._PREWARM_INFLIGHT = None


def test_wake_config_hold_to_talk_and_ptt_endpoints(monkeypatch: pytest.MonkeyPatch) -> None:
    app_mod = importlib.import_module("sunday.api.app")
    token_store._tokens.clear()
    auth_rate_limiter.clear()
    tok = token_store.generate_token("desktop", scope="desktop")
    headers = {"Authorization": f"Bearer {tok}"}
    client = TestClient(app_mod.app)

    # Default: wake word is active, hold_to_talk is optional and False by default
    cfg_get = client.get("/voice/wake-config", headers=headers)
    assert cfg_get.status_code == 200
    assert cfg_get.json()["hold_to_talk"] is False

    # Enable Hold-to-Talk via config endpoint
    monkeypatch.setattr(fast_actor.HostWakeMonitor, "start", lambda self: True)
    cfg_post = client.post("/voice/wake-config", headers=headers, json={"hold_to_talk": True})
    assert cfg_post.status_code == 200
    assert cfg_post.json()["hold_to_talk"] is True

    # Wake events reflects hold_to_talk flag
    ev_res = client.get("/voice/wake-events?since=0", headers=headers)
    assert ev_res.status_code == 200
    assert ev_res.json()["hold_to_talk"] is True

    # PTT start/stop endpoints work
    ptt_start = client.post("/voice/ptt", json={"action": "start"})
    assert ptt_start.status_code == 200
    assert ptt_start.json()["ptt_active"] is True

    ptt_stop = client.post("/voice/ptt", json={"action": "stop"})
    assert ptt_stop.status_code == 200
    assert ptt_stop.json()["ptt_active"] is False

    # Restore default
    client.post("/voice/wake-config", headers=headers, json={"hold_to_talk": False})
    voice_session_manager.update_wake_config({"hold_to_talk": False})


def test_screen_watcher_parse_poll_and_stop(monkeypatch: pytest.MonkeyPatch) -> None:
    from sunday.desktop.screen_watcher import ScreenWatcherManager, parse_watch_request

    req1 = parse_watch_request("watch this page until it says shipped")
    assert req1 == {"action": "start", "target_phrase": "shipped", "follow_up": ""}

    req2 = parse_watch_request("tell me when the build is done and then open Brave")
    assert req2 == {"action": "start", "target_phrase": "build is done", "follow_up": "open Brave"}

    assert parse_watch_request("stop watching") == {"action": "stop"}
    assert parse_watch_request("what are you watching") == {"action": "list"}

    mgr = ScreenWatcherManager()
    follow_ups: list[str] = []
    monkeypatch.setattr(
        fast_actor,
        "execute_fast_screen_command",
        lambda cmd, dry_run=False: (follow_ups.append(f"{cmd}:{dry_run}") or {"handled_fast": True, "summary": f"Ran {cmd}."}),
    )

    mgr.start_watch("shipped", window_title="Order Status", follow_up="open Brave", poll_interval_s=1.0, start_thread=False)
    assert len(mgr.list_watches()) == 1

    # Not matched yet -> stays active
    assert mgr.poll_once(ocr_reader=lambda _j: "Processing order", now_ts=100.0) == []
    assert len(mgr.list_watches()) == 1

    # Matched on next poll -> triggers notification and follow-up, removes job
    hits = mgr.poll_once(ocr_reader=lambda _j: "Order Shipped today!", now_ts=106.0)
    assert len(hits) == 1
    assert hits[0]["target_phrase"] == "shipped"
    assert "open Brave:False" in follow_ups
    assert mgr.list_watches() == []

    # stop_all clears pending jobs
    mgr.start_watch("ready", start_thread=False)
    assert mgr.stop_all() == 1
    assert mgr.list_watches() == []


def test_fast_assist_watch_and_point_ring_no_click(monkeypatch: pytest.MonkeyPatch) -> None:
    from sunday.desktop.screen_watcher import get_screen_watcher

    get_screen_watcher().stop_all()
    app_mod = importlib.import_module("sunday.api.app")
    token_store._tokens.clear()
    auth_rate_limiter.clear()
    tok = token_store.generate_token("desktop", scope="desktop")
    headers = {"Authorization": f"Bearer {tok}"}
    client = TestClient(app_mod.app)

    # 1. Start watch via voice
    r_watch = client.post(
        "/voice/fast-assist",
        headers=headers,
        json={"transcript": "Sunday watch this page until it says shipped", "awake": True},
    )
    assert r_watch.status_code == 200
    assert r_watch.json()["action"] == "watch_started"
    assert len(client.get("/voice/watches").json()["watches"]) == 1

    # 2. List & stop watch
    r_list = client.post("/voice/fast-assist", headers=headers, json={"transcript": "what are you watching", "awake": True})
    assert r_list.json()["action"] == "watch_list"
    assert "shipped" in r_list.json()["reply"].lower()

    r_stop = client.post("/voice/fast-assist", headers=headers, json={"transcript": "stop watching", "awake": True})
    assert r_stop.json()["action"] == "watch_stopped"
    assert client.get("/voice/watches").json()["watches"] == []

    # 3. "show me where Send is" grounds coordinates with dry_run=True and NEVER clicks
    clicks: list[tuple] = []
    monkeypatch.setattr(fast_actor, "_win32_click", lambda *a, **kw: clicks.append((a, kw)))
    monkeypatch.setattr(
        fast_actor,
        "_foreground_window_meta",
        lambda **_kw: {"hwnd": 101, "title": "Mail", "screen_width": 1920, "screen_height": 1080, "cursor": [0, 0]},
    )
    monkeypatch.setattr(
        fast_actor,
        "_collect_foreground_uia_controls",
        lambda hwnd, limit=320: [{"name": "Send", "control_type": "Button", "center": [842, 515], "rect": [810, 500, 874, 530]}],
    )

    r_pt = client.post(
        "/voice/fast-assist",
        headers=headers,
        json={"transcript": "Sunday show me where Send is", "awake": True},
    )
    assert r_pt.status_code == 200
    body = r_pt.json()
    assert body["action"] == "point_ring"
    assert body["point"]["x"] == 842
    assert body["point"]["y"] == 515
    assert clicks == []


def test_orb_settings_config_and_shortcuts_crud(monkeypatch: pytest.MonkeyPatch) -> None:
    from sunday.desktop.learned_shortcuts import get_learned_shortcuts

    app_mod = importlib.import_module("sunday.api.app")
    token_store._tokens.clear()
    auth_rate_limiter.clear()
    tok = token_store.generate_token("desktop", scope="desktop")
    headers = {"Authorization": f"Bearer {tok}"}
    client = TestClient(app_mod.app)

    monkeypatch.setattr(fast_actor.HostWakeMonitor, "start", lambda self: True)

    r_post = client.post(
        "/voice/wake-config",
        headers=headers,
        json={
            "live_partials_enabled": False,
            "live_fast_enabled": False,
            "speculative_enabled": False,
            "screen_prewarm_enabled": False,
            "learned_shortcuts_enabled": True,
            "point_ring_enabled": False,
            "orb_position": "top_left",
            "idle_timeout_seconds": 10,
        },
    )
    assert r_post.status_code == 200
    cfg = r_post.json()
    assert cfg["live_partials_enabled"] is False
    assert cfg["live_fast_enabled"] is False
    assert cfg["speculative_enabled"] is False
    assert cfg["screen_prewarm_enabled"] is False
    assert cfg["point_ring_enabled"] is False
    assert cfg["orb_position"] == "top_left"
    assert cfg["idle_timeout_seconds"] == 10

    # Shortcut CRUD endpoints
    r_add = client.post(
        "/voice/shortcuts",
        headers=headers,
        json={"trigger": "coding mode", "command": "open vscode"},
    )
    assert r_add.status_code == 200
    assert r_add.json()["saved"] is True
    assert any(s["trigger"] == "coding mode" for s in r_add.json()["shortcuts"])

    r_list = client.get("/voice/shortcuts", headers=headers)
    assert r_list.status_code == 200
    assert any(s["trigger"] == "coding mode" for s in r_list.json()["shortcuts"])

    r_del = client.post("/voice/shortcuts/delete", headers=headers, json={"trigger": "coding mode"})
    assert r_del.status_code == 200
    assert r_del.json()["removed"] is True
    assert not any(s["trigger"] == "coding mode" for s in r_del.json()["shortcuts"])

    # Restore defaults
    get_learned_shortcuts().unlearn("coding mode")
    voice_session_manager.update_wake_config({
        "live_partials_enabled": True,
        "live_fast_enabled": True,
        "speculative_enabled": True,
        "screen_prewarm_enabled": True,
        "learned_shortcuts_enabled": True,
        "point_ring_enabled": True,
        "orb_position": "bottom_right",
        "idle_timeout_seconds": 5,
    })


def test_voice_metrics_endpoint_records_fast_and_llm_latencies() -> None:
    app_mod = importlib.import_module("sunday.api.app")
    token_store._tokens.clear()
    auth_rate_limiter.clear()
    tok = token_store.generate_token("desktop", scope="desktop")
    headers = {"Authorization": f"Bearer {tok}"}
    client = TestClient(app_mod.app)

    mon = fast_actor.get_host_wake_monitor()
    mon._ask_metrics.clear()
    mon.record_ask_metric(transcript="open brave", action="focus_app", route_type="fast", total_ms=24.5, stt_ms=15.0)
    mon.record_ask_metric(transcript="focus mode", action="learned_shortcut_replay", route_type="shortcut", total_ms=18.0, stt_ms=12.0)
    mon.record_ask_metric(transcript="what is on screen", action="screen_answer", route_type="llm", total_ms=640.0, stt_ms=40.0)

    r = client.get("/voice/metrics", headers=headers)
    assert r.status_code == 200
    data = r.json()
    assert data["total_asks"] == 3
    assert data["median_ms"] == 24.5
    assert data["instant_pct"] == 66.7
    assert len(data["asks"]) == 3
    assert data["asks"][0]["fast_ms"] == 24.5
    assert data["asks"][2]["llm_ms"] == 640.0



