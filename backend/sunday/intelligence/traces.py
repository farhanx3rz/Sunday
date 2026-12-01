"""Routing decision traces and audit repository."""

import threading
import uuid
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from sunday.core.audit import redact_secrets


@dataclass
class RoutingTraceRecord:
    """Historical trace record of a model routing decision and execution outcome."""

    task_id: Optional[str]
    selected_provider: str
    selected_model: str
    operating_mode: str
    task_category: str
    privacy_level: str
    reason: str
    rejected_candidates: Dict[str, str] = field(default_factory=dict)
    is_local: bool = True
    estimated_latency_ms: Optional[float] = None
    estimated_cost: Optional[float] = None
    actual_latency_ms: Optional[float] = None
    token_usage: Dict[str, Any] = field(default_factory=dict)
    ttft_ms: Optional[float] = None
    mean_itl_ms: Optional[float] = None
    tokens_per_sec: Optional[float] = None
    energy_joules: Optional[float] = None
    power_watts: Optional[float] = None
    estimated_flops: Optional[float] = None
    complexity_score: Optional[float] = None
    ipw_tokens_per_joule: Optional[float] = None
    fallback_attempts: int = 0
    outcome: str = "success"  # "success", "failed", "blocked", "preview"
    error: Optional[str] = None
    trace_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    timestamp: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    def __post_init__(self) -> None:
        if self.error:
            self.error = redact_secrets(self.error)

    def to_dict(self) -> Dict[str, Any]:
        """Convert trace record to dictionary, redacting all sensitive information."""
        return {
            "trace_id": self.trace_id,
            "task_id": self.task_id,
            "selected_provider": self.selected_provider,
            "selected_model": self.selected_model,
            "operating_mode": self.operating_mode,
            "task_category": self.task_category,
            "privacy_level": self.privacy_level,
            "reason": self.reason,
            "rejected_candidates": self.rejected_candidates,
            "is_local": self.is_local,
            "estimated_latency_ms": self.estimated_latency_ms,
            "estimated_cost": self.estimated_cost,
            "actual_latency_ms": round(self.actual_latency_ms, 2) if self.actual_latency_ms is not None else None,
            "token_usage": self.token_usage,
            "ttft_ms": self.ttft_ms,
            "mean_itl_ms": self.mean_itl_ms,
            "tokens_per_sec": self.tokens_per_sec,
            "energy_joules": self.energy_joules,
            "power_watts": self.power_watts,
            "estimated_flops": self.estimated_flops,
            "complexity_score": self.complexity_score,
            "ipw_tokens_per_joule": self.ipw_tokens_per_joule,
            "fallback_attempts": self.fallback_attempts,
            "outcome": self.outcome,
            "error": redact_secrets(self.error) if self.error else None,
            "timestamp": self.timestamp.isoformat(),
        }


class RoutingTraceRepository:
    """In-memory bounded ring-buffer repository for routing decision traces."""

    def __init__(self, max_history: int = 100, max_traces: Optional[int] = None) -> None:
        self.max_history = max_traces if max_traces is not None else max_history
        self._history: deque[RoutingTraceRecord] = deque(maxlen=self.max_history)
        self._lock = threading.Lock()

    def record(self, trace: RoutingTraceRecord) -> RoutingTraceRecord:
        """Store a routing trace record."""
        with self._lock:
            self._history.append(trace)
        return trace

    def count(self) -> int:
        """Return the number of stored traces."""
        with self._lock:
            return len(self._history)

    def get_trace(self, trace_id: str) -> Optional[RoutingTraceRecord]:
        """Retrieve a specific trace by trace_id."""
        with self._lock:
            for item in self._history:
                if getattr(item, "trace_id", None) == trace_id:
                    return item
        return None

    def list_traces(self, limit: int = 50) -> List[Dict[str, Any]]:
        """Return recent routing traces up to limit."""
        with self._lock:
            items = list(self._history)
        items.reverse()  # most recent first
        return [t.to_dict() for t in items[:limit]]

    def clear(self) -> None:
        """Clear trace history."""
        with self._lock:
            self._history.clear()
