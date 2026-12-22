"""5-second local OCR background screen watcher (zero-LLM polling)."""

from __future__ import annotations

from dataclasses import dataclass, field
import os
import re
import sys
import threading
import time
from typing import Any, Callable, Dict, List, Optional
from uuid import uuid4
import logging
logger = logging.getLogger(__name__)


_STOP_WATCH_RE = re.compile(
    r"^\s*(?:stop|cancel|clear|end)\s+(?:watching|watch(?:es)?|all\s+watches)(?:\s+(?:the\s+)?(?:screen|page|window|tab|it|that))?[.!?]*$",
    re.IGNORECASE,
)
_LIST_WATCH_RE = re.compile(
    r"^\s*(?:what\s+are\s+you\s+watching|list\s+watches|active\s+watches|show\s+watches)[.!?]*$",
    re.IGNORECASE,
)
_START_WATCH_RE = re.compile(
    r"^\s*(?:"
    r"watch\s+(?:this|the|my)?\s*(?:page|screen|window|tab|download|build|process)?\s*(?:until|for)\s+(?:it\s+(?:says|shows)\s+)?(.+?)"
    r"|(?:tell|notify|alert|let)\s+me\s+(?:know\s+)?when\s+(?:the\s+|this\s+|it\s+)?(.+?)"
    r")\s*$",
    re.IGNORECASE,
)
_FOLLOW_UP_SPLIT_RE = re.compile(r"\s+(?:and\s+then|then)\s+", re.IGNORECASE)
_UNSAFE_FOLLOW_UP_RE = re.compile(
    r"\b(?:delete|remove|rm|rmdir|del|format|shutdown|reboot|restart|lock|close|quit|exit|kill|send|run_command)\b",
    re.IGNORECASE,
)


def parse_watch_request(text: str) -> Optional[Dict[str, Any]]:
    """Parse watch start, list, and stop commands."""
    raw = (text or "").strip()
    if not raw:
        return None
    if _STOP_WATCH_RE.match(raw):
        return {"action": "stop"}
    if _LIST_WATCH_RE.match(raw):
        return {"action": "list"}

    m = _START_WATCH_RE.match(raw)
    if not m:
        return None
    body = (m.group(1) or m.group(2) or "").strip(" .,!?:;\"'")
    if not body:
        return None

    follow_up = ""
    parts = _FOLLOW_UP_SPLIT_RE.split(body, maxsplit=1)
    if len(parts) == 2 and parts[0].strip() and parts[1].strip():
        body = parts[0].strip(" .,!?:;\"'")
        follow_up = parts[1].strip(" .,!?:;\"'")

    # Strip leading filler like "the download is done" -> keep meaningful words intact
    phrase = re.sub(r"^(?:it\s+(?:says|shows)\s+)", "", body, flags=re.IGNORECASE).strip()
    if not phrase:
        return None
    return {
        "action": "start",
        "target_phrase": phrase,
        "follow_up": follow_up,
    }


def _ocr_matches_phrase(ocr_text: str, target_phrase: str) -> bool:
    low_ocr = re.sub(r"\s+", " ", (ocr_text or "").lower()).strip()
    low_target = re.sub(r"\s+", " ", (target_phrase or "").lower()).strip()
    if not low_ocr or not low_target:
        return False
    if low_target in low_ocr:
        return True
    stop = {"the", "a", "an", "is", "are", "was", "to", "it", "says", "shows", "done", "ready"}
    words = [w for w in re.findall(r"[a-z0-9]+", low_target) if w not in stop]
    if not words:
        words = re.findall(r"[a-z0-9]+", low_target)
    if not words:
        return False
    return all(re.search(rf"\b{re.escape(w)}\b", low_ocr) for w in words)


@dataclass
class WatchJob:
    id: str
    target_phrase: str
    window_title: str = ""
    hwnd: int = 0
    follow_up: str = ""
    poll_interval_s: float = 5.0
    max_duration_s: float = 1800.0
    started_at: float = field(default_factory=time.time)
    last_checked_at: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "target_phrase": self.target_phrase,
            "window_title": self.window_title,
            "follow_up": self.follow_up,
            "poll_interval_s": self.poll_interval_s,
            "started_at": self.started_at,
        }


class ScreenWatcherManager:
    """Manages 5-second local OCR watches without calling any LLM."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._jobs: Dict[str, WatchJob] = {}
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def _ensure_thread(self) -> None:
        if "pytest" in sys.modules or os.environ.get("PYTEST_CURRENT_TEST"):
            return
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._thread = threading.Thread(target=self._poll_loop, name="sunday-screen-watcher", daemon=True)
            self._thread.start()

    def start_watch(
        self,
        target_phrase: str,
        *,
        window_title: str = "",
        hwnd: int = 0,
        follow_up: str = "",
        poll_interval_s: float = 5.0,
        max_duration_s: float = 1800.0,
        start_thread: bool = True,
    ) -> Dict[str, Any]:
        clean_phrase = (target_phrase or "").strip()
        if not window_title and sys.platform == "win32" and not ("pytest" in sys.modules or os.environ.get("PYTEST_CURRENT_TEST")):
            try:
                from sunday.desktop.fast_actor import _foreground_window_meta

                meta = _foreground_window_meta()
                window_title = str(meta.get("title") or "")
                hwnd = int(meta.get("hwnd") or 0)
            except Exception as exc:
                logger.debug("Ignored error in start_watch: %s", exc)
        job = WatchJob(
            id=uuid4().hex[:10],
            target_phrase=clean_phrase,
            window_title=window_title,
            hwnd=hwnd,
            follow_up=(follow_up or "").strip(),
            poll_interval_s=max(1.0, float(poll_interval_s)),
            max_duration_s=max(10.0, float(max_duration_s)),
        )
        with self._lock:
            if len(self._jobs) >= 8:
                oldest = next(iter(self._jobs))
                self._jobs.pop(oldest, None)
            self._jobs[job.id] = job
        if start_thread:
            self._ensure_thread()
        return job.to_dict()

    def stop_all(self) -> int:
        with self._lock:
            count = len(self._jobs)
            self._jobs.clear()
        return count

    def list_watches(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [j.to_dict() for j in self._jobs.values()]

    @staticmethod
    def _default_ocr_reader(_job: WatchJob) -> str:
        from sunday.desktop.fast_actor import capture_fast_screen_context, extract_screen_ocr_items

        ctx = capture_fast_screen_context(include_screenshot_b64=True, include_controls=False)
        b64 = str(ctx.get("screenshot_b64") or "")
        if not b64:
            return ""
        items = extract_screen_ocr_items(
            b64,
            int(ctx.get("image_width") or 1280),
            int(ctx.get("image_height") or 720),
        )
        return " ".join(str(getattr(it, "text", "") or "").strip() for it in items if getattr(it, "text", None))

    def poll_once(
        self,
        *,
        ocr_reader: Optional[Callable[[WatchJob], str]] = None,
        now_ts: Optional[float] = None,
    ) -> List[Dict[str, Any]]:
        """Check due watch jobs once using local OCR only."""
        now = time.time() if now_ts is None else now_ts
        reader = ocr_reader or self._default_ocr_reader
        with self._lock:
            snapshot = list(self._jobs.values())

        triggered: List[Dict[str, Any]] = []
        for job in snapshot:
            if (now - job.started_at) > job.max_duration_s:
                with self._lock:
                    self._jobs.pop(job.id, None)
                continue
            if job.last_checked_at and (now - job.last_checked_at) < job.poll_interval_s:
                continue
            with self._lock:
                if job.id in self._jobs:
                    self._jobs[job.id].last_checked_at = now
            try:
                ocr_text = reader(job) or ""
            except Exception:
                continue
            if not _ocr_matches_phrase(ocr_text, job.target_phrase):
                continue

            with self._lock:
                self._jobs.pop(job.id, None)

            follow_up_summary = ""
            if job.follow_up and not _UNSAFE_FOLLOW_UP_RE.search(job.follow_up):
                try:
                    from sunday.desktop.fast_actor import execute_fast_screen_command

                    probe = execute_fast_screen_command(job.follow_up, dry_run=True)
                    if probe.get("handled_fast"):
                        res = execute_fast_screen_command(job.follow_up, dry_run=False)
                        follow_up_summary = str(res.get("summary") or "")
                except Exception as exc:
                    logger.debug("Ignored error in poll_once: %s", exc)

            note = f"Watch matched: '{job.target_phrase}'."
            if follow_up_summary:
                note = f"{note} {follow_up_summary}"
            try:
                from sunday.desktop.fast_actor import get_host_wake_monitor

                mon = get_host_wake_monitor()
                mon.push_step(f"Watch matched: {job.target_phrase}")
                mon.activate_listening(10.0, conversation_active=True)
                is_test = "pytest" in sys.modules or bool(os.environ.get("PYTEST_CURRENT_TEST"))
                if not is_test and sys.platform == "win32":
                    mon.speak_text(note, extend_awake=True)
            except Exception as exc:
                logger.debug("Ignored error in poll_once: %s", exc)

            triggered.append({
                "id": job.id,
                "target_phrase": job.target_phrase,
                "follow_up": job.follow_up,
                "follow_up_summary": follow_up_summary,
                "notification": note,
            })
        return triggered

    def _poll_loop(self) -> None:
        while not self._stop_event.is_set():
            with self._lock:
                has_jobs = bool(self._jobs)
            if has_jobs:
                self.poll_once()
            self._stop_event.wait(1.0)


_screen_watcher: Optional[ScreenWatcherManager] = None


def get_screen_watcher() -> ScreenWatcherManager:
    global _screen_watcher
    if _screen_watcher is None:
        _screen_watcher = ScreenWatcherManager()
    return _screen_watcher
