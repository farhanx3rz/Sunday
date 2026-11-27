"""Canonical Phase 2 Tool contracts: ToolContract, ToolContext, ToolResult, ToolError."""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any, Callable, Dict, List, Optional, Type
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ExecutionLocation(str, Enum):
    CLOUD = "cloud"
    PAIRED_DEVICE = "paired_device"


class SideEffectClass(str, Enum):
    NONE = "none"
    REVERSIBLE = "reversible"
    EXTERNAL_MUTATING = "external_mutating"
    DESTRUCTIVE = "destructive"


class OfflineBehavior(str, Enum):
    SUPPORTED = "supported"
    DEGRADED = "degraded"
    BLOCKED = "blocked"


class IdempotencyBehavior(str, Enum):
    IDEMPOTENT = "idempotent"
    IDEMPOTENCY_KEY_REQUIRED = "idempotency_key_required"
    NON_IDEMPOTENT = "non_idempotent"


class ToolErrorDetail(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str
    message: str
    retryable: bool = False
    details: Dict[str, Any] = Field(default_factory=dict)


class ToolError(Exception):
    """Structured error raised during tool validation, authorization, or execution."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        retryable: bool = False,
        details: Optional[Dict[str, Any]] = None,
    ) -> None:
        self.detail = ToolErrorDetail(
            code=code,
            message=message,
            retryable=retryable,
            details=details or {},
        )
        super().__init__(f"[{code}] {message}")


class ToolContract(BaseModel):
    """Code-owned declarative capability contract registered in ToolRegistry."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    tool_id: str = Field(..., min_length=1, max_length=128)
    version: str = Field(default="1", min_length=1, max_length=32)
    name: str = Field(..., min_length=1, max_length=128)
    description: str = Field(..., min_length=1, max_length=1024)
    input_model: Type[BaseModel] = Field(..., exclude=True)
    output_model: Type[BaseModel] = Field(..., exclude=True)
    side_effect_class: SideEffectClass = SideEffectClass.NONE
    required_capabilities: List[str] = Field(default_factory=list)
    data_sensitivity: str = "internal"
    supported_operating_modes: List[str] = Field(default_factory=lambda: ["local", "online", "auto"])
    offline_behavior: OfflineBehavior = OfflineBehavior.SUPPORTED
    timeout_seconds: float = Field(default=30.0, gt=0.0)
    max_concurrency: int = Field(default=4, ge=1)
    cancellable: bool = True
    idempotency: IdempotencyBehavior = IdempotencyBehavior.IDEMPOTENT
    max_retries: int = Field(default=0, ge=0)
    verification_method: str = "output_schema"
    platforms: List[str] = Field(default_factory=lambda: ["windows", "linux", "darwin"])
    execution_location: ExecutionLocation = ExecutionLocation.CLOUD
    required_device_capabilities: List[str] = Field(default_factory=list)
    min_worker_protocol_version: str = "1.0"
    requires_interactive_session: bool = False
    allow_result_upload: bool = True
    requires_explicit_approval: bool = False
    enabled: bool = True
    handler: Optional[Callable[[Any, "ToolContext"], Any]] = Field(default=None, exclude=True)
    verifier: Optional[Callable[[Any, Any, "ToolContext"], bool]] = Field(default=None, exclude=True)

    @model_validator(mode="after")
    def _enforce_non_idempotent_retries(self) -> "ToolContract":
        if self.idempotency == IdempotencyBehavior.NON_IDEMPOTENT and self.max_retries > 0:
            raise ValueError("NON_IDEMPOTENT tools must have max_retries == 0")
        return self

    def input_schema(self) -> Dict[str, Any]:
        return self.input_model.model_json_schema()

    def output_schema(self) -> Dict[str, Any]:
        return self.output_model.model_json_schema()

    def to_metadata_dict(self) -> Dict[str, Any]:
        return {
            "tool_id": self.tool_id,
            "version": self.version,
            "name": self.name,
            "description": self.description,
            "input_schema": self.input_schema(),
            "output_schema": self.output_schema(),
            "side_effect_class": self.side_effect_class.value,
            "required_capabilities": list(self.required_capabilities),
            "data_sensitivity": self.data_sensitivity,
            "supported_operating_modes": list(self.supported_operating_modes),
            "offline_behavior": self.offline_behavior.value,
            "timeout_seconds": self.timeout_seconds,
            "max_concurrency": self.max_concurrency,
            "cancellable": self.cancellable,
            "idempotency": self.idempotency.value,
            "max_retries": self.max_retries,
            "verification_method": self.verification_method,
            "platforms": list(self.platforms),
            "execution_location": self.execution_location.value,
            "required_device_capabilities": list(self.required_device_capabilities),
            "min_worker_protocol_version": self.min_worker_protocol_version,
            "requires_interactive_session": self.requires_interactive_session,
            "allow_result_upload": self.allow_result_upload,
            "requires_explicit_approval": self.requires_explicit_approval,
            "enabled": self.enabled,
        }


class ToolContext(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    invocation_id: UUID = Field(default_factory=uuid4)
    task_id: UUID
    step_id: str = Field(..., min_length=1, max_length=128)
    account_id: str = Field(..., min_length=1, max_length=64)
    owner_id: str = Field(..., min_length=1, max_length=64)
    principal: str = "system"
    device_id: Optional[UUID] = None
    working_directory: Optional[str] = None
    approved_roots: List[str] = Field(default_factory=list)
    resource_scope: List[str] = Field(default_factory=list)
    operating_mode: str = "local"
    offline_lock: str = "unlocked"
    autonomy_mode: str = "restricted"
    deadline: Optional[datetime] = None
    approved_proposal_hash: str
    approval_receipt: Optional[str] = None
    idempotency_key: Optional[UUID] = None
    audit_correlation_id: UUID = Field(default_factory=uuid4)
    cancellation_event: Optional[Any] = Field(default=None, exclude=True)


class ToolResult(BaseModel):
    invocation_id: UUID
    task_id: UUID
    step_id: str
    tool_id: str
    tool_version: str = "1"
    execution_location: ExecutionLocation
    success: bool
    output: Dict[str, Any] = Field(default_factory=dict)
    summary: str = ""
    evidence_refs: List[str] = Field(default_factory=list)
    changed_resources: List[str] = Field(default_factory=list)
    exit_code: int = 0
    duration_ms: float = 0.0
    retryable: bool = False
    verified: bool = False
    dispatch_state: str = "completed"
    error: Optional[ToolErrorDetail] = None
