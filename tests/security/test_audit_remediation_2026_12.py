"""Comprehensive regression suite for Sunday 2026-12 security & reliability audit remediations."""

from __future__ import annotations

import base64
import hashlib
import hmac
import importlib
import json
import os
import sys
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient


# 1. path_safety.py
def test_path_safety_blocks_sensitive_files_and_drive_relative(tmp_path: Path) -> None:
    from sunday.files.path_safety import PathSafetyError, PathSafetyGuard, check_raw_path_syntax

    root = tmp_path / "workspace"
    root.mkdir()
    guard = PathSafetyGuard([str(root)])

    # Drive-relative Windows path syntax rejected
    with pytest.raises(PathSafetyError):
        check_raw_path_syntax("C:relative.txt")

    # Sensitive filenames & extensions rejected even inside approved root
    for bad_name in (
        ".env",
        ".env.production",
        "id_rsa",
        "server.pem",
        "private.key",
        "Login Data",
        "Local State",
        "key4.db",
        "desktop_auth.json",
    ):
        bad_file = root / bad_name
        bad_file.write_text("secret", encoding="utf-8")
        with pytest.raises(PathSafetyError):
            guard.resolve_and_validate(str(bad_file), must_exist=True)


# 2. pc_actions.py & action_gate.py
def test_pc_actions_guard_bounded_zip_dry_run_and_secret_scrub(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from sunday.desktop import pc_actions

    root = tmp_path / "approved"
    outside = tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    (outside / "secret.txt").write_text("outside", encoding="utf-8")

    # Outside approved root rejected
    with pytest.raises(Exception):
        pc_actions.read_file(str(outside / "secret.txt"), approved_roots=[str(root)])

    # dry_run=True performs no filesystem writes
    dry_target = root / "dry.txt"
    dry_res = pc_actions.execute_pc_tool(
        "write_file",
        {"path": str(dry_target), "content": "hello"},
        dry_run=True,
        approved_roots=[str(root)],
    )
    assert dry_res["ok"] is True
    assert not dry_target.exists()

    # Zip-slip archive rejected
    slip_zip = root / "slip.zip"
    with zipfile.ZipFile(slip_zip, "w") as zf:
        zf.writestr("../../evil.txt", "pwned")
    res_slip = pc_actions.unzip_path(str(slip_zip), str(root / "out"), approved_roots=[str(root)])
    assert res_slip["ok"] is False

    # Env allowlist + secret redaction in run_safe_command
    monkeypatch.setenv("SUNDAY_SECRET_KEY", "super-secret-value-123456")
    monkeypatch.setenv("GROK_API_KEY", "xai-topsecret-99999")
    cmd_res = pc_actions.run_safe_command(
        f"& '{sys.executable}' -c \"import os; print(os.environ.get('SUNDAY_SECRET_KEY', 'MISSING'), os.environ.get('GROK_API_KEY', 'MISSING'))\"",
        cwd=str(root),
        approved_roots=[str(root)],
    )
    assert cmd_res["ok"] is True
    assert "MISSING MISSING" in cmd_res["output"]


# 3. permission_broker.py & cycle.py untrusted taint
def test_permission_broker_untrusted_taint_blocks_full_autonomy_bypass(tmp_path: Path) -> None:
    from sunday.cognition.cycle import AdaptiveCycleController
    from sunday.core.policies import PolicyDecision
    from sunday.security.approvals import ApprovalStore
    from sunday.security.permission_broker import PermissionBroker
    from sunday.tools.registry import create_default_tool_registry

    reg = create_default_tool_registry()
    store = ApprovalStore()
    broker = PermissionBroker(reg, store)
    target = tmp_path / "notes.txt"
    target.write_text("hi", encoding="utf-8")

    # Even in full_autonomy, untrusted_content_seen=True must require approval for destructive/mutating tools
    dec = broker.check_tool(
        "files.delete",
        {
            "account_id": "acct-1",
            "owner_id": "acct-1",
            "task_id": str(uuid4()),
            "step_id": "s1",
            "autonomy_mode": "full_autonomy",
            "untrusted_content_seen": True,
            "approved_roots": [str(tmp_path)],
            "arguments": {"path": str(target)},
            "target_binding": str(target),
        },
    )
    assert dec.decision == PolicyDecision.REQUIRE_APPROVAL

    dec_cmd = broker.check_tool(
        "system.run_command",
        {
            "account_id": "acct-1",
            "owner_id": "acct-1",
            "task_id": str(uuid4()),
            "step_id": "s1b",
            "autonomy_mode": "full_autonomy",
            "untrusted_content_seen": True,
            "approved_roots": [str(tmp_path)],
            "arguments": {"command": "echo hi", "cwd": str(tmp_path)},
            "target_binding": str(tmp_path),
        },
    )
    assert dec_cmd.decision == PolicyDecision.REQUIRE_APPROVAL

    # files.rename unconditionally requires approval in restricted mode
    dec_ren = broker.check_tool(
        "files.rename",
        {
            "account_id": "acct-1",
            "owner_id": "acct-1",
            "task_id": str(uuid4()),
            "step_id": "s2",
            "autonomy_mode": "restricted",
            "approved_roots": [str(tmp_path)],
            "arguments": {"path": str(target), "new_name": "renamed.txt"},
            "target_binding": str(target),
        },
    )
    assert dec_ren.decision == PolicyDecision.REQUIRE_APPROVAL
    assert hasattr(AdaptiveCycleController, "validate_stage_transition")


# 4. assistant_router.py ignores request overrides & enforces policy_version
def test_assistant_router_ignores_client_policy_overrides(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from sunday.voice.assistant_router import _current_policy_context

    app_mod = importlib.import_module("sunday.api.app")
    monkeypatch.setattr(app_mod.settings, "autonomy_mode", "restricted")
    monkeypatch.setattr(app_mod.settings, "operating_mode", "local")
    monkeypatch.setenv("SUNDAY_RESTRICTED_ROOTS", str(tmp_path))

    ctx = _current_policy_context(
        app_mod,
        {"sub": "u1", "account_id": "u1"},
        payload={
            "autonomy_mode": "full_autonomy",
            "operating_mode": "online",
            "offline_lock": "unlocked",
            "base_dir": "C:\\Windows\\System32",
        },
    )
    assert ctx["autonomy_mode"] == "restricted"
    assert ctx["operating_mode"] == "local"
    assert "C:\\Windows\\System32" not in ctx["approved_roots"]
    assert len(ctx["policy_version"]) == 16


# 5. learned_shortcuts.py rejects shell metachars & marks auto-learned suggestion_only
def test_learned_shortcuts_rejects_shell_metachars_and_marks_suggestion_only(tmp_path: Path) -> None:
    from sunday.desktop import learned_shortcuts

    store = learned_shortcuts.LearnedShortcutsStore(path=tmp_path / "shortcuts.json")
    assert learned_shortcuts.parse_and_validate_shortcut_command("focus_app; calc.exe") is None
    assert learned_shortcuts.parse_and_validate_shortcut_command("totally_unknown_action") is None

    assert store.learn("go down a bit", ["scroll down"], "Scrolled down.", user_defined=False) is True
    assert store._entries["go down a bit"]["suggestion_only"] is True


# 6. intelligence.py & security.py WS/scope/pairing/PIN/password hardening
def test_ws_scope_pairing_and_pin_hardening(monkeypatch: pytest.MonkeyPatch) -> None:
    from sunday.core.security import auth_rate_limiter, password_auth_manager, pin_rate_limiter, token_store

    app_mod = importlib.import_module("sunday.api.app")
    token_store.clear()
    auth_rate_limiter.clear()
    pin_rate_limiter.clear()
    password_auth_manager.reset()

    client = TestClient(app_mod.app)
    try:
        # /voice/ws rejects missing token & query param token
        with pytest.raises(Exception):
            with client.websocket_connect("/voice/ws?since=0"):
                pass
        tok = token_store.generate_token("desk", scope="desktop")
        with pytest.raises(Exception):
            with client.websocket_connect(f"/voice/ws?token={tok}"):
                pass

        # /voice/desktop-session rejects unauthenticated spoof
        r_ds = client.post("/voice/desktop-session", json={"authenticated": True})
        assert r_ds.status_code == 401

        # Low-scope mobile token rejected on desktop/admin routes
        mob_tok = token_store.generate_token("phone", scope="mobile")
        r_aut = client.post(
            "/system/autonomy/kill-switch",
            json={"reason": "test"},
            headers={"Authorization": f"Bearer {mob_tok}"},
        )
        assert r_aut.status_code == 403

        r_comp = client.post(
            "/companion/debug-render",
            json={"id": "x", "kind": "board", "data_uri": ""},
            headers={"Authorization": f"Bearer {mob_tok}"},
        )
        assert r_comp.status_code == 403

        # 8-char password minimum enforced
        r_pw = client.post(
            "/auth/password",
            json={"new_password": "short"},
            headers={"Authorization": f"Bearer {tok}"},
        )
        assert r_pw.status_code == 400
    finally:
        token_store.clear()
        auth_rate_limiter.clear()
        pin_rate_limiter.clear()
        password_auth_manager.reset()


# 7. credentials.py v2 envelope & no hardcoded fallback
def test_credentials_store_no_hardcoded_secret_and_v2_envelope(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from sunday.core import config
    from sunday.intelligence.credentials import EncryptedCredentialStore

    vault_file = tmp_path / "vault.enc"
    monkeypatch.setenv("SUNDAY_CREDENTIALS_FILE", str(vault_file))
    monkeypatch.setenv("SUNDAY_VAULT_USE_KEYRING", "0")
    monkeypatch.setattr(config.secret_settings, "secret_key", "")
    EncryptedCredentialStore._fernet_cache.clear()
    EncryptedCredentialStore._payload_cache = None

    with pytest.raises(RuntimeError):
        EncryptedCredentialStore._resolve_master_secret(create_wincred=False)

    monkeypatch.setattr(config.secret_settings, "secret_key", "unit-test-strong-secret-key-32-chars!!")
    EncryptedCredentialStore.set_key("openai", "sk-test-1234567890")
    raw = json.loads(vault_file.read_text(encoding="utf-8"))
    assert raw["v"] == 2
    assert raw["iterations"] == 200_000
    assert len(base64.b64decode(raw["salt_b64"])) == 16
    assert EncryptedCredentialStore.get_key("openai") == "sk-test-1234567890"


# 8. channels.py & gateway.py fail-closed webhook + Slack HMAC
def test_channel_gateway_webhook_hmac_and_fail_closed(tmp_path: Path) -> None:
    from sunday.channels.gateway import ChannelGateway

    gw = ChannelGateway(db_path=str(tmp_path / "ch.db"))
    # Unconfigured webhook secret fails closed when require_webhook_secret=True
    unconf = gw.handle_inbound("slack", {"user": "U1", "text": "hi"}, require_webhook_secret=True)
    assert unconf["accepted"] is False
    assert unconf["error"] == "webhook_secret_not_configured"

    gw.configure_channel("slack", enabled=True, webhook_secret="slack-signing-secret")
    gw.bind_sender("slack", "U1", "acct-1")
    body = json.dumps({"user": "U1", "text": "hello"}).encode("utf-8")
    ts = str(int(time.time()))
    sig = "v0=" + hmac.new(b"slack-signing-secret", f"v0:{ts}:".encode("utf-8") + body, hashlib.sha256).hexdigest()

    ok = gw.handle_inbound(
        "slack",
        json.loads(body),
        raw_body=body,
        headers={"x-slack-signature": sig, "x-slack-request-timestamp": ts},
        require_webhook_secret=True,
    )
    assert ok["accepted"] is True

    # Stale timestamp (>300s) rejected
    old_ts = str(int(time.time()) - 600)
    old_sig = "v0=" + hmac.new(b"slack-signing-secret", f"v0:{old_ts}:".encode("utf-8") + body, hashlib.sha256).hexdigest()
    stale = gw.handle_inbound(
        "slack",
        json.loads(body),
        raw_body=body,
        headers={"x-slack-signature": old_sig, "x-slack-request-timestamp": old_ts},
        require_webhook_secret=True,
    )
    assert stale["accepted"] is False
    assert stale["error"] == "invalid_webhook_secret"

    # Missing outbound_url returns delivery_not_configured when require_delivery_target=True
    out = gw.send_outbound("slack", "C1", "hi", require_delivery_target=True)
    assert out == {"sent": False, "error": "delivery_not_configured"}


# 9. devices/service.py capability & payload_hash idempotency enforcement
def test_device_service_capability_and_idempotency_payload_hash() -> None:
    from sunday.devices.service import DeviceService

    svc = DeviceService()
    acct = uuid4()
    ch, secret = svc.create_challenge(acct)
    dev, _ = svc.enroll(acct, ch.id, secret, "My PC")
    # Missing capability fails closed (even when capabilities set is empty)
    with pytest.raises(ValueError, match="missing required capability"):
        svc.create_tool_dispatch(
            acct, dev.id, uuid4(), "files.read_text", "1.0", {"path": "a.txt"}, "a" * 64, uuid4()
        )
    dev.capabilities.add("files.read_text")
    idem = uuid4()
    env = svc.create_tool_dispatch(
        acct, dev.id, uuid4(), "files.read_text", "1.0", {"path": "a.txt"}, "a" * 64, idem
    )
    assert env.tool_id == "files.read_text"
    # Reusing idempotency key with different arguments fails closed
    with pytest.raises(ValueError, match="idempotency_key_payload_mismatch"):
        svc.create_tool_dispatch(
            acct, dev.id, uuid4(), "files.read_text", "1.0", {"path": "b.txt"}, "a" * 64, idem
        )


# 10. coding_orchestrator & config env unification
def test_coding_orchestrator_production_docker_enforcement(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from sunday.cognition.coding_sandbox import DockerCodingSandbox, SandboxUnavailableError
    from sunday.coding_orchestrator.orchestrator import CodingWorkspaceOrchestrator
    from sunday.core.config import is_production_env

    monkeypatch.setenv("ENVIRONMENT", "production")
    assert is_production_env() is True

    orch = CodingWorkspaceOrchestrator(approved_roots=[str(tmp_path)], allow_unsandboxed_local=True)
    assert orch._sandbox_mode == "docker"
    assert orch._allow_unsandboxed_local is False

    ws = orch.create_workspace(
        name="prod-ws",
        repo_path=str(tmp_path),
        panes_spec=[{"pane_id": "p1", "title": "P1"}],
        use_worktrees=False,
        sandbox_mode="governed_local",
    )
    assert ws.sandbox_mode == "docker"

    monkeypatch.setattr(DockerCodingSandbox, "check_available", staticmethod(lambda: (False, "no docker")))
    with pytest.raises(SandboxUnavailableError):
        orch.dispatch(workspace_id=ws.workspace_id, request_id="r1", prompt="test")


# 11. research/fetch.py DNS IP pinning
def test_research_fetcher_dns_ip_pinning() -> None:
    from sunday.research.fetch import ResearchFetcher

    url, headers, ext = ResearchFetcher._build_pinned_request(
        "https://example.com/path?a=1", ["93.184.216.34"], use_pinning=True
    )
    assert url == "https://93.184.216.34/path?a=1"
    assert headers["Host"] == "example.com"
    assert ext == {"sni_hostname": b"example.com"}


# 12. pc_actions zip_path & unzip_path end-to-end
def test_pc_actions_zip_and_unzip_roundtrip(tmp_path: Path) -> None:
    from sunday.desktop.pc_actions import unzip_path, zip_path

    src_dir = tmp_path / "src"
    src_dir.mkdir()
    (src_dir / "hello.txt").write_text("hello archive", encoding="utf-8")
    archive = tmp_path / "bundle.zip"
    out_dir = tmp_path / "extracted"

    z_res = zip_path(str(src_dir), str(archive), approved_roots=[str(tmp_path)])
    assert z_res["ok"] is True and z_res["verified"] is True

    u_res = unzip_path(str(archive), str(out_dir), approved_roots=[str(tmp_path)])
    assert u_res["ok"] is True and u_res["verified"] is True
    assert (out_dir / "src" / "hello.txt").read_text(encoding="utf-8") == "hello archive"
