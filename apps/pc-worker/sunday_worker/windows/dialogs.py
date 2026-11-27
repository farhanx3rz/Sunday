"""File Open/Save and modal dialog handler with PathSafetyGuard enforcement."""

from __future__ import annotations

from pathlib import Path
import sys
from typing import List, Optional, Sequence

from sunday.desktop.contracts import DialogAction
from sunday.files.path_safety import PathSafetyError, PathSafetyGuard
from sunday.tools.contracts import ToolError

from .focus import FocusGuard
from .uia import BackendFactory, com_initialized
from .windows import Win32WindowDriver, verify_window_binding


def find_owned_dialog(driver: Win32WindowDriver, owner_hwnd: int) -> tuple[int, str]:
    """Locate an active modal/file dialog owned by the same process as owner_hwnd."""
    owner = driver.get_window_identity(owner_hwnd)
    windows = driver.list_windows(process_name=owner.process_name, include_invisible=False, limit=40)
    for w in windows:
        if w.hwnd == owner_hwnd:
            continue
        if w.pid == owner.pid and (w.class_name == "#32770" or "dialog" in w.class_name.lower() or w.is_foreground):
            return w.hwnd, w.title
    raise ToolError(
        "dialog_not_found",
        f"No active modal or file dialog found for process '{owner.process_name}' (owner hwnd {owner_hwnd})",
        retryable=True,
    )


def handle_dialog(
    driver: Win32WindowDriver,
    focus_guard: FocusGuard,
    *,
    hwnd: int,
    action: DialogAction,
    file_path: Optional[str] = None,
    button_name: Optional[str] = None,
    expected_pid: Optional[int] = None,
    expected_process_name: Optional[str] = None,
    binding_token: Optional[str] = None,
    approved_roots: Sequence[str | Path] = (),
) -> dict:
    """Inspect or drive a Windows Open/Save/Modal dialog safely."""
    focus_guard.assert_interactive_session("desktop.handle_dialog")
    verify_window_binding(
        driver,
        hwnd,
        expected_pid=expected_pid,
        expected_process_name=expected_process_name,
        binding_token=binding_token,
    )

    dialog_hwnd, dialog_title = find_owned_dialog(driver, hwnd)
    bound_path: Optional[str] = None

    if action in {DialogAction.OPEN_FILE, DialogAction.SAVE_FILE}:
        if not file_path:
            raise ToolError("validation_error", f"Dialog action '{action.value}' requires 'file_path'")
        guard = PathSafetyGuard(approved_roots)
        try:
            resolved = guard.resolve_and_validate(file_path, must_exist=(action == DialogAction.OPEN_FILE))
        except PathSafetyError as exc:
            raise ToolError(exc.detail.code, exc.detail.message) from exc
        bound_path = str(resolved)

    if sys.platform != "win32":
        raise ToolError("platform_unsupported", "Dialog handling requires Windows")

    buttons: List[str] = []
    with com_initialized():
        strategy = BackendFactory.create_backend("uia")
        controls = strategy.inspect_controls(dialog_hwnd, max_depth=4, max_controls=80)
        for _w, info in controls:
            if info.control_type == "Button" and info.name:
                buttons.append(info.name)

        if action == DialogAction.INSPECT:
            return {
                "handled": True,
                "dialog_title": dialog_title,
                "dialog_hwnd": dialog_hwnd,
                "action": action.value,
                "available_buttons": buttons,
                "bound_file_path": None,
            }

        focus_guard.focus_window(dialog_hwnd, tool_id="desktop.handle_dialog")

        if action in {DialogAction.OPEN_FILE, DialogAction.SAVE_FILE} and bound_path:
            edit_wrapper = None
            for w, info in controls:
                if info.control_type == "Edit" and ("file name" in info.name.lower() or info.automation_id in {"1148", "1001"} or edit_wrapper is None):
                    edit_wrapper = w
                    if "file name" in info.name.lower() or info.automation_id == "1148":
                        break
            if edit_wrapper is None:
                raise ToolError("control_not_found", "Could not find filename input field in file dialog", retryable=True)
            edit_wrapper.set_edit_text(bound_path)
            confirm_label = button_name or ("Open" if action == DialogAction.OPEN_FILE else "Save")
            btn_wrapper = next(
                (w for w, info in controls if info.control_type == "Button" and confirm_label.lower() in info.name.lower()),
                None,
            )
            if btn_wrapper is None:
                raise ToolError("control_not_found", f"Dialog button '{confirm_label}' not found", retryable=True)
            btn_wrapper.click()
        elif action == DialogAction.CLICK_BUTTON:
            if not button_name:
                raise ToolError("validation_error", "DialogAction.CLICK_BUTTON requires 'button_name'")
            btn_wrapper = next(
                (w for w, info in controls if info.control_type == "Button" and button_name.lower() in info.name.lower()),
                None,
            )
            if btn_wrapper is None:
                raise ToolError("control_not_found", f"Dialog button '{button_name}' not found", retryable=True)
            btn_wrapper.click()
        elif action == DialogAction.CANCEL:
            btn_wrapper = next(
                (w for w, info in controls if info.control_type == "Button" and info.name.lower() in {"cancel", "close", "no"}),
                None,
            )
            if btn_wrapper is not None:
                btn_wrapper.click()

    return {
        "handled": True,
        "dialog_title": dialog_title,
        "dialog_hwnd": dialog_hwnd,
        "action": action.value,
        "available_buttons": buttons,
        "bound_file_path": bound_path,
    }
