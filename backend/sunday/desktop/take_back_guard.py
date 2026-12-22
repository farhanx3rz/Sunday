"""User take-back guard for consent-gated desktop actuation (aborts immediately on user input)."""

from __future__ import annotations

import ctypes
import math
import os
import sys
import threading
from typing import Callable, Optional, Tuple
import logging
logger = logging.getLogger(__name__)


class UserTakeBackError(RuntimeError):
    """Raised when the user moves the mouse or presses Escape during automated desktop actuation."""


class UserTakeBackGuard:
    """Monitors cursor displacement and Escape key to yield control back to the user instantly."""

    def __init__(self, *, deviation_threshold_px: float = 18.0) -> None:
        self._lock = threading.RLock()
        self._deviation_threshold_px = float(deviation_threshold_px)
        self._active = False
        self._expected_pos: Optional[Tuple[int, int]] = None
        self._took_back = False
        self._reason = ""
        self._on_take_back: Optional[Callable[[str], None]] = None

    @property
    def is_active(self) -> bool:
        with self._lock:
            return self._active

    @property
    def took_back(self) -> bool:
        with self._lock:
            return self._took_back

    def begin_session(
        self,
        *,
        expected_pos: Optional[Tuple[int, int]] = None,
        on_take_back: Optional[Callable[[str], None]] = None,
    ) -> None:
        with self._lock:
            self._active = True
            self._expected_pos = expected_pos
            self._took_back = False
            self._reason = ""
            self._on_take_back = on_take_back

    def update_expected_pos(self, pos: Tuple[int, int]) -> None:
        with self._lock:
            if self._active:
                self._expected_pos = (int(pos[0]), int(pos[1]))

    def end_session(self) -> None:
        with self._lock:
            self._active = False
            self._expected_pos = None
            self._on_take_back = None

    @staticmethod
    def _live_cursor_pos() -> Optional[Tuple[int, int]]:
        if sys.platform != "win32" or os.environ.get("PYTEST_CURRENT_TEST"):
            return None
        try:
            class _PT(ctypes.Structure):
                _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

            pt = _PT()
            if ctypes.windll.user32.GetCursorPos(ctypes.byref(pt)):
                return (int(pt.x), int(pt.y))
        except Exception as exc:
            logger.debug("Ignored error in _live_cursor_pos: %s", exc)
        return None

    @staticmethod
    def _live_escape_pressed() -> bool:
        if sys.platform != "win32" or os.environ.get("PYTEST_CURRENT_TEST"):
            return False
        try:
            # VK_ESCAPE = 0x1B
            return bool(ctypes.windll.user32.GetAsyncKeyState(0x1B) & 0x8000)
        except Exception:
            return False

    def check_interrupted(
        self,
        *,
        current_pos: Optional[Tuple[int, int]] = None,
        escape_pressed: Optional[bool] = None,
    ) -> bool:
        """Return True and invoke callback if user pressed Escape or moved the mouse away from expected target."""
        with self._lock:
            if not self._active:
                return False
            if self._took_back:
                return True
            expected = self._expected_pos
            cb = self._on_take_back

        esc = escape_pressed if escape_pressed is not None else self._live_escape_pressed()
        reason = ""
        if esc:
            reason = "escape_pressed"
        else:
            pos = current_pos if current_pos is not None else self._live_cursor_pos()
            if pos is not None and expected is not None:
                dist = math.hypot(pos[0] - expected[0], pos[1] - expected[1])
                if dist > self._deviation_threshold_px:
                    reason = f"cursor_moved_{int(round(dist))}px"

        if not reason:
            return False

        with self._lock:
            self._took_back = True
            self._reason = reason
            self._active = False
        if cb is not None:
            try:
                cb(reason)
            except Exception as exc:
                logger.debug("Ignored error in check_interrupted: %s", exc)
        return True


_GUARD: Optional[UserTakeBackGuard] = None


def get_take_back_guard() -> UserTakeBackGuard:
    global _GUARD
    if _GUARD is None:
        _GUARD = UserTakeBackGuard()
    return _GUARD
