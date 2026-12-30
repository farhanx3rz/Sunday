"""Win32 window enumeration, identity inspection, and target binding verification."""

from __future__ import annotations

import hashlib
import sys
from typing import List, Optional

from sunday.desktop.contracts import WindowIdentity, WindowRect
from sunday.tools.contracts import ToolError

from .application_profiles import resolve_application_profile
from .processes import get_process_metadata


def compute_binding_token(hwnd: int, pid: int, process_name: str, class_name: str) -> str:
    raw = f"{int(hwnd)}:{int(pid)}:{(process_name or '').lower()}:{(class_name or '')}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


class Win32WindowDriver:
    """Direct Win32 window enumeration and inspection using pywin32."""

    def get_foreground_hwnd(self) -> int:
        if sys.platform != "win32":
            return 0
        import win32gui

        return int(win32gui.GetForegroundWindow() or 0)

    def get_window_identity(self, hwnd: int) -> WindowIdentity:
        if sys.platform != "win32":
            raise ToolError("platform_unsupported", "Windows UIA/Win32 requires win32")
        import win32gui
        import win32process

        hwnd_int = int(hwnd)
        try:
            if not win32gui.IsWindow(hwnd_int):
                raise ToolError("window_not_found", f"Window handle {hwnd_int} no longer exists")
            title = str(win32gui.GetWindowText(hwnd_int) or "")
            class_name = str(win32gui.GetClassName(hwnd_int) or "")
            _tid, pid = win32process.GetWindowThreadProcessId(hwnd_int)
            proc_name, proc_path, elevated = get_process_metadata(int(pid))
            l, t, r, b = win32gui.GetWindowRect(hwnd_int)
            fg = int(win32gui.GetForegroundWindow() or 0)
            is_visible = bool(win32gui.IsWindowVisible(hwnd_int))
            is_enabled = bool(win32gui.IsWindowEnabled(hwnd_int))
        except ToolError:
            raise
        except Exception as exc:
            raise ToolError(
                "window_not_found",
                f"Window handle {hwnd_int} is unavailable: {exc}",
                retryable=True,
            ) from exc
        profile = resolve_application_profile(proc_name)
        return WindowIdentity(
            hwnd=hwnd_int,
            title=title,
            class_name=class_name,
            pid=int(pid),
            process_name=proc_name,
            process_path=proc_path,
            is_visible=is_visible,
            is_enabled=is_enabled,
            is_foreground=(fg == hwnd_int),
            is_elevated=True if elevated is None else bool(elevated),
            rect=WindowRect(left=int(l), top=int(t), right=int(r), bottom=int(b)),
            backend=profile.preferred_backend,
            binding_token=compute_binding_token(hwnd_int, int(pid), proc_name, class_name),
        )

    def list_windows(
        self,
        *,
        title_contains: Optional[str] = None,
        process_name: Optional[str] = None,
        include_invisible: bool = False,
        limit: int = 100,
    ) -> List[WindowIdentity]:
        if sys.platform != "win32":
            return []
        import win32con
        import win32gui

        title_needle = (title_contains or "").strip().lower()
        proc_needle = (process_name or "").strip().lower()
        found: List[WindowIdentity] = []
        seen: set[int] = set()

        def _inspect_hwnd(hwnd: int) -> None:
            if len(found) >= limit or hwnd in seen:
                return
            seen.add(hwnd)
            try:
                if not include_invisible and not win32gui.IsWindowVisible(hwnd):
                    return
                text = win32gui.GetWindowText(hwnd) or ""
                if not include_invisible and not text.strip():
                    return
                if title_needle and title_needle not in text.lower():
                    return
                ident = self.get_window_identity(hwnd)
                if proc_needle and proc_needle not in ident.process_name.lower():
                    return
                found.append(ident)
            except Exception:
                return

        def _enum_cb(hwnd: int, _extra: object) -> bool:
            _inspect_hwnd(int(hwnd))
            # Always return True: returning False causes pywin32 EnumWindows to raise pywintypes.error(0).
            return True

        try:
            win32gui.EnumWindows(_enum_cb, None)
        except Exception:
            # Fallback to direct desktop child-chain walk if EnumWindows raises a transient Win32 error.
            try:
                cur = win32gui.GetWindow(win32gui.GetDesktopWindow(), win32con.GW_CHILD)
                visited = 0
                while cur and visited < 5000 and len(found) < limit:
                    visited += 1
                    _inspect_hwnd(int(cur))
                    cur = win32gui.GetWindow(cur, win32con.GW_HWNDNEXT)
            except Exception:
                pass
        return found


def verify_window_binding(
    driver: Win32WindowDriver,
    hwnd: int,
    *,
    expected_pid: Optional[int] = None,
    expected_process_name: Optional[str] = None,
    expected_title_contains: Optional[str] = None,
    binding_token: Optional[str] = None,
) -> WindowIdentity:
    """Confirm target HWND still exists and matches expected PID, process, title, and binding token."""
    ident = driver.get_window_identity(hwnd)
    if expected_pid is not None and ident.pid != int(expected_pid):
        raise ToolError(
            "target_window_mismatch",
            f"Window {hwnd} PID changed (expected {expected_pid}, observed {ident.pid})",
            details={"hwnd": hwnd, "expected_pid": expected_pid, "observed_pid": ident.pid},
        )
    if expected_process_name and expected_process_name.strip().lower() != ident.process_name.strip().lower():
        raise ToolError(
            "target_window_mismatch",
            f"Window {hwnd} process mismatch (expected '{expected_process_name}', observed '{ident.process_name}')",
        )
    if expected_title_contains and expected_title_contains.lower() not in ident.title.lower():
        raise ToolError(
            "target_window_mismatch",
            f"Window {hwnd} title '{ident.title}' no longer contains '{expected_title_contains}'",
        )
    if binding_token and ident.binding_token != binding_token:
        raise ToolError(
            "target_window_mismatch",
            f"Window {hwnd} binding_token mismatch; target window may have been replaced",
        )
    return ident


def resolve_target_window(
    driver: Win32WindowDriver,
    *,
    hwnd: Optional[int] = None,
    title_contains: Optional[str] = None,
    process_name: Optional[str] = None,
) -> WindowIdentity:
    """Resolve a single unambiguous window by HWND or title/process filter."""
    if hwnd is not None:
        return driver.get_window_identity(hwnd)
    matches = driver.list_windows(
        title_contains=title_contains,
        process_name=process_name,
        include_invisible=False,
        limit=10,
    )
    if not matches:
        raise ToolError(
            "window_not_found",
            f"No matching visible window found (title={title_contains!r}, process={process_name!r})",
        )
    return matches[0]
