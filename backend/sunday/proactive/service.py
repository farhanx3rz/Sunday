"""Proactive foreground tracker, Morning Deck card generator, and calendar/schedule countdowns."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import threading
from typing import Any, Dict, List, Optional
import uuid


@dataclass
class ProactiveCard:
    id: str
    kind: str  # morning_brief | meeting_countdown | app_suggestion | routine_result
    title: str
    summary: str
    suggested_prompt: str = ""
    app_name: str = ""
    created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    dismissed: bool = False
    accepted: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class ProactiveCoordinator:
    """Generates non-intrusive Morning Deck suggestions and foreground-aware nudges locally."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._cards: Dict[str, List[ProactiveCard]] = {}
        self._last_foreground: Dict[str, str] = {}
        self._upcoming_meetings: List[Dict[str, Any]] = []

    def record_foreground_app(
        self,
        account_id: str,
        app_name: str,
        window_title: str = "",
    ) -> Optional[Dict[str, Any]]:
        acc = str(account_id or "default").strip() or "default"
        clean_app = (app_name or "").strip()
        if not clean_app:
            return None
        with self._lock:
            prev = self._last_foreground.get(acc)
            self._last_foreground[acc] = clean_app
            if prev == clean_app:
                return None
            return {"app_name": clean_app, "window_title": (window_title or "")[:120], "changed": True}

    def set_upcoming_meetings(self, meetings: List[Dict[str, Any]]) -> None:
        with self._lock:
            self._upcoming_meetings = list(meetings or [])

    def add_card(
        self,
        account_id: str,
        *,
        kind: str,
        title: str,
        summary: str,
        suggested_prompt: str = "",
        app_name: str = "",
    ) -> ProactiveCard:
        acc = str(account_id or "default").strip() or "default"
        card = ProactiveCard(
            id=f"pc_{uuid.uuid4().hex[:10]}",
            kind=kind,
            title=title,
            summary=summary,
            suggested_prompt=suggested_prompt,
            app_name=app_name,
        )
        with self._lock:
            deck = self._cards.setdefault(acc, [])
            deck.insert(0, card)
            self._cards[acc] = deck[:24]
        return card

    def generate_morning_brief(
        self,
        account_id: str,
        *,
        user_profile: Optional[Dict[str, Any]] = None,
        recent_turns: Optional[List[Dict[str, str]]] = None,
        scheduled_items: Optional[List[Dict[str, Any]]] = None,
        foreground_app: Optional[str] = None,
        foreground_title: Optional[str] = None,
    ) -> ProactiveCard:
        """Synthesize a crisp local-safe Morning Brief card from profile, active app, recent work, and schedules."""
        acc = str(account_id or "default").strip() or "default"
        parts: List[str] = []
        fg_app = (foreground_app or "").strip()
        fg_title = (foreground_title or "").strip()
        if fg_title:
            label = f"{fg_app}: {fg_title[:70]}" if fg_app and fg_app.lower() not in fg_title.lower() else fg_title[:80]
            parts.append(f"Active window: {label}")
        elif fg_app:
            parts.append(f"Active app: {fg_app}")
        if scheduled_items:
            parts.append(f"{len(scheduled_items)} scheduled routine(s) active")
        if recent_turns:
            last_user = next((t.get("user") for t in reversed(recent_turns) if t.get("user")), "")
            if last_user:
                parts.append(f"Last thread: {last_user[:80]}")
        if user_profile:
            projects = list((user_profile.get("active_projects") or {}).keys())[:3]
            if projects:
                parts.append("Focus projects: " + ", ".join(projects))
        if not parts:
            parts.append("Sunday is ready. Click Summarize screen or ask about anything open right now.")

        return self.add_card(
            acc,
            kind="morning_brief",
            title="Live Screen Brief" if (fg_title or fg_app) else "Morning Brief",
            summary=" • ".join(parts),
            suggested_prompt="Summarize what is currently on my screen and what I should focus on next.",
        )

    def get_deck(self, account_id: str, *, scheduled_items: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
        acc = str(account_id or "default").strip() or "default"
        with self._lock:
            active_cards = [c.to_dict() for c in self._cards.get(acc, []) if not c.dismissed]
            meetings = list(self._upcoming_meetings)
            fg = self._last_foreground.get(acc, "")
        return {
            "account_id": acc,
            "foreground_app": fg,
            "cards": active_cards,
            "meetings": meetings,
            "schedules": list(scheduled_items or []),
        }

    def accept_card(self, account_id: str, card_id: str) -> Optional[Dict[str, Any]]:
        acc = str(account_id or "default").strip() or "default"
        with self._lock:
            for c in self._cards.get(acc, []):
                if c.id == card_id:
                    c.accepted = True
                    return c.to_dict()
        return None

    def dismiss_card(self, account_id: str, card_id: str) -> bool:
        acc = str(account_id or "default").strip() or "default"
        with self._lock:
            for c in self._cards.get(acc, []):
                if c.id == card_id:
                    c.dismissed = True
                    return True
        return False


_COORDINATOR: Optional[ProactiveCoordinator] = None


def get_proactive_coordinator() -> ProactiveCoordinator:
    global _COORDINATOR
    if _COORDINATOR is None:
        _COORDINATOR = ProactiveCoordinator()
    return _COORDINATOR
