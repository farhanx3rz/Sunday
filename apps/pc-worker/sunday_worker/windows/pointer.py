"""Window-scoped fallback pointer actions bounded to verified target window coordinates."""

from __future__ import annotations

import sys
from typing import Optional

from sunday.desktop.contracts import PointTargetInfo
from sunday.tools.contracts import ToolError

from .focus import FocusGuard
from .native_input import send_mouse_click
from .probes import is_point_occluded_by_other_window
from .windows import Win32WindowDriver


def click_window_point(
    driver: Win32WindowDriver,
    focus_guard: FocusGuard,
    hwnd: int,
    x: int,
    y: int,
    *,
    expected_pid: Optional[int] = None,
    expected_process_name: Optional[str] = None,
    binding_token: Optional[str] = None,
    double_click: bool = False,
) -> Optional[PointTargetInfo]:
    """Click a screen coordinate strictly inside a confirmed, focused target window."""
    ident = focus_guard.assert_window_focused(
        hwnd,
        expected_pid=expected_pid,
        expected_process_name=expected_process_name,
        binding_token=binding_token,
        tool_id="desktop.click_control",
    )
    r = ident.rect
    if not (r.left <= x <= r.right and r.top <= y <= r.bottom):
        raise ToolError(
            "out_of_window_bounds",
            f"Point ({x}, {y}) falls outside bound window rect ({r.left}, {r.top}, {r.right}, {r.bottom})",
            details={"x": x, "y": y, "rect": r.model_dump()},
        )
    if sys.platform != "win32":
        raise ToolError("platform_unsupported", "Pointer input requires Windows")

    point_target: Optional[PointTargetInfo] = None
    if isinstance(driver, Win32WindowDriver):
        occluded, point_target = is_point_occluded_by_other_window(hwnd, ident.pid, int(x), int(y))
        if occluded:
            raise ToolError(
                "target_occluded",
                f"Point ({x}, {y}) is occluded by another window '{point_target.title or point_target.process_name}'",
                retryable=True,
                details={"x": x, "y": y, "point_target": point_target.model_dump(mode="json")},
            )

    # Re-verify focus right before clicking
    focus_guard.assert_window_focused(
        hwnd,
        expected_pid=expected_pid,
        expected_process_name=expected_process_name,
        binding_token=binding_token,
        tool_id="desktop.click_control",
    )
    send_mouse_click(int(x), int(y), button="left", double_click=double_click)
    return point_target
