"""Unit tests for the continuous, interruptible Skydive-style LiveComputerUseSession."""
from __future__ import annotations

import asyncio
import time
from typing import Any, Dict, List

import pytest

from sunday.desktop.live_session import LiveComputerUseSession, LiveSessionManager
from sunday.desktop.take_back_guard import UserTakeBackGuard


def test_live_session_skips_unchanged_frames_and_uses_tiered_grounding() -> None:
    events: List[tuple[str, Dict[str, Any]]] = []
    clicks: List[tuple[int, int]] = []
    poll_count = 0

    def _frame_provider(prev_dhash):
        nonlocal poll_count
        poll_count += 1
        # Simulate static screen on second poll (after click) or unchanged frames
        changed = poll_count == 1
        return {
            "ok": True,
            "backend": "dxgi",
            "changed": changed,
            "width": 1920,
            "height": 1080,
            "dhash": 11111 if poll_count == 1 else 11111,
            "jpeg_b64": "abc" if changed else "",
        }

    guard = UserTakeBackGuard()
    sess = LiveComputerUseSession(
        dry_run=False,
        allow_vlm=False,
        max_steps=5,
        frame_interval_ms=5,
        frame_provider=_frame_provider,
        shortcut_executor=lambda _cmd, _dry: {"handled_fast": False},
        cdp_executor=lambda _t: asyncio.sleep(0, result=None),
        uia_provider=lambda: [
            {"name": "Save", "control_type": "Button", "center": [420, 180], "rect": [390, 165, 450, 195], "enabled": True, "offscreen": False}
        ],
        ocr_provider=lambda _t, _f: [],
        click_executor=lambda x, y: clicks.append((x, y)),
        take_back_guard=guard,
        emit_callback=lambda ev, p: events.append((ev, p)),
    )

    async def _run():
        await sess.start("click Save")
        return await sess._loop_task

    status = asyncio.run(_run())
    assert status["state"] == "completed"
    assert clicks == [(420, 180)]
    assert status["metrics"]["tier_hits"]["uia"] == 1
    assert status["metrics"]["frames_skipped_unchanged"] >= 1
    ev_names = [e[0] for e in events]
    assert "live.intent" in ev_names
    assert "live.step" in ev_names
    intent_payload = next(p for name, p in events if name == "live.intent")
    assert intent_payload["tier"] == "uia"
    assert intent_payload["cx"] == 420
    assert intent_payload["cy"] == 180


def test_live_session_ocr_fallback_when_uia_empty() -> None:
    clicks: List[tuple[int, int]] = []

    sess = LiveComputerUseSession(
        dry_run=False,
        allow_vlm=False,
        frame_interval_ms=5,
        frame_provider=lambda prev: {"ok": True, "changed": True, "dhash": 2222 if prev is None else 3333, "jpeg_b64": "x"},
        shortcut_executor=lambda _c, _d: {"handled_fast": False},
        cdp_executor=lambda _t: asyncio.sleep(0, result=None),
        uia_provider=lambda: [],
        ocr_provider=lambda _t, _f: [{"label": "Submit", "center": [600, 700], "confidence": 0.92}],
        click_executor=lambda x, y: clicks.append((x, y)),
        take_back_guard=UserTakeBackGuard(),
    )

    async def _run():
        await sess.start("click Submit")
        return await sess._loop_task

    status = asyncio.run(_run())
    assert status["state"] == "completed"
    assert clicks == [(600, 700)]
    assert status["metrics"]["tier_hits"]["ocr"] == 1
    assert status["steps"][0]["verified"] is True


def test_live_session_mid_flight_steer_and_cancel_barge_in() -> None:
    events: List[tuple[str, Dict[str, Any]]] = []
    clicks: List[tuple[int, int]] = []

    async def _slow_vlm(_target: str, _dry: bool) -> Dict[str, Any]:
        await asyncio.sleep(2.0)
        return {"ok": True, "point": [10, 10]}

    def _uia():
        # Only match the steered target "Cancel", not the initial slow target
        return [{"name": "Export", "center": [810, 220], "rect": [780, 200, 840, 240], "enabled": True, "offscreen": False}]

    sess = LiveComputerUseSession(
        dry_run=False,
        allow_vlm=True,
        frame_interval_ms=5,
        frame_provider=lambda prev: {"ok": True, "changed": True, "dhash": (prev or 0) + 1, "jpeg_b64": "x"},
        shortcut_executor=lambda _c, _d: {"handled_fast": False},
        cdp_executor=lambda _t: asyncio.sleep(0, result=None),
        uia_provider=_uia,
        ocr_provider=lambda _t, _f: [],
        vlm_executor=_slow_vlm,
        click_executor=lambda x, y: clicks.append((x, y)),
        take_back_guard=UserTakeBackGuard(),
        emit_callback=lambda ev, p: events.append((ev, p)),
    )

    async def _run():
        await sess.start("click MissingSlowButton")
        await asyncio.sleep(0.03)
        steer_res = sess.steer("click Export", interrupt=True)
        assert steer_res["ok"] is True
        assert steer_res["steer_elapsed_ms"] < 50.0
        return await sess._loop_task

    status = asyncio.run(_run())
    assert clicks == [(810, 220)]
    assert status["metrics"]["steer_count"] >= 1
    assert any(name == "live.steered" for name, _ in events)

    # Now test cancel barge-in on a new session
    sess2 = LiveComputerUseSession(
        dry_run=True,
        allow_vlm=True,
        frame_provider=lambda _p: {"ok": True, "changed": True, "dhash": 1, "jpeg_b64": "x"},
        shortcut_executor=lambda _c, _d: {"handled_fast": False},
        cdp_executor=lambda _t: asyncio.sleep(0, result=None),
        uia_provider=lambda: [],
        ocr_provider=lambda _t, _f: [],
        vlm_executor=_slow_vlm,
        take_back_guard=UserTakeBackGuard(),
    )

    async def _run_cancel():
        await sess2.start("click MissingSlowButton")
        await asyncio.sleep(0.02)
        res = sess2.steer("stop", interrupt=True)
        assert res["state"] == "stopped"
        return await sess2._loop_task

    st2 = asyncio.run(_run_cancel())
    assert st2["state"] == "stopped"


def test_live_session_aborts_immediately_on_user_take_back() -> None:
    events: List[tuple[str, Dict[str, Any]]] = []
    clicks: List[tuple[int, int]] = []
    guard = UserTakeBackGuard(deviation_threshold_px=18.0)

    # 1. Escape key before click must abort immediately with zero clicks
    guard._live_cursor_pos = lambda: (500, 500)  # type: ignore[method-assign]
    guard._live_escape_pressed = lambda: True  # type: ignore[method-assign]

    sess = LiveComputerUseSession(
        dry_run=False,
        allow_vlm=False,
        frame_interval_ms=5,
        frame_provider=lambda _p: {"ok": True, "changed": True, "dhash": 100, "jpeg_b64": "x"},
        shortcut_executor=lambda _c, _d: {"handled_fast": False},
        cdp_executor=lambda _t: asyncio.sleep(0, result=None),
        uia_provider=lambda: [{"name": "Delete", "center": [500, 500], "rect": [470, 480, 530, 520], "enabled": True, "offscreen": False}],
        ocr_provider=lambda _t, _f: [],
        click_executor=lambda x, y: clicks.append((x, y)),
        take_back_guard=guard,
        emit_callback=lambda ev, p: events.append((ev, p)),
    )

    async def _run():
        await sess.start("click Delete")
        return await sess._loop_task

    status = asyncio.run(_run())
    assert status["state"] == "taken_back"
    assert clicks == []
    assert any(name == "live.takeback" for name, _ in events)
    assert status["metrics"]["takeback_count"] >= 1

    # 2. Moving cursor >18px away after click updates expected_pos must abort immediately
    guard2 = UserTakeBackGuard(deviation_threshold_px=18.0)
    guard2._live_escape_pressed = lambda: False  # type: ignore[method-assign]
    cursor_state = {"pos": (500, 500)}
    guard2._live_cursor_pos = lambda: cursor_state["pos"]  # type: ignore[method-assign]

    def _click_then_yank(x: int, y: int) -> None:
        clicks.append((x, y))
        cursor_state["pos"] = (620, 500)

    events2: List[tuple[str, Dict[str, Any]]] = []
    sess2 = LiveComputerUseSession(
        dry_run=False,
        allow_vlm=False,
        frame_interval_ms=5,
        frame_provider=lambda _p: {"ok": True, "changed": True, "dhash": 100, "jpeg_b64": "x"},
        shortcut_executor=lambda _c, _d: {"handled_fast": False},
        cdp_executor=lambda _t: asyncio.sleep(0, result=None),
        uia_provider=lambda: [{"name": "Save", "center": [500, 500], "rect": [470, 480, 530, 520], "enabled": True, "offscreen": False}],
        ocr_provider=lambda _t, _f: [],
        click_executor=_click_then_yank,
        take_back_guard=guard2,
        emit_callback=lambda ev, p: events2.append((ev, p)),
    )

    async def _run2():
        await sess2.start("click Save")
        return await sess2._loop_task

    status2 = asyncio.run(_run2())
    assert status2["state"] == "taken_back"
    assert any(name == "live.takeback" for name, _ in events2)


def test_live_session_manager_tracks_by_account() -> None:
    mgr = LiveSessionManager()

    async def _run():
        s = await mgr.start_session(
            "open notepad",
            account_id="acc-1",
            dry_run=True,
            frame_provider=lambda _p: {"ok": True, "changed": True, "dhash": 1, "jpeg_b64": "x"},
            shortcut_executor=lambda _c, _d: {"handled_fast": True, "action": "launch_app", "summary": "Opened."},
            take_back_guard=UserTakeBackGuard(),
        )
        await s._loop_task
        return mgr.get_status(account_id="acc-1")

    st = asyncio.run(_run())
    assert st["ok"] is True
    assert st["state"] == "completed"
    assert st["metrics"]["tier_hits"]["shortcut"] == 1
