"""Code-owned allowlisted ToolRegistry for Sunday Phase 2."""

from __future__ import annotations

from datetime import datetime, timezone
import threading
from typing import Dict, List, Optional, Set, Tuple

from pydantic import BaseModel, ConfigDict, Field

from sunday.device_protocol.contracts import register_protocol_tool

from .contracts import (
    ExecutionLocation,
    IdempotencyBehavior,
    OfflineBehavior,
    SideEffectClass,
    ToolContext,
    ToolContract,
    ToolError,
)


# ---------------------------------------------------------------------------
# Baseline Safe Built-In Contracts
# ---------------------------------------------------------------------------

class _ClockInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    timezone: str = Field(default="UTC", max_length=64)


class _ClockOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    utc_iso: str
    operating_mode: str


class _EchoInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    message: str = Field(..., min_length=1, max_length=4096)


class _EchoOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    echoed: str
    length: int


class _DiagnosticsInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    probe: str = Field(default="health", min_length=1, max_length=64)


class _DiagnosticsOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: str
    probe: str
    details: Dict[str, str] = Field(default_factory=dict)


class _RestrictedActionInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target: str = Field(..., min_length=1, max_length=255)
    operation: str = Field(..., min_length=1, max_length=64)


class _RestrictedActionOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    applied: bool
    target: str
    operation: str


class _RunCommandInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    command: str = Field(..., min_length=1, max_length=4096)
    cwd: Optional[str] = Field(default=None, max_length=1024)
    timeout: Optional[float] = Field(default=None, gt=0, le=1800.0)


class _RunCommandOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    command: str
    return_code: int
    stdout: str
    stderr: str


async def _handle_clock(args: _ClockInput, ctx: ToolContext) -> _ClockOutput:
    return _ClockOutput(
        utc_iso=datetime.now(timezone.utc).isoformat(),
        operating_mode=ctx.operating_mode,
    )


async def _handle_echo(args: _EchoInput, ctx: ToolContext) -> _EchoOutput:
    return _EchoOutput(echoed=args.message, length=len(args.message))


async def _handle_restricted(args: _RestrictedActionInput, ctx: ToolContext) -> _RestrictedActionOutput:
    return _RestrictedActionOutput(applied=True, target=args.target, operation=args.operation)


class ToolRegistry:
    """Explicit, code-owned allowlisted tool registry."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._contracts: Dict[Tuple[str, str], ToolContract] = {}
        self._latest_version: Dict[str, str] = {}
        self._frozen = False

    def freeze(self) -> None:
        """Prevent further dynamic tool registration once bootstrapped."""
        with self._lock:
            self._frozen = True

    @property
    def is_frozen(self) -> bool:
        with self._lock:
            return self._frozen

    def register(self, contract: ToolContract, *, allow_override: bool = False) -> None:
        with self._lock:
            if self._frozen:
                raise ToolError("permission_denied", "ToolRegistry is frozen; dynamic registration forbidden")
            key = (contract.tool_id, contract.version)
            if key in self._contracts and not allow_override:
                raise ToolError("validation_error", f"Tool '{contract.tool_id}' v{contract.version} already registered")
            self._contracts[key] = contract
            self._latest_version[contract.tool_id] = contract.version

    def get(self, tool_id: str, version: Optional[str] = None) -> Optional[ToolContract]:
        with self._lock:
            ver = version or self._latest_version.get(tool_id)
            if ver is None:
                return None
            return self._contracts.get((tool_id, ver))

    def require(self, tool_id: str, version: Optional[str] = None) -> ToolContract:
        contract = self.get(tool_id, version=version)
        if contract is None:
            raise ToolError("tool_not_found", f"Tool '{tool_id}' is not registered in the allowlisted registry")
        if not contract.enabled:
            raise ToolError("tool_disabled", f"Tool '{tool_id}' is centrally disabled")
        return contract

    def disable(self, tool_id: str, version: Optional[str] = None) -> None:
        with self._lock:
            ver = version or self._latest_version.get(tool_id)
            if ver is None or (tool_id, ver) not in self._contracts:
                raise ToolError("tool_not_found", f"Tool '{tool_id}' not found")
            self._contracts[(tool_id, ver)].enabled = False

    def enable(self, tool_id: str, version: Optional[str] = None) -> None:
        with self._lock:
            ver = version or self._latest_version.get(tool_id)
            if ver is None or (tool_id, ver) not in self._contracts:
                raise ToolError("tool_not_found", f"Tool '{tool_id}' not found")
            self._contracts[(tool_id, ver)].enabled = True

    def list_tools(
        self,
        *,
        include_disabled: bool = True,
        execution_location: Optional[ExecutionLocation] = None,
    ) -> List[ToolContract]:
        with self._lock:
            items = list(self._contracts.values())
            if not include_disabled:
                items = [c for c in items if c.enabled]
            if execution_location is not None:
                items = [c for c in items if c.execution_location == execution_location]
            return sorted(items, key=lambda c: (c.tool_id, c.version))

    def allowed_worker_tool_ids(self) -> Set[str]:
        with self._lock:
            return {
                c.tool_id
                for c in self._contracts.values()
                if c.enabled and c.execution_location == ExecutionLocation.PAIRED_DEVICE
            }


def create_default_tool_registry(*, freeze: bool = False, model_gateway: Optional[object] = None) -> ToolRegistry:
    """Create the default code-owned registry with baseline Phase 2–6 contracts."""
    reg = ToolRegistry()
    reg.register(
        ToolContract(
            tool_id="system.clock",
            version="1",
            name="System Clock",
            description="Read current UTC time and operating mode from Sunday Core.",
            input_model=_ClockInput,
            output_model=_ClockOutput,
            side_effect_class=SideEffectClass.NONE,
            data_sensitivity="public",
            supported_operating_modes=["local", "online", "auto"],
            offline_behavior=OfflineBehavior.SUPPORTED,
            idempotency=IdempotencyBehavior.IDEMPOTENT,
            execution_location=ExecutionLocation.CLOUD,
            handler=_handle_clock,
        )
    )
    reg.register(
        ToolContract(
            tool_id="system.echo",
            version="1",
            name="System Echo",
            description="Validate and echo text payload deterministically.",
            input_model=_EchoInput,
            output_model=_EchoOutput,
            side_effect_class=SideEffectClass.NONE,
            data_sensitivity="public",
            supported_operating_modes=["local", "online", "auto"],
            offline_behavior=OfflineBehavior.SUPPORTED,
            idempotency=IdempotencyBehavior.IDEMPOTENT,
            execution_location=ExecutionLocation.CLOUD,
            handler=_handle_echo,
        )
    )
    reg.register(
        ToolContract(
            tool_id="worker.diagnostics",
            version="1",
            name="Worker Diagnostics",
            description="Read-only diagnostics probe executed on an authenticated paired device.",
            input_model=_DiagnosticsInput,
            output_model=_DiagnosticsOutput,
            side_effect_class=SideEffectClass.NONE,
            data_sensitivity="internal",
            supported_operating_modes=["local", "online", "auto"],
            offline_behavior=OfflineBehavior.SUPPORTED,
            idempotency=IdempotencyBehavior.IDEMPOTENT,
            execution_location=ExecutionLocation.PAIRED_DEVICE,
            required_device_capabilities=["worker.diagnostics"],
        )
    )
    reg.register(
        ToolContract(
            tool_id="system.restricted_action",
            version="1",
            name="Restricted Destructive Action",
            description="Controlled mutating capability requiring exact hash-bound human approval.",
            input_model=_RestrictedActionInput,
            output_model=_RestrictedActionOutput,
            side_effect_class=SideEffectClass.DESTRUCTIVE,
            data_sensitivity="internal",
            supported_operating_modes=["local", "online", "auto"],
            offline_behavior=OfflineBehavior.SUPPORTED,
            idempotency=IdempotencyBehavior.IDEMPOTENCY_KEY_REQUIRED,
            execution_location=ExecutionLocation.CLOUD,
            requires_explicit_approval=True,
            handler=_handle_restricted,
        )
    )
    reg.register(
        ToolContract(
            tool_id="system.run_command",
            version="1",
            name="Run System Command",
            description="Execute a shell/test command on the paired PC Worker in Full Autonomy mode.",
            input_model=_RunCommandInput,
            output_model=_RunCommandOutput,
            side_effect_class=SideEffectClass.DESTRUCTIVE,
            data_sensitivity="internal",
            supported_operating_modes=["local", "online", "auto"],
            offline_behavior=OfflineBehavior.SUPPORTED,
            idempotency=IdempotencyBehavior.IDEMPOTENCY_KEY_REQUIRED,
            execution_location=ExecutionLocation.PAIRED_DEVICE,
            required_device_capabilities=["system.run_command"],
            requires_explicit_approval=True,
            timeout_seconds=1800.0,
            handler=None,
        )
    )
    register_protocol_tool("system.run_command")
    from sunday.files.registry import register_filesystem_tools
    from sunday.browser.registry import register_browser_tools
    from sunday.desktop.registry import register_desktop_tools
    from sunday.vision.registry import register_vision_tools
    from sunday.memory.tools import register_memory_tools
    from sunday.research.registry import register_research_tools
    from sunday.automation.registry import register_scheduler_tools
    from sunday.skills.registry import register_skill_tools
    from sunday.autonomy.registry import register_autonomy_tools
    from sunday.tools.control_plane_tools import register_control_plane_tools
    from sunday.tools.productivity_tools import register_productivity_tools

    register_filesystem_tools(reg)
    register_browser_tools(reg)
    register_desktop_tools(reg)
    register_vision_tools(reg, model_gateway=model_gateway)
    register_memory_tools(reg)
    register_research_tools(reg, model_gateway=model_gateway)
    register_scheduler_tools(reg)
    register_skill_tools(reg)
    register_autonomy_tools(reg)
    register_control_plane_tools(reg)
    register_productivity_tools(reg)
    if freeze:
        reg.freeze()
    return reg
