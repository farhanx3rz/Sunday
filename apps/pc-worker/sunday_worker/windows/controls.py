"""Semantic-first Windows control actions (UIA/Win32 before coordinate fallback)."""

from __future__ import annotations

import re
import sys
import time
from typing import Any, Sequence, Tuple

from sunday.desktop.contracts import AutomationBackend, ControlInfo, ControlScrollDirection, ControlSelector
from sunday.tools.contracts import ToolError

from .application_profiles import resolve_application_profile
from .focus import FocusGuard
from .pointer import click_window_point
from .uia import BackendFactory, com_initialized, wrapper_to_control_info
from .windows import Win32WindowDriver


def format_compact_controls(
    controls: Sequence[ControlInfo],
    *,
    max_items: int = 80,
) -> list[str]:
    """Render concise control lines like '[ctrl_0] Button \"Save\" (id=btnSave)'."""
    lines: list[str] = []
    for ctrl in list(controls)[:max_items]:
        ctype = (ctrl.control_type or "Control").strip()
        clean_name = re.sub(r"\s+", " ", (ctrl.name or "").strip())[:80]
        flags: list[str] = []
        if not ctrl.is_enabled:
            flags.append("[disabled]")
        if ctrl.is_password:
            flags.append("[password]")
        if ctrl.has_keyboard_focus:
            flags.append("[focused]")
        id_part = f" (id={ctrl.automation_id.strip()[:40]})" if ctrl.automation_id and ctrl.automation_id.strip() else ""
        name_part = f' "{clean_name}"' if clean_name else ""
        flag_str = (" " + " ".join(flags)) if flags else ""
        lines.append(f"[ctrl_{ctrl.control_index}] {ctype}{name_part}{id_part}{flag_str}")
    return lines


def resolve_control_with_fallback(
    driver: Win32WindowDriver,
    hwnd: int,
    selector: ControlSelector,
    *,
    backend: AutomationBackend = AutomationBackend.AUTO,
) -> Tuple[Any, ControlInfo, str]:
    """Resolve control using UIA first (or profiled backend), then Win32 fallback."""
    ident = driver.get_window_identity(hwnd)
    if backend == AutomationBackend.AUTO:
        profile = resolve_application_profile(ident.process_name)
        order = [profile.preferred_backend, "win32" if profile.preferred_backend == "uia" else "uia"]
    else:
        order = [backend.value]

    last_err: ToolError | None = None
    for bname in order:
        try:
            strategy = BackendFactory.create_backend(bname)
            wrapper, info = strategy.find_control(hwnd, selector)
            return wrapper, info, bname
        except ToolError as exc:
            last_err = exc
            continue
    if last_err is not None:
        raise last_err
    raise ToolError("control_not_found", f"Could not resolve control on hwnd {hwnd}")


def read_control(
    driver: Win32WindowDriver,
    hwnd: int,
    selector: ControlSelector,
    *,
    backend: AutomationBackend = AutomationBackend.AUTO,
) -> Tuple[ControlInfo, str]:
    with com_initialized():
        wrapper, info, _used = resolve_control_with_fallback(driver, hwnd, selector, backend=backend)
        if info.is_password:
            raise ToolError(
                "permission_denied",
                "Reading text from a password control is prohibited",
                details={"hwnd": hwnd, "control_name": info.name},
            )
        text = ""
        try:
            if hasattr(wrapper, "get_value"):
                text = str(wrapper.get_value() or "")
            elif hasattr(wrapper, "window_text"):
                text = str(wrapper.window_text() or "")
            if not text and hasattr(wrapper, "texts"):
                text = " ".join(str(t) for t in (wrapper.texts() or []) if t)
        except Exception:
            text = info.value_preview or info.name
        return info, text


def click_control(
    driver: Win32WindowDriver,
    focus_guard: FocusGuard,
    hwnd: int,
    selector: ControlSelector,
    *,
    backend: AutomationBackend = AutomationBackend.AUTO,
    expected_pid: int | None = None,
    expected_process_name: str | None = None,
    expected_title_contains: str | None = None,
    binding_token: str | None = None,
    allow_coordinate_fallback: bool = False,
    double_click: bool = False,
) -> str:
    """Confirm focus, resolve accessible control semantically, invoke/click, and recheck focus."""
    focus_guard.assert_window_focused(
        hwnd,
        expected_pid=expected_pid,
        expected_process_name=expected_process_name,
        expected_title_contains=expected_title_contains,
        binding_token=binding_token,
        tool_id="desktop.click_control",
        require_foreground=False,
    )

    with com_initialized():
        try:
            wrapper, info, used_backend = resolve_control_with_fallback(driver, hwnd, selector, backend=backend)
        except ToolError as first_err:
            if first_err.detail.code == "control_not_found":
                time.sleep(0.15)
                try:
                    wrapper, info, used_backend = resolve_control_with_fallback(driver, hwnd, selector, backend=backend)
                except ToolError:
                    if (
                        allow_coordinate_fallback
                        and selector.fallback_x is not None
                        and selector.fallback_y is not None
                    ):
                        click_window_point(
                            driver,
                            focus_guard,
                            hwnd,
                            int(selector.fallback_x),
                            int(selector.fallback_y),
                            expected_pid=expected_pid,
                            expected_process_name=expected_process_name,
                            binding_token=binding_token,
                            double_click=double_click,
                        )
                        return "coordinates"
                    raise
            elif (
                allow_coordinate_fallback
                and selector.fallback_x is not None
                and selector.fallback_y is not None
            ):
                click_window_point(
                    driver,
                    focus_guard,
                    hwnd,
                    int(selector.fallback_x),
                    int(selector.fallback_y),
                    expected_pid=expected_pid,
                    expected_process_name=expected_process_name,
                    binding_token=binding_token,
                    double_click=double_click,
                )
                return "coordinates"
            else:
                raise

        if not info.is_enabled:
            raise ToolError(
                "control_disabled",
                f"Target control '{info.name or info.automation_id or info.control_type}' is disabled",
                retryable=True,
                details={"hwnd": hwnd, "control_type": info.control_type},
            )

        # Re-assert focus right before action
        focus_guard.assert_window_focused(
            hwnd,
            expected_pid=expected_pid,
            expected_process_name=expected_process_name,
            expected_title_contains=expected_title_contains,
            binding_token=binding_token,
            tool_id="desktop.click_control",
            require_foreground=False,
        )

        # Prefer semantic UIA invoke()/select() over mouse click when single click
        if not double_click and hasattr(wrapper, "invoke"):
            try:
                wrapper.invoke()
                return f"{used_backend}_invoke"
            except Exception:
                pass
        try:
            if double_click and hasattr(wrapper, "double_click_input"):
                wrapper.double_click_input()
                return f"{used_backend}_double_click_input"
            if hasattr(wrapper, "click"):
                wrapper.click()
                return f"{used_backend}_click"
            if hasattr(wrapper, "click_input"):
                wrapper.click_input()
                return f"{used_backend}_click_input"
        except Exception as exc:
            raise ToolError("control_action_failed", f"Control click failed: {exc}", retryable=True) from exc

    raise ToolError("control_action_failed", "Control exposes no supported click/invoke method")


def fill_control(
    driver: Win32WindowDriver,
    focus_guard: FocusGuard,
    hwnd: int,
    selector: ControlSelector,
    text: str,
    *,
    backend: AutomationBackend = AutomationBackend.AUTO,
    expected_pid: int | None = None,
    expected_process_name: str | None = None,
    expected_title_contains: str | None = None,
    binding_token: str | None = None,
    is_sensitive_input: bool = False,
    verified_field: bool = False,
) -> tuple[str, int, bool]:
    """Confirm window focus and set text on an accessible control safely."""
    focus_guard.assert_window_focused(
        hwnd,
        expected_pid=expected_pid,
        expected_process_name=expected_process_name,
        expected_title_contains=expected_title_contains,
        binding_token=binding_token,
        tool_id="desktop.fill_control",
        require_foreground=False,
    )

    with com_initialized():
        wrapper, info, used_backend = resolve_control_with_fallback(driver, hwnd, selector, backend=backend)
        if not info.is_enabled:
            raise ToolError(
                "control_disabled",
                f"Target edit control '{info.name or info.automation_id}' is disabled",
                retryable=True,
            )

        sensitive = is_sensitive_input or info.is_password
        if sensitive and not (verified_field and (info.is_password or selector.automation_id or selector.name)):
            raise ToolError(
                "unverified_sensitive_field",
                "Refusing to enter sensitive/secret input into an unverified field",
                details={"hwnd": hwnd, "control": info.name or info.automation_id},
            )

        # Re-assert focus immediately before modifying text
        focus_guard.assert_window_focused(
            hwnd,
            expected_pid=expected_pid,
            expected_process_name=expected_process_name,
            expected_title_contains=expected_title_contains,
            binding_token=binding_token,
            tool_id="desktop.fill_control",
            require_foreground=False,
        )

        try:
            method = ""
            if hasattr(wrapper, "set_edit_text"):
                wrapper.set_edit_text(text)
                method = f"{used_backend}_set_edit_text"
            elif hasattr(wrapper, "set_text"):
                wrapper.set_text(text)
                method = f"{used_backend}_set_text"
            else:
                handle_val = getattr(wrapper, "handle", None)
                child_hwnd = int(handle_val) if handle_val else 0
                if sys.platform == "win32" and child_hwnd and child_hwnd != int(hwnd):
                    import win32con
                    import win32gui

                    if win32gui.IsWindow(child_hwnd):
                        win32gui.SendMessage(child_hwnd, win32con.WM_SETTEXT, 0, text)
                        method = f"{used_backend}_wm_settext"
                if not method and hasattr(wrapper, "iface_value") and wrapper.iface_value is not None:
                    try:
                        wrapper.iface_value.SetValue(text)
                        method = f"{used_backend}_uia_value"
                    except Exception:
                        method = ""
                if not method:
                    wrapper.click_input()
                    wrapper.type_keys("^a{BACKSPACE}", set_foreground=False)
                    norm_text = text.replace("\r\n", "\n").replace("\r", "\n")
                    escaped = re.sub(r"([{}^+()%~])", r"{\1}", norm_text).replace("\n", "{ENTER}")
                    wrapper.type_keys(escaped, with_spaces=True, with_newlines=True, set_foreground=False)
                    method = f"{used_backend}_type_keys"
        except Exception as exc:
            raise ToolError("control_action_failed", f"Fill control failed: {exc}", retryable=True) from exc

        # Read back verification length without returning password contents
        if sensitive:
            return method, len(text), True
        refreshed = wrapper_to_control_info(wrapper, info.control_index)
        actual_len = len(refreshed.value_preview) if refreshed.value_preview else len(text)
        return method, actual_len, False


def scroll_control(
    driver: Win32WindowDriver,
    focus_guard: FocusGuard,
    hwnd: int,
    direction: ControlScrollDirection,
    amount: int,
    *,
    selector: ControlSelector | None = None,
    backend: AutomationBackend = AutomationBackend.AUTO,
    expected_pid: int | None = None,
    expected_process_name: str | None = None,
    binding_token: str | None = None,
) -> None:
    focus_guard.assert_window_focused(
        hwnd,
        expected_pid=expected_pid,
        expected_process_name=expected_process_name,
        binding_token=binding_token,
        tool_id="desktop.scroll_control",
    )
    with com_initialized():
        if selector is not None:
            wrapper, _info, _b = resolve_control_with_fallback(driver, hwnd, selector, backend=backend)
        else:
            wrapper = BackendFactory.create_backend("uia" if backend == AutomationBackend.AUTO else backend.value).attach_window(hwnd)
        try:
            if hasattr(wrapper, "scroll"):
                vert = "up" if direction == ControlScrollDirection.UP else ("down" if direction == ControlScrollDirection.DOWN else None)
                horiz = "left" if direction == ControlScrollDirection.LEFT else ("right" if direction == ControlScrollDirection.RIGHT else None)
                wrapper.scroll(vert or horiz, "line", count=amount)
            elif hasattr(wrapper, "wheel_mouse_input"):
                delta = amount if direction in {ControlScrollDirection.UP, ControlScrollDirection.RIGHT} else -amount
                wrapper.wheel_mouse_input(wheel_dist=delta)
        except Exception as exc:
            raise ToolError("control_action_failed", f"Scroll control failed: {exc}", retryable=True) from exc
