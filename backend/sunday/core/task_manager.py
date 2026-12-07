"""Task creation, status transitions, cancellation and retrieval."""

import threading
from typing import Dict, List, Optional
from uuid import UUID

from .events import EventPublisher, EventType
from .task_models import Task, TaskCreate, TaskStatus, TaskUpdate


class InMemoryTaskManager:
    """In-memory task store and state machine."""

    VALID_TRANSITIONS: Dict[TaskStatus, List[TaskStatus]] = {
        TaskStatus.CREATED: [TaskStatus.PLANNING, TaskStatus.QUEUED, TaskStatus.WAITING_APPROVAL, TaskStatus.CANCELLED, TaskStatus.FAILED],
        TaskStatus.PLANNING: [
            TaskStatus.WAITING_APPROVAL,
            TaskStatus.QUEUED,
            TaskStatus.FAILED,
            TaskStatus.CANCELLED,
        ],
        TaskStatus.WAITING_APPROVAL: [
            TaskStatus.QUEUED,
            TaskStatus.FAILED,
            TaskStatus.CANCELLED,
        ],
        TaskStatus.QUEUED: [TaskStatus.RUNNING, TaskStatus.FAILED, TaskStatus.CANCELLED],
        TaskStatus.RUNNING: [
            TaskStatus.VERIFYING,
            TaskStatus.FAILED,
            TaskStatus.CANCELLED,
            TaskStatus.PAUSED,
            TaskStatus.INTERRUPTED,
            TaskStatus.WAITING_APPROVAL,
        ],
        TaskStatus.VERIFYING: [
            TaskStatus.COMPLETED,
            TaskStatus.FAILED,
            TaskStatus.CANCELLED,
            TaskStatus.INTERRUPTED,
        ],
        TaskStatus.PAUSED: [TaskStatus.RUNNING, TaskStatus.CANCELLED],
        TaskStatus.INTERRUPTED: [TaskStatus.QUEUED, TaskStatus.FAILED, TaskStatus.CANCELLED],
        TaskStatus.COMPLETED: [],
        TaskStatus.FAILED: [],
        TaskStatus.CANCELLED: [],
    }

    def __init__(self, publisher: Optional[EventPublisher] = None) -> None:
        self._tasks: Dict[UUID, Task] = {}
        self._lock = threading.RLock()
        self.publisher = publisher or EventPublisher()

    def create(self, task_create: TaskCreate) -> Task:
        task = Task(
            user_request=task_create.user_request,
            task_type=task_create.task_type,
            parent_task_id=task_create.parent_task_id,
            metadata=dict(task_create.metadata),
        )
        with self._lock:
            self._tasks[task.id] = task
        self.publisher.emit(EventType.TASK_CREATED, task_id=task.id, payload={"task_type": task.task_type})
        return task

    def get(self, task_id: UUID) -> Optional[Task]:
        with self._lock:
            return self._tasks.get(task_id)

    def list(self) -> List[Task]:
        with self._lock:
            return list(self._tasks.values())

    def _transition(self, task: Task, new_status: TaskStatus) -> None:
        allowed = self.VALID_TRANSITIONS.get(task.status, [])
        if new_status not in allowed:
            raise ValueError(
                f"Invalid transition {task.status} -> {new_status} for task {task.id}"
            )
        task.status = new_status
        task.mark_updated()

    @staticmethod
    def _status_to_event(status: TaskStatus) -> EventType:
        mapping = {
            TaskStatus.CREATED: EventType.TASK_CREATED,
            TaskStatus.PLANNING: EventType.TASK_PLANNED,
            TaskStatus.WAITING_APPROVAL: EventType.TASK_APPROVAL_REQUESTED,
            TaskStatus.QUEUED: EventType.TASK_QUEUED,
            TaskStatus.RUNNING: EventType.TASK_STARTED,
            TaskStatus.VERIFYING: EventType.TASK_VERIFYING,
            TaskStatus.COMPLETED: EventType.TASK_COMPLETED,
            TaskStatus.FAILED: EventType.TASK_FAILED,
            TaskStatus.CANCELLED: EventType.TASK_CANCELLED,
            TaskStatus.PAUSED: EventType.TASK_PAUSED,
            TaskStatus.INTERRUPTED: EventType.TASK_INTERRUPTED,
        }
        return mapping.get(status, EventType.TASK_PROGRESS)

    def update_status(self, task_id: UUID, status: TaskStatus) -> Task:
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None:
                raise KeyError(f"Task {task_id} not found")
            if task.status == status and status in {
                TaskStatus.COMPLETED,
                TaskStatus.FAILED,
                TaskStatus.CANCELLED,
            }:
                return task
            self._transition(task, status)
            if status == TaskStatus.CANCELLED:
                task.cancelled = True
            task.mark_updated()
        event_type = self._status_to_event(status)
        self.publisher.emit(event_type, task_id=task_id, payload={"status": status})
        return task

    def update(self, task_id: UUID, update: TaskUpdate | dict) -> Task:
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None:
                raise KeyError(f"Task {task_id} not found")
            if isinstance(update, dict):
                status = update.get("status")
                result = update.get("result")
                error = update.get("error")
                cancelled = update.get("cancelled")
                metadata = update.get("metadata")
            else:
                status = update.status
                result = update.result
                error = update.error
                cancelled = update.cancelled
                metadata = update.metadata
            if status is not None:
                self._transition(task, status)
                if status == TaskStatus.CANCELLED:
                    task.cancelled = True
            if result is not None:
                task.result = result
            if error is not None:
                task.error = error
            if cancelled is not None:
                task.cancelled = bool(cancelled)
            if metadata is not None:
                task.metadata.update(metadata)
            task.mark_updated()
        self.publisher.emit(EventType.TASK_PROGRESS, task_id=task_id, payload={"update": update if isinstance(update, dict) else update.model_dump(exclude_unset=True)})
        return task

    def cancel(self, task_id: UUID) -> Task:
        return self.update_status(task_id, TaskStatus.CANCELLED)

    def pause(self, task_id: UUID) -> Task:
        return self.update_status(task_id, TaskStatus.PAUSED)

    def resume(self, task_id: UUID) -> Task:
        task = self.get(task_id)
        if task is None:
            raise KeyError(f"Task {task_id} not found")
        if task.status != TaskStatus.PAUSED:
            raise ValueError(f"Task {task_id} is not paused")
        return self.update_status(task_id, TaskStatus.RUNNING)
