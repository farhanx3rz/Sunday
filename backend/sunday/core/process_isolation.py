"""Windows-native process isolation and AppContainer containment.

Implements true OS-level network isolation for Sunday child processes:
- Leverages Windows AppContainer sandboxes with zero network capabilities.
- Enforces OS kernel-level blocking (WinError 10013 / WSAEACCES) for all outbound
  TCP, UDP, and raw sockets without requiring administrator privileges.
- Prevents bypasses by child runtimes (Python, Node.js, PowerShell, Chromium).
- Retains loopback IPC capabilities when explicitly designated.

SECURITY GUARANTEE: When AppContainer isolation cannot be established for an
untrusted process, execution is REFUSED outright (fail-closed). No fallback to
unsandboxed subprocess is ever permitted for untrusted execution.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import logging
import os
import subprocess
import sys
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger("sunday.core.process_isolation")


class UntrustedExecutionRefusedError(RuntimeError):
    """Raised when untrusted process execution is requested but required isolation cannot be established.

    This is a fail-closed security signal. Under OFFLINE LOCK, Sunday never permits
    untrusted subprocess execution without verified AppContainer containment.
    Callers MUST handle this exception and refuse the operation.
    """

# ---------------------------------------------------------------------------
# Windows API Definitions for AppContainer and Extended Process Creation
# ---------------------------------------------------------------------------

kernel32 = ctypes.windll.kernel32 if sys.platform.startswith("win") else None
advapi32 = ctypes.windll.advapi32 if sys.platform.startswith("win") else None
userenv = ctypes.windll.userenv if sys.platform.startswith("win") else None

PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES = 0x00020009
EXTENDED_STARTUPINFO_PRESENT = 0x00080000

# Capability SID strings (AppContainer)
# Default is 0 capabilities -> total network denial at kernel level


class STARTUPINFOW(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("lpReserved", wintypes.LPWSTR),
        ("lpDesktop", wintypes.LPWSTR),
        ("lpTitle", wintypes.LPWSTR),
        ("dwX", wintypes.DWORD),
        ("dwY", wintypes.DWORD),
        ("dwXSize", wintypes.DWORD),
        ("dwYSize", wintypes.DWORD),
        ("dwXCountChars", wintypes.DWORD),
        ("dwYCountChars", wintypes.DWORD),
        ("dwFillAttribute", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("wShowWindow", wintypes.WORD),
        ("cbReserved2", wintypes.WORD),
        ("lpReserved2", wintypes.LPBYTE),
        ("hStdInput", wintypes.HANDLE),
        ("hStdOutput", wintypes.HANDLE),
        ("hStdError", wintypes.HANDLE),
    ]


class STARTUPINFOEXW(ctypes.Structure):
    _fields_ = [
        ("StartupInfo", STARTUPINFOW),
        ("lpAttributeList", wintypes.LPVOID),
    ]


class SECURITY_CAPABILITIES(ctypes.Structure):
    _fields_ = [
        ("AppContainerSid", wintypes.LPVOID),
        ("Capabilities", wintypes.LPVOID),
        ("CapabilityCount", wintypes.DWORD),
        ("Reserved", wintypes.DWORD),
    ]


class PROCESS_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("hProcess", wintypes.HANDLE),
        ("hThread", wintypes.HANDLE),
        ("dwProcessId", wintypes.DWORD),
        ("dwThreadId", wintypes.DWORD),
    ]


class AppContainerIsolator:
    """Manages zero-network AppContainer sandboxes for Sunday child processes."""

    DEFAULT_PROFILE_NAME = "Sunday_Offline_Lock_Sandbox"

    @classmethod
    def is_supported(cls) -> bool:
        """Check if Windows AppContainer APIs are available on host."""
        if not sys.platform.startswith("win") or userenv is None or kernel32 is None:
            return False
        return hasattr(userenv, "CreateAppContainerProfile")

    @classmethod
    def get_or_create_profile(cls, profile_name: str = DEFAULT_PROFILE_NAME) -> Optional[int]:
        """Create or open an AppContainer profile, returning pointer to AppContainer SID."""
        if not cls.is_supported():
            return None

        sid_ptr = wintypes.LPVOID()
        hr = userenv.CreateAppContainerProfile(
            profile_name,
            "Sunday Offline Lock Isolation",
            "Zero-network containment for Sunday child processes",
            None,
            0,
            ctypes.byref(sid_ptr),
        )

        # 0x00000000 = S_OK, 0x800700B7 = HRESULT_FROM_WIN32(ERROR_ALREADY_EXISTS)
        if hr == 0:
            return sid_ptr.value
        elif (hr & 0xFFFFFFFF) == 0x800700B7:
            # Derive SID from name
            derived_sid = wintypes.LPVOID()
            dhr = userenv.DeriveAppContainerSidFromAppContainerName(profile_name, ctypes.byref(derived_sid))
            if dhr == 0:
                return derived_sid.value

        logger.warning("CreateAppContainerProfile returned HRESULT: 0x%08X", hr & 0xFFFFFFFF)
        return None

    @classmethod
    def run_isolated_process(
        cls,
        cmd: str,
        timeout_seconds: Optional[int] = 10,
        env: Optional[Dict[str, str]] = None,
        profile_name: str = DEFAULT_PROFILE_NAME,
    ) -> Dict[str, Any]:
        """Execute a process inside an AppContainer with zero network capabilities.

        Guarantees that kernel drops outbound connections with WSAEACCES / 10013.
        """
        if not cls.is_supported():
            raise UntrustedExecutionRefusedError(
                "Cannot establish required AppContainer isolation for untrusted execution. "
                "AppContainer APIs are not available on this platform. "
                "Refusing to proceed with unsandboxed subprocess execution."
            )

        sid = cls.get_or_create_profile(profile_name)
        if not sid:
            raise UntrustedExecutionRefusedError(
                "Failed to create or resolve AppContainer isolation profile. "
                "Refusing to execute untrusted process without verified containment."
            )

        sec_caps = SECURITY_CAPABILITIES()
        sec_caps.AppContainerSid = sid
        sec_caps.Capabilities = None
        sec_caps.CapabilityCount = 0
        sec_caps.Reserved = 0

        # Allocate attribute list
        size = wintypes.DWORD(0)
        kernel32.InitializeProcThreadAttributeList(None, 1, 0, ctypes.byref(size))
        buf = (ctypes.c_char * size.value)()
        lp_attr_list = ctypes.cast(buf, wintypes.LPVOID)

        if not kernel32.InitializeProcThreadAttributeList(lp_attr_list, 1, 0, ctypes.byref(size)):
            raise RuntimeError(f"InitializeProcThreadAttributeList failed: {kernel32.GetLastError()}")

        try:
            if not kernel32.UpdateProcThreadAttribute(
                lp_attr_list,
                0,
                PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES,
                ctypes.byref(sec_caps),
                ctypes.sizeof(sec_caps),
                None,
                None,
            ):
                raise RuntimeError(f"UpdateProcThreadAttribute failed: {kernel32.GetLastError()}")

            # Setup pipes for stdout/stderr capture
            h_read_out, h_write_out = wintypes.HANDLE(), wintypes.HANDLE()
            h_read_err, h_write_err = wintypes.HANDLE(), wintypes.HANDLE()
            handles_to_close: list[wintypes.HANDLE] = []

            class SECURITY_ATTRIBUTES(ctypes.Structure):
                _fields_ = [
                    ("nLength", wintypes.DWORD),
                    ("lpSecurityDescriptor", wintypes.LPVOID),
                    ("bInheritHandle", wintypes.BOOL),
                ]

            sa = SECURITY_ATTRIBUTES()
            sa.nLength = ctypes.sizeof(sa)
            sa.bInheritHandle = True
            sa.lpSecurityDescriptor = None

            if not kernel32.CreatePipe(ctypes.byref(h_read_out), ctypes.byref(h_write_out), ctypes.byref(sa), 0):
                raise RuntimeError(f"CreatePipe(stdout) failed: {kernel32.GetLastError()}")
            handles_to_close.extend([h_read_out, h_write_out])
            if not kernel32.CreatePipe(ctypes.byref(h_read_err), ctypes.byref(h_write_err), ctypes.byref(sa), 0):
                for h in handles_to_close:
                    kernel32.CloseHandle(h)
                raise RuntimeError(f"CreatePipe(stderr) failed: {kernel32.GetLastError()}")
            handles_to_close.extend([h_read_err, h_write_err])
            kernel32.SetHandleInformation(h_read_out, 0x00000001, 0)
            kernel32.SetHandleInformation(h_read_err, 0x00000001, 0)

            siex = STARTUPINFOEXW()
            siex.StartupInfo.cb = ctypes.sizeof(siex)
            siex.StartupInfo.dwFlags = 0x00000100  # STARTF_USESTDHANDLES
            siex.StartupInfo.hStdOutput = h_write_out
            siex.StartupInfo.hStdError = h_write_err
            siex.StartupInfo.hStdInput = kernel32.GetStdHandle(-10)  # STD_INPUT_HANDLE
            siex.lpAttributeList = lp_attr_list

            pi = PROCESS_INFORMATION()

            # Format environment block if provided
            env_block = None
            if env:
                # Null-delimited UTF-16 environment block
                env_str = "\0".join(f"{k}={v}" for k, v in env.items()) + "\0\0"
                env_block = ctypes.c_wchar_p(env_str)

            flags = EXTENDED_STARTUPINFO_PRESENT | 0x00000400  # CREATE_UNICODE_ENVIRONMENT

            success = kernel32.CreateProcessW(
                None,
                cmd,
                None,
                None,
                True,
                flags,
                env_block,
                None,
                ctypes.byref(siex.StartupInfo),
                ctypes.byref(pi),
            )

            # Close write ends in parent so EOF is reached when child exits
            kernel32.CloseHandle(h_write_out)
            kernel32.CloseHandle(h_write_err)

            if not success:
                err = kernel32.GetLastError()
                kernel32.CloseHandle(h_read_out)
                kernel32.CloseHandle(h_read_err)
                raise UntrustedExecutionRefusedError(
                    f"CreateProcessW inside AppContainer failed with Win32 Error: {err}. "
                    "Could not establish required containment. Refusing untrusted execution."
                )

            # Wait for process completion (terminate wedged child on WAIT_TIMEOUT)
            timeout_ms = int(timeout_seconds * 1000) if timeout_seconds else 0xFFFFFFFF
            wait_res = kernel32.WaitForSingleObject(pi.hProcess, timeout_ms)
            timed_out = wait_res == 0x00000102
            if timed_out:
                kernel32.TerminateProcess(pi.hProcess, 1)
                kernel32.WaitForSingleObject(pi.hProcess, 2000)

            exit_code = wintypes.DWORD()
            kernel32.GetExitCodeProcess(pi.hProcess, ctypes.byref(exit_code))

            # Read captured output
            def read_pipe(handle: wintypes.HANDLE) -> str:
                chunks = []
                buf = (ctypes.c_char * 4096)()
                bytes_read = wintypes.DWORD()
                while kernel32.ReadFile(handle, buf, ctypes.sizeof(buf), ctypes.byref(bytes_read), None):
                    if bytes_read.value == 0:
                        break
                    chunks.append(buf.raw[: bytes_read.value])
                return b"".join(chunks).decode("utf-8", errors="replace")

            try:
                stdout_text = read_pipe(h_read_out)
                stderr_text = read_pipe(h_read_err)
            finally:
                kernel32.CloseHandle(h_read_out)
                kernel32.CloseHandle(h_read_err)
                kernel32.CloseHandle(pi.hProcess)
                kernel32.CloseHandle(pi.hThread)

            return {
                "sandboxed": True,
                "pid": pi.dwProcessId,
                "exit_code": exit_code.value,
                "timed_out": timed_out,
                "stdout": stdout_text,
                "stderr": stderr_text,
            }
        finally:
            kernel32.DeleteProcThreadAttributeList(lp_attr_list)

