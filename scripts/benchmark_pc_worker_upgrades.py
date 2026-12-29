"""Benchmark & feature-check script for pc-worker TailRemote-inspired upgrades.

Exercises the real ToolExecutor -> DeviceService -> WorkerRuntime -> pc-worker
pipeline against a live disposable Win32 window and live desktop monitor.
"""
from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
import statistics
import subprocess
import sys
import tempfile
import time
from typing import Any, Callable, Dict, List
from uuid import uuid4

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend"
WORKER_DIR = REPO_ROOT / "apps" / "pc-worker"
for p in (str(BACKEND_DIR), str(WORKER_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from cryptography.fernet import Fernet

from sunday.cognition.schemas import ActionProposal
from sunday.desktop import CloudDesktopFacade
from sunday.device_protocol.contracts import DeviceHello, DeviceTaskEnvelope, DeviceTaskResult
from sunday.devices.service import DeviceService
from sunday.security.approvals import ApprovalStore
from sunday.security.permission_broker import PermissionBroker
from sunday.tools import ToolContract, ToolExecutor, create_default_tool_registry
from sunday_worker.cache import EncryptedResultCache
from sunday_worker.config import WorkerConfig
from sunday_worker.dispatcher import execute as worker_execute, reset_worker_adapters
from sunday_worker.main import WorkerRuntime

LIVE_WINDOW_SCRIPT = """
import win32gui, win32con, win32api

BTN_ID = 201
EDIT_ID = 202
RO_EDIT_ID = 203
PASS_ID = 204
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
wc.lpszClassName = "SundayBenchWinClass"
wc.hInstance = win32api.GetModuleHandle(None)
wc.hbrBackground = win32con.COLOR_WINDOW + 1
cls = win32gui.RegisterClass(wc)
hwnd = win32gui.CreateWindow(
    cls, "SundayBenchWin",
    win32con.WS_OVERLAPPEDWINDOW | win32con.WS_VISIBLE,
    140, 140, 520, 300, 0, 0, wc.hInstance, None
)
h_edit = win32gui.CreateWindow(
    "EDIT", "",
    win32con.WS_CHILD | win32con.WS_VISIBLE | win32con.WS_BORDER | win32con.ES_AUTOHSCROLL,
    20, 20, 280, 28, hwnd, EDIT_ID, wc.hInstance, None
)
win32gui.CreateWindow(
    "EDIT", "ReadOnlyText",
    win32con.WS_CHILD | win32con.WS_VISIBLE | win32con.WS_BORDER | win32con.ES_READONLY,
    20, 58, 280, 28, hwnd, RO_EDIT_ID, wc.hInstance, None
)
win32gui.CreateWindow(
    "EDIT", "SecretPw",
    win32con.WS_CHILD | win32con.WS_VISIBLE | win32con.WS_BORDER | win32con.ES_PASSWORD,
    20, 96, 280, 28, hwnd, PASS_ID, wc.hInstance, None
)
win32gui.CreateWindow(
    "BUTTON", "BenchBtn",
    win32con.WS_CHILD | win32con.WS_VISIBLE | win32con.BS_PUSHBUTTON,
    20, 136, 120, 32, hwnd, BTN_ID, wc.hInstance, None
)
h_lbl = win32gui.CreateWindow(
    "STATIC", "Ready",
    win32con.WS_CHILD | win32con.WS_VISIBLE,
    20, 180, 420, 28, hwnd, 205, wc.hInstance, None
)
win32gui.SetFocus(h_edit)
win32gui.PumpMessages()
"""


async def _median_ms_async(fn: Callable[[], Any], *, runs: int = 7, warmup: int = 1) -> float:
    for _ in range(warmup):
        await fn()
    samples: List[float] = []
    for _ in range(runs):
        t0 = time.perf_counter()
        await fn()
        samples.append((time.perf_counter() - t0) * 1000.0)
    return round(statistics.median(samples), 2)


def _median_ms_sync(fn: Callable[[], Any], *, runs: int = 7, warmup: int = 1) -> float:
    for _ in range(warmup):
        fn()
    samples: List[float] = []
    for _ in range(runs):
        t0 = time.perf_counter()
        fn()
        samples.append((time.perf_counter() - t0) * 1000.0)
    return round(statistics.median(samples), 2)


def _build_pipeline(tmp_path: Path):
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
    dev, _cred = dev_svc.enroll(account_id, chal.id, secret, "Bench-PC")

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


async def run_suite(phase: str) -> Dict[str, Any]:
    reset_worker_adapters()
    with tempfile.TemporaryDirectory(prefix=f"sunday_bench_{phase}_") as td:
        tmp_path = Path(td)
        account_id, dev, executor, facade = _build_pipeline(tmp_path)
        task_id = uuid4()

        proc = subprocess.Popen([sys.executable, "-c", LIVE_WINDOW_SCRIPT])
        try:
            target_win = None
            for _ in range(50):
                res = await facade.invoke(
                    "desktop.list_windows",
                    {"title_contains": "SundayBenchWin"},
                    task_id=task_id,
                    step_id="b_list",
                    account_id=str(account_id),
                    device_id=dev.id,
                )
                if res.success and res.output.get("windows"):
                    target_win = res.output["windows"][0]
                    break
                time.sleep(0.1)
            if target_win is None:
                raise RuntimeError("SundayBenchWin did not appear")

            hwnd = int(target_win["hwnd"])
            pid = int(target_win["pid"])
            token = str(target_win["binding_token"])
            rect = target_win["rect"]
            cx = (rect["left"] + rect["right"]) // 2
            cy = (rect["top"] + rect["bottom"]) // 2

            # Focus window & focus edit control (202)
            await facade.invoke(
                "desktop.focus_window",
                {"hwnd": hwnd, "expected_pid": pid, "binding_token": token},
                task_id=task_id,
                step_id="b_focus",
                account_id=str(account_id),
                device_id=dev.id,
            )
            import win32gui
            edit_hwnd = win32gui.GetDlgItem(hwnd, 202)
            if edit_hwnd:
                await facade.invoke(
                    "desktop.click_control",
                    {"hwnd": hwnd, "selector": {"automation_id": "202"}, "binding_token": token, "fast_mode": True},
                    task_id=task_id,
                    step_id="b_focus_edit",
                    account_id=str(account_id),
                    device_id=dev.id,
                )

            # 1. desktop.capture_screenshot (monitor)
            mon_shot_backends: list[str] = []
            mon_shot_cursors: list[str] = []

            async def _mon_shot():
                r = await facade.invoke(
                    "desktop.capture_screenshot",
                    {},
                    task_id=task_id,
                    step_id=f"b_mshot_{uuid4().hex[:6]}",
                    account_id=str(account_id),
                    device_id=dev.id,
                )
                assert r.success, r.error
                mon_shot_backends.append(r.output.get("capture_backend", "mss"))
                if "cursor_shape" in r.output:
                    mon_shot_cursors.append(r.output["cursor_shape"])

            mon_shot_ms = await _median_ms_async(_mon_shot)

            # 2. vision.capture_region (monitor)
            vis_backends: list[str] = []
            vis_cursors: list[str] = []

            async def _vis_shot():
                r = await executor.execute(
                    ActionProposal(
                        tool_id="vision.capture_region",
                        arguments={"monitor_index": 1},
                        target_binding="vision:monitor:1",
                    ),
                    task_id=task_id,
                    step_id=f"b_vshot_{uuid4().hex[:6]}",
                    account_id=str(account_id),
                    device_id=dev.id,
                    extra_context={"require_device_connected": True},
                )
                assert r.success, r.error
                vis_backends.append(r.output.get("capture_backend", "mss"))
                if "cursor_shape" in r.output:
                    vis_cursors.append(r.output["cursor_shape"])

            vis_shot_ms = await _median_ms_async(_vis_shot)

            # 3. desktop.capture_screenshot (hwnd)
            async def _win_shot():
                r = await facade.invoke(
                    "desktop.capture_screenshot",
                    {"hwnd": hwnd},
                    task_id=task_id,
                    step_id=f"b_wshot_{uuid4().hex[:6]}",
                    account_id=str(account_id),
                    device_id=dev.id,
                )
                assert r.success, r.error

            win_shot_ms = await _median_ms_async(_win_shot)

            # 4. desktop.send_keys (fast_mode=True, full_autonomy)
            async def _send_keys():
                r = await facade.invoke(
                    "desktop.send_keys",
                    {"hwnd": hwnd, "binding_token": token, "keys": "a", "is_shortcut": False, "fast_mode": True},
                    task_id=task_id,
                    step_id=f"b_keys_{uuid4().hex[:6]}",
                    account_id=str(account_id),
                    device_id=dev.id,
                    autonomy_mode="full_autonomy",
                )
                assert r.success, r.error

            send_keys_ms = await _median_ms_async(_send_keys)

            # 5. desktop.pointer_action (move inside window)
            point_targets: list[Any] = []

            async def _ptr_move():
                r = await facade.invoke(
                    "desktop.pointer_action",
                    {"hwnd": hwnd, "action": "move", "x": cx, "y": cy, "binding_token": token},
                    task_id=task_id,
                    step_id=f"b_ptr_{uuid4().hex[:6]}",
                    account_id=str(account_id),
                    device_id=dev.id,
                    autonomy_mode="full_autonomy",
                )
                assert r.success, r.error
                if r.output.get("point_target") is not None:
                    point_targets.append(r.output["point_target"])

            pointer_move_ms = await _median_ms_async(_ptr_move)

            # 6. observe_state / focused-field probe
            obs_states: list[dict] = []

            async def _observe_fast():
                r = await facade.invoke(
                    "desktop.observe_state",
                    {"hwnd": hwnd, "binding_token": token, "fast_mode": True},
                    task_id=task_id,
                    step_id=f"b_obs_{uuid4().hex[:6]}",
                    account_id=str(account_id),
                    device_id=dev.id,
                )
                assert r.success, r.error
                obs_states.append(r.output["state"])

            observe_fast_ms = await _median_ms_async(_observe_fast)

            inspect_t0 = time.perf_counter()
            r_insp = await facade.invoke(
                "desktop.inspect_window",
                {"hwnd": hwnd},
                task_id=task_id,
                step_id="b_insp",
                account_id=str(account_id),
                device_id=dev.id,
            )
            assert r_insp.success
            inspect_window_ms = round((time.perf_counter() - inspect_t0) * 1000.0, 2)

            probe_text_focus_ms = None
            has_text_focus = False
            has_cursor_shape = bool(mon_shot_cursors and vis_cursors)
            has_secure_desktop_error = False
            has_occlusion_guard = False
            has_sendinput_virtualdesk = False

            try:
                from sunday_worker.windows import probes, native_input

                has_text_focus = hasattr(probes, "probe_text_focus") and obs_states[-1].get("text_focus") is not None
                has_secure_desktop_error = hasattr(probes, "is_secure_desktop_active")
                has_occlusion_guard = hasattr(probes, "is_point_occluded_by_other_window")
                has_sendinput_virtualdesk = hasattr(native_input, "send_keys_native")
                if has_text_focus:
                    probe_text_focus_ms = _median_ms_sync(lambda: probes.probe_text_focus(timeout_ms=80))
            except ImportError:
                pass

            return {
                "phase": phase,
                "metrics_ms": {
                    "desktop_capture_monitor_ms": mon_shot_ms,
                    "vision_capture_monitor_ms": vis_shot_ms,
                    "desktop_capture_window_ms": win_shot_ms,
                    "desktop_send_keys_ms": send_keys_ms,
                    "desktop_pointer_move_ms": pointer_move_ms,
                    "desktop_observe_state_fast_ms": observe_fast_ms,
                    "desktop_inspect_window_ms": inspect_window_ms,
                    "probe_text_focus_ms": probe_text_focus_ms,
                },
                "backends": {
                    "desktop_capture_monitor": mon_shot_backends[-1] if mon_shot_backends else "unknown",
                    "vision_capture_monitor": vis_backends[-1] if vis_backends else "unknown",
                },
                "features": {
                    "has_cursor_shape": has_cursor_shape,
                    "has_text_focus": has_text_focus,
                    "has_secure_desktop_error": has_secure_desktop_error,
                    "has_occlusion_guard": has_occlusion_guard,
                    "has_dxgi_backend": (mon_shot_backends[-1] == "dxgi" if mon_shot_backends else False),
                    "has_sendinput_virtualdesk": has_sendinput_virtualdesk,
                },
                "samples": {
                    "cursor_shape": mon_shot_cursors[-1] if mon_shot_cursors else None,
                    "text_focus": obs_states[-1].get("text_focus") if obs_states else None,
                    "point_target": point_targets[-1] if point_targets else None,
                },
            }
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except Exception:
                proc.kill()
            reset_worker_adapters()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--phase", choices=["before", "after"], required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    data = asyncio.run(run_suite(args.phase))
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    print(json.dumps(data, indent=2))


if __name__ == "__main__":
    main()
