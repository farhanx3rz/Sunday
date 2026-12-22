"""Standing context ledger, recent companion context bridge, and learned how-to workflow store."""

from __future__ import annotations

from collections import deque
from datetime import datetime, timezone
import hashlib
import json
import os
import threading
from typing import Any, Deque, Dict, List, Optional
import logging
logger = logging.getLogger(__name__)


class StandingContextLedger:
    """Tracks SHA-256 fingerprints of injected memory/instruction blocks per conversation to avoid redundant tokens."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._carried: Dict[str, Dict[str, str]] = {}

    def needs_carrying(self, conversation_id: str, block_name: str, content: str) -> bool:
        text = (content or "").strip()
        if not text:
            return False
        cid = (conversation_id or "default").strip() or "default"
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
        with self._lock:
            conv_map = self._carried.setdefault(cid, {})
            if conv_map.get(block_name) == digest:
                return False
            conv_map[block_name] = digest
            return True

    def forget(self, conversation_id: str) -> None:
        cid = (conversation_id or "default").strip() or "default"
        with self._lock:
            self._carried.pop(cid, None)


class CompanionContextBridge:
    """Rolling ring buffer bridging recent fast voice/chat turns into background 9-stage /tasks."""

    def __init__(self, *, max_turns_per_account: int = 8) -> None:
        self._lock = threading.RLock()
        self._max_turns = max_turns_per_account
        self._turns: Dict[str, Deque[Dict[str, str]]] = {}

    def record_turn(
        self,
        account_id: str,
        user_text: str,
        assistant_text: str,
        *,
        window_title: str = "",
    ) -> None:
        acc = str(account_id or "default").strip() or "default"
        u = " ".join((user_text or "").split())[:500]
        a = " ".join((assistant_text or "").split())[:500]
        if not u and not a:
            return
        with self._lock:
            buf = self._turns.setdefault(acc, deque(maxlen=self._max_turns))
            buf.append(
                {
                    "user": u,
                    "assistant": a,
                    "window": (window_title or "")[:100],
                    "ts": datetime.now(timezone.utc).isoformat(),
                }
            )

    def get_recent_turns(self, account_id: str) -> List[Dict[str, str]]:
        acc = str(account_id or "default").strip() or "default"
        with self._lock:
            return list(self._turns.get(acc, ()))

    def format_recent_context(self, account_id: str) -> str:
        turns = self.get_recent_turns(account_id)
        if not turns:
            return ""
        lines = ["<RECENT_COMPANION_CONTEXT>"]
        for t in turns[-6:]:
            win = f" [{t['window']}]" if t.get("window") else ""
            if t.get("user"):
                lines.append(f"User{win}: {t['user']}")
            if t.get("assistant"):
                lines.append(f"Sunday: {t['assistant']}")
        lines.append("</RECENT_COMPANION_CONTEXT>")
        return "\n".join(lines)


class LearnedHowToStore:
    """Stores compact procedural workflow preferences ('how I like X done') across sessions."""

    def __init__(self, store_path: Optional[str] = None) -> None:
        self._lock = threading.RLock()
        self._explicit_path = store_path
        self._items: Dict[str, Dict[str, Any]] = {}
        self._loaded = False

    def _active_path(self) -> Optional[str]:
        if self._explicit_path:
            return self._explicit_path
        if os.environ.get("PYTEST_CURRENT_TEST"):
            return None
        return os.path.join(os.getcwd(), "sunday_learned_howtos.json")

    def _ensure_loaded_locked(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        path = self._active_path()
        if not path or not os.path.exists(path):
            return
        try:
            with open(path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
            if isinstance(data, dict):
                self._items = data
        except Exception as exc:
            logger.debug("Ignored error in _ensure_loaded_locked: %s", exc)

    def _save_locked(self) -> None:
        path = self._active_path()
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(self._items, handle, indent=2)
        except Exception as exc:
            logger.debug("Ignored error in _save_locked: %s", exc)

    def record(self, topic: str, instructions: str, *, tags: Optional[List[str]] = None) -> Dict[str, Any]:
        clean_topic = " ".join((topic or "").split()).strip()
        clean_inst = " ".join((instructions or "").split()).strip()
        if not clean_topic or not clean_inst:
            raise ValueError("topic and instructions are required")
        key = clean_topic.lower()
        now = datetime.now(timezone.utc).isoformat()
        with self._lock:
            self._ensure_loaded_locked()
            existing = self._items.get(key)
            uses = int(existing.get("uses", 0)) + 1 if existing else 1
            entry = {
                "topic": clean_topic,
                "instructions": clean_inst,
                "tags": [str(t).strip().lower() for t in (tags or []) if str(t).strip()],
                "uses": uses,
                "updated_at": now,
            }
            self._items[key] = entry
            self._save_locked()
            return dict(entry)

    def list_all(self) -> List[Dict[str, Any]]:
        with self._lock:
            self._ensure_loaded_locked()
            return [dict(v) for v in self._items.values()]

    def match(self, query: str, *, limit: int = 3) -> List[Dict[str, Any]]:
        tokens = {tok for tok in (query or "").lower().split() if len(tok) >= 3}
        with self._lock:
            self._ensure_loaded_locked()
            if not self._items:
                return []
            scored: List[tuple[int, Dict[str, Any]]] = []
            for entry in self._items.values():
                hay = f"{entry.get('topic', '')} {entry.get('instructions', '')} {' '.join(entry.get('tags') or [])}".lower()
                overlap = sum(1 for t in tokens if t in hay)
                if overlap > 0 or not tokens:
                    scored.append((overlap, dict(entry)))
            scored.sort(key=lambda pair: (-pair[0], -int(pair[1].get("uses", 0))))
            return [item for _, item in scored[:limit]]

    def format_prompt_section(self, query: str) -> str:
        matches = self.match(query, limit=3)
        if not matches:
            return ""
        lines = ["<LEARNED_HOW_TOS>"]
        for m in matches:
            lines.append(f"- {m['topic']}: {m['instructions']}")
        lines.append("</LEARNED_HOW_TOS>")
        return "\n".join(lines)


_LEDGER: Optional[StandingContextLedger] = None
_BRIDGE: Optional[CompanionContextBridge] = None
_HOWTOS: Optional[LearnedHowToStore] = None


def get_standing_context_ledger() -> StandingContextLedger:
    global _LEDGER
    if _LEDGER is None:
        _LEDGER = StandingContextLedger()
    return _LEDGER


def get_companion_context_bridge() -> CompanionContextBridge:
    global _BRIDGE
    if _BRIDGE is None:
        _BRIDGE = CompanionContextBridge()
    return _BRIDGE


def get_learned_howtos() -> LearnedHowToStore:
    global _HOWTOS
    if _HOWTOS is None:
        _HOWTOS = LearnedHowToStore()
    return _HOWTOS
