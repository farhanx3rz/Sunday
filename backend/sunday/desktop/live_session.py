"""Continuous, interruptible real-time computer-use session loop (Skydive-style).

Ties together Sunday's native frame-delta capture, tiered grounding
(shortcut -> CDP -> UIA -> OCR -> VLM), UserTakeBackGuard safety yield,
mid-flight voice/text steering, and live overlay event emission.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import re
import threading
import time
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple
from uuid import uuid4

from sunday.desktop.take_back_guard import UserTakeBackError, UserTakeBackGuard, get_take_back_guard
import logging
logger = logging.getLogger(__name__)

_CANCEL_PHRASE_RE = re.compile(
    r"^\s*(?:(?:hey|ok|okay)\s+sunday\s*[,.:;!?-]?\s*)?"
    r"(?:stop(?:\s+(?:it|that|this|now|live|everything|controlling|clicking))?|"
    r"cancel(?:\s+(?:that|it|this|everything|task|session))?|"
    r"abort(?:\s+(?:that|it|task|session))?|"
    r"halt|freeze|hands\s+off|never\s*mind)[.!?]*\s*$",
    re.IGNORECASE,
)

_CLICK_PREFIX_RE = re.compile(
    r"^\s*(?:please\s+)?(?:click|press|tap|hit|select|open|choose|toggle)\s+(?:on\s+)?(?:the\s+)?(.+?)\s*$",
    re.IGNORECASE,
)


def _extract_target_query(instruction: str) -> str:
    clean = (instruction or "").strip()
    m = _CLICK_PREFIX_RE.match(clean)
    if m and m.group(1).strip():
        return m.group(1).strip(" .,!?:;\"'")
    return clean


def _is_cancel_instruction(instruction: str) -> bool:
    return bool(_CANCEL_PHRASE_RE.match((instruction or "").strip()))


@dataclass
class LiveGoal:
    goal_id: str
    instruction: str
    created_at: float = field(default_factory=time.time)


@dataclass
class LiveStepRecord:
    step_index: int
    tier: str
    action: str
    target: str
    point: Optional[Tuple[int, int]] = None
    elapsed_ms: float = 0.0
    verified: bool = False
    dhash_before: Optional[int] = None
    dhash_after: Optional[int] = None
    summary: str = ""
    error: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "step_index": self.step_index,
            "tier": self.tier,
            "action": self.action,
            "target": self.target,
            "point": list(self.point) if self.point is not None else None,
            "elapsed_ms": round(self.elapsed_ms, 2),
            "verified": self.verified,
            "dhash_before": self.dhash_before,
            "dhash_after": self.dhash_after,
            "summary": self.summary,
            "error": self.error,
        }


@dataclass
class LiveSessionMetrics:
    frames_polled: int = 0
    frames_skipped_unchanged: int = 0
    tier_hits: Dict[str, int] = field(
        default_factory=lambda: {"shortcut": 0, "cdp": 0, "uia": 0, "ocr": 0, "vlm": 0}
    )
    action_latencies_ms: List[float] = field(default_factory=list)
    steer_latencies_ms: List[float] = field(default_factory=list)
    takeback_latencies_ms: List[float] = field(default_factory=list)

    def record_tier_hit(self, tier: str) -> None:
        key = str(tier or "").lower()
        self.tier_hits[key] = self.tier_hits.get(key, 0) + 1

    def to_dict(self) -> Dict[str, Any]:
        def _avg(vals: List[float]) -> float:
            return round(sum(vals) / len(vals), 3) if vals else 0.0

        return {
            "frames_polled": self.frames_polled,
            "frames_skipped_unchanged": self.frames_skipped_unchanged,
            "skip_ratio": round(
                self.frames_skipped_unchanged / self.frames_polled, 4
            )
            if self.frames_polled
            else 0.0,
            "tier_hits": dict(self.tier_hits),
            "action_count": len(self.action_latencies_ms),
            "avg_action_ms": _avg(self.action_latencies_ms),
            "steer_count": len(self.steer_latencies_ms),
            "avg_steer_ms": _avg(self.steer_latencies_ms),
            "takeback_count": len(self.takeback_latencies_ms),
            "avg_takeback_ms": _avg(self.takeback_latencies_ms),
        }


class LiveComputerUseSession:
    """Continuous interruptible Observe -> Ground -> Act -> Verify loop."""

    def __init__(
        self,
        *,
        session_id: Optional[str] = None,
        account_id: Optional[str] = None,
        dry_run: bool = False,
        allow_vlm: bool = False,
        max_steps: int = 20,
        frame_interval_ms: int = 60,
        frame_provider: Optional[Callable[[Optional[int]], Optional[Dict[str, Any]]]] = None,
        shortcut_executor: Optional[Callable[[str, bool], Dict[str, Any]]] = None,
        cdp_executor: Optional[Callable[[str], Awaitable[Optional[Dict[str, Any]]]]] = None,
        uia_provider: Optional[Callable[[], List[Dict[str, Any]]]] = None,
        ocr_provider: Optional[Callable[[str, Dict[str, Any]], List[Dict[str, Any]]]] = None,
        vlm_executor: Optional[Callable[[str, bool], Awaitable[Dict[str, Any]]]] = None,
        click_executor: Optional[Callable[[int, int], None]] = None,
        take_back_guard: Optional[UserTakeBackGuard] = None,
        emit_callback: Optional[Callable[[str, Dict[str, Any]], None]] = None,
    ) -> None:
        self.session_id = session_id or f"live_{uuid4().hex[:10]}"
        self.account_id = account_id
        self.dry_run = bool(dry_run)
        self.allow_vlm = bool(allow_vlm)
        self.max_steps = max(1, int(max_steps))
        self.frame_interval_s = max(0.005, float(frame_interval_ms) / 1000.0)

        self._frame_provider = frame_provider or self._default_frame_provider
        self._shortcut_executor = shortcut_executor or self._default_shortcut_executor
        self._cdp_executor = cdp_executor or self._default_cdp_executor
        self._uia_provider = uia_provider or self._default_uia_provider
        self._ocr_provider = ocr_provider or self._default_ocr_provider
        self._vlm_executor = vlm_executor or self._default_vlm_executor
        self._click_executor = click_executor or self._default_click_executor
        self._guard = take_back_guard if take_back_guard is not None else get_take_back_guard()
        self._emit_cb = emit_callback

        self._lock = threading.RLock()
        self.state: str = "idle"
        self.steps: List[LiveStepRecord] = []
        self.metrics = LiveSessionMetrics()
        self._goal_queue: List[LiveGoal] = []
        self._active_goal: Optional[LiveGoal] = None
        self._steer_generation: int = 0
        self._last_dhash: Optional[int] = None
        self._stop_requested = False
        self._steer_event: Optional[asyncio.Event] = None
        self._loop_task: Optional[asyncio.Task[Any]] = None
        self._active_vlm_task: Optional[asyncio.Task[Any]] = None
        self._started_at: float = 0.0
        self._ended_at: float = 0.0
        self._stop_reason: str = ""

    # ------------------------------------------------------------------
    # Default Sunday adapters
    # ------------------------------------------------------------------
    @staticmethod
    def _default_frame_provider(prev_dhash: Optional[int]) -> Optional[Dict[str, Any]]:
        try:
            from sunday import native_bridge
            from sunday.desktop.fast_actor import _foreground_window_meta

            meta = _foreground_window_meta(include_windows=False)
            sw = int(meta.get("screen_width") or 1920)
            sh = int(meta.get("screen_height") or 1080)
            delta = native_bridge.capture_frame_delta(
                0,
                0,
                sw,
                sh,
                max_width=min(1920, sw),
                quality=80,
                prev_dhash=prev_dhash,
                timeout_ms=0,
                force_encode=(prev_dhash is None),
            )
            if delta is not None:
                return delta
        except Exception as exc:
            logger.debug("Ignored error in _default_frame_provider: %s", exc)

        try:
            from sunday.desktop.fast_actor import capture_fast_screen_context

            ctx = capture_fast_screen_context(
                include_screenshot_b64=True,
                include_controls=False,
                prev_dhash=prev_dhash,
            )
            return {
                "ok": True,
                "backend": "fast_actor",
                "changed": True,
                "width": int(ctx.get("image_width") or 1920),
                "height": int(ctx.get("image_height") or 1080),
                "dhash": ctx.get("dhash"),
                "jpeg_b64": ctx.get("screenshot_b64") or "",
            }
        except Exception:
            return None

    @staticmethod
    def _default_shortcut_executor(instruction: str, dry_run: bool) -> Dict[str, Any]:
        from sunday.desktop.fast_actor import execute_fast_screen_command
        from sunday.desktop.learned_shortcuts import parse_and_validate_shortcut_command

        parsed = parse_and_validate_shortcut_command(instruction)
        if not parsed:
            return {"handled_fast": False}
        if dry_run:
            return {"handled_fast": True, "action": parsed.get("action"), "summary": parsed.get("summary")}
        return execute_fast_screen_command(instruction, dry_run=False)

    @staticmethod
    async def _default_cdp_executor(target: str) -> Optional[Dict[str, Any]]:
        from sunday.desktop.fast_actor import _cdp_click_dom_element

        return await _cdp_click_dom_element(target)

    @staticmethod
    def _default_uia_provider() -> List[Dict[str, Any]]:
        from sunday.desktop.fast_actor import _collect_foreground_uia_controls, _foreground_window_meta

        meta = _foreground_window_meta(include_windows=False)
        hwnd = int(meta.get("hwnd") or 0)
        if not hwnd:
            return []
        return _collect_foreground_uia_controls(hwnd, limit=250)

    @staticmethod
    def _default_ocr_provider(target: str, frame: Dict[str, Any]) -> List[Dict[str, Any]]:
        from sunday.desktop.fast_actor import extract_screen_ocr_items
        from sunday.vision.grounding import match_ocr_candidates

        b64 = str(frame.get("jpeg_b64") or "")
        if not b64:
            return []
        w = int(frame.get("width") or 1920)
        h = int(frame.get("height") or 1080)
        items = extract_screen_ocr_items(b64, w, h)
        cands = match_ocr_candidates(target, items, image_width=w, image_height=h)
        out: List[Dict[str, Any]] = []
        for c in cands:
            px = getattr(c, "center_screen_px", None) or [0, 0]
            out.append({
                "label": getattr(c, "description", target) or target,
                "center": [int(px[0]), int(px[1])],
                "confidence": float(getattr(c, "confidence", 0.5)),
            })
        return out

    @staticmethod
    async def _default_vlm_executor(target: str, dry_run: bool) -> Dict[str, Any]:
        from sunday.desktop.fast_actor import visual_ground_and_click

        return await visual_ground_and_click(target, dry_run=dry_run)

    @staticmethod
    def _default_click_executor(x: int, y: int) -> None:
        from sunday.desktop.fast_actor import _win32_click

        _win32_click(int(x), int(y), button="left", double=False)

    # ------------------------------------------------------------------
    # Event & safety helpers
    # ------------------------------------------------------------------
    def _emit(self, event_type: str, payload: Dict[str, Any]) -> None:
        if self._emit_cb is not None:
            try:
                self._emit_cb(event_type, {"session_id": self.session_id, **payload})
            except Exception as exc:
                logger.debug("Ignored error in _emit: %s", exc)

    def _on_guard_takeback(self, reason: str) -> None:
        t0 = time.perf_counter()
        with self._lock:
            self._stop_requested = True
            self._stop_reason = reason or "user_take_back"
            if self.state not in {"taken_back", "stopped"}:
                self.state = "taken_back"
            if self._steer_event is not None:
                self._steer_event.set()
            if self._active_vlm_task is not None and not self._active_vlm_task.done():
                self._active_vlm_task.cancel()
        self.metrics.takeback_latencies_ms.append((time.perf_counter() - t0) * 1000.0)
        self._emit("live.takeback", {"reason": reason or "user_take_back"})
        self._emit("live.session_state", {"state": "taken_back", "reason": reason or "user_take_back"})

    def _check_interrupted(self) -> None:
        if self._stop_requested:
            raise UserTakeBackError(self._stop_reason or "session_stopped")
        if self._guard.check_interrupted():
            raise UserTakeBackError("user_take_back")

    @staticmethod
    def _match_uia_control(target: str, controls: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        q = (target or "").strip().lower()
        if not q or not controls:
            return None
        best: Optional[Tuple[float, Dict[str, Any]]] = None
        for ctrl in controls:
            name = str(ctrl.get("name") or "").strip()
            if not name:
                continue
            if ctrl.get("enabled") is False or ctrl.get("offscreen") is True:
                continue
            center = ctrl.get("center")
            if not isinstance(center, (list, tuple)) or len(center) < 2:
                continue
            low = name.lower()
            score = 0.0
            if low == q:
                score = 1.0
            elif q in low:
                score = 0.85
            elif low in q and len(low) >= 3:
                score = 0.7
            if score > 0.0 and (best is None or score > best[0]):
                best = (score, ctrl)
        return best[1] if best is not None else None

    # ------------------------------------------------------------------
    # Public lifecycle & steering API
    # ------------------------------------------------------------------
    async def start(self, initial_instruction: str) -> asyncio.Task[Any]:
        with self._lock:
            self._stop_requested = False
            self._stop_reason = ""
            self.state = "running"
            self._started_at = time.time()
            self._steer_event = asyncio.Event()
            if initial_instruction.strip():
                self._goal_queue.append(
                    LiveGoal(goal_id=uuid4().hex[:8], instruction=initial_instruction.strip())
                )
        self._loop_task = asyncio.create_task(self.run_until_done())
        return self._loop_task

    def steer(self, instruction: str, *, interrupt: bool = True) -> Dict[str, Any]:
        t0 = time.perf_counter()
        clean = (instruction or "").strip()
        if not clean:
            return {"ok": False, "error": "empty_instruction", "state": self.state}

        if _is_cancel_instruction(clean):
            res = self.stop(reason="voice_cancel_barge_in")
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            self.metrics.steer_latencies_ms.append(elapsed_ms)
            res["steer_elapsed_ms"] = round(elapsed_ms, 3)
            return res

        goal = LiveGoal(goal_id=uuid4().hex[:8], instruction=clean)
        with self._lock:
            self._steer_generation += 1
            gen = self._steer_generation
            if interrupt:
                self._goal_queue.insert(0, goal)
                self._active_goal = None
                if self._active_vlm_task is not None and not self._active_vlm_task.done():
                    self._active_vlm_task.cancel()
            else:
                self._goal_queue.append(goal)
            if self._steer_event is not None:
                self._steer_event.set()
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        self.metrics.steer_latencies_ms.append(elapsed_ms)
        self._emit(
            "live.steered",
            {"goal_id": goal.goal_id, "instruction": clean, "interrupt": interrupt, "generation": gen},
        )
        return {
            "ok": True,
            "action": "steered",
            "goal_id": goal.goal_id,
            "generation": gen,
            "steer_elapsed_ms": round(elapsed_ms, 3),
            "state": self.state,
        }

    def stop(self, *, reason: str = "stopped_by_user") -> Dict[str, Any]:
        with self._lock:
            self._stop_requested = True
            self._stop_reason = reason
            if self.state not in {"taken_back", "completed"}:
                self.state = "stopped"
            if self._steer_event is not None:
                self._steer_event.set()
            if self._active_vlm_task is not None and not self._active_vlm_task.done():
                self._active_vlm_task.cancel()
        try:
            self._guard.end_session()
        except Exception as exc:
            logger.debug("Ignored error in stop: %s", exc)
        self._ended_at = time.time()
        self._emit("live.session_state", {"state": self.state, "reason": reason})
        return {"ok": True, "state": self.state, "reason": reason}

    def status_dict(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "session_id": self.session_id,
                "account_id": self.account_id,
                "state": self.state,
                "dry_run": self.dry_run,
                "allow_vlm": self.allow_vlm,
                "active_goal": self._active_goal.instruction if self._active_goal else "",
                "queued_goals": [g.instruction for g in self._goal_queue],
                "steer_generation": self._steer_generation,
                "stop_reason": self._stop_reason,
                "steps": [s.to_dict() for s in self.steps[-25:]],
                "metrics": self.metrics.to_dict(),
            }

    async def _poll_frame_delta(self) -> Optional[Dict[str, Any]]:
        frame = await asyncio.to_thread(self._frame_provider, self._last_dhash)
        self.metrics.frames_polled += 1
        if frame is not None:
            if frame.get("changed") is False:
                self.metrics.frames_skipped_unchanged += 1
            if frame.get("dhash") is not None:
                self._last_dhash = int(frame["dhash"])
        return frame

    async def _execute_goal_step(self, goal: LiveGoal, step_idx: int) -> LiveStepRecord:
        t0 = time.perf_counter()
        gen_at_start = self._steer_generation
        target = _extract_target_query(goal.instruction)
        dhash_before = self._last_dhash

        self._check_interrupted()
        frame = await self._poll_frame_delta() or {}
        if self._last_dhash is not None:
            dhash_before = self._last_dhash

        # Tier 1: Deterministic shortcut (zero-LLM, zero-capture)
        try:
            sc_res = await asyncio.to_thread(self._shortcut_executor, goal.instruction, self.dry_run)
            if isinstance(sc_res, dict) and sc_res.get("handled_fast"):
                self.metrics.record_tier_hit("shortcut")
                elapsed = (time.perf_counter() - t0) * 1000.0
                self.metrics.action_latencies_ms.append(elapsed)
                return LiveStepRecord(
                    step_index=step_idx,
                    tier="shortcut",
                    action=str(sc_res.get("action") or "shortcut"),
                    target=target,
                    elapsed_ms=elapsed,
                    verified=True,
                    dhash_before=dhash_before,
                    dhash_after=self._last_dhash,
                    summary=str(sc_res.get("summary") or "Executed shortcut."),
                )
        except UserTakeBackError:
            raise
        except Exception as exc:
            logger.debug("Ignored error in _execute_goal_step: %s", exc)

        self._check_interrupted()

        # Tier 2: Chrome CDP DOM click
        try:
            cdp_res = await self._cdp_executor(target)
            if isinstance(cdp_res, dict) and cdp_res.get("ok"):
                self.metrics.record_tier_hit("cdp")
                pt = cdp_res.get("center")
                point = (int(pt[0]), int(pt[1])) if isinstance(pt, (list, tuple)) and len(pt) >= 2 else None
                elapsed = (time.perf_counter() - t0) * 1000.0
                self.metrics.action_latencies_ms.append(elapsed)
                return LiveStepRecord(
                    step_index=step_idx,
                    tier="cdp",
                    action="click",
                    target=target,
                    point=point,
                    elapsed_ms=elapsed,
                    verified=True,
                    dhash_before=dhash_before,
                    dhash_after=self._last_dhash,
                    summary=f"Clicked '{target}' via Chrome CDP.",
                )
        except UserTakeBackError:
            raise
        except Exception as exc:
            logger.debug("Ignored error in _execute_goal_step: %s", exc)

        self._check_interrupted()

        # Tier 3: Windows UIA direct control match
        try:
            controls = await asyncio.to_thread(self._uia_provider)
            matched = self._match_uia_control(target, controls or [])
            if matched is not None:
                cx, cy = int(matched["center"][0]), int(matched["center"][1])
                rect = matched.get("rect") or [cx - 44, cy - 20, cx + 44, cy + 20]
                rx, ry = int(rect[0]), int(rect[1])
                rw = max(24, int(rect[2]) - rx) if len(rect) >= 4 else 88
                rh = max(20, int(rect[3]) - ry) if len(rect) >= 4 else 40
                self._emit(
                    "live.intent",
                    {
                        "x": rx,
                        "y": ry,
                        "w": rw,
                        "h": rh,
                        "cx": cx,
                        "cy": cy,
                        "label": str(matched.get("name") or target),
                        "tier": "uia",
                        "action": "click",
                        "tone": "sky",
                    },
                )
                self._check_interrupted()
                if self._steer_generation != gen_at_start:
                    raise asyncio.CancelledError("steered_mid_step")
                if not self.dry_run:
                    await asyncio.to_thread(self._click_executor, cx, cy)
                    self._guard.update_expected_pos((cx, cy))
                self._check_interrupted()
                post = await self._poll_frame_delta() or {}
                dhash_after = post.get("dhash", self._last_dhash)
                verified = self.dry_run or (dhash_before is None) or (dhash_after != dhash_before) or bool(post.get("changed"))
                self.metrics.record_tier_hit("uia")
                elapsed = (time.perf_counter() - t0) * 1000.0
                self.metrics.action_latencies_ms.append(elapsed)
                return LiveStepRecord(
                    step_index=step_idx,
                    tier="uia",
                    action="click",
                    target=str(matched.get("name") or target),
                    point=(cx, cy),
                    elapsed_ms=elapsed,
                    verified=bool(verified),
                    dhash_before=dhash_before,
                    dhash_after=dhash_after,
                    summary=f"Clicked '{matched.get('name') or target}' via UIA.",
                )
        except (UserTakeBackError, asyncio.CancelledError):
            raise
        except Exception as exc:
            logger.debug("Ignored error in _execute_goal_step: %s", exc)

        self._check_interrupted()

        # Tier 4: Native WinRT OCR match
        try:
            ocr_cands = await asyncio.to_thread(self._ocr_provider, target, frame)
            if ocr_cands:
                top = ocr_cands[0]
                cx, cy = int(top["center"][0]), int(top["center"][1])
                self._emit(
                    "live.intent",
                    {
                        "x": cx - 44,
                        "y": cy - 18,
                        "w": 88,
                        "h": 36,
                        "cx": cx,
                        "cy": cy,
                        "label": str(top.get("label") or target),
                        "tier": "ocr",
                        "action": "click",
                        "tone": "amber",
                    },
                )
                self._check_interrupted()
                if self._steer_generation != gen_at_start:
                    raise asyncio.CancelledError("steered_mid_step")
                if not self.dry_run:
                    await asyncio.to_thread(self._click_executor, cx, cy)
                    self._guard.update_expected_pos((cx, cy))
                self._check_interrupted()
                post = await self._poll_frame_delta() or {}
                dhash_after = post.get("dhash", self._last_dhash)
                verified = self.dry_run or (dhash_before is None) or (dhash_after != dhash_before) or bool(post.get("changed"))
                self.metrics.record_tier_hit("ocr")
                elapsed = (time.perf_counter() - t0) * 1000.0
                self.metrics.action_latencies_ms.append(elapsed)
                return LiveStepRecord(
                    step_index=step_idx,
                    tier="ocr",
                    action="click",
                    target=str(top.get("label") or target),
                    point=(cx, cy),
                    elapsed_ms=elapsed,
                    verified=bool(verified),
                    dhash_before=dhash_before,
                    dhash_after=dhash_after,
                    summary=f"Clicked '{top.get('label') or target}' via OCR.",
                )
        except (UserTakeBackError, asyncio.CancelledError):
            raise
        except Exception as exc:
            logger.debug("Ignored error in _execute_goal_step: %s", exc)

        # Tier 5: VLM visual grounding fallback (optional)
        if self.allow_vlm:
            self._check_interrupted()
            vlm_task = asyncio.create_task(self._vlm_executor(target, self.dry_run))
            self._active_vlm_task = vlm_task
            try:
                vlm_res = await vlm_task
            finally:
                if self._active_vlm_task is vlm_task:
                    self._active_vlm_task = None
            if isinstance(vlm_res, dict) and vlm_res.get("ok"):
                self.metrics.record_tier_hit("vlm")
                pt = vlm_res.get("point")
                point = (int(pt[0]), int(pt[1])) if isinstance(pt, (list, tuple)) and len(pt) >= 2 else None
                if point is not None:
                    self._emit(
                        "live.intent",
                        {
                            "x": point[0] - 44,
                            "y": point[1] - 18,
                            "w": 88,
                            "h": 36,
                            "cx": point[0],
                            "cy": point[1],
                            "label": target,
                            "tier": "vlm",
                            "action": "click",
                            "tone": "violet",
                        },
                    )
                elapsed = (time.perf_counter() - t0) * 1000.0
                self.metrics.action_latencies_ms.append(elapsed)
                return LiveStepRecord(
                    step_index=step_idx,
                    tier="vlm",
                    action="click",
                    target=target,
                    point=point,
                    elapsed_ms=elapsed,
                    verified=True,
                    dhash_before=dhash_before,
                    dhash_after=self._last_dhash,
                    summary=str(vlm_res.get("summary") or f"Clicked '{target}' via VLM."),
                )

        elapsed = (time.perf_counter() - t0) * 1000.0
        return LiveStepRecord(
            step_index=step_idx,
            tier="none",
            action="noop",
            target=target,
            elapsed_ms=elapsed,
            verified=False,
            dhash_before=dhash_before,
            dhash_after=self._last_dhash,
            error="target_not_found",
        )

    async def run_until_done(self) -> Dict[str, Any]:
        with self._lock:
            self.state = "running"
            if self._steer_event is None:
                self._steer_event = asyncio.Event()

        self._guard.begin_session(on_take_back=self._on_guard_takeback)
        self._emit("live.session_state", {"state": "running"})

        try:
            for step_idx in range(self.max_steps):
                if self._stop_requested:
                    break
                self._check_interrupted()

                with self._lock:
                    goal = self._goal_queue.pop(0) if self._goal_queue else None
                    self._active_goal = goal

                if goal is None:
                    break

                try:
                    rec = await self._execute_goal_step(goal, step_idx)
                except asyncio.CancelledError:
                    # Steered mid-step: continue loop immediately with new queued goal
                    if self._stop_requested:
                        break
                    continue

                with self._lock:
                    self.steps.append(rec)
                    self._active_goal = None

                self._emit("live.step", rec.to_dict())

                # Brief yield between goals, immediately woken by steer()
                with self._lock:
                    has_more = bool(self._goal_queue)
                if not has_more:
                    if self._steer_event is not None:
                        self._steer_event.clear()
                        try:
                            await asyncio.wait_for(self._steer_event.wait(), timeout=self.frame_interval_s)
                        except asyncio.TimeoutError:
                            pass
                    with self._lock:
                        if not self._goal_queue:
                            break
        except UserTakeBackError as exc:
            if self.state != "taken_back":
                self._on_guard_takeback(str(exc) or "user_take_back")
        except Exception as exc:
            with self._lock:
                self.state = "error"
                self._stop_reason = str(exc)
            self._emit("live.session_state", {"state": "error", "reason": str(exc)})
        finally:
            try:
                self._guard.end_session()
            except Exception as exc:
                logger.debug("Ignored error in run_until_done: %s", exc)
            with self._lock:
                if self.state == "running":
                    self.state = "stopped" if self._stop_requested else "completed"
                self._ended_at = time.time()
            self._emit("live.session_state", {"state": self.state, "reason": self._stop_reason})

        return self.status_dict()


class LiveSessionManager:
    """Tracks active and recent LiveComputerUseSession instances by session_id and account."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._sessions: Dict[str, LiveComputerUseSession] = {}
        self._account_active: Dict[str, str] = {}

    async def start_session(
        self,
        instruction: str,
        *,
        account_id: Optional[str] = None,
        dry_run: bool = False,
        allow_vlm: bool = False,
        max_steps: int = 20,
        frame_interval_ms: int = 60,
        emit_callback: Optional[Callable[[str, Dict[str, Any]], None]] = None,
        **session_kwargs: Any,
    ) -> LiveComputerUseSession:
        acc_key = str(account_id or "default")
        with self._lock:
            prev_id = self._account_active.get(acc_key)
            if prev_id and prev_id in self._sessions:
                prev = self._sessions[prev_id]
                if prev.state == "running":
                    prev.stop(reason="superseded_by_new_session")

        sess = LiveComputerUseSession(
            account_id=acc_key,
            dry_run=dry_run,
            allow_vlm=allow_vlm,
            max_steps=max_steps,
            frame_interval_ms=frame_interval_ms,
            emit_callback=emit_callback,
            **session_kwargs,
        )
        with self._lock:
            if len(self._sessions) >= 16:
                oldest = next(iter(self._sessions))
                self._sessions.pop(oldest, None)
            self._sessions[sess.session_id] = sess
            self._account_active[acc_key] = sess.session_id

        await sess.start(instruction)
        return sess

    def get_session(self, session_id: str) -> Optional[LiveComputerUseSession]:
        with self._lock:
            return self._sessions.get((session_id or "").strip())

    def get_active_session_for_account(self, account_id: Optional[str]) -> Optional[LiveComputerUseSession]:
        acc_key = str(account_id or "default")
        with self._lock:
            sid = self._account_active.get(acc_key)
            if not sid:
                return None
            sess = self._sessions.get(sid)
            if sess is not None and sess.state == "running":
                return sess
            return None

    def steer_session(self, session_id: str, instruction: str, *, interrupt: bool = True) -> Dict[str, Any]:
        sess = self.get_session(session_id)
        if sess is None:
            return {"ok": False, "error": "session_not_found"}
        return sess.steer(instruction, interrupt=interrupt)

    def steer_active_for_account(
        self, account_id: Optional[str], instruction: str, *, interrupt: bool = True
    ) -> Optional[Dict[str, Any]]:
        sess = self.get_active_session_for_account(account_id)
        if sess is None:
            return None
        return sess.steer(instruction, interrupt=interrupt)

    def stop_session(self, session_id: Optional[str] = None, *, account_id: Optional[str] = None) -> Dict[str, Any]:
        sess = (
            self.get_session(session_id)
            if session_id
            else self.get_active_session_for_account(account_id)
        )
        if sess is None:
            return {"ok": False, "error": "session_not_found"}
        return sess.stop(reason="stopped_by_api")

    def get_status(self, session_id: Optional[str] = None, *, account_id: Optional[str] = None) -> Dict[str, Any]:
        if session_id:
            sess = self.get_session(session_id)
            if sess is None:
                return {"ok": False, "error": "session_not_found"}
            return {"ok": True, **sess.status_dict()}
        acc_key = str(account_id or "default")
        with self._lock:
            sid = self._account_active.get(acc_key)
            sess = self._sessions.get(sid) if sid else None
        if sess is None:
            return {"ok": True, "state": "idle", "steps": [], "metrics": LiveSessionMetrics().to_dict()}
        return {"ok": True, **sess.status_dict()}


_LIVE_MANAGER: Optional[LiveSessionManager] = None


def get_live_session_manager() -> LiveSessionManager:
    global _LIVE_MANAGER
    if _LIVE_MANAGER is None:
        _LIVE_MANAGER = LiveSessionManager()
    return _LIVE_MANAGER
