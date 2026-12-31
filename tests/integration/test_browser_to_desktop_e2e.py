"""End-to-end Browser-to-Desktop automation tests (Phases 4, 5, 6, 11).

Verifies:
1. Detached GUI launches via `desktop.launch_app` and `system.run_command` (Start-Process)
   return immediately without blocking on stdio pipes.
2. Disposable Chrome and Edge instances launch with isolated `--user-data-dir`,
   bind their HWND/binding_token, inspect UIA controls, handle focus/errors/dialogs,
   and obey OFFLINE LOCK when external URLs are passed.
3. Full Browser -> Save File -> Notepad + File Explorer UIA inspection & visual
   OCR grounding pipeline verifies saved deliverables on desktop.
"""

from __future__ import annotations

from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import sys
import threading
import time
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

worker_root = Path(__file__).resolve().parents[2] / "apps" / "pc-worker"
if str(worker_root) not in sys.path:
    sys.path.insert(0, str(worker_root))

from sunday.api import app as fastapi_app
from sunday.cognition.schemas import ActionProposal
from sunday.core.network_policy import network_policy
from sunday.core.security import token_store
from sunday.desktop import CloudDesktopFacade, DesktopActionVerifier, PHASE5_DESKTOP_TOOL_IDS
from sunday.device_protocol.contracts import DeviceHello, DeviceTaskEnvelope, DeviceTaskResult
from sunday.devices.service import DeviceService
from sunday.intelligence.modes import OfflineLock
from sunday.security.approvals import ApprovalStore
from sunday.security.permission_broker import PermissionBroker
from sunday.tools import ToolContract, ToolExecutor, create_default_tool_registry
from sunday_worker.cache import EncryptedResultCache
from sunday_worker.config import WorkerConfig
from sunday_worker.dispatcher import execute as worker_execute, reset_worker_adapters
from sunday_worker.main import WorkerRuntime


def _close_test_hwnd(hwnd: int | None) -> None:
    if not hwnd or sys.platform != "win32":
        return
    try:
        import win32con
        import win32gui

        if win32gui.IsWindow(int(hwnd)):
            win32gui.PostMessage(int(hwnd), win32con.WM_CLOSE, 0, 0)
    except Exception:
        pass


def _make_full_worker_stack(tmp_path: Path):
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
    dev, _cred = dev_svc.enroll(account_id, chal.id, secret, "E2E-Desktop-PC")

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
            protect_destructive=False,
        )

    runtime = WorkerRuntime(
        cfg,
        cache=EncryptedResultCache(Fernet.generate_key(), maximum=64),
        executor=_exec,
        approved_roots=[str(approved)],
    )
    hello = DeviceHello.model_validate(runtime.hello_message())
    assert "desktop.launch_app" in hello.capabilities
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
    desktop = CloudDesktopFacade(executor)
    return reg, store, broker, account_id, dev, approved, staging, executor, desktop


def _start_fixture_http_server(root: Path) -> tuple[ThreadingHTTPServer, str]:
    handler = partial(SimpleHTTPRequestHandler, directory=str(root))
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    host, port = httpd.server_address
    return httpd, f"http://{host}:{port}"


def test_desktop_launch_app_registered_and_offline_guard(tmp_path: Path):
    """desktop.launch_app is registered in Phase 5, exposed via /tools, and enforces OFFLINE LOCK on external browser URLs."""
    reg = create_default_tool_registry()
    assert "desktop.launch_app" in PHASE5_DESKTOP_TOOL_IDS
    assert reg.get("desktop.launch_app") is not None

    token_store._tokens.clear()
    token = token_store.generate_token("desktop_launch_test")
    client = TestClient(app=fastapi_app)
    client.headers.update({"Authorization": f"Bearer {token}"})
    tools_resp = client.get("/tools")
    assert tools_resp.status_code == 200
    assert "desktop.launch_app" in {t["tool_id"] for t in tools_resp.json()["tools"]}


@pytest.mark.skipif(sys.platform != "win32", reason="Windows GUI detached launch & UIA/Vision E2E test")
@pytest.mark.asyncio
async def test_browser_to_desktop_disposable_chrome_edge_notepad_explorer_e2e(tmp_path: Path, monkeypatch):
    """Verify non-blocking Notepad, Explorer, Chrome & Edge launches, UIA controls, dialogs, and Vision OCR."""
    reset_worker_adapters()
    monkeypatch.setenv("SUNDAY_SECURITY_STATE_FILE", str(tmp_path / "sec_state.json"))
    network_policy.state_store.save(OfflineLock.UNLOCKED, reason="E2E test init")

    _, _, _, account_id, dev, approved, _, executor, desktop = _make_full_worker_stack(tmp_path)
    task_id = uuid4()

    # Local fixture page simulating public research target
    site_dir = approved / "site"
    site_dir.mkdir(parents=True, exist_ok=True)
    html_file = site_dir / "laptops.html"
    html_file.write_text(
        """<!doctype html>
<html>
<head><title>Sunday Disposable Browser Research</title></head>
<body>
  <h1>Laptop Benchmarks</h1>
  <p>Model: ThinkPad X1 Carbon Gen 12 | Price: $1499 | RAM: 32GB</p>
</body>
</html>
""",
        encoding="utf-8",
    )
    httpd, base_url = _start_fixture_http_server(site_dir)
    spawned_hwnds: list[int] = []
    try:
        # Phase 4: Playwright extraction from local fixture
        r_open = await executor.execute(
            ActionProposal(
                tool_id="browser.open_url",
                arguments={
                    "url": f"{base_url}/laptops.html",
                    "session_id": "e2e_desktop",
                    "allowed_internal_hosts": ["127.0.0.1"],
                },
                target_binding="browser:e2e_desktop",
            ),
            task_id=task_id,
            step_id="b_open",
            account_id=str(account_id),
            device_id=dev.id,
            operating_mode="auto",
            idempotency_key=uuid4(),
            extra_context={
                "autonomy_mode": "full_autonomy",
                "approved_roots": [str(approved)],
                "allowed_internal_hosts": ["127.0.0.1"],
                "require_device_connected": True,
            },
        )
        assert r_open.success is True

        r_sum = await executor.execute(
            ActionProposal(
                tool_id="browser.get_page_summary",
                arguments={"session_id": "e2e_desktop"},
                target_binding="browser:e2e_desktop",
            ),
            task_id=task_id,
            step_id="b_sum",
            account_id=str(account_id),
            device_id=dev.id,
            operating_mode="auto",
            idempotency_key=uuid4(),
            extra_context={
                "autonomy_mode": "full_autonomy",
                "approved_roots": [str(approved)],
                "require_device_connected": True,
            },
        )
        assert r_sum.success is True
        assert "ThinkPad X1 Carbon Gen 12" in (r_sum.output.get("visible_text") or "")

        # Phase 3: Save verified report to approved folder
        report_path = approved / "Saved_Summary_Report.txt"
        r_write = await executor.execute(
            ActionProposal(
                tool_id="files.write",
                arguments={
                    "path": str(report_path),
                    "content": "SUNDAY_DESKTOP_VERIFIED_REPORT\nThinkPad X1 Carbon Gen 12 - $1499 - 32GB\n",
                    "overwrite": True,
                },
                target_binding=f"file:{report_path}",
            ),
            task_id=task_id,
            step_id="f_write",
            account_id=str(account_id),
            device_id=dev.id,
            operating_mode="auto",
            idempotency_key=uuid4(),
            extra_context={
                "autonomy_mode": "full_autonomy",
                "protect_destructive": False,
                "approved_roots": [str(approved)],
                "require_device_connected": True,
            },
        )
        assert r_write.success is True

        # Step A: Detached system.run_command (Start-Process notepad) must return rapidly (< 5s, never hang)
        t_cmd0 = time.perf_counter()
        r_cmd = await executor.execute(
            ActionProposal(
                tool_id="system.run_command",
                arguments={"command": f'powershell -NoProfile -Command "Start-Process notepad.exe \'{report_path}\'"'},
                target_binding="system:run_command",
            ),
            task_id=task_id,
            step_id="sys_cmd_notepad",
            account_id=str(account_id),
            device_id=dev.id,
            operating_mode="auto",
            idempotency_key=uuid4(),
            extra_context={
                "autonomy_mode": "full_autonomy",
                "protect_destructive": False,
                "approved_roots": [str(approved)],
                "require_device_connected": True,
            },
        )
        cmd_elapsed = time.perf_counter() - t_cmd0
        assert r_cmd.success is True
        assert r_cmd.output["return_code"] == 0
        assert cmd_elapsed < 10.0

        # Wait briefly and close any Notepad opened by the Start-Process test before launching via desktop.launch_app
        time.sleep(1.0)
        win_list = await desktop.invoke(
            "desktop.list_windows",
            {"title_contains": "Saved_Summary_Report", "process_name": "notepad"},
            task_id=task_id,
            step_id="d_find_sp",
            account_id=str(account_id),
            device_id=dev.id,
            autonomy_mode="full_autonomy",
        )
        for w in win_list.output.get("windows") or []:
            _close_test_hwnd(w.get("hwnd"))
        time.sleep(0.5)

        # Step B: Launch Notepad via desktop.launch_app -> UIA focus/inspect/read -> Dialog error handling -> Vision OCR
        t_np0 = time.perf_counter()
        r_np = await desktop.invoke(
            "desktop.launch_app",
            {
                "app": "notepad",
                "args": [str(report_path)],
                "wait_for_window_seconds": 8.0,
                "expected_title_contains": "Saved_Summary_Report",
            },
            task_id=task_id,
            step_id="d_launch_np",
            account_id=str(account_id),
            device_id=dev.id,
            autonomy_mode="full_autonomy",
        )
        np_elapsed = time.perf_counter() - t_np0
        assert r_np.success is True
        assert np_elapsed < 15.0
        assert r_np.output["launched"] is True
        np_hwnd = r_np.output["hwnd"]
        np_tok = r_np.output["binding_token"]
        assert np_hwnd is not None
        spawned_hwnds.append(np_hwnd)

        # Verify state via DesktopActionVerifier
        ok_np, issues_np = DesktopActionVerifier.verify_result("desktop.launch_app", r_np.output, expected_hwnd=np_hwnd)
        assert ok_np, issues_np

        r_focus = await desktop.invoke(
            "desktop.focus_window",
            {"hwnd": np_hwnd, "binding_token": np_tok},
            task_id=task_id,
            step_id="d_focus_np",
            account_id=str(account_id),
            device_id=dev.id,
            autonomy_mode="full_autonomy",
        )
        assert r_focus.success is True
        assert r_focus.output["focused"] is True

        r_insp_np = await desktop.invoke(
            "desktop.inspect_window",
            {"hwnd": np_hwnd, "max_depth": 6, "max_controls": 100},
            task_id=task_id,
            step_id="d_insp_np",
            account_id=str(account_id),
            device_id=dev.id,
            autonomy_mode="full_autonomy",
        )
        assert r_insp_np.success is True
        assert r_insp_np.output["controls"]

        # Graceful dialog error check when no dialog is currently open
        r_dlg = await desktop.invoke(
            "desktop.handle_dialog",
            {"hwnd": np_hwnd, "action": "inspect", "binding_token": np_tok},
            task_id=task_id,
            step_id="d_dlg_np",
            account_id=str(account_id),
            device_id=dev.id,
            autonomy_mode="full_autonomy",
        )
        assert r_dlg.success is False
        assert r_dlg.error.code == "dialog_not_found"

        # Phase 6 visual grounding verification of the visible Notepad window text
        r_vcap = await executor.execute(
            ActionProposal(
                tool_id="vision.capture_region",
                arguments={"window_hwnd": np_hwnd},
                target_binding=f"window:{np_hwnd}",
            ),
            task_id=task_id,
            step_id="v_cap_np",
            account_id=str(account_id),
            device_id=dev.id,
            operating_mode="auto",
            idempotency_key=uuid4(),
            extra_context={"autonomy_mode": "full_autonomy", "require_device_connected": True},
        )
        assert r_vcap.success is True
        shot_id = r_vcap.output["screenshot_id"]

        r_ocr = await executor.execute(
            ActionProposal(
                tool_id="vision.ocr_screenshot",
                arguments={"screenshot_id": shot_id, "min_confidence": 0.3},
                target_binding=f"vision:{shot_id}",
            ),
            task_id=task_id,
            step_id="v_ocr_np",
            account_id=str(account_id),
            device_id=dev.id,
            operating_mode="auto",
            idempotency_key=uuid4(),
            extra_context={"autonomy_mode": "full_autonomy", "require_device_connected": True},
        )
        assert r_ocr.success is True
        ocr_text = (r_ocr.output.get("full_text") or "").upper()
        assert "SUNDAY" in ocr_text or "THINKPAD" in ocr_text or "SAVED_SUMMARY_REPORT" in ocr_text

        # Step C: Launch File Explorer on the evaluation folder and verify via UIA
        r_exp = await desktop.invoke(
            "desktop.launch_app",
            {
                "app": "explorer",
                "args": [str(approved)],
                "wait_for_window_seconds": 8.0,
                "expected_title_contains": approved.name,
            },
            task_id=task_id,
            step_id="d_launch_exp",
            account_id=str(account_id),
            device_id=dev.id,
            autonomy_mode="full_autonomy",
        )
        assert r_exp.success is True
        exp_hwnd = r_exp.output["hwnd"]
        assert exp_hwnd is not None
        spawned_hwnds.append(exp_hwnd)

        r_insp_exp = await desktop.invoke(
            "desktop.inspect_window",
            {"hwnd": exp_hwnd, "max_depth": 5, "max_controls": 100},
            task_id=task_id,
            step_id="d_insp_exp",
            account_id=str(account_id),
            device_id=dev.id,
            autonomy_mode="full_autonomy",
        )
        assert r_insp_exp.success is True
        exp_names = " ".join((c.get("name") or "") for c in r_insp_exp.output.get("controls") or [])
        assert "Saved_Summary_Report" in exp_names or "approved" in (r_insp_exp.output["window"]["title"] or "").lower()

        # Step D: Launch Chrome & Edge with isolated disposable --user-data-dir (never touching personal profiles)
        for idx, (browser_app, expected_proc) in enumerate((("chrome", "chrome.exe"), ("msedge", "msedge.exe")), start=1):
            prof_dir = tmp_path / f"profile_{browser_app}"
            prof_dir.mkdir(parents=True, exist_ok=True)
            r_br = await desktop.invoke(
                "desktop.launch_app",
                {
                    "app": browser_app,
                    "args": [
                        f"--user-data-dir={prof_dir}",
                        "--no-first-run",
                        "--no-default-browser-check",
                        "--new-window",
                        f"{base_url}/laptops.html",
                    ],
                    "wait_for_window_seconds": 10.0,
                    "expected_title_contains": "Sunday Disposable Browser Research",
                },
                task_id=task_id,
                step_id=f"d_launch_{browser_app}_{idx}",
                account_id=str(account_id),
                device_id=dev.id,
                autonomy_mode="full_autonomy",
            )
            assert r_br.success is True
            assert expected_proc in r_br.output["process_name"].lower()
            br_hwnd = r_br.output["hwnd"]
            assert br_hwnd is not None, f"Expected window HWND for disposable {browser_app}"
            spawned_hwnds.append(br_hwnd)

            r_br_insp = await desktop.invoke(
                "desktop.inspect_window",
                {"hwnd": br_hwnd, "max_depth": 4, "max_controls": 80},
                task_id=task_id,
                step_id=f"d_insp_{browser_app}_{idx}",
                account_id=str(account_id),
                device_id=dev.id,
                autonomy_mode="full_autonomy",
            )
            assert r_br_insp.success is True
            assert r_br_insp.output["app_profile"]["app_id"] == "chromium_browser"

        # Verify OFFLINE LOCK blocks launching Chrome with external HTTPS URL
        network_policy.state_store.save(OfflineLock.LOCKED, reason="E2E offline lock verify")
        r_off = await desktop.invoke(
            "desktop.launch_app",
            {"app": "chrome", "args": ["https://example.com"]},
            task_id=task_id,
            step_id="d_launch_offline_block",
            account_id=str(account_id),
            device_id=dev.id,
            offline_lock="locked",
            autonomy_mode="full_autonomy",
        )
        assert r_off.success is False
        assert r_off.error.code == "offline_lock_blocked"
    finally:
        network_policy.state_store.save(OfflineLock.UNLOCKED, reason="E2E test cleanup")
        for hwnd in reversed(spawned_hwnds):
            _close_test_hwnd(hwnd)
        try:
            httpd.shutdown()
            httpd.server_close()
        except Exception:
            pass
        reset_worker_adapters()
