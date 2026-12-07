"""Typed Pydantic v2 contracts for Sunday Cognitive Core.

Defines the core data models for the 9-stage reasoning cycle:
- Intent: Extracted intent from user request.
- StepStatus: Lifecycle state of a plan step.
- PlanStep: Discrete node within a declarative plan graph.
- ActionProposal: Proposed tool invocation with cryptographic canonical hash binding.
- CognitiveResult: Final outcome recommendation from reasoning cycle.
- CognitiveThoughtChunk: Public operational progress chunk (zero private CoT leakage).
- StepObservation: Sanitized execution output for context paging and evaluation.
"""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
import hashlib
import json
from typing import Any, Dict, List, Optional, Union
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from sunday.cognition.errors import (
    PrivateCoTLeakageError,
    ProposalHashMismatchError,
)
from sunday.intelligence.task_classifier import PrivacyLevel


# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------

class StepStatus(str, Enum):
    """Lifecycle state of a plan step."""
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    SKIPPED = "skipped"
    CANCELLED = "cancelled"
    WAITING_APPROVAL = "waiting_approval"

    def is_terminal(self) -> bool:
        return self in {StepStatus.COMPLETED, StepStatus.FAILED, StepStatus.SKIPPED, StepStatus.CANCELLED}

    def is_successful(self) -> bool:
        return self == StepStatus.COMPLETED


# ---------------------------------------------------------------------------
# Canonical Proposal Hashing
# ---------------------------------------------------------------------------

def compute_canonical_proposal_hash(
    tool_id: Optional[str] = None,
    arguments: Optional[Dict[str, Any]] = None,
    target_binding: Optional[str] = None,
    *,
    tool_name: Optional[str] = None,
) -> str:
    """Compute deterministic SHA-256 hash over canonical JSON-encoded action parameters.

    Invariants:
    1. Keys are sorted alphabetically.
    2. Compact separators (',', ':') eliminate whitespace variance.
    3. Canonical dictionary binds:
       - 'arguments': dictionary of arguments
       - 'target_binding': string or None
       - 'tool_name': string tool identifier (for backwards compatibility)
    """
    effective_tool = tool_id or tool_name or ""
    canonical_dict = {
        "arguments": arguments if arguments is not None else {},
        "target_binding": target_binding,
        "tool_name": effective_tool,
    }
    canonical_bytes = json.dumps(
        canonical_dict,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    ).encode("utf-8")
    return hashlib.sha256(canonical_bytes).hexdigest()


# ---------------------------------------------------------------------------
# Core Schemas
# ---------------------------------------------------------------------------

class Intent(BaseModel):
    """Extracted intent from a natural-language task request."""

    model_config = ConfigDict(populate_by_name=True)

    task_id: UUID = Field(default_factory=uuid4, description="Unique task identifier")
    goal: str = Field(..., min_length=1, description="Primary goal to achieve")
    constraints: List[str] = Field(default_factory=list, description="Execution and safety constraints")
    success_criteria: List[str] = Field(default_factory=list, description="Measurable criteria for completion")
    task_category: str = Field(default="general", alias="category", description="Broad task category")
    privacy_level: Union[PrivacyLevel, str] = Field(default=PrivacyLevel.INTERNAL, description="Task sensitivity level")
    deadline: Optional[datetime] = Field(default=None, description="Optional deadline")
    time_budget_seconds: Optional[float] = Field(default=None, ge=0.0, description="Optional time budget")
    clarification_required: bool = Field(default=False, description="Whether user clarification is needed")
    clarification_reason: Optional[str] = Field(default=None, description="Reason why clarification is needed")
    confidence: float = Field(default=1.0, ge=0.0, le=1.0, description="Extraction confidence score")

    @field_validator("privacy_level", mode="before")
    @classmethod
    def normalize_privacy_level(cls, v: Any) -> PrivacyLevel:
        if isinstance(v, PrivacyLevel):
            return v
        if isinstance(v, str):
            try:
                return PrivacyLevel(v.lower())
            except ValueError:
                return PrivacyLevel.INTERNAL
        return PrivacyLevel.INTERNAL

    @property
    def category(self) -> str:
        return self.task_category


class ActionProposal(BaseModel):
    """Action proposal submitted to ExecutionPolicy for authorization before execution."""

    model_config = ConfigDict(populate_by_name=True)

    action_id: str = Field(default_factory=lambda: str(uuid4()), description="Unique action ID")
    tool_id: str = Field(..., alias="tool_name", description="Target tool identifier")
    arguments: Dict[str, Any] = Field(default_factory=dict, description="Arguments for tool execution")
    rationale: str = Field(default="", description="Reasoning justifying why this action is necessary")
    target_binding: Optional[str] = Field(default=None, description="Target environment/resource binding")
    expected_precondition: Optional[str] = Field(default=None, alias="precondition", description="Precondition required before execution")
    postcondition: Optional[str] = Field(default=None, description="Expected state change after execution")
    side_effect: bool = Field(default=False, description="Whether action mutates external state")
    risk_category: str = Field(default="low", description="Risk assessment category (low, medium, high)")
    privacy_classification: str = Field(default="internal", description="Data privacy classification")
    timeout_seconds: float = Field(default=30.0, ge=0.0, alias="timeout", description="Execution timeout in seconds")
    proposal_hash: str = Field(default="", alias="canonical_proposal_hash", description="Canonical SHA-256 hash")

    def model_post_init(self, __context: Any) -> None:
        if not self.proposal_hash:
            self.proposal_hash = compute_canonical_proposal_hash(
                tool_id=self.tool_id,
                arguments=self.arguments,
                target_binding=self.target_binding,
            )

    @property
    def tool_name(self) -> str:
        return self.tool_id

    @property
    def canonical_proposal_hash(self) -> str:
        return self.proposal_hash

    @property
    def precondition(self) -> Optional[str]:
        return self.expected_precondition

    @property
    def timeout(self) -> float:
        return self.timeout_seconds

    def verify_hash(self) -> bool:
        """Verify that proposal_hash matches current tool_id, arguments, and target_binding."""
        expected = compute_canonical_proposal_hash(
            tool_id=self.tool_id,
            arguments=self.arguments,
            target_binding=self.target_binding,
        )
        return self.proposal_hash == expected

    def validate_integrity(self) -> None:
        """Raise ProposalHashMismatchError if parameters have been tampered with."""
        if not self.verify_hash():
            raise ProposalHashMismatchError(
                f"ActionProposal {self.action_id} hash verification failed: recorded={self.proposal_hash}"
            )


class PlanStep(BaseModel):
    """Discrete step within a declarative plan graph."""

    model_config = ConfigDict(populate_by_name=True)

    step_id: str = Field(..., description="Step identifier")
    description: str = Field(..., min_length=1, description="Description of the step")
    depends_on: List[str] = Field(default_factory=list, description="IDs of steps that must complete first")
    proposed_action: Optional[ActionProposal] = Field(default=None, description="Proposed tool action")
    success_criteria: List[str] = Field(default_factory=list, description="Criteria determining step success")
    status: Union[StepStatus, str] = Field(default=StepStatus.PENDING, description="Current step status")
    attempt_count: int = Field(default=0, ge=0, description="Number of execution attempts")
    idempotency_key: Optional[str] = Field(default=None, description="Idempotency key for safe retries")
    started_at: Optional[datetime] = Field(default=None, description="When execution started")
    completed_at: Optional[datetime] = Field(default=None, description="When execution completed")
    last_error: Optional[str] = Field(default=None, alias="error", description="Error message from last failure")

    # Compatibility attributes
    tool: Optional[str] = Field(default=None, description="Tool name shortcut")
    arguments: Dict[str, Any] = Field(default_factory=dict, description="Tool arguments shortcut")
    result: Optional[Any] = Field(default=None, description="Execution result shortcut")

    @field_validator("step_id", mode="before")
    @classmethod
    def coerce_step_id(cls, v: Any) -> str:
        return str(v)

    @field_validator("depends_on", mode="before")
    @classmethod
    def coerce_depends_on(cls, v: Any) -> List[str]:
        if not v:
            return []
        items = v if isinstance(v, list) else [v]
        return [str(item) for item in items]

    @field_validator("success_criteria", mode="before")
    @classmethod
    def coerce_success_criteria(cls, v: Any) -> List[str]:
        if not v:
            return []
        if isinstance(v, list):
            return [str(item) for item in v]
        if isinstance(v, str):
            return [v] if v.strip() else []
        return [str(v)]

    @field_validator("status", mode="before")
    @classmethod
    def normalize_status(cls, v: Any) -> StepStatus:
        if isinstance(v, StepStatus):
            return v
        if isinstance(v, str):
            try:
                return StepStatus(v.lower())
            except ValueError:
                return StepStatus.PENDING
        return StepStatus.PENDING

    @property
    def error(self) -> Optional[str]:
        return self.last_error


class CognitiveThoughtChunk(BaseModel):
    """Operational progress chunk streamed to clients.

    INVARIANT: Strictly prohibited from exposing raw/private Chain-of-Thought (CoT) tokens.
    """

    model_config = ConfigDict(populate_by_name=True)

    stage: str = Field(..., description="Current cycle stage (UNDERSTAND, RECALL, REASON, PLAN, etc.)")
    step_id: Optional[str] = Field(default=None, description="Optional associated plan step ID")
    tool_id: Optional[str] = Field(default=None, description="Optional tool identifier associated with this step")
    tool_target: Optional[str] = Field(default=None, description="Optional sanitized target resource (URL, path, window, or command)")
    action_summary: str = Field(..., alias="message", description="Public operational summary")
    waiting_for_approval: bool = Field(default=False, description="Whether execution is paused for user approval")
    tool_result_summary: Optional[str] = Field(default=None, description="Sanitized summary of tool execution result")
    verification_outcome: Optional[str] = Field(default=None, description="Deterministic verification check outcome")
    pause_or_stop_reason: Optional[str] = Field(default=None, description="Reason if execution is paused or stopped")
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc), description="Chunk emission timestamp")

    def __init__(self, **data: Any) -> None:
        try:
            super().__init__(**data)
        except ValidationError as e:
            for err in e.errors():
                ctx = err.get("ctx", {})
                exc = ctx.get("error")
                if isinstance(exc, PrivateCoTLeakageError):
                    raise exc
            raise

    @property
    def message(self) -> str:
        return self.action_summary

    @field_validator("step_id", mode="before")
    @classmethod
    def coerce_step_id(cls, v: Any) -> Optional[str]:
        if v is None:
            return None
        return str(v)

    @field_validator(
        "action_summary",
        "tool_result_summary",
        "verification_outcome",
        "pause_or_stop_reason",
        "step_id",
        "stage",
        "tool_id",
        "tool_target",
    )
    @classmethod
    def validate_no_private_cot(cls, v: Optional[str]) -> Optional[str]:
        if not v:
            return v
        prohibited_markers = [
            "<think>",
            "</think>",
            "<thought>",
            "</thought>",
            "chain_of_thought",
            "reasoning_content",
            "system_prompt",
        ]
        lower_v = v.lower()
        for marker in prohibited_markers:
            if marker in lower_v:
                raise PrivateCoTLeakageError(
                    f"Private CoT token '{marker}' detected in operational progress chunk: {v[:60]}..."
                )
        return v


class StepObservation(BaseModel):
    """Execution observation recorded after a plan step executes."""

    model_config = ConfigDict(populate_by_name=True)

    step_id: str = Field(..., description="Associated step identifier")
    success: bool = Field(default=True, description="Whether execution succeeded")
    output: Any = Field(default=None, description="Execution return value or output")
    error: Optional[str] = Field(default=None, description="Error message if execution failed")
    duration_seconds: float = Field(default=0.0, ge=0.0, description="Wall-clock duration in seconds")
    action: Optional[str] = Field(default=None, description="Optional action/tool name")
    status: Optional[str] = Field(default=None, description="Optional execution status label")
    exit_code: Optional[int] = Field(default=None, description="Optional exit code from tool execution")

    @field_validator("step_id", mode="before")
    @classmethod
    def coerce_step_id(cls, v: Any) -> str:
        return str(v)

    def to_paging_dict(self) -> Dict[str, Any]:
        """Convert to dictionary format for ContextWindowManager.page_observations()."""
        return {
            "step_id": self.step_id,
            "action": self.action or "action",
            "status": self.status or ("COMPLETED" if self.success else "FAILED"),
            "result": self.output if self.success else self.error,
            "duration": self.duration_seconds,
            "exit_code": self.exit_code,
        }


class TaskRecommendation(str, Enum):
    COMPLETED = "completed"
    FAILED = "failed"
    WAITING_APPROVAL = "waiting_approval"
    INTERRUPTED = "interrupted"
    CANCELLED = "cancelled"


class CognitiveResult(BaseModel):
    """Final outcome produced by the CognitiveBrain reasoning cycle."""

    model_config = ConfigDict(populate_by_name=True)

    task_id: UUID = Field(..., description="Unique task identifier")
    final_status_recommendation: str = Field(default=TaskRecommendation.COMPLETED.value, alias="status_recommendation", description="Recommended task status")

    def parsed_recommendation(self) -> Optional[TaskRecommendation]:
        raw = str(self.final_status_recommendation or "").strip().lower()
        try:
            return TaskRecommendation(raw)
        except ValueError:
            return None
    summary: str = Field(..., description="Summary of reasoning and execution outcome")
    steps_executed: List[PlanStep] = Field(default_factory=list, description="List of plan steps executed")
    unresolved_uncertainties: List[str] = Field(default_factory=list, description="Uncertainties remaining unresolved")
    total_tokens_used: int = Field(default=0, ge=0, description="Total tokens consumed across all model calls")
    prompt_tokens_used: int = Field(default=0, ge=0, description="Prompt/input tokens consumed")
    completion_tokens_used: int = Field(default=0, ge=0, description="Completion/output tokens consumed")
    total_model_calls: int = Field(default=0, ge=0, alias="model_calls", description="Total model inference invocations")
    execution_time_seconds: float = Field(default=0.0, ge=0.0, description="Total wall-clock execution time")
    verification_evidence: Dict[str, Any] = Field(default_factory=dict, description="Evidence gathered during verification")
    replan_attempts: int = Field(default=0, ge=0, alias="replans_count", description="Number of replanning iterations performed")
    metacognitive_notes: Optional[str] = Field(default=None, description="Metacognitive evaluation notes")

    @property
    def status_recommendation(self) -> str:
        return self.final_status_recommendation

    @property
    def model_calls(self) -> int:
        return self.total_model_calls

    @property
    def replans_count(self) -> int:
        return self.replan_attempts
