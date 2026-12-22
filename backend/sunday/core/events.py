"""Internal event definitions and event publishing for Sunday Core."""

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Callable, Dict, List, Optional
from uuid import UUID
import logging
logger = logging.getLogger(__name__)


class EventType(str, Enum):
    """Canonical event types emitted by Sunday Core."""

    TASK_CREATED = "task.created"
    TASK_PLANNED = "task.planned"
    TASK_APPROVAL_REQUESTED = "task.approval_requested"
    TASK_APPROVED = "task.approved"
    TASK_REJECTED = "task.rejected"
    TASK_QUEUED = "task.queued"
    TASK_STARTED = "task.started"
    TASK_PROGRESS = "task.progress"
    TASK_VERIFYING = "task.verifying"
    TASK_COMPLETED = "task.completed"
    TASK_FAILED = "task.failed"
    TASK_CANCELLED = "task.cancelled"
    TASK_PAUSED = "task.paused"
    TASK_RESUMED = "task.resumed"
    TASK_INTERRUPTED = "task.interrupted"
    MODE_CHANGED = "system.mode_changed"
    OFFLINE_LOCK_CHANGED = "system.offline_lock_changed"
    ERROR = "system.error"
    SCHEDULE_CREATED = "schedule.created"
    SCHEDULE_TRIGGERED = "schedule.triggered"
    SCHEDULE_SKIPPED = "schedule.skipped"
    SCHEDULE_DEFERRED = "schedule.deferred"
    SCHEDULE_FAILED = "schedule.failed"
    SCHEDULE_CANCELLED = "schedule.cancelled"
    SKILL_REGISTERED = "skill.registered"
    SKILL_APPROVED = "skill.approved"
    SKILL_ENABLED = "skill.enabled"
    SKILL_DISABLED = "skill.disabled"
    SKILL_REVOKED = "skill.revoked"
    SKILL_EXECUTED = "skill.executed"


@dataclass
class Event:
    """A structured event emitted within Sunday."""

    type: EventType
    task_id: Optional[UUID] = None
    payload: Dict[str, Any] = field(default_factory=dict)
    timestamp: datetime = field(default_factory=lambda: datetime.now(timezone.utc).replace(tzinfo=None))
    source: str = "sunday.core"


class EventPublisher:
    """Publishes events to registered subscribers."""

    def __init__(self) -> None:
        self._subscribers: List[Callable[[Event], None]] = []

    def subscribe(self, handler: Callable[[Event], None]) -> None:
        self._subscribers.append(handler)

    def unsubscribe(self, handler: Callable[[Event], None]) -> None:
        self._subscribers = [h for h in self._subscribers if h is not handler]

    def publish(self, event: Event) -> None:
        for handler in list(self._subscribers):
            try:
                handler(event)
            except Exception as exc:
                # Subscriber failures must not break event delivery
                logger.debug("Ignored error in publish: %s", exc)

    def emit(
        self,
        type: EventType,
        task_id: Optional[UUID] = None,
        payload: Optional[Dict[str, Any]] = None,
        source: str = "sunday.core",
    ) -> Event:
        event = Event(
            type=type,
            task_id=task_id,
            payload=payload or {},
            source=source,
        )
        self.publish(event)
        return event
