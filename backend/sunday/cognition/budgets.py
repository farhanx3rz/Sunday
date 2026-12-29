"""Execution budgets, timeout guards, and cooperative cancellation controls.

Provides ExecutionBudget and ExecutionBudgetGuard with:
- Token budget enforcement and negative token usage sanitization
- Wall-clock execution time budgets
- Model call ceiling enforcement
- Cooperative cancellation checking (asyncio.CancelledError)
- Identical action and error signature loop guards (3 consecutive occurrences)
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any, AsyncIterator, Dict, List, Optional

from pydantic import BaseModel, Field

from sunday.cognition.errors import (
    ActionLoopDetectedError,
    ErrorSignatureLoopDetectedError,
    ModelCallBudgetExceededError,
    TimeBudgetExceededError,
    TokenBudgetExceededError,
)


class ExecutionBudget(BaseModel):
    """Configuration for cognitive task execution budgets."""
    max_tokens: int = Field(default=10000, description="Cumulative token ceiling")
    time_budget_seconds: float = Field(default=60.0, description="Overall wall-clock timeout in seconds")
    max_model_calls: int = Field(default=20, description="Maximum model invocations allowed")
    max_replans: int = Field(default=5, description="Maximum replanning attempts")
    max_steps: int = Field(default=25, description="Hard ceiling on total tool/action executions per task")
    step_timeout_seconds: float = Field(default=30.0, description="Per-step timeout in seconds")
    loop_action_threshold: int = Field(default=3, description="Identical consecutive actions threshold")
    loop_error_threshold: int = Field(default=3, description="Identical consecutive errors threshold")


class ExecutionBudgetGuard:
    """Guards token budgets, wall-clock latency, model calls, and loop repetition."""

    def __init__(
        self,
        budget: Optional[ExecutionBudget] = None,
        *,
        max_tokens: Optional[int] = None,
        time_budget_seconds: Optional[float] = None,
        max_model_calls: Optional[int] = None,
        max_replans: Optional[int] = None,
        max_steps: Optional[int] = None,
        cancellation_event: Optional[asyncio.Event] = None,
    ) -> None:
        b = budget or ExecutionBudget()
        self.max_tokens = max_tokens if max_tokens is not None else b.max_tokens
        self.time_budget_seconds = time_budget_seconds if time_budget_seconds is not None else b.time_budget_seconds
        self.max_model_calls = max_model_calls if max_model_calls is not None else b.max_model_calls
        self.max_replans = max_replans if max_replans is not None else b.max_replans
        self.max_steps = max_steps if max_steps is not None else getattr(b, "max_steps", 25)
        self.step_timeout_seconds = max(0.05, float(getattr(b, "step_timeout_seconds", 30.0) or 30.0))
        self.loop_action_threshold = max(2, int(getattr(b, "loop_action_threshold", 3) or 3))
        self.loop_error_threshold = max(2, int(getattr(b, "loop_error_threshold", 3) or 3))
        self.cancellation_event = cancellation_event

        self.tokens_used: int = 0
        self.prompt_tokens_used: int = 0
        self.completion_tokens_used: int = 0
        self.model_calls: int = 0
        self.replan_count: int = 0
        self.steps_executed_count: int = 0
        self.start_time: datetime = datetime.now(timezone.utc)
        self.action_history: List[str] = []
        self.error_history: List[str] = []

    def record_tokens(
        self,
        tokens: int,
        *,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
    ) -> None:
        """Record token usage, sanitizing negative tokens and checking ceiling."""
        if self.max_tokens <= 0:
            raise ValueError(f"Token budget exhausted: max_tokens={self.max_tokens}")

        sanitized = max(0, tokens)
        self.tokens_used += sanitized
        self.prompt_tokens_used += max(0, prompt_tokens)
        self.completion_tokens_used += max(0, completion_tokens)
        if self.tokens_used > self.max_tokens:
            raise TokenBudgetExceededError(f"Token budget exceeded: {self.tokens_used} > {self.max_tokens}")

    def check_time(self) -> None:
        """Check wall-clock elapsed time against time_budget_seconds."""
        elapsed = (datetime.now(timezone.utc) - self.start_time).total_seconds()
        if self.time_budget_seconds is not None and elapsed > self.time_budget_seconds:
            raise TimeBudgetExceededError(f"Time budget exceeded: {elapsed:.2f}s > {self.time_budget_seconds}s")

    def record_model_call(self, count: int = 1) -> None:
        """Record model inference calls and check ceiling."""
        self.model_calls += count
        if self.max_model_calls is not None and self.model_calls > self.max_model_calls:
            raise ModelCallBudgetExceededError(
                f"Model call budget exceeded: {self.model_calls} > {self.max_model_calls}"
            )

    def record_action(self, action_signature: str) -> None:
        """Track action history and trip loop breaker on hard step ceiling, consecutive identical actions, or 2-step cycles."""
        self.steps_executed_count += 1
        if self.max_steps is not None and self.steps_executed_count > self.max_steps:
            raise ActionLoopDetectedError(
                f"Hard step limit exceeded: {self.steps_executed_count} > {self.max_steps}"
            )
        self.action_history.append(action_signature)
        n = self.loop_action_threshold
        if len(self.action_history) >= n and len(set(self.action_history[-n:])) == 1:
            raise ActionLoopDetectedError(f"Identical action loop detected: {action_signature}")
        if len(self.action_history) >= 2 * n:
            tail = self.action_history[-(2 * n) :]
            pairs = [(tail[2 * i], tail[2 * i + 1]) for i in range(n)]
            if len(set(pairs)) == 1 and pairs[0][0] != pairs[0][1]:
                raise ActionLoopDetectedError(
                    f"Alternating action loop detected: {pairs[0][0]} <-> {pairs[0][1]}"
                )

    def record_error(self, error_signature: str) -> None:
        """Track error history and trip loop breaker on consecutive identical errors."""
        self.error_history.append(error_signature)
        n = self.loop_error_threshold
        if len(self.error_history) >= n and len(set(self.error_history[-n:])) == 1:
            raise ErrorSignatureLoopDetectedError(f"Rapid identical error loop tripped on: {error_signature}")

    def check_cancellation(self) -> None:
        """Check cooperative cancellation event."""
        if self.cancellation_event is not None and self.cancellation_event.is_set():
            raise asyncio.CancelledError("Cognitive execution cancelled cooperatively")

    def check_all(self) -> None:
        """Perform all synchronous budget and cancellation checks."""
        self.check_cancellation()
        self.check_time()

    @asynccontextmanager
    async def step_timeout(self, timeout_seconds: Optional[float] = None) -> AsyncIterator[None]:
        """Async context manager enforcing a per-step timeout."""
        t = timeout_seconds if (timeout_seconds is not None and timeout_seconds > 0) else self.step_timeout_seconds
        try:
            async with asyncio.timeout(t):
                yield
        except TimeoutError:
            raise TimeBudgetExceededError(f"Step execution timed out after {t}s")

    def to_dict(self) -> Dict[str, Any]:
        """Return runtime budget tracking metrics."""
        elapsed = (datetime.now(timezone.utc) - self.start_time).total_seconds()
        return {
            "tokens_used": self.tokens_used,
            "prompt_tokens_used": self.prompt_tokens_used,
            "completion_tokens_used": self.completion_tokens_used,
            "max_tokens": self.max_tokens,
            "model_calls": self.model_calls,
            "max_model_calls": self.max_model_calls,
            "elapsed_seconds": round(elapsed, 3),
            "time_budget_seconds": self.time_budget_seconds,
            "replan_count": self.replan_count,
            "steps_executed": self.steps_executed_count,
            "max_steps": self.max_steps,
            "max_replans": self.max_replans,
        }


# Aliases
BudgetTracker = ExecutionBudgetGuard
