"""Allowlisted progressive-disclosure Cloud ToolContracts for Phase 9 Skills."""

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
    ToolError,
)
from sunday.tools.registry import ToolRegistry


class ListSkillsInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled_only: bool = Field(default=True)


class ListSkillsOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    skills: List[Dict[str, Any]] = Field(default_factory=list)
    total: int = 0


class InspectSkillInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    skill_id: str = Field(..., min_length=3, max_length=128)
    version: Optional[str] = Field(default=None, max_length=32)


class InspectSkillOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    skill: Dict[str, Any]


def _default_skill_service_getter() -> Optional[Any]:
    try:
        from sunday.api import app as api_app
        return api_app.get_skill_service()
    except Exception:
        return None


def register_skill_tools(
    registry: ToolRegistry,
    *,
    skill_service_getter: Optional[Callable[[], Any]] = None,
) -> None:
    """Register progressive-disclosure skills.list and skills.inspect Cloud tools."""
    get_svc = skill_service_getter or _default_skill_service_getter

    async def _handle_list(args: ListSkillsInput, ctx: ToolContext) -> ListSkillsOutput:
        svc = get_svc()
        if svc is None:
            return ListSkillsOutput(skills=[], total=0)
        items = await svc.list_summaries(str(ctx.account_id), enabled_only=args.enabled_only)
        serialized = [s.model_dump(mode="json") for s in items]
        return ListSkillsOutput(skills=serialized, total=len(serialized))

    async def _handle_inspect(args: InspectSkillInput, ctx: ToolContext) -> InspectSkillOutput:
        svc = get_svc()
        if svc is None:
            raise ToolError("skill_service_unavailable", "Skill service is not initialized")
        rec = await svc.inspect_skill(str(ctx.account_id), args.skill_id, version=args.version)
        if rec is None:
            raise ToolError("not_found", f"Skill '{args.skill_id}' not found")
        return InspectSkillOutput(skill=rec.model_dump(mode="json"))

    registry.register(
        ToolContract(
            tool_id="skills.list",
            version="1",
            name="List Skills (Progressive Disclosure)",
            description="Discover compact summaries of reusable workflows available for the active account.",
            input_model=ListSkillsInput,
            output_model=ListSkillsOutput,
            side_effect_class=SideEffectClass.NONE,
            data_sensitivity="internal",
            supported_operating_modes=["local", "online", "auto"],
            offline_behavior=OfflineBehavior.SUPPORTED,
            idempotency=IdempotencyBehavior.IDEMPOTENT,
            execution_location=ExecutionLocation.CLOUD,
            handler=_handle_list,
        )
    )
    registry.register(
        ToolContract(
            tool_id="skills.inspect",
            version="1",
            name="Inspect Skill Procedure",
            description="Load full declarative steps, preconditions, and verification checks for one selected skill.",
            input_model=InspectSkillInput,
            output_model=InspectSkillOutput,
            side_effect_class=SideEffectClass.NONE,
            data_sensitivity="internal",
            supported_operating_modes=["local", "online", "auto"],
            offline_behavior=OfflineBehavior.SUPPORTED,
            idempotency=IdempotencyBehavior.IDEMPOTENT,
            execution_location=ExecutionLocation.CLOUD,
            handler=_handle_inspect,
        )
    )
