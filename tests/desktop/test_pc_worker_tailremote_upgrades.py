"""End-to-end pipeline & unit tests for TailRemote-inspired pc-worker Windows upgrades."""

from __future__ import annotations

import ctypes
import hashlib
from pathlib import Path
import subprocess
import sys
import time
from uuid import uuid4

from PIL import Image
import pytest

worker_root = Path(__file__).resolve().parents[2] / "apps" / "pc-worker"
if str(worker_root) not in sys.path:
    sys.path.insert(0, str(worker_root))

from sunday import native_bridge
from sunday.cognition.schemas import ActionProposal
from sunday.desktop import CloudDesktopFacade
from sunday.device_protocol.contracts import DeviceHello, DeviceTaskEnvelope, DeviceTaskResult
from sunday.devices.service import DeviceService
from sunday.security.approvals import ApprovalStore
from sunday.security.permission_broker import PermissionBroker
from sunday.tools import ToolContract, ToolError, ToolExecutor, create_default_tool_registry
from sunday_worker.cache import EncryptedResultCache
from sunday_worker.config import WorkerConfig
from sunday_worker.dispatcher import execute as worker_execute, reset_worker_adapters
from sunday_worker.main import WorkerRuntime
from sunday_worker.windows import native_input, probes
from sunday_worker.windows.focus import FocusGuard
from sunday_worker.windows.pointer import click_window_point
from sunday_worker.windows.windows import Win32WindowDriver


LIVE_UPGRADE_WINDOW_SCRIPT = """
import win32gui, win32con, win32api

BTN_ID = 301
EDIT_ID = 302
RO_EDIT_ID = 303
PASS_ID = 304
LBL_ID = 305
h_edit = None
h_lbl = None

def wnd_proc(hwnd, msg, wparam, lparam):
    if msg == win32con.WM_COMMAND and (wparam & 0xFFFF) == BTN_ID:
        txt = win32gui.GetWindowText(h_edit)
        win32gui.SetWindowText(h_lbl, "Clicked:" + txt)
        return 0
    if msg == win32con.WM_DESTROY:
        win32gui.PostQuitMessage(0)
        return 0
    return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)

wc = win32gui.WNDCLASS()
wc.lpfnWndProc = wnd_proc
wc.lpszClassName = "SundayUpgradeTestWinClass"
wc.hInstance = win32api.GetModuleHandle(None)
wc.hbrBackground = win32con.COLOR_WINDOW + 1
cls = win32gui.RegisterClass(wc)
hwnd = win32gui.CreateWindow(
    cls, "SundayUpgradeTestWin",
    win32con.WS_OVERLAPPEDWINDOW | win32con.WS_VISIBLE,
    160, 160, 500, 280, 0, 0, wc.hInstance, None
)
h_edit = win32gui.CreateWindow(
    "EDIT", "",
    win32con.WS_CHILD | win32con.WS_VISIBLE | win32con.WS_BORDER | win32con.ES_AUTOHSCROLL,
    20, 20, 260, 28, hwnd, EDIT_ID, wc.hInstance, None
)
win32gui.CreateWindow(
    "EDIT", "LockedValue",
    win32con.WS_CHILD | win32con.WS_VISIBLE | win32con.WS_BORDER | win32con.ES_READONLY,
    20, 56, 260, 28, hwnd, RO_EDIT_ID, wc.hInstance, None
)
win32gui.CreateWindow(
    "EDIT", "MySecretPw",
    win32con.WS_CHILD | win32con.WS_VISIBLE | win32con.WS_BORDER | win32con.ES_PASSWORD,
    20, 92, 260, 28, hwnd, PASS_ID, wc.hInstance, None
)
win32gui.CreateWindow(
    "BUTTON", "SubmitUpgrade",
    win32con.WS_CHILD | win32con.WS_VISIBLE | win32con.BS_PUSHBUTTON,
    20, 132, 140, 34, hwnd, BTN_ID, wc.hInstance, None
)
h_lbl = win32gui.CreateWindow(
    "STATIC", "Waiting",
    win32con.WS_CHILD | win32con.WS_VISIBLE,
    20, 176, 400, 28, hwnd, LBL_ID, wc.hInstance, None
)
win32gui.PumpMessages()
"""

OVERLAY_WINDOW_SCRIPT = """
import sys, win32gui, win32con, win32api
x, y, w, h = int(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3]), int(sys.argv[4])
def wnd_proc(hwnd, msg, wparam, lparam):
    if msg == win32con.WM_DESTROY:
        win32gui.PostQuitMessage(0)
        return 0
    return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)
wc = win32gui.WNDCLASS()
wc.lpfnWndProc = wnd_proc
wc.lpszClassName = "SundayOverlayTestClass"
wc.hInstance = win32api.GetModuleHandle(None)
wc.hbrBackground = win32con.COLOR_WINDOW + 2
cls = win32gui.RegisterClass(wc)
hwnd = win32gui.CreateWindowEx(
    win32con.WS_EX_TOPMOST | 0x08000000,
    cls, "SundayOverlayTestWin",
    win32con.WS_POPUP | win32con.WS_VISIBLE,
    x, y, w, h, 0, 0, wc.hInstance, None
)
win32gui.PumpMessages()
"""


def _make_pipeline(tmp_path: Path):
    from cryptography.fernet import Fernet

    approved = tmp_path / "approved"
    approved.mkdir(parents=True, exist_ok=True)
    staging = tmp_path / "staging"
    staging.mkdir(parents=True, exist_ok=True)

    reg = create_default_tool_registry()
    store = ApprovalStore()
    broker = PermissionBroker(reg, store)
    dev_svc = DeviceService()
    account_id = uuid4()
    chal, secret = dev_svc.create_challenge(account_id)
    dev, _cred = dev_svc.enroll(account_id, chal.id, secret, "Upgrade-PC")

    cfg = WorkerConfig(
        cloud_url="wss://cloud.example.test/devices/connect",
        device_id=str(dev.id),
        credential_epoch=dev.credential_epoch,
        cache_path=staging / "worker_cache.enc",
        approved_roots=(str(approved),),
    )

    def _exec(tool_id, worker_id, protocol_version, arguments=None, *, approved_roots=None, autonomy_mode="restricted"):
        return worker_execute(
            tool_id,
            worker_id,
            protocol_version,
            arguments,
            approved_roots=approved_roots,
            staging_dir=staging,
            autonomy_mode=autonomy_mode,
        )

    runtime = WorkerRuntime(
        cfg,
        cache=EncryptedResultCache(Fernet.generate_key(), maximum=32),
        executor=_exec,
        approved_roots=[str(approved)],
    )
    hello = DeviceHello.model_validate(runtime.hello_message())
    dev_svc.heartbeat(dev, hello.capabilities)

    async def dispatch_to_worker(envelope: DeviceTaskEnvelope, contract: ToolContract) -> DeviceTaskResult:
        leased = dev_svc.create_tool_dispatch(
            account_id=account_id,
            device_id=dev.id,
            task_id=envelope.task_id,
            tool_id=envelope.tool_id,
            tool_version=envelope.tool_version,
            arguments=envelope.arguments,
            proposal_hash=envelope.proposal_hash,
            idempotency_key=envelope.idempotency_key,
            invocation_id=envelope.invocation_id,
            idempotent=envelope.idempotent,
            target_binding=envelope.target_binding,
            approval_receipt=envelope.approval_receipt,
            required_capability=envelope.required_capability,
            autonomy_mode=envelope.autonomy_mode,
        )
        sent: list[dict] = []

        async def _send(msg: dict) -> None:
            sent.append(msg)

        await runtime.handle_message(leased.model_dump(mode="json"), _send)
        result_msg = next((m for m in sent if m.get("message_type") == "device.result"), None)
        if result_msg is None:
            reject_msg = next((m for m in sent if m.get("message_type") == "device.reject"), None)
            raise RuntimeError(reject_msg["reason"] if reject_msg else "worker rejected dispatch")
        parsed = DeviceTaskResult.model_validate(result_msg)
        dev_svc.accept_result(dev, parsed)
        return parsed

    executor = ToolExecutor(registry=reg, broker=broker, approval_store=store, device_dispatcher=dispatch_to_worker)
    facade = CloudDesktopFacade(executor)
    return account_id, dev, executor, facade


def test_native_input_struct_virtualdesk_and_key_parser():
    if sys.platform == "win32" and ctypes.sizeof(ctypes.c_void_p) == 8:
        assert ctypes.sizeof(native_input.INPUT) == 40

    # Negative-origin secondary monitor at (-1920, 0) on a 3840x1080 virtual desktop
    ax, ay = native_input.screen_to_virtual_absolute(-1920, 0, virtual_rect=(-1920, 0, 3840, 1080))
    assert (ax, ay) == (0, 0)
    ax_mid, ay_mid = native_input.screen_to_virtual_absolute(0, 540, virtual_rect=(-1920, 0, 3840, 1080))
    assert 32000 <= ax_mid <= 33500
    assert 32000 <= ay_mid <= 33500

    # Key parser: chords, pywinauto sequences, extended keys, and Unicode
    steps_chord = native_input.parse_key_sequence("Ctrl+Shift+P", is_shortcut=True)
    assert any(s[0] == "scan" and s[1] == 0x1D and not s[3] for s in steps_chord)  # Ctrl down
    assert any(s[0] == "scan" and s[1] == 0x2A and not s[3] for s in steps_chord)  # Shift down
    assert any(s[0] == "scan" and s[1] == 0x19 and not s[3] for s in steps_chord)  # P down

    steps_alt_f4 = native_input.parse_key_sequence("%{F4}", is_shortcut=True)
    assert any(s[0] == "scan" and s[1] == 0x38 for s in steps_alt_f4)  # Alt
    assert any(s[0] == "scan" and s[1] == 0x3E for s in steps_alt_f4)  # F4

    steps_del = native_input.parse_key_sequence("{DELETE}", is_shortcut=True)
    assert steps_del[0] == ("scan", 0x53, True, False)  # Extended E0 scan code

    steps_uni = native_input.parse_key_sequence("日本🚀", is_shortcut=False)
    assert all(s[0] == "unicode" for s in steps_uni)
    assert len(steps_uni) == 8  # 2 BMP chars (4) + 1 surrogate pair (4)


def test_cursor_shape_mapping_edge_cases():
    assert probes.map_cursor_handle_to_shape(1234, flags=0, mouse_present=True) == "none"
    assert probes.map_cursor_handle_to_shape(0, flags=1, mouse_present=True) == "default"
    assert probes.map_cursor_handle_to_shape(999, flags=1, mouse_present=True, handle_map={999: "wait"}) == "wait"
    assert probes.map_cursor_handle_to_shape(777, flags=1, mouse_present=True, handle_map={999: "wait"}) == "default"


@pytest.mark.skipif(sys.platform != "win32", reason="Live Windows pipeline test")
@pytest.mark.asyncio
async def test_live_pipeline_all_tailremote_upgrades(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    reset_worker_adapters()
    account_id, dev, executor, facade = _make_pipeline(tmp_path)
    task_id = uuid4()

    proc = subprocess.Popen([sys.executable, "-c", LIVE_UPGRADE_WINDOW_SCRIPT])
    overlay_proc = None
    import os
    import sunday_worker.windows.processes as win_processes

    test_pids = {proc.pid}
    _orig_is_elevated = win_processes.is_process_elevated
    if _orig_is_elevated(os.getpid()) is True:
        def _test_is_elevated(pid: int):
            if int(pid) in test_pids:
                return False
            return _orig_is_elevated(pid)

        monkeypatch.setattr(win_processes, "is_process_elevated", _test_is_elevated)
    try:
        target_win = None
        for _ in range(50):
            r = await facade.invoke(
                "desktop.list_windows",
                {"title_contains": "SundayUpgradeTestWin"},
                task_id=task_id,
                step_id="u_list",
                account_id=str(account_id),
                device_id=dev.id,
            )
            if r.success and r.output.get("windows"):
                target_win = r.output["windows"][0]
                break
            time.sleep(0.1)
        assert target_win is not None
        hwnd = int(target_win["hwnd"])
        pid = int(target_win["pid"])
        token = str(target_win["binding_token"])

        # Focus window
        r_focus = await facade.invoke(
            "desktop.focus_window",
            {"hwnd": hwnd, "expected_pid": pid, "binding_token": token},
            task_id=task_id,
            step_id="u_focus",
            account_id=str(account_id),
            device_id=dev.id,
        )
        assert r_focus.success is True
        assert r_focus.output["state"]["secure_desktop_active"] is False
        assert isinstance(r_focus.output["state"]["cursor_shape"], str)

        # 1. TextFocusProbe: writable Edit vs ReadOnly Edit vs Password Edit vs Button
        # Focus normal Edit (302) via click_control
        r_click_edit = await facade.invoke(
            "desktop.click_control",
            {"hwnd": hwnd, "selector": {"automation_id": "302"}, "binding_token": token, "fast_mode": True},
            task_id=task_id,
            step_id="u_click_edit",
            account_id=str(account_id),
            device_id=dev.id,
        )
        assert r_click_edit.success is True
        obs_edit = await facade.invoke(
            "desktop.observe_state",
            {"hwnd": hwnd, "binding_token": token, "fast_mode": True},
            task_id=task_id,
            step_id="u_obs_edit",
            account_id=str(account_id),
            device_id=dev.id,
        )
        assert obs_edit.success is True
        tf_edit = obs_edit.output["state"]["text_focus"]
        assert tf_edit["available"] is True
        assert tf_edit["is_editable_text"] is True
        assert tf_edit["is_writable"] is True
        assert tf_edit["is_password"] is False

        # Deliver non-secret text via native SendInput through desktop.send_keys and read back!
        r_keys_plain = await facade.invoke(
            "desktop.send_keys",
            {
                "hwnd": hwnd,
                "binding_token": token,
                "keys": "NativeOK-",
                "is_shortcut": False,
                "verified_field": True,
                "fast_mode": True,
            },
            task_id=task_id,
            step_id="u_send_plain_ok",
            account_id=str(account_id),
            device_id=dev.id,
            autonomy_mode="full_autonomy",
        )
        assert r_keys_plain.success is True
        r_read_plain = await facade.invoke(
            "desktop.read_control",
            {"hwnd": hwnd, "selector": {"automation_id": "302"}, "binding_token": token},
            task_id=task_id,
            step_id="u_read_edit_plain",
            account_id=str(account_id),
            device_id=dev.id,
        )
        assert r_read_plain.success is True
        assert r_read_plain.output["text_value"] == "NativeOK-"

        # Deliver secret-shaped text with verified_field=True on writable Edit -> succeeds (redacted on readback)
        r_keys = await facade.invoke(
            "desktop.send_keys",
            {
                "hwnd": hwnd,
                "binding_token": token,
                "keys": "sk-1234567890abcdef",
                "is_shortcut": False,
                "verified_field": True,
                "fast_mode": True,
            },
            task_id=task_id,
            step_id="u_send_secret_ok",
            account_id=str(account_id),
            device_id=dev.id,
            autonomy_mode="full_autonomy",
        )
        assert r_keys.success is True
        r_read = await facade.invoke(
            "desktop.read_control",
            {"hwnd": hwnd, "selector": {"automation_id": "302"}, "binding_token": token},
            task_id=task_id,
            step_id="u_read_edit",
            account_id=str(account_id),
            device_id=dev.id,
        )
        assert r_read.success is True
        assert "NativeOK-" in r_read.output["text_value"]

        # Focus ReadOnly Edit (303) -> TextFocusProbe reports NOT writable -> secret send_keys rejected!
        await facade.invoke(
            "desktop.click_control",
            {"hwnd": hwnd, "selector": {"automation_id": "303"}, "binding_token": token, "fast_mode": True},
            task_id=task_id,
            step_id="u_click_ro",
            account_id=str(account_id),
            device_id=dev.id,
        )
        obs_ro = await facade.invoke(
            "desktop.observe_state",
            {"hwnd": hwnd, "binding_token": token, "fast_mode": True},
            task_id=task_id,
            step_id="u_obs_ro",
            account_id=str(account_id),
            device_id=dev.id,
        )
        tf_ro = obs_ro.output["state"]["text_focus"]
        assert tf_ro["available"] is True
        assert tf_ro["is_writable"] is False
        assert tf_ro["is_editable_text"] is False

        r_keys_ro = await facade.invoke(
            "desktop.send_keys",
            {
                "hwnd": hwnd,
                "binding_token": token,
                "keys": "sk-1234567890abcdef",
                "is_shortcut": False,
                "verified_field": True,
                "fast_mode": True,
            },
            task_id=task_id,
            step_id="u_send_secret_ro",
            account_id=str(account_id),
            device_id=dev.id,
            autonomy_mode="full_autonomy",
        )
        assert r_keys_ro.success is False
        assert r_keys_ro.error.code == "unverified_sensitive_field"

        # Focus Password Edit (304) -> is_password True & name masked!
        await facade.invoke(
            "desktop.click_control",
            {"hwnd": hwnd, "selector": {"automation_id": "304"}, "binding_token": token, "fast_mode": True},
            task_id=task_id,
            step_id="u_click_pw",
            account_id=str(account_id),
            device_id=dev.id,
        )
        obs_pw = await facade.invoke(
            "desktop.observe_state",
            {"hwnd": hwnd, "binding_token": token, "fast_mode": True},
            task_id=task_id,
            step_id="u_obs_pw",
            account_id=str(account_id),
            device_id=dev.id,
        )
        tf_pw = obs_pw.output["state"]["text_focus"]
        assert tf_pw["available"] is True
        assert tf_pw["is_password"] is True
        assert tf_pw["name"] == ""

        # 2. Point-target probe + occlusion guard with real topmost overlay window
        r_insp = await facade.invoke(
            "desktop.inspect_window",
            {"hwnd": hwnd},
            task_id=task_id,
            step_id="u_insp",
            account_id=str(account_id),
            device_id=dev.id,
        )
        btn_ctrl = next(c for c in r_insp.output["controls"] if c["automation_id"] == "301")
        br = btn_ctrl["rect"]
        bx = (br["left"] + br["right"]) // 2
        by = (br["top"] + br["bottom"]) // 2

        overlay_proc = subprocess.Popen([
            sys.executable,
            "-c",
            OVERLAY_WINDOW_SCRIPT,
            str(br["left"] - 20),
            str(br["top"] - 20),
            str((br["right"] - br["left"]) + 40),
            str((br["bottom"] - br["top"]) + 40),
        ])
        test_pids.add(overlay_proc.pid)
        import win32gui

        ov_hwnd = 0
        for _ in range(40):
            ov_hwnd = win32gui.FindWindow(None, "SundayOverlayTestWin")
            if ov_hwnd:
                break
            time.sleep(0.05)
        assert ov_hwnd != 0

        pt_over = probes.probe_point_target(bx, by)
        assert pt_over.kind == "app"
        assert pt_over.root_hwnd == ov_hwnd

        with pytest.raises(ToolError) as exc_occ:
            click_window_point(Win32WindowDriver(), FocusGuard(Win32WindowDriver()), hwnd, bx, by, binding_token=token)
        assert exc_occ.value.detail.code == "target_occluded"

        # Dismiss overlay and click SubmitUpgrade via desktop.pointer_action (double_click)
        overlay_proc.terminate()
        overlay_proc.wait(timeout=5)
        overlay_proc = None

        r_ptr = await facade.invoke(
            "desktop.pointer_action",
            {"hwnd": hwnd, "action": "double_click", "x": bx, "y": by, "binding_token": token},
            task_id=task_id,
            step_id="u_ptr_click",
            account_id=str(account_id),
            device_id=dev.id,
            autonomy_mode="full_autonomy",
        )
        assert r_ptr.success is True
        assert r_ptr.output["point_target"]["root_hwnd"] == hwnd

        r_lbl = await facade.invoke(
            "desktop.read_control",
            {"hwnd": hwnd, "selector": {"automation_id": "305"}, "binding_token": token},
            task_id=task_id,
            step_id="u_read_lbl",
            account_id=str(account_id),
            device_id=dev.id,
        )
        assert "Clicked:NativeOK-" in r_lbl.output["text_value"]

        # 3. DXGI capture + cursor_shape in desktop.capture_screenshot & vision.capture_region + mss fallback
        r_dshot = await facade.invoke(
            "desktop.capture_screenshot",
            {},
            task_id=task_id,
            step_id="u_dshot",
            account_id=str(account_id),
            device_id=dev.id,
        )
        assert r_dshot.success is True
        assert r_dshot.output["capture_backend"] in {"dxgi", "gdi_native", "mss"}
        assert r_dshot.output["cursor_shape"] != ""
        p_d = Path(r_dshot.output["local_path"])
        assert hashlib.sha256(p_d.read_bytes()).hexdigest() == r_dshot.output["image_sha256"]
        with Image.open(p_d) as im:
            assert im.size == (r_dshot.output["width"], r_dshot.output["height"])

        r_vshot = await executor.execute(
            ActionProposal(
                tool_id="vision.capture_region",
                arguments={
                    "monitor_index": 1,
                    "redaction_regions": [{"x1": 0, "y1": 0, "x2": 20, "y2": 20}],
                },
                target_binding="vision:monitor:1",
            ),
            task_id=task_id,
            step_id="u_vshot",
            account_id=str(account_id),
            device_id=dev.id,
            extra_context={"require_device_connected": True},
        )
        assert r_vshot.success is True
        assert r_vshot.output["capture_backend"] in {"dxgi", "gdi_native", "mss"}
        with Image.open(r_vshot.output["local_path"]) as vim:
            assert vim.getpixel((5, 5)) == (0, 0, 0)

        # Fallback to mss when SUNDAY_DISABLE_NATIVE=1
        monkeypatch.setenv("SUNDAY_DISABLE_NATIVE", "1")
        monkeypatch.setattr(native_bridge, "_LIB", None)
        monkeypatch.setattr(native_bridge, "_LOAD_ATTEMPTED", False)
        r_dshot_mss = await facade.invoke(
            "desktop.capture_screenshot",
            {},
            task_id=task_id,
            step_id="u_dshot_mss",
            account_id=str(account_id),
            device_id=dev.id,
        )
        assert r_dshot_mss.success is True
        assert r_dshot_mss.output["capture_backend"] == "mss"

        # 4. Secure desktop error propagation through real ToolExecutor pipeline
        monkeypatch.setattr(probes, "is_secure_desktop_active", lambda: (True, "Winlogon"))
        monkeypatch.setattr("sunday_worker.windows.focus.is_secure_desktop_active", lambda: (True, "Winlogon"))
        monkeypatch.setattr("sunday_worker.windows.desktop.is_secure_desktop_active", lambda: (True, "Winlogon"))
        monkeypatch.setattr("sunday_worker.vision.capture.is_secure_desktop_active", lambda: (True, "Winlogon"))

        r_sec_focus = await facade.invoke(
            "desktop.focus_window",
            {"hwnd": hwnd},
            task_id=task_id,
            step_id="u_sec_focus",
            account_id=str(account_id),
            device_id=dev.id,
        )
        assert r_sec_focus.success is False
        assert r_sec_focus.error.code == "secure_desktop_active"

        r_sec_shot = await facade.invoke(
            "desktop.capture_screenshot",
            {},
            task_id=task_id,
            step_id="u_sec_shot",
            account_id=str(account_id),
            device_id=dev.id,
        )
        assert r_sec_shot.success is False
        assert r_sec_shot.error.code == "secure_desktop_active"

        r_sec_vis = await executor.execute(
            ActionProposal(
                tool_id="vision.capture_region",
                arguments={"monitor_index": 1},
                target_binding="vision:monitor:1",
            ),
            task_id=task_id,
            step_id="u_sec_vis",
            account_id=str(account_id),
            device_id=dev.id,
            extra_context={"require_device_connected": True},
        )
        assert r_sec_vis.success is False
        assert r_sec_vis.error.code == "secure_desktop_active"
    finally:
        # Restore native bridge singleton cleanly for subsequent tests
        monkeypatch.delenv("SUNDAY_DISABLE_NATIVE", raising=False)
        native_bridge._LIB = None
        native_bridge._LOAD_ATTEMPTED = False
        if overlay_proc is not None:
            overlay_proc.terminate()
            try:
                overlay_proc.wait(timeout=3)
            except Exception:
                overlay_proc.kill()
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()
        reset_worker_adapters()
