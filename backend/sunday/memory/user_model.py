"""Dialectic cross-session user model and memory persistence nudges."""

from __future__ import annotations

import threading
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional


class DialecticUserModel:
    """Maintains evolving, evidence-scored user attributes across sessions."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._profiles: Dict[str, Dict[str, Any]] = {}

    def _ensure_profile_locked(self, account_id: str) -> Dict[str, Any]:
        acc = str(account_id or "default").strip()
        if acc not in self._profiles:
            self._profiles[acc] = {
                "account_id": acc,
                "expertise": {},
                "preferences": {},
                "active_projects": {},
                "workflow_patterns": {},
                "dialectic_notes": [],
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }
        return self._profiles[acc]

    def get_profile(self, account_id: str) -> Dict[str, Any]:
        with self._lock:
            prof = self._ensure_profile_locked(account_id)
            return {
                "account_id": prof["account_id"],
                "expertise": dict(prof["expertise"]),
                "preferences": dict(prof["preferences"]),
                "active_projects": dict(prof["active_projects"]),
                "workflow_patterns": dict(prof["workflow_patterns"]),
                "dialectic_notes": list(prof["dialectic_notes"]),
                "updated_at": prof["updated_at"],
            }

    def record_signal(
        self,
        account_id: str,
        *,
        category: str,
        key: str,
        value: Any = True,
        note: Optional[str] = None,
    ) -> Dict[str, Any]:
        cat = category.strip().lower()
        if cat not in {"expertise", "preferences", "active_projects", "workflow_patterns"}:
            raise ValueError(f"Unsupported user model category: {category}")
        clean_key = key.strip()
        if not clean_key:
            raise ValueError("key must be non-empty")
        now = datetime.now(timezone.utc).isoformat()
        with self._lock:
            prof = self._ensure_profile_locked(account_id)
            bucket = prof[cat]
            entry = bucket.get(clean_key) or {"value": value, "evidence_count": 0, "confidence": 0.5}
            entry["value"] = value
            entry["evidence_count"] = int(entry.get("evidence_count", 0)) + 1
            entry["confidence"] = round(min(0.99, 0.5 + 0.1 * entry["evidence_count"]), 2)
            entry["last_seen"] = now
            bucket[clean_key] = entry
            if note and note.strip():
                prof["dialectic_notes"].append({"note": note.strip(), "timestamp": now})
                prof["dialectic_notes"] = prof["dialectic_notes"][-30:]
            prof["updated_at"] = now
        return self.get_profile(account_id)

    @staticmethod
    def generate_memory_nudges(recent_turns: List[str]) -> List[Dict[str, str]]:
        """Inspect recent user turns and suggest durable memory / preference updates."""
        nudges: List[Dict[str, str]] = []
        seen: set[str] = set()
        for raw in recent_turns:
            text = (raw or "").strip()
            low = text.lower()
            if not text:
                continue
            if any(p in low for p in ("always ", "prefer ", "never ", "don't ", "use ")) and "pref" not in seen:
                seen.add("pref")
                nudges.append(
                    {
                        "category": "preferences",
                        "suggestion": f"Persist user preference: {text[:140]}",
                        "reason": "Explicit preference or constraint detected in recent turn",
                    }
                )
            if any(p in low for p in ("project", "repo", "worktree", "deploy", "pipeline")) and "proj" not in seen:
                seen.add("proj")
                nudges.append(
                    {
                        "category": "active_projects",
                        "suggestion": f"Track active project context: {text[:140]}",
                        "reason": "Project/workflow entity referenced across session",
                    }
                )
        return nudges


_user_model_singleton: Optional[DialecticUserModel] = None
_user_model_lock = threading.Lock()


def get_dialectic_user_model() -> DialecticUserModel:
    global _user_model_singleton
    with _user_model_lock:
        if _user_model_singleton is None:
            _user_model_singleton = DialecticUserModel()
        return _user_model_singleton
