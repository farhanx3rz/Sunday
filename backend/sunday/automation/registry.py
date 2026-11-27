"""Allowlisted read-only Cloud ToolContract for Phase 10 Scheduler inspection."""

from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional

from pydantic import BaseModel, ConfigDict, Field

from sunday.tools.contracts import (
    ExecutionLocation,
    IdempotencyBehavior,
    OfflineBehavior,
    SideEffectClass,
    ToolContext,
    ToolContract,
)
from sunday.tools.registry import ToolRegistry


class ListSchedulesInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Optional[str] = Field(default=None, max_length=32)


class ListSchedulesOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schedules: List[Dict[str, Any]] = Field(default_factory=list)
    total: int = 0


def _default_scheduler_getter() -> Optional[Any]:
    try:
        from sunday.api import app as api_app
        return api_app.get_scheduler_service()
    except Exception:
        return None


def register_scheduler_tools(
    registry: ToolRegistry,
    *,
    scheduler_getter: Optional[Callable[[], Any]] = None,
) -> None:
    """Register scheduler.list_schedules as a read-only Cloud ToolContract."""
    get_sched = scheduler_getter or _default_scheduler_getter

    async def _handle_list_schedules(args: ListSchedulesInput, ctx: ToolContext) -> ListSchedulesOutput:
        svc = get_sched()
        if svc is None:
            return ListSchedulesOutput(schedules=[], total=0)
        items = await svc.repo.list_schedules(str(ctx.account_id), status=args.status)
        serialized = [s.model_dump(mode="json") for s in items]
        return ListSchedulesOutput(schedules=serialized, total=len(serialized))

    registry.register(
        ToolContract(
            tool_id="scheduler.list_schedules",
            version="1",
            name="List Account Schedules",
            description="Inspect persistent scheduled and proactive automation tasks for the active account.",
            input_model=ListSchedulesInput,
            output_model=ListSchedulesOutput,
            side_effect_class=SideEffectClass.NONE,
            data_sensitivity="internal",
            supported_operating_modes=["local", "online", "auto"],
            offline_behavior=OfflineBehavior.SUPPORTED,
            idempotency=IdempotencyBehavior.IDEMPOTENT,
            execution_location=ExecutionLocation.CLOUD,
            handler=_handle_list_schedules,
        )
    )
