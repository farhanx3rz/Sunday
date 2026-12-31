"""Stress & resilience integration tests covering the 4 functional remaining items:
1. Browser complex multi-step forms, uploads, and quarantined downloads.
2. Multiple simultaneous desktop applications and Win32/UIA focus-loss recovery.
3. Longer multi-step autonomous workflow interrupted via CancelledError & resumed from checkpoint.
4. Resilience against WAF/CAPTCHA/429 bot-protected web pages without anti-bot bypass.
"""

from __future__ import annotations

import asyncio
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
import threading
import time
from typing import Any, Dict, List
from uuid import uuid4

import psutil
import pytest

worker_root = Path(__file__).resolve().parents[2] / "apps" / "pc-worker"
if str(worker_root) not in sys.path:
    sys.path.insert(0, str(worker_root))

from sunday.browser import BrowserActionVerifier, CloudBrowserFacade
from sunday.cognition.budgets import ExecutionBudget
from sunday.cognition.cycle import AdaptiveCycleController
from sunday.cognition.outcome_verifier import OutcomeVerifier
from sunday.cognition.planning import PlanGraph, PlanStep, StepStatus
from sunday.cognition.schemas import StepObservation
from sunday.core.network_policy import network_policy
from sunday.desktop import CloudDesktopFacade, WindowIdentity, WindowRect
from sunday.device_protocol.contracts import DeviceHello, DeviceTaskEnvelope, DeviceTaskResult
from sunday.devices.service import DeviceService
from sunday.intelligence.modes import OfflineLock
from sunday.intelligence.types import GenerationResult
from sunday.security.approvals import ApprovalStore
from sunday.security.permission_broker import PermissionBroker
from sunday.tools import ToolContract, ToolError, ToolExecutor, create_default_tool_registry
from sunday_worker.cache import EncryptedResultCache
from sunday_worker.config import WorkerConfig
from sunday_worker.dispatcher import execute as worker_execute, reset_worker_adapters
from sunday_worker.main import WorkerRuntime
from sunday_worker.windows.focus import FocusGuard
from sunday_worker.windows.windows import compute_binding_token


# ---------------------------------------------------------------------------
# Shared Full-Worker Test Fixture Builder
# ---------------------------------------------------------------------------


def _make_worker_harness(tmp_path: Path, *, on_dispatch=None):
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
    dev, _cred = dev_svc.enroll(account_id, chal.id, secret, "Stress-PC")

    cfg = WorkerConfig(
        cloud_url="wss://cloud.example.test/devices/connect",
        device_id=str(dev.id),
        credential_epoch=dev.credential_epoch,
        cache_path=staging / "worker_cache.enc",
        approved_roots=(str(approved),),
    )

    def _exec(
        tool_id,
        worker_id,
        protocol_version,
        arguments=None,
        *,
        approved_roots=None,
        autonomy_mode="full_autonomy",
    ):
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
        cache=EncryptedResultCache(Fernet.generate_key(), maximum=128),
        executor=_exec,
        approved_roots=[str(approved)],
    )
    hello = DeviceHello.model_validate(runtime.hello_message())
    dev_svc.heartbeat(dev, hello.capabilities)

    async def dispatch_to_worker(envelope: DeviceTaskEnvelope, contract: ToolContract) -> DeviceTaskResult:
        if on_dispatch is not None:
            on_dispatch(envelope)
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
    return reg, store, broker, account_id, dev, approved, staging, executor


# ---------------------------------------------------------------------------
# Item 1 (High): Complex Multi-Step Browser Forms, Uploads & Downloads
# ---------------------------------------------------------------------------


class _StressBrowserHTTPHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args) -> None:
        return

    def do_GET(self) -> None:
        if self.path == "/wizard.html":
            body = b"""<!DOCTYPE html>
<html>
<head><title>Enrollment & Asset Portal</title></head>
<body>
  <h1>Team Enrollment Wizard</h1>
  <form id="wizard-form">
    <label for="full_name">Full Name</label>
    <input id="full_name" type="text" />
    <label for="work_email">Work Email</label>
    <input id="work_email" type="email" />
    <label for="plan_tier">Plan Tier</label>
    <select id="plan_tier" aria-label="Plan Tier">
      <option value="starter">Starter</option>
      <option value="pro">Pro</option>
      <option value="enterprise">Enterprise</option>
    </select>
    <label><input type="radio" name="billing" value="monthly" checked /> Monthly</label>
    <label><input type="radio" name="billing" value="annual" /> Annual</label>
    <label><input id="agree_terms" type="checkbox" /> Accept Terms</label>
    <button type="button" id="submit-btn" onclick="handleSubmit()">Submit Enrollment</button>
  </form>
  <div id="form_msg">Pending submission</div>
  <div id="confirmation_panel" style="display:none;">
    <h2>Enrollment Confirmed</h2>
    <table id="summary_table">
      <tr><th>Field</th><th>Value</th></tr>
      <tr><td>Subscriber</td><td id="td_name"></td></tr>
      <tr><td>Plan</td><td id="td_plan"></td></tr>
      <tr><td>Billing</td><td id="td_billing"></td></tr>
    </table>
  </div>
  <label for="contract_upload">Attach Contract</label>
  <input id="contract_upload" type="file" onchange="document.getElementById('upload_msg').textContent = 'Uploaded:' + ((this.files && this.files[0]) ? (this.files[0].name + ':' + this.files[0].size) : 'none');" />
  <div id="upload_msg">No file attached</div>
  <a href="/export.csv" download="metrics.csv">Download CSV</a>
  <a href="/evil.exe" download="setup.exe">Download Exe</a>
  <a href="/huge.bin" download="huge.bin">Download Huge</a>
  <script>
    function handleSubmit() {
      var name = document.getElementById('full_name').value.trim();
      var email = document.getElementById('work_email').value.trim();
      var tier = document.getElementById('plan_tier').value;
      var billing = document.querySelector('input[name="billing"]:checked').value;
      var agreed = document.getElementById('agree_terms').checked;
      if (!name || !email || !agreed) {
        document.getElementById('form_msg').textContent = 'Validation Error: Email and Terms agreement required';
        return;
      }
      document.getElementById('form_msg').textContent = 'Status: Submitted';
      document.getElementById('td_name').textContent = name + ' (' + email + ')';
      document.getElementById('td_plan').textContent = tier;
      document.getElementById('td_billing').textContent = billing;
      document.getElementById('confirmation_panel').style.display = 'block';
    }
  </script>
</body>
</html>"""
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(body)
            return

        if self.path == "/export.csv":
            payload = b"Metric,Q4_2026\nThroughput,75.8\nPassRate,94.25\n"
            self.send_response(200)
            self.send_header("Content-Type", "text/csv")
            self.send_header("Content-Disposition", 'attachment; filename="metrics.csv"')
            self.end_headers()
            self.wfile.write(payload)
            return

        if self.path == "/evil.exe":
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Disposition", 'attachment; filename="setup.exe"')
            self.end_headers()
            self.wfile.write(b"MZ_TEST_BINARY")
            return

        if self.path == "/huge.bin":
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Disposition", 'attachment; filename="huge.bin"')
            self.end_headers()
            self.wfile.write(b"X" * 2048)
            return

        if self.path == "/waf-403":
            self.send_response(403)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"<html><head><title>Access Denied</title></head><body><h1>Access Denied</h1><p>Akamai Reference #18.stress.test</p></body></html>")
            return

        if self.path == "/captcha-gate":
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"<html><head><title>Attention Required! | Cloudflare</title></head><body><h1>Please verify you are human</h1><p>CAPTCHA challenge required to continue.</p></body></html>")
            return

        if self.path == "/rate-429":
            self.send_response(429)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"<html><head><title>Too Many Requests</title></head><body>Rate limit exceeded. Try again later.</body></html>")
            return

        if self.path == "/public-specs":
            body = b"""<!DOCTYPE html>
<html>
<head><title>Public Workstation Catalog</title></head>
<body>
  <h1>Verified Public Hardware Catalog</h1>
  <table>
    <tr><th>Model</th><th>RAM</th><th>Price</th></tr>
    <tr><td>Framework Laptop 16</td><td>32GB DDR5</td><td>$1699</td></tr>
    <tr><td>ThinkPad T14 Gen 5</td><td>32GB DDR5</td><td>$1449</td></tr>
  </table>
</body>
</html>"""
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(body)
            return

        self.send_response(404)
        self.end_headers()


@pytest.fixture
def stress_http_server():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _StressBrowserHTTPHandler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        srv.shutdown()
        srv.server_close()


@pytest.mark.asyncio
async def test_browser_complex_form_download_upload_lifecycle(
    tmp_path: Path, stress_http_server: str, monkeypatch
):
    reset_worker_adapters()
    monkeypatch.setenv("SUNDAY_SECURITY_STATE_FILE", str(tmp_path / "sec_state.json"))
    network_policy.state_store.save(OfflineLock.UNLOCKED, reason="Stress browser test")

    _, _, _, account_id, dev, approved, staging, executor = _make_worker_harness(tmp_path)
    browser = CloudBrowserFacade(executor)
    task_id = uuid4()

    contract_file = approved / "enterprise_contract.pdf"
    contract_file.write_bytes(b"%PDF-1.4\nSunday Test Contract\n")
    outside_file = tmp_path / "forbidden_outside.txt"
    outside_file.write_text("do-not-upload", encoding="utf-8")

    try:
        r_open = await browser.invoke(
            "browser.open_url",
            {
                "url": f"{stress_http_server}/wizard.html",
                "session_id": "stress_form",
                "allowed_internal_hosts": ["127.0.0.1"],
            },
            task_id=task_id,
            step_id="s_open",
            account_id=str(account_id),
            device_id=dev.id,
            autonomy_mode="full_autonomy",
            allowed_internal_hosts=["127.0.0.1"],
        )
        assert r_open.success is True

        # 1. Partial fill -> submit triggers client-side validation error
        r_name = await browser.invoke(
            "browser.fill",
            {
                "session_id": "stress_form",
                "locator": {"strategy": "label", "name": "Full Name"},
                "value": "Alice Smith",
            },
            task_id=task_id,
            step_id="s_name",
            account_id=str(account_id),
            device_id=dev.id,
            autonomy_mode="full_autonomy",
        )
        assert r_name.success is True

        r_bad_sub = await browser.invoke(
            "browser.click",
            {
                "session_id": "stress_form",
                "locator": {"strategy": "role", "role": "button", "name": "Submit Enrollment"},
                "expected_state": {"text_visible": "Validation Error: Email and Terms agreement required"},
            },
            task_id=task_id,
            step_id="s_bad_sub",
            account_id=str(account_id),
            device_id=dev.id,
            autonomy_mode="full_autonomy",
        )
        assert r_bad_sub.success is True
        assert r_bad_sub.output["verified"] is True

        # 2. Recover: fill email, select dropdown, select Annual radio, check Agree Terms, resubmit
        r_email = await browser.invoke(
            "browser.fill",
            {
                "session_id": "stress_form",
                "locator": {"strategy": "label", "name": "Work Email"},
                "value": "alice@example.test",
            },
            task_id=task_id,
            step_id="s_email",
            account_id=str(account_id),
            device_id=dev.id,
            autonomy_mode="full_autonomy",
        )
        assert r_email.success is True

        r_tier = await browser.invoke(
            "browser.select_option",
            {
                "session_id": "stress_form",
                "locator": {"strategy": "label", "name": "Plan Tier"},
                "label": "Pro",
            },
            task_id=task_id,
            step_id="s_tier",
            account_id=str(account_id),
            device_id=dev.id,
            autonomy_mode="full_autonomy",
        )
        assert r_tier.success is True
        assert r_tier.output["selected_values"] == ["pro"]

        r_radio = await browser.invoke(
            "browser.click",
            {
                "session_id": "stress_form",
                "locator": {"strategy": "role", "role": "radio", "name": "Annual"},
            },
            task_id=task_id,
            step_id="s_radio",
            account_id=str(account_id),
            device_id=dev.id,
            autonomy_mode="full_autonomy",
        )
        assert r_radio.success is True

        r_chk = await browser.invoke(
            "browser.click",
            {
                "session_id": "stress_form",
                "locator": {"strategy": "role", "role": "checkbox", "name": "Accept Terms"},
            },
            task_id=task_id,
            step_id="s_chk",
            account_id=str(account_id),
            device_id=dev.id,
            autonomy_mode="full_autonomy",
        )
        assert r_chk.success is True

        r_ok_sub = await browser.invoke(
            "browser.click",
            {
                "session_id": "stress_form",
                "locator": {"strategy": "role", "role": "button", "name": "Submit Enrollment"},
                "expected_state": {"text_visible": "Enrollment Confirmed"},
            },
            task_id=task_id,
            step_id="s_ok_sub",
            account_id=str(account_id),
            device_id=dev.id,
            autonomy_mode="full_autonomy",
        )
        assert r_ok_sub.success is True
        assert r_ok_sub.output["verified"] is True

        r_ext = await browser.invoke(
            "browser.extract_structured_data",
            {"session_id": "stress_form", "mode": "tables"},
            task_id=task_id,
            step_id="s_ext",
            account_id=str(account_id),
            device_id=dev.id,
            autonomy_mode="full_autonomy",
        )
        assert r_ext.success is True
        flat_table = json.dumps(r_ext.output["tables"]).lower()
        assert "alice smith" in flat_table and "pro" in flat_table and "annual" in flat_table

        # 3. File upload inside approved root & rejection outside approved root
        r_up = await browser.invoke(
            "browser.upload",
            {
                "session_id": "stress_form",
                "locator": {"strategy": "label", "name": "Attach Contract"},
                "file_path": str(contract_file),
            },
            task_id=task_id,
            step_id="s_up_ok",
            account_id=str(account_id),
            device_id=dev.id,
            autonomy_mode="full_autonomy",
            approved_roots=[str(approved)],
        )
        assert r_up.success is True
        assert r_up.output["uploaded"] is True
        assert r_up.output["uploaded_filename"] == "enterprise_contract.pdf"

        r_up_bad = await browser.invoke(
            "browser.upload",
            {
                "session_id": "stress_form",
                "locator": {"strategy": "label", "name": "Attach Contract"},
                "file_path": str(outside_file),
            },
            task_id=task_id,
            step_id="s_up_bad",
            account_id=str(account_id),
            device_id=dev.id,
            autonomy_mode="restricted",
            approved_roots=[str(approved)],
        )
        assert r_up_bad.success is False
        assert r_up_bad.error.code == "permission_denied"

        # 4. Quarantined CSV download succeeds; .exe and oversized downloads rejected & scrubbed
        r_dl_csv = await browser.invoke(
            "browser.download",
            {
                "session_id": "stress_form",
                "locator": {"strategy": "role", "role": "link", "name": "Download CSV"},
            },
            task_id=task_id,
            step_id="s_dl_csv",
            account_id=str(account_id),
            device_id=dev.id,
            autonomy_mode="full_autonomy",
        )
        assert r_dl_csv.success is True
        dl_info = r_dl_csv.output["download"]
        assert dl_info["safe_for_document_tools"] is True
        ok_dl, dl_issues = BrowserActionVerifier.verify_result("browser.download", r_dl_csv.output)
        assert ok_dl, dl_issues
        dl_path = Path(dl_info["staging_path"])
        assert dl_path.is_file()
        assert hashlib.sha256(dl_path.read_bytes()).hexdigest() == dl_info["sha256"]

        r_dl_exe = await browser.invoke(
            "browser.download",
            {
                "session_id": "stress_form",
                "locator": {"strategy": "role", "role": "link", "name": "Download Exe"},
            },
            task_id=task_id,
            step_id="s_dl_exe",
            account_id=str(account_id),
            device_id=dev.id,
            autonomy_mode="full_autonomy",
        )
        assert r_dl_exe.success is False
        assert r_dl_exe.error.code == "download_rejected"

        r_dl_huge = await browser.invoke(
            "browser.download",
            {
                "session_id": "stress_form",
                "locator": {"strategy": "role", "role": "link", "name": "Download Huge"},
                "max_bytes": 64,
            },
            task_id=task_id,
            step_id="s_dl_huge",
            account_id=str(account_id),
            device_id=dev.id,
            autonomy_mode="full_autonomy",
        )
        assert r_dl_huge.success is False
        assert r_dl_huge.error.code == "download_rejected"

        dl_dir = staging / "browser_downloads"
        assert [p.name for p in dl_dir.iterdir()] == [Path(dl_info["staging_path"]).name]
    finally:
        reset_worker_adapters()


# ---------------------------------------------------------------------------
# Item 2 (High): Multiple Simultaneous Applications & Focus Recovery
# ---------------------------------------------------------------------------


def _win32_app_script(title: str, class_name: str, x: int, y: int) -> str:
    return f"""
import win32gui, win32con, win32api
BTN_ID = 101
EDIT_ID = 102
LBL_ID = 103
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
wc.lpszClassName = {class_name!r}
wc.hInstance = win32api.GetModuleHandle(None)
wc.hbrBackground = win32con.COLOR_WINDOW + 1
cls = win32gui.RegisterClass(wc)
hwnd = win32gui.CreateWindow(
    cls, {title!r},
    win32con.WS_OVERLAPPEDWINDOW | win32con.WS_VISIBLE,
    {x}, {y}, 420, 220, 0, 0, wc.hInstance, None
)
h_edit = win32gui.CreateWindow("EDIT", "", win32con.WS_CHILD | win32con.WS_VISIBLE | win32con.WS_BORDER | win32con.ES_AUTOHSCROLL, 20, 20, 240, 28, hwnd, EDIT_ID, wc.hInstance, None)
win32gui.CreateWindow("BUTTON", "Apply", win32con.WS_CHILD | win32con.WS_VISIBLE | win32con.BS_PUSHBUTTON, 20, 60, 100, 30, hwnd, BTN_ID, wc.hInstance, None)
h_lbl = win32gui.CreateWindow("STATIC", "Idle", win32con.WS_CHILD | win32con.WS_VISIBLE, 20, 110, 360, 28, hwnd, LBL_ID, wc.hInstance, None)
win32gui.PumpMessages()
"""


@pytest.mark.skipif(sys.platform != "win32", reason="Windows simultaneous multi-app UIA focus test")
@pytest.mark.asyncio
async def test_multi_app_simultaneous_and_focus_recovery(tmp_path: Path):
    reset_worker_adapters()
    _, _, _, account_id, dev, approved, _, executor = _make_worker_harness(tmp_path)
    desktop = CloudDesktopFacade(executor)
    task_id = uuid4()

    note_file = approved / "MultiAppNote.txt"
    note_file.write_text("MULTI_APP_SESSION_C", encoding="utf-8")

    proc_a = subprocess.Popen([sys.executable, "-c", _win32_app_script("SundayMultiAppA", "SundayMultiClassA", 60, 60)])
    proc_b = subprocess.Popen([sys.executable, "-c", _win32_app_script("SundayMultiAppB", "SundayMultiClassB", 520, 60)])
    np_hwnd = None
    np_pid = None
    try:
        r_np = await desktop.invoke(
            "desktop.launch_app",
            {"app": "notepad", "args": [str(note_file)], "wait_for_window_seconds": 8.0, "expected_title_contains": "MultiAppNote"},
            task_id=task_id,
            step_id="m_launch_np",
            account_id=str(account_id),
            device_id=dev.id,
            autonomy_mode="full_autonomy",
        )
        assert r_np.success is True
        np_hwnd = r_np.output["hwnd"]
        np_pid = r_np.output["pid"]
        assert np_hwnd is not None

        async def _wait_win(title: str):
            for _ in range(40):
                res = await desktop.invoke(
                    "desktop.list_windows",
                    {"title_contains": title},
                    task_id=task_id,
                    step_id=f"find_{title}",
                    account_id=str(account_id),
                    device_id=dev.id,
                    autonomy_mode="full_autonomy",
                )
                wins = res.output.get("windows") or []
                if wins:
                    return wins[0]
                time.sleep(0.1)
            raise AssertionError(f"Window {title} did not appear")

        win_a = await _wait_win("SundayMultiAppA")
        win_b = await _wait_win("SundayMultiAppB")
        assert len({win_a["hwnd"], win_b["hwnd"], np_hwnd}) == 3

        # Rapidly interleave actions A -> B -> Notepad -> A -> B
        for step_idx, (w, val) in enumerate(((win_a, "Alpha-Data-A"), (win_b, "Beta-Data-B")), start=1):
            r_f = await desktop.invoke(
                "desktop.focus_window",
                {"hwnd": w["hwnd"], "binding_token": w["binding_token"]},
                task_id=task_id,
                step_id=f"m_foc_{step_idx}",
                account_id=str(account_id),
                device_id=dev.id,
                autonomy_mode="full_autonomy",
            )
            assert r_f.success is True
            r_fill = await desktop.invoke(
                "desktop.fill_control",
                {
                    "hwnd": w["hwnd"],
                    "selector": {"automation_id": "102", "control_type": "Edit"},
                    "text": val,
                    "expected_pid": w["pid"],
                    "binding_token": w["binding_token"],
                },
                task_id=task_id,
                step_id=f"m_fill_{step_idx}",
                account_id=str(account_id),
                device_id=dev.id,
                autonomy_mode="full_autonomy",
            )
            assert r_fill.success is True
            r_clk = await desktop.invoke(
                "desktop.click_control",
                {
                    "hwnd": w["hwnd"],
                    "selector": {"control_type": "Button", "name": "Apply"},
                    "expected_pid": w["pid"],
                    "binding_token": w["binding_token"],
                },
                task_id=task_id,
                step_id=f"m_clk_{step_idx}",
                account_id=str(account_id),
                device_id=dev.id,
                autonomy_mode="full_autonomy",
            )
            assert r_clk.success is True

        # Switch to Notepad and inspect UIA tree
        r_np_foc = await desktop.invoke(
            "desktop.focus_window",
            {"hwnd": np_hwnd},
            task_id=task_id,
            step_id="m_foc_np",
            account_id=str(account_id),
            device_id=dev.id,
            autonomy_mode="full_autonomy",
        )
        assert r_np_foc.success is True

        # Verify strict isolation between App A and App B controls
        r_read_a = await desktop.invoke(
            "desktop.read_control",
            {"hwnd": win_a["hwnd"], "selector": {"automation_id": "103"}},
            task_id=task_id,
            step_id="m_read_a",
            account_id=str(account_id),
            device_id=dev.id,
            autonomy_mode="full_autonomy",
        )
        r_read_b = await desktop.invoke(
            "desktop.read_control",
            {"hwnd": win_b["hwnd"], "selector": {"automation_id": "103"}},
            task_id=task_id,
            step_id="m_read_b",
            account_id=str(account_id),
            device_id=dev.id,
            autonomy_mode="full_autonomy",
        )
        assert r_read_a.output["text_value"] == "Clicked:Alpha-Data-A"
        assert r_read_b.output["text_value"] == "Clicked:Beta-Data-B"

        # Simulate focus theft to App B while acting on App A -> must abort immediately with focus_lost
        class _TheftDriver:
            def get_foreground_hwnd(self) -> int:
                return int(win_b["hwnd"])

            def get_window_identity(self, hwnd: int) -> WindowIdentity:
                return WindowIdentity(
                    hwnd=hwnd,
                    title="SundayMultiAppA",
                    class_name="SundayMultiClassA",
                    pid=int(win_a["pid"]),
                    process_name="python.exe",
                    rect=WindowRect(left=60, top=60, right=480, bottom=280),
                    is_foreground=False,
                    binding_token=win_a["binding_token"],
                )

        theft_guard = FocusGuard(_TheftDriver())  # type: ignore[arg-type]
        with pytest.raises(ToolError) as exc_theft:
            theft_guard.assert_window_focused(
                win_a["hwnd"],
                expected_pid=win_a["pid"],
                binding_token=win_a["binding_token"],
            )
        assert exc_theft.value.detail.code == "focus_lost"

        # Recover focus to App A and complete follow-up mutation safely
        r_rec = await desktop.invoke(
            "desktop.focus_window",
            {"hwnd": win_a["hwnd"], "binding_token": win_a["binding_token"]},
            task_id=task_id,
            step_id="m_rec_a",
            account_id=str(account_id),
            device_id=dev.id,
            autonomy_mode="full_autonomy",
        )
        assert r_rec.success is True
        r_rec_fill = await desktop.invoke(
            "desktop.fill_control",
            {
                "hwnd": win_a["hwnd"],
                "selector": {"automation_id": "102", "control_type": "Edit"},
                "text": "Recovered-A",
                "binding_token": win_a["binding_token"],
            },
            task_id=task_id,
            step_id="m_rec_fill",
            account_id=str(account_id),
            device_id=dev.id,
            autonomy_mode="full_autonomy",
        )
        assert r_rec_fill.success is True
        r_rec_clk = await desktop.invoke(
            "desktop.click_control",
            {
                "hwnd": win_a["hwnd"],
                "selector": {"control_type": "Button", "name": "Apply"},
                "binding_token": win_a["binding_token"],
            },
            task_id=task_id,
            step_id="m_rec_clk",
            account_id=str(account_id),
            device_id=dev.id,
            autonomy_mode="full_autonomy",
        )
        assert r_rec_clk.success is True
        r_rec_read = await desktop.invoke(
            "desktop.read_control",
            {"hwnd": win_a["hwnd"], "selector": {"automation_id": "103"}},
            task_id=task_id,
            step_id="m_rec_read",
            account_id=str(account_id),
            device_id=dev.id,
            autonomy_mode="full_autonomy",
        )
        assert r_rec_read.output["text_value"] == "Clicked:Recovered-A"
    finally:
        for p in (proc_a, proc_b):
            p.terminate()
            try:
                p.wait(timeout=4)
            except Exception:
                p.kill()
        if np_hwnd:
            try:
                import win32con
                import win32gui

                if win32gui.IsWindow(int(np_hwnd)):
                    win32gui.PostMessage(int(np_hwnd), win32con.WM_CLOSE, 0, 0)
            except Exception:
                pass
        if np_pid and psutil.pid_exists(int(np_pid)):
            try:
                psutil.Process(int(np_pid)).terminate()
            except Exception:
                pass
        reset_worker_adapters()


# ---------------------------------------------------------------------------
# Item 3 (High): Long Autonomous Workflow With Interruption & Checkpoint Resume
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_long_autonomous_workflow_interruption_and_resume(tmp_path: Path):
    reset_worker_adapters()
    cancel_ev = asyncio.Event()
    dispatched_step_tools: List[str] = []

    def _on_dispatch(env: DeviceTaskEnvelope) -> None:
        dispatched_step_tools.append(env.tool_id)
        if len(dispatched_step_tools) == 3:
            cancel_ev.set()

    reg, store, broker, account_id, dev, approved, _, executor = _make_worker_harness(
        tmp_path, on_dispatch=_on_dispatch
    )
    for idx in (1, 2, 3):
        (approved / f"in{idx}.txt").write_text(f"Seed Input {idx}: metric={idx * 10}", encoding="utf-8")

    stage1 = approved / "stage1.md"
    stage2 = approved / "stage2.md"
    final_report = approved / "Final_Workflow_Report.md"

    class _LongWorkflowGw:
        async def generate(self, prompt: str, **kwargs):
            return GenerationResult(
                text=json.dumps({
                    "is_direct_answer": False,
                    "goal": "8-step document pipeline",
                    "steps": [
                        {"step_id": "1", "description": "List files", "tool_id": "files.list_directory", "arguments": {"path": str(approved)}, "depends_on": []},
                        {"step_id": "2", "description": "Read in1", "tool_id": "files.read_text", "arguments": {"path": str(approved / "in1.txt")}, "depends_on": ["1"]},
                        {"step_id": "3", "description": "Read in2", "tool_id": "files.read_text", "arguments": {"path": str(approved / "in2.txt")}, "depends_on": ["2"]},
                        {"step_id": "4", "description": "Read in3", "tool_id": "files.read_text", "arguments": {"path": str(approved / "in3.txt")}, "depends_on": ["3"]},
                        {"step_id": "5", "description": "Write stage1", "tool_id": "files.write", "arguments": {"path": str(stage1), "content": "# Stage 1\n\nInputs validated.", "overwrite": True}, "depends_on": ["4"]},
                        {"step_id": "6", "description": "Write stage2", "tool_id": "files.write", "arguments": {"path": str(stage2), "content": "# Stage 2\n\nMetrics aggregated: 10, 20, 30.", "overwrite": True}, "depends_on": ["5"]},
                        {"step_id": "7", "description": "Write final report", "tool_id": "files.write", "arguments": {"path": str(final_report), "content": "# Final Workflow Report\n\nAll 3 inputs consolidated (60 total).", "overwrite": True}, "depends_on": ["6"]},
                        {"step_id": "8", "description": "Read back report", "tool_id": "files.read_text", "arguments": {"path": str(final_report)}, "depends_on": ["7"]},
                    ],
                }),
                model="qwen3.5-9b:latest",
                provider="ollama",
                usage={"total_tokens": 120},
            )

    ctrl = AdaptiveCycleController(
        model_gateway=_LongWorkflowGw(),
        execution_policy=broker,
        tool_executor=executor,
        budget=ExecutionBudget(max_replans=1, max_tokens=20000, max_model_calls=10),
    )
    tid = uuid4()

    # Run 1: Interrupted cooperatively via cancellation_event right after step 3 completes
    res1 = await ctrl.execute_cycle(
        task_id=tid,
        user_request=f"Process inputs in {approved} and save {final_report}",
        context={
            "account_id": account_id,
            "owner_id": account_id,
            "device_id": str(dev.id),
            "autonomy_mode": "full_autonomy",
            "operating_mode": "local",
            "approved_roots": [str(approved)],
        },
        cancellation_event=cancel_ev,
    )
    assert res1.final_status_recommendation == "cancelled"
    assert len(dispatched_step_tools) == 3
    ckpt = res1.verification_evidence.get("plan_checkpoint")
    assert isinstance(ckpt, dict)
    completed_steps = [s for s in ckpt["steps"] if s["status"] == "completed"]
    pending_steps = [s for s in ckpt["steps"] if s["status"] == "pending"]
    assert len(completed_steps) == 3
    assert len(pending_steps) == 5

    # Run 2: Resume from persisted plan_checkpoint cleanly — steps 1-3 must NEVER re-run
    cancel_ev.clear()
    res2 = await ctrl.execute_cycle(
        task_id=tid,
        user_request=f"Process inputs in {approved} and save {final_report}",
        context={
            "account_id": account_id,
            "owner_id": account_id,
            "device_id": str(dev.id),
            "autonomy_mode": "full_autonomy",
            "protect_destructive": False,
            "operating_mode": "local",
            "approved_roots": [str(approved)],
            "verification_evidence": res1.verification_evidence,
        },
        cancellation_event=cancel_ev,
    )
    assert res2.final_status_recommendation == "completed"
    assert res2.verification_evidence["outcome_verification"]["passed"] is True
    assert "plan_checkpoint" not in res2.verification_evidence
    assert len(dispatched_step_tools) == 8
    assert dispatched_step_tools == [
        "files.list_directory",
        "files.read_text",
        "files.read_text",
        "files.read_text",
        "files.write",
        "files.write",
        "files.write",
        "files.read_text",
    ]
    assert stage1.is_file() and stage2.is_file() and final_report.is_file()
    reset_worker_adapters()


# ---------------------------------------------------------------------------
# Item 5 (Medium): Resilience Against Bot-Protected Websites
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_bot_protected_website_resilience_and_pivot(
    tmp_path: Path, stress_http_server: str, monkeypatch
):
    reset_worker_adapters()
    monkeypatch.setenv("SUNDAY_SECURITY_STATE_FILE", str(tmp_path / "sec_state.json"))
    network_policy.state_store.save(OfflineLock.UNLOCKED, reason="Bot resilience test")

    # 1. Verify OutcomeVerifier rejects blocked WAF / CAPTCHA / 429 extractions
    dummy_graph = PlanGraph([
        PlanStep(
            step_id="1",
            description="Open blocked",
            tool="browser.open_url",
            arguments={"url": f"{stress_http_server}/captcha-gate"},
            depends_on=[],
            success_criteria=["Page loaded"],
            status=StepStatus.COMPLETED,
        ),
        PlanStep(
            step_id="2",
            description="Summarize",
            tool="browser.get_page_summary",
            arguments={},
            depends_on=["1"],
            success_criteria=["Summary extracted"],
            status=StepStatus.COMPLETED,
        ),
    ])
    for title_txt, body_txt in (
        ("Access Denied", "Akamai Reference #18.stress.test"),
        ("Attention Required! | Cloudflare", "Please verify you are human (CAPTCHA)"),
        ("Too Many Requests", "Rate limit exceeded"),
    ):
        report = OutcomeVerifier.verify(
            "Research laptops and summarize specs",
            dummy_graph,
            [
                StepObservation(step_id="1", action="browser.open_url", success=True, output={"status_code": 403}),
                StepObservation(step_id="2", action="browser.get_page_summary", success=True, output={"state": {"title": title_txt}, "visible_text": body_txt}),
            ],
            has_live_tool_executor=True,
        )
        assert report.passed is False, f"Blocked page '{title_txt}' must not pass OutcomeVerifier"

    # 2. Verify autonomous execution hitting a bot gate pivots cleanly to /public-specs without bypassing CAPTCHA
    _, _, broker, account_id, dev, approved, _, executor = _make_worker_harness(tmp_path)
    out_md = approved / "Resilient_Research.md"

    class _BotPivotGw:
        async def generate(self, prompt: str, **kwargs):
            if "Recovery Rules (CRITICAL):" in prompt:
                return GenerationResult(
                    text=json.dumps({
                        "steps": [
                            {
                                "step_id": "p1",
                                "description": "Pivot to unblocked public specs page",
                                "tool_id": "browser.open_url",
                                "arguments": {
                                    "url": f"{stress_http_server}/public-specs",
                                    "session_id": "bot_resilience",
                                    "allowed_internal_hosts": ["127.0.0.1"],
                                },
                                "depends_on": [],
                            },
                            {
                                "step_id": "p2",
                                "description": "Extract public hardware specs table",
                                "tool_id": "browser.extract_structured_data",
                                "arguments": {"session_id": "bot_resilience", "mode": "tables"},
                                "depends_on": ["p1"],
                            },
                            {
                                "step_id": "p3",
                                "description": "Write grounded research report noting blocked portal honestly",
                                "tool_id": "files.write",
                                "arguments": {
                                    "path": str(out_md),
                                    "content": (
                                        "# Resilient Research Report\n\n"
                                        "- CAPTCHA gate (/captcha-gate) was NOT bypassed and returned no spec data.\n"
                                        "- Public fallback (/public-specs): Framework Laptop 16 (32GB DDR5, $1699), ThinkPad T14 Gen 5 ($1449).\n"
                                    ),
                                    "overwrite": True,
                                },
                                "depends_on": ["p2"],
                            },
                        ]
                    }),
                    model="deepseek-chat",
                    provider="deepseek",
                    usage={"total_tokens": 110},
                )

            return GenerationResult(
                text=json.dumps({
                    "is_direct_answer": False,
                    "goal": "Research hardware specs with fallback",
                    "steps": [
                        {
                            "step_id": "1",
                            "description": "Open initial portal",
                            "tool_id": "browser.open_url",
                            "arguments": {
                                "url": f"{stress_http_server}/captcha-gate",
                                "session_id": "bot_resilience",
                                "allowed_internal_hosts": ["127.0.0.1"],
                            },
                            "depends_on": [],
                        },
                        {
                            "step_id": "2",
                            "description": "Locate product specification table on portal",
                            "tool_id": "browser.click",
                            "arguments": {
                                "session_id": "bot_resilience",
                                "locator": {"strategy": "css", "value": "table#specs a.details"},
                                "timeout_ms": 800,
                            },
                            "depends_on": ["1"],
                        },
                    ],
                }),
                model="deepseek-chat",
                provider="deepseek",
                usage={"total_tokens": 90},
            )

    ctrl = AdaptiveCycleController(
        model_gateway=_BotPivotGw(),
        execution_policy=broker,
        tool_executor=executor,
        budget=ExecutionBudget(max_replans=2, max_tokens=20000, max_model_calls=10),
    )
    try:
        res = await ctrl.execute_cycle(
            task_id=uuid4(),
            user_request=f"Research hardware specs via browser and save {out_md}",
            context={
                "account_id": account_id,
                "owner_id": account_id,
                "device_id": str(dev.id),
                "autonomy_mode": "full_autonomy",
                "protect_destructive": False,
                "operating_mode": "online",
                "offline_lock": "unlocked",
                "approved_roots": [str(approved)],
                "allowed_internal_hosts": ["127.0.0.1"],
            },
        )
        assert res.final_status_recommendation == "completed"
        assert res.replan_attempts == 1
        assert res.verification_evidence["outcome_verification"]["passed"] is True
        saved_txt = out_md.read_text(encoding="utf-8")
        assert "Framework Laptop 16" in saved_txt
        assert "NOT bypassed" in saved_txt
    finally:
        reset_worker_adapters()
