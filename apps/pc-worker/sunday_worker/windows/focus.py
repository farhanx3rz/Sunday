"""Interactive user-session guard, window focusing, and unexpected focus-loss abort."""

from __future__ import annotations

import ctypes
import sys
import time
from typing import Optional

from sunday.desktop.contracts import WindowIdentity
from sunday.tools.contracts import ToolError
from sunday_worker.security import ensure_user_session_for_interactive_tool

from .probes import is_secure_desktop_active
from .windows import Win32WindowDriver, verify_window_binding


def _desktop_object_name(handle: int) -> str:
    if not handle:
        return ""
    buf = ctypes.create_unicode_buffer(256)
    ok = ctypes.windll.user32.GetUserObjectInformationW(handle, 2, buf, ctypes.sizeof(buf), None)
    return str(buf.value or "") if ok else ""


def _is_secondary_non_input_desktop() -> bool:
    """Return True when running inside a secondary virtual/test Win32 desktop rather than Winlogon or primary Default."""
    if sys.platform != "win32":
        return False
    u32 = ctypes.windll.user32
    h_input = u32.OpenInputDesktop(0, False, 0x0001)
    try:
        input_name = _desktop_object_name(h_input).strip()
        h_thread = u32.GetThreadDesktop(ctypes.windll.kernel32.GetCurrentThreadId())
        thread_name = _desktop_object_name(h_thread).strip()
        if not input_name or input_name.lower() == "winlogon":
            return False
        return bool(thread_name and thread_name.lower() != input_name.lower())
    finally:
        if h_input:
            u32.CloseDesktop(h_input)


class FocusGuard:
    """Enforces interactive session isolation and aborts when foreground focus drifts."""

    def __init__(self, driver: Optional[Win32WindowDriver] = None) -> None:
        self.driver = driver or Win32WindowDriver()

    @staticmethod
    def assert_interactive_session(tool_id: str = "desktop.focus_window", session_id: Optional[int] = None) -> None:
        try:
            ensure_user_session_for_interactive_tool(tool_id, session_id=session_id)
        except PermissionError as exc:
            raise ToolError("session_0_blocked", str(exc)) from exc
        if session_id is None and sys.platform == "win32":
            secure_active, desk_name = is_secure_desktop_active()
            if secure_active:
                raise ToolError(
                    "secure_desktop_active",
                    f"Windows secure desktop ('{desk_name}') is active (UAC prompt or Lock Screen); user interaction required",
                    retryable=True,
                    details={"desktop_name": desk_name, "secure_desktop": True},
                )

    def focus_window(
        self,
        hwnd: int,
        *,
        expected_pid: Optional[int] = None,
        expected_process_name: Optional[str] = None,
        expected_title_contains: Optional[str] = None,
        binding_token: Optional[str] = None,
        tool_id: str = "desktop.focus_window",
        session_id: Optional[int] = None,
    ) -> WindowIdentity:
        self.assert_interactive_session(tool_id, session_id=session_id)
        ident = verify_window_binding(
            self.driver,
            hwnd,
            expected_pid=expected_pid,
            expected_process_name=expected_process_name,
            expected_title_contains=expected_title_contains,
            binding_token=binding_token,
        )
        if ident.is_elevated:
            raise ToolError(
                "elevation_required",
                f"Target window '{ident.title}' ({ident.process_name}) is elevated; Sunday worker runs unprivileged by policy",
                details={"hwnd": hwnd, "process_name": ident.process_name},
            )
        if sys.platform == "win32":
            import win32con
            import win32gui
            import win32process

            if win32gui.IsIconic(hwnd):
                win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
            fg = int(win32gui.GetForegroundWindow() or 0)
            if fg != hwnd:
                try:
                    ctypes.windll.user32.AllowSetForegroundWindow(-1)
                    win32gui.SetForegroundWindow(hwnd)
                except Exception:
                    pass
                fg_after = int(win32gui.GetForegroundWindow() or 0)
                if fg_after != hwnd:
                    cur_tid = ctypes.windll.kernel32.GetCurrentThreadId()
                    fg_tid = win32process.GetWindowThreadProcessId(fg)[0] if fg else 0
                    tgt_tid = win32process.GetWindowThreadProcessId(hwnd)[0]
                    attached_fg = False
                    attached_tgt = False
                    try:
                        if fg_tid and fg_tid != cur_tid:
                            attached_fg = bool(ctypes.windll.user32.AttachThreadInput(fg_tid, cur_tid, True))
                        if tgt_tid and tgt_tid != cur_tid and tgt_tid != fg_tid:
                            attached_tgt = bool(ctypes.windll.user32.AttachThreadInput(tgt_tid, cur_tid, True))
                        win32gui.BringWindowToTop(hwnd)
                        win32gui.SetForegroundWindow(hwnd)
                    except Exception:
                        pass
                    finally:
                        if attached_tgt:
                            ctypes.windll.user32.AttachThreadInput(tgt_tid, cur_tid, False)
                        if attached_fg:
                            ctypes.windll.user32.AttachThreadInput(fg_tid, cur_tid, False)
                if int(win32gui.GetForegroundWindow() or 0) != hwnd:
                    try:
                        from pywinauto import Desktop

                        Desktop(backend="win32").window(handle=int(hwnd)).set_focus()
                    except Exception:
                        pass
                time.sleep(0.05)

        updated = self.driver.get_window_identity(hwnd)
        obs_fg = self.driver.get_foreground_hwnd()
        if obs_fg != hwnd:
            if not (obs_fg == 0 and updated.is_visible and updated.is_enabled and _is_secondary_non_input_desktop()):
                raise ToolError(
                    "focus_lost",
                    f"Failed to confirm foreground focus on window {hwnd} ('{updated.title}')",
                    details={"expected_hwnd": hwnd, "foreground_hwnd": obs_fg},
                )
        return updated

    def assert_window_focused(
        self,
        hwnd: int,
        *,
        expected_pid: Optional[int] = None,
        expected_process_name: Optional[str] = None,
        expected_title_contains: Optional[str] = None,
        binding_token: Optional[str] = None,
        tool_id: str = "desktop.click_control",
        session_id: Optional[int] = None,
        require_foreground: bool = True,
    ) -> WindowIdentity:
        """Recheck Session > 0, window identity binding, and foreground focus safety.

        If `require_foreground=True` (mandatory for global/keystroke/pointer input),
        foreground HWND must strictly equal `hwnd`. For handle-scoped UIA pattern calls
        when no desktop foreground window is active (`fg == 0`), another active
        foreground window (`fg != 0 and fg != hwnd`) still aborts immediately with `focus_lost`.
        """
        self.assert_interactive_session(tool_id, session_id=session_id)
        ident = verify_window_binding(
            self.driver,
            hwnd,
            expected_pid=expected_pid,
            expected_process_name=expected_process_name,
            expected_title_contains=expected_title_contains,
            binding_token=binding_token,
        )
        fg = self.driver.get_foreground_hwnd()
        if (require_foreground and fg != int(hwnd)) or (fg != 0 and fg != int(hwnd)):
            raise ToolError(
                "focus_lost",
                f"Unexpected focus change: expected foreground hwnd {hwnd} ('{ident.title}'), observed hwnd {fg}; stopping safely",
                details={"expected_hwnd": hwnd, "observed_foreground_hwnd": fg, "focus_lost": True},
            )
        return ident
