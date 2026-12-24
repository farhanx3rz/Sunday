"""Regression tests for all Step 1 (Top 10) and Step 2 (BROKEN) audit fixes."""
from __future__ import annotations

import asyncio
import importlib
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from sunday.api import runtime
from sunday.api.routers import channels as channels_router
from sunday.api.routers import system_modes as system_modes_router
from sunday.api.routers import tasks as tasks_router
from sunday.core.security import password_auth_manager, require_auth, require_scope, token_store


def test_auth_validate_prevents_quick_pin_and_remote_desktop_escalation(monkeypatch: pytest.MonkeyPatch) -> None:
    app_mod = importlib.import_module("sunday.api.app")
    password_auth_manager.set_password("StrongTestPass!123")
    pin, _ = password_auth_manager.generate_quick_pin(ttl_seconds=120)

    from sunday.voice import voice_session_manager

    voice_session_manager.clear_desktop_authenticated()
    with TestClient(app_mod.app) as client:
        # 1. Quick PIN on /auth/validate must only mint mobile scope and not unlock host voice
        r_pin = client.post("/auth/validate", json={"token": pin})
        assert r_pin.status_code == 200
        pin_body = r_pin.json()
        assert pin_body["scope"] == "mobile"
        assert pin_body["name"] == "mobile"
        assert voice_session_manager.is_desktop_authenticated() is False

        # 2. Password on /auth/validate from loopback grants desktop scope
        r_pw = client.post("/auth/validate", json={"token": "StrongTestPass!123"})
        assert r_pw.status_code == 200
        pw_body = r_pw.json()
        assert pw_body["scope"] == "desktop"
        assert pw_body["name"] == "desktop"

        # 3. Password from non-loopback client only grants mobile scope
        from starlette.requests import Request as StarletteRequest

        monkeypatch.setattr(StarletteRequest, "client", property(lambda _self: SimpleNamespace(host="192.168.1.55", port=50000)))
        r_remote = client.post("/auth/validate", json={"token": "StrongTestPass!123"})
        assert r_remote.status_code == 200
        assert r_remote.json()["scope"] == "mobile"


@pytest.mark.asyncio
async def test_put_modes_rejects_online_or_auto_when_offline_lock_active(monkeypatch: pytest.MonkeyPatch) -> None:
    from sunday.core.network_policy import network_policy
    from sunday.intelligence.modes import OfflineLock

    orig_mode = runtime.settings.operating_mode
    orig_lock = runtime.settings.offline_lock
    try:
        runtime.settings.operating_mode = "local"
        runtime.settings.offline_lock = "locked"
        network_policy.state_store.save(OfflineLock.LOCKED, reason="test")

        # Combined payload trying to lock AND switch to online must fail with 409
        res_combined = await system_modes_router.put_modes(
            {"mode": "online", "offline_lock": "locked"},
            auth=SimpleNamespace(name="tester", scope="desktop"),
        )
        assert getattr(res_combined, "status_code", 200) == 409
        assert runtime.settings.operating_mode == "local"

        # Switching to auto while already locked must fail with 409
        res_auto = await system_modes_router.put_modes(
            {"mode": "auto"},
            auth=SimpleNamespace(name="tester", scope="desktop"),
        )
        assert getattr(res_auto, "status_code", 200) == 409
        assert runtime.settings.operating_mode == "local"
    finally:
        network_policy.state_store.save(OfflineLock.UNLOCKED, reason="test_cleanup")
        runtime.settings.operating_mode = orig_mode
        runtime.settings.offline_lock = orig_lock


def test_channels_device_ownership_fails_closed() -> None:
    app_mod = importlib.import_module("sunday.api.app")
    current_user = {"sub": "user-a", "account_id": "user-a", "scope": "desktop"}
    old = app_mod.app.dependency_overrides.get(require_auth)
    app_mod.app.dependency_overrides[require_auth] = lambda: current_user
    try:
        with TestClient(app_mod.app) as client:
            # Unregistered non-UUID device GET must fail closed with 403
            r_unowned = client.get("/devices/unowned-synth-id/notifications")
            assert r_unowned.status_code == 403

            # Registering binds ownership to user-a
            r_reg = client.post(
                "/devices/synth-owned-1/push-subscription",
                json={"platform": "android", "endpoint_or_token": "fcm-token-12345"},
            )
            assert r_reg.status_code == 200

            # Owner can read notifications
            assert client.get("/devices/synth-owned-1/notifications").status_code == 200

            # Another account cannot overwrite or read synth-owned-1
            current_user["account_id"] = "user-b"
            current_user["sub"] = "user-b"
            assert (
                client.post(
                    "/devices/synth-owned-1/push-subscription",
                    json={"platform": "android", "endpoint_or_token": "hijack-token"},
                ).status_code
                == 403
            )
            assert client.get("/devices/synth-owned-1/notifications").status_code == 403
    finally:
        if old is None:
            app_mod.app.dependency_overrides.pop(require_auth, None)
        else:
            app_mod.app.dependency_overrides[require_auth] = old


@pytest.mark.asyncio
async def test_batch_decide_task_approvals_rejects_unrecognized_actions(monkeypatch: pytest.MonkeyPatch) -> None:
    task_id = uuid4()
    acc_uuid = uuid4()
    fake_task = SimpleNamespace(id=task_id, metadata={"account_id": str(acc_uuid)}, status="waiting_approval", task_type="assistant", payload={})
    fake_oc = SimpleNamespace(
        get=AsyncMock(return_value=fake_task),
        approve_proposal=AsyncMock(),
        reject_proposal=AsyncMock(),
    )
    monkeypatch.setattr(runtime, "get_orchestrator", lambda: fake_oc)
    monkeypatch.setattr(runtime, "get_tool_executor", lambda: SimpleNamespace(approval_store=None))
    monkeypatch.setattr(runtime, "_account_id", lambda _auth: acc_uuid)
    monkeypatch.setattr(runtime, "_task_to_dict", lambda t: {"id": str(t.id)})

    res = await tasks_router.batch_decide_task_approvals(
        str(task_id),
        {
            "decisions": [
                {"approval_id": str(uuid4()), "action": "deny"},
                {"approval_id": str(uuid4()), "action": ""},
                "not-a-dict",
            ]
        },
        auth=SimpleNamespace(name="tester"),
    )
    assert fake_oc.approve_proposal.await_count == 0
    assert len(res["results"]) == 3
    assert all(r["ok"] is False for r in res["results"])
    assert res["results"][0]["error"] == "invalid_action:deny"
    assert res["results"][1]["error"] == "invalid_action:missing"
    assert res["results"][2]["error"] == "invalid_decision_item"


@pytest.mark.asyncio
async def test_runtime_broadcast_drops_unscoped_non_global_events(monkeypatch: pytest.MonkeyPatch) -> None:
    ws_a = MagicMock()
    ws_a.send_text = AsyncMock()
    ws_b = MagicMock()
    ws_b.send_text = AsyncMock()

    orig_clients = set(runtime._ws_clients)
    orig_accts = dict(runtime._ws_client_accounts)
    try:
        runtime._ws_clients.clear()
        runtime._ws_clients.update({ws_a, ws_b})
        runtime._ws_client_accounts.clear()
        runtime._ws_client_accounts[ws_a] = "acc-a"
        runtime._ws_client_accounts[ws_b] = "acc-b"

        # Unscoped task event must be dropped, never broadcast cross-account
        await runtime._broadcast_raw(None, "task.created", "t-1", {"secret": "x"})
        ws_a.send_text.assert_not_awaited()
        ws_b.send_text.assert_not_awaited()

        # Global system event is still allowed
        await runtime._broadcast_raw(None, "system.mode_changed", None, {"mode": "local"})
        ws_a.send_text.assert_awaited_once()
        ws_b.send_text.assert_awaited_once()
    finally:
        runtime._ws_clients.clear()
        runtime._ws_clients.update(orig_clients)
        runtime._ws_client_accounts.clear()
        runtime._ws_client_accounts.update(orig_accts)


def test_conversation_routing_build_stream_kwargs_attaches_vision_without_import_error() -> None:
    from sunday.api.conversation_routing import _build_stream_kwargs

    gw = SimpleNamespace(catalog=SimpleNamespace(list=lambda: []))
    kw = _build_stream_kwargs(
        gw,
        "gemini",
        "gemini-2.5-flash",
        images_b64=None,
        pass_images_to_model=False,
        companion_screenshot_b64="YWJj",
    )
    assert kw.get("images") == ["data:image/jpeg;base64,YWJj"]


def test_windows_firewall_parse_netsh_rules_callable_without_type_error() -> None:
    from sunday.core.windows_firewall import WindowsFirewallManager

    sample = (
        "Rule Name:                            Sunday_Offline_Lock_Block_Egress\n"
        "Enabled:                              Yes\n"
        "Direction:                            Out\n"
        "Profiles:                             Domain,Private,Public\n"
        "Action:                               Block\n"
        "Program:                              C:\\Python312\\python.exe\n"
        "Ok.\n"
    )
    rules = WindowsFirewallManager._parse_netsh_rules(sample)
    assert len(rules) == 1
    assert rules[0]["rule name"] == "Sunday_Offline_Lock_Block_Egress"
    assert rules[0]["action"] == "Block"


def test_pc_actions_base_dir_cannot_widen_explicit_restricted_roots(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sunday.core.config import settings
    from sunday.desktop import pc_actions

    allowed = tmp_path / "allowed"
    outside = tmp_path / "outside"
    allowed.mkdir()
    outside.mkdir()

    monkeypatch.setenv("SUNDAY_RESTRICTED_ROOTS", str(allowed))
    roots = pc_actions._resolve_pc_approved_roots(base_dir=str(outside))
    assert str(allowed) in roots
    assert str(outside.resolve()) not in roots


def test_extract_screen_ocr_items_does_not_return_start_menu_apps(monkeypatch: pytest.MonkeyPatch) -> None:
    from sunday.desktop import fast_actor

    fake_native = SimpleNamespace(index_windows_start_apps=MagicMock(return_value=[{"name": "Notepad", "path": "notepad.exe"}]))
    import sys

    monkeypatch.setitem(sys.modules, "sunday.native_bridge", fake_native)
    # Prevent actual WinRT/PowerShell invocation
    monkeypatch.setattr(fast_actor.sys, "platform", "linux")
    res = fast_actor.extract_screen_ocr_items("ZmFrZS1wbmctYnl0ZXM=", 1280, 720)
    assert res == []
    fake_native.index_windows_start_apps.assert_not_called()


@pytest.mark.asyncio
async def test_async_task_manager_update_acquires_async_lock(tmp_path: Path) -> None:
    from sunday.core.events import EventPublisher
    from sunday.core.persistence import AsyncTaskManager, InMemoryTaskStore
    from sunday.core.task_models import TaskCreate, TaskStatus

    mgr = AsyncTaskManager(InMemoryTaskStore(), EventPublisher())
    task = await mgr.create(TaskCreate(user_request="lock check", task_type="query"))
    await asyncio.gather(
        mgr.update(task.id, {"metadata": {"step": 1}}),
        mgr.update_status(task.id, TaskStatus.QUEUED),
    )
    loaded = await mgr.get(task.id)
    assert loaded is not None
    assert loaded.status == TaskStatus.QUEUED
    assert loaded.metadata.get("step") == 1


def test_models_routing_supports_nvidia_nim_lifecycle(monkeypatch: pytest.MonkeyPatch) -> None:
    from sunday.intelligence.credentials import CredentialResolver

    app_mod = importlib.import_module("sunday.api.app")
    old_scope = app_mod.app.dependency_overrides.get(require_scope)
    old_auth = app_mod.app.dependency_overrides.get(require_auth)
    # Override all dependencies matching desktop/admin scope
    for route in app_mod.app.routes:
        pass
    monkeypatch.setattr(CredentialResolver, "has_api_key", staticmethod(lambda p: p == "nvidia"))
    monkeypatch.setattr(CredentialResolver, "delete_api_key", staticmethod(lambda p, key_id=None: None))
    monkeypatch.setattr(CredentialResolver, "set_primary_api_key", staticmethod(lambda p, k: None))

    from sunday.api.routers import models_routing as mr

    # Exercise handler directly with nim alias
    res_primary = asyncio.run(
        mr.set_primary_online_provider(
            "nvidia_nim",
            payload={"preferred_model": "meta/llama-3.1-70b-instruct"},
            auth=SimpleNamespace(name="tester", scope="desktop"),
        )
    )
    assert res_primary["active_provider"] == "nvidia" or "nvidia" in str(res_primary)
    req_obj = SimpleNamespace(headers={})
    res_del = asyncio.run(
        mr.remove_online_provider(
            "nim",
            request=req_obj,
            auth=SimpleNamespace(name="tester", scope="desktop"),
        )
    )
    assert "mode" in res_del
