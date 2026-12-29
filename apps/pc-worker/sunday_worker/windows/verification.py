"""Post-action window state capture and diff verification for Phase 5."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from typing import List, Optional, Tuple

from sunday.desktop.contracts import AutomationBackend, ControlInfo, DesktopStateSnapshot, WindowIdentity
from sunday_worker.security import get_windows_session_id, is_interactive_user_session

from .application_profiles import resolve_application_profile
from .probes import is_secure_desktop_active, probe_text_focus, query_cursor_shape
from .uia import BackendFactory, com_initialized
from .windows import Win32WindowDriver


def capture_window_state(
    driver: Win32WindowDriver,
    hwnd: int,
    *,
    backend: AutomationBackend = AutomationBackend.AUTO,
    max_controls: int = 80,
    max_depth: int = 4,
    pre_ident: Optional[WindowIdentity] = None,
    pre_controls: Optional[List[ControlInfo]] = None,
    skip_controls: bool = False,
) -> Tuple[DesktopStateSnapshot, List[ControlInfo]]:
    """Capture current window identity, foreground HWND, session ID, controls, and deterministic state hash."""
    ident = pre_ident if pre_ident is not None else driver.get_window_identity(hwnd)
    fg = driver.get_foreground_hwnd()
    sid = get_windows_session_id()
    interactive = is_interactive_user_session(sid)

    eff_backend = ident.backend if backend == AutomationBackend.AUTO else backend.value
    if eff_backend not in {"uia", "win32"}:
        eff_backend = resolve_application_profile(ident.process_name).preferred_backend

    controls: List[ControlInfo] = []
    if skip_controls:
        controls = []
    elif pre_controls is not None:
        controls = list(pre_controls[:max_controls])
    else:
        with com_initialized():
            try:
                strategy = BackendFactory.create_backend(eff_backend)
                pairs = strategy.inspect_controls(hwnd, max_depth=max_depth, max_controls=max_controls)
                controls = [info for _w, info in pairs]
            except Exception:
                controls = []

    sig = json.dumps(
        {
            "hwnd": ident.hwnd,
            "title": ident.title,
            "pid": ident.pid,
            "foreground_hwnd": fg,
            "controls": [
                {
                    "id": c.automation_id,
                    "name": c.name,
                    "type": c.control_type,
                    "enabled": c.is_enabled,
                    "preview": c.value_preview,
                }
                for c in controls
            ],
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    state_hash = hashlib.sha256(sig).hexdigest()[:32]

    cursor_shape = query_cursor_shape()
    secure_active, _desk_name = is_secure_desktop_active()
    text_focus = probe_text_focus(timeout_ms=80)

    snapshot = DesktopStateSnapshot(
        window=ident,
        foreground_hwnd=fg,
        session_id=sid,
        interactive_session=interactive,
        control_count=len(controls),
        state_hash=state_hash,
        observed_at=datetime.now(timezone.utc).isoformat(),
        active_dialog_title=None,
        cursor_shape=cursor_shape,
        secure_desktop_active=secure_active,
        text_focus=text_focus,
    )
    return snapshot, controls
