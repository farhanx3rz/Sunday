"""Interactive guided-walkthrough controller: arms target rings, detects user clicks/screen changes, and prefetches next steps."""

from __future__ import annotations

from dataclasses import dataclass, field
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple
import logging
logger = logging.getLogger(__name__)


@dataclass
class GuidedStep:
    step_index: int
    label: str
    rect: Tuple[int, int, int, int]  # x, y, w, h
    instruction: str = ""
    tone: str = "sky"
    completed: bool = False


@dataclass
class GuidedSession:
    session_id: str
    steps: List[GuidedStep] = field(default_factory=list)
    current_index: int = 0
    active: bool = True
    armed_at: float = field(default_factory=time.time)
    last_dhash: Optional[int] = None


class GuidedWalkthroughController:
    """Manages multi-step non-destructive visual teaching walkthroughs."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._sessions: Dict[str, GuidedSession] = {}
        self._emit_cb: Optional[Callable[[str, Dict[str, Any]], None]] = None
        self._prefetch_cb: Optional[Callable[[str, GuidedStep], None]] = None

    def start_session(
        self,
        session_id: str,
        steps: List[Dict[str, Any]],
        *,
        emit_callback: Optional[Callable[[str, Dict[str, Any]], None]] = None,
        prefetch_callback: Optional[Callable[[str, GuidedStep], None]] = None,
    ) -> Dict[str, Any]:
        sid = (session_id or "default").strip() or "default"
        parsed_steps: List[GuidedStep] = []
        for idx, raw in enumerate(steps or []):
            r = raw.get("rect") or [raw.get("x", 0), raw.get("y", 0), raw.get("w", 90), raw.get("h", 44)]
            rect = (int(r[0]), int(r[1]), max(16, int(r[2])), max(16, int(r[3])))
            parsed_steps.append(
                GuidedStep(
                    step_index=idx,
                    label=str(raw.get("label") or f"Step {idx + 1}"),
                    rect=rect,
                    instruction=str(raw.get("instruction") or ""),
                    tone=str(raw.get("tone") or "sky"),
                )
            )

        with self._lock:
            if emit_callback is not None:
                self._emit_cb = emit_callback
            if prefetch_callback is not None:
                self._prefetch_cb = prefetch_callback
            sess = GuidedSession(session_id=sid, steps=parsed_steps, current_index=0, active=bool(parsed_steps))
            self._sessions[sid] = sess

        if parsed_steps:
            return self.arm_current_step(sid)
        return {"session_id": sid, "active": False, "steps_total": 0}

    def arm_current_step(self, session_id: str) -> Dict[str, Any]:
        sid = (session_id or "default").strip() or "default"
        with self._lock:
            sess = self._sessions.get(sid)
            if not sess or not sess.active or sess.current_index >= len(sess.steps):
                return {"session_id": sid, "active": False, "completed": True}
            step = sess.steps[sess.current_index]
            next_step = sess.steps[sess.current_index + 1] if sess.current_index + 1 < len(sess.steps) else None
            total = len(sess.steps)
            sess.armed_at = time.time()
            emit_cb = self._emit_cb
            prefetch_cb = self._prefetch_cb

        x, y, w, h = step.rect
        payload = {
            "session_id": sid,
            "step_index": step.step_index,
            "steps_total": total,
            "label": step.label,
            "instruction": step.instruction,
            "rect": [x, y, w, h],
            "tone": step.tone,
            "draw_op": {
                "op": "target",
                "id": f"guided_{step.step_index}",
                "x": x,
                "y": y,
                "w": w,
                "h": h,
                "label": step.label,
                "step": step.step_index + 1,
                "steps_total": total,
                "instruction": step.instruction,
                "tone": step.tone,
                "wait_for_user": True,
            },
        }
        if emit_cb:
            try:
                emit_cb("canvas.guided_step", payload)
            except Exception as exc:
                logger.debug("Ignored error in arm_current_step: %s", exc)
        if next_step is not None and prefetch_cb:
            try:
                prefetch_cb(sid, next_step)
            except Exception as exc:
                logger.debug("Ignored error in arm_current_step: %s", exc)
        return {"session_id": sid, "active": True, **payload}

    def check_step_completed(
        self,
        session_id: str,
        *,
        click_point: Optional[Tuple[int, int]] = None,
        dhash_delta: int = 0,
        pad_px: int = 24,
    ) -> Dict[str, Any]:
        """Advance if the user clicked near the armed target or if the target region visually changed."""
        sid = (session_id or "default").strip() or "default"
        with self._lock:
            sess = self._sessions.get(sid)
            if not sess or not sess.active or sess.current_index >= len(sess.steps):
                return {"advanced": False, "active": False}
            step = sess.steps[sess.current_index]
            x, y, w, h = step.rect

        hit = False
        if click_point is not None:
            cx, cy = int(click_point[0]), int(click_point[1])
            if (x - pad_px) <= cx <= (x + w + pad_px) and (y - pad_px) <= cy <= (y + h + pad_px):
                hit = True
        if dhash_delta >= 8:
            hit = True

        if not hit:
            return {"advanced": False, "active": True, "step_index": step.step_index}
        return self.advance(sid)

    def advance(self, session_id: str) -> Dict[str, Any]:
        sid = (session_id or "default").strip() or "default"
        with self._lock:
            sess = self._sessions.get(sid)
            if not sess or not sess.active:
                return {"advanced": False, "active": False}
            if sess.current_index < len(sess.steps):
                sess.steps[sess.current_index].completed = True
            sess.current_index += 1
            done = sess.current_index >= len(sess.steps)
            if done:
                sess.active = False
            emit_cb = self._emit_cb

        if done:
            if emit_cb:
                try:
                    emit_cb("canvas.guided_complete", {"session_id": sid, "keep_notes": True})
                except Exception as exc:
                    logger.debug("Ignored error in advance: %s", exc)
            return {"advanced": True, "active": False, "completed": True, "session_id": sid}

        nxt = self.arm_current_step(sid)
        nxt["advanced"] = True
        return nxt

    def cancel(self, session_id: str) -> Dict[str, Any]:
        sid = (session_id or "default").strip() or "default"
        with self._lock:
            sess = self._sessions.get(sid)
            had = sess is not None and sess.active
            if sess is not None:
                sess.active = False
            emit_cb = self._emit_cb
        if emit_cb:
            try:
                emit_cb("canvas.guided_cancelled", {"session_id": sid})
            except Exception as exc:
                logger.debug("Ignored error in cancel: %s", exc)
        return {"cancelled": True, "was_active": had, "session_id": sid}

    def status(self, session_id: str = "default") -> Dict[str, Any]:
        sid = (session_id or "default").strip() or "default"
        with self._lock:
            sess = self._sessions.get(sid)
            if not sess:
                return {"session_id": sid, "active": False, "steps_total": 0}
            cur = sess.steps[sess.current_index] if sess.active and sess.current_index < len(sess.steps) else None
            return {
                "session_id": sid,
                "active": sess.active,
                "current_index": sess.current_index,
                "steps_total": len(sess.steps),
                "current_label": cur.label if cur else None,
            }


_CONTROLLER: Optional[GuidedWalkthroughController] = None


def get_guided_walkthrough_controller() -> GuidedWalkthroughController:
    global _CONTROLLER
    if _CONTROLLER is None:
        _CONTROLLER = GuidedWalkthroughController()
    return _CONTROLLER
