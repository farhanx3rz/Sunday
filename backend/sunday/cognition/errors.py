"""Typed cognitive error hierarchy for Sunday Cognitive Core.

Provides domain exceptions for plan validation, bounded replanning,
budget enforcement, loop detection, policy authorization, and private CoT protection.
"""

from __future__ import annotations

import asyncio


class CognitiveError(Exception):
    """Base exception for all Sunday Cognitive Core errors."""


class ProposalHashMismatchError(CognitiveError, RuntimeError, ValueError):
    """Raised when an ActionProposal's canonical SHA-256 hash does not match computed parameters."""


class PlanDAGCycleError(CognitiveError, ValueError):
    """Raised when plan steps contain a cyclic or self-referential dependency."""


class InvalidStepDependencyError(CognitiveError, ValueError):
    """Raised when a plan step references a non-existent dependency ID."""


class ReplanLimitExceededError(CognitiveError, RuntimeError):
    """Raised when replan attempts exceed the hard bounded limit (default max 5)."""


class BudgetExceededError(CognitiveError, RuntimeError):
    """Base exception for all budget exhaustion errors."""


class TokenBudgetExceededError(BudgetExceededError):
    """Raised when accumulated token usage exceeds allocated budget."""


class TimeBudgetExceededError(BudgetExceededError, asyncio.TimeoutError):
    """Raised when wall-clock execution exceeds the configured time budget."""


class ModelCallBudgetExceededError(BudgetExceededError):
    """Raised when model inference invocations exceed the allowed ceiling."""


class ActionLoopDetectedError(CognitiveError, RuntimeError):
    """Raised when loop guard detects identical consecutive action proposals."""


class ErrorSignatureLoopDetectedError(CognitiveError, RuntimeError):
    """Raised when loop breaker detects identical consecutive error signatures."""


class PolicyVetoError(CognitiveError, PermissionError):
    """Raised when ExecutionPolicy issues an absolute DENY veto on an action proposal."""


class PrivateCoTLeakageError(CognitiveError, ValueError):
    """Raised when private chain-of-thought tokens leak into public operational progress chunks."""
