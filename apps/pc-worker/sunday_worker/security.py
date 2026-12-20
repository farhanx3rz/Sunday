"""Windows Credential Manager storage, DPAPI key protection, Session 0 guard, and lease validation."""
from __future__ import annotations

import ctypes
from datetime import datetime, timezone
import os
from pathlib import Path
import sys
from cryptography.fernet import Fernet

if sys.platform == "win32":
    from ctypes import wintypes
else:
    wintypes = None  # type: ignore[assignment]

TARGET = "Sunday/DeviceCredential"
CACHE_KEY_TARGET = "Sunday/WorkerCacheKey"


class PairingRequired(RuntimeError):
    """Installer/UI must obtain a fresh device credential before worker start."""


_DWORD = wintypes.DWORD if wintypes is not None else ctypes.c_uint32


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", _DWORD), ("pbData", ctypes.POINTER(ctypes.c_byte))]


def dpapi_protect(plaintext: bytes) -> bytes:
    """Protect bytes using Windows DPAPI (CurrentUser scope)."""
    if sys.platform != "win32":
        raise NotImplementedError("DPAPI is only available on Windows")
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    buf = ctypes.create_string_buffer(plaintext, len(plaintext))
    in_blob = _DATA_BLOB(len(plaintext), ctypes.cast(buf, ctypes.POINTER(ctypes.c_byte)))
    out_blob = _DATA_BLOB()
    if not crypt32.CryptProtectData(ctypes.byref(in_blob), "SundayWorkerCache", None, None, None, 0, ctypes.byref(out_blob)):
        raise ctypes.WinError()
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(out_blob.pbData)


def dpapi_unprotect(ciphertext: bytes) -> bytes:
    """Unprotect bytes encrypted by Windows DPAPI."""
    if sys.platform != "win32":
        raise NotImplementedError("DPAPI is only available on Windows")
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    buf = ctypes.create_string_buffer(ciphertext, len(ciphertext))
    in_blob = _DATA_BLOB(len(ciphertext), ctypes.cast(buf, ctypes.POINTER(ctypes.c_byte)))
    out_blob = _DATA_BLOB()
    if not crypt32.CryptUnprotectData(ctypes.byref(in_blob), None, None, None, None, 0, ctypes.byref(out_blob)):
        raise ctypes.WinError()
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(out_blob.pbData)


def _win32cred():
    if sys.platform != "win32":
        raise NotImplementedError("Sunday PC worker credentials require Windows Credential Manager")
    import win32cred
    return win32cred


def get_or_create_cache_key(target: str = CACHE_KEY_TARGET) -> bytes:
    """Retrieve or create a persistent 32-byte Fernet key stored in OS credential storage."""
    if sys.platform == "win32":
        try:
            existing = get_device_credential(target)
            return existing.encode("ascii")
        except PairingRequired:
            generated = Fernet.generate_key().decode("ascii")
            store_device_credential(generated, target=target)
            return generated.encode("ascii")
    return Fernet.generate_key()


def get_windows_session_id() -> int | None:
    """Return the Windows Terminal Services session ID for the worker process."""
    if sys.platform != "win32":
        return None
    session_id = wintypes.DWORD()
    ok = ctypes.windll.kernel32.ProcessIdToSessionId(os.getpid(), ctypes.byref(session_id))
    return int(session_id.value) if ok else None


def is_interactive_user_session(session_id: int | None = None) -> bool:
    """Session 0 is non-interactive Windows service space; desktop automation requires Session > 0."""
    if session_id is not None:
        return session_id > 0
    if sys.platform != "win32":
        return True
    sid = get_windows_session_id()
    return sid is None or sid > 0


_NON_INTERACTIVE_PREFIXES = ("files.", "terminal.", "process.")
_NON_INTERACTIVE_EXACT = frozenset({
    "worker.diagnostics",
    "worker.batch",
    "worker.checkpoint_create",
    "worker.checkpoint_rollback",
    "system.run_command",
    "system.info",
    "system.services",
    "system.packages",
    "windows.registry",
    "windows.task_schedule",
})


def ensure_user_session_for_interactive_tool(tool_id: str, session_id: int | None = None) -> None:
    """Fail closed if an interactive operation is attempted in Windows Session 0."""
    sid = get_windows_session_id() if session_id is None else session_id
    is_non_interactive = tool_id in _NON_INTERACTIVE_EXACT or tool_id.startswith(_NON_INTERACTIVE_PREFIXES)
    if not is_non_interactive and not is_interactive_user_session(sid):
        raise PermissionError("Session 0 isolation: interactive automation must run in signed-in user session")


def store_device_credential(credential: str, target: str = TARGET) -> None:
    if not credential:
        raise ValueError("device credential is required")
    cred = _win32cred()
    cred.CredWrite({
        "Type": cred.CRED_TYPE_GENERIC,
        "TargetName": target,
        "UserName": "Sunday Device Worker",
        # pywin32 accepts a Unicode blob and stores it as a Windows credential
        # blob; callers never persist it in a file or environment variable.
        "CredentialBlob": credential,
        "Persist": cred.CRED_PERSIST_LOCAL_MACHINE,
    }, 0)


def get_device_credential(target: str = TARGET) -> str:
    cred = _win32cred()
    try:
        record = cred.CredRead(target, cred.CRED_TYPE_GENERIC, 0)
    except Exception as exc:
        raise PairingRequired("device credential unavailable; start authenticated pairing") from exc
    value = record.get("CredentialBlob", b"")
    if isinstance(value, bytes):
        value = value.decode("utf-16le")
    if not value:
        raise PairingRequired("device credential unavailable; start authenticated pairing")
    return value


def delete_device_credential(target: str = TARGET) -> None:
    cred = _win32cred()
    try:
        cred.CredDelete(target, cred.CRED_TYPE_GENERIC, 0)
    except Exception:
        pass


def validate_lease(envelope, device_id, credential_epoch: int) -> None:
    if str(envelope.device_id) != str(device_id) or envelope.credential_epoch != credential_epoch:
        raise ValueError("device binding rejected")
    # Existing SQL timestamps are UTC but stored without timezone metadata.
    # Normalize only at this trust boundary so a valid cloud-issued lease is
    # not rejected solely because Python disallows naive/aware comparisons.
    expires_at = envelope.expires_at
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    now = datetime.now(timezone.utc)
    if expires_at <= now:
        raise ValueError("expired lease")
    deadline = getattr(envelope, "deadline", None)
    if deadline is not None:
        if deadline.tzinfo is None:
            deadline = deadline.replace(tzinfo=timezone.utc)
        if deadline <= now:
            raise ValueError("expired deadline")
    from sunday.autonomy.registry import PHASE7_AUTONOMY_TOOL_IDS
    from sunday.browser.registry import PHASE4_BROWSER_TOOL_IDS
    from sunday.desktop.registry import PHASE5_DESKTOP_TOOL_IDS
    from sunday.device_protocol.contracts import ALLOWED_PROTOCOL_TOOLS
    from sunday.files.registry import PHASE3_FILESYSTEM_TOOL_IDS
    from sunday.vision.registry import PHASE6_VISION_WORKER_TOOL_IDS

    allowed_tools = (
        ALLOWED_PROTOCOL_TOOLS
        | set(PHASE3_FILESYSTEM_TOOL_IDS)
        | set(PHASE4_BROWSER_TOOL_IDS)
        | set(PHASE5_DESKTOP_TOOL_IDS)
        | set(PHASE6_VISION_WORKER_TOOL_IDS)
        | set(PHASE7_AUTONOMY_TOOL_IDS)
    )
    req_cap = getattr(envelope, "required_capability", envelope.tool_id)
    if envelope.tool_id not in allowed_tools or req_cap not in allowed_tools:
        raise ValueError("unregistered tool")
