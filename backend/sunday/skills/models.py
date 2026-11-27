"""Declarative skill schemas, lifecycle enums, and integrity hashing (Phase 9)."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
import hashlib
import json
from typing import Any, Dict, List, Optional

from pydantic import AliasChoices, BaseModel, ConfigDict, Field


class SkillSource(str, Enum):
    BUILTIN = "builtin"
    USER = "user"
    LEARNED = "learned"
    THIRD_PARTY = "third_party"


class SkillTrustState(str, Enum):
    UNTRUSTED = "untrusted"
    INSPECTED = "inspected"
    VERIFIED = "verified"
    APPROVED = "approved"
    REVOKED = "revoked"


class SkillLifecycleState(str, Enum):
    DISCOVERED = "discovered"
    INSPECTED = "inspected"
    VALIDATED = "validated"
    APPROVED = "approved"
    ENABLED = "enabled"
    EXECUTED = "executed"
    REVIEWED = "reviewed"
    REJECTED = "rejected"
    DISABLED = "disabled"
    REVOKED = "revoked"


class SkillStepTemplate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    step_id: str = Field(..., min_length=1, max_length=64)
    description: str = Field(default="Execute workflow step", min_length=1, max_length=500)
    tool_id: str = Field(..., min_length=1, max_length=128)
    argument_template: Dict[str, Any] = Field(
        default_factory=dict,
        validation_alias=AliasChoices("argument_template", "arguments"),
    )
    expected_observation: str = Field(default="", max_length=500)
    verification_checks: List[str] = Field(default_factory=list, max_length=10)


class SkillTestCase(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., min_length=1, max_length=120)
    inputs: Dict[str, Any] = Field(default_factory=dict)
    expected_step_count: Optional[int] = Field(default=None, ge=1, le=20)
    expected_tools: List[str] = Field(default_factory=list)
    expected_success: bool = Field(default=True)


class SkillProvenance(BaseModel):
    model_config = ConfigDict(extra="forbid")

    author: str = Field(default="sunday-user", min_length=1, max_length=120)
    origin: str = Field(default="user-authored", min_length=1, max_length=255)
    source_task_id: Optional[str] = Field(default=None, max_length=64)
    created_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


class SkillDefinition(BaseModel):
    """Versioned declarative skill package matching Blueprint Section 9A."""

    model_config = ConfigDict(extra="forbid")

    skill_id: str = Field(..., min_length=3, max_length=128)
    name: str = Field(..., min_length=2, max_length=200)
    description: str = Field(..., min_length=4, max_length=1000)
    version: str = Field(default="1.0.0", min_length=1, max_length=32)
    source: SkillSource = Field(default=SkillSource.USER)
    input_schema: Dict[str, Any] = Field(default_factory=lambda: {"type": "object", "properties": {}})
    output_schema: Dict[str, Any] = Field(default_factory=lambda: {"type": "object", "properties": {}})
    required_tool_ids: List[str] = Field(default_factory=list, max_length=20)
    preconditions: List[str] = Field(default_factory=list, max_length=20)
    steps: List[SkillStepTemplate] = Field(..., min_length=1, max_length=20)
    expected_results: List[str] = Field(default_factory=list, max_length=20)
    verification_checks: List[str] = Field(default_factory=list, max_length=20)
    permissions_requested: List[str] = Field(default_factory=list, max_length=20)
    supported_modes: List[str] = Field(default_factory=lambda: ["local", "online", "auto"])
    platforms: List[str] = Field(default_factory=lambda: ["windows", "linux", "darwin"])
    tests: List[SkillTestCase] = Field(default_factory=list, max_length=20)
    provenance: SkillProvenance = Field(default_factory=SkillProvenance)


class SkillSummary(BaseModel):
    """Compact progressive-disclosure catalog item (omits full step procedure)."""

    id: str
    skill_id: str
    version: str
    name: str
    description: str
    source: SkillSource
    trust_state: SkillTrustState
    lifecycle_state: SkillLifecycleState
    enabled: bool
    required_tool_ids: List[str] = Field(default_factory=list)
    supported_modes: List[str] = Field(default_factory=list)
    execution_count: int = 0


class SkillRecord(BaseModel):
    """Full persisted skill record returned on explicit inspection."""

    id: str
    account_id: str
    owner_id: str
    skill_id: str
    version: str
    name: str
    description: str
    source: SkillSource
    trust_state: SkillTrustState
    lifecycle_state: SkillLifecycleState
    definition: SkillDefinition
    integrity_hash: str
    enabled: bool = False
    execution_count: int = 0
    last_executed_at: Optional[datetime] = None
    last_reviewed_at: Optional[datetime] = None
    last_error: Optional[str] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


class SkillStepOutcome(BaseModel):
    step_id: str
    tool_id: str
    success: bool
    summary: str = ""
    output: Dict[str, Any] = Field(default_factory=dict)
    error_code: Optional[str] = None
    error_message: Optional[str] = None


class SkillExecutionResult(BaseModel):
    skill_id: str
    version: str
    task_id: str
    success: bool
    lifecycle_state: SkillLifecycleState
    step_outcomes: List[SkillStepOutcome] = Field(default_factory=list)
    error: Optional[str] = None


def compute_skill_integrity_hash(definition: SkillDefinition) -> str:
    """Compute canonical SHA-256 hash over a declarative SkillDefinition."""
    canonical = json.dumps(
        definition.model_dump(mode="json"),
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
