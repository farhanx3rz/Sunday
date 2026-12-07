from __future__ import annotations

import importlib

from fastapi.testclient import TestClient

from sunday.desktop.scroll_and_stale_tracker import get_scroll_and_stale_tracker

app_mod = importlib.import_module("sunday.api.app")


def _client() -> TestClient:
    app_mod.app.dependency_overrides[app_mod.require_auth] = lambda: {"account_id": "test-acc", "role": "owner"}
    return TestClient(app_mod.app)


def test_walkthrough_permission_endpoints_and_fast_assist_bare_replies(monkeypatch):
    tracker = get_scroll_and_stale_tracker()
    tracker.stop_tracking()
    tracker.clear_walkthrough_state()

    emitted: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        app_mod,
        "_emit_ws_raw",
        lambda acc, ev, tid, payload: emitted.append((ev, dict(payload))),
    )

    client = _client()
    try:
        # 1. Prompt scroll permission -> wakes Orb snapshot & emits WS event
        r_prompt = client.post(
            "/canvas/walkthrough/prompt-scroll",
            json={"prompt": "Scroll down and keep going?", "activate_mic": False},
        )
        assert r_prompt.status_code == 200
        assert r_prompt.json()["awaiting_permission"] is True

        r_wake = client.get("/voice/wake-events?since=0")
        assert r_wake.status_code == 200
        wake_data = r_wake.json()
        assert wake_data["awake"] is True
        assert wake_data["walkthrough_scroll_prompt"]["active"] is True
        assert wake_data["walkthrough_scroll_prompt"]["prompt"] == "Scroll down and keep going?"

        # 2. Bare "yes keep scrolling" via /voice/fast-assist works without "Sunday" wake word
        r_yes = client.post(
            "/voice/fast-assist",
            json={"transcript": "yes keep scrolling", "awake": False, "speak_on_host": False},
        )
        assert r_yes.status_code == 200
        yes_data = r_yes.json()
        assert yes_data["action"] == "walkthrough_scroll_granted"
        assert yes_data["walkthrough_scroll_granted"] is True
        assert yes_data["auto_scroll"] is True
        assert tracker.get_walkthrough_state()["auto_scroll_approved"] is True
        assert any(ev == "canvas.walkthrough_permission" and p.get("source") == "orb" and p.get("granted") is True for ev, p in emitted)

        # 3. Bare "no" when re-prompted denies cleanly
        tracker.prompt_scroll_permission("Scroll again?")
        r_no = client.post(
            "/voice/fast-assist",
            json={"transcript": "no", "awake": False, "speak_on_host": False},
        )
        assert r_no.status_code == 200
        no_data = r_no.json()
        assert no_data["action"] == "walkthrough_scroll_denied"
        assert no_data["walkthrough_scroll_granted"] is False
        assert tracker.get_walkthrough_state()["auto_scroll_approved"] is False

        # 4. Notch permission endpoint + scroll-next endpoint
        tracker.prompt_scroll_permission("Scroll from notch?")
        r_notch = client.post(
            "/canvas/walkthrough/permission",
            json={"granted": True, "auto_scroll": True, "source": "notch"},
        )
        assert r_notch.status_code == 200
        assert r_notch.json()["auto_scroll_approved"] is True

        monkeypatch.setattr(
            tracker,
            "perform_programmatic_scroll_down",
            lambda **kw: {"scrolled": True, "reached_end": False, "dy": -120, "mean_diff": 18.5, "step": 1},
        )
        r_next = client.post("/canvas/walkthrough/scroll-next", json={"wheel_steps": 6})
        assert r_next.status_code == 200
        assert r_next.json()["scrolled"] is True
        assert r_next.json()["reached_end"] is False
    finally:
        app_mod.app.dependency_overrides.clear()
        tracker.stop_tracking()
        tracker.clear_walkthrough_state()
