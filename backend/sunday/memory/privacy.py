"""Sensitive memory filtering, classification, and privacy boundary enforcement.

Guarantees:
1. Online model protection: SENSITIVE and PRIVATE memories are strictly dropped
   before constructing prompt contexts for external/cloud LLM routing.
2. Query boundary scoping: Computes permissible sensitivity sets for SQL pre-filtering.
3. Fail-safe classification: Privacy levels can never be silently downgraded.
4. Secret sanitization: Automatic detection and redaction of credentials/tokens.
"""

from __future__ import annotations

from enum import Enum
import re
from typing import Any, List, Optional, Sequence, Set, Union

from sunday.intelligence.task_classifier import PrivacyLevel, PRIVACY_RANKING


class PrivacyBoundaryError(Exception):
    """Raised when a memory privacy boundary or policy is violated."""


# Strict sensitive content patterns
SENSITIVE_CONTENT_PATTERNS = [
    re.compile(r"\bsk-ant-api03-[a-zA-Z0-9_\-]{20,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"(?i)(?:api[\s_-]*key|access[\s_-]*token|secret[\s_-]*key|client[\s_-]*secret|pass[\s_-]*word|pass[\s_-]*wd|password|passwd|pwd)\s*(?::=|[:=])\s*(?:\"{1,3}|'{1,3})?([^\s,;'\"]{6,})(?:\"{1,3}|'{1,3})?"),
    re.compile(r"\b(?:sk-[a-zA-Z0-9]{20,}|xai-[a-zA-Z0-9]{20,}|ghp_[a-zA-Z0-9]{20,}|gho_[a-zA-Z0-9]{20,}|glpat-[a-zA-Z0-9_\-]{20,})\b"),
    re.compile(r"\bBearer\s+[a-zA-Z0-9_\-\.]{20,}\b", re.IGNORECASE),
    re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----", re.MULTILINE),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"\b(?:\d{4}[ -]?){3}\d{4}\b"),  # Credit card numbers
    re.compile(r"\b\d{3}-\d{2}-\d{4}\b"),         # SSN
]


def normalize_privacy_level(level: Optional[Union[str, PrivacyLevel]]) -> PrivacyLevel:
    """Normalize input into a validated PrivacyLevel enum.

    Defaults to PrivacyLevel.INTERNAL on unknown values (fail-safe).
    """
    if level is None:
        return PrivacyLevel.INTERNAL
    if isinstance(level, PrivacyLevel):
        return level
    try:
        return PrivacyLevel(str(level).strip().lower())
    except ValueError:
        return PrivacyLevel.INTERNAL


def strictest_privacy_level(*levels: Optional[Union[str, PrivacyLevel]]) -> PrivacyLevel:
    """Return the most restrictive privacy level among arguments (fail-safe)."""
    highest = PrivacyLevel.PUBLIC
    for lvl in levels:
        if lvl is None:
            continue
        normalized = normalize_privacy_level(lvl)
        if PRIVACY_RANKING[normalized] > PRIVACY_RANKING[highest]:
            highest = normalized
    return highest


def get_allowed_sensitivities(
    task_privacy: Union[PrivacyLevel, str] = PrivacyLevel.INTERNAL,
    is_online_model: bool = False,
) -> Set[str]:
    """Calculate the set of memory sensitivity strings permitted for a given retrieval query.

    Args:
        task_privacy: Privacy boundary of the calling task or request.
        is_online_model: True if memories will be sent to an external/online LLM.

    Returns:
        Set of allowed sensitivity values (e.g. {'public', 'internal'}).
    """
    normalized_task = normalize_privacy_level(task_privacy)
    rank = PRIVACY_RANKING[normalized_task]

    # For online models, SENSITIVE and PRIVATE are strictly forbidden regardless of task privacy
    if is_online_model:
        if rank == 0:  # PUBLIC
            return {"public"}
        return {"public", "internal"}

    # For local/offline processing, access is bounded by the task privacy rank
    allowed = {"public"}
    if rank >= 1:
        allowed.add("internal")
    if rank >= 2:
        allowed.add("sensitive")
    if rank >= 3:
        allowed.add("private")
    return allowed


def is_memory_accessible(
    memory_sensitivity: Union[str, PrivacyLevel],
    task_privacy: Union[str, PrivacyLevel] = PrivacyLevel.INTERNAL,
    is_online_model: bool = False,
) -> bool:
    """Check whether a memory item is accessible given task privacy and online routing."""
    mem_sens = normalize_privacy_level(memory_sensitivity)
    allowed = get_allowed_sensitivities(task_privacy=task_privacy, is_online_model=is_online_model)
    return mem_sens.value in allowed


def filter_memories_for_model(
    memories: Sequence[Any],
    task_privacy: Union[str, PrivacyLevel] = PrivacyLevel.INTERNAL,
    is_online_model: bool = True,
) -> List[Any]:
    """Defensive in-memory filter dropping sensitive/private memories before model context assembly.

    Args:
        memories: Iterable of memory objects possessing a `sensitivity` attribute or dict key.
        task_privacy: Current task privacy classification.
        is_online_model: Whether the receiving model is an online cloud provider.

    Returns:
        List of filtered memories safe for model ingestion.
    """
    allowed = get_allowed_sensitivities(task_privacy=task_privacy, is_online_model=is_online_model)
    safe_memories: List[Any] = []

    for item in memories:
        if hasattr(item, "sensitivity"):
            val = getattr(item, "sensitivity")
        elif isinstance(item, dict) and "sensitivity" in item:
            val = item["sensitivity"]
        else:
            val = "internal"

        if isinstance(val, Enum):
            sens_val = str(val.value).strip().lower()
        else:
            sens_str = str(val).strip().lower()
            if sens_str.startswith("privacylevel."):
                sens_str = sens_str.split(".", 1)[1]
            sens_val = sens_str

        if sens_val in allowed:
            safe_memories.append(item)

    return safe_memories


def detect_sensitive_content(text: str) -> bool:
    """Detect whether text contains credentials, tokens, or sensitive personal data."""
    if not text:
        return False
    return any(pattern.search(text) for pattern in SENSITIVE_CONTENT_PATTERNS)


def classify_memory_sensitivity(
    content: str,
    requested_sensitivity: Optional[Union[str, PrivacyLevel]] = None,
) -> PrivacyLevel:
    """Classify the sensitivity of a new memory item before storage.

    Enforces fail-safe escalation: if sensitive patterns are detected,
    sensitivity escalates to at least SENSITIVE. Downgrade is blocked.
    """
    detected = PrivacyLevel.SENSITIVE if detect_sensitive_content(content) else PrivacyLevel.INTERNAL
    if requested_sensitivity is not None:
        requested = normalize_privacy_level(requested_sensitivity)
        return strictest_privacy_level(detected, requested)
    return detected


def validate_sensitivity_transition(
    current_sensitivity: Union[str, PrivacyLevel],
    new_sensitivity: Union[str, PrivacyLevel],
) -> None:
    """Ensure sensitivity is not downgraded in violation of policy lattice."""
    curr = normalize_privacy_level(current_sensitivity)
    nxt = normalize_privacy_level(new_sensitivity)
    if PRIVACY_RANKING[nxt] < PRIVACY_RANKING[curr]:
        raise PrivacyBoundaryError(
            f"Cannot downgrade memory sensitivity from '{curr.value}' to '{nxt.value}'"
        )


def sanitize_memory_text(text: str) -> str:
    """Redact detected credentials, tokens, and secrets from text before semantic persistence."""
    if not text:
        return text
    sanitized = text.replace("\x00", "")
    for pattern in SENSITIVE_CONTENT_PATTERNS:
        sanitized = pattern.sub("***REDACTED***", sanitized)
    return sanitized
