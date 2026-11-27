"""Cloud-side facade dispatching Phase 4 browser tools exclusively through ToolExecutor and paired devices."""

from __future__ import annotations

from typing import Any, Dict, List, Optional
from uuid import UUID, uuid4

from sunday.cognition.schemas import ActionProposal
from sunday.tools.contracts import ToolResult
from sunday.tools.executor import ToolExecutor


def _browser_target_binding(tool_id: str, arguments: Dict[str, Any]) -> str:
    session_id = str(arguments.get("session_id") or "default")
    tab_id = str(arguments.get("tab_id") or "active")
    url = str(arguments.get("url") or arguments.get("file_path") or tool_id)
    return f"browser:{session_id}:{tab_id}:{url}"[:255]


class CloudBrowserFacade:
    """Bounded Cloud Core facade for Phase 4 browser tools.

    Cloud Core never opens a PC browser or touches local cookies/profiles.
    Every action creates an ActionProposal and dispatches through ToolExecutor,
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
        account_id: str = "default",
        owner_id: str = "default",
        operating_mode: str = "online",
        offline_lock: str = "unlocked",
        autonomy_mode: str = "restricted",
        approved_roots: Optional[List[str]] = None,
        allowed_domains: Optional[List[str]] = None,
        allowed_internal_hosts: Optional[List[str]] = None,
        allow_local_files: bool = False,
        idempotency_key: Optional[UUID] = None,
        approval_id: Optional[UUID] = None,
        approval_receipt: Optional[str] = None,
        target_binding: Optional[str] = None,
    ) -> ToolResult:
        if not tool_id.startswith("browser."):
            raise ValueError(f"CloudBrowserFacade only dispatches browser.* tools, got '{tool_id}'")

        binding = target_binding or _browser_target_binding(tool_id, arguments)
        proposal = ActionProposal(
            tool_id=tool_id,
            arguments=arguments,
            target_binding=binding,
        )
        extra_context: Dict[str, Any] = {
            "require_device_connected": True,
            "autonomy_mode": autonomy_mode,
            "allow_local_files": allow_local_files,
        }
        if approved_roots:
            extra_context["approved_roots"] = list(approved_roots)
            extra_context["allowed_roots"] = list(approved_roots)
        if allowed_domains:
            extra_context["allowed_domains"] = list(allowed_domains)
        if allowed_internal_hosts:
            extra_context["allowed_internal_hosts"] = list(allowed_internal_hosts)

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
