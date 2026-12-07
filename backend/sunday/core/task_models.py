"""Typed Pydantic task contracts for Sunday Core."""

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, Optional
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field


class TaskType(str, Enum):
    """Categories of tasks Sunday can execute."""

    UNKNOWN = "unknown"
    QUERY = "query"
    RESEARCH = "research"
    AUTOMATION = "automation"
    DOCUMENT = "document"
    SYSTEM = "system"


class TaskStatus(str, Enum):
    """Lifecycle states of a task."""

    CREATED = "created"
    PLANNING = "planning"
    WAITING_APPROVAL = "waiting_approval"
    QUEUED = "queued"
    RUNNING = "running"
    VERIFYING = "verifying"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    PAUSED = "paused"
    INTERRUPTED = "interrupted"

    def is_terminal(self) -> bool:
        return self in {
            TaskStatus.COMPLETED,
            TaskStatus.FAILED,
            TaskStatus.CANCELLED,
        }

    def is_active(self) -> bool:
        return self in {
            TaskStatus.CREATED,
            TaskStatus.PLANNING,
            TaskStatus.WAITING_APPROVAL,
            TaskStatus.QUEUED,
            TaskStatus.RUNNING,
            TaskStatus.VERIFYING,
            TaskStatus.PAUSED,
            TaskStatus.INTERRUPTED,
        }


class TaskBase(BaseModel):
    user_request: str = Field(..., min_length=1)
    task_type: TaskType = TaskType.UNKNOWN
    parent_task_id: Optional[UUID] = None
    metadata: Dict[str, Any] = Field(default_factory=dict)


class TaskCreate(TaskBase):
    """Request to create a new task."""


class TaskUpdate(BaseModel):
    """Mutable fields for updating a task."""

    status: Optional[TaskStatus] = None
    result: Optional[str] = None
    error: Optional[str] = None
    cancelled: Optional[bool] = None
    metadata: Optional[Dict[str, Any]] = None


class Task(TaskBase):
    """Authoritative task record."""

    id: UUID = Field(default_factory=uuid4)
    status: TaskStatus = TaskStatus.CREATED
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc).replace(tzinfo=None))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc).replace(tzinfo=None))
    result: Optional[str] = None
    error: Optional[str] = None
    cancelled: bool = False
    version: int = 1

    def mark_updated(self) -> None:
        self.updated_at = datetime.now(timezone.utc).replace(tzinfo=None)

    model_config = ConfigDict(from_attributes=True)
