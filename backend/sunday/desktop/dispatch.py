"""Cloud-side facade dispatching Phase 5 Windows desktop tools through ToolExecutor and paired devices."""

from __future__ import annotations

from typing import Any, Dict, List, Optional
from uuid import UUID, uuid4

from sunday.cognition.schemas import ActionProposal
from sunday.tools.contracts import ToolResult
from sunday.tools.executor import ToolExecutor


def _desktop_target_binding(tool_id: str, arguments: Dict[str, Any]) -> str:
    hwnd = arguments.get("hwnd")
    proc = arguments.get("expected_process_name") or arguments.get("process_name") or ""
    if hwnd is not None:
        return f"window:{hwnd}:{proc}"[:255]
    return f"desktop:{tool_id}"


class CloudDesktopFacade:
    """Bounded Cloud Core facade for Phase 5 Windows UIA/Win32 tools."""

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
        account_id: str = "default",
        owner_id: str = "default",
        operating_mode: str = "local",
        offline_lock: str = "unlocked",
        autonomy_mode: str = "restricted",
        approved_roots: Optional[List[str]] = None,
        idempotency_key: Optional[UUID] = None,
        approval_id: Optional[UUID] = None,
        approval_receipt: Optional[str] = None,
        target_binding: Optional[str] = None,
    ) -> ToolResult:
        if not tool_id.startswith("desktop."):
            raise ValueError(f"CloudDesktopFacade only dispatches desktop.* tools, got '{tool_id}'")

        binding = target_binding or _desktop_target_binding(tool_id, arguments)
        proposal = ActionProposal(
            tool_id=tool_id,
            arguments=arguments,
            target_binding=binding,
        )
        extra_context: Dict[str, Any] = {
            "require_device_connected": True,
            "autonomy_mode": autonomy_mode,
        }
        if approved_roots:
            extra_context["approved_roots"] = list(approved_roots)
            extra_context["allowed_roots"] = list(approved_roots)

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
