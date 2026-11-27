"""Execution policy and approval decision interfaces."""

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, Optional
from uuid import UUID


class PolicyDecision(str, Enum):
    ALLOW = "allow"
    DENY = "deny"
    REQUIRE_APPROVAL = "require_approval"


@dataclass
class ApprovalDecision:
    """Result of an approval policy check."""

    decision: PolicyDecision
    reason: str = ""
    requires_approval: bool = False
    metadata: Dict[str, Any] = field(default_factory=dict)


class ExecutionPolicy:
    """Interface for execution policy checks.

    Sunday Core owns policy. Tool modules must not grant themselves
    additional permissions.
    """

    def check_task(self, task_type: str, context: Optional[Dict[str, Any]] = None) -> ApprovalDecision:
        raise NotImplementedError

    def check_tool(self, tool_name: str, context: Optional[Dict[str, Any]] = None) -> ApprovalDecision:
        raise NotImplementedError

    def check_network(self, host: str) -> ApprovalDecision:
        raise NotImplementedError
