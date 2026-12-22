"""Live scroll-delta & stale-screen tracker for keeping screen-anchored drawings synchronized."""

from __future__ import annotations

import ctypes
import logging
import sys
import threading
import time
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger("sunday.scroll")

_SUNDAY_OVERLAY_TITLES = frozenset({
    "sunday",
    "sunday orb",
    "sunday notch",
    "sunday canvas",
    "sunday arc dock",
    "sunday point ring",
})

_PREFERRED_BROWSER_TOKENS = (
    "chrome",
    "edge",
    "brave",
    "firefox",
    "opera",
    "arc",
    "chatgpt",
    "claude",
    "notion",
    "pdf",
    "code",
    "word",
    "docs",
)


def _get_window_title(hwnd: int) -> str:
    if sys.platform != "win32" or not hwnd:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(256)
        ctypes.windll.user32.GetWindowTextW(int(hwnd), buf, 256)
        return (buf.value or "").strip()
    except Exception:
        return ""


def _is_sunday_window_title(title: str) -> bool:
    title_l = (title or "").strip().lower()
    if not title_l:
        return False
    return (
        title_l in _SUNDAY_OVERLAY_TITLES
        or title_l.startswith("sunday ")
        or title_l.endswith(" - sunday")
    )


def _is_sunday_overlay_hwnd(hwnd: int) -> bool:
    if sys.platform != "win32" or not hwnd:
        return False
    return _is_sunday_window_title(_get_window_title(hwnd))


def _is_valid_scroll_target_hwnd(hwnd: int) -> bool:
    if sys.platform != "win32" or not hwnd:
        return False
    try:
        user32 = ctypes.windll.user32
        if not bool(user32.IsWindowVisible(int(hwnd))):
            return False
        if bool(user32.IsIconic(int(hwnd))):
            return False
        return not _is_sunday_overlay_hwnd(int(hwnd))
    except Exception:
        return False


def _get_hwnd_rect(hwnd: int) -> Optional[List[int]]:
    if sys.platform != "win32" or not hwnd:
        return None
    try:
        class _RECT(ctypes.Structure):
            _fields_ = [
                ("left", ctypes.c_long),
                ("top", ctypes.c_long),
                ("right", ctypes.c_long),
                ("bottom", ctypes.c_long),
            ]

        rc = _RECT()
        if ctypes.windll.user32.GetWindowRect(int(hwnd), ctypes.byref(rc)):
            if (rc.right - rc.left) >= 180 and (rc.bottom - rc.top) >= 180:
                return [int(rc.left), int(rc.top), int(rc.right), int(rc.bottom)]
    except Exception as exc:
        logger.debug("Ignored error in _get_hwnd_rect: %s", exc)
    return None


def _resolve_best_non_sunday_window() -> tuple[int, Optional[List[int]], str]:
    if sys.platform != "win32":
        return 0, None, ""
    try:
        from sunday.desktop.fast_actor import _foreground_window_meta

        meta = _foreground_window_meta(include_windows=True)
        fg_hwnd = int(meta.get("hwnd") or 0)
        fg_title = str(meta.get("title") or "").strip()
        if fg_hwnd and _is_valid_scroll_target_hwnd(fg_hwnd):
            fg_rect = (
                [int(v) for v in meta["window_rect"]]
                if isinstance(meta.get("window_rect"), list) and len(meta["window_rect"]) == 4
                else _get_hwnd_rect(fg_hwnd)
            )
            return fg_hwnd, fg_rect, fg_title or _get_window_title(fg_hwnd)

        fallback: Optional[tuple[int, Optional[List[int]], str]] = None
        for w in meta.get("windows") or []:
            whwnd = int(w.get("hwnd") or 0)
            wtitle = str(w.get("title") or "").strip()
            if not whwnd or _is_sunday_window_title(wtitle) or not _is_valid_scroll_target_hwnd(whwnd):
                continue
            wrect = (
                [int(v) for v in w["rect"]]
                if isinstance(w.get("rect"), list) and len(w["rect"]) == 4
                else _get_hwnd_rect(whwnd)
            )
            if wrect and ((wrect[2] - wrect[0]) < 200 or (wrect[3] - wrect[1]) < 200):
                continue
            cand = (whwnd, wrect, wtitle or _get_window_title(whwnd))
            if any(tok in wtitle.lower() for tok in _PREFERRED_BROWSER_TOKENS):
                return cand
            if fallback is None:
                fallback = cand
        if fallback is not None:
            return fallback
    except Exception as exc:
        logger.debug("Ignored error in _resolve_best_non_sunday_window: %s", exc)
    return 0, None, ""


def estimate_vertical_scroll_delta(
    prev_strip: List[float],
    curr_strip: List[float],
    *,
    max_shift: int = 220,
) -> int:
    """Estimate vertical scroll displacement (dy in screen pixels) between two 1D row-luminance profiles.

    Finds shift such that curr[i] ≈ prev[i - shift] (or equivalently prev[i] ≈ curr[i + shift]):
    when the user scrolls DOWN, screen content moves UPWARD, so dy is negative (-scroll_px).
    """
    n = min(len(prev_strip), len(curr_strip))
    if n < 24:
        return 0

    best_shift = 0
    best_err = float("inf")
    zero_err = 0.0

    usable_margin = min(max_shift, max(4, n // 3))
    for shift in range(-usable_margin, usable_margin + 1):
        err = 0.0
        count = 0
        for i in range(usable_margin, n - usable_margin):
            j = i + shift
            if 0 <= j < n:
                diff = curr_strip[j] - prev_strip[i]
                err += diff * diff
                count += 1
        if count == 0:
            continue
        mean_err = err / count
        if shift == 0:
            zero_err = mean_err
        if mean_err < best_err:
            best_err = mean_err
            best_shift = shift

    # Require meaningful frame change (zero_err >= 8.0) and improvement over zero-shift to avoid jitter/compression noise
    if zero_err < 8.0 or abs(best_shift) < 3:
        return 0
    if best_err > zero_err * 0.65:
        return 0
    return best_shift


class ScrollAndStaleTracker:
    """Monitors foreground window switches and vertical scrolling while canvas drawings are active."""

    def __init__(self, *, poll_interval_s: float = 0.12) -> None:
        self._poll_interval_s = poll_interval_s
        self._lock = threading.RLock()
        self._active = False
        self._hwnd: int = 0
        self._window_rect: Optional[List[int]] = None
        self._emit_cb: Optional[Callable[[str, Dict[str, Any]], None]] = None
        self._thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self._prev_strip: Optional[List[float]] = None
        self._auto_continue: bool = False
        self._settle_delay_s: float = 0.75
        self._section_threshold_px: int = 110
        self._ignore_hwnd_fn: Optional[Callable[[int], bool]] = None
        self._cumulative_dy: int = 0
        self._section_cleared: bool = False
        self._last_scroll_ts: float = 0.0
        self._settled_reference_strip: Optional[List[float]] = None
        self._walkthrough_active: bool = False
        self._auto_scroll_approved: bool = False
        self._awaiting_scroll_permission: bool = False
        self._scroll_permission_prompt: str = ""
        self._scroll_permission_seq: int = 0
        self._walkthrough_steps_done: int = 0
        self._programmatic_scroll_until: float = 0.0

    @property
    def is_tracking(self) -> bool:
        with self._lock:
            return self._active

    def get_walkthrough_state(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "active": self._walkthrough_active,
                "auto_scroll_approved": self._auto_scroll_approved,
                "awaiting_permission": self._awaiting_scroll_permission,
                "prompt": self._scroll_permission_prompt,
                "seq": self._scroll_permission_seq,
                "steps_done": self._walkthrough_steps_done,
            }

    def is_awaiting_scroll_permission(self) -> bool:
        with self._lock:
            return self._awaiting_scroll_permission

    def prompt_scroll_permission(
        self,
        prompt: str = "Scroll down and keep explaining the rest of the page?",
        *,
        emit_callback: Optional[Callable[[str, Dict[str, Any]], None]] = None,
    ) -> Dict[str, Any]:
        with self._lock:
            self._walkthrough_active = True
            self._awaiting_scroll_permission = True
            self._scroll_permission_prompt = (prompt or "").strip() or "Scroll down and keep explaining the rest of the page?"
            self._scroll_permission_seq += 1
            if emit_callback is not None and self._emit_cb is None:
                self._emit_cb = emit_callback
            cb = emit_callback or self._emit_cb
            payload = {
                "active": True,
                "prompt": self._scroll_permission_prompt,
                "seq": self._scroll_permission_seq,
                "auto_scroll_approved": self._auto_scroll_approved,
            }
            state = self.get_walkthrough_state()
        if cb is not None:
            try:
                cb("canvas.walkthrough_scroll_prompt", payload)
            except Exception as exc:
                logger.debug("Ignored error in prompt_scroll_permission: %s", exc)
        return state

    def resolve_scroll_permission(
        self,
        *,
        granted: bool,
        auto_scroll: bool = True,
        source: str = "notch",
        emit_callback: Optional[Callable[[str, Dict[str, Any]], None]] = None,
        emit_event: bool = True,
    ) -> Dict[str, Any]:
        with self._lock:
            self._awaiting_scroll_permission = False
            self._scroll_permission_prompt = ""
            self._auto_scroll_approved = bool(granted and auto_scroll)
            if granted:
                self._walkthrough_active = True
            self._scroll_permission_seq += 1
            if emit_callback is not None and self._emit_cb is None:
                self._emit_cb = emit_callback
            cb = emit_callback or self._emit_cb
            payload = {
                "granted": bool(granted),
                "auto_scroll": bool(granted and auto_scroll),
                "source": source,
                "seq": self._scroll_permission_seq,
            }
            state = self.get_walkthrough_state()
        if emit_event and cb is not None:
            try:
                cb("canvas.walkthrough_permission", payload)
            except Exception as exc:
                logger.debug("Ignored error in resolve_scroll_permission: %s", exc)
        return state

    def clear_walkthrough_state(self) -> None:
        with self._lock:
            self._walkthrough_active = False
            self._auto_scroll_approved = False
            self._awaiting_scroll_permission = False
            self._scroll_permission_prompt = ""
            self._walkthrough_steps_done = 0
            self._programmatic_scroll_until = 0.0

    def status(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "tracking": self._active,
                "hwnd": self._hwnd,
                "auto_continue": self._auto_continue,
                "cumulative_dy": self._cumulative_dy,
                "section_cleared": self._section_cleared,
                "walkthrough": self.get_walkthrough_state(),
            }

    def reset_section_baseline(self) -> None:
        with self._lock:
            self._cumulative_dy = 0
            self._section_cleared = False
            self._last_scroll_ts = 0.0
            if self._prev_strip is not None:
                self._settled_reference_strip = list(self._prev_strip)

    def start_tracking(
        self,
        *,
        hwnd: int = 0,
        window_rect: Optional[List[int]] = None,
        emit_callback: Optional[Callable[[str, Dict[str, Any]], None]] = None,
        auto_continue: bool = False,
        settle_delay_s: float = 0.75,
        section_threshold_px: int = 110,
        ignore_hwnd_fn: Optional[Callable[[int], bool]] = None,
    ) -> Dict[str, Any]:
        resolved_hwnd = int(hwnd or 0)
        resolved_rect = list(window_rect) if window_rect and len(window_rect) == 4 else None
        if sys.platform == "win32" and (resolved_hwnd == 0 or not _is_valid_scroll_target_hwnd(resolved_hwnd)):
            best_hwnd, best_rect, _ = _resolve_best_non_sunday_window()
            if best_hwnd:
                resolved_hwnd = best_hwnd
                if resolved_rect is None and best_rect is not None:
                    resolved_rect = best_rect
            elif resolved_hwnd != 0 and _is_sunday_overlay_hwnd(resolved_hwnd):
                resolved_hwnd = 0
        with self._lock:
            prev_hwnd = self._hwnd
            prev_rect = list(self._window_rect) if self._window_rect else None
            self._stop_polling_thread()
            if resolved_hwnd == 0 and prev_hwnd and (sys.platform != "win32" or _is_valid_scroll_target_hwnd(prev_hwnd)):
                resolved_hwnd = prev_hwnd
                if resolved_rect is None:
                    resolved_rect = prev_rect
            self._hwnd = resolved_hwnd
            self._window_rect = resolved_rect
            self._emit_cb = emit_callback
            self._auto_continue = bool(auto_continue)
            self._settle_delay_s = max(0.25, float(settle_delay_s))
            self._section_threshold_px = max(40, int(section_threshold_px))
            self._ignore_hwnd_fn = ignore_hwnd_fn
            self._prev_strip = None
            self._cumulative_dy = 0
            self._section_cleared = False
            self._last_scroll_ts = 0.0
            self._settled_reference_strip = None
            self._stop_event.clear()
            self._active = True
            self._thread = threading.Thread(
                target=self._run_loop,
                name="sunday-scroll-stale-tracker",
                daemon=True,
            )
            self._thread.start()
            return {"tracking": True, "hwnd": self._hwnd, "auto_continue": self._auto_continue}

    def _stop_polling_thread(self) -> bool:
        with self._lock:
            was_active = self._active
            self._active = False
            self._stop_event.set()
            th = self._thread
            self._thread = None
        if th is not None and th.is_alive() and th is not threading.current_thread():
            th.join(timeout=0.4)
        return was_active

    def stop_tracking(self, *, clear_walkthrough: bool = True) -> Dict[str, Any]:
        was_active = self._stop_polling_thread()
        if clear_walkthrough:
            self.clear_walkthrough_state()
        return {"tracking": False, "was_active": was_active}

    def evaluate_frame(
        self,
        *,
        current_hwnd: int,
        curr_strip: Optional[List[float]] = None,
        now_ts: Optional[float] = None,
    ) -> Optional[Dict[str, Any]]:
        """Evaluate one observation step (foreground hwnd + optional luminance strip)."""
        now = time.monotonic() if now_ts is None else float(now_ts)
        with self._lock:
            if not self._active:
                return None
            target_hwnd = self._hwnd
            emit_cb = self._emit_cb
            prev_strip = self._prev_strip
            ignore_fn = self._ignore_hwnd_fn

        if target_hwnd and current_hwnd and int(current_hwnd) != target_hwnd:
            ignored = False
            if ignore_fn is not None:
                try:
                    ignored = bool(ignore_fn(int(current_hwnd)))
                except Exception:
                    ignored = False
            elif _is_sunday_overlay_hwnd(int(current_hwnd)):
                ignored = True
            if not ignored:
                payload = {"reason": "window_switched", "hwnd": int(current_hwnd), "keep_notes": True}
                if emit_cb:
                    try:
                        emit_cb("canvas.stale_screen", payload)
                    except Exception as exc:
                        logger.debug("Ignored error in evaluate_frame: %s", exc)
                self.stop_tracking()
                return {"event": "canvas.stale_screen", "payload": payload}

        if curr_strip:
            if now < self._programmatic_scroll_until:
                with self._lock:
                    self._prev_strip = list(curr_strip)
                return None

            if prev_strip is None:
                with self._lock:
                    self._prev_strip = list(curr_strip)
                    self._settled_reference_strip = list(curr_strip)
                return None

            dy = estimate_vertical_scroll_delta(prev_strip, curr_strip)
            with self._lock:
                self._prev_strip = list(curr_strip)

            if dy != 0:
                stale_payload: Optional[Dict[str, Any]] = None
                with self._lock:
                    self._cumulative_dy += int(dy)
                    self._last_scroll_ts = now
                    cum = self._cumulative_dy
                    if abs(cum) >= self._section_threshold_px and not self._section_cleared:
                        self._section_cleared = True
                        stale_payload = {
                            "reason": "scroll_new_section",
                            "keep_notes": True,
                            "cumulative_dy": int(cum),
                            "hwnd": int(current_hwnd or target_hwnd),
                        }
                delta_payload = {
                    "dx": 0,
                    "dy": int(dy),
                    "cumulative_dy": int(cum),
                    "hwnd": int(current_hwnd or target_hwnd),
                }
                if emit_cb:
                    try:
                        emit_cb("canvas.scroll_delta", delta_payload)
                        if stale_payload is not None:
                            emit_cb("canvas.stale_screen", stale_payload)
                    except Exception as exc:
                        logger.debug("Ignored error in evaluate_frame: %s", exc)
                return {"event": "canvas.scroll_delta", "payload": delta_payload}

            if dy == 0:
                n_cmp = min(len(prev_strip), len(curr_strip))
                frame_diff = (
                    sum(abs(curr_strip[i] - prev_strip[i]) for i in range(n_cmp)) / float(max(1, n_cmp))
                    if n_cmp > 0
                    else 0.0
                )
                if frame_diff >= 8.0:
                    jump_stale: Optional[Dict[str, Any]] = None
                    with self._lock:
                        self._cumulative_dy -= max(self._section_threshold_px, 180)
                        self._last_scroll_ts = now
                        cum = self._cumulative_dy
                        if not self._section_cleared:
                            self._section_cleared = True
                            jump_stale = {
                                "reason": "scroll_new_section",
                                "keep_notes": True,
                                "cumulative_dy": int(cum),
                                "hwnd": int(current_hwnd or target_hwnd),
                            }
                    if jump_stale is not None:
                        if emit_cb:
                            try:
                                emit_cb("canvas.stale_screen", jump_stale)
                            except Exception as exc:
                                logger.debug("Ignored error in evaluate_frame: %s", exc)
                        return {"event": "canvas.stale_screen", "payload": jump_stale}

            settled_payload: Optional[Dict[str, Any]] = None
            with self._lock:
                if (
                    self._auto_continue
                    and abs(self._cumulative_dy) >= self._section_threshold_px
                    and self._last_scroll_ts > 0
                    and (now - self._last_scroll_ts) >= self._settle_delay_s
                ):
                    cum = self._cumulative_dy
                    ref = self._settled_reference_strip
                    mean_diff = float("inf")
                    if ref and len(ref) > 0:
                        n_cmp = min(len(ref), len(curr_strip))
                        mean_diff = sum(abs(curr_strip[i] - ref[i]) for i in range(n_cmp)) / float(max(1, n_cmp))
                    self._cumulative_dy = 0
                    self._section_cleared = False
                    self._last_scroll_ts = 0.0
                    if mean_diff >= 2.5:
                        self._settled_reference_strip = list(curr_strip)
                        settled_payload = {
                            "hwnd": int(current_hwnd or target_hwnd),
                            "cumulative_dy": int(cum),
                            "direction": "down" if cum < 0 else "up",
                            "settled_at": now,
                        }
            if settled_payload is not None:
                if emit_cb:
                    try:
                        emit_cb("canvas.scroll_settled", settled_payload)
                    except Exception as exc:
                        logger.debug("Ignored error in evaluate_frame: %s", exc)
                return {"event": "canvas.scroll_settled", "payload": settled_payload}
        return None

    def _capture_center_strip(self) -> Optional[List[float]]:
        if sys.platform != "win32":
            return None
        try:
            import mss
            from PIL import Image

            with mss.mss() as sct:
                mon = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
                rect = self._window_rect
                if rect and len(rect) == 4:
                    left = max(int(mon["left"]), int(rect[0]))
                    top = max(int(mon["top"]), int(rect[1]))
                    right = min(int(mon["left"]) + int(mon["width"]), int(rect[2]))
                    bottom = min(int(mon["top"]) + int(mon["height"]), int(rect[3]))
                else:
                    left = int(mon["left"])
                    top = int(mon["top"])
                    right = left + int(mon["width"])
                    bottom = top + int(mon["height"])

                w = right - left
                h = bottom - top
                if w < 160 or h < 160:
                    return None
                strip_left = left + w // 3
                strip_w = max(80, w // 3)
                strip_top = top + 90
                strip_h = min(780, max(200, h - 180))
                shot = sct.grab({"left": strip_left, "top": strip_top, "width": strip_w, "height": strip_h})
                gray = Image.frombytes("RGB", shot.size, shot.rgb).convert("L")
                px = gray.load()
                gw, gh = gray.size
                step_x = max(1, gw // 16)
                strip: List[float] = []
                for y in range(gh):
                    row_sum = 0
                    cnt = 0
                    for x in range(0, gw, step_x):
                        row_sum += int(px[x, y])
                        cnt += 1
                    strip.append(row_sum / max(1, cnt))
                return strip
        except Exception:
            return None

    def perform_programmatic_scroll_down(
        self,
        *,
        wheel_steps: int = 10,
        delta_per_step: int = -120,
        settle_s: float = 0.18,
        capture_fn: Optional[Callable[[], Optional[List[float]]]] = None,
        scroll_fn: Optional[Callable[[], None]] = None,
    ) -> Dict[str, Any]:
        """Smoothly scroll the target window downward, verify frame movement, and detect end-of-page."""
        t_scroll_start = time.perf_counter()
        with self._lock:
            target_hwnd = self._hwnd
            target_rect = list(self._window_rect) if self._window_rect else None
        target_title = ""

        if sys.platform == "win32":
            if not _is_valid_scroll_target_hwnd(target_hwnd):
                best_hwnd, best_rect, best_title = _resolve_best_non_sunday_window()
                if best_hwnd:
                    target_hwnd = best_hwnd
                    target_rect = best_rect
                    target_title = best_title
            else:
                target_title = _get_window_title(target_hwnd)
                fresh_rect = _get_hwnd_rect(target_hwnd)
                if fresh_rect is not None:
                    target_rect = fresh_rect
            with self._lock:
                if target_hwnd:
                    self._hwnd = target_hwnd
                if target_rect:
                    self._window_rect = list(target_rect)

        before_strip = capture_fn() if capture_fn is not None else self._capture_center_strip()
        with self._lock:
            self._programmatic_scroll_until = time.monotonic() + max(2.2, float(settle_s) + 1.8)

        def _send_wheel_step(delta: int) -> None:
            if sys.platform != "win32":
                return
            try:
                class _MOUSEINPUT(ctypes.Structure):
                    _fields_ = [
                        ("dx", ctypes.c_long),
                        ("dy", ctypes.c_long),
                        ("mouseData", ctypes.c_ulong),
                        ("dwFlags", ctypes.c_ulong),
                        ("time", ctypes.c_ulong),
                        ("dwExtraInfo", ctypes.c_size_t),
                    ]

                class _INPUT(ctypes.Structure):
                    _fields_ = [("type", ctypes.c_ulong), ("mi", _MOUSEINPUT)]

                inp = _INPUT(
                    type=0,
                    mi=_MOUSEINPUT(
                        dx=0,
                        dy=0,
                        mouseData=ctypes.c_uint32(int(delta)).value,
                        dwFlags=0x0800,  # MOUSEEVENTF_WHEEL
                        time=0,
                        dwExtraInfo=0,
                    ),
                )
                sent = ctypes.windll.user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(inp))
                if sent:
                    return
            except Exception as exc:
                logger.debug("Ignored error in _send_wheel_step: %s", exc)
            from sunday.desktop.fast_actor import _win32_scroll

            _win32_scroll(int(delta))

        def _default_win32_smooth_scroll(
            steps: int = wheel_steps,
            x_frac: float = 0.50,
            y_frac: float = 0.52,
        ) -> None:
            if sys.platform != "win32":
                time.sleep(settle_s)
                return
            from sunday.desktop.fast_actor import _force_foreground_window

            class _POINT(ctypes.Structure):
                _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

            user32 = ctypes.windll.user32
            orig_pt = _POINT()
            has_orig = bool(user32.GetCursorPos(ctypes.byref(orig_pt)))
            if target_rect and len(target_rect) == 4:
                left, top, right, bottom = target_rect
            else:
                sw = int(user32.GetSystemMetrics(0) or 1920)
                sh = int(user32.GetSystemMetrics(1) or 1080)
                left, top, right, bottom = 0, 0, sw, sh
            cx = left + int((right - left) * x_frac)
            cy = top + int((bottom - top) * y_frac)

            try:
                fg = int(user32.GetForegroundWindow() or 0)
                if target_hwnd and fg != int(target_hwnd):
                    _force_foreground_window(int(target_hwnd))
                    time.sleep(0.03)
                user32.SetCursorPos(cx, cy)
                time.sleep(0.03)
                for _ in range(max(1, int(steps))):
                    _send_wheel_step(int(delta_per_step))
                    time.sleep(0.018)
                if has_orig:
                    cur_pt = _POINT()
                    if user32.GetCursorPos(ctypes.byref(cur_pt)):
                        if abs(cur_pt.x - cx) <= 12 and abs(cur_pt.y - cy) <= 12:
                            user32.SetCursorPos(orig_pt.x, orig_pt.y)
            except Exception as exc:
                logger.debug("Ignored error in _default_win32_smooth_scroll: %s", exc)
            time.sleep(max(0.10, float(settle_s)))

        if scroll_fn is not None:
            scroll_fn()
        else:
            _default_win32_smooth_scroll(wheel_steps, 0.50, 0.52)

        after_strip = capture_fn() if capture_fn is not None else self._capture_center_strip()

        def _strip_diff(a: Optional[List[float]], b: Optional[List[float]]) -> tuple[int, float]:
            if not a or not b:
                return 0, 10.0
            dy_val = estimate_vertical_scroll_delta(a, b)
            n = min(len(a), len(b))
            md = sum(abs(b[i] - a[i]) for i in range(n)) / float(max(1, n))
            return dy_val, md

        dy, mean_diff = _strip_diff(before_strip, after_strip)
        if before_strip and after_strip and mean_diff < 2.0 and dy == 0:
            if scroll_fn is not None:
                scroll_fn()
            elif sys.platform == "win32":
                _default_win32_smooth_scroll(wheel_steps, 0.62, 0.55)
                after_strip = capture_fn() if capture_fn is not None else self._capture_center_strip()
                dy, mean_diff = _strip_diff(before_strip, after_strip)
                if mean_diff < 2.0 and dy == 0:
                    try:
                        from sunday.desktop.fast_actor import _VK_NEXT, _win32_hotkey

                        _win32_hotkey(_VK_NEXT)
                    except Exception as exc:
                        logger.debug("Ignored error in perform_programmatic_scroll_down: %s", exc)
                    time.sleep(0.35)
            after_strip = capture_fn() if capture_fn is not None else self._capture_center_strip()
            dy, mean_diff = _strip_diff(before_strip, after_strip)
        elif scroll_fn is None and sys.platform == "win32" and before_strip and after_strip and abs(dy) < 220 and mean_diff < 16.0:
            _default_win32_smooth_scroll(6, 0.50, 0.52)
            after_strip = capture_fn() if capture_fn is not None else self._capture_center_strip()
            dy, mean_diff = _strip_diff(before_strip, after_strip)

        scroll_ms = round((time.perf_counter() - t_scroll_start) * 1000.0, 1)
        if before_strip and after_strip and mean_diff < 2.0 and dy == 0:
            with self._lock:
                self._walkthrough_active = False
                self._auto_scroll_approved = False
                self._awaiting_scroll_permission = False
                self._scroll_permission_prompt = ""
                self._programmatic_scroll_until = 0.0
                done_steps = self._walkthrough_steps_done
            logger.info(
                "[walkthrough.scroll] hwnd=%s title=%r dy=0 mean_diff=%.2f scrolled=False reached_end=True step=%d scroll_ms=%.1f",
                target_hwnd,
                target_title,
                mean_diff,
                done_steps,
                scroll_ms,
            )
            return {
                "scrolled": False,
                "reached_end": True,
                "dy": 0,
                "mean_diff": round(mean_diff, 2),
                "step": done_steps,
                "scroll_ms": scroll_ms,
            }

        with self._lock:
            if after_strip is not None:
                self._prev_strip = list(after_strip)
                self._settled_reference_strip = list(after_strip)
            self._cumulative_dy = 0
            self._section_cleared = False
            self._last_scroll_ts = 0.0
            self._walkthrough_steps_done += 1
            self._programmatic_scroll_until = time.monotonic() + 0.45
            done_steps = self._walkthrough_steps_done

        logger.info(
            "[walkthrough.scroll] hwnd=%s title=%r dy=%d mean_diff=%.2f scrolled=True reached_end=False step=%d scroll_ms=%.1f",
            target_hwnd,
            target_title,
            int(dy),
            mean_diff,
            done_steps,
            scroll_ms,
        )
        return {
            "scrolled": True,
            "reached_end": False,
            "dy": int(dy),
            "mean_diff": round(mean_diff, 2),
            "step": done_steps,
            "scroll_ms": scroll_ms,
        }

    def can_scroll_down(
        self,
        *,
        probe_fn: Optional[Callable[[], Optional[Dict[str, Any]]]] = None,
    ) -> Dict[str, Any]:
        """Non-destructively check whether the active target window has more content below."""
        if probe_fn is not None:
            res = probe_fn() or {}
            return {
                "can_scroll": bool(res.get("can_scroll", True)),
                **{k: v for k, v in res.items() if k != "can_scroll"},
            }
        if sys.platform != "win32":
            return {"can_scroll": True, "source": "non_win32"}

        with self._lock:
            target_hwnd = self._hwnd
        if not _is_valid_scroll_target_hwnd(target_hwnd):
            best_hwnd, _, _ = _resolve_best_non_sunday_window()
            if best_hwnd:
                target_hwnd = best_hwnd
        if not target_hwnd:
            return {"can_scroll": True, "source": "no_hwnd"}

        try:
            class _SCROLLINFO(ctypes.Structure):
                _fields_ = [
                    ("cbSize", ctypes.c_uint),
                    ("fMask", ctypes.c_uint),
                    ("nMin", ctypes.c_int),
                    ("nMax", ctypes.c_int),
                    ("nPage", ctypes.c_uint),
                    ("nPos", ctypes.c_int),
                    ("nTrackPos", ctypes.c_int),
                ]

            si = _SCROLLINFO()
            si.cbSize = ctypes.sizeof(_SCROLLINFO)
            si.fMask = 0x17  # SIF_ALL
            if ctypes.windll.user32.GetScrollInfo(int(target_hwnd), 1, ctypes.byref(si)):
                if si.nMax > int(si.nPage) > 0:
                    can_more = (si.nPos + int(si.nPage)) < (si.nMax - 2)
                    return {
                        "can_scroll": bool(can_more),
                        "source": "win32_scrollinfo",
                    }
        except Exception as exc:
            logger.debug("Ignored error in can_scroll_down: %s", exc)

        try:
            from pywinauto.controls.uiawrapper import UIAWrapper
            from pywinauto.uia_element_info import UIAElementInfo

            root = UIAWrapper(UIAElementInfo(handle=int(target_hwnd)))
            for cand in [root] + list(root.descendants(depth=4))[:32]:
                try:
                    sp = cand.iface_scroll
                except Exception:
                    continue
                if sp is None:
                    continue
                try:
                    vert_ok = bool(sp.CurrentVerticallyScrollable)
                    if not vert_ok:
                        return {"can_scroll": False, "source": "uia", "reason": "not_scrollable"}
                    pct = float(sp.CurrentVerticalScrollPercent)
                    if pct >= 98.5:
                        return {
                            "can_scroll": False,
                            "source": "uia",
                            "reason": "at_bottom",
                            "percent": round(pct, 1),
                        }
                    return {"can_scroll": True, "source": "uia", "percent": round(pct, 1)}
                except Exception:
                    continue
        except Exception as exc:
            logger.debug("Ignored error in can_scroll_down: %s", exc)

        return {"can_scroll": True, "source": "unknown"}

    def _run_loop(self) -> None:
        while not self._stop_event.wait(self._poll_interval_s):
            if sys.platform != "win32":
                continue
            try:
                fg_hwnd = int(ctypes.windll.user32.GetForegroundWindow() or 0)
            except Exception:
                fg_hwnd = 0
            strip = self._capture_center_strip()
            self.evaluate_frame(current_hwnd=fg_hwnd, curr_strip=strip)


_TRACKER: Optional[ScrollAndStaleTracker] = None


def get_scroll_and_stale_tracker() -> ScrollAndStaleTracker:
    global _TRACKER
    if _TRACKER is None:
        _TRACKER = ScrollAndStaleTracker()
    return _TRACKER
