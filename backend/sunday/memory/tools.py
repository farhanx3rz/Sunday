"""Hermes / MemGPT real-time working memory and Cognee archival graph tools.

Registers explicit allowlisted ToolContracts so the LLM / Cognitive Core can inspect,
curate, append, replace, and insert durable memories and graph relations in real time
during thought and response generation.
"""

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


class CoreMemoryAppendInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    block: str = Field(
        default="human",
        description="Working memory block name: human | persona | active_goals | scratchpad",
    )
    content: str = Field(..., min_length=1, max_length=2000, description="Fact or note to append")


class CoreMemoryAppendOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    block: str
    updated_text: str
    mirrored_memory_id: Optional[str] = None


class CoreMemoryReplaceInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    block: str = Field(
        default="human",
        description="Working memory block name: human | persona | active_goals | scratchpad",
    )
    old_content: str = Field(..., min_length=1, max_length=1000, description="Substring to replace")
    new_content: str = Field(..., max_length=2000, description="Replacement text (empty to remove)")


class CoreMemoryReplaceOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    block: str
    updated_text: str
    replaced: bool


class ArchivalMemoryInsertInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    content: str = Field(..., min_length=2, max_length=2000, description="Durable knowledge statement")
    memory_type: str = Field(default="semantic", description="semantic | episodic | preference | procedural | working")
    project_tag: Optional[str] = Field(default=None, max_length=120)
    relation_target: Optional[str] = Field(default=None, max_length=120, description="Optional entity/concept to link")
    relation_type: str = Field(default="relates_to", max_length=50)


class ArchivalMemoryInsertOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    memory_id: str
    content: str
    entities: List[str] = Field(default_factory=list)
    triples: List[Dict[str, Any]] = Field(default_factory=list)
    hub_key: str = "Personal"


class ArchivalMemorySearchInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: str = Field(..., min_length=1, max_length=500, description="Search query for archival memory & graph")
    limit: int = Field(default=8, ge=1, le=30)


class ArchivalMemorySearchOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: str
    results: List[Dict[str, Any]] = Field(default_factory=list)
    total: int = 0


def _default_memory_bridge_getter() -> Optional[Any]:
    try:
        from sunday.api import app as api_app
        return api_app.get_memory_bridge()
    except Exception:
        return None


def build_memory_tool_contracts(
    memory_bridge_getter: Optional[Callable[[], Any]] = None,
) -> List[ToolContract]:
    """Return code-owned contracts for the 4 Hermes/MemGPT & Cognee memory tools."""
    get_bridge = memory_bridge_getter or _default_memory_bridge_getter

    def _effective_owner(ctx: ToolContext) -> str:
        own = str(getattr(ctx, "owner_id", "") or "").strip()
        acc = str(getattr(ctx, "account_id", "") or "").strip()
        if (not own or own == "default") and acc and acc != "default":
            return acc
        return own or acc

    async def _require_bridge() -> Any:
        bridge = get_bridge()
        if bridge is None:
            raise ToolError("memory_unavailable", "Persistent SQL memory bridge is not initialized")
        return bridge

    async def _handle_core_append(args: CoreMemoryAppendInput, ctx: ToolContext) -> CoreMemoryAppendOutput:
        bridge = await _require_bridge()
        res = await bridge.execute_self_edit(
            account_id=ctx.account_id,
            owner_id=_effective_owner(ctx),
            action="core_append",
            block=args.block,
            content=args.content,
        )
        return CoreMemoryAppendOutput(
            block=res["block"],
            updated_text=res["updated_text"],
            mirrored_memory_id=res.get("memory_id"),
        )

    async def _handle_core_replace(args: CoreMemoryReplaceInput, ctx: ToolContext) -> CoreMemoryReplaceOutput:
        bridge = await _require_bridge()
        res = await bridge.execute_self_edit(
            account_id=ctx.account_id,
            owner_id=_effective_owner(ctx),
            action="core_replace",
            block=args.block,
            old_content=args.old_content,
            content=args.new_content,
        )
        return CoreMemoryReplaceOutput(
            block=res["block"],
            updated_text=res["updated_text"],
            replaced=bool(res.get("replaced", False)),
        )

    async def _handle_archival_insert(args: ArchivalMemoryInsertInput, ctx: ToolContext) -> ArchivalMemoryInsertOutput:
        bridge = await _require_bridge()
        res = await bridge.execute_self_edit(
            account_id=ctx.account_id,
            owner_id=_effective_owner(ctx),
            action="archival_insert",
            content=args.content,
            memory_type=args.memory_type,
            project_tag=args.project_tag,
            relation_target=args.relation_target,
            relation_type=args.relation_type,
        )
        return ArchivalMemoryInsertOutput(
            memory_id=res["memory_id"],
            content=res["content"],
            entities=res.get("entities", []),
            triples=res.get("triples", []),
            hub_key=res.get("hub_key", "Personal"),
        )

    async def _handle_archival_search(args: ArchivalMemorySearchInput, ctx: ToolContext) -> ArchivalMemorySearchOutput:
        bridge = await _require_bridge()
        is_online = str(ctx.operating_mode).lower() != "local" and str(ctx.offline_lock).lower() != "locked"
        recalled = await bridge.retrieve(
            account_id=ctx.account_id,
            owner_id=_effective_owner(ctx),
            query=args.query,
            is_online_model=is_online,
            limit=args.limit,
        )
        items = [
            {
                "id": str(r.id),
                "content": r.content,
                "memory_type": str(r.memory_type),
                "score": float(r.score),
            }
            for r in recalled
        ]
        return ArchivalMemorySearchOutput(query=args.query, results=items, total=len(items))

    return [
        ToolContract(
            tool_id="memory.core_append",
            version="1",
            name="Core Working Memory Append",
            description="Append a key fact or goal to Sunday's Hermes/MemGPT working memory block in real time.",
            input_model=CoreMemoryAppendInput,
            output_model=CoreMemoryAppendOutput,
            side_effect_class=SideEffectClass.REVERSIBLE,
            required_capabilities=["memory"],
            data_sensitivity="internal",
            supported_operating_modes=["local", "online", "auto"],
            offline_behavior=OfflineBehavior.SUPPORTED,
            idempotency=IdempotencyBehavior.IDEMPOTENT,
            execution_location=ExecutionLocation.CLOUD,
            handler=_handle_core_append,
        ),
        ToolContract(
            tool_id="memory.core_replace",
            version="1",
            name="Core Working Memory Replace",
            description="Update or replace text inside Sunday's working memory block when user state changes.",
            input_model=CoreMemoryReplaceInput,
            output_model=CoreMemoryReplaceOutput,
            side_effect_class=SideEffectClass.REVERSIBLE,
            required_capabilities=["memory"],
            data_sensitivity="internal",
            supported_operating_modes=["local", "online", "auto"],
            offline_behavior=OfflineBehavior.SUPPORTED,
            idempotency=IdempotencyBehavior.IDEMPOTENT,
            execution_location=ExecutionLocation.CLOUD,
            handler=_handle_core_replace,
        ),
        ToolContract(
            tool_id="memory.archival_insert",
            version="1",
            name="Archival Memory & Graph Insert",
            description="Insert a durable memory and Cognee knowledge graph triple/relation immediately.",
            input_model=ArchivalMemoryInsertInput,
            output_model=ArchivalMemoryInsertOutput,
            side_effect_class=SideEffectClass.REVERSIBLE,
            required_capabilities=["memory"],
            data_sensitivity="internal",
            supported_operating_modes=["local", "online", "auto"],
            offline_behavior=OfflineBehavior.SUPPORTED,
            idempotency=IdempotencyBehavior.IDEMPOTENT,
            execution_location=ExecutionLocation.CLOUD,
            handler=_handle_archival_insert,
        ),
        ToolContract(
            tool_id="memory.archival_search",
            version="1",
            name="Archival Memory & Graph Search",
            description="Search archival memories and traverse Cognee knowledge graph relationships.",
            input_model=ArchivalMemorySearchInput,
            output_model=ArchivalMemorySearchOutput,
            side_effect_class=SideEffectClass.NONE,
            required_capabilities=["memory"],
            data_sensitivity="internal",
            supported_operating_modes=["local", "online", "auto"],
            offline_behavior=OfflineBehavior.SUPPORTED,
            idempotency=IdempotencyBehavior.IDEMPOTENT,
            execution_location=ExecutionLocation.CLOUD,
            handler=_handle_archival_search,
        ),
    ]


def register_memory_tools(
    registry: ToolRegistry,
    memory_bridge_getter: Optional[Callable[[], Any]] = None,
) -> None:
    """Register all Hermes/MemGPT & Cognee memory tools into ToolRegistry."""
    for contract in build_memory_tool_contracts(memory_bridge_getter=memory_bridge_getter):
        if registry.get(contract.tool_id, version=contract.version) is None:
            registry.register(contract)
