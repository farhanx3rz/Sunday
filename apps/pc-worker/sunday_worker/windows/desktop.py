"""Local PC Worker adapter executing all 13 Phase 5 Windows desktop.* tools."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from typing import Any, Dict, Iterable, Optional, Sequence
from uuid import uuid4
from urllib.parse import urlparse

try:
    import mss
except ImportError:
    mss = None  # type: ignore[assignment]
from PIL import Image

from sunday.autonomy.contracts import (
    ClipboardInput,
    ClipboardOutput,
    GlobalHotkeyInput,
    GlobalHotkeyOutput,
    PointerActionInput,
    PointerActionOutput,
    WindowManageInput,
    WindowManageOutput,
)
from sunday.autonomy.registry import PHASE7_DESKTOP_TOOL_IDS
from sunday.core.audit import redact_secrets
from sunday.desktop.contracts import (
    AutomationBackend,
    ControlScrollDirection,
    ControlSelector,
    DialogAction,
    LaunchAppInput,
    LaunchAppOutput,
    WindowIdentity,
)
from sunday.desktop.registry import PHASE5_DESKTOP_TOOL_IDS
from sunday.files.path_safety import PathSafetyError, PathSafetyGuard
from sunday.tools.contracts import ToolError
from sunday_worker.files.adapter import _resolve_approved_roots
from sunday_worker.security import get_windows_session_id, is_interactive_user_session

from .application_profiles import resolve_application_profile
from .controls import click_control, fill_control, format_compact_controls, read_control, scroll_control
from .dialogs import handle_dialog
from .focus import FocusGuard
from .keyboard import send_window_keys
from .native_input import send_keys_native, send_mouse_click, send_mouse_drag, send_mouse_move
from .probes import is_point_occluded_by_other_window, is_secure_desktop_active, probe_point_target, query_cursor_shape
from .processes import list_processes
from .uia import BackendFactory, com_initialized
from .verification import capture_window_state
from .windows import Win32WindowDriver, resolve_target_window, verify_window_binding


def _default_desktop_staging_dir() -> Path:
    explicit = os.environ.get("SUNDAY_DESKTOP_STAGING_DIR", "").strip()
    if explicit:
        return Path(explicit)
    return Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "Sunday" / ".sunday_staging"


def _prune_oldest_pngs(shots_dir: Path, *, max_files: int = 64) -> None:
    pngs = sorted(shots_dir.glob("*.png"), key=lambda p: p.stat().st_mtime, reverse=True)
    for stale in pngs[max_files:]:
        stale.unlink(missing_ok=True)


def _query_window_dpi_scale(hwnd: Optional[int]) -> float:
    if sys.platform != "win32":
        return 1.0
    try:
        import ctypes

        user32 = ctypes.windll.user32
        if hwnd and hasattr(user32, "GetDpiForWindow"):
            dpi = int(user32.GetDpiForWindow(int(hwnd)))
            if dpi > 0:
                return round(dpi / 96.0, 3)
        if hasattr(user32, "GetDpiForSystem"):
            dpi = int(user32.GetDpiForSystem())
            if dpi > 0:
                return round(dpi / 96.0, 3)
    except Exception:
        pass
    return 1.0


class LocalWindowsDesktopAdapter:
    """Executes allowlisted desktop.* tools exclusively inside the interactive Windows user session."""

    SUPPORTED_TOOLS = set(PHASE5_DESKTOP_TOOL_IDS) | set(PHASE7_DESKTOP_TOOL_IDS)

    def __init__(
        self,
        *,
        approved_roots: Optional[Sequence[str | Path]] = None,
        staging_dir: Optional[str | Path] = None,
        autonomy_mode: str = "restricted",
        driver: Optional[Win32WindowDriver] = None,
        focus_guard: Optional[FocusGuard] = None,
    ) -> None:
        try:
            resolved_roots = _resolve_approved_roots(approved_roots, autonomy_mode=autonomy_mode)
        except Exception:
            resolved_roots = [os.getcwd()]
        self.approved_roots = [str(r) for r in resolved_roots]
        self.autonomy_mode = str(autonomy_mode or "restricted").lower()
        self.staging_dir = Path(staging_dir) if staging_dir else _default_desktop_staging_dir()
        self.staging_dir.mkdir(parents=True, exist_ok=True)
        self.driver = driver or Win32WindowDriver()
        self.focus_guard = focus_guard or FocusGuard(self.driver)

    def update_scope(
        self,
        *,
        approved_roots: Optional[Iterable[str | Path]] = None,
        staging_dir: Optional[str | Path] = None,
        autonomy_mode: str = "restricted",
    ) -> None:
        try:
            self.approved_roots = [str(r) for r in _resolve_approved_roots(approved_roots, autonomy_mode=autonomy_mode)]
        except Exception:
            pass
        self.autonomy_mode = str(autonomy_mode or "restricted").lower()
        if staging_dir is not None:
            self.staging_dir = Path(staging_dir)
            self.staging_dir.mkdir(parents=True, exist_ok=True)

    def execute(self, tool_id: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
        if tool_id not in self.SUPPORTED_TOOLS:
            raise ValueError("unregistered tool")
        self.focus_guard.assert_interactive_session(tool_id)

        if tool_id == "desktop.list_processes":
            procs = list_processes(
                name_filter=arguments.get("name_filter"),
                limit=int(arguments.get("limit") or 100),
            )
            return {
                "processes": [p.model_dump(mode="json") for p in procs],
                "total_count": len(procs),
            }

        if tool_id == "desktop.list_windows":
            wins = self.driver.list_windows(
                title_contains=arguments.get("title_contains"),
                process_name=arguments.get("process_name"),
                include_invisible=bool(arguments.get("include_invisible", False)),
                limit=int(arguments.get("limit") or 100),
            )
            sid = get_windows_session_id()
            return {
                "session_id": sid,
                "interactive_session": is_interactive_user_session(sid),
                "foreground_hwnd": self.driver.get_foreground_hwnd(),
                "windows": [w.model_dump(mode="json") for w in wins],
                "total_count": len(wins),
            }

        if tool_id == "desktop.inspect_window":
            ident = resolve_target_window(
                self.driver,
                hwnd=arguments.get("hwnd"),
                title_contains=arguments.get("title_contains"),
                process_name=arguments.get("process_name"),
            )
            profile = resolve_application_profile(ident.process_name)
            backend = AutomationBackend(str(arguments.get("backend") or "auto"))
            eff_backend = profile.preferred_backend if backend == AutomationBackend.AUTO else backend.value
            controls = []
            with com_initialized():
                try:
                    pairs = BackendFactory.create_backend(eff_backend).inspect_controls(
                        ident.hwnd,
                        max_depth=int(arguments.get("max_depth") or 5),
                        max_controls=int(arguments.get("max_controls") or 120),
                    )
                    controls = [info for _w, info in pairs]
                except Exception:
                    controls = []
            state, _ = capture_window_state(
                self.driver,
                ident.hwnd,
                backend=backend,
                pre_ident=ident,
                pre_controls=controls,
            )
            return {
                "window": ident.model_dump(mode="json"),
                "app_profile": profile.to_summary().model_dump(mode="json"),
                "controls": [c.model_dump(mode="json") for c in controls],
                "compact_controls": format_compact_controls(
                    controls,
                    max_items=int(arguments.get("max_controls") or 120),
                ),
                "state": state.model_dump(mode="json"),
            }

        if tool_id == "desktop.focus_window":
            hwnd = int(arguments["hwnd"])
            ident = self.focus_guard.focus_window(
                hwnd,
                expected_pid=arguments.get("expected_pid"),
                expected_process_name=arguments.get("expected_process_name"),
                expected_title_contains=arguments.get("expected_title_contains"),
                binding_token=arguments.get("binding_token"),
                tool_id="desktop.focus_window",
            )
            state, _ = capture_window_state(self.driver, hwnd)
            return {
                "focused": True,
                "focus_lost": False,
                "window": ident.model_dump(mode="json"),
                "state": state.model_dump(mode="json"),
            }

        if tool_id == "desktop.read_control":
            hwnd = int(arguments["hwnd"])
            ident = verify_window_binding(
                self.driver,
                hwnd,
                expected_pid=arguments.get("expected_pid"),
                expected_process_name=arguments.get("expected_process_name"),
                binding_token=arguments.get("binding_token"),
            )
            selector = ControlSelector.model_validate(arguments["selector"])
            backend = AutomationBackend(str(arguments.get("backend") or "auto"))
            ctrl_info, text_val = read_control(self.driver, hwnd, selector, backend=backend)
            state, _ = capture_window_state(self.driver, hwnd, backend=backend, max_controls=40, max_depth=3)
            return {
                "control": ctrl_info.model_dump(mode="json"),
                "text_value": text_val,
                "window": ident.model_dump(mode="json"),
                "state": state.model_dump(mode="json"),
            }

        if tool_id == "desktop.click_control":
            hwnd = int(arguments["hwnd"])
            backend = AutomationBackend(str(arguments.get("backend") or "auto"))
            fast_mode = bool(arguments.get("fast_mode", False))
            pre_state, _ = capture_window_state(self.driver, hwnd, backend=backend, skip_controls=fast_mode)
            selector = ControlSelector.model_validate(arguments["selector"])
            method = click_control(
                self.driver,
                self.focus_guard,
                hwnd,
                selector,
                backend=backend,
                expected_pid=arguments.get("expected_pid"),
                expected_process_name=arguments.get("expected_process_name"),
                expected_title_contains=arguments.get("expected_title_contains"),
                binding_token=arguments.get("binding_token"),
                allow_coordinate_fallback=bool(arguments.get("allow_coordinate_fallback", False)),
                double_click=bool(arguments.get("double_click", False)),
            )
            post_state, _ = capture_window_state(self.driver, hwnd, backend=backend, skip_controls=fast_mode)
            return {
                "clicked": True,
                "method_used": method,
                "focus_lost": False,
                "pre_state_hash": pre_state.state_hash,
                "state": post_state.model_dump(mode="json"),
                "state_changed": post_state.state_hash != pre_state.state_hash,
                "verified": True,
            }

        if tool_id == "desktop.fill_control":
            hwnd = int(arguments["hwnd"])
            backend = AutomationBackend(str(arguments.get("backend") or "auto"))
            fast_mode = bool(arguments.get("fast_mode", False))
            selector = ControlSelector.model_validate(arguments["selector"])
            raw_text = str(arguments["text"])
            method, verified_len, masked = fill_control(
                self.driver,
                self.focus_guard,
                hwnd,
                selector,
                raw_text,
                backend=backend,
                expected_pid=arguments.get("expected_pid"),
                expected_process_name=arguments.get("expected_process_name"),
                expected_title_contains=arguments.get("expected_title_contains"),
                binding_token=arguments.get("binding_token"),
                is_sensitive_input=bool(arguments.get("is_sensitive_input", False)),
                verified_field=bool(arguments.get("verified_field", False)),
            )
            post_state, _ = capture_window_state(self.driver, hwnd, backend=backend, max_controls=40, max_depth=3, skip_controls=fast_mode)
            return {
                "filled": True,
                "method_used": method,
                "focus_lost": False,
                "verified_length": verified_len,
                "masked": masked,
                "redacted_value": "***" if masked else raw_text[:256],
                "state": post_state.model_dump(mode="json"),
                "verified": verified_len >= 0,
            }

        if tool_id == "desktop.send_keys":
            hwnd = int(arguments["hwnd"])
            fast_mode = bool(arguments.get("fast_mode", False))
            send_window_keys(
                self.driver,
                self.focus_guard,
                hwnd,
                str(arguments["keys"]),
                binding_token=str(arguments["binding_token"]),
                expected_pid=arguments.get("expected_pid"),
                expected_process_name=arguments.get("expected_process_name"),
                expected_title_contains=arguments.get("expected_title_contains"),
                is_shortcut=bool(arguments.get("is_shortcut", True)),
                verified_field=bool(arguments.get("verified_field", False)),
            )
            post_state, _ = capture_window_state(self.driver, hwnd, skip_controls=fast_mode)
            return {
                "sent": True,
                "focus_lost": False,
                "window": post_state.window.model_dump(mode="json"),
                "state": post_state.model_dump(mode="json"),
                "verified": True,
            }

        if tool_id == "desktop.scroll_control":
            hwnd = int(arguments["hwnd"])
            fast_mode = bool(arguments.get("fast_mode", False))
            direction = ControlScrollDirection(str(arguments.get("direction") or "down"))
            amount = int(arguments.get("amount") or 3)
            selector = ControlSelector.model_validate(arguments["selector"]) if arguments.get("selector") else None
            backend = AutomationBackend(str(arguments.get("backend") or "auto"))
            scroll_control(
                self.driver,
                self.focus_guard,
                hwnd,
                direction,
                amount,
                selector=selector,
                backend=backend,
                expected_pid=arguments.get("expected_pid"),
                expected_process_name=arguments.get("expected_process_name"),
                binding_token=arguments.get("binding_token"),
            )
            post_state, _ = capture_window_state(self.driver, hwnd, backend=backend, skip_controls=fast_mode)
            return {
                "scrolled": True,
                "direction": direction.value,
                "state": post_state.model_dump(mode="json"),
            }

        if tool_id == "desktop.handle_dialog":
            hwnd = int(arguments["hwnd"])
            action = DialogAction(str(arguments.get("action") or "inspect"))
            out = handle_dialog(
                self.driver,
                self.focus_guard,
                hwnd=hwnd,
                action=action,
                file_path=arguments.get("file_path"),
                button_name=arguments.get("button_name"),
                expected_pid=arguments.get("expected_pid"),
                expected_process_name=arguments.get("expected_process_name"),
                binding_token=arguments.get("binding_token"),
                approved_roots=self.approved_roots,
            )
            post_state, _ = capture_window_state(self.driver, hwnd)
            out["state"] = post_state.model_dump(mode="json")
            return out

        if tool_id == "desktop.capture_screenshot":
            if sys.platform == "win32":
                secure_active, desk_name = is_secure_desktop_active()
                if secure_active:
                    raise ToolError(
                        "secure_desktop_active",
                        f"Windows secure desktop ('{desk_name}') is active (UAC prompt or Lock Screen); screenshot unavailable",
                        retryable=True,
                        details={"desktop_name": desk_name, "secure_desktop": True},
                    )
            hwnd = arguments.get("hwnd")
            shots_dir = self.staging_dir / "desktop_screenshots"
            shots_dir.mkdir(parents=True, exist_ok=True)
            shot_id = f"dshot_{uuid4().hex[:12]}"
            out_path = shots_dir / f"{shot_id}.png"

            if hwnd is not None:
                ident = self.driver.get_window_identity(int(hwnd))
                r = ident.rect
                if r.width <= 0 or r.height <= 0:
                    raise ToolError("window_minimized", f"Window {hwnd} has zero area; restore before capture")
                region = {"left": r.left, "top": r.top, "width": r.width, "height": r.height}
            else:
                if mss is None:
                    raise ToolError("dependency_missing", "mss is required for desktop.capture_screenshot")
                with mss.MSS() as sct:
                    mon_idx = 0 if arguments.get("include_full_desktop") else 1
                    mon = sct.monitors[mon_idx] if mon_idx < len(sct.monitors) else sct.monitors[0]
                    region = {
                        "left": int(mon["left"]),
                        "top": int(mon["top"]),
                        "width": int(mon["width"]),
                        "height": int(mon["height"]),
                    }

            img: Optional[Image.Image] = None
            capture_backend = "mss"
            if sys.platform == "win32":
                try:
                    from sunday import native_bridge

                    native_cap = native_bridge.capture_region_bgra(
                        region["left"],
                        region["top"],
                        region["width"],
                        region["height"],
                        timeout_ms=0,
                    )
                    if native_cap is not None:
                        bgra_bytes, capture_backend = native_cap
                        img = Image.frombytes(
                            "RGB",
                            (int(region["width"]), int(region["height"])),
                            bgra_bytes,
                            "raw",
                            "BGRX",
                        )
                except Exception:
                    img = None

            if img is None:
                if mss is None:
                    raise ToolError("dependency_missing", "mss is required for desktop.capture_screenshot")
                with mss.MSS() as sct:
                    try:
                        grab = sct.grab(region)
                        img = Image.frombytes("RGB", grab.size, grab.bgra, "raw", "BGRX")
                        capture_backend = "mss"
                    except Exception as exc:
                        if hwnd is not None and sys.platform == "win32":
                            from sunday_worker.vision.capture import capture_hwnd_printwindow

                            img = capture_hwnd_printwindow(int(hwnd))
                            capture_backend = "printwindow"
                        else:
                            raise ToolError("screen_capture_unavailable", f"Desktop screenshot capture failed: {exc}") from exc

            img.save(out_path, format="PNG", compress_level=1)
            _prune_oldest_pngs(shots_dir, max_files=64)

            sha256 = hashlib.sha256(out_path.read_bytes()).hexdigest()
            return {
                "screenshot_id": shot_id,
                "local_path": str(out_path.resolve()),
                "hwnd": int(hwnd) if hwnd is not None else None,
                "width": int(img.width),
                "height": int(img.height),
                "dpi_scale": _query_window_dpi_scale(int(hwnd) if hwnd is not None else None),
                "image_sha256": sha256,
                "captured_at": datetime.now(timezone.utc).isoformat(),
                "cursor_shape": query_cursor_shape(),
                "capture_backend": capture_backend,
            }

        if tool_id == "desktop.observe_state":
            hwnd = int(arguments["hwnd"])
            verify_window_binding(
                self.driver,
                hwnd,
                expected_pid=arguments.get("expected_pid"),
                expected_process_name=arguments.get("expected_process_name"),
                binding_token=arguments.get("binding_token"),
            )
            backend = AutomationBackend(str(arguments.get("backend") or "auto"))
            state, controls = capture_window_state(self.driver, hwnd, backend=backend)
            return {
                "state": state.model_dump(mode="json"),
                "controls": [c.model_dump(mode="json") for c in controls],
            }

        if tool_id == "desktop.launch_app":
            return self._launch_app(LaunchAppInput.model_validate(arguments))

        if tool_id == "desktop.clipboard":
            return self._clipboard(ClipboardInput.model_validate(arguments))

        if tool_id == "desktop.window_manage":
            return self._window_manage(WindowManageInput.model_validate(arguments))

        if tool_id == "desktop.pointer_action":
            return self._pointer_action(PointerActionInput.model_validate(arguments))

        if tool_id == "desktop.hotkey_global":
            return self._hotkey_global(GlobalHotkeyInput.model_validate(arguments))

        raise ValueError("unregistered tool")

    def _clipboard(self, req: ClipboardInput) -> Dict[str, Any]:
        if sys.platform != "win32":
            raise ToolError("platform_unsupported", "desktop.clipboard requires Windows")
        import win32clipboard
        import win32con

        if req.action == "get":
            win32clipboard.OpenClipboard()
            try:
                if win32clipboard.IsClipboardFormatAvailable(win32con.CF_UNICODETEXT):
                    raw = str(win32clipboard.GetClipboardData(win32con.CF_UNICODETEXT) or "")
                else:
                    raw = ""
            finally:
                win32clipboard.CloseClipboard()
            truncated = len(raw) > req.max_chars
            text = redact_secrets(raw[: req.max_chars])
            return ClipboardOutput(action="get", text=text, length=len(raw), truncated=truncated).model_dump(mode="json")

        if req.text is None:
            raise ToolError("validation_error", "desktop.clipboard set requires 'text'")
        win32clipboard.OpenClipboard()
        try:
            win32clipboard.EmptyClipboard()
            win32clipboard.SetClipboardData(win32con.CF_UNICODETEXT, req.text)
        finally:
            win32clipboard.CloseClipboard()
        return ClipboardOutput(
            action="set",
            text=redact_secrets(req.text[:256]),
            length=len(req.text),
            truncated=False,
        ).model_dump(mode="json")

    def _window_manage(self, req: WindowManageInput) -> Dict[str, Any]:
        if sys.platform != "win32":
            raise ToolError("platform_unsupported", "desktop.window_manage requires Windows")
        import win32con
        import win32gui

        ident = verify_window_binding(
            self.driver,
            req.hwnd,
            expected_pid=req.expected_pid,
            expected_process_name=req.expected_process_name,
            binding_token=req.binding_token,
        )
        if req.action == "minimize":
            win32gui.ShowWindow(req.hwnd, win32con.SW_MINIMIZE)
        elif req.action == "maximize":
            win32gui.ShowWindow(req.hwnd, win32con.SW_MAXIMIZE)
        elif req.action == "restore":
            win32gui.ShowWindow(req.hwnd, win32con.SW_RESTORE)
        elif req.action == "close":
            win32gui.PostMessage(req.hwnd, win32con.WM_CLOSE, 0, 0)
            return WindowManageOutput(hwnd=req.hwnd, action="close", applied=True, window=None).model_dump(mode="json")
        elif req.action == "move_resize":
            nx = req.x if req.x is not None else ident.rect.left
            ny = req.y if req.y is not None else ident.rect.top
            nw = req.width if req.width is not None else ident.rect.width
            nh = req.height if req.height is not None else ident.rect.height
            win32gui.MoveWindow(req.hwnd, int(nx), int(ny), int(nw), int(nh), True)

        updated_ident = self.driver.get_window_identity(req.hwnd)
        return WindowManageOutput(
            hwnd=req.hwnd,
            action=req.action,
            applied=True,
            window=updated_ident,
        ).model_dump(mode="json")

    def _pointer_action(self, req: PointerActionInput) -> Dict[str, Any]:
        if sys.platform != "win32":
            raise ToolError("platform_unsupported", "desktop.pointer_action requires Windows")
        ident = self.focus_guard.assert_window_focused(
            req.hwnd,
            expected_pid=req.expected_pid,
            expected_process_name=req.expected_process_name,
            binding_token=req.binding_token,
            tool_id="desktop.pointer_action",
        )
        r = ident.rect
        if not (r.left <= req.x <= r.right and r.top <= req.y <= r.bottom):
            raise ToolError("out_of_window_bounds", f"Point ({req.x}, {req.y}) outside window rect")
        if req.action == "drag":
            if req.to_x is None or req.to_y is None:
                raise ToolError("validation_error", "desktop.pointer_action drag requires to_x and to_y")
            if not (r.left <= req.to_x <= r.right and r.top <= req.to_y <= r.bottom):
                raise ToolError("out_of_window_bounds", f"Target ({req.to_x}, {req.to_y}) outside window rect")

        point_target_dict: Optional[Dict[str, Any]] = None
        if isinstance(self.driver, Win32WindowDriver):
            occluded, pt_info = is_point_occluded_by_other_window(req.hwnd, ident.pid, int(req.x), int(req.y))
            point_target_dict = pt_info.model_dump(mode="json")
            if occluded and req.action != "move":
                raise ToolError(
                    "target_occluded",
                    f"Point ({req.x}, {req.y}) is occluded by another window '{pt_info.title or pt_info.process_name}'",
                    retryable=True,
                    details={"x": req.x, "y": req.y, "point_target": point_target_dict},
                )
        else:
            point_target_dict = probe_point_target(int(req.x), int(req.y)).model_dump(mode="json")

        if req.action == "right_click":
            send_mouse_click(int(req.x), int(req.y), button="right")
        elif req.action == "middle_click":
            send_mouse_click(int(req.x), int(req.y), button="middle")
        elif req.action == "double_click":
            send_mouse_click(int(req.x), int(req.y), button="left", double_click=True)
        elif req.action == "move":
            send_mouse_move(int(req.x), int(req.y))
        elif req.action == "drag":
            send_mouse_drag(int(req.x), int(req.y), int(req.to_x), int(req.to_y), button="left")
        return PointerActionOutput(
            hwnd=req.hwnd,
            action=req.action,
            performed=True,
            x=req.x,
            y=req.y,
            point_target=point_target_dict,
        ).model_dump(mode="json")

    def _hotkey_global(self, req: GlobalHotkeyInput) -> Dict[str, Any]:
        if self.autonomy_mode != "full_autonomy" and os.environ.get("SUNDAY_AUTONOMY_MODE", "").lower() != "full_autonomy":
            raise ToolError("permission_denied", "desktop.hotkey_global requires Full Autonomy mode")
        low = req.keys.lower().replace(" ", "")
        if "ctrl+alt+del" in low or "^%{delete}" in low:
            raise ToolError("permission_denied", "Blocked dangerous OS keystroke sequence: ctrl+alt+del")
        if sys.platform != "win32":
            raise ToolError("platform_unsupported", "desktop.hotkey_global requires Windows")
        send_keys_native(req.keys, is_shortcut=True)
        return GlobalHotkeyOutput(keys=req.keys, sent=True).model_dump(mode="json")

    @staticmethod
    def _resolve_launch_app_executable(app_name: str) -> tuple[str, str]:
        """Resolve friendly app names or explicit binary paths into `(executable, expected_process_name)`."""
        raw = (app_name or "").strip().strip("\"'")
        low = raw.lower()
        local_app = os.environ.get("LOCALAPPDATA", "")

        app_specs: dict[tuple[str, ...], tuple[tuple[str, ...], str, str]] = {
            ("chrome", "chrome.exe", "google chrome"): (
                (
                    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
                    os.path.join(local_app, r"Google\Chrome\Application\chrome.exe") if local_app else "",
                ),
                "chrome.exe",
                "chrome.exe",
            ),
            ("msedge", "msedge.exe", "edge", "microsoft edge"): (
                (
                    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
                    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
                ),
                "msedge.exe",
                "msedge.exe",
            ),
            ("notepad", "notepad.exe"): (
                (r"C:\Windows\System32\notepad.exe", r"C:\Windows\notepad.exe"),
                "notepad.exe",
                "notepad.exe",
            ),
            ("explorer", "explorer.exe", "file explorer"): (
                (r"C:\Windows\explorer.exe",),
                "explorer.exe",
                "explorer.exe",
            ),
            ("calc", "calc.exe", "calculator", "calculatorapp.exe"): (
                (r"C:\Windows\System32\calc.exe",),
                "calc.exe",
                "calculatorapp.exe",
            ),
            ("brave", "brave.exe", "brave browser"): (
                (
                    r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe",
                    r"C:\Program Files (x86)\BraveSoftware\Brave-Browser\Application\brave.exe",
                    os.path.join(local_app, r"BraveSoftware\Brave-Browser\Application\brave.exe") if local_app else "",
                ),
                "brave.exe",
                "brave.exe",
            ),
        }

        for aliases, (candidates, fallback_bin, proc_name) in app_specs.items():
            if low in aliases:
                for cand in candidates:
                    if cand and Path(cand).is_file():
                        return cand, proc_name
                found = shutil.which(fallback_bin)
                if found:
                    return found, proc_name
                raise ToolError("not_found", f"Desktop application '{app_name}' is not installed on this device")

        p = Path(raw)
        if p.is_file():
            return str(p), p.name
        found = shutil.which(raw)
        if found:
            return found, Path(found).name
        raise ToolError("not_found", f"Desktop application executable not found: '{app_name}'")

    def _poll_launched_window(
        self,
        *,
        proc_pid: int,
        proc_name: str,
        pre_hwnds: set[int],
        wait_seconds: float,
        expected_title_contains: Optional[str],
    ) -> Optional[WindowIdentity]:
        """Poll briefly for the newly launched visible window without blocking the worker."""
        proc_stem = Path(proc_name).stem.lower()
        # calc.exe on Windows 11 delegates to ApplicationFrameHost / CalculatorApp
        search_proc = "calc" if proc_stem == "calculatorapp" else proc_stem
        title_needle = (expected_title_contains or "").strip().lower()
        deadline = time.monotonic() + float(wait_seconds)

        while True:
            cur_wins = self.driver.list_windows(
                process_name=search_proc,
                include_invisible=False,
                limit=100,
            )
            filtered = [
                w for w in cur_wins
                if not title_needle or title_needle in (w.title or "").lower()
            ]
            pid_match = next((w for w in filtered if w.pid == proc_pid), None)
            if pid_match is not None:
                return pid_match
            new_match = next((w for w in filtered if w.hwnd not in pre_hwnds), None)
            if new_match is not None:
                return new_match
            if time.monotonic() >= deadline:
                if filtered and (title_needle or search_proc in {"chrome", "msedge", "explorer", "notepad"}):
                    return filtered[0]
                return None
            time.sleep(0.25)

    def _launch_app(self, inp: LaunchAppInput) -> Dict[str, Any]:
        """Launch a desktop GUI application detached and capture its initial window handle/state."""
        exe, proc_name = self._resolve_launch_app_executable(inp.app)

        if proc_name.lower() in {"chrome.exe", "msedge.exe", "brave.exe", "firefox.exe"}:
            from sunday.browser.network_guard import BrowserNetworkGuard
            from sunday.core.network_policy import network_policy

            if BrowserNetworkGuard.is_offline_locked():
                for arg in inp.args:
                    arg_str = str(arg).strip()
                    parsed = urlparse(arg_str)
                    if parsed.scheme.lower() in {"http", "https"} and not network_policy.is_loopback(arg_str):
                        raise ToolError(
                            "offline_lock_blocked",
                            f"OFFLINE LOCK prevents launching {proc_name} with external URL '{arg_str}'",
                        )

        resolved_cwd: Optional[str] = None
        if inp.cwd and str(inp.cwd).strip():
            try:
                guard = PathSafetyGuard(self.approved_roots)
                cwd_path = guard.resolve_and_validate(str(inp.cwd).strip(), must_exist=True)
            except PathSafetyError as exc:
                raise ToolError(exc.detail.code, exc.detail.message) from exc
            if not cwd_path.is_dir():
                raise ToolError("validation_error", f"desktop.launch_app cwd is not a directory: {cwd_path}")
            resolved_cwd = str(cwd_path)

        proc_stem = Path(proc_name).stem.lower()
        search_proc = "calc" if proc_stem == "calculatorapp" else proc_stem
        pre_hwnds = {
            w.hwnd
            for w in self.driver.list_windows(process_name=search_proc, include_invisible=False, limit=100)
        }

        creationflags = 0
        if sys.platform == "win32":
            creationflags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP

        launch_args = list(inp.args)
        if proc_name.lower() == "explorer.exe":
            launch_args = [
                os.path.normpath(a) if isinstance(a, str) and not a.startswith(("/", "-")) and (":" in a[:3] or "/" in a or "\\" in a) else a
                for a in launch_args
            ]

        try:
            proc = subprocess.Popen(
                [exe, *launch_args],
                cwd=resolved_cwd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                close_fds=True,
                creationflags=creationflags,
            )
        except OSError as exc:
            raise ToolError("execution_failed", f"Failed to launch '{inp.app}': {exc}") from exc

        matched_ident = self._poll_launched_window(
            proc_pid=int(proc.pid),
            proc_name=proc_name,
            pre_hwnds=pre_hwnds,
            wait_seconds=float(inp.wait_for_window_seconds),
            expected_title_contains=inp.expected_title_contains,
        )

        state_obj = None
        if matched_ident is not None:
            try:
                state_obj, _ = capture_window_state(self.driver, matched_ident.hwnd, max_controls=30, max_depth=3)
            except Exception:
                state_obj = None

        return LaunchAppOutput(
            launched=True,
            pid=int(matched_ident.pid if matched_ident is not None else proc.pid),
            process_name=(matched_ident.process_name if matched_ident is not None else proc_name),
            executable=exe,
            hwnd=matched_ident.hwnd if matched_ident is not None else None,
            window=matched_ident,
            binding_token=matched_ident.binding_token if matched_ident is not None else None,
            state=state_obj,
        ).model_dump(mode="json")
