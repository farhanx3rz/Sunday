"""Persistent task storage bridge between Sunday Core and the database.

SQL records are authoritative. On startup, task state is restored from the
database into the in-memory TaskManager. On every mutation, the change is
written to the database so the in-memory store and the database stay
consistent. An in-memory-only store is provided as a test adapter.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Union
from uuid import UUID

from sunday.core.events import EventPublisher, EventType
from sunday.core.task_manager import InMemoryTaskManager
from sunday.core.task_models import Task, TaskCreate, TaskStatus, TaskUpdate

# Type alias used for restore() signatures
TaskManager = Union["AsyncTaskManager", InMemoryTaskManager]


class ConcurrencyError(RuntimeError):
    """Raised when an optimistic concurrency check fails."""


class StaleTaskError(ConcurrencyError):
    """Raised when an update targets a stale task version."""


def truncate_step_observation(observation: str, max_bytes: int = 10_000) -> str:
    """Safely bound giant step observation outputs in checkpoints to prevent memory exhaustion."""
    if len(observation) > max_bytes:
        return observation[:max_bytes] + "... [TRUNCATED]"
    return observation


def _sanitize_checkpoint_steps(
    plan_steps: List[Union[Dict[str, Any], Any]]
) -> List[Union[Dict[str, Any], Any]]:
    """Ensure large step observations/results in plan_steps are bounded using truncate_step_observation."""
    sanitized: List[Union[Dict[str, Any], Any]] = []
    for step in plan_steps:
        if isinstance(step, dict):
            step_copy = dict(step)
            for k in ("observation", "result", "output", "data", "payload"):
                val = step_copy.get(k)
                if isinstance(val, str) and len(val) > 10_000:
                    step_copy[k] = truncate_step_observation(val)
                elif isinstance(val, dict):
                    sub_copy = dict(val)
                    for sub_k in ("observation", "result", "output", "data", "payload"):
                        sub_val = sub_copy.get(sub_k)
                        if isinstance(sub_val, str) and len(sub_val) > 10_000:
                            sub_copy[sub_k] = truncate_step_observation(sub_val)
                    step_copy[k] = sub_copy
            sanitized.append(step_copy)
        elif hasattr(step, "model_copy"):
            res = getattr(step, "result", None)
            if isinstance(res, str) and len(res) > 10_000:
                sanitized.append(step.model_copy(update={"result": truncate_step_observation(res)}))
            else:
                sanitized.append(step)
        else:
            sanitized.append(step)
    return sanitized


class TaskStore:
    """Interface for persistent task storage.

    Implementations: InMemoryTaskStore (test adapter), SqlTaskStore (PostgreSQL/SQLite).
    """

    async def create(self, task: Task) -> None:
        raise NotImplementedError

    async def save(self, task: Task) -> None:
        raise NotImplementedError

    async def get(self, task_id: UUID) -> Optional[Task]:
        raise NotImplementedError

    async def list(self) -> List[Task]:
        raise NotImplementedError

    async def delete(self, task_id: UUID) -> bool:
        raise NotImplementedError

    async def delete_many(self, task_ids: List[UUID]) -> int:
        deleted = 0
        for tid in task_ids:
            if await self.delete(tid):
                deleted += 1
        return deleted

    async def add_event(
        self, task_id: UUID, event_type: str, payload: str = "{}"
    ) -> None:
        raise NotImplementedError

    async def get_events(self, task_id: UUID) -> List[tuple]:
        raise NotImplementedError

    async def save_with_event(
        self, task: Task, event_type: str, payload: str = "{}"
    ) -> None:
        """Persist task state and add an event atomically."""
        raise NotImplementedError

    async def checkpoint_plan(
        self,
        task_id: UUID,
        plan_steps: List[Dict[str, Any]],
        proposal_hash: Optional[str] = None,
        extra_metadata: Optional[Dict[str, Any]] = None,
    ) -> Task:
        """Checkpoint plan steps, statuses, and execution results into TaskStore."""
        raise NotImplementedError

    async def restore(self, task_manager: InMemoryTaskManager) -> int:
        """Restore persisted tasks into the task manager. Returns count restored."""
        raise NotImplementedError


class InMemoryTaskStore(TaskStore):
    """Test adapter: persists state in-memory."""

    def __init__(self) -> None:
        self._tasks: dict[UUID, Task] = {}
        self._events: dict[UUID, list[tuple[str, str, datetime]]] = {}

    async def create(self, task: Task) -> None:
        self._tasks[task.id] = task.model_copy(deep=True)

    async def save(self, task: Task) -> None:
        existing = self._tasks.get(task.id)
        if existing is not None and existing.version != task.version:
            raise ConcurrencyError(
                f"Optimistic lock failure for task {task.id}: expected version {task.version}, found {existing.version}"
            )
        task.version += 1
        self._tasks[task.id] = task.model_copy(deep=True)

    async def get(self, task_id: UUID) -> Optional[Task]:
        t = self._tasks.get(task_id)
        return t.model_copy(deep=True) if t is not None else None

    async def list(self) -> List[Task]:
        return [t.model_copy(deep=True) for t in self._tasks.values()]

    async def delete(self, task_id: UUID) -> bool:
        existed = self._tasks.pop(task_id, None) is not None
        self._events.pop(task_id, None)
        return existed

    async def delete_many(self, task_ids: List[UUID]) -> int:
        deleted = 0
        for task_id in task_ids:
            if self._tasks.pop(task_id, None) is not None:
                deleted += 1
            self._events.pop(task_id, None)
        return deleted

    async def add_event(
        self, task_id: UUID, event_type: str, payload: str = "{}"
    ) -> None:
        if task_id not in self._events:
            self._events[task_id] = []
        self._events[task_id].append((event_type, payload, datetime.now(timezone.utc).replace(tzinfo=None)))

    async def get_events(self, task_id: UUID) -> List[tuple]:
        return list(self._events.get(task_id, []))

    async def save_with_event(
        self, task: Task, event_type: str, payload: str = "{}"
    ) -> None:
        await self.save(task)
        await self.add_event(task.id, event_type, payload)

    async def checkpoint_plan(
        self,
        task_id: UUID,
        plan_steps: List[Dict[str, Any]],
        proposal_hash: Optional[str] = None,
        extra_metadata: Optional[Dict[str, Any]] = None,
    ) -> Task:
        task = await self.get(task_id)
        if task is None:
            raise KeyError(f"Task {task_id} not found")
        sanitized_steps = _sanitize_checkpoint_steps(plan_steps)
        task.metadata["plan_steps"] = sanitized_steps
        if proposal_hash is not None:
            task.metadata["proposal_hash"] = proposal_hash
        if extra_metadata:
            task.metadata.update(extra_metadata)
        await self.save_with_event(
            task,
            EventType.TASK_PROGRESS.value,
            json.dumps({"update": {"metadata": task.metadata}}, default=str),
        )
        return task

    async def restore(self, task_manager: InMemoryTaskManager) -> int:
        count = 0
        for task in self._tasks.values():
            task_manager._tasks[task.id] = task.model_copy(deep=True)
            count += 1
        return count


class SqlTaskStore(TaskStore):
    """SQLAlchemy-backed task store using PostgreSQL (or SQLite for tests)."""

    def __init__(self, session_factory) -> None:
        self.session_factory = session_factory

    async def create(self, task: Task) -> None:
        from sunday.db.models import Task as TaskModel

        model = TaskModel(
            id=str(task.id),
            user_request=task.user_request,
            task_type=task.task_type.value if hasattr(task.task_type, "value") else str(task.task_type),
            status=task.status.value if hasattr(task.status, "value") else str(task.status),
            parent_task_id=str(task.parent_task_id) if task.parent_task_id else None,
            result=task.result,
            error=task.error,
            cancelled=task.cancelled,
            task_metadata=json.dumps(task.metadata, default=str),
            version=task.version,
        )
        async with self.session_factory() as session:
            async with session.begin():
                session.add(model)

    async def save(self, task: Task) -> None:
        from sqlalchemy import update
        from sunday.db.models import Task as TaskModel

        async with self.session_factory() as session:
            async with session.begin():
                stmt = (
                    update(TaskModel)
                    .where(TaskModel.id == str(task.id), TaskModel.version == task.version)
                    .values(
                        user_request=task.user_request,
                        task_type=task.task_type.value if hasattr(task.task_type, "value") else str(task.task_type),
                        status=task.status.value if hasattr(task.status, "value") else str(task.status),
                        parent_task_id=(
                            str(task.parent_task_id) if task.parent_task_id else None
                        ),
                        result=task.result,
                        error=task.error,
                        cancelled=task.cancelled,
                        task_metadata=json.dumps(task.metadata, default=str),
                        version=task.version + 1,
                    )
                )
                result = await session.execute(stmt)
                if result.rowcount == 0:
                    existing = await session.get(TaskModel, str(task.id))
                    if existing is None:
                        model = TaskModel(
                            id=str(task.id),
                            user_request=task.user_request,
                            task_type=task.task_type.value if hasattr(task.task_type, "value") else str(task.task_type),
                            status=task.status.value if hasattr(task.status, "value") else str(task.status),
                            parent_task_id=(
                                str(task.parent_task_id) if task.parent_task_id else None
                            ),
                            result=task.result,
                            error=task.error,
                            cancelled=task.cancelled,
                            task_metadata=json.dumps(task.metadata, default=str),
                            version=task.version + 1,
                        )
                        session.add(model)
                    else:
                        raise ConcurrencyError(
                            f"Optimistic lock failure for task {task.id}: current DB version is {existing.version}, but task version is {task.version}"
                        )
        task.version += 1

    async def get(self, task_id: UUID) -> Optional[Task]:
        from sunday.db.models import Task as TaskModel

        async with self.session_factory() as session:
            model = await session.get(TaskModel, str(task_id))
            if model is None:
                return None
            return self._model_to_task(model)

    async def list(self) -> List[Task]:
        from sqlalchemy import select
        from sunday.db.models import Task as TaskModel

        async with self.session_factory() as session:
            result = await session.execute(select(TaskModel).order_by(TaskModel.created_at.desc()))
            return [self._model_to_task(m) for m in result.scalars().all()]

    async def delete(self, task_id: UUID) -> bool:
        return (await self.delete_many([task_id])) > 0

    async def delete_many(self, task_ids: List[UUID]) -> int:
        from sqlalchemy import delete as sql_delete, select
        from sunday.db.models import (
            DeviceDispatch,
            DispatchLease,
            DispatchReceipt,
            ScheduleRun,
            Task as TaskModel,
            TaskEvent,
            ToolApproval,
            ToolInvocation,
        )

        if not task_ids:
            return 0
        tid_strs = [str(tid) for tid in task_ids]
        deleted = 0
        chunk_size = 400
        async with self.session_factory() as session:
            async with session.begin():
                for i in range(0, len(tid_strs), chunk_size):
                    chunk = tid_strs[i : i + chunk_size]
                    dispatch_ids = list(
                        (
                            await session.execute(
                                select(DeviceDispatch.id).where(DeviceDispatch.task_id.in_(chunk))
                            )
                        ).scalars().all()
                    )
                    if dispatch_ids:
                        for j in range(0, len(dispatch_ids), chunk_size):
                            d_chunk = dispatch_ids[j : j + chunk_size]
                            await session.execute(
                                sql_delete(DispatchLease).where(DispatchLease.dispatch_id.in_(d_chunk))
                            )
                            await session.execute(
                                sql_delete(DispatchReceipt).where(DispatchReceipt.dispatch_id.in_(d_chunk))
                            )
                            await session.execute(
                                sql_delete(DeviceDispatch).where(DeviceDispatch.id.in_(d_chunk))
                            )
                    for child_model in (TaskEvent, ToolInvocation, ToolApproval, ScheduleRun):
                        await session.execute(
                            sql_delete(child_model).where(child_model.task_id.in_(chunk))
                        )
                    result = await session.execute(sql_delete(TaskModel).where(TaskModel.id.in_(chunk)))
                    deleted += int(result.rowcount or 0)
        return deleted

    async def add_event(
        self, task_id: UUID, event_type: str, payload: str = "{}"
    ) -> None:
        from sunday.db.models import TaskEvent

        async with self.session_factory() as session:
            async with session.begin():
                event = TaskEvent(
                    task_id=str(task_id), event_type=event_type, payload=payload
                )
                session.add(event)

    async def get_events(self, task_id: UUID) -> List[tuple]:
        from sqlalchemy import select
        from sunday.db.models import TaskEvent

        async with self.session_factory() as session:
            result = await session.execute(
                select(TaskEvent)
                .where(TaskEvent.task_id == str(task_id))
                .order_by(TaskEvent.created_at)
            )
            rows = result.scalars().all()
            return [(r.event_type, r.payload, r.created_at) for r in rows]

    async def save_with_event(
        self, task: Task, event_type: str, payload: str = "{}"
    ) -> None:
        """Save task state and add event in a single atomic transaction with optimistic locking."""
        from sqlalchemy import update
        from sunday.db.models import Task as TaskModel
        from sunday.db.models import TaskEvent

        async with self.session_factory() as session:
            async with session.begin():
                stmt = (
                    update(TaskModel)
                    .where(TaskModel.id == str(task.id), TaskModel.version == task.version)
                    .values(
                        user_request=task.user_request,
                        task_type=task.task_type.value if hasattr(task.task_type, "value") else str(task.task_type),
                        status=task.status.value if hasattr(task.status, "value") else str(task.status),
                        parent_task_id=(
                            str(task.parent_task_id) if task.parent_task_id else None
                        ),
                        result=task.result,
                        error=task.error,
                        cancelled=task.cancelled,
                        task_metadata=json.dumps(task.metadata, default=str),
                        version=task.version + 1,
                    )
                )
                result = await session.execute(stmt)
                if result.rowcount == 0:
                    existing = await session.get(TaskModel, str(task.id))
                    if existing is None:
                        model = TaskModel(
                            id=str(task.id),
                            user_request=task.user_request,
                            task_type=task.task_type.value if hasattr(task.task_type, "value") else str(task.task_type),
                            status=task.status.value if hasattr(task.status, "value") else str(task.status),
                            parent_task_id=(
                                str(task.parent_task_id) if task.parent_task_id else None
                            ),
                            result=task.result,
                            error=task.error,
                            cancelled=task.cancelled,
                            task_metadata=json.dumps(task.metadata, default=str),
                            version=task.version + 1,
                        )
                        session.add(model)
                    else:
                        raise ConcurrencyError(
                            f"Optimistic lock failure for task {task.id}: current DB version is {existing.version}, but task version is {task.version}"
                        )
                event = TaskEvent(
                    task_id=str(task.id), event_type=event_type, payload=payload
                )
                session.add(event)
        task.version += 1

    async def checkpoint_plan(
        self,
        task_id: UUID,
        plan_steps: List[Dict[str, Any]],
        proposal_hash: Optional[str] = None,
        extra_metadata: Optional[Dict[str, Any]] = None,
    ) -> Task:
        task = await self.get(task_id)
        if task is None:
            raise KeyError(f"Task {task_id} not found")
        sanitized_steps = _sanitize_checkpoint_steps(plan_steps)
        task.metadata["plan_steps"] = sanitized_steps
        if proposal_hash is not None:
            task.metadata["proposal_hash"] = proposal_hash
        if extra_metadata:
            task.metadata.update(extra_metadata)
        await self.save_with_event(
            task,
            EventType.TASK_PROGRESS.value,
            json.dumps({"update": {"metadata": task.metadata}}, default=str),
        )
        return task

    async def restore(self, task_manager: InMemoryTaskManager) -> int:
        tasks = await self.list()
        count = 0
        for task in tasks:
            task_manager._tasks[task.id] = task
            count += 1
        return count

    @staticmethod
    def _model_to_task(model) -> Task:
        from sunday.core.task_models import Task, TaskStatus, TaskType

        def _norm_dt(dt: Optional[datetime]) -> Optional[datetime]:
            if dt is None:
                return None
            return dt.astimezone(timezone.utc).replace(tzinfo=None) if dt.tzinfo else dt

        kwargs: Dict[str, Any] = {
            "id": UUID(model.id),
            "user_request": model.user_request,
            "task_type": TaskType(model.task_type),
            "status": TaskStatus(model.status),
            "parent_task_id": UUID(model.parent_task_id) if model.parent_task_id else None,
            "result": model.result,
            "error": model.error,
            "cancelled": model.cancelled,
            "metadata": json.loads(model.task_metadata or "{}"),
            "version": getattr(model, "version", 1),
        }
        created_at = _norm_dt(getattr(model, "created_at", None))
        updated_at = _norm_dt(getattr(model, "updated_at", None))
        if created_at is not None:
            kwargs["created_at"] = created_at
        if updated_at is not None:
            kwargs["updated_at"] = updated_at
        return Task(**kwargs)


class AsyncTaskManager:
    """TaskManager that persists every mutation to a TaskStore.

    Events are ONLY published after the store operation completes successfully,
    preventing the event-before-commit race condition.
    Failed persistence does not leave misleading in-memory task state.
    """

    def __init__(
        self,
        store: TaskStore,
        publisher: Optional[EventPublisher] = None,
    ) -> None:
        self.store = store
        self.publisher = publisher or EventPublisher()
        # _logic uses a silent no-op publisher so events never fire before persistence
        self._logic = InMemoryTaskManager(publisher=EventPublisher())
        self._async_lock = asyncio.Lock()

    async def create(self, task_create: TaskCreate) -> Task:
        async with self._async_lock:
            task = self._logic.create(task_create)
            try:
                await self.store.create(task)
            except Exception:
                with self._logic._lock:
                    self._logic._tasks.pop(task.id, None)
                raise
            # Emit event AFTER successful store operation
            self.publisher.emit(
                EventType.TASK_CREATED,
                task_id=task.id,
                payload={"task_type": task.task_type.value if hasattr(task.task_type, "value") else str(task.task_type)},
            )
            return task

    async def sync_from_store(self, task_id: UUID) -> Optional[Task]:
        """Refresh a single task in memory from the authoritative TaskStore."""
        async with self._async_lock:
            fresh = await self.store.get(task_id)
            if fresh is None:
                return None
            existing = self._logic.get(task_id)
            if existing is not None and isinstance(getattr(existing, "metadata", None), dict):
                if existing.metadata.get("prior_session"):
                    fresh.metadata["prior_session"] = True
            with self._logic._lock:
                self._logic._tasks[task_id] = fresh
            return fresh

    async def update_status(self, task_id: UUID, status: TaskStatus) -> Task:
        async with self._async_lock:
            old_task = self._logic.get(task_id)
            if old_task is None:
                raise KeyError(f"Task {task_id} not found")
            if old_task.status == status and status in {
                TaskStatus.COMPLETED,
                TaskStatus.FAILED,
                TaskStatus.CANCELLED,
            }:
                return old_task
            old_task_copy = old_task.model_copy(deep=True)

            task = self._logic.update_status(task_id, status)
            event_type = InMemoryTaskManager._status_to_event(status)
            payload = json.dumps(
                {"status": status.value if hasattr(status, "value") else str(status)},
                default=str,
            )

            try:
                await self.store.save_with_event(
                    task,
                    event_type.value if hasattr(event_type, "value") else str(event_type),
                    payload,
                )
            except ConcurrencyError:
                fresh = await self.store.get(task_id)
                if fresh is None:
                    with self._logic._lock:
                        self._logic._tasks[task_id] = old_task_copy
                    raise
                if isinstance(getattr(old_task_copy, "metadata", None), dict) and old_task_copy.metadata.get("prior_session"):
                    fresh.metadata["prior_session"] = True
                with self._logic._lock:
                    self._logic._tasks[task_id] = fresh
                terminal_states = {TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED}
                if fresh.status == status or (status == TaskStatus.CANCELLED and fresh.status in terminal_states):
                    return fresh
                allowed = InMemoryTaskManager.VALID_TRANSITIONS.get(fresh.status, [])
                if status not in allowed:
                    raise
                fresh_copy = fresh.model_copy(deep=True)
                retried = self._logic.update_status(task_id, status)
                try:
                    await self.store.save_with_event(
                        retried,
                        event_type.value if hasattr(event_type, "value") else str(event_type),
                        payload,
                    )
                    task = retried
                except Exception:
                    with self._logic._lock:
                        self._logic._tasks[task_id] = fresh_copy
                    raise
            except Exception:
                # Failed persistence does not leave misleading in-memory task state
                with self._logic._lock:
                    self._logic._tasks[task_id] = old_task_copy
                raise

            # Emit event AFTER successful store operation and commit
            self.publisher.emit(event_type, task_id=task_id, payload={"status": status})
            return task

    async def update(self, task_id: UUID, update: TaskUpdate | dict) -> Task:
        async with self._async_lock:
            old_task = self._logic.get(task_id)
            if old_task is None:
                raise KeyError(f"Task {task_id} not found")
            old_task_copy = old_task.model_copy(deep=True)

            task = self._logic.update(task_id, update)
            payload_dict = (
                update
                if isinstance(update, dict)
                else update.model_dump(exclude_unset=True)
            )
            payload = json.dumps({"update": payload_dict}, default=str)

            try:
                await self.store.save_with_event(
                    task,
                    EventType.TASK_PROGRESS.value,
                    payload,
                )
            except ConcurrencyError:
                fresh = await self.store.get(task_id)
                if fresh is None:
                    with self._logic._lock:
                        self._logic._tasks[task_id] = old_task_copy
                    raise
                if isinstance(getattr(old_task_copy, "metadata", None), dict) and old_task_copy.metadata.get("prior_session"):
                    fresh.metadata["prior_session"] = True
                with self._logic._lock:
                    self._logic._tasks[task_id] = fresh
                terminal_states = {TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED}
                if fresh.status in terminal_states and set(payload_dict.keys()).issubset({"cancelled", "status"}):
                    return fresh
                fresh_copy = fresh.model_copy(deep=True)
                retried = self._logic.update(task_id, update)
                try:
                    await self.store.save_with_event(
                        retried,
                        EventType.TASK_PROGRESS.value,
                        payload,
                    )
                    task = retried
                except Exception:
                    with self._logic._lock:
                        self._logic._tasks[task_id] = fresh_copy
                    raise
            except Exception:
                with self._logic._lock:
                    self._logic._tasks[task_id] = old_task_copy
                raise

            self.publisher.emit(
                EventType.TASK_PROGRESS, task_id=task_id, payload={"update": payload_dict}
            )
            return task

    async def checkpoint_plan(
        self,
        task_id: UUID,
        plan_steps: List[Dict[str, Any]],
        proposal_hash: Optional[str] = None,
        extra_metadata: Optional[Dict[str, Any]] = None,
    ) -> Task:
        sanitized_steps = _sanitize_checkpoint_steps(plan_steps)
        metadata_update: Dict[str, Any] = {"plan_steps": sanitized_steps}
        if proposal_hash is not None:
            metadata_update["proposal_hash"] = proposal_hash
        if extra_metadata:
            metadata_update.update(extra_metadata)
        return await self.update(task_id, {"metadata": metadata_update})

    async def cancel(self, task_id: UUID) -> Task:
        return await self.update_status(task_id, TaskStatus.CANCELLED)

    async def pause(self, task_id: UUID) -> Task:
        return await self.update_status(task_id, TaskStatus.PAUSED)

    async def resume(self, task_id: UUID) -> Task:
        return await self.update_status(task_id, TaskStatus.RUNNING)

    async def restore(self) -> int:
        return await self.store.restore(self._logic)

    async def get(self, task_id: UUID) -> Optional[Task]:
        return self._logic.get(task_id)

    async def list(self) -> List[Task]:
        return self._logic.list()

    async def delete(self, task_id: UUID) -> bool:
        async with self._async_lock:
            deleted = await self.store.delete(task_id)
            with self._logic._lock:
                existed_mem = self._logic._tasks.pop(task_id, None) is not None
            return deleted or existed_mem

    async def delete_many(self, task_ids: List[UUID]) -> int:
        if not task_ids:
            return 0
        async with self._async_lock:
            deleted_store = await self.store.delete_many(task_ids)
            deleted_mem = 0
            with self._logic._lock:
                for tid in task_ids:
                    if self._logic._tasks.pop(tid, None) is not None:
                        deleted_mem += 1
            return max(deleted_store, deleted_mem)

    async def get_events(self, task_id: UUID) -> List[tuple]:
        return await self.store.get_events(task_id)


def get_resumable_steps(steps: List[Union[Dict[str, Any], Any]]) -> List[Union[Dict[str, Any], Any]]:
    """Return list of steps from the first non-completed step onwards (idempotent step skipping)."""
    resumable = []
    skipping = True
    for s in steps:
        status = s.get("status") if isinstance(s, dict) else getattr(s, "status", None)
        if skipping and str(status).lower() in {"completed", "stepstatus.completed"}:
            continue
        skipping = False
        resumable.append(s)
    return resumable


def can_safely_resume_action(
    action: Union[Dict[str, Any], Any],
    precondition_verified: bool = False,
) -> tuple[bool, str]:
    """Evaluate whether an action can be safely resumed per task recovery policy.

    Returns (can_resume, reason).
    Only idempotent actions (idempotent=True or side_effect=False) can be retried automatically;
    non-idempotent actions (side_effect=True) require precondition verification.
    """
    if isinstance(action, dict):
        side_effect = action.get("side_effect", False)
        idempotent = action.get("idempotent", False)
        precondition = action.get("precondition") or action.get("expected_precondition")
        idempotency_key = action.get("idempotency_key")
    else:
        side_effect = getattr(action, "side_effect", False)
        idempotent = getattr(action, "idempotent", False)
        precondition = getattr(action, "precondition", None) or getattr(action, "expected_precondition", None)
        idempotency_key = getattr(action, "idempotency_key", None)

    if not side_effect:
        return True, "Safe to resume: action has no external side effects (side_effect=False)."
    if idempotent:
        return True, "Safe to resume: action is explicitly marked idempotent."
    if idempotency_key:
        return True, "Safe to resume: action has idempotency key for remote deduplication."
    if precondition and precondition_verified:
        return True, "Safe to resume: precondition verified before replay."

    return False, "Unsafe to blindly replay non-idempotent action with unverified external side effects."
