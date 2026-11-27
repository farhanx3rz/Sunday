"""CognitiveBrain interface contract and DefaultCognitiveBrain implementation.

Adheres strictly to Sunday Core boundaries:
1. Brain proposes actions; Sunday Core retains sole execution authority.
2. Brain NEVER mutates TaskStatus directly on the task or task store.
3. All model inference routes strictly through ModelGateway.
4. Intermediate progress streaming emits CognitiveThoughtChunk with zero private CoT tokens.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
import asyncio
import logging
from typing import Any, AsyncIterator, Callable, Dict, List, Optional
from uuid import UUID

from sunday.cognition.budgets import ExecutionBudget
from sunday.cognition.cycle import AdaptiveCycleController
from sunday.cognition.schemas import (
    ActionProposal,
    CognitiveResult,
    CognitiveThoughtChunk,
)
from sunday.core.events import EventPublisher, EventType
from sunday.core.policies import ExecutionPolicy
from sunday.intelligence.model_gateway import ModelGateway

logger = logging.getLogger("sunday.cognition.brain")


class CognitiveBrain(ABC):
    """Abstract interface defining the Cognitive Core reasoning contract."""

    @abstractmethod
    async def process_task(
        self,
        task_id: UUID,
        user_request: str,
        context: Optional[Dict[str, Any]] = None,
        timeout_seconds: Optional[float] = None,
        cancellation_event: Optional[asyncio.Event] = None,
    ) -> CognitiveResult:
        """Execute adaptive 9-stage cognitive cycle.

        Returns CognitiveResult with final_status_recommendation without mutating Task.status.
        """
        raise NotImplementedError

    @abstractmethod
    async def stream_reasoning(
        self,
        task_id: UUID,
        user_request: str,
        context: Optional[Dict[str, Any]] = None,
        timeout_seconds: Optional[float] = None,
        cancellation_event: Optional[asyncio.Event] = None,
    ) -> AsyncIterator[CognitiveThoughtChunk]:
        """Stream operational progress chunks without exposing private chain-of-thought."""
        raise NotImplementedError


class DefaultCognitiveBrain(CognitiveBrain):
    """Default implementation of CognitiveBrain managing the adaptive reasoning cycle."""

    def __init__(
        self,
        model_gateway: Optional[ModelGateway] = None,
        execution_policy: Optional[ExecutionPolicy] = None,
        memory_service: Optional[Any] = None,
        event_publisher: Optional[EventPublisher] = None,
        tool_dispatcher: Optional[Callable[[ActionProposal], Any]] = None,
        budget: Optional[ExecutionBudget] = None,
        tool_executor: Optional[Any] = None,
    ) -> None:
        self.model_gateway = model_gateway
        self.execution_policy = execution_policy
        self.memory_service = memory_service
        self.event_publisher = event_publisher
        self.tool_dispatcher = tool_dispatcher
        self.budget = budget or ExecutionBudget()
        self.tool_executor = tool_executor
        self.cycle_controller = AdaptiveCycleController(
            model_gateway=self.model_gateway,
            execution_policy=self.execution_policy,
            memory_service=self.memory_service,
            tool_dispatcher=self.tool_dispatcher,
            budget=self.budget,
            tool_executor=self.tool_executor,
        )

    def _publish_chunk_event(self, task_id: UUID, chunk: CognitiveThoughtChunk) -> None:
        """Publish chunk as EventType.TASK_PROGRESS via EventPublisher if configured."""
        if self.event_publisher is not None:
            try:
                self.event_publisher.emit(
                    type=EventType.TASK_PROGRESS,
                    task_id=task_id,
                    payload=chunk.model_dump(mode="json"),
                    source="sunday.cognition.brain",
                )
            except Exception as e:
                logger.warning(f"Failed to publish task progress event: {e}")

    async def process_task(
        self,
        task_id: UUID,
        user_request: str,
        context: Optional[Dict[str, Any]] = None,
        timeout_seconds: Optional[float] = None,
        cancellation_event: Optional[asyncio.Event] = None,
    ) -> CognitiveResult:
        """Execute the adaptive reasoning cycle for a task and return final recommendations."""
        def handle_chunk(chunk: CognitiveThoughtChunk) -> None:
            self._publish_chunk_event(task_id, chunk)

        try:
            return await self.cycle_controller.execute_cycle(
                task_id=task_id,
                user_request=user_request,
                context=context,
                timeout_seconds=timeout_seconds,
                cancellation_event=cancellation_event,
                chunk_callback=handle_chunk,
            )
        except Exception as e:
            logger.error(f"Unrecoverable engine failure during cognitive cycle: {e}")
            return CognitiveResult(
                task_id=task_id,
                final_status_recommendation="failed",
                summary=f"Cognitive execution failed: {e}",
                steps_executed=[],
                unresolved_uncertainties=[str(e)],
            )

    async def stream_reasoning(
        self,
        task_id: UUID,
        user_request: str,
        context: Optional[Dict[str, Any]] = None,
        timeout_seconds: Optional[float] = None,
        cancellation_event: Optional[asyncio.Event] = None,
    ) -> AsyncIterator[CognitiveThoughtChunk]:
        """Stream operational progress chunks as they are generated by the reasoning cycle."""
        queue: asyncio.Queue[Optional[CognitiveThoughtChunk]] = asyncio.Queue()

        def handle_chunk(chunk: CognitiveThoughtChunk) -> None:
            self._publish_chunk_event(task_id, chunk)
            queue.put_nowait(chunk)

        async def run_cycle() -> None:
            try:
                await self.cycle_controller.execute_cycle(
                    task_id=task_id,
                    user_request=user_request,
                    context=context,
                    timeout_seconds=timeout_seconds,
                    cancellation_event=cancellation_event,
                    chunk_callback=handle_chunk,
                )
            except Exception as e:
                logger.warning(f"Error during cycle streaming: {e}")
            finally:
                await queue.put(None)

        task = asyncio.create_task(run_cycle())

        try:
            while True:
                chunk = await queue.get()
                if chunk is None:
                    break
                yield chunk
        finally:
            if not task.done():
                task.cancel()
                try:
                    await task
                except (asyncio.CancelledError, Exception):
                    pass
