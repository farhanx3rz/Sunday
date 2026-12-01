"""Gauntlet observer subscribing to Sunday's real EventPublisher."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Set
from sunday.core.events import Event, EventPublisher, EventType


class GauntletObserver:
    """Observes real Sunday Orchestrator, Brain, and subsystem events without altering execution."""

    def __init__(self, publisher: EventPublisher) -> None:
        self.publisher = publisher
        self.events: List[Dict[str, Any]] = []
        self.nodes: Set[str] = {"orchestrator"}
        self.edges: List[Dict[str, str]] = []
        self.approvals_requested: List[Dict[str, Any]] = []
        self.approvals_resolved: List[Dict[str, Any]] = []
        self.tool_calls: List[Dict[str, Any]] = []
        self.task_transitions: List[Dict[str, Any]] = []
        self._attached = False

    def attach(self) -> None:
        if self._attached:
            return
        self.publisher.subscribe(self._on_event)
        self._attached = True

    def _on_event(self, event: Event) -> None:
        source = event.source or "unknown"
        self.nodes.add(source)
        entry = {
            "timestamp": (event.timestamp or datetime.now(timezone.utc)).isoformat(),
            "type": event.type.value if hasattr(event.type, "value") else str(event.type),
            "task_id": str(event.task_id) if event.task_id else None,
            "source": source,
            "payload": event.payload if isinstance(event.payload, dict) else {"value": str(event.payload)},
        }
        self.events.append(entry)

        if source != "orchestrator":
            self.edges.append({"from": "orchestrator", "to": source, "event": entry["type"]})

        if event.type in {
            EventType.TASK_CREATED,
            EventType.TASK_STARTED,
            EventType.TASK_COMPLETED,
            EventType.TASK_FAILED,
            EventType.TASK_CANCELLED,
        }:
            self.task_transitions.append(entry)
        elif event.type == EventType.TASK_APPROVAL_REQUESTED:
            self.approvals_requested.append(entry)
        elif event.type in {EventType.TASK_APPROVED, EventType.TASK_REJECTED}:
            self.approvals_resolved.append(entry)

    def record_subsystem_dispatch(self, target: str, action: str, details: Dict[str, Any] | None = None) -> None:
        self.nodes.add(target)
        self.edges.append({"from": "orchestrator", "to": target, "event": action})
        self.tool_calls.append(
            {
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "target": target,
                "action": action,
                "details": details or {},
            }
        )

    def coordination_graph(self) -> Dict[str, Any]:
        return {
            "nodes": sorted(self.nodes),
            "edges": self.edges,
            "edge_count": len(self.edges),
        }
