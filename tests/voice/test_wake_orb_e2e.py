"""End-to-end tests for fast desktop/browser commands, adaptive 5s/15s wake timeouts, screen awareness, and single-login auth."""

from __future__ import annotations

import importlib
import sys
from types import SimpleNamespace
import webbrowser

from fastapi.testclient import TestClient
import pytest

from sunday.core.security import auth_rate_limiter, token_store
import sunday.desktop.fast_actor as fast_actor
from sunday.voice import voice_session_manager


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Win32/winsound test")
def test_fast_commands_apps_tabs_clicks_and_youtube(monkeypatch: pytest.MonkeyPatch) -> None:
    opened_urls: list[str] = []
    launched_apps: list[str] = []
    clicked_pts: list[tuple[int, int, str]] = []
    shown_windows: list[tuple[int, int]] = []

    monkeypatch.setattr(webbrowser, "open", lambda url: opened_urls.append(url) or True)
    monkeypatch.setattr(fast_actor, "_launch_local_app", lambda name: launched_apps.append(name) or name)
    monkeypatch.setattr(
        fast_actor,
        "_win32_click",
        lambda x, y, button="left", double=False: clicked_pts.append((x, y, button)),
    )
    monkeypatch.setattr(fast_actor, "_force_foreground_window", lambda hwnd: None)

    fake_windows = [
        {"hwnd": 101, "title": "Sunday - Antigravity IDE", "minimized": False},
        {"hwnd": 202, "title": "New Tab - Brave", "minimized": False},
    ]
    fake_controls = [
        {"name": "WhatsApp", "control_type": "TabItem", "center": [310, 18], "rect": [250, 4, 370, 32]},
        {"name": "Send", "control_type": "Button", "center": [1820, 960], "rect": [1790, 940, 1850, 980]},
    ]
    monkeypatch.setattr(
        fast_actor,
        "_foreground_window_meta",
        lambda: {
            "hwnd": 101,
            "title": "Sunday - Antigravity IDE",
            "screen_width": 1920,
            "screen_height": 1080,
            "cursor": [500, 500],
            "visible_windows": fake_windows,
        },
    )
    monkeypatch.setattr(fast_actor, "_collect_foreground_uia_controls", lambda hwnd, limit=250: fake_controls)
    monkeypatch.setattr(
        fast_actor.ctypes.windll.user32,
        "ShowWindow",
        lambda hwnd, cmd: shown_windows.append((int(hwnd), int(cmd))) or 1,
    )

    # 1. open Brave (focuses existing Brave window)
    res_open_brave = fast_actor.execute_fast_screen_command("open Brave")
    assert res_open_brave["handled_fast"] is True
    assert res_open_brave["action"] == "focus_app"
    assert res_open_brave["latency_ms"] < 250.0

    # 2. minimize Brave
    res_min_brave = fast_actor.execute_fast_screen_command("minimize Brave")
    assert res_min_brave["handled_fast"] is True
    assert res_min_brave["action"] == "minimize_window"
    assert (202, fast_actor._SW_MINIMIZE) in shown_windows

    # 3. open YouTube and search for anything
    res_yt = fast_actor.execute_fast_screen_command("open YouTube and search for sliding window protocol")
    assert res_yt["handled_fast"] is True
    assert res_yt["action"] == "youtube_search"
    assert opened_urls[-1] == "https://www.youtube.com/results?search_query=sliding+window+protocol"

    # 4. click on send
    res_send = fast_actor.execute_fast_screen_command("click on send")
    assert res_send["handled_fast"] is True
    assert res_send["action"] == "tap_uia_control"
    assert res_send["target"] == "Send"
    assert (1820, 960, "left") in clicked_pts

    # 5. click on WhatsApp tab from above
    res_tab = fast_actor.execute_fast_screen_command("click on WhatsApp tab from above")
    assert res_tab["handled_fast"] is True
    assert res_tab["action"] == "tap_uia_control"
    assert res_tab["target"] == "WhatsApp"
    assert (310, 18, "left") in clicked_pts

    # 6. close the WhatsApp tab (middle-click closes exact tab)
    res_close = fast_actor.execute_fast_screen_command("close the WhatsApp tab")
    assert res_close["handled_fast"] is True
    assert res_close["action"] == "close_named_tab"
    assert res_close["target"] == "WhatsApp"
    assert (310, 18, "middle") in clicked_pts


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Win32/winsound test")
def test_tabs_folders_close_app_and_context_separation(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    import os

    clicked_pts: list[tuple[int, int, str]] = []
    hotkeys: list[tuple[int, ...]] = []
    typed_texts: list[str] = []
    started_paths: list[str] = []
    posted_closes: list[tuple[int, int]] = []
    forced_hwnds: list[int] = []

    monkeypatch.setattr(
        fast_actor,
        "_win32_click",
        lambda x, y, button="left", double=False: clicked_pts.append((x, y, button)),
    )
    monkeypatch.setattr(fast_actor, "_win32_hotkey", lambda *vks: hotkeys.append(vks))
    monkeypatch.setattr(fast_actor, "_win32_type_text", lambda text: typed_texts.append(text))
    monkeypatch.setattr(fast_actor, "_force_foreground_window", lambda hwnd: forced_hwnds.append(hwnd))
    monkeypatch.setattr(os, "startfile", lambda path: started_paths.append(str(path)), raising=False)
    monkeypatch.setattr(
        fast_actor.ctypes.windll.user32,
        "PostMessageW",
        lambda hwnd, msg, wp, lp: posted_closes.append((int(hwnd), int(msg))) or 1,
        raising=False,
    )

    brave_tabs = [
        {"name": "Google", "control_type": "TabItem", "center": [150, 18], "rect": [90, 4, 210, 32]},
        {"name": "WhatsApp", "control_type": "TabItem", "center": [310, 18], "rect": [250, 4, 370, 32]},
    ]
    antigravity_tabs = [
        {"name": "main.rs", "control_type": "TabItem", "center": [410, 50], "rect": [360, 38, 460, 62]},
    ]
    fake_windows = [
        {
            "hwnd": 101,
            "title": "Sunday - Antigravity IDE",
            "process_name": "Antigravity.exe",
            "class_name": "Chrome_WidgetWin_1",
            "app_name": "Antigravity IDE",
            "minimized": False,
        },
        {
            "hwnd": 202,
            "title": "New Tab - Brave",
            "process_name": "brave.exe",
            "class_name": "Chrome_WidgetWin_1",
            "app_name": "Brave Browser",
            "minimized": False,
        },
        {
            "hwnd": 303,
            "title": "Home",
            "process_name": "explorer.exe",
            "class_name": "CabinetWClass",
            "app_name": "File Explorer",
            "minimized": False,
        },
    ]
    # Simulate Antigravity focused while Brave is open cleanly in background
    monkeypatch.setattr(
        fast_actor,
        "_foreground_window_meta",
        lambda: {
            "hwnd": 101,
            "title": "Sunday - Antigravity IDE",
            "process_name": "Antigravity.exe",
            "class_name": "Chrome_WidgetWin_1",
            "app_name": "Antigravity IDE",
            "window_rect": [0, 0, 1920, 1080],
            "screen_width": 1920,
            "screen_height": 1080,
            "cursor": [500, 500],
            "visible_windows": fake_windows,
        },
    )
    monkeypatch.setattr(
        fast_actor,
        "_collect_window_tabs",
        lambda hwnd, limit=40: brave_tabs if int(hwnd) == 202 else (antigravity_tabs if int(hwnd) == 101 else []),
    )

    # 1. Switch to named Brave tab while Antigravity is focused -> focuses Brave & clicks WhatsApp tab
    res_sw_named = fast_actor.execute_fast_screen_command("switch to WhatsApp tab")
    assert res_sw_named["handled_fast"] is True
    assert res_sw_named["action"] == "switch_tab"
    assert 202 in forced_hwnds
    assert (310, 18, "left") in clicked_pts

    # 2. Generic "switch the tab from top" -> sends Ctrl+Tab
    res_sw_top = fast_actor.execute_fast_screen_command("switch the tab from top")
    assert res_sw_top["handled_fast"] is True
    assert res_sw_top["action"] == "next_tab"
    assert (fast_actor._VK_CONTROL, fast_actor._VK_TAB) in hotkeys

    # 3. Ordinal "second tab" -> clicks 2nd TabItem or sends Ctrl+2
    res_ord = fast_actor.execute_fast_screen_command("switch to second tab")
    assert res_ord["handled_fast"] is True
    assert res_ord["action"] == "switch_tab"

    # 4. Navigate to Downloads in File Explorer -> focuses existing CabinetWClass Explorer & types Downloads path
    res_dl = fast_actor.execute_fast_screen_command("navigate to Downloads folder in File Explorer")
    assert res_dl["handled_fast"] is True
    assert res_dl["action"] == "open_folder"
    assert res_dl["target"].lower().endswith("downloads")
    assert 303 in forced_hwnds
    assert any(p.lower().endswith("downloads") for p in typed_texts)

    # 5. Close File Explorer (even when title is "Home", matched via CabinetWClass / explorer.exe) & close Brave & close current app
    res_close_exp = fast_actor.execute_fast_screen_command("close File Explorer")
    assert res_close_exp["handled_fast"] is True
    assert res_close_exp["action"] == "close_window"
    assert (303, fast_actor._WM_CLOSE) in posted_closes

    res_close_cur = fast_actor.execute_fast_screen_command("close the application")
    assert res_close_cur["handled_fast"] is True
    assert res_close_cur["action"] == "close_window"
    assert (101, fast_actor._WM_CLOSE) in posted_closes

    # 6. Dismiss patterns recognize "you can go now" WITHOUT falsely dismissing "minimize Brave"
    assert fast_actor.parse_wake_utterance("you can go now")["dismiss_explicit"] is True
    assert fast_actor.parse_wake_utterance("Sunday you can go now")["dismiss_explicit"] is True
    assert fast_actor.parse_wake_utterance("Sunday minimize Brave")["dismiss_explicit"] is False
    assert fast_actor.parse_wake_utterance("sundy open brave")["wake_detected"] is True
    assert fast_actor.parse_wake_utterance("sundy open brave")["command"] == "open brave"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Win32/winsound test")
def test_host_monitor_self_echo_suppression_and_barge_in(monkeypatch: pytest.MonkeyPatch) -> None:
    mon = fast_actor.HostWakeMonitor()
    with mon._lock:
        mon._last_spoken_text = "Right at your service, sir. You are viewing YouTube in Brave."
        mon._last_spoken_at = 1000.0
        mon._tts_playing = True
        mon._tts_gen = 1

    # Speaker feedback fragments within 8.0s are dropped as self-echo (40%+ overlap)
    assert mon._is_self_echo("Right at your service", now_ts=1001.2) is True
    assert mon._is_self_echo("Right at your service sir", now_ts=1006.5) is True
    assert mon._is_self_echo("You are viewing Brave", now_ts=1003.0) is True

    # Real distinct user speech or explicit command is NOT suppressed
    assert mon._is_self_echo("open Downloads folder", now_ts=1001.5) is False
    assert mon._is_self_echo("Sunday open Brave", now_ts=1001.5) is False
    assert mon._is_self_echo("Right at your service", now_ts=1010.0) is False

    # Half-duplex THINKING state & calibrated barge-in threshold (reachable on low-ambient host mics)
    mon.begin_thinking()
    assert mon._thinking is True
    mon.end_thinking()
    assert mon._thinking is False
    assert 0.014 <= mon.compute_barge_in_threshold(0.004, 0.0022) <= 0.025

    # Interrupt speech clears active TTS flags and calls PlaySound(None, SND_PURGE)
    purged: list[int] = []
    import winsound

    monkeypatch.setattr(winsound, "PlaySound", lambda snd, flags: purged.append(flags))
    assert mon.interrupt_speech() is True
    assert mon._tts_playing is False
    assert winsound.SND_PURGE in purged


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Win32/winsound test")
def test_whisper_hallucination_scrub_filler_commands_and_async_file_tts(monkeypatch: pytest.MonkeyPatch) -> None:
    import threading
    import winsound

    # 1. Scrub repetition loops, subtitle credits, numeric gibberish, and outro hallucinations
    assert fast_actor._clean_wake_transcript("Sunday. I'm sorry, I'm sorry, I'm sorry, I'm sorry,") == "Sunday"
    assert fast_actor._clean_wake_transcript("You can go now. All right. All right. All right.") == "You can go now"
    assert fast_actor._clean_wake_transcript("Open Brave. You") == "Open Brave"
    assert fast_actor._clean_wake_transcript("Did you open Brave? . . .") == "Did you open Brave?"
    assert fast_actor._clean_wake_transcript("Subs by www.zeoranger.co.uk") == ""
    assert fast_actor._clean_wake_transcript("1, 2, 3, 4, 4... 1, 3... 4, 5... 4... 4") == ""
    assert fast_actor._clean_wake_transcript("Open GitHub. We'll be right back up") == "Open GitHub"
    assert fast_actor._clean_wake_transcript("Open, Antigravity. We'll see you in the next one") == "Open, Antigravity"

    # Mode switch handles intervening target like "Switch Sunday to online mode"
    assert fast_actor.parse_wake_utterance("Switch Sunday to online mode")["switch_mode"] == "online"
    assert fast_actor.parse_wake_utterance("Switch Sunday to local mode")["switch_mode"] == "local"

    # 2. Conversational fillers still trigger fast deterministic app launch / focus
    monkeypatch.setattr(fast_actor, "_launch_local_app", lambda name: name)
    monkeypatch.setattr(
        fast_actor,
        "_foreground_window_meta",
        lambda: {
            "hwnd": 101,
            "title": "Sunday - Antigravity IDE",
            "process_name": "Antigravity.exe",
            "class_name": "Chrome_WidgetWin_1",
            "app_name": "Antigravity IDE",
            "window_rect": [0, 0, 1920, 1080],
            "screen_width": 1920,
            "screen_height": 1080,
            "cursor": [500, 500],
            "visible_windows": [],
        },
    )
    for phrase in ("Open Brave. You", "I told you to open Brave browsers", "Yes, I need you to open Brave. You"):
        res = fast_actor.execute_fast_screen_command(phrase)
        assert res["handled_fast"] is True, f"Expected fast execution for {phrase!r}"
        assert res["action"] == "launch_app"

    # 3. HostWakeMonitor.speak_text plays asynchronously via WAV temp file (SND_FILENAME | SND_ASYNC), never SND_MEMORY | SND_ASYNC
    mon = fast_actor.HostWakeMonitor()
    mon._tts_cache["Right at your service, sir."] = (b"RIFF\x24\x00\x00\x00WAVEfmt ", 0.25)
    calls: list[tuple[object, int]] = []
    done = threading.Event()

    def _fake_play(snd, flags):
        calls.append((snd, flags))
        if flags & winsound.SND_MEMORY and flags & winsound.SND_ASYNC:
            raise RuntimeError("Cannot play asynchronously from memory")
        done.set()

    monkeypatch.setattr(winsound, "PlaySound", _fake_play)
    assert mon.speak_text("Right at your service, sir.") is True
    assert done.wait(timeout=2.0) is True
    snd_arg, flags_arg = calls[0]
    assert isinstance(snd_arg, str) and snd_arg.endswith(".wav")
    assert flags_arg & winsound.SND_FILENAME
    assert flags_arg & winsound.SND_ASYNC
    assert not (flags_arg & winsound.SND_MEMORY)


def test_single_login_persistence_and_5s_vs_15s_wake_timeouts(monkeypatch: pytest.MonkeyPatch) -> None:
    app_mod = importlib.import_module("sunday.api.app")
    token_store._tokens.clear()
    auth_rate_limiter.clear()
    voice_session_manager.clear_desktop_authenticated()
    fast_actor.get_host_wake_monitor().deactivate_listening()

    client = TestClient(app_mod.app)

    # First wake before login asks for password / opens auth
    r_unauthed = client.post("/voice/fast-assist", json={"transcript": "Sunday"})
    assert r_unauthed.status_code == 200
    b1 = r_unauthed.json()
    assert b1["requires_auth"] is True
    assert b1["open_app"] is True
    assert b1["action"] == "open_app_auth"

    # User signs in once via /auth/validate
    tok = token_store.generate_token("desktop", scope="desktop")
    r_val = client.post("/auth/validate", json={"token": tok})
    assert r_val.status_code == 200
    assert voice_session_manager.is_desktop_authenticated() is True

    # Subsequent wake calls work without asking for password again
    monkeypatch.setattr("webbrowser.open", lambda url: True)
    r_bare = client.post("/voice/fast-assist", json={"transcript": "Sunday"})
    assert r_bare.status_code == 200
    assert r_bare.json()["action"] == "wake_listen"
    assert r_bare.json()["reply"] == "Right at your service, sir."
    ev_bare = client.get("/voice/wake-events?since=0").json()
    assert ev_bare["awake"] is True
    assert ev_bare["idle_timeout_seconds"] == 5.0

    # Real command switches idle timeout to 15s
    r_cmd = client.post("/voice/fast-assist", json={"transcript": "Sunday open YouTube and search for jazz"})
    assert r_cmd.status_code == 200
    assert r_cmd.json()["action"] == "youtube_search"
    ev_conv = client.get("/voice/wake-events?since=0").json()
    assert ev_conv["awake"] is True
    assert ev_conv["idle_timeout_seconds"] == 15.0

    # Dismiss ("you can go now") resets back to dormant immediately
    r_sleep = client.post("/voice/fast-assist", json={"transcript": "you can go now"})
    assert r_sleep.status_code == 200
    assert r_sleep.json()["dismiss_orb"] is True
    ev_sleep = client.get("/voice/wake-events?since=0").json()
    assert ev_sleep["awake"] is False

    voice_session_manager.clear_desktop_authenticated()


@pytest.mark.asyncio
async def test_screen_query_uses_real_context_memories_and_fast_text_generation(monkeypatch: pytest.MonkeyPatch) -> None:
    from sunday.api.routers.intelligence import voice_fast_assist

    app_mod = importlib.import_module("sunday.api.app")
    captured_prompts: list[tuple[str, dict]] = []
    saved_turns: list[dict] = []

    class _StubGateway:
        async def generate(self, prompt: str, **kwargs):
            captured_prompts.append((prompt, kwargs))
            return SimpleNamespace(text="You are viewing Brave Browser with WhatsApp and YouTube tabs open.")

    class _StubMemoryBridge:
        async def prepare_conversation_context(self, **kwargs):
            return {
                "memory_active": True,
                "profile_summary": "Farhan prefers fast voice execution and Brave Browser.",
                "core_blocks_text": "Old chat thread: Automata theory and earlier YouTube video summary.",
                "recalled_memories": [SimpleNamespace(content="Project Sunday uses Kokoro 82M on CPU.")],
                "emotional_assessment": {"tone": "neutral"},
            }

        async def process_conversation_turn_async(self, **kwargs):
            saved_turns.append(kwargs)

    monkeypatch.setattr(app_mod, "get_model_gateway", lambda: _StubGateway())
    monkeypatch.setattr(app_mod, "get_memory_bridge", lambda: _StubMemoryBridge())
    monkeypatch.setattr(
        fast_actor,
        "capture_fast_screen_context",
        lambda include_screenshot_b64=True, include_controls=True: {
            "window_title": "YouTube - Brave",
            "process_name": "brave.exe",
            "class_name": "Chrome_WidgetWin_1",
            "app_name": "Brave Browser",
            "hwnd": 101,
            "screen_width": 1920,
            "screen_height": 1080,
            "cursor": [500, 500],
            "visible_windows": ["YouTube - Brave", "Sunday - Antigravity IDE"],
            "tabs": [
                {"name": "WhatsApp", "control_type": "TabItem", "center": [300, 20], "rect": [250, 0, 350, 35]},
            ],
            "controls": [
                {"name": "WhatsApp", "control_type": "TabItem", "center": [300, 20], "rect": [250, 0, 350, 35]},
                {"name": "Send", "control_type": "Button", "center": [1800, 950], "rect": [1770, 930, 1830, 970]},
            ],
            "screenshot_b64": None,
            "capture_ms": 12.0,
        },
    )

    orig_mode = app_mod.settings.operating_mode
    try:
        app_mod.settings.operating_mode = "local"
        res = await voice_fast_assist(
            {"transcript": "Sunday what is on my screen?", "include_screen": False},
            auth=SimpleNamespace(name="desktop"),
        )
        assert res["action"] == "screen_answer"
        assert "WhatsApp" in res["reply"]
        assert res["screen_context"]["app_name"] == "Brave Browser"
        assert res["screen_context"]["process_name"] == "brave.exe"
        assert res["screen_context"]["memory_connected"] is True
        assert res["screen_context"]["recalled_memory_count"] == 1
        assert len(captured_prompts) == 1
        prompt_text, kw = captured_prompts[0]
        assert "Brave Browser" in prompt_text
        assert "YouTube - Brave" in prompt_text
        assert "brave.exe" in prompt_text
        assert "NEVER confuse Brave Browser with Antigravity IDE" in prompt_text
        assert "Project Sunday uses Kokoro 82M on CPU" in prompt_text
        # Old unrelated working-memory blocks ("Automata...") must NOT hijack normal screen queries
        assert "Automata theory" not in prompt_text
        assert "WhatsApp" in prompt_text
        assert "Send" in prompt_text
        assert kw.get("think") is False
        assert kw.get("max_tokens") in {110, 3600}
        await __import__("asyncio").sleep(0.02)
        assert len(saved_turns) == 1
        assert saved_turns[0]["conversation_id"] == "voice-orb"
        assert "what is on my screen" in saved_turns[0]["user_message"]

        # Explicit memory query DOES receive profile & working memory context
        captured_prompts.clear()
        await voice_fast_assist(
            {"transcript": "Sunday what do you remember about me?", "include_screen": False},
            auth=SimpleNamespace(name="desktop"),
        )
        assert "Automata theory" in captured_prompts[0][0]
        assert "Farhan prefers fast voice execution" in captured_prompts[0][0]
    finally:
        app_mod.settings.operating_mode = orig_mode


def test_clipboard_start_menu_brave_search_websites_and_subfolders(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    import os
    import subprocess
    import webbrowser

    hotkeys: list[tuple[int, ...]] = []
    typed: list[str] = []
    opened_urls: list[str] = []
    started_paths: list[str] = []
    spawned_cmds: list[list[str]] = []

    monkeypatch.setattr(fast_actor, "_win32_hotkey", lambda *vks: hotkeys.append(vks))
    monkeypatch.setattr(fast_actor, "_win32_type_text", lambda txt: typed.append(txt))
    monkeypatch.setattr(webbrowser, "open", lambda url: opened_urls.append(url) or True)
    monkeypatch.setattr(os, "startfile", lambda p: started_paths.append(str(p)), raising=False)
    monkeypatch.setattr(subprocess, "Popen", lambda cmd, **kw: spawned_cmds.append(list(cmd)) or SimpleNamespace(pid=1))
    monkeypatch.setattr(
        fast_actor,
        "_foreground_window_meta",
        lambda: {
            "hwnd": 101,
            "title": "Untitled - Notepad",
            "process_name": "notepad.exe",
            "class_name": "Notepad",
            "app_name": "notepad",
            "window_rect": [0, 0, 1920, 1080],
            "screen_width": 1920,
            "screen_height": 1080,
            "cursor": [500, 500],
            "visible_windows": [],
        },
    )

    # 1. Clipboard, editing, browser shortcuts, and voice typing
    assert fast_actor.execute_fast_screen_command("copy")["action"] == "copy_text"
    assert (fast_actor._VK_CONTROL, fast_actor._VK_C) in hotkeys
    assert fast_actor.execute_fast_screen_command("paste")["action"] == "paste_text"
    assert (fast_actor._VK_CONTROL, fast_actor._VK_V) in hotkeys
    assert fast_actor.execute_fast_screen_command("cut this")["action"] == "cut_text"
    assert (fast_actor._VK_CONTROL, fast_actor._VK_X) in hotkeys
    assert fast_actor.execute_fast_screen_command("select all")["action"] == "select_all"
    assert (fast_actor._VK_CONTROL, fast_actor._VK_A) in hotkeys
    assert fast_actor.execute_fast_screen_command("undo")["action"] == "undo"
    assert fast_actor.execute_fast_screen_command("redo")["action"] == "redo"
    assert fast_actor.execute_fast_screen_command("open a new tab")["action"] == "new_tab"
    assert (fast_actor._VK_CONTROL, fast_actor._VK_T) in hotkeys
    assert fast_actor.execute_fast_screen_command("refresh the page")["action"] == "refresh_page"
    assert fast_actor.execute_fast_screen_command("type hello world")["action"] == "type_text"
    assert "hello world" in typed

    # 2. Start Menu open, search, and Start Menu app indexing (skipping uninstallers)
    assert fast_actor.execute_fast_screen_command("open start menu")["action"] == "open_start_menu"
    assert (fast_actor._VK_LWIN,) in hotkeys
    sm_search = fast_actor.execute_fast_screen_command("search start menu for spotify")
    assert sm_search["action"] == "start_menu_search"
    assert "spotify" in typed

    sample_entries = [
        {"name": "Uninstall Spotify", "kind": "lnk", "target": r"C:\Apps\uninst.lnk"},
        {"name": "Spotify", "kind": "uwp", "target": "SpotifyAB.SpotifyMusic!Spotify"},
        {"name": "Obsidian", "kind": "lnk", "target": r"C:\Users\Public\Obsidian.lnk"},
    ]
    assert fast_actor._find_start_menu_app("spotify", entries=sample_entries)["kind"] == "uwp"
    monkeypatch.setattr(fast_actor, "_index_windows_start_apps", lambda force=False: sample_entries)

    res_uwp = fast_actor.execute_fast_screen_command("open Spotify")
    assert res_uwp["action"] == "launch_start_app"
    assert any("shell:AppsFolder\\SpotifyAB.SpotifyMusic!Spotify" in " ".join(c) for c in spawned_cmds)

    res_lnk = fast_actor.execute_fast_screen_command("open Obsidian")
    assert res_lnk["action"] == "launch_start_app"
    assert r"C:\Users\Public\Obsidian.lnk" in started_paths

    # 3. Brave web searches & arbitrary websites (including natural spoken variants from live logs)
    res_search = fast_actor.execute_fast_screen_command("search for python asyncio")
    assert res_search["action"] == "brave_search"
    assert "search.brave.com/search?q=python+asyncio" in opened_urls[-1]

    res_brave_search = fast_actor.execute_fast_screen_command("open Brave and search for rust tutorials")
    assert res_brave_search["action"] == "brave_search"
    assert "search.brave.com/search?q=rust+tutorials" in opened_urls[-1]

    res_search_gh = fast_actor.execute_fast_screen_command("Search for GitHub. up")
    assert res_search_gh["action"] == "brave_search"
    assert "search.brave.com/search?q=github" in opened_urls[-1]

    res_site_gh1 = fast_actor.execute_fast_screen_command("You'll open my GitHub")
    assert res_site_gh1["action"] == "open_site"
    assert opened_urls[-1] == "https://github.com"

    res_site_gh2 = fast_actor.execute_fast_screen_command("First open my GitHub in Brave")
    assert res_site_gh2["action"] == "open_site"
    assert opened_urls[-1] == "https://github.com"

    res_site_gh3 = fast_actor.execute_fast_screen_command("Open GitHub. We'll be right back up")
    assert res_site_gh3["action"] == "open_site"
    assert opened_urls[-1] == "https://github.com"

    res_site_yt1 = fast_actor.execute_fast_screen_command("Open YouTube again")
    assert res_site_yt1["action"] == "open_site"
    assert opened_urls[-1] == "https://www.youtube.com"

    res_site_yt2 = fast_actor.execute_fast_screen_command("Open YouTube. to be able to do it")
    assert res_site_yt2["action"] == "open_site"
    assert opened_urls[-1] == "https://www.youtube.com"

    monkeypatch.setattr(fast_actor, "_launch_local_app", lambda name: name)
    res_anti = fast_actor.execute_fast_screen_command("Open, Antigravity. We'll see you in the next one")
    assert res_anti["handled_fast"] is True

    monkeypatch.setattr(
        fast_actor,
        "_collect_window_tabs",
        lambda hwnd, limit=40: [{"name": "YouTube", "control_type": "TabItem", "center": [200, 18], "rect": [150, 4, 250, 32]}],
    )
    res_yt_tab = fast_actor.execute_fast_screen_command("Open YouTube's tab again")
    assert res_yt_tab["action"] == "switch_tab"

    res_site_spoken = fast_actor.execute_fast_screen_command("open reddit dot com")
    assert res_site_spoken["action"] == "open_site"
    assert opened_urls[-1] == "https://reddit.com"

    res_site_domain = fast_actor.execute_fast_screen_command("open website wikipedia.org")
    assert res_site_domain["action"] == "navigate_url"
    assert opened_urls[-1] == "https://wikipedia.org"

    res_site_known = fast_actor.execute_fast_screen_command("open chatgpt")
    assert res_site_known["action"] == "open_site"
    assert opened_urls[-1] == "https://chatgpt.com"

    # 4. Custom subfolder lookup
    proj_dir = tmp_path / "CustomProject"
    proj_dir.mkdir()
    monkeypatch.setattr(
        fast_actor,
        "_resolve_known_folder",
        lambda name, allow_subdir_scan=False: ("CustomProject", str(proj_dir)) if allow_subdir_scan and "customproject" in name else None,
    )
    res_sub = fast_actor.execute_fast_screen_command("open CustomProject folder")
    assert res_sub["action"] == "open_folder"
    assert str(proj_dir) in started_paths


@pytest.mark.asyncio
async def test_realtime_research_clipboard_and_screen_summarization(monkeypatch: pytest.MonkeyPatch) -> None:
    import httpx
    from sunday.api.routers.intelligence import voice_fast_assist
    from sunday.browser.network_guard import BrowserNetworkGuard

    app_mod = importlib.import_module("sunday.api.app")
    saved_turns: list[dict] = []

    class _StubGateway:
        async def generate(self, prompt: str, **kwargs):
            if "clipboard" in prompt.lower():
                return SimpleNamespace(text="Your copied text explains Faster-Whisper INT8 quantization.")
            if "Summarize the main content" in prompt:
                return SimpleNamespace(text="You are viewing Brave Browser reading documentation on quantum gates.")
            return SimpleNamespace(text="Quantum computing uses qubits in superposition and entanglement to perform parallel computation.")

    class _StubMemoryBridge:
        async def prepare_conversation_context(self, **kwargs):
            return {"memory_active": True, "profile_summary": "", "recalled_memories": []}

        async def process_conversation_turn_async(self, **kwargs):
            saved_turns.append(kwargs)

    class _FakeResp:
        def __init__(self, payload: dict, status_code: int = 200) -> None:
            self._payload = payload
            self.status_code = status_code

        def json(self):
            return self._payload

    class _FakeAsyncClient:
        def __init__(self, *a, **kw) -> None:
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def get(self, url: str, params=None):
            if "api.duckduckgo.com" in url:
                return _FakeResp({
                    "Heading": "Quantum computing",
                    "AbstractText": "Quantum computing uses quantum-mechanical phenomena such as superposition.",
                    "AbstractSource": "Wikipedia",
                    "AbstractURL": "https://en.wikipedia.org/wiki/Quantum_computing",
                    "RelatedTopics": [],
                })
            if "w/api.php" in url:
                return _FakeResp({"query": {"search": [{"title": "Quantum computing"}]}})
            return _FakeResp({
                "title": "Quantum computing",
                "extract": "A quantum computer exploits qubits and entanglement for computation.",
                "content_urls": {"desktop": {"page": "https://en.wikipedia.org/wiki/Quantum_computing"}},
            })

    monkeypatch.setattr(app_mod, "get_model_gateway", lambda: _StubGateway())
    monkeypatch.setattr(app_mod, "get_memory_bridge", lambda: _StubMemoryBridge())
    monkeypatch.setattr(httpx, "AsyncClient", _FakeAsyncClient)
    monkeypatch.setattr(BrowserNetworkGuard, "is_offline_locked", classmethod(lambda cls: False))
    monkeypatch.setattr(
        "sunday.desktop.fast_actor.get_clipboard_text",
        lambda: "Faster-Whisper runs INT8 quantized inference locally on CPU.",
    )
    monkeypatch.setattr(
        fast_actor,
        "capture_fast_screen_context",
        lambda include_screenshot_b64=True, include_controls=True: {
            "window_title": "Quantum Gates - Brave",
            "process_name": "brave.exe",
            "app_name": "Brave Browser",
            "screen_width": 1920,
            "screen_height": 1080,
            "visible_windows": ["Quantum Gates - Brave"],
            "tabs": [],
            "controls": [],
            "screenshot_b64": None,
            "capture_ms": 5.0,
        },
    )

    auth = SimpleNamespace(name="desktop")

    # 1. Real-time web research
    r_res = await voice_fast_assist({"transcript": "Sunday research quantum computing", "include_screen": False}, auth=auth)
    assert r_res["action"] == "realtime_research"
    assert r_res["sources"]
    assert "qubits" in r_res["reply"].lower()

    # 2. Clipboard summarization
    r_clip = await voice_fast_assist({"transcript": "Sunday summarize what I copied", "include_screen": False}, auth=auth)
    assert r_clip["action"] == "summarize_clipboard"
    assert "Faster-Whisper" in r_clip["reply"]

    # 3. Screen/page summarization
    r_scr = await voice_fast_assist({"transcript": "Sunday summarize this page", "include_screen": False}, auth=auth)
    assert r_scr["action"] == "summarize_screen"
    assert "Brave" in r_scr["reply"] or "quantum" in r_scr["reply"].lower()

    # 4. Offline Lock refuses live web research cleanly instead of hallucinating
    monkeypatch.setattr(BrowserNetworkGuard, "is_offline_locked", classmethod(lambda cls: True))
    r_off = await voice_fast_assist({"transcript": "Sunday research fusion energy", "include_screen": False}, auth=auth)
    assert r_off["action"] == "realtime_research"
    assert "Offline Lock" in r_off["reply"]
    assert r_off["sources"] == []

    await __import__("asyncio").sleep(0.02)
    assert len(saved_turns) >= 3


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Win32/winsound test")
@pytest.mark.asyncio
async def test_jarvis_os_media_chained_and_structured_tool_router(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    import os
    import time
    import webbrowser
    from sunday.api.routers.intelligence import voice_fast_assist

    hotkeys: list[tuple[int, ...]] = []
    opened_urls: list[str] = []
    started_paths: list[str] = []
    clicked_pts: list[tuple[int, int, str]] = []
    locked_calls: list[bool] = []

    monkeypatch.setattr(fast_actor, "_win32_hotkey", lambda *vks: hotkeys.append(vks))
    monkeypatch.setattr(webbrowser, "open", lambda url: opened_urls.append(url) or True)
    monkeypatch.setattr(os, "startfile", lambda p: started_paths.append(str(p)), raising=False)
    monkeypatch.setattr(
        fast_actor,
        "_win32_click",
        lambda x, y, button="left", double=False: clicked_pts.append((x, y, button)),
    )
    monkeypatch.setattr(fast_actor, "_launch_local_app", lambda name: name)
    monkeypatch.setattr(
        fast_actor.ctypes.windll.user32,
        "LockWorkStation",
        lambda: locked_calls.append(True) or 1,
        raising=False,
    )
    monkeypatch.setattr(
        fast_actor,
        "_foreground_window_meta",
        lambda: {
            "hwnd": 101,
            "title": "YouTube - Brave",
            "process_name": "brave.exe",
            "class_name": "Chrome_WidgetWin_1",
            "app_name": "Brave Browser",
            "window_rect": [0, 0, 1920, 1080],
            "screen_width": 1920,
            "screen_height": 1080,
            "cursor": [500, 500],
            "visible_windows": [],
        },
    )

    # 1. Jarvis Tier-1 Volume, Media, Snap, Lock, Screenshot (dry_run), & Telemetry
    assert fast_actor.execute_fast_screen_command("turn up the volume")["action"] == "volume_up"
    assert (fast_actor._VK_VOLUME_UP,) in hotkeys
    assert fast_actor.execute_fast_screen_command("mute")["action"] == "volume_mute"
    assert (fast_actor._VK_VOLUME_MUTE,) in hotkeys
    assert fast_actor.execute_fast_screen_command("pause music")["action"] == "media_play_pause"
    assert (fast_actor._VK_MEDIA_PLAY_PAUSE,) in hotkeys
    assert fast_actor.execute_fast_screen_command("next track")["action"] == "media_next"
    assert fast_actor.execute_fast_screen_command("snap left")["action"] == "snap_left"
    assert (fast_actor._VK_LWIN, fast_actor._VK_LEFT) in hotkeys
    assert fast_actor.execute_fast_screen_command("show desktop")["action"] == "show_desktop"
    assert fast_actor.execute_fast_screen_command("lock my screen")["action"] == "lock_screen"
    assert locked_calls == [True]
    assert fast_actor.execute_fast_screen_command("take a screenshot", dry_run=True)["action"] == "take_screenshot"
    assert fast_actor.execute_fast_screen_command("what time is it")["action"] == "time_now"
    assert fast_actor.execute_fast_screen_command("what is today's date")["action"] == "date_now"
    sys_res = fast_actor.execute_fast_screen_command("system status")
    assert sys_res["action"] == "system_status"
    assert sys_res["latency_ms"] < 500.0

    # 2. Multi-step chained voice commands
    hotkeys.clear()
    res_chain1 = fast_actor.execute_fast_screen_command("select all and copy")
    assert res_chain1["action"] == "chained_actions"
    assert res_chain1["steps"] == ["select_all", "copy_text"]
    assert (fast_actor._VK_CONTROL, fast_actor._VK_A) in hotkeys
    assert (fast_actor._VK_CONTROL, fast_actor._VK_C) in hotkeys

    res_chain2 = fast_actor.execute_fast_screen_command("open Brave and then go to GitHub")
    assert res_chain2["action"] == "chained_actions"
    assert res_chain2["steps"] == ["launch_app", "navigate_url"]
    assert opened_urls[-1] == "https://github.com"

    # 3. Tier-2 LLM Structured Tool-Calling Router in voice_fast_assist
    app_mod = importlib.import_module("sunday.api.app")
    tab_entries = [{"name": "July 2025", "control_type": "TabItem", "center": [350, 20], "rect": [300, 4, 400, 34]}]
    monkeypatch.setattr(fast_actor, "_collect_window_tabs", lambda hwnd, limit=40: tab_entries)
    monkeypatch.setattr(
        fast_actor,
        "capture_fast_screen_context",
        lambda include_screenshot_b64=True, include_controls=True: {
            "window_title": "YouTube - Brave",
            "process_name": "brave.exe",
            "app_name": "Brave Browser",
            "screen_width": 1920,
            "screen_height": 1080,
            "visible_windows": ["YouTube - Brave"],
            "tabs": tab_entries,
            "controls": tab_entries,
            "screenshot_b64": None,
            "capture_ms": 4.0,
        },
    )

    class _ToolStubGateway:
        async def generate(self, prompt: str, **kwargs):
            low = prompt.lower()
            if "valid tools:" in low:
                if "pull up the downloads" in low:
                    return SimpleNamespace(text='{"tool": "open_folder", "arg": "downloads", "extra": ""}')
                if "july 2025" in low:
                    return SimpleNamespace(text='{"tool": "switch_tab", "arg": "July 2025", "extra": ""}')
                return SimpleNamespace(text='{"tool": "none"}')
            return SimpleNamespace(text="You are viewing YouTube in Brave Browser.")

    monkeypatch.setattr(app_mod, "get_model_gateway", lambda: _ToolStubGateway())
    auth = SimpleNamespace(name="desktop")

    r_tool_folder = await voice_fast_assist(
        {"transcript": "Sunday could you pull up the downloads directory for me", "include_screen": False},
        auth=auth,
    )
    assert r_tool_folder["action"] == "tool_open_folder"
    assert started_paths and started_paths[-1].lower().endswith("downloads")

    r_tool_tab = await voice_fast_assist(
        {"transcript": "Sunday jump over to the July 2025 article tab", "include_screen": False},
        auth=auth,
    )
    assert r_tool_tab["action"] == "tool_switch_tab"
    assert (350, 20, "left") in clicked_pts

    r_fallback_qa = await voice_fast_assist(
        {"transcript": "Sunday tell me about this tab", "include_screen": False},
        auth=auth,
    )
    assert r_fallback_qa["action"] == "screen_answer"
    assert "Brave" in r_fallback_qa["reply"]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Win32/winsound test")
def test_new_log_regressions_phonetic_close_youtube_search_and_video_clicks(monkeypatch: pytest.MonkeyPatch) -> None:
    import webbrowser
    from sunday.voice.whistle import WhistleService

    clicked_pts: list[tuple[int, int, str]] = []
    hotkeys: list[tuple[int, ...]] = []
    opened_urls: list[str] = []
    posted_closes: list[tuple[int, int]] = []

    monkeypatch.setattr(
        fast_actor,
        "_win32_click",
        lambda x, y, button="left", double=False: clicked_pts.append((x, y, button)),
    )
    monkeypatch.setattr(fast_actor, "_win32_hotkey", lambda *vks: hotkeys.append(vks))
    monkeypatch.setattr(webbrowser, "open", lambda url: opened_urls.append(url) or True)
    monkeypatch.setattr(fast_actor, "_force_foreground_window", lambda hwnd: None)
    monkeypatch.setattr(
        fast_actor.ctypes.windll.user32,
        "PostMessageW",
        lambda hwnd, msg, wp, lp: posted_closes.append((int(hwnd), int(msg))) or 1,
        raising=False,
    )

    fake_windows = [
        {
            "hwnd": 202,
            "title": "avengers doomsday trailer - YouTube - Brave",
            "process_name": "brave.exe",
            "class_name": "Chrome_WidgetWin_1",
            "app_name": "Brave Browser",
            "minimized": False,
        },
        {
            "hwnd": 303,
            "title": "Home",
            "process_name": "explorer.exe",
            "class_name": "CabinetWClass",
            "app_name": "File Explorer",
            "minimized": False,
        },
    ]
    yt_controls = [
        {"name": "Skip navigation", "control_type": "Button", "center": [80, 95], "rect": [20, 80, 140, 110]},
        {"name": "YouTube Home", "control_type": "Hyperlink", "center": [120, 95], "rect": [90, 80, 180, 110]},
        {"name": "Home", "control_type": "Hyperlink", "center": [60, 200], "rect": [10, 180, 110, 220]},
        {"name": "Shorts", "control_type": "Hyperlink", "center": [60, 250], "rect": [10, 230, 110, 270]},
        {
            "name": "Avengers: Doomsday - Official Doctor Doom Teaser Trailer (2026)",
            "control_type": "Hyperlink",
            "center": [650, 320],
            "rect": [360, 260, 940, 380],
        },
        {
            "name": "Avengers Doomsday Final Trailer Breakdown & Easter Eggs by New Rockstars",
            "control_type": "Hyperlink",
            "center": [650, 560],
            "rect": [360, 500, 940, 620],
        },
    ]
    monkeypatch.setattr(
        fast_actor,
        "_foreground_window_meta",
        lambda: {
            "hwnd": 202,
            "title": "avengers doomsday trailer - YouTube - Brave",
            "process_name": "brave.exe",
            "class_name": "Chrome_WidgetWin_1",
            "app_name": "Brave Browser",
            "window_rect": [0, 0, 1920, 1080],
            "screen_width": 1920,
            "screen_height": 1080,
            "cursor": [500, 500],
            "visible_windows": fake_windows,
        },
    )
    monkeypatch.setattr(fast_actor, "_collect_foreground_uia_controls", lambda hwnd, limit=250: yt_controls)
    monkeypatch.setattr(fast_actor, "_find_start_menu_app", lambda target: None)

    # 1. Whisper outro hallucination filtered
    assert WhistleService._is_hallucination("Have a good one.") is True
    assert fast_actor._clean_wake_transcript("Closest tab. Have a good one") == "Closest tab"

    # 2. Phonetic STT mishears of close window & close tab
    r_clothes = fast_actor.execute_fast_screen_command("Clothes, File Explorer")
    assert r_clothes["handled_fast"] is True
    assert r_clothes["action"] == "close_window"
    assert (303, fast_actor._WM_CLOSE) in posted_closes

    r_closest = fast_actor.execute_fast_screen_command("Closest tab. Have a good one")
    assert r_closest["handled_fast"] is True
    assert r_closest["action"] == "close_tab"

    r_desktop2 = fast_actor.execute_fast_screen_command("Close desktop 2")
    assert r_desktop2["handled_fast"] is True
    assert r_desktop2["action"] == "close_tab"
    assert (fast_actor._VK_CONTROL, fast_actor._VK_W) in hotkeys

    # 3. "Can you search for <X> on YouTube?" routes to youtube_search
    r_yt_search = fast_actor.execute_fast_screen_command("Can you search for Avengers Doomsday trailer on YouTube?")
    assert r_yt_search["handled_fast"] is True
    assert r_yt_search["action"] == "youtube_search"
    assert r_yt_search["target"] == "avengers doomsday trailer"
    assert "youtube.com/results?search_query=avengers+doomsday+trailer" in opened_urls[-1]

    # 4. Positional link/video clicking skips nav chrome ("Home", "Shorts", header)
    r_first_link = fast_actor.execute_fast_screen_command("Click on the first link")
    assert r_first_link["handled_fast"] is True
    assert r_first_link["action"] == "tap_uia_control"
    assert "Official Doctor Doom Teaser Trailer" in r_first_link["target"]
    assert clicked_pts[-1] == (650, 320, "left")

    r_first_vid = fast_actor.execute_fast_screen_command("Open the first video")
    assert r_first_vid["handled_fast"] is True
    assert r_first_vid["action"] == "tap_uia_control"
    assert clicked_pts[-1] == (650, 320, "left")

    # 5. Token-overlap fuzzy matching clicks long YouTube Hyperlink titles
    r_breakdown = fast_actor.execute_fast_screen_command("Click on Fine and Trailer Breakdown")
    assert r_breakdown["handled_fast"] is True
    assert r_breakdown["action"] == "tap_uia_control"
    assert "Final Trailer Breakdown" in r_breakdown["target"]
    assert clicked_pts[-1] == (650, 560, "left")

    r_open_doc = fast_actor.execute_fast_screen_command("Open Doctor doomsday video")
    assert r_open_doc["handled_fast"] is True
    assert r_open_doc["action"] == "tap_uia_control"
    assert "Official Doctor Doom Teaser Trailer" in r_open_doc["target"]
    assert clicked_pts[-1] == (650, 320, "left")


def test_always_on_toggle_persists_and_terminates_wake_features(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    import json
    from sunday.voice import VoiceSessionManager, voice_session_manager

    cfg_file = tmp_path / "wake_config.json"
    monkeypatch.setenv("SUNDAY_WAKE_CONFIG_FILE", str(cfg_file))

    app_mod = importlib.import_module("sunday.api.app")
    token_store._tokens.clear()
    auth_rate_limiter.clear()
    tok = token_store.generate_token("desktop", scope="desktop")
    headers = {"Authorization": f"Bearer {tok}"}

    autostart_calls: list[bool] = []
    stop_calls: list[bool] = []
    start_calls: list[bool] = []
    fake_mon = SimpleNamespace(
        _running=True,
        stop=lambda: (stop_calls.append(True), setattr(fake_mon, "_running", False)),
        start=lambda: (start_calls.append(True), setattr(fake_mon, "_running", True)) or True,
        get_events_since=lambda since=0: {
            "running": fake_mon._running,
            "awake": False,
            "speaking": False,
            "idle_timeout_seconds": 5.0,
            "latest_seq": 0,
            "level": 0.0,
            "events": [],
        },
        activate_listening=lambda *a, **kw: {"active": True, "running": fake_mon._running},
        deactivate_listening=lambda: {"active": False, "running": fake_mon._running},
    )
    monkeypatch.setattr(fast_actor, "get_host_wake_monitor", lambda: fake_mon)
    monkeypatch.setattr(fast_actor, "set_windows_autostart_registry", lambda en: autostart_calls.append(bool(en)) or bool(en))
    monkeypatch.setattr(fast_actor, "get_windows_autostart_enabled", lambda: bool(autostart_calls[-1]) if autostart_calls else True)

    orig_cfg = dict(voice_session_manager._wake_config)
    try:
        voice_session_manager.mark_desktop_authenticated()
        client = TestClient(app_mod.app)

        # Turn Always-On OFF -> stops wake monitor, removes startup autostart, persists to file, blocks wake endpoints
        r_off = client.post("/voice/wake-config", json={"always_on": False}, headers=headers)
        assert r_off.status_code == 200
        b_off = r_off.json()
        assert b_off["always_on"] is False
        assert b_off["enabled"] is False
        assert b_off["wake_monitor_running"] is False
        assert b_off["windows_autostart_registered"] is False
        assert stop_calls == [True]
        assert autostart_calls[-1] is False

        persisted = json.loads(cfg_file.read_text(encoding="utf-8"))
        assert persisted["enabled"] is False
        assert persisted["always_on"] is False
        assert persisted["autostart_windows"] is False

        # Simulating restart: fresh VoiceSessionManager loads persisted disabled state and won't auto-enable
        fresh_mgr = VoiceSessionManager()
        assert fresh_mgr.get_wake_config()["enabled"] is False
        assert fresh_mgr.get_wake_config()["always_on"] is False

        ev_off = client.get("/voice/wake-events?since=0").json()
        assert ev_off["always_on"] is False
        assert ev_off["running"] is False

        act_off = client.post("/voice/wake-activate", json={"active": True}).json()
        assert act_off["active"] is False
        assert act_off["always_on"] is False

        fa_off = client.post("/voice/fast-assist", json={"transcript": "Sunday open Brave"}).json()
        assert fa_off["action"] == "always_on_disabled"
        assert fa_off["dismiss_orb"] is True
        assert fa_off["always_on"] is False

        # Turn Always-On ON again -> starts monitor, restores autostart, persists enabled state
        r_on = client.post("/voice/wake-config", json={"always_on": True}, headers=headers)
        assert r_on.status_code == 200
        b_on = r_on.json()
        assert b_on["always_on"] is True
        assert b_on["enabled"] is True
        assert b_on["wake_monitor_running"] is True
        assert b_on["windows_autostart_registered"] is True
        assert start_calls == [True]
        assert autostart_calls[-1] is True

        persisted_on = json.loads(cfg_file.read_text(encoding="utf-8"))
        assert persisted_on["enabled"] is True
        assert persisted_on["always_on"] is True
    finally:
        voice_session_manager._wake_config = orig_cfg
        voice_session_manager.clear_desktop_authenticated()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Win32/winsound test")
@pytest.mark.asyncio
async def test_orb_fixes_tabs_minimized_brave_no_approval_and_conversational_qa(monkeypatch: pytest.MonkeyPatch) -> None:
    import subprocess
    import webbrowser
    from sunday.api.routers.intelligence import voice_fast_assist

    app_mod = importlib.import_module("sunday.api.app")
    hotkeys: list[tuple[int, ...]] = []
    shown_windows: list[tuple[int, int]] = []
    forced_hwnds: list[int] = []
    posted_closes: list[tuple[int, int]] = []
    spawned_cmds: list[list[str]] = []

    monkeypatch.setattr(fast_actor, "_win32_hotkey", lambda *vks: hotkeys.append(vks))
    monkeypatch.setattr(fast_actor, "_force_foreground_window", lambda hwnd: forced_hwnds.append(int(hwnd)))
    monkeypatch.setattr(
        fast_actor.ctypes.windll.user32,
        "ShowWindow",
        lambda hwnd, cmd: shown_windows.append((int(hwnd), int(cmd))) or 1,
        raising=False,
    )
    monkeypatch.setattr(
        fast_actor.ctypes.windll.user32,
        "PostMessageW",
        lambda hwnd, msg, wp, lp: posted_closes.append((int(hwnd), int(msg))) or 1,
        raising=False,
    )
    monkeypatch.setattr(subprocess, "Popen", lambda cmd, **kw: spawned_cmds.append(list(cmd)) or SimpleNamespace(pid=1))
    monkeypatch.setattr(webbrowser, "open", lambda url: True)

    fake_windows = [
        {
            "hwnd": 101,
            "title": "Brave Browser integration - Antigravity IDE",
            "process_name": "Antigravity.exe",
            "class_name": "Chrome_WidgetWin_1",
            "app_name": "Antigravity IDE",
            "minimized": False,
            "rect": [0, 0, 1920, 1080],
        },
        {
            "hwnd": 202,
            "title": "YouTube - Brave",
            "process_name": "brave.exe",
            "class_name": "Chrome_WidgetWin_1",
            "app_name": "Brave Browser",
            "minimized": True,
            "rect": None,
        },
    ]
    monkeypatch.setattr(
        fast_actor,
        "_foreground_window_meta",
        lambda include_windows=False: {
            "hwnd": 101,
            "title": "Brave Browser integration - Antigravity IDE",
            "process_name": "Antigravity.exe",
            "class_name": "Chrome_WidgetWin_1",
            "app_name": "Antigravity IDE",
            "window_rect": [0, 0, 1920, 1080],
            "screen_width": 1920,
            "screen_height": 1080,
            "cursor": [500, 500],
            "visible_windows": fake_windows,
        },
    )

    auth = SimpleNamespace(name="desktop")
    orig_mode = app_mod.settings.operating_mode
    orig_autonomy = app_mod.settings.autonomy_mode
    voice_session_manager.reset_session("voice-orb")
    try:
        app_mod.settings.operating_mode = "online"
        app_mod.settings.autonomy_mode = "restricted"

        # 1. Minimizing active tab/window executes minimize_window instead of describing screen
        r_min1 = await voice_fast_assist({"transcript": "Sunday minimize this tab that is open"}, auth=auth)
        assert r_min1["action"] == "minimize_window"
        assert (101, fast_actor._SW_MINIMIZE) in shown_windows

        r_min2 = await voice_fast_assist({"transcript": "minimize the existing open tab", "awake": True}, auth=auth)
        assert r_min2["action"] == "minimize_window"

        # 2. Opening & closing tabs and closing windows do NOT ask for approval
        r_new_tab = await voice_fast_assist({"transcript": "open a tab", "awake": True}, auth=auth)
        assert r_new_tab["action"] == "new_tab"
        assert not r_new_tab.get("requires_approval")
        assert (fast_actor._VK_CONTROL, fast_actor._VK_T) in hotkeys

        for phrase in ("close tab", "close this tab that is open", "close the open tab"):
            r_ct = await voice_fast_assist({"transcript": phrase, "awake": True}, auth=auth)
            assert r_ct["action"] == "close_tab", f"Failed for {phrase!r}: {r_ct}"
            assert not r_ct.get("requires_approval")

        r_close_brave = await voice_fast_assist({"transcript": "close Brave", "awake": True}, auth=auth)
        assert r_close_brave["action"] == "close_window"
        assert not r_close_brave.get("requires_approval")
        assert (202, fast_actor._WM_CLOSE) in posted_closes

        # Read-only mode still blocks mutating actions
        r_ro = await voice_fast_assist(
            {"transcript": "close Brave", "awake": True, "read_only": True},
            auth=auth,
        )
        assert r_ro["action"] == "permission_gated"

        # 3. Opening Brave focuses/restores existing minimized Brave window instead of spawning a new one
        r_open_brave = await voice_fast_assist({"transcript": "open Brave", "awake": True}, auth=auth)
        assert r_open_brave["action"] == "focus_app"
        assert 202 in forced_hwnds
        assert spawned_cmds == []

        # 4. General questions route to conversation_answer (NOT screen capture), pass provider="auto",
        # include rolling history, and NEVER describe the screen if the model fails.
        gateway_calls: list[tuple[str, dict]] = []
        screen_capture_calls: list[bool] = []
        monkeypatch.setattr(
            fast_actor,
            "capture_fast_screen_context",
            lambda **kw: (
                screen_capture_calls.append(True)
                or {
                    "window_title": "YouTube - Brave",
                    "process_name": "brave.exe",
                    "app_name": "Brave Browser",
                    "screen_width": 1920,
                    "screen_height": 1080,
                    "visible_windows": ["YouTube - Brave"],
                    "tabs": [],
                    "controls": [],
                    "screenshot_b64": "ZmFrZV9pbWc=",
                    "capture_ms": 2.0,
                }
            ),
        )

        class _ConvGateway:
            async def generate(self, prompt: str, **kwargs):
                gateway_calls.append((prompt, dict(kwargs)))
                if "images" in kwargs:
                    raise RuntimeError("text-only model rejected images")
                cur_user = prompt.rsplit("User:", 1)[-1].lower()
                if "capital of france" in cur_user:
                    return SimpleNamespace(text="The capital of France is Paris.")
                if "photosynthesis" in cur_user:
                    return SimpleNamespace(text="Photosynthesis is how plants turn sunlight into energy.")
                return SimpleNamespace(text="You are looking at YouTube in Brave.")

        monkeypatch.setattr(app_mod, "get_model_gateway", lambda: _ConvGateway())

        r_q1 = await voice_fast_assist({"transcript": "Sunday what is the capital of France?"}, auth=auth)
        assert r_q1["action"] == "conversation_answer"
        assert r_q1["screen_context"] is None
        assert "Paris" in r_q1["reply"]
        assert screen_capture_calls == []
        assert gateway_calls[-1][1]["provider"] == "auto"
        assert gateway_calls[-1][1]["operating_mode"] == "online"

        r_q2 = await voice_fast_assist(
            {"transcript": "Can you explain how photosynthesis works?", "awake": True},
            auth=auth,
        )
        assert r_q2["action"] == "conversation_answer"
        assert "Photosynthesis" in r_q2["reply"]
        assert "capital of France" in gateway_calls[-1][0]
        assert screen_capture_calls == []

        # "Thanks" while awake is accepted (not dropped as background filler)
        r_thx = await voice_fast_assist({"transcript": "thanks", "awake": True}, auth=auth)
        assert r_thx["action"] == "conversation_answer"

        # Screen query retries without images if multimodal fails
        r_scr = await voice_fast_assist({"transcript": "what is on my screen?", "awake": True}, auth=auth)
        assert r_scr["action"] == "screen_answer"
        assert "YouTube in Brave" in r_scr["reply"]
        assert len(screen_capture_calls) == 1

        # If gateway fails completely on general question, NEVER describe the screen
        class _BrokenGateway:
            async def generate(self, prompt: str, **kwargs):
                raise RuntimeError("upstream down")

        monkeypatch.setattr(app_mod, "get_model_gateway", lambda: _BrokenGateway())
        r_fail = await voice_fast_assist({"transcript": "Sunday how far is the moon?"}, auth=auth)
        assert r_fail["action"] == "conversation_answer"
        assert "looking at" not in r_fail["reply"].lower()
        assert "screen" not in r_fail["reply"].lower()

        # 5. Post-TTS echo suppression stops blocking real commands like "open Brave" after TTS ends
        mon = fast_actor.HostWakeMonitor()
        with mon._lock:
            mon._last_spoken_text = "Opening Brave."
            mon._last_spoken_at = 1000.0
            mon._tts_playing = False
            mon._tts_until = 0.0
        assert mon._is_self_echo("open Brave", now_ts=1002.5) is False
    finally:
        app_mod.settings.operating_mode = orig_mode
        app_mod.settings.autonomy_mode = orig_autonomy
        voice_session_manager.reset_session("voice-orb")


@pytest.mark.asyncio
async def test_living_assistant_visual_click_central_memory_and_planner(monkeypatch: pytest.MonkeyPatch) -> None:
    from sunday.api.routers.intelligence import voice_fast_assist
    from sunday.vision.contracts import VisualElementCandidate
    from sunday.vision.coordinates import build_bounding_box

    app_mod = importlib.import_module("sunday.api.app")
    clicked_pts: list[tuple[int, int, str, bool]] = []
    memory_edits: list[dict] = []
    captured_prompts: list[str] = []

    monkeypatch.setattr(
        fast_actor,
        "_win32_click",
        lambda x, y, button="left", double=False: clicked_pts.append((int(x), int(y), button, bool(double))),
    )
    monkeypatch.setattr(
        fast_actor,
        "_foreground_window_meta",
        lambda include_windows=False: {
            "hwnd": 202,
            "title": "YouTube - Brave",
            "process_name": "brave.exe",
            "class_name": "Chrome_WidgetWin_1",
            "app_name": "Brave Browser",
            "window_rect": [0, 0, 1920, 1080],
            "screen_width": 1920,
            "screen_height": 1080,
            "cursor": [500, 500],
            "visible_windows": [
                {
                    "hwnd": 202,
                    "title": "YouTube - Brave",
                    "process_name": "brave.exe",
                    "class_name": "Chrome_WidgetWin_1",
                    "app_name": "Brave Browser",
                    "minimized": False,
                    "rect": [0, 0, 1920, 1080],
                }
            ],
        },
    )
    monkeypatch.setattr(fast_actor, "_collect_foreground_uia_controls", lambda hwnd, limit=320: [])
    monkeypatch.setattr(fast_actor, "_collect_window_tabs", lambda hwnd, limit=12: [{"name": "YouTube", "control_type": "TabItem", "center": [200, 18], "rect": [150, 0, 250, 32]}])
    monkeypatch.setattr(
        fast_actor,
        "capture_fast_screen_context",
        lambda **kw: {
            "window_title": "YouTube - Brave",
            "process_name": "brave.exe",
            "app_name": "Brave Browser",
            "hwnd": 202,
            "screen_width": 1920,
            "screen_height": 1080,
            "image_width": 1920,
            "image_height": 1080,
            "crop_origin": [0, 0],
            "visible_windows": ["YouTube - Brave"],
            "tabs": [],
            "controls": [],
            "screenshot_b64": "ZmFrZV9zY3JlZW5zaG90",
            "capture_ms": 3.0,
        },
    )
    monkeypatch.setattr(fast_actor, "extract_screen_ocr_items", lambda b64, w, h, sid="fast": [])

    from sunday.vision.service import VisualPerceptionService

    async def _fake_ground_element(self, args, ctx=None):
        bbox = build_bounding_box(800, 600, 920, 650, image_width=1920, image_height=1080)
        cand = VisualElementCandidate(
            candidate_id="vis_1",
            element_type="button",
            description=args.query,
            bbox=bbox,
            center_norm=[0.4479, 0.5787],
            center_screen_px=[860, 625],
            confidence=0.92,
            source_method="vlm_qwen2vl+ocr",
            actionable=True,
        )
        return SimpleNamespace(actionable=True, best_candidate=cand, candidates=[cand], refusal_reason=None)

    monkeypatch.setattr(VisualPerceptionService, "ground_element", _fake_ground_element)

    class _LivingMemoryBridge:
        async def execute_self_edit(self, **kwargs):
            memory_edits.append(kwargs)
            return {"id": "mem-1", "content": kwargs.get("content")}

        async def prepare_conversation_context(self, **kwargs):
            return {
                "memory_active": True,
                "profile_summary": "Name: Farhan. Likes lo-fi music.",
                "core_blocks_text": "Old unrelated block",
                "recalled_memories": [SimpleNamespace(content="Farhan's favorite music is lo-fi.")],
                "persisted_history": [
                    {"role": "user", "content": "What language is Sunday written in?"},
                    {"role": "assistant", "content": "Sunday is built with Python, TypeScript, and Rust."},
                ],
                "emotional_assessment": {"tone": "neutral"},
            }

        async def process_conversation_turn_async(self, **kwargs):
            return {"stored_ids": []}

    class _LivingGateway:
        async def generate(self, prompt: str, **kwargs):
            captured_prompts.append(prompt)
            if "valid tools:" in prompt.lower():
                return SimpleNamespace(text='{"tool": "visual_click", "arg": "Watch Later icon", "extra": ""}')
            return SimpleNamespace(text="Hi Farhan, you mentioned lo-fi music and earlier we talked about Python and Rust.")

    monkeypatch.setattr(app_mod, "get_memory_bridge", lambda: _LivingMemoryBridge())
    monkeypatch.setattr(app_mod, "get_model_gateway", lambda: _LivingGateway())

    auth = SimpleNamespace(name="desktop")
    orig_mode = app_mod.settings.operating_mode
    voice_session_manager.reset_session("voice-orb")
    try:
        app_mod.settings.operating_mode = "online"

        # 1. Explicit click falls back to OCR+VLM visual grounding when UIA has no controls
        r_skip = await voice_fast_assist({"transcript": "Sunday click the skip ad button"}, auth=auth)
        assert r_skip["action"] == "visual_click"
        assert clicked_pts[-1] == (860, 625, "left", False)

        # 2. "click play" uses visual grounding to click the exact Play button
        r_play = await voice_fast_assist({"transcript": "Sunday click play"}, auth=auth)
        assert r_play["action"] == "visual_click"
        assert clicked_pts[-1] == (860, 625, "left", False)

        # 3. "remember that ..." persists durably into Central Memory
        r_rem = await voice_fast_assist({"transcript": "Sunday remember that my favorite music is lo-fi"}, auth=auth)
        assert r_rem["action"] == "memory_saved"
        assert r_rem["persisted_to_central_memory"] is True
        assert any(m.get("action") == "archival_insert" and "lo-fi" in str(m.get("content")) for m in memory_edits)

        # 4. General conversation hydrates profile_summary + cross-restart persisted_history when rolling history is empty
        voice_session_manager.reset_session("voice-orb")
        r_conv = await voice_fast_assist({"transcript": "Sunday what did we talk about earlier and what do I like?"}, auth=auth)
        assert r_conv["action"] == "conversation_answer"
        assert "Farhan" in r_conv["reply"]
        conv_prompt = captured_prompts[-1]
        assert "Name: Farhan. Likes lo-fi music." in conv_prompt
        assert "Sunday is built with Python, TypeScript, and Rust." in conv_prompt

        # 5. Tier-2 planner dispatches visual_click with enriched screen context
        r_plan = await voice_fast_assist({"transcript": "Sunday can you toggle the Watch Later icon over there", "awake": True}, auth=auth)
        assert r_plan["action"] == "tool_visual_click"
        assert clicked_pts[-1] == (860, 625, "left", False)
    finally:
        app_mod.settings.operating_mode = orig_mode
        voice_session_manager.reset_session("voice-orb")


@pytest.mark.asyncio
async def test_auto_deepseek_routing_vision_fallback_and_local_switch(monkeypatch):
    """Auto mode pins DeepSeek for text while auto-routing vision queries, and switches cleanly to local mode."""
    from types import SimpleNamespace
    import importlib
    from sunday.api.routers.intelligence import voice_fast_assist
    from sunday.desktop import fast_actor
    from sunday.intelligence.model_catalog import (
        HealthStatus,
        ModelCapability,
        ModelCatalog,
        ModelEntry,
        ModelHealth,
    )
    from sunday.intelligence.modes import OperatingMode
    from sunday.intelligence.router import ModelRouter, RoutingPreferences
    from sunday.voice import voice_session_manager

    app_mod = importlib.import_module("sunday.api.app")

    # 1. Verify put_modes toggles auto -> DeepSeek and local -> Ollama
    orig_mode_cfg = app_mod.settings.operating_mode
    try:
        from sunday.intelligence.credentials import CredentialResolver
        from sunday.intelligence.model_gateway import ModelGateway

        test_gw = ModelGateway()
        monkeypatch.setattr(
            CredentialResolver,
            "has_api_key",
            classmethod(lambda cls, prov: prov in {"deepseek", "gemini", "grok"}),
        )
        test_gw.credential_resolver.has_api_key = lambda prov: prov in {"deepseek", "gemini", "grok"}  # type: ignore[method-assign]
        test_gw.sync_deepseek_models("deepseek-chat")
        test_gw.sync_gemini_models()
        monkeypatch.setattr(app_mod, "get_model_gateway", lambda: test_gw)
        monkeypatch.setattr(app_mod, "_save_runtime_routing_state", lambda gw=None: None)

        auth = SimpleNamespace(name="desktop")
        res_auto = await app_mod.put_modes({"mode": "auto"}, auth=auth)
        assert res_auto["mode"] == "auto"
        assert test_gw.preferences.preferred_provider == "deepseek"
        assert test_gw.preferences.preferred_model == "deepseek-chat"
        assert test_gw.preferences.prefer_local is False
        assert test_gw.preferences.allow_cloud_fallback is True

        res_local = await app_mod.put_modes({"mode": "local"}, auth=auth)
        assert res_local["mode"] == "local"
        assert test_gw.preferences.prefer_local is True
        assert test_gw.preferences.allow_cloud_fallback is False
        assert test_gw.preferences.preferred_provider == "ollama"

        # 2. Verify ModelRouter picks DeepSeek for plain text in AUTO even with local Ollama present,
        # and picks Gemini Vision when Vision capability is requested.
        catalog = ModelCatalog()
        catalog.register(
            ModelEntry(
                id="ollama:qwen3:8b",
                name="qwen3:8b",
                provider="ollama",
                capabilities=[ModelCapability.TEXT_GENERATION],
                is_local=True,
                health=ModelHealth.HEALTHY,
                health_status=HealthStatus.AVAILABLE,
            )
        )
        catalog.register(
            ModelEntry(
                id="deepseek:deepseek-chat",
                name="deepseek-chat",
                provider="deepseek",
                capabilities=[ModelCapability.TEXT_GENERATION, ModelCapability.CODE],
                is_local=False,
                health=ModelHealth.HEALTHY,
                health_status=HealthStatus.AVAILABLE,
            )
        )
        catalog.register(
            ModelEntry(
                id="gemini:gemini-2.5-flash",
                name="gemini-2.5-flash",
                provider="gemini",
                capabilities=[ModelCapability.TEXT_GENERATION, ModelCapability.VISION],
                is_local=False,
                health=ModelHealth.HEALTHY,
                health_status=HealthStatus.AVAILABLE,
            )
        )
        prefs = RoutingPreferences(
            prefer_local=False,
            allow_cloud_fallback=True,
            preferred_provider="deepseek",
            preferred_model="deepseek-chat",
        )
        router = ModelRouter(
            catalog=catalog,
            registry=test_gw.registry,
            health_monitor=test_gw.health_monitor,
            preferences=prefs,
        )
        chat_decision = router.route("hi tell me a quick joke about Python", operating_mode=OperatingMode.AUTO)
        assert chat_decision.selected_provider == "deepseek"
        vision_decision = router.route(
            "what is shown in this screenshot?",
            operating_mode=OperatingMode.AUTO,
            hints={"category": "vision", "has_images": True},
        )
        assert vision_decision.selected_provider == "gemini"
        assert ModelCapability.VISION in vision_decision.required_capabilities
    finally:
        app_mod.settings.operating_mode = orig_mode_cfg

    # 3. Screen queries attach vision hints + images in both auto and local modes
    captured_calls = []

    class _VisionHintGateway:
        async def generate(self, prompt: str, **kwargs):
            captured_calls.append(kwargs)
            return SimpleNamespace(text="You have Brave open.")

    monkeypatch.setattr(app_mod, "get_memory_bridge", lambda: None)
    monkeypatch.setattr(app_mod, "get_model_gateway", lambda: _VisionHintGateway())
    monkeypatch.setattr(
        fast_actor,
        "capture_fast_screen_context",
        lambda **kwargs: {
            "hwnd": 100,
            "window_title": "Brave Browser",
            "app_name": "Brave",
            "process_name": "brave.exe",
            "tabs": [{"name": "GitHub"}],
            "controls": [],
            "ocr_text": "GitHub",
            "screen_width": 1920,
            "screen_height": 1080,
            "screenshot_b64": "ZmFrZQ==",
            "capture_ms": 2.0,
        },
    )

    orig_mode = app_mod.settings.operating_mode
    voice_session_manager.reset_session("voice-orb")
    try:
        for mode_name in ("auto", "local"):
            app_mod.settings.operating_mode = mode_name
            r = await voice_fast_assist({"transcript": "Sunday what is on my screen?"}, auth=SimpleNamespace(name="desktop"))
            assert r["action"] == "screen_answer"
            last_kw = captured_calls[-1]
            assert last_kw.get("images") == ["ZmFrZQ=="]
            assert last_kw.get("hints") == {"category": "vision", "has_images": True}
    finally:
        app_mod.settings.operating_mode = orig_mode
        voice_session_manager.reset_session("voice-orb")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Win32/winsound test")
@pytest.mark.asyncio
async def test_streaming_tts_cdp_visual_verify_embeddings_and_ws(monkeypatch):
    """Covers sentence-chunked Kokoro TTS, Brave CDP tabs, Observe-Act-Verify retry, CPU embeddings + breaker, and /voice/ws."""
    import base64
    import io
    import json
    import math
    import sys
    import time
    from types import SimpleNamespace
    import httpx
    from PIL import Image, ImageDraw
    from fastapi.testclient import TestClient

    app_mod = importlib.import_module("sunday.api.app")
    from sunday.desktop import fast_actor
    from sunday.desktop.fast_actor import HostWakeMonitor
    from sunday.intelligence.model_gateway import ModelGateway, generate_local_semantic_embeddings
    from sunday.vision.contracts import VisualElementCandidate
    from sunday.vision.coordinates import build_bounding_box
    from sunday.vision.service import VisualPerceptionService

    # 1. Multi-sentence streaming TTS
    chunks = HostWakeMonitor._split_tts_sentences("Sure, opening Brave now. I also found your GitHub tab ready to view.")
    assert len(chunks) == 2

    if sys.platform == "win32":
        import winsound

        mon = HostWakeMonitor()
        for ch in chunks:
            mon._tts_cache[ch] = (b"RIFF\x24\x00\x00\x00WAVEfmt " + b"\x00" * 32, 0.25)
        played = []
        monkeypatch.setattr(
            winsound,
            "PlaySound",
            lambda path, flags=0: played.append((path, flags)),
        )
        assert mon.speak_text(" ".join(chunks), extend_awake=True) is True
        deadline = time.time() + 2.5
        while len(played) < 2 and time.time() < deadline:
            time.sleep(0.03)
        assert len(played) >= 2
        mon.interrupt_speech()

    # 2. Brave CDP tab switch & close
    cdp_actions = []

    class _FakeResp:
        def __init__(self, payload: bytes):
            self._payload = payload

        def read(self):
            return self._payload

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    fake_tabs = [
        {"id": "tab-1", "type": "page", "title": "GitHub Dashboard", "url": "https://github.com/"},
        {"id": "tab-2", "type": "page", "title": "YouTube Music", "url": "https://music.youtube.com/"},
    ]

    def _fake_urlopen(url, timeout=0.3):
        cdp_actions.append(url)
        if url.endswith("/json/list"):
            return _FakeResp(json.dumps(fake_tabs).encode("utf-8"))
        return _FakeResp(b"Target activated")

    import urllib.request

    monkeypatch.setattr(urllib.request, "urlopen", _fake_urlopen)
    monkeypatch.setattr(fast_actor, "_get_visible_windows", lambda meta=None: [{"hwnd": 9001, "title": "Brave", "process_name": "brave.exe", "minimized": False}])
    monkeypatch.setattr(fast_actor, "_force_foreground_window", lambda hwnd: True)
    monkeypatch.setattr(fast_actor, "_foreground_window_meta", lambda: {"hwnd": 9001, "title": "Brave", "process_name": "brave.exe"})

    sw = fast_actor.execute_fast_screen_command("switch to YouTube tab", dry_run=False)
    assert sw["handled_fast"] is True
    assert sw["method"] == "brave_cdp"
    assert any("/json/activate/tab-2" in u for u in cdp_actions)

    cl = fast_actor.execute_fast_screen_command("close the GitHub tab", dry_run=False)
    assert cl["handled_fast"] is True
    assert cl["method"] == "brave_cdp"
    assert any("/json/close/tab-1" in u for u in cdp_actions)

    # 3. Observe-Act-Verify retries candidate 2 when screen dHash does not change after candidate 1
    def _make_img_b64(pattern: int) -> str:
        img = Image.new("RGB", (120, 80), color=(20, 20, 20))
        d = ImageDraw.Draw(img)
        if pattern == 1:
            d.rectangle([10, 10, 50, 40], fill=(240, 240, 240))
        else:
            d.rectangle([5, 5, 115, 75], fill=(220, 180, 40))
            d.line([0, 0, 119, 79], fill=(10, 10, 10), width=5)
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return base64.b64encode(buf.getvalue()).decode("ascii")

    shot_before = _make_img_b64(1)
    shot_changed = _make_img_b64(2)
    click_log = []
    cap_idx = {"n": 0}

    def _fake_capture(**kwargs):
        cap_idx["n"] += 1
        b64 = shot_changed if cap_idx["n"] >= 3 else shot_before
        return {
            "hwnd": 100,
            "window_title": "TestApp",
            "app_name": "TestApp",
            "process_name": "testapp.exe",
            "image_width": 120,
            "image_height": 80,
            "screen_width": 120,
            "screen_height": 80,
            "crop_origin": [0, 0],
            "screenshot_b64": b64,
        }

    monkeypatch.setattr(fast_actor, "_collect_foreground_uia_controls", lambda hwnd, limit=320: [])
    monkeypatch.setattr(fast_actor, "capture_fast_screen_context", _fake_capture)
    monkeypatch.setattr(fast_actor, "extract_screen_ocr_items", lambda b64, w, h, sid="fast": [])
    monkeypatch.setattr(fast_actor, "_win32_click", lambda x, y, button="left", double=False: click_log.append((x, y)))

    async def _two_candidates(self, args, ctx=None):
        c1 = VisualElementCandidate(
            candidate_id="c1",
            element_type="button",
            description="Play",
            bbox=build_bounding_box(10, 10, 30, 30, image_width=120, image_height=80),
            center_norm=[0.16, 0.25],
            center_screen_px=[20, 20],
            confidence=0.80,
            source_method="ocr_match",
            actionable=True,
        )
        c2 = VisualElementCandidate(
            candidate_id="c2",
            element_type="button",
            description="Play",
            bbox=build_bounding_box(60, 40, 80, 60, image_width=120, image_height=80),
            center_norm=[0.58, 0.62],
            center_screen_px=[70, 50],
            confidence=0.72,
            source_method="vlm",
            actionable=True,
        )
        return SimpleNamespace(actionable=True, best_candidate=c1, candidates=[c1, c2], refusal_reason=None)

    monkeypatch.setattr(VisualPerceptionService, "ground_element", _two_candidates)
    vis = await fast_actor.visual_ground_and_click("Play", dry_run=False)
    assert vis["handled_fast"] is True
    assert vis["attempts"] == 2
    assert vis["verified"] is True
    assert click_log == [(20, 20), (70, 50)]

    # 4. Local CPU semantic embeddings + 60s Ollama circuit breaker
    vecs = generate_local_semantic_embeddings(
        ["python async backend server", "fast python backend service", "chocolate cake dessert recipe"],
        dimension=384,
    )
    assert len(vecs) == 3 and len(vecs[0]) == 384

    def _cos(a, b):
        return sum(x * y for x, y in zip(a, b))

    assert _cos(vecs[0], vecs[1]) > _cos(vecs[0], vecs[2])

    gw = ModelGateway()
    gw._is_hermetic_or_test_mode = lambda: False  # type: ignore[method-assign]
    post_calls = {"n": 0}

    async def _fail_post(self, url, **kwargs):
        post_calls["n"] += 1
        raise httpx.ConnectError("connection refused")

    monkeypatch.setattr(httpx.AsyncClient, "post", _fail_post)
    e1 = await gw.embed(["Sunday local memory test"], provider="ollama")
    e2 = await gw.embed(["Sunday local memory test"], provider="ollama")
    assert len(e1) == 1 and len(e1[0]) == 384
    assert e1 == e2
    assert abs(math.sqrt(sum(x * x for x in e1[0])) - 1.0) < 1e-4
    assert post_calls["n"] == 1  # second call short-circuited by 60s breaker

    # 5. WebSocket /voice/ws push receives wake event snapshot
    from sunday.core.security import token_store

    ws_tok = token_store.generate_token("voice-ws-test", scope="desktop")
    ws_mon = HostWakeMonitor()
    ws_mon._running = True
    monkeypatch.setattr(fast_actor, "get_host_wake_monitor", lambda: ws_mon)
    client = TestClient(app_mod.app)
    with client.websocket_connect("/voice/ws?since=0", headers={"Authorization": f"Bearer {ws_tok}"}) as ws:
        initial = ws.receive_json()
        assert initial["running"] is True
        with ws_mon._lock:
            ws_mon._seq += 1
            ws_mon._events.append({"seq": ws_mon._seq, "transcript": "Sunday hello", "awake_at_capture": False})
        ws_mon._notify_state_change()
        pushed = ws.receive_json()
        assert pushed["latest_seq"] >= 1
        assert pushed["events"][-1]["transcript"] == "Sunday hello"


@pytest.mark.asyncio
async def test_screen_query_routes_numbered_items_and_negated_visibility_without_hijacking_math(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sunday.api.routers.intelligence import voice_fast_assist

    app_mod = importlib.import_module("sunday.api.app")
    auth = SimpleNamespace(name="desktop")
    with fast_actor._PREWARM_LOCK:
        fast_actor._PREWARM_CACHE = None
        fast_actor._PREWARM_INFLIGHT = None
    capture_calls: list[bool] = []
    monkeypatch.setattr(
        fast_actor,
        "capture_fast_screen_context",
        lambda **kw: (
            capture_calls.append(True)
            or {
                "window_title": "Worksheet - Brave",
                "process_name": "brave.exe",
                "app_name": "Brave Browser",
                "screen_width": 1920,
                "screen_height": 1080,
                "visible_windows": ["Worksheet - Brave"],
                "tabs": [],
                "controls": [],
                "screenshot_b64": None,
                "capture_ms": 1.0,
            }
        ),
    )

    class _GW:
        async def generate(self, prompt: str, **kwargs):
            return SimpleNamespace(text="24A is answered as 42.")

    monkeypatch.setattr(app_mod, "get_model_gateway", lambda: _GW())

    orig_mode = app_mod.settings.operating_mode
    voice_session_manager.reset_session("voice-orb")
    try:
        app_mod.settings.operating_mode = "local"

        for q in (
            "Can you tell me the answer for 24A?",
            "solve question 12",
            "explain this problem",
            "can you not see my screen?",
        ):
            before = len(capture_calls)
            res = await voice_fast_assist({"transcript": q, "awake": True}, auth=auth)
            assert res["action"] == "screen_answer", f"Expected screen_answer for {q!r}, got {res}"
            assert len(capture_calls) == before + 1

        for q in (
            "what is the capital of France?",
            "Can you explain how photosynthesis works?",
            "solve 2 + 2",
        ):
            before = len(capture_calls)
            res = await voice_fast_assist({"transcript": q, "awake": True}, auth=auth)
            assert res["action"] == "conversation_answer", f"Expected conversation_answer for {q!r}, got {res}"
            assert len(capture_calls) == before
    finally:
        app_mod.settings.operating_mode = orig_mode


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Win32/winsound test")
def test_host_wake_monitor_mic_recovery_and_rate_limited_no_dev_warnings(caplog: pytest.LogCaptureFixture) -> None:
    import ctypes
    import logging
    from typing import Any
    from sunday.desktop.fast_actor import HostWakeMonitor

    class _FakeWinmm:
        def __init__(self) -> None:
            self.devs_calls = 0
            self.prepare_calls = 0
            self.add_calls = 0
            self.close_calls = 0
            self.mon: Any = None

        def waveInGetNumDevs(self) -> int:
            self.devs_calls += 1
            if self.devs_calls <= 3:
                return 0
            return 1

        def waveInOpen(self, p_hwi, dev_id, p_wfx, cb, inst, flags) -> int:
            # Set non-null handle into ctypes.c_void_p via ctypes.cast/memmove not needed if we fill bytes
            ctypes.memmove(p_hwi, ctypes.byref(ctypes.c_void_p(1234)), ctypes.sizeof(ctypes.c_void_p))
            return 0

        def waveInPrepareHeader(self, hwi, p_hdr, sz) -> int:
            self.prepare_calls += 1
            return 0

        def waveInAddBuffer(self, hwi, p_hdr, sz) -> int:
            self.add_calls += 1
            # Trigger WAVERR_UNPREPARED (34) once on first re-queue (9th call), then fail hard on 11th to test clean close
            if self.add_calls == 9:
                # Set WHDR_DONE on hdr so capture loop processes frame next cycle
                return 34
            if self.add_calls == 10:
                if self.mon is not None:
                    self.mon._stop_event.set()
                return 0
            if self.add_calls >= 11:
                if self.mon is not None:
                    self.mon._stop_event.set()
                return 5
            # Mark first buffer done right after start
            hdr = ctypes.cast(p_hdr, ctypes.POINTER(ctypes.c_byte * sz))
            # Instead of struct poking in raw ctypes, rely on initial 8 prepares; mark dwFlags via waveInStart below
            return 0

        def waveInStart(self, hwi) -> int:
            return 0

        def waveInStop(self, hwi) -> int:
            return 0

        def waveInReset(self, hwi) -> int:
            return 0

        def waveInUnprepareHeader(self, hwi, p_hdr, sz) -> int:
            return 0

        def waveInClose(self, hwi) -> int:
            self.close_calls += 1
            return 0

    fake_winmm = _FakeWinmm()
    hdr_ptrs: list[int] = []
    orig_add = fake_winmm.waveInAddBuffer

    def _tracked_add(hwi, p_hdr, sz) -> int:
        addr = ctypes.cast(p_hdr, ctypes.c_void_p).value or 0
        if addr and addr not in hdr_ptrs:
            hdr_ptrs.append(addr)
        rc = orig_add(hwi, p_hdr, sz)
        return rc

    class WAVEHDR_VIEW(ctypes.Structure):
        _fields_ = [
            ("lpData", ctypes.c_char_p),
            ("dwBufferLength", ctypes.c_ulong),
            ("dwBytesRecorded", ctypes.c_ulong),
            ("dwUser", ctypes.c_size_t),
            ("dwFlags", ctypes.c_ulong),
            ("dwLoops", ctypes.c_ulong),
            ("lpNext", ctypes.c_void_p),
            ("reserved", ctypes.c_size_t),
        ]

    def _start_and_mark_done(hwi) -> int:
        if hdr_ptrs:
            view = WAVEHDR_VIEW.from_address(hdr_ptrs[0])
            view.dwBytesRecorded = 0
            view.dwFlags |= 0x00000001
        return 0

    fake_winmm.waveInAddBuffer = _tracked_add  # type: ignore[method-assign]
    fake_winmm.waveInStart = _start_and_mark_done  # type: ignore[method-assign]

    mon = HostWakeMonitor()
    fake_winmm.mon = mon
    # Speed up wait during test
    mon._stop_event.wait = lambda timeout=None: False  # type: ignore[method-assign]

    orig_windll_winmm = ctypes.windll.winmm
    ctypes.windll.winmm = fake_winmm  # type: ignore[attr-defined]
    try:
        with caplog.at_level(logging.WARNING, logger="sunday.wake"):
            mon._listen_loop()
    finally:
        ctypes.windll.winmm = orig_windll_winmm  # type: ignore[attr-defined]

    # 3 consecutive zero-device probes only emit 1 warning (attempt 1) instead of spamming 3 times
    no_dev_warns = [r for r in caplog.records if "waveInGetNumDevs=0" in r.getMessage()]
    assert len(no_dev_warns) == 1
    # 8 initial prepares + 1 re-prepare after rc=34 self-heal
    assert fake_winmm.prepare_calls == 9
    assert fake_winmm.close_calls >= 1


def test_deleted_this_file_stt_tense_slip_matches_delete_selection(monkeypatch: pytest.MonkeyPatch) -> None:
    import sys

    monkeypatch.setattr(
        fast_actor,
        "_foreground_window_meta",
        lambda: {
            "hwnd": 303,
            "title": "Downloads",
            "class_name": "CabinetWClass",
            "process_name": "explorer.exe",
            "screen_width": 1920,
            "screen_height": 1080,
            "cursor": [500, 500],
            "visible_windows": [],
        },
    )
    app_mod_cur = sys.modules.get("sunday.api.app")
    if app_mod_cur is not None and getattr(app_mod_cur, "settings", None) is not None:
        monkeypatch.setattr(app_mod_cur.settings, "autonomy_mode", "restricted")
    monkeypatch.setenv("SUNDAY_AUTONOMY_MODE", "restricted")
    res_restricted = fast_actor.execute_fast_screen_command("deleted this file", dry_run=True)
    assert res_restricted["handled_fast"] is True
    assert res_restricted["action"] == "delete_requires_full_autonomy"

    if app_mod_cur is not None and getattr(app_mod_cur, "settings", None) is not None:
        monkeypatch.setattr(app_mod_cur.settings, "autonomy_mode", "full_autonomy")
    monkeypatch.setenv("SUNDAY_AUTONOMY_MODE", "full_autonomy")
    res_full = fast_actor.execute_fast_screen_command("deleted this file", dry_run=True)
    assert res_full["handled_fast"] is True
    assert res_full["action"] == "delete_selection"



