"""Tests for Part 1 (PC Worker performance/efficiency) and Part 2 (Full Autonomy capabilities)."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
import time
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4
import zipfile

from cryptography.fernet import Fernet, InvalidToken
from PIL import Image
import pytest
import websockets

sys.path.insert(0, str(Path(__file__).parents[2] / "apps" / "pc-worker"))

from sunday.autonomy.registry import FULL_AUTONOMY_ONLY_TOOLS, PHASE7_AUTONOMY_TOOL_IDS
from sunday.core.network_policy import OfflineLock, network_policy
from sunday.desktop.contracts import WindowIdentity, WindowRect
from sunday.device_protocol.contracts import DeviceTaskEnvelope
from sunday.files.path_safety import PathSafetyError
from sunday.security.approvals import ApprovalStore
from sunday.security.permission_broker import PermissionBroker, PolicyDecision
from sunday.tools.contracts import ToolError
from sunday.tools.registry import create_default_tool_registry
from sunday_worker.browser.adapter import LocalBrowserWorkerAdapter
from sunday_worker.browser.sessions import BrowserSessionRecord
from sunday_worker.cache import DurableEncryptedResultCache
from sunday_worker.config import WorkerConfig
from sunday_worker.dispatcher import execute, reset_worker_adapters
from sunday_worker.main import WorkerRuntime, _offline_locked
from sunday_worker.transport import WorkerTransport
from sunday_worker.vision.ocr import LocalOcrEngine
from sunday_worker.windows.desktop import LocalWindowsDesktopAdapter
from sunday_worker.windows.focus import FocusGuard
from sunday_worker.windows.verification import capture_window_state


def _make_envelope(
    device_id,
    *,
    tool_id: str = "worker.diagnostics",
    arguments: dict | None = None,
    idempotent: bool = True,
    autonomy_mode: str = "restricted",
) -> dict:
    return DeviceTaskEnvelope(
        correlation_id=uuid4(),
        account_id=uuid4(),
        device_id=device_id,
        dispatch_id=uuid4(),
        lease_id=uuid4(),
        task_id=uuid4(),
        invocation_id=uuid4(),
        tool_id=tool_id,
        arguments=arguments or {},
        proposal_hash="a" * 64,
        idempotency_key=uuid4(),
        credential_epoch=1,
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=2),
        cancellation_version=1,
        idempotent=idempotent,
        autonomy_mode=autonomy_mode,
    ).model_dump(mode="json")


# ---------------------------------------------------------------------------
# Part 1: Performance & Efficiency Tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_transport_concurrent_dispatch_and_immediate_cancel(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("SUNDAY_OFFLINE_LOCK", "off")
    network_policy.state_store.save(OfflineLock.UNLOCKED, reason="concurrent transport test")
    device_id = uuid4()
    received: list[dict] = []
    slow_started = asyncio.Event()
    fast_done = asyncio.Event()
    cancel_seen = asyncio.Event()

    async def on_message(msg: dict, send) -> None:
        kind = msg.get("message_type")
        if kind == "device.cancel":
            cancel_seen.set()
            return
        if kind == "device.task":
            if msg["arguments"].get("mode") == "slow":
                slow_started.set()
                await asyncio.sleep(2.0)
                await send({"message_type": "device.result", "invocation_id": msg["invocation_id"], "mode": "slow"})
            else:
                await send({"message_type": "device.result", "invocation_id": msg["invocation_id"], "mode": "fast"})
                fast_done.set()

    async def ws_handler(ws):
        hello = json.loads(await ws.recv())
        received.append(hello)
        slow_env = _make_envelope(device_id, arguments={"mode": "slow"})
        fast_env = _make_envelope(device_id, arguments={"mode": "fast"})
        await ws.send(json.dumps(slow_env))
        await asyncio.wait_for(slow_started.wait(), timeout=2.0)
        # Send fast task AND cancel while slow task is still sleeping
        await ws.send(json.dumps(fast_env))
        await ws.send(json.dumps({
            "message_type": "device.cancel",
            "correlation_id": str(uuid4()),
            "device_id": str(device_id),
            "dispatch_id": slow_env["dispatch_id"],
            "lease_id": slow_env["lease_id"],
            "invocation_id": slow_env["invocation_id"],
            "cancellation_version": 2,
        }))
        await asyncio.wait_for(fast_done.wait(), timeout=2.0)
        await asyncio.wait_for(cancel_seen.wait(), timeout=2.0)
        res_msg = json.loads(await ws.recv())
        received.append(res_msg)

    async with websockets.serve(ws_handler, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        cfg = WorkerConfig(
            cloud_url=f"ws://127.0.0.1:{port}/devices/connect",
            device_id=str(device_id),
            credential_epoch=1,
            max_concurrent_tasks=4,
            ws_max_message_size=1024 * 1024,
        )
        transport = WorkerTransport(
            cfg,
            credential="test-cred",
            on_message=on_message,
            offline_locked=lambda: False,
            on_connected=lambda send: send({"message_type": "device.hello", "device_id": str(device_id)}),
        )
        runner = asyncio.create_task(transport.run())
        await asyncio.wait_for(fast_done.wait(), timeout=3.0)
        await asyncio.wait_for(cancel_seen.wait(), timeout=3.0)
        await asyncio.sleep(0.1)
        transport.stop()
        await asyncio.wait_for(runner, timeout=3.0)

    assert fast_done.is_set()
    assert cancel_seen.is_set()
    assert any(m.get("mode") == "fast" for m in received)


def test_durable_wal_append_compaction_legacy_and_tamper(tmp_path: Path) -> None:
    cache_file = tmp_path / "wal_cache.enc"
    key = Fernet.generate_key()
    cache = DurableEncryptedResultCache(cache_file, maximum=2, fernet_key=key)

    def make_env(idemp: bool):
        return DeviceTaskEnvelope(
            correlation_id=uuid4(),
            account_id=uuid4(),
            device_id=uuid4(),
            dispatch_id=uuid4(),
            lease_id=uuid4(),
            task_id=uuid4(),
            invocation_id=uuid4(),
            proposal_hash="b" * 64,
            idempotency_key=uuid4(),
            credential_epoch=1,
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=2),
            cancellation_version=1,
            idempotent=idemp,
        )

    # Trigger > _compact_threshold (max(2*4, 64) = 64) WAL appends via updates/acks
    e1 = make_env(True)
    cache.record_pre_execution(e1, {"message_type": "device.ack"})
    cache.record_completed_before_upload(str(e1.idempotency_key), {"message_type": "device.result", "success": True})
    cache.mark_uploaded_pending_ack(str(e1.idempotency_key))
    assert cache.mark_acknowledged(str(e1.idempotency_key)) is True

    raw_lines = [ln for ln in cache_file.read_bytes().splitlines() if ln.strip()]
    assert len(raw_lines) >= 2  # Appended WAL lines instead of full rewrite

    # Force compaction threshold (4 initial + 70 acks -> compacted at 64, leaving 10 lines)
    for _ in range(70):
        cache.mark_acknowledged(str(e1.idempotency_key))
    compacted_lines = [ln for ln in cache_file.read_bytes().splitlines() if ln.strip()]
    assert len(compacted_lines) < 20

    # Reload and verify state preserved
    reloaded = DurableEncryptedResultCache(cache_file, maximum=2, fernet_key=key)
    assert reloaded.get(str(e1.idempotency_key)) == {"message_type": "device.result", "success": True}

    # Tamper detection still fails closed with InvalidToken
    raw = bytearray(cache_file.read_bytes())
    raw[-10] ^= 0xFF
    cache_file.write_bytes(bytes(raw))
    with pytest.raises(InvalidToken):
        DurableEncryptedResultCache(cache_file, maximum=2, fernet_key=key)


def test_offline_locked_stat_cache_tracks_file_changes(tmp_path: Path, monkeypatch) -> None:
    state_file = tmp_path / "sec_state.json"
    monkeypatch.setenv("SUNDAY_SECURITY_STATE_FILE", str(state_file))
    network_policy.state_store.save(OfflineLock.UNLOCKED, reason="init")
    assert _offline_locked() is False
    assert _offline_locked() is False  # Cache hit

    time.sleep(0.02)
    network_policy.state_store.save(OfflineLock.LOCKED, reason="locked now")
    assert _offline_locked() is True


def test_worker_batch_interpolation_stop_on_error_and_guards(tmp_path: Path) -> None:
    reset_worker_adapters()
    root = tmp_path / "ws"
    root.mkdir()
    out = execute(
        "worker.batch",
        "dev-1",
        "1.0",
        {
            "steps": [
                {"step_id": "s1", "tool_id": "files.create", "arguments": {"path": str(root / "a.txt"), "content": "hello"}},
                {"step_id": "s2", "tool_id": "files.hash", "arguments": {"path": "{{$steps.s1.path}}", "algorithm": "sha256"}},
                {"step_id": "s3", "tool_id": "files.read_text", "arguments": {"path": "{{$steps.s1.path}}"}},
            ],
            "stop_on_error": True,
        },
        approved_roots=[root],
    )
    assert out["all_succeeded"] is True
    assert out["completed_count"] == 3
    assert out["results"][1]["output"]["digest"] == out["results"][0]["output"]["sha256"]
    assert out["results"][2]["output"]["content"] == "hello"

    # Nested batch rejected
    with pytest.raises(ToolError, match="Nested worker.batch"):
        execute(
            "worker.batch",
            "dev-1",
            "1.0",
            {"steps": [{"step_id": "n1", "tool_id": "worker.batch", "arguments": {"steps": []}}]},
            approved_roots=[root],
        )

    # Restricted mode blocks full_autonomy-only sub-step
    res_restricted = execute(
        "worker.batch",
        "dev-1",
        "1.0",
        {"steps": [{"step_id": "r1", "tool_id": "system.run_command", "arguments": {"command": "echo hi"}}]},
        approved_roots=[root],
        autonomy_mode="restricted",
    )
    assert res_restricted["all_succeeded"] is False
    assert res_restricted["results"][0]["error_code"] == "permission_denied"
    reset_worker_adapters()


def test_desktop_fast_mode_skip_controls_and_ocr_downscale(tmp_path: Path) -> None:
    driver = MagicMock()
    driver.get_window_identity.return_value = WindowIdentity(
        hwnd=1234,
        title="Mock",
        class_name="MockClass",
        pid=99,
        process_name="notepad.exe",
        rect=WindowRect(left=0, top=0, right=400, bottom=300),
        backend="uia",
        binding_token="tok",
    )
    driver.get_foreground_hwnd.return_value = 1234
    snap, ctrls = capture_window_state(driver, 1234, skip_controls=True)
    assert snap.control_count == 0
    assert ctrls == []

    # OCR max_dimension downscaling preserves 0..1 normalized bbox
    img_path = tmp_path / "big.png"
    Image.new("RGB", (2000, 1000), color=(255, 255, 255)).save(img_path)
    seen_dims: list[tuple[int, int]] = []

    def fake_ocr(path_str: str):
        with Image.open(path_str) as im:
            seen_dims.append(im.size)
        return ([[[[100, 50], [200, 50], [200, 100], [100, 100]], "Hello", 0.99]], 0.01)

    engine = LocalOcrEngine(ocr_callable=fake_ocr)
    items, text, _warn = engine.run_ocr(
        img_path,
        screenshot_id="s1",
        captured_at="2026-01-01T00:00:00Z",
        max_dimension=1000,
    )
    assert seen_dims == [(1000, 500)]
    assert text == "Hello"
    assert abs(items[0].bbox.norm_x1 - 0.1) < 1e-3
    assert abs(items[0].bbox.norm_y1 - 0.1) < 1e-3


# ---------------------------------------------------------------------------
# Part 2: Full Autonomy Capabilities Tests
# ---------------------------------------------------------------------------


def test_checkpoints_create_and_rollback(tmp_path: Path) -> None:
    reset_worker_adapters()
    root = tmp_path / "ws"
    root.mkdir()
    target = root / "config.txt"
    target.write_text("v1", encoding="utf-8")
    new_file = root / "extra.txt"

    ckpt = execute(
        "worker.checkpoint_create",
        "dev-1",
        "1.0",
        {"paths": [str(target), str(new_file)], "label": "before edit"},
        approved_roots=[root],
        staging_dir=tmp_path / "staging",
    )
    target.write_text("v2-broken", encoding="utf-8")
    new_file.write_text("untracked", encoding="utf-8")

    rb = execute(
        "worker.checkpoint_rollback",
        "dev-1",
        "1.0",
        {"checkpoint_id": ckpt["checkpoint_id"], "remove_untracked": True},
        approved_roots=[root],
        staging_dir=tmp_path / "staging",
    )
    assert rb["verified"] is True
    assert target.read_text(encoding="utf-8") == "v1"
    assert not new_file.exists()
    reset_worker_adapters()


def test_persistent_terminal_and_background_process(tmp_path: Path) -> None:
    reset_worker_adapters()
    root = tmp_path / "ws"
    root.mkdir()

    # Terminal lifecycle
    shell_arg = "cmd" if sys.platform == "win32" else "sh"
    opened = execute(
        "terminal.open",
        "dev-1",
        "1.0",
        {"cwd": str(root), "shell": shell_arg},
        approved_roots=[root],
        autonomy_mode="full_autonomy",
    )
    sid = opened["session_id"]
    wr = execute(
        "terminal.write",
        "dev-1",
        "1.0",
        {"session_id": sid, "data": "echo TERM_PING_OK", "wait_ms": 400},
        approved_roots=[root],
        autonomy_mode="full_autonomy",
    )
    rd = execute(
        "terminal.read",
        "dev-1",
        "1.0",
        {"session_id": sid, "wait_ms": 200},
        approved_roots=[root],
        autonomy_mode="full_autonomy",
    )
    assert "TERM_PING_OK" in (wr["output"] + rd["output"])
    closed = execute(
        "terminal.close",
        "dev-1",
        "1.0",
        {"session_id": sid},
        approved_roots=[root],
        autonomy_mode="full_autonomy",
    )
    assert closed["closed"] is True

    # Background process lifecycle
    job = execute(
        "process.start",
        "dev-1",
        "1.0",
        {
            "command": "python bg_test",
            "argv": [sys.executable, "-c", "import time, sys; print('BG_OUT', flush=True); time.sleep(5)"],
            "cwd": str(root),
            "label": "bg-test",
        },
        approved_roots=[root],
        autonomy_mode="full_autonomy",
    )
    jid = job["job_id"]
    time.sleep(0.35)
    st = execute("process.status", "dev-1", "1.0", {"job_id": jid}, approved_roots=[root], autonomy_mode="full_autonomy")
    assert st["running_count"] == 1
    logs = execute("process.logs", "dev-1", "1.0", {"job_id": jid}, approved_roots=[root], autonomy_mode="full_autonomy")
    assert "BG_OUT" in logs["stdout"]
    killed = execute("process.kill", "dev-1", "1.0", {"job_id": jid}, approved_roots=[root], autonomy_mode="full_autonomy")
    assert killed["killed"] is True
    reset_worker_adapters()


def test_extended_files_tools_and_zip_slip_guard(tmp_path: Path) -> None:
    reset_worker_adapters()
    root = tmp_path / "ws"
    root.mkdir()
    sub = root / "sub" / "nested"

    mk = execute("files.mkdir", "dev-1", "1.0", {"path": str(sub)}, approved_roots=[root])
    assert mk["created"] is True

    f1 = sub / "one.txt"
    f2 = sub / "two.txt"
    f1.write_text("alpha beta", encoding="utf-8")
    f2.write_text("gamma delta", encoding="utf-8")

    # Watch poll
    w = execute("files.watch_poll", "dev-1", "1.0", {"action": "start", "root_path": str(root)}, approved_roots=[root])
    f3 = sub / "three.txt"
    f3.write_text("new file", encoding="utf-8")
    poll = execute("files.watch_poll", "dev-1", "1.0", {"action": "poll", "watch_id": w["watch_id"]}, approved_roots=[root])
    assert str(f3) in poll["added"]
    execute("files.watch_poll", "dev-1", "1.0", {"action": "stop", "watch_id": w["watch_id"]}, approved_roots=[root])

    # Apply patch atomic all-or-nothing
    with pytest.raises(ToolError, match="not found"):
        execute(
            "files.apply_patch",
            "dev-1",
            "1.0",
            {
                "edits": [
                    {"path": str(f1), "old_text": "alpha", "new_text": "ALPHA"},
                    {"path": str(f2), "old_text": "NONEXISTENT", "new_text": "X"},
                ]
            },
            approved_roots=[root],
        )
    assert f1.read_text(encoding="utf-8") == "alpha beta"  # Unchanged!

    patched = execute(
        "files.apply_patch",
        "dev-1",
        "1.0",
        {
            "edits": [
                {"path": str(f1), "old_text": "alpha", "new_text": "ALPHA"},
                {"path": str(f2), "old_text": "gamma", "new_text": "GAMMA"},
            ]
        },
        approved_roots=[root],
        staging_dir=tmp_path / "staging",
    )
    assert patched["total_replacements"] == 2
    assert f1.read_text(encoding="utf-8") == "ALPHA beta"
    assert f2.read_text(encoding="utf-8") == "GAMMA delta"

    # Archive create + extract + zip-slip rejection
    zpath = root / "bundle.zip"
    arc = execute(
        "files.archive",
        "dev-1",
        "1.0",
        {"action": "create", "archive_path": str(zpath), "source_paths": [str(f1), str(f2)], "format": "zip"},
        approved_roots=[root],
    )
    assert arc["member_count"] == 2
    ext_dir = root / "extracted"
    ext = execute(
        "files.archive",
        "dev-1",
        "1.0",
        {"action": "extract", "archive_path": str(zpath), "output_dir": str(ext_dir), "format": "zip"},
        approved_roots=[root],
    )
    assert (ext_dir / "one.txt").read_text(encoding="utf-8") == "ALPHA beta"

    evil_zip = root / "evil.zip"
    with zipfile.ZipFile(evil_zip, "w") as zf:
        zf.writestr("../../outside.txt", "pwn")
    with pytest.raises(PathSafetyError, match="Zip-slip"):
        execute(
            "files.archive",
            "dev-1",
            "1.0",
            {"action": "extract", "archive_path": str(evil_zip), "output_dir": str(ext_dir), "format": "zip"},
            approved_roots=[root],
        )

    # Delete directory refuses approved root and non-empty without recursive
    with pytest.raises(PathSafetyError, match="approved root"):
        execute("files.delete_directory", "dev-1", "1.0", {"path": str(root), "recursive": True}, approved_roots=[root])
    with pytest.raises(ToolError, match="not empty"):
        execute("files.delete_directory", "dev-1", "1.0", {"path": str(sub), "recursive": False}, approved_roots=[root])
    del_res = execute("files.delete_directory", "dev-1", "1.0", {"path": str(sub), "recursive": True}, approved_roots=[root])
    assert del_res["deleted"] is True and not sub.exists()
    reset_worker_adapters()


def test_system_tools_and_offline_lock_package_guard(monkeypatch) -> None:
    info = execute("system.info", "dev-1", "1.0", {"include_ports": False})
    assert info["cpu_count"] >= 1
    assert info["memory_total_mb"] > 0

    if sys.platform == "win32":
        svcs = execute("system.services", "dev-1", "1.0", {"action": "list", "limit": 5})
        assert len(svcs["services"]) >= 1
        reg = execute(
            "windows.registry",
            "dev-1",
            "1.0",
            {"action": "query", "hive": "HKCU", "subkey": "Environment"},
        )
        assert reg["action"] == "query"
        with pytest.raises(ToolError, match="Full Autonomy"):
            execute(
                "windows.registry",
                "dev-1",
                "1.0",
                {"action": "set", "hive": "HKCU", "subkey": "Software\\SundayTest", "value_name": "x", "value": "1"},
                autonomy_mode="restricted",
            )

    monkeypatch.setenv("SUNDAY_OFFLINE_LOCK", "on")
    network_policy.state_store.save(OfflineLock.LOCKED, reason="pkg offline test")
    with pytest.raises(ToolError, match="OFFLINE LOCK"):
        execute(
            "system.packages",
            "dev-1",
            "1.0",
            {"manager": "pip", "action": "install", "package": "requests"},
            autonomy_mode="full_autonomy",
        )
    network_policy.state_store.save(OfflineLock.UNLOCKED, reason="cleanup")


def test_desktop_extended_tools_guards_and_mocked_dispatch() -> None:
    driver = MagicMock()
    focus_guard = MagicMock(spec=FocusGuard)
    adapter = LocalWindowsDesktopAdapter(driver=driver, focus_guard=focus_guard, autonomy_mode="restricted")

    with pytest.raises(ToolError, match="Full Autonomy"):
        adapter.execute("desktop.hotkey_global", {"keys": "^a"})

    adapter.update_scope(autonomy_mode="full_autonomy")
    with pytest.raises(ToolError, match="ctrl\\+alt\\+del"):
        adapter.execute("desktop.hotkey_global", {"keys": "ctrl+alt+del"})

    focus_guard.assert_window_focused.return_value = WindowIdentity(
        hwnd=42,
        title="App",
        class_name="App",
        pid=100,
        process_name="notepad.exe",
        rect=WindowRect(left=10, top=10, right=100, bottom=100),
        binding_token="tok42",
    )
    if sys.platform != "win32":
        pytest.skip("Windows-only desktop.pointer_action bounds check")
    with pytest.raises(ToolError, match="outside window rect"):
        adapter.execute("desktop.pointer_action", {"hwnd": 42, "action": "right_click", "x": 500, "y": 500})


def test_browser_autonomy_tools_with_mock_session(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("SUNDAY_OFFLINE_LOCK", "off")
    network_policy.state_store.save(OfflineLock.UNLOCKED, reason="browser autonomy test")
    adapter = LocalBrowserWorkerAdapter(approved_roots=[tmp_path], staging_dir=tmp_path / "stage")

    fake_page = MagicMock()
    fake_page.url = "https://example.com/report"
    fake_page.title.return_value = "Report"
    fake_page.is_closed.return_value = False
    fake_page.pdf.return_value = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF"
    fake_page.evaluate.return_value = {
        "title": "Report",
        "visible_text": "Report body",
        "headings": [],
        "elements": [],
        "scroll_x": 0,
        "scroll_y": 0,
    }

    rec = BrowserSessionRecord(
        session_id="s1",
        persistence_mode="ephemeral",  # type: ignore[arg-type]
        context=MagicMock(),
        tabs={"tab_1": fake_page},
        active_tab_id="tab_1",
        network_events=[
            {"url": "https://example.com/ok", "method": "GET", "status": 200, "blocked": False},
            {"url": "https://example.com/missing", "method": "GET", "status": 404, "blocked": False},
        ],
        dialog_events=[{"tab_id": "tab_1", "type": "alert", "message": "Hi", "action": "dismiss"}],
    )
    adapter.sessions._sessions["s1"] = rec

    try:
        dlg = adapter.execute("browser.handle_dialog", {"session_id": "s1", "action": "accept", "prompt_text": "yes"})
        assert dlg["configured"] is True
        assert rec.dialog_policy == {"action": "accept", "prompt_text": "yes"}

        nlog = adapter.execute("browser.network_log", {"session_id": "s1", "failed_only": True})
        assert len(nlog["requests"]) == 1
        assert nlog["requests"][0]["status"] == 404

        wait_out = adapter.execute("browser.wait_for", {"session_id": "s1", "load_state": "networkidle"})
        assert wait_out["matched"] is True

        pdf_out = adapter.execute("browser.pdf_export", {"session_id": "s1", "output_path": str(tmp_path / "out.pdf")})
        assert pdf_out["verified"] is True
        assert (tmp_path / "out.pdf").is_file()
    finally:
        adapter.close()


def test_permission_broker_gates_full_autonomy_tools(tmp_path: Path) -> None:
    reg = create_default_tool_registry()
    registered_ids = {t.tool_id for t in reg.list_tools()}
    assert set(PHASE7_AUTONOMY_TOOL_IDS) <= registered_ids
    assert not any("eval" in tid or "execute_js" in tid or "run_script" in tid for tid in registered_ids)

    broker = PermissionBroker(reg, ApprovalStore())
    base_ctx = {
        "account_id": "acc1",
        "owner_id": "own1",
        "task_id": str(uuid4()),
        "step_id": "s1",
        "approved_roots": [str(tmp_path)],
        "operating_mode": "local",
        "offline_lock": "unlocked",
    }

    for tid in ("terminal.open", "process.start", "desktop.hotkey_global", "files.delete_directory"):
        t_args = {"path": str(tmp_path / "d")} if tid == "files.delete_directory" else {}
        dec_restricted = broker.check_tool(tid, {**base_ctx, "autonomy_mode": "restricted", "arguments": t_args})
        assert dec_restricted.decision == PolicyDecision.DENY, f"{tid} must be denied in restricted mode"

        dec_full = broker.check_tool(tid, {**base_ctx, "autonomy_mode": "full_autonomy", "arguments": t_args})
        if tid == "files.delete_directory":
            assert dec_full.decision == PolicyDecision.REQUIRE_APPROVAL, f"{tid} must require approval in full_autonomy mode"
        else:
            assert dec_full.decision == PolicyDecision.ALLOW, f"{tid} must be allowed in full_autonomy mode"
