"""Unit tests for /companion/live/* API routes and WS voice.live_partial push hook."""
from __future__ import annotations

import asyncio
import importlib
from types import SimpleNamespace
from typing import Any, Dict, List

from fastapi import FastAPI
from fastapi.testclient import TestClient

from sunday.api.routers import companion as companion_router
from sunday.core.security import verify_token
from sunday.desktop.live_session import get_live_session_manager


def _build_test_client() -> TestClient:
    app = FastAPI()
    app.include_router(companion_router.router)
    app.dependency_overrides[verify_token] = lambda: SimpleNamespace(
        account_id="test-acc-1", sub="test-acc-1", scope="admin"
    )
    return TestClient(app)


def test_companion_live_routes_lifecycle(monkeypatch) -> None:
    emitted: List[tuple[Any, str, Dict[str, Any]]] = []
    monkeypatch.setattr(companion_router, "_emit_canvas_ws", lambda acc, ev, data: emitted.append((acc, ev, data)))

    # Stub frame/shortcut defaults so test does not touch real screen or Win32
    from sunday.desktop import live_session

    monkeypatch.setattr(
        live_session.LiveComputerUseSession,
        "_default_frame_provider",
        staticmethod(lambda _p: {"ok": True, "changed": True, "dhash": 42, "jpeg_b64": ""}),
    )
    monkeypatch.setattr(
        live_session.LiveComputerUseSession,
        "_default_shortcut_executor",
        staticmethod(lambda _cmd, _dry: {"handled_fast": True, "action": "scroll_down", "summary": "Scrolled."}),
    )

    client = _build_test_client()
    r_start = client.post("/companion/live/start", json={"instruction": "scroll down", "dry_run": True})
    assert r_start.status_code == 200
    data = r_start.json()
    assert data["ok"] is True
    sid = data["session_id"]

    r_status = client.get("/companion/live/status", params={"session_id": sid})
    assert r_status.status_code == 200
    assert r_status.json()["session_id"] == sid

    r_steer = client.post("/companion/live/steer", json={"session_id": sid, "instruction": "stop"})
    assert r_steer.status_code == 200
    assert r_steer.json()["state"] in {"stopped", "completed"}

    r_stop = client.post("/companion/live/stop", json={"session_id": sid})
    assert r_stop.status_code == 200
    assert r_stop.json()["ok"] is True


def test_host_live_mic_session_pushes_ws_partial_and_cancels_live_session(monkeypatch) -> None:
    api_app = importlib.import_module("sunday.api.app")
    from sunday.desktop.live_session import LiveComputerUseSession

    emitted: List[tuple[Any, str, Any, Dict[str, Any]]] = []
    monkeypatch.setattr(
        api_app,
        "_emit_ws_raw",
        lambda acc, ev, tid, payload: emitted.append((acc, ev, tid, payload)),
    )

    class _FakeWhistle:
        async def transcribe(self, _wav: bytes, _lang: str) -> Dict[str, Any]:
            return {"text": "stop", "engine": "fake"}

    monkeypatch.setattr(api_app, "get_whistle_service", lambda: _FakeWhistle())

    async def _run():
        mgr = get_live_session_manager()
        sess = await mgr.start_session(
            "click something",
            account_id="acc-ws-1",
            dry_run=True,
            allow_vlm=True,
            frame_provider=lambda _p: {"ok": True, "changed": True, "dhash": 1, "jpeg_b64": ""},
            shortcut_executor=lambda _c, _d: {"handled_fast": False},
            cdp_executor=lambda _t: asyncio.sleep(0, result=None),
            uia_provider=lambda: [],
            ocr_provider=lambda _t, _f: [],
            vlm_executor=lambda _t, _d: asyncio.sleep(1.0, result={"ok": False}),
        )

        mic = api_app._HostLiveMicSession(language="en", owner_account_id="acc-ws-1")
        mic._loop = asyncio.get_running_loop()
        mic._pcm_chunks = [b"\x01\x00" * 4000]
        mic._schedule_partial_transcribe()
        await asyncio.sleep(0.05)
        await sess._loop_task
        return sess.state

    final_state = asyncio.run(_run())
    assert final_state == "stopped"
    assert any(ev == "voice.live_partial" and payload.get("text") == "stop" for _a, ev, _t, payload in emitted)
