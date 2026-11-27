"""Speculative LLM execution ('Start Ahead') with transcript commit gating."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import re
import time
from typing import Any, Awaitable, Callable, Dict, Optional


def normalize_speculative_key(text: str) -> str:
    """Normalize a transcript so minor punctuation/casing differences still hit the speculative cache."""
    cleaned = re.sub(r"\s+", " ", (text or "").strip().lower())
    return cleaned.strip(" .,!?:;")


@dataclass
class _SpeculativeJob:
    key: str
    task: asyncio.Task[Any]
    started_at: float


class SpeculativeVoiceEngine:
    """Runs read-only LLM generation ahead on stable partial transcripts and commits or cancels on final STT."""

    def __init__(self, *, max_age_s: float = 20.0) -> None:
        self._jobs: Dict[str, _SpeculativeJob] = {}
        self._max_age_s = max_age_s

    def cancel(self, session_id: str) -> bool:
        sid = (session_id or "voice-orb").strip() or "voice-orb"
        job = self._jobs.pop(sid, None)
        if job is None:
            return False
        if not job.task.done():
            job.task.cancel()
        return True

    def start_ahead(
        self,
        session_id: str,
        partial_text: str,
        coro_factory: Callable[[], Awaitable[Any]],
    ) -> bool:
        """Start a speculative read-only task for `partial_text`; cancels any diverged prior job."""
        sid = (session_id or "voice-orb").strip() or "voice-orb"
        key = normalize_speculative_key(partial_text)
        if not key or len(key.split()) < 2:
            return False

        existing = self._jobs.get(sid)
        if existing is not None:
            if existing.key == key and (time.monotonic() - existing.started_at) < self._max_age_s and not existing.task.cancelled():
                return True
            if not existing.task.done():
                existing.task.cancel()
            self._jobs.pop(sid, None)

        task = asyncio.create_task(coro_factory())
        self._jobs[sid] = _SpeculativeJob(key=key, task=task, started_at=time.monotonic())
        return True

    async def commit_or_cancel(self, session_id: str, final_text: str) -> Optional[Any]:
        """Return speculative result if final_text matches the active speculative key, else cancel and return None."""
        sid = (session_id or "voice-orb").strip() or "voice-orb"
        job = self._jobs.pop(sid, None)
        if job is None:
            return None

        final_key = normalize_speculative_key(final_text)
        if not final_key or job.key != final_key or (time.monotonic() - job.started_at) > self._max_age_s:
            if not job.task.done():
                job.task.cancel()
            return None

        try:
            return await job.task
        except asyncio.CancelledError:
            return None
        except Exception:
            return None

    def has_pending(self, session_id: str) -> bool:
        sid = (session_id or "voice-orb").strip() or "voice-orb"
        job = self._jobs.get(sid)
        return bool(job is not None and not job.task.cancelled())


_speculative_engine: Optional[SpeculativeVoiceEngine] = None


def get_speculative_engine() -> SpeculativeVoiceEngine:
    global _speculative_engine
    if _speculative_engine is None:
        _speculative_engine = SpeculativeVoiceEngine()
    return _speculative_engine
