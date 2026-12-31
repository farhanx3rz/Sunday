"""Process enumeration and elevation inspection for the Windows PC Device Worker."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import sys
from typing import List, Optional

import psutil

from sunday.desktop.contracts import ProcessInfo


def is_process_elevated(pid: int) -> Optional[bool]:
    """Query Windows token elevation status for a target PID without elevating."""
    if sys.platform != "win32" or pid <= 0:
        return None
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    TOKEN_QUERY = 0x0008
    TokenElevation = 20

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    advapi32.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    advapi32.OpenProcessToken.restype = wintypes.BOOL
    advapi32.GetTokenInformation.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    advapi32.GetTokenInformation.restype = wintypes.BOOL
    h_proc = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not h_proc:
        return None
    h_tok = wintypes.HANDLE()
    try:
        if not advapi32.OpenProcessToken(h_proc, TOKEN_QUERY, ctypes.byref(h_tok)):
            return None
        elevation = wintypes.DWORD()
        ret_len = wintypes.DWORD()
        ok = advapi32.GetTokenInformation(
            h_tok,
            TokenElevation,
            ctypes.byref(elevation),
            ctypes.sizeof(elevation),
            ctypes.byref(ret_len),
        )
        if not ok:
            return None
        return bool(elevation.value != 0)
    except Exception:
        return None
    finally:
        if h_tok:
            kernel32.CloseHandle(h_tok)
        kernel32.CloseHandle(h_proc)


def get_process_metadata(pid: int) -> tuple[str, str, Optional[bool]]:
    """Return `(process_name, exe_path, is_elevated)` for a PID."""
    name = ""
    exe = ""
    try:
        proc = psutil.Process(int(pid))
        name = proc.name() or ""
        try:
            exe = proc.exe() or ""
        except (psutil.AccessDenied, psutil.NoSuchProcess):
            exe = ""
    except (psutil.NoSuchProcess, psutil.AccessDenied, ValueError):
        pass
    return name, exe, is_process_elevated(pid)


def list_processes(*, name_filter: Optional[str] = None, limit: int = 100) -> List[ProcessInfo]:
    """List running processes safely (read-only)."""
    needle = (name_filter or "").strip().lower()
    items: List[ProcessInfo] = []
    for proc in psutil.process_iter(["pid", "name", "exe", "username", "memory_info"]):
        try:
            info = proc.info
            pname = str(info.get("name") or "")
            if needle and needle not in pname.lower():
                continue
            mem = info.get("memory_info")
            rss_mb = round((mem.rss / (1024 * 1024)), 2) if mem else 0.0
            items.append(
                ProcessInfo(
                    pid=int(info["pid"]),
                    name=pname,
                    exe_path=str(info.get("exe") or ""),
                    username=str(info.get("username") or ""),
                    is_elevated=None,
                    memory_mb=rss_mb,
                )
            )
            if len(items) >= limit:
                break
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue
    return items
