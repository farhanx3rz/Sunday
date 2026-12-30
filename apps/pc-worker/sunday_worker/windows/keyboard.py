"""Window-scoped keyboard shortcut delivery with strict target confirmation and secret guards."""

from __future__ import annotations

import re
import sys
from typing import Optional

from sunday.tools.contracts import ToolError

from .focus import FocusGuard
from .native_input import send_keys_native
from .probes import probe_text_focus
from .windows import Win32WindowDriver

_BLOCKED_GLOBAL_KEY_PATTERNS = (
    re.compile(r"ctrl\+alt\+del", re.IGNORECASE),
    re.compile(r"\^%\{(?:del|delete)\}", re.IGNORECASE),
    re.compile(r"\bwin\+[rlx]\b", re.IGNORECASE),
    re.compile(r"\{[lr]?win\}[rlx]", re.IGNORECASE),
    re.compile(r"ctrl\+shift\+esc", re.IGNORECASE),
    re.compile(r"\^\+\{esc(?:ape)?\}", re.IGNORECASE),
)

_SECRET_TEXT_RE = re.compile(
    r"(?:sk-[A-Za-z0-9]{12,}|Bearer\s+[A-Za-z0-9._\-]{10,}|password\s*[:=]\s*\S+)",
    re.IGNORECASE,
)


def send_window_keys(
    driver: Win32WindowDriver,
    focus_guard: FocusGuard,
    hwnd: int,
    keys: str,
    *,
    binding_token: str,
    expected_pid: Optional[int] = None,
    expected_process_name: Optional[str] = None,
    expected_title_contains: Optional[str] = None,
    is_shortcut: bool = True,
    verified_field: bool = False,
) -> None:
    """Confirm target window identity and foreground focus immediately before sending keys."""
    if not binding_token or not hwnd:
        raise ToolError("validation_error", "Blind global keystrokes are forbidden; provide bound hwnd and binding_token")

    for pat in _BLOCKED_GLOBAL_KEY_PATTERNS:
        if pat.search(keys):
            raise ToolError("permission_denied", f"Blocked dangerous OS keystroke sequence matching '{pat.pattern}'")

    if _SECRET_TEXT_RE.search(keys) and not verified_field:
        raise ToolError("unverified_sensitive_field", "Refusing to send secret-like keystrokes to an unverified target")

    focus_guard.assert_window_focused(
        hwnd,
        expected_pid=expected_pid,
        expected_process_name=expected_process_name,
        expected_title_contains=expected_title_contains,
        binding_token=binding_token,
        tool_id="desktop.send_keys",
    )

    if sys.platform != "win32":
        raise ToolError("platform_unsupported", "Windows keyboard delivery requires win32")

    if _SECRET_TEXT_RE.search(keys) and verified_field and isinstance(driver, Win32WindowDriver):
        tf = probe_text_focus(timeout_ms=80)
        if tf.available and not tf.is_editable_text:
            raise ToolError(
                "unverified_sensitive_field",
                f"Focused control ({tf.control_type or 'unknown'}) is not a writable or password text input",
                details=tf.model_dump(mode="json"),
            )

    # Final focus recheck right before dispatch
    focus_guard.assert_window_focused(
        hwnd,
        expected_pid=expected_pid,
        expected_process_name=expected_process_name,
        expected_title_contains=expected_title_contains,
        binding_token=binding_token,
        tool_id="desktop.send_keys",
    )
    try:
        send_keys_native(keys, is_shortcut=is_shortcut)
    except Exception as exc:
        raise ToolError("keyboard_action_failed", f"Failed sending keys to hwnd {hwnd}: {exc}", retryable=True) from exc
