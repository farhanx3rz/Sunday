from __future__ import annotations

from sunday.desktop.scroll_and_stale_tracker import (
    ScrollAndStaleTracker,
    estimate_vertical_scroll_delta,
)


def test_estimate_vertical_scroll_delta_and_stale_window_switch():
    # Create a distinctive 1D luminance profile and shift content upward by 14 px (scroll down)
    prev = [float((i * 17) % 100) + (60.0 if 60 <= i <= 85 else 0.0) for i in range(160)]
    shift = 14
    curr = [prev[min(len(prev) - 1, i + shift)] for i in range(len(prev))]
    dy = estimate_vertical_scroll_delta(prev, curr)
    assert abs(dy - (-shift)) <= 1

    events = []
    tracker = ScrollAndStaleTracker(poll_interval_s=0.5)
    tracker._active = True
    tracker._hwnd = 1001
    tracker._emit_cb = lambda ev, p: events.append((ev, p))

    # First frame seeds strip; second detects scroll
    assert tracker.evaluate_frame(current_hwnd=1001, curr_strip=prev) is None
    res = tracker.evaluate_frame(current_hwnd=1001, curr_strip=curr)
    assert res is not None and res["event"] == "canvas.scroll_delta"

    # Switching foreground window emits stale_screen with keep_notes=True
    stale = tracker.evaluate_frame(current_hwnd=2002, curr_strip=curr)
    assert stale is not None and stale["event"] == "canvas.stale_screen"
    assert stale["payload"]["keep_notes"] is True
    assert tracker.is_tracking is False


def test_scroll_settle_auto_continue_and_ignore_sunday_hwnd():
    prev = [float((i * 17) % 100) + (60.0 if 60 <= i <= 85 else 0.0) for i in range(180)]
    shift = 28
    scrolled = [prev[min(len(prev) - 1, i + shift)] for i in range(len(prev))]
    scrolled2 = [scrolled[min(len(scrolled) - 1, i + shift)] for i in range(len(scrolled))]
    scrolled3 = [scrolled2[min(len(scrolled2) - 1, i + shift)] for i in range(len(scrolled2))]
    scrolled4 = [scrolled3[min(len(scrolled3) - 1, i + shift)] for i in range(len(scrolled3))]

    events = []
    tracker = ScrollAndStaleTracker(poll_interval_s=0.1)
    tracker._active = True
    tracker._hwnd = 1001
    tracker._auto_continue = True
    tracker._settle_delay_s = 0.7
    tracker._section_threshold_px = 90
    tracker._ignore_hwnd_fn = lambda h: h == 9999
    tracker._emit_cb = lambda ev, p: events.append((ev, p))

    # Seed baseline at t=1.0
    assert tracker.evaluate_frame(current_hwnd=1001, curr_strip=prev, now_ts=1.0) is None
    # Interacting with Sunday's own overlay hwnd (9999) does NOT kill tracking
    assert tracker.evaluate_frame(current_hwnd=9999, curr_strip=prev, now_ts=1.1) is None
    assert tracker.is_tracking is True

    # Four scroll steps cross 90px threshold -> emits scroll_delta + scroll_new_section stale_screen
    tracker.evaluate_frame(current_hwnd=1001, curr_strip=scrolled, now_ts=1.2)
    tracker.evaluate_frame(current_hwnd=1001, curr_strip=scrolled2, now_ts=1.3)
    tracker.evaluate_frame(current_hwnd=1001, curr_strip=scrolled3, now_ts=1.4)
    tracker.evaluate_frame(current_hwnd=1001, curr_strip=scrolled4, now_ts=1.5)
    assert tracker.is_tracking is True
    assert any(ev == "canvas.stale_screen" and p.get("reason") == "scroll_new_section" and p.get("keep_notes") is True for ev, p in events)

    # Still within settle_delay at t=1.9 -> no scroll_settled yet
    assert tracker.evaluate_frame(current_hwnd=1001, curr_strip=scrolled4, now_ts=1.9) is None

    # After settle_delay at t=2.3 -> emits canvas.scroll_settled
    settled = tracker.evaluate_frame(current_hwnd=1001, curr_strip=scrolled4, now_ts=2.3)
    assert settled is not None and settled["event"] == "canvas.scroll_settled"
    assert settled["payload"]["direction"] == "down"

    # Scrolling back to identical reference strip suppresses duplicate scroll_settled
    events.clear()
    tracker._cumulative_dy = -120
    tracker._last_scroll_ts = 3.0
    assert tracker.evaluate_frame(current_hwnd=1001, curr_strip=scrolled4, now_ts=4.0) is None
    assert not any(ev == "canvas.scroll_settled" for ev, _ in events)


def test_instant_large_jump_triggers_stale_and_scroll_settled():
    strip_a = [20.0 if (i // 20) % 2 == 0 else 220.0 for i in range(180)]
    strip_b = [230.0 if (i // 15) % 2 == 0 else 10.0 for i in range(180)]

    events = []
    tracker = ScrollAndStaleTracker(poll_interval_s=0.1)
    tracker._active = True
    tracker._hwnd = 1001
    tracker._auto_continue = True
    tracker._settle_delay_s = 0.6
    tracker._section_threshold_px = 110
    tracker._emit_cb = lambda ev, p: events.append((ev, p))

    tracker.evaluate_frame(current_hwnd=1001, curr_strip=strip_a, now_ts=1.0)
    res = tracker.evaluate_frame(current_hwnd=1001, curr_strip=strip_b, now_ts=1.12)
    assert res is not None and res["event"] == "canvas.stale_screen"
    assert res["payload"]["reason"] == "scroll_new_section"
    assert res["payload"]["keep_notes"] is True

    settled = tracker.evaluate_frame(current_hwnd=1001, curr_strip=strip_b, now_ts=1.85)
    assert settled is not None and settled["event"] == "canvas.scroll_settled"


def test_walkthrough_permission_state_and_programmatic_scroll_end_detection(monkeypatch):
    import sunday.desktop.scroll_and_stale_tracker as sst_mod

    monkeypatch.setattr(sst_mod, "_is_valid_scroll_target_hwnd", lambda hwnd: hwnd == 1001)
    monkeypatch.setattr(sst_mod, "_get_window_title", lambda hwnd: "Test Browser" if hwnd == 1001 else "")
    monkeypatch.setattr(sst_mod, "_get_hwnd_rect", lambda hwnd: [0, 0, 1280, 800] if hwnd == 1001 else None)

    events = []
    tracker = ScrollAndStaleTracker(poll_interval_s=0.1)
    tracker._active = True
    tracker._hwnd = 1001
    tracker._auto_continue = True
    tracker._emit_cb = lambda ev, p: events.append((ev, p))

    # 1. Prompting scroll permission sets awaiting_permission and emits WS event
    wt = tracker.prompt_scroll_permission("Scroll down and keep going?")
    assert wt["active"] is True
    assert wt["awaiting_permission"] is True
    assert any(ev == "canvas.walkthrough_scroll_prompt" and p.get("active") is True for ev, p in events)

    # 2. Granting auto-scroll resolves permission and emits canvas.walkthrough_permission
    resolved = tracker.resolve_scroll_permission(granted=True, auto_scroll=True, source="orb")
    assert resolved["awaiting_permission"] is False
    assert resolved["auto_scroll_approved"] is True
    assert any(
        ev == "canvas.walkthrough_permission" and p.get("granted") is True and p.get("auto_scroll") is True and p.get("source") == "orb"
        for ev, p in events
    )

    # 3. Programmatic scroll down: when strip moves, returns scrolled=True and suppresses duplicate evaluate_frame scroll_settled
    strip_1 = [float((i * 19) % 100) + (80.0 if 50 <= i <= 90 else 0.0) for i in range(180)]
    strip_2 = [strip_1[min(len(strip_1) - 1, i + 45)] for i in range(len(strip_1))]
    strips_iter = iter([strip_1, strip_2])
    scroll_calls = []

    res_ok = tracker.perform_programmatic_scroll_down(
        settle_s=0.01,
        capture_fn=lambda: next(strips_iter),
        scroll_fn=lambda: scroll_calls.append(1),
    )
    assert res_ok["scrolled"] is True
    assert res_ok["reached_end"] is False
    assert res_ok["step"] == 1
    assert len(scroll_calls) == 1
    assert tracker.evaluate_frame(current_hwnd=1001, curr_strip=strip_2) is None

    # 4. Programmatic scroll at bottom of page: unchanged strip after retry -> reached_end=True
    same_iter = iter([strip_2, strip_2, strip_2])
    res_end = tracker.perform_programmatic_scroll_down(
        settle_s=0.01,
        capture_fn=lambda: next(same_iter),
        scroll_fn=lambda: scroll_calls.append(2),
    )
    assert res_end["scrolled"] is False
    assert res_end["reached_end"] is True
    assert tracker.get_walkthrough_state()["active"] is False
    assert tracker.get_walkthrough_state()["auto_scroll_approved"] is False


def test_start_tracking_preserves_walkthrough_state_and_filters_sunday_titles() -> None:
    from sunday.desktop.scroll_and_stale_tracker import ScrollAndStaleTracker, _is_sunday_window_title

    assert _is_sunday_window_title("Sunday") is True
    assert _is_sunday_window_title("Sunday Notch") is True
    assert _is_sunday_window_title("Sunday Orb") is True
    assert _is_sunday_window_title("Sunday Canvas") is True
    assert _is_sunday_window_title("Sunday Arc Dock") is True
    assert _is_sunday_window_title("ChatGPT - Google Chrome") is False

    tracker = ScrollAndStaleTracker(poll_interval_s=0.05)
    tracker.prompt_scroll_permission("Scroll down?")
    tracker.resolve_scroll_permission(granted=True, auto_scroll=True, source="notch")

    # Restarting scroll-watch on a new walkthrough turn must NOT wipe active walkthrough approval
    tracker.start_tracking(hwnd=2020, auto_continue=True)
    wt = tracker.get_walkthrough_state()
    assert wt["active"] is True
    assert wt["auto_scroll_approved"] is True
    assert wt["awaiting_permission"] is False

    # Explicit stop_tracking clears walkthrough state
    tracker.stop_tracking()
    wt_after = tracker.get_walkthrough_state()
    assert wt_after["active"] is False
    assert wt_after["auto_scroll_approved"] is False


def test_scroll_returns_scroll_ms_and_visual_model_skips_cooling(monkeypatch) -> None:
    import importlib
    import time
    from types import SimpleNamespace
    app_mod = importlib.import_module("sunday.api.app")
    from sunday.desktop.scroll_and_stale_tracker import ScrollAndStaleTracker

    tracker = ScrollAndStaleTracker()
    res = tracker.perform_programmatic_scroll_down(
        settle_s=0.01,
        capture_fn=lambda: [float(i) for i in range(40)],
        scroll_fn=lambda: None,
    )
    assert "scroll_ms" in res
    assert res["scroll_ms"] >= 0.0

    # Simulate non-test runtime cooldown check for _resolve_visual_gemini_model
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    app_mod._UNREACHABLE_STREAM_TARGETS[("gemini", "gemini-3.5-flash")] = time.monotonic() + 60.0
    try:
        gw = SimpleNamespace(
            catalog=SimpleNamespace(
                list=lambda: [
                    SimpleNamespace(provider="gemini", name="gemini-3.5-flash", enabled=True),
                    SimpleNamespace(provider="gemini", name="gemini-3.5-flash-lite", enabled=True),
                ]
            )
        )
        picked = app_mod._resolve_visual_gemini_model(gw)
        assert picked == "gemini-3.5-flash-lite"
    finally:
        app_mod._UNREACHABLE_STREAM_TARGETS.pop(("gemini", "gemini-3.5-flash"), None)


def test_can_scroll_down_and_screen_vs_page_walkthrough_scope() -> None:
    from sunday.desktop.scroll_and_stale_tracker import ScrollAndStaleTracker
    from sunday.voice.draw_dsl import is_multi_topic_screen_walkthrough

    tracker = ScrollAndStaleTracker()
    assert tracker.can_scroll_down(probe_fn=lambda: {"can_scroll": False, "reason": "at_bottom"})["can_scroll"] is False
    assert tracker.can_scroll_down(probe_fn=lambda: {"can_scroll": True})["can_scroll"] is True

    assert is_multi_topic_screen_walkthrough("Explain everything on my screen") is False
    assert is_multi_topic_screen_walkthrough("Explain everything on my page") is True


def test_nvidia_provider_models_and_gateway_sync(monkeypatch) -> None:
    from sunday.intelligence.model_catalog import ModelCapability
    from sunday.intelligence.model_gateway import ModelGateway
    from sunday.intelligence.providers.openai_compatible import NvidiaProvider

    assert NvidiaProvider.DEFAULT_MODELS == (
        "nvidia/nemotron-3.5-super-vl-120b-a12b",
        "nvidia/nemotron-3.5-lightning-30b-a3b",
        "nvidia/nemotron-3.5-bolt-e4b",
        "minimaxai/minimax-m3.1-flash",
    )
    assert ModelCapability.VISION in NvidiaProvider.infer_capabilities("nvidia/nemotron-3.5-super-vl-120b-a12b")

    monkeypatch.setenv("NVIDIA_API_KEY", "nvapi-test-key")
    gw = ModelGateway()
    gw.sync_all_configured_online_providers()
    nv_models = [m.name for m in gw.catalog.list_by_provider("nvidia")]
    for m in NvidiaProvider.DEFAULT_MODELS:
        assert m in nv_models

    from sunday.intelligence.modes import OperatingMode
    from sunday.intelligence.task_classifier import TaskCategory, TaskRequirement

    # In ONLINE mode, Vision prioritizes nemotron-3.5-super-vl-120b-a12b over text-only models
    vis_req = TaskRequirement(
        category=TaskCategory.VISION,
        required_capabilities=[ModelCapability.TEXT_GENERATION, ModelCapability.VISION],
        estimated_input_tokens=500,
    )
    vis_ranked = gw.router.rank_candidates(
        [m for m in gw.catalog.list_by_provider("nvidia") if m.supports(ModelCapability.VISION)],
        vis_req,
        OperatingMode.ONLINE,
    )
    assert vis_ranked[0][0].name == "nvidia/nemotron-3.5-super-vl-120b-a12b"

    # In ONLINE mode, General lightweight tasks rank bolt/lightning ahead of minimax
    gen_req = TaskRequirement(
        category=TaskCategory.GENERAL,
        required_capabilities=[ModelCapability.TEXT_GENERATION],
        estimated_input_tokens=200,
    )
    gen_ranked = gw.router.rank_candidates(
        gw.catalog.list_by_provider("nvidia"),
        gen_req,
        OperatingMode.ONLINE,
    )
    assert gen_ranked[0][0].name in {
        "nvidia/nemotron-3.5-bolt-e4b",
        "nvidia/nemotron-3.5-lightning-30b-a3b",
    }
