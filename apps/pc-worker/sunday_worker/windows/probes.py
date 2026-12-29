"""Low-latency Win32 / UIA probes for secure desktop, cursor shape, focused text input, and point targets."""

from __future__ import annotations

import ctypes
from pathlib import Path
import sys
from typing import Dict, Optional, Tuple

from sunday.desktop.contracts import PointTargetInfo, TextFocusInfo, WindowRect

if sys.platform == "win32":
    from ctypes import wintypes

    _USER32 = ctypes.WinDLL("user32", use_last_error=True)
    _KERNEL32 = ctypes.WinDLL("kernel32", use_last_error=True)

    _DESKTOP_READOBJECTS = 0x0001
    _UOI_NAME = 2
    _SM_MOUSEPRESENT = 19
    _CURSOR_SHOWING = 0x00000001
    _GA_ROOT = 2
    _GW_OWNER = 4
    _GWL_STYLE = -16
    _ES_PASSWORD = 0x0020
    _ES_READONLY = 0x0800
    _ERROR_ACCESS_DENIED = 5

    class _POINT(ctypes.Structure):
        _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]

    class _CURSORINFO(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("flags", wintypes.DWORD),
            ("hCursor", wintypes.HANDLE),
            ("ptScreenPos", _POINT),
        ]

    class _GUITHREADINFO(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("flags", wintypes.DWORD),
            ("hwndActive", wintypes.HWND),
            ("hwndFocus", wintypes.HWND),
            ("hwndCapture", wintypes.HWND),
            ("hwndMenuOwner", wintypes.HWND),
            ("hwndMoveSize", wintypes.HWND),
            ("hwndCaret", wintypes.HWND),
            ("rcCaret", wintypes.RECT),
        ]

    _USER32.OpenInputDesktop.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _USER32.OpenInputDesktop.restype = wintypes.HANDLE
    _USER32.CloseDesktop.argtypes = [wintypes.HANDLE]
    _USER32.CloseDesktop.restype = wintypes.BOOL
    _USER32.GetUserObjectInformationW.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    _USER32.GetUserObjectInformationW.restype = wintypes.BOOL
    _USER32.GetCursorInfo.argtypes = [ctypes.POINTER(_CURSORINFO)]
    _USER32.GetCursorInfo.restype = wintypes.BOOL
    _USER32.LoadCursorW.argtypes = [wintypes.HINSTANCE, ctypes.c_void_p]
    _USER32.LoadCursorW.restype = wintypes.HANDLE
    _USER32.GetSystemMetrics.argtypes = [ctypes.c_int]
    _USER32.GetSystemMetrics.restype = ctypes.c_int
    _USER32.WindowFromPoint.argtypes = [_POINT]
    _USER32.WindowFromPoint.restype = wintypes.HWND
    _USER32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
    _USER32.GetAncestor.restype = wintypes.HWND
    _USER32.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
    _USER32.GetWindow.restype = wintypes.HWND
    _USER32.GetGUIThreadInfo.argtypes = [wintypes.DWORD, ctypes.POINTER(_GUITHREADINFO)]
    _USER32.GetGUIThreadInfo.restype = wintypes.BOOL

    _STANDARD_CURSOR_IDS: Tuple[Tuple[int, str], ...] = (
        (32513, "text"),        # IDC_IBEAM
        (32649, "pointer"),     # IDC_HAND
        (32644, "ew-resize"),   # IDC_SIZEWE
        (32645, "ns-resize"),   # IDC_SIZENS
        (32642, "nwse-resize"), # IDC_SIZENWSE
        (32643, "nesw-resize"), # IDC_SIZENESW
        (32646, "move"),        # IDC_SIZEALL
        (32514, "wait"),        # IDC_WAIT
        (32650, "progress"),    # IDC_APPSTARTING
        (32515, "crosshair"),   # IDC_CROSS
        (32648, "not-allowed"), # IDC_NO
        (32512, "default"),     # IDC_ARROW
    )
    _CURSOR_MAP_CACHE: Optional[Dict[int, str]] = None
else:
    _CURSOR_MAP_CACHE = None


def _get_cursor_handle_map() -> Dict[int, str]:
    global _CURSOR_MAP_CACHE
    if _CURSOR_MAP_CACHE is not None:
        return _CURSOR_MAP_CACHE
    mapping: Dict[int, str] = {}
    if sys.platform == "win32":
        for cid, label in _STANDARD_CURSOR_IDS:
            h = _USER32.LoadCursorW(None, ctypes.c_void_p(cid))
            if h:
                mapping[int(h)] = label
    _CURSOR_MAP_CACHE = mapping
    return mapping


def map_cursor_handle_to_shape(
    h_cursor: int,
    *,
    flags: int = 1,
    mouse_present: bool = True,
    handle_map: Optional[Dict[int, str]] = None,
) -> str:
    """Map a Win32 HCURSOR + CURSORINFO flags to a normalized CSS-like cursor shape."""
    if mouse_present and (flags & 0x00000001) == 0:
        return "none"
    if not h_cursor:
        return "default"
    table = handle_map if handle_map is not None else _get_cursor_handle_map()
    return table.get(int(h_cursor), "default")


def query_cursor_shape() -> str:
    """Return current system cursor shape ('default', 'text', 'pointer', 'wait', 'progress', etc.)."""
    if sys.platform != "win32":
        return "default"
    try:
        ci = _CURSORINFO()
        ci.cbSize = ctypes.sizeof(_CURSORINFO)
        if not _USER32.GetCursorInfo(ctypes.byref(ci)):
            return "default"
        mouse_present = bool(_USER32.GetSystemMetrics(_SM_MOUSEPRESENT))
        return map_cursor_handle_to_shape(
            int(ci.hCursor or 0),
            flags=int(ci.flags),
            mouse_present=mouse_present,
        )
    except Exception:
        return "default"


def is_secure_desktop_active() -> Tuple[bool, str]:
    """Detect Windows UAC / Lock Screen secure desktop (Winlogon / Disconnect)."""
    if sys.platform != "win32":
        return False, ""
    try:
        ctypes.set_last_error(0)
        h_desk = _USER32.OpenInputDesktop(0, False, _DESKTOP_READOBJECTS)
        if not h_desk:
            err = ctypes.get_last_error()
            if err == _ERROR_ACCESS_DENIED:
                return True, "secure_desktop_access_denied"
            return False, ""
        try:
            buf = ctypes.create_unicode_buffer(256)
            needed = wintypes.DWORD(0)
            ok = _USER32.GetUserObjectInformationW(
                h_desk,
                _UOI_NAME,
                buf,
                ctypes.sizeof(buf),
                ctypes.byref(needed),
            )
            name = str(buf.value or "").strip() if ok else ""
            if name.lower() in {"winlogon", "disconnect"}:
                return True, name
            return False, name or "Default"
        finally:
            _USER32.CloseDesktop(h_desk)
    except Exception:
        return False, ""


def probe_text_focus(*, timeout_ms: int = 80) -> TextFocusInfo:
    """Probe the currently focused control (writable/read-only/password) with bounded timeout."""
    if sys.platform != "win32":
        return TextFocusInfo(available=False, source="unsupported")

    try:
        from sunday import native_bridge

        native_res = native_bridge.probe_text_focus(timeout_ms=timeout_ms)
        if isinstance(native_res, dict) and native_res.get("ok") is True:
            raw_rect = native_res.get("rect")
            rect_obj = (
                WindowRect(
                    left=int(raw_rect[0]),
                    top=int(raw_rect[1]),
                    right=int(raw_rect[2]),
                    bottom=int(raw_rect[3]),
                )
                if isinstance(raw_rect, (list, tuple)) and len(raw_rect) == 4
                else None
            )
            return TextFocusInfo(
                available=bool(native_res.get("available", False)),
                is_editable_text=bool(native_res.get("is_editable_text", False)),
                is_writable=bool(native_res.get("is_writable", False)),
                is_password=bool(native_res.get("is_password", False)),
                control_type=str(native_res.get("control_type") or ""),
                automation_id=str(native_res.get("automation_id") or ""),
                name=str(native_res.get("name") or ""),
                rect=rect_obj,
                source="native_uia8",
            )
    except Exception:
        pass

    # Pure-Win32 fallback when sunday_native.dll is unavailable or disabled
    try:
        import win32gui

        gti = _GUITHREADINFO()
        gti.cbSize = ctypes.sizeof(_GUITHREADINFO)
        if not _USER32.GetGUIThreadInfo(0, ctypes.byref(gti)) or not gti.hwndFocus:
            return TextFocusInfo(available=False, source="win32_fallback")

        focus_hwnd = int(gti.hwndFocus)
        cls_name = str(win32gui.GetClassName(focus_hwnd) or "")
        style = int(win32gui.GetWindowLong(focus_hwnd, _GWL_STYLE))
        is_pw = bool(style & _ES_PASSWORD)
        is_ro = bool(style & _ES_READONLY)
        low_cls = cls_name.lower()
        is_text_cls = any(tok in low_cls for tok in ("edit", "richedit", "combobox", "scintilla"))
        is_writable = is_text_cls and not is_ro
        is_editable = is_pw or is_writable
        l, t, r, b = win32gui.GetWindowRect(focus_hwnd)
        rect_obj = WindowRect(left=int(l), top=int(t), right=int(r), bottom=int(b)) if (r > l and b > t) else None
        ctrl_id = 0
        try:
            ctrl_id = int(win32gui.GetDlgCtrlID(focus_hwnd))
        except Exception:
            pass
        name = "" if is_pw else str(win32gui.GetWindowText(focus_hwnd) or "")[:160]
        return TextFocusInfo(
            available=True,
            is_editable_text=is_editable,
            is_writable=is_writable,
            is_password=is_pw,
            control_type="Edit" if "edit" in low_cls else ("ComboBox" if "combo" in low_cls else cls_name[:64]),
            automation_id=str(ctrl_id) if ctrl_id > 0 else "",
            name=name,
            rect=rect_obj,
            source="win32_fallback",
        )
    except Exception:
        return TextFocusInfo(available=False, source="win32_fallback")


def _query_explorer_folder_path(root_hwnd: int) -> Optional[str]:
    try:
        import win32com.client

        shell = win32com.client.Dispatch("Shell.Application")
        for win in shell.Windows():
            try:
                if int(getattr(win, "HWND", 0) or 0) == int(root_hwnd):
                    url = str(getattr(win, "LocationURL", "") or "")
                    if url.lower().startswith("file:///"):
                        from urllib.parse import unquote

                        return str(Path(unquote(url[8:].lstrip("/"))))
                    loc = str(getattr(win, "LocationName", "") or "")
                    if loc:
                        return loc
            except Exception:
                continue
    except Exception:
        pass
    return None


def probe_point_target(x: int, y: int) -> PointTargetInfo:
    """Inspect what window/surface sits at virtual-screen coordinate (x, y)."""
    if sys.platform != "win32":
        return PointTargetInfo(kind="none")
    try:
        import win32gui
        import win32process
        from .processes import get_process_metadata

        pt = _POINT(int(x), int(y))
        hit = int(_USER32.WindowFromPoint(pt) or 0)
        if not hit:
            return PointTargetInfo(kind="none")
        root = int(_USER32.GetAncestor(hit, _GA_ROOT) or hit)
        hit_cls = str(win32gui.GetClassName(hit) or "")
        root_cls = str(win32gui.GetClassName(root) or "")
        title = str(win32gui.GetWindowText(root) or "")
        _tid, pid = win32process.GetWindowThreadProcessId(root)
        proc_name, _proc_path, _elev = get_process_metadata(int(pid))

        if root_cls in {"Progman", "WorkerW"} or hit_cls in {"SHELLDLL_DefView", "SysListView32"} and root_cls in {"Progman", "WorkerW"}:
            return PointTargetInfo(
                kind="desktop",
                hit_hwnd=hit,
                root_hwnd=root,
                pid=int(pid),
                process_name=proc_name,
                class_name=root_cls,
                title=title or "Desktop",
            )

        if root_cls in {"CabinetWClass", "ExploreWClass"}:
            folder = _query_explorer_folder_path(root)
            return PointTargetInfo(
                kind="explorer_folder",
                hit_hwnd=hit,
                root_hwnd=root,
                pid=int(pid),
                process_name=proc_name,
                class_name=root_cls,
                title=title,
                folder_path=folder,
            )

        return PointTargetInfo(
            kind="app",
            hit_hwnd=hit,
            root_hwnd=root,
            pid=int(pid),
            process_name=proc_name,
            class_name=root_cls,
            title=title[:160],
        )
    except Exception:
        return PointTargetInfo(kind="none")


def is_point_occluded_by_other_window(
    target_hwnd: int,
    target_pid: int,
    x: int,
    y: int,
) -> Tuple[bool, PointTargetInfo]:
    """Return (True, info) when a foreign unowned window covers (x, y) above target_hwnd."""
    info = probe_point_target(x, y)
    if sys.platform != "win32" or info.root_hwnd == 0:
        return False, info
    if info.root_hwnd == int(target_hwnd):
        return False, info
    if target_pid and info.pid == int(target_pid):
        return False, info
    try:
        owner = int(_USER32.GetWindow(info.root_hwnd, _GW_OWNER) or 0)
        if owner == int(target_hwnd):
            return False, info
    except Exception:
        pass
    return True, info
