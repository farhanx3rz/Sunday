"""OpenClaw-inspired quiet-by-default Heartbeat evaluator & background artifact card formatter."""

from __future__ import annotations

import hashlib
import json
import threading
from typing import Any, Dict, List, Optional


def _canonical_digest(state: Any) -> str:
    raw = json.dumps(state, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


class HeartbeatEvaluator:
    """Evaluates periodic monitor snapshots and suppresses notifications when unchanged (HEARTBEAT_OK)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._last_digests: Dict[str, str] = {}

    def evaluate(self, monitor_id: str, snapshot: Any) -> Dict[str, Any]:
        mid = str(monitor_id).strip() or "default"
        digest = _canonical_digest(snapshot)
        with self._lock:
            prev = self._last_digests.get(mid)
            if prev is None:
                self._last_digests[mid] = digest
                return {"status": "HEARTBEAT_INITIALIZED", "notify": False, "digest": digest, "changed": False}
            if prev == digest:
                return {"status": "HEARTBEAT_OK", "notify": False, "digest": digest, "changed": False}
            self._last_digests[mid] = digest
            return {"status": "STATE_CHANGED", "notify": True, "digest": digest, "previous_digest": prev, "changed": True}


def format_background_artifact_card(
    task_id: str,
    summary: str,
    artifacts: Optional[List[str]] = None,
    *,
    max_summary_chars: int = 320,
) -> Dict[str, Any]:
    """Produce a concise summary + artifact link card for main chat instead of dumping raw tool logs."""
    clean = " ".join(str(summary or "").split())
    if len(clean) > max_summary_chars:
        clean = clean[: max(0, max_summary_chars - 3)].rstrip() + "..."
    return {
        "card_type": "background_task_summary",
        "task_id": str(task_id),
        "summary": clean,
        "artifacts": [str(a) for a in (artifacts or [])[:10]],
    }
