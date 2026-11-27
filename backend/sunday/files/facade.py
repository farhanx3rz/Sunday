"""Cloud-side facade dispatching filesystem operations exclusively through ToolExecutor and paired devices."""

from __future__ import annotations

from typing import Any, Dict, List, Optional
from uuid import UUID, uuid4

from sunday.cognition.schemas import ActionProposal
from sunday.tools.contracts import ToolResult
from sunday.tools.executor import ToolExecutor


def _primary_target_from_arguments(tool_id: str, arguments: Dict[str, Any]) -> str:
    for key in ("path", "url", "output_path", "destination_path", "source_path", "root_path", "file_a"):
        val = arguments.get(key)
        if val:
            return str(val)
    return f"files:{tool_id}"


class CloudFilesystemFacade:
    """Bounded Cloud Core facade for Phase 3 filesystem tools.

    Cloud Core never opens, browses, or mounts the PC filesystem directly.
    Every operation constructs an ActionProposal and routes through ToolExecutor,
    PermissionBroker, and the paired PC device lease channel.
    """

    def __init__(self, executor: ToolExecutor) -> None:
        self.executor = executor

    async def invoke(
        self,
        tool_id: str,
        arguments: Dict[str, Any],
        *,
        task_id: UUID,
        step_id: str,
        device_id: Optional[UUID],
        approved_roots: List[str],
        account_id: str = "default",
        owner_id: str = "default",
        operating_mode: str = "local",
        offline_lock: str = "unlocked",
        idempotency_key: Optional[UUID] = None,
        approval_id: Optional[UUID] = None,
        approval_receipt: Optional[str] = None,
        target_exists: Optional[bool] = None,
        allow_out_of_root_with_approval: bool = False,
        target_binding: Optional[str] = None,
    ) -> ToolResult:
        if not tool_id.startswith("files."):
            raise ValueError(f"CloudFilesystemFacade only dispatches files.* tools, got '{tool_id}'")

        binding = target_binding or _primary_target_from_arguments(tool_id, arguments)
        proposal = ActionProposal(
            tool_id=tool_id,
            arguments=arguments,
            target_binding=binding,
        )
        extra_context: Dict[str, Any] = {
            "approved_roots": list(approved_roots),
            "allowed_roots": list(approved_roots),
            "require_device_connected": True,
            "allow_out_of_root_with_approval": allow_out_of_root_with_approval,
        }
        if target_exists is not None:
            extra_context["target_exists"] = target_exists

        eff_idem = idempotency_key or uuid4()
        return await self.executor.execute(
            proposal,
            task_id=task_id,
            step_id=step_id,
            account_id=account_id,
            owner_id=owner_id,
            device_id=device_id,
            operating_mode=operating_mode,
            offline_lock=offline_lock,
            idempotency_key=eff_idem,
            approval_id=approval_id,
            approval_receipt=approval_receipt,
            extra_context=extra_context,
        )
