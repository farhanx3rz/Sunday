"""Bounded task execution worker."""

import asyncio
import threading
import time
from typing import Any, Callable, Coroutine, Dict, Optional
from uuid import UUID

from .events import EventPublisher, EventType
from .task_models import TaskStatus


class Worker:
    """Executes tasks from the queue with bounded concurrency.

    Owns the execution loop. Specialist workers receive bounded task
    envelopes from Sunday Core.
    """

    def __init__(
        self,
        task_manager: Any,
        publisher: Optional[EventPublisher] = None,
        max_concurrency: int = 4,
    ) -> None:
        self.task_manager = task_manager
        self.publisher = publisher or task_manager.publisher
        self.max_concurrency = max_concurrency
        self._running: Dict[UUID, asyncio.Task] = {}
        self._lock = asyncio.Lock()
        self._stop = False

    async def execute(
        self,
        task_id: UUID,
        handler: Callable[[UUID], Coroutine[Any, Any, None]],
    ) -> bool:
        async with self._lock:
            if self._stop:
                return False
            if len(self._running) >= self.max_concurrency:
                return False
            if task_id in self._running:
                return False

            task = asyncio.create_task(self._run(task_id, handler))
            self._running[task_id] = task
        return True

    async def _run(self, task_id: UUID, handler: Callable[[UUID], Coroutine[Any, Any, None]]) -> None:
        try:
            await self.task_manager.update_status(task_id, TaskStatus.RUNNING)
            await handler(task_id)
            task = await self.task_manager.get(task_id)
            if task and task.status == TaskStatus.RUNNING:
                await self.task_manager.update_status(task_id, TaskStatus.VERIFYING)
                await self.task_manager.update_status(task_id, TaskStatus.COMPLETED)
            elif task and task.status == TaskStatus.VERIFYING:
                await self.task_manager.update_status(task_id, TaskStatus.COMPLETED)
        except asyncio.CancelledError:
            task = await self.task_manager.get(task_id)
            if task and task.status not in {
                TaskStatus.COMPLETED,
                TaskStatus.FAILED,
                TaskStatus.CANCELLED,
                TaskStatus.WAITING_APPROVAL,
                TaskStatus.PAUSED,
                TaskStatus.INTERRUPTED,
            }:
                await self.task_manager.update_status(task_id, TaskStatus.CANCELLED)
            raise
        except Exception as exc:  # noqa: BLE001
            task = await self.task_manager.get(task_id)
            if task:
                await self.task_manager.update(task_id, {"status": TaskStatus.FAILED, "error": str(exc)})
        finally:
            async with self._lock:
                self._running.pop(task_id, None)

    async def cancel(self, task_id: UUID) -> bool:
        """Cooperatively cancel an actively running worker asyncio task if present."""
        async with self._lock:
            task = self._running.get(task_id)
            if task is not None and not task.done():
                task.cancel()
                return True
            return False

    async def stop(self) -> None:
        async with self._lock:
            self._stop = True
            running = list(self._running.values())
        for task in running:
            if not task.done():
                task.cancel()
        if running:
            await asyncio.gather(*running, return_exceptions=True)

    @property
    def running_count(self) -> int:
        return len(self._running)
