"""Repository interfaces for database access."""

from datetime import datetime
from typing import List, Optional
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sunday.db.models import Task, TaskEvent


class TaskRepository:
    """SQLAlchemy-backed task repository.

    SQL records are authoritative. This repository persists tasks, their
    status transitions, metadata, timestamps, and task events.
    """

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def add(self, task: Task) -> Task:
        self.session.add(task)
        await self.session.flush()
        return task

    async def get(self, task_id: UUID) -> Optional[Task]:
        result = await self.session.execute(select(Task).where(Task.id == str(task_id)))
        return result.scalar_one_or_none()

    async def list(self) -> List[Task]:
        result = await self.session.execute(select(Task))
        return list(result.scalars().all())

    async def list_by_status(self, status: str) -> List[Task]:
        result = await self.session.execute(
            select(Task).where(Task.status == status)
        )
        return list(result.scalars().all())

    async def save(self, task: Task) -> Task:
        await self.session.merge(task)
        await self.session.flush()
        return task

    async def add_event(
        self,
        task_id: UUID,
        event_type: str,
        payload: str = "{}",
    ) -> TaskEvent:
        event = TaskEvent(task_id=str(task_id), event_type=event_type, payload=payload)
        self.session.add(event)
        await self.session.flush()
        return event

    async def get_events(self, task_id: UUID) -> List[TaskEvent]:
        result = await self.session.execute(
            select(TaskEvent)
            .where(TaskEvent.task_id == str(task_id))
            .order_by(TaskEvent.created_at.asc())
        )
        return list(result.scalars().all())

    async def task_exists(self, task_id: UUID) -> bool:
        result = await self.session.execute(
            select(Task.id).where(Task.id == str(task_id))
        )
        return result.scalar_one_or_none() is not None

    async def updated_since(self, since: datetime) -> List[Task]:
        result = await self.session.execute(
            select(Task).where(Task.updated_at >= since)
        )
        return list(result.scalars().all())
