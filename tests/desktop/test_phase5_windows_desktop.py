"""Phase 5 (Milestone 02H) Windows Desktop UI Automation Acceptance & Safety Test Suite."""

from __future__ import annotations

from pathlib import Path
import subprocess
import sys
import time
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
import pytest

worker_root = Path(__file__).resolve().parents[2] / "apps" / "pc-worker"
if str(worker_root) not in sys.path:
    sys.path.insert(0, str(worker_root))

from sunday.api import app as fastapi_app
from sunday.core.security import token_store
from sunday.desktop import (
    CloudDesktopFacade,
    DesktopActionVerifier,
    PHASE5_DESKTOP_TOOL_IDS,
    WindowIdentity,
    WindowRect,
)
from sunday.device_protocol.contracts import (
    DeviceCapabilityReport,
    DeviceHello,
    DeviceTaskEnvelope,
    DeviceTaskResult,
)
from sunday.devices.service import DeviceService
from sunday.security.approvals import ApprovalStore
from sunday.security.permission_broker import PermissionBroker
from sunday.tools import ExecutionLocation, ToolContract, ToolError, ToolExecutor, create_default_tool_registry
from sunday_worker.cache import EncryptedResultCache
from sunday_worker.config import WorkerConfig
from sunday_worker.dispatcher import execute as worker_execute, reset_worker_adapters
from sunday_worker.main import WorkerRuntime
from sunday_worker.security import ensure_user_session_for_interactive_tool
from sunday_worker.windows.desktop import LocalWindowsDesktopAdapter
from sunday_worker.windows.focus import FocusGuard
from sunday_worker.windows.keyboard import send_window_keys
from sunday_worker.windows.windows import compute_binding_token

WIN32_TEST_WINDOW_SCRIPT = """
import win32gui, win32con, win32api

BTN_ID = 101
EDIT_ID = 102
LBL_ID = 103
PASS_ID = 104
DIS_BTN_ID = 105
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
wc.lpszClassName = "SundayPhase5WinClass"
wc.hInstance = win32api.GetModuleHandle(None)
wc.hbrBackground = win32con.COLOR_WINDOW + 1
cls = win32gui.RegisterClass(wc)
hwnd = win32gui.CreateWindow(
    cls, "SundayPhase5TestWin",
    win32con.WS_OVERLAPPEDWINDOW | win32con.WS_VISIBLE,
    120, 120, 460, 260, 0, 0, wc.hInstance, None
)
h_edit = win32gui.CreateWindow(
    "EDIT", "",
    win32con.WS_CHILD | win32con.WS_VISIBLE | win32con.WS_BORDER | win32con.ES_AUTOHSCROLL,
    20, 20, 260, 28, hwnd, EDIT_ID, wc.hInstance, None
)
h_pass = win32gui.CreateWindow(
    "EDIT", "TopSecretPw",
    win32con.WS_CHILD | win32con.WS_VISIBLE | win32con.WS_BORDER | win32con.ES_PASSWORD,
    20, 56, 260, 28, hwnd, PASS_ID, wc.hInstance, None
)
h_btn = win32gui.CreateWindow(
    "BUTTON", "SubmitTest",
    win32con.WS_CHILD | win32con.WS_VISIBLE | win32con.BS_PUSHBUTTON,
    20, 96, 120, 32, hwnd, BTN_ID, wc.hInstance, None
)
h_dis = win32gui.CreateWindow(
    "BUTTON", "DisabledBtn",
    win32con.WS_CHILD | win32con.WS_VISIBLE | win32con.WS_DISABLED | win32con.BS_PUSHBUTTON,
    160, 96, 120, 32, hwnd, DIS_BTN_ID, wc.hInstance, None
)
h_lbl = win32gui.CreateWindow(
    "STATIC", "Waiting",
    win32con.WS_CHILD | win32con.WS_VISIBLE,
    20, 145, 380, 28, hwnd, LBL_ID, wc.hInstance, None
)
win32gui.PumpMessages()
"""


def _make_desktop_stack(tmp_path: Path):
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
    dev, _cred = dev_svc.enroll(account_id, chal.id, secret, "Phase5-PC")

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
    cap_report = DeviceCapabilityReport.model_validate(runtime.capability_report_message())
    assert "desktop.list_windows" in hello.capabilities
    assert any(c.capability == "desktop.click_control" for c in cap_report.capabilities)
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
    return reg, store, broker, dev_svc, account_id, dev, approved, staging, executor, facade


def test_phase5_desktop_tools_registered_and_exposed_via_api():
    reg = create_default_tool_registry()
    registered = {t.tool_id: t for t in reg.list_tools()}
    for tid in PHASE5_DESKTOP_TOOL_IDS:
        assert tid in registered
        assert registered[tid].execution_location == ExecutionLocation.PAIRED_DEVICE
        assert registered[tid].requires_interactive_session is True
        assert "windows" in registered[tid].platforms

    token_store._tokens.clear()
    token = token_store.generate_token("phase5_api_test")
    client = TestClient(app=fastapi_app)
    client.headers.update({"Authorization": f"Bearer {token}"})

    r = client.get("/tools")
    assert r.status_code == 200
    assert set(PHASE5_DESKTOP_TOOL_IDS) <= {t["tool_id"] for t in r.json()["tools"]}


@pytest.mark.skipif(sys.platform != "win32", reason="Live Windows UIA automation test")
@pytest.mark.asyncio
async def test_phase5_live_win32_window_uia_lifecycle_and_safety(tmp_path: Path):
    reset_worker_adapters()
    _, store, _, _, account_id, dev, approved, _, _, facade = _make_desktop_stack(tmp_path)
    task_id = uuid4()

    proc = subprocess.Popen([sys.executable, "-c", WIN32_TEST_WINDOW_SCRIPT])
    try:
        # Wait for test window to appear
        target_win = None
        for _ in range(40):
            r_wins = await facade.invoke(
                "desktop.list_windows",
                {"title_contains": "SundayPhase5TestWin"},
                task_id=task_id,
                step_id="d_listw",
                account_id=str(account_id),
                device_id=dev.id,
            )
            assert r_wins.success is True
            wins = r_wins.output["windows"]
            if wins:
                target_win = wins[0]
                break
            time.sleep(0.1)
        assert target_win is not None, "Disposable Win32 test window did not appear"
        hwnd = target_win["hwnd"]
        token = target_win["binding_token"]

        # 1. List processes finds python.exe
        r_procs = await facade.invoke(
            "desktop.list_processes",
            {"name_filter": "python"},
            task_id=task_id,
            step_id="d_procs",
            account_id=str(account_id),
            device_id=dev.id,
        )
        assert r_procs.success is True
        assert r_procs.output["total_count"] >= 1

        # 2. Inspect window via UIA
        r_insp = await facade.invoke(
            "desktop.inspect_window",
            {"hwnd": hwnd},
            task_id=task_id,
            step_id="d_insp",
            account_id=str(account_id),
            device_id=dev.id,
        )
        assert r_insp.success is True
        assert r_insp.output["app_profile"]["app_id"] == "windows_dialog_host"
        ctrls = r_insp.output["controls"]
        assert any(c["automation_id"] == "101" and c["control_type"] == "Button" for c in ctrls)
        pw_ctrl = next(c for c in ctrls if c["automation_id"] == "104")
        assert pw_ctrl["is_password"] is True
        assert pw_ctrl["value_preview"] == "***"

        # 3. Password control read is refused
        r_read_pw = await facade.invoke(
            "desktop.read_control",
            {"hwnd": hwnd, "selector": {"automation_id": "104"}},
            task_id=task_id,
            step_id="d_read_pw",
            account_id=str(account_id),
            device_id=dev.id,
        )
        assert r_read_pw.success is False
        assert r_read_pw.error.code == "permission_denied"

        # 4. Sensitive fill into unverified field is refused
        r_unv_fill = await facade.invoke(
            "desktop.fill_control",
            {
                "hwnd": hwnd,
                "selector": {"automation_id": "102"},
                "text": "secret123",
                "is_sensitive_input": True,
                "verified_field": False,
            },
            task_id=task_id,
            step_id="d_unv_fill",
            account_id=str(account_id),
            device_id=dev.id,
        )
        assert r_unv_fill.success is False
        assert r_unv_fill.error.code == "unverified_sensitive_field"

        # 5. Disabled button returns recoverable control_disabled error
        r_dis = await facade.invoke(
            "desktop.click_control",
            {"hwnd": hwnd, "selector": {"automation_id": "105"}},
            task_id=task_id,
            step_id="d_dis",
            account_id=str(account_id),
            device_id=dev.id,
        )
        assert r_dis.success is False
        assert r_dis.error.code == "control_disabled"

        # 6. Missing modal dialog returns recoverable dialog_not_found
        r_dlg = await facade.invoke(
            "desktop.handle_dialog",
            {"hwnd": hwnd, "action": "inspect"},
            task_id=task_id,
            step_id="d_dlg",
            account_id=str(account_id),
            device_id=dev.id,
        )
        assert r_dlg.success is False
        assert r_dlg.error.code == "dialog_not_found"

        # 7. Fill Edit control semantically (non-coordinate!) and verify
        r_fill = await facade.invoke(
            "desktop.fill_control",
            {
                "hwnd": hwnd,
                "selector": {"automation_id": "102", "control_type": "Edit"},
                "text": "Phase5Verified",
                "expected_pid": target_win["pid"],
                "binding_token": token,
            },
            task_id=task_id,
            step_id="d_fill",
            account_id=str(account_id),
            device_id=dev.id,
        )
        assert r_fill.success is True
        assert r_fill.output["method_used"] != "coordinates"
        ok_fill, issues = DesktopActionVerifier.verify_result("desktop.fill_control", r_fill.output, expected_hwnd=hwnd)
        assert ok_fill, issues

        # 8. Click SubmitTest via UIA InvokePattern (semantic, NOT coordinates!) & observe STATIC text change
        r_click = await facade.invoke(
            "desktop.click_control",
            {
                "hwnd": hwnd,
                "selector": {"control_type": "Button", "name": "SubmitTest"},
                "expected_pid": target_win["pid"],
                "binding_token": token,
            },
            task_id=task_id,
            step_id="d_click",
            account_id=str(account_id),
            device_id=dev.id,
        )
        assert r_click.success is True
        assert "invoke" in r_click.output["method_used"]
        assert r_click.output["state_changed"] is True

        r_read_lbl = await facade.invoke(
            "desktop.read_control",
            {"hwnd": hwnd, "selector": {"automation_id": "103"}},
            task_id=task_id,
            step_id="d_read_lbl",
            account_id=str(account_id),
            device_id=dev.id,
        )
        assert r_read_lbl.success is True
        assert "Clicked:Phase5Verified" in r_read_lbl.output["text_value"]

        # 9. Capture window screenshot locally (works via BitBlt or PrintWindow fallback)
        r_shot = await facade.invoke(
            "desktop.capture_screenshot",
            {"hwnd": hwnd},
            task_id=task_id,
            step_id="d_shot",
            account_id=str(account_id),
            device_id=dev.id,
        )
        assert r_shot.success is True
        assert Path(r_shot.output["local_path"]).is_file()
        assert r_shot.output["width"] >= 400
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()
        reset_worker_adapters()


@pytest.mark.asyncio
async def test_phase5_focus_loss_blind_keys_session0_and_approvals(tmp_path: Path):
    _, store, _, _, account_id, dev, approved, _, _, facade = _make_desktop_stack(tmp_path)
    task_id = uuid4()

    # 1. Session 0 isolation blocks all desktop.* tools
    with pytest.raises(PermissionError, match="Session 0 isolation"):
        ensure_user_session_for_interactive_tool("desktop.click_control", session_id=0)

    # 2. Blind send_keys without hwnd/binding rejected by PermissionBroker
    r_blind = await facade.invoke(
        "desktop.send_keys",
        {"hwnd": 0, "binding_token": "12345678", "keys": "^s"},
        task_id=task_id,
        step_id="d_blind",
        account_id=str(account_id),
        device_id=dev.id,
    )
    assert r_blind.success is False
    assert r_blind.error.code == "permission_denied"

    # 3. Dialog file path outside approved roots / system32 rejected by broker
    r_sys_dlg = await facade.invoke(
        "desktop.handle_dialog",
        {"hwnd": 9999, "action": "save_file", "file_path": r"C:\Windows\System32\evil.txt"},
        task_id=task_id,
        step_id="d_sys_dlg",
        account_id=str(account_id),
        device_id=dev.id,
        approved_roots=[str(approved)],
    )
    assert r_sys_dlg.success is False
    assert r_sys_dlg.error.code == "permission_denied"

    # 4. send_keys requires SHA-256 hash-bound approval in Restricted mode & invalidates on mutation
    send_args = {"hwnd": 12345, "binding_token": "abcdef1234567890", "keys": "^s"}
    r_wait = await facade.invoke(
        "desktop.send_keys",
        send_args,
        task_id=task_id,
        step_id="d_keys",
        account_id=str(account_id),
        device_id=dev.id,
    )
    assert r_wait.dispatch_state == "waiting_approval"
    rec = store.approve(UUID(str(r_wait.error.details["approval_id"])), actor="owner", client_id="desktop")
    mutated = dict(send_args, keys="%{F4}")
    r_tamper = await facade.invoke(
        "desktop.send_keys",
        mutated,
        task_id=task_id,
        step_id="d_keys_tamper",
        account_id=str(account_id),
        device_id=dev.id,
        approval_id=rec.approval_id,
        approval_receipt=rec.approval_receipt,
    )
    assert r_tamper.success is False
    assert r_tamper.error.code == "proposal_hash_mismatch"

    # 5. Unexpected focus change / focus theft aborts immediately via FocusGuard
    class _FakeDriver:
        def __init__(self, fg_hwnd: int) -> None:
            self.fg_hwnd = fg_hwnd

        def get_foreground_hwnd(self) -> int:
            return self.fg_hwnd

        def get_window_identity(self, hwnd: int) -> WindowIdentity:
            return WindowIdentity(
                hwnd=hwnd,
                title="Target Editor",
                class_name="EditHost",
                pid=4242,
                process_name="notepad.exe",
                rect=WindowRect(left=0, top=0, right=800, bottom=600),
                is_foreground=(self.fg_hwnd == hwnd),
                binding_token=compute_binding_token(hwnd, 4242, "notepad.exe", "EditHost"),
            )

    drv = _FakeDriver(fg_hwnd=88888)  # Different window stole focus!
    fg_guard = FocusGuard(drv)
    tok = compute_binding_token(12345, 4242, "notepad.exe", "EditHost")

    with pytest.raises(ToolError) as exc_focus:
        send_window_keys(drv, fg_guard, 12345, "^s", binding_token=tok)
    assert exc_focus.value.detail.code == "focus_lost"

    with pytest.raises(ToolError) as exc_dangerous:
        drv.fg_hwnd = 12345
        send_window_keys(drv, fg_guard, 12345, "Ctrl+Alt+Del", binding_token=tok)
    assert exc_dangerous.value.detail.code == "permission_denied"

    with pytest.raises(ToolError) as exc_secret:
        send_window_keys(drv, fg_guard, 12345, "sk-1234567890abcdef1234", binding_token=tok, verified_field=False)
    assert exc_secret.value.detail.code == "unverified_sensitive_field"
