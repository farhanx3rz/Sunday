"""Deterministic task classification and capability requirement extraction."""

import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, Optional, Set

from .model_catalog import ModelCapability


class TaskCategory(str, Enum):
    """Broad categories of tasks handled by Sunday."""
    GENERAL = "general"
    REASONING = "reasoning"
    CODING = "coding"
    RESEARCH = "research"
    SUMMARIZATION = "summarization"
    VISION = "vision"
    TOOL_CALLING = "tool_calling"
    EXTRACTION = "extraction"
    EMBEDDING = "embedding"
    TRANSCRIPTION = "transcription"
    OTHER = "other"


class PrivacyLevel(str, Enum):
    """Privacy and sensitivity levels of a prompt or task."""
    PUBLIC = "public"
    INTERNAL = "internal"
    SENSITIVE = "sensitive"
    PRIVATE = "private"


PRIVACY_RANKING = {
    PrivacyLevel.PUBLIC: 0,
    PrivacyLevel.INTERNAL: 1,
    PrivacyLevel.SENSITIVE: 2,
    PrivacyLevel.PRIVATE: 3,
}


@dataclass
class TaskRequirement:
    """Structured requirements derived from task analysis."""
    category: TaskCategory = TaskCategory.GENERAL
    required_capabilities: Set[ModelCapability] = field(
        default_factory=lambda: {ModelCapability.TEXT_GENERATION}
    )
    estimated_input_tokens: int = 100
    privacy_level: PrivacyLevel = PrivacyLevel.PUBLIC
    requires_vision: bool = False
    requires_tools: bool = False
    requires_streaming: bool = False
    requires_specialist: bool = False
    language_hint: Optional[str] = None


class TaskClassifier:
    """Lightweight deterministic classifier for extracting task requirements."""

    # Keywords signaling code generation / editing
    CODE_PATTERNS = [
        r"\b(?:code|def |class |function|import |refactor|debug|syntax|python|rust|typescript|javascript|html|css|sql|bash|powershell|regex|repository|diagnostics|patch|commit|bugfix)\b",
        r"```[a-zA-Z0-9_\-]+",
    ]

    # Keywords signaling explicit visual/image inspection directives (avoids false positives on prose words like "Docker image")
    VISION_PATTERNS = [
        r"\b(?:inspect (?:the|my) screen|view (?:this|the) (?:image|screenshot|photo|picture)|(?:analyze|describe|read|explain|look at|check|examine) (?:this|the|my|attached) (?:image|screenshot|photo|picture|diagram)|attached (?:image|screenshot|photo|picture)|on (?:my|the) screen)\b",
    ]

    # Keywords signaling summarization or extraction
    SUMMARIZE_PATTERNS = [
        r"\b(?:summarize|summary|tldr|brief overview|condense)\b",
    ]

    # Keywords signaling deep reasoning / math
    REASONING_PATTERNS = [
        r"\b(?:prove|calculate|solve|derivation|step-by-step logic|deduce|mathematical)\b",
        r"\b(?:architect|multi-step|formal analysis|root cause|complex logic|agentic)\b",
        r"@sensenova\b",
    ]

    # Explicit specialist routing triggers (formal math/proofs or explicit @sensenova tag)
    SPECIALIST_PATTERNS = [
        r"@sensenova\b",
        r"\b(?:formal proof|formal derivation|mathematical proof|pareto optimality proof|inductive proof|symbolic derivation)\b",
    ]

    # Personal / confidential data keywords (highest privacy tier)
    PRIVATE_PATTERNS = [
        r"\b(?:private\s+(?:documents?|files?|data|records?|notes?|finances?)|bank[_\s-]?transactions?|bank\s+statements?|bank\s+accounts?|monthly[_\s-]?expenses?|personal\s+(?:administration|finances?|tax|medical|health|records?)|tax\s+returns?|medical\s+records?|payroll|salary\s+slips?|confidential\s+(?:documents?|files?|data))\b",
        r"\b(?:my\s+(?:e-?mails?|inbox|gmail|outlook|messages?|dms?|mail)|unread\s+e-?mails?|in\s+my\s+inbox|newsletters?\s+in\s+my\s+inbox)\b",
        r"\b(?:my\s+(?:resume|cv|certificates?|id\s+cards?|aadhaar|passport|downloads?|documents?|personal\s+files?|private\s+notes?)|latest\s+resume)\b",
        r"\b(?:my\s+(?:memory|memories|saved\s+facts?|personal\s+preferences?)|what\s+(?:do\s+you\s+)?remember\s+about\s+me)\b",
    ]

    # Sensitive/Private data keywords
    SENSITIVE_PATTERNS = [
        r"\b(?:passwords?|passwd|api[_-]?keys?|secrets?|credentials?|tokens?|bearer|private keys?|ssn|social security|credit cards?|auth_tokens?)\b",
    ]

    @classmethod
    def classify(
        cls,
        prompt: str,
        hints: Optional[Dict[str, Any]] = None,
    ) -> TaskRequirement:
        """Deterministically determine task category, capabilities, and privacy classification."""
        hints = hints or {}
        classification_text = hints.get("classification_text")
        target_text = (
            classification_text
            if isinstance(classification_text, str) and classification_text.strip()
            else prompt
        )
        p_lower = target_text.lower()
        caps = {ModelCapability.TEXT_GENERATION}

        # 1. Privacy classification (Fail-safe, no downgrade permitted)
        # First evaluate heuristic detection on the prompt itself
        detected_privacy = PrivacyLevel.PUBLIC
        for pat in cls.PRIVATE_PATTERNS:
            if re.search(pat, p_lower):
                detected_privacy = PrivacyLevel.PRIVATE
                break
        if detected_privacy == PrivacyLevel.PUBLIC:
            for pat in cls.SENSITIVE_PATTERNS:
                if re.search(pat, p_lower):
                    detected_privacy = PrivacyLevel.SENSITIVE
                    break

        # Caller hints may only increase privacy restrictions, never downgrade
        if hints.get("privacy_level"):
            try:
                hint_val = PrivacyLevel(str(hints["privacy_level"]).lower())
            except ValueError:
                # Conservative fallback for ambiguous/unknown classification
                hint_val = PrivacyLevel.INTERNAL

            # Take the strictly more restrictive classification
            if PRIVACY_RANKING[hint_val] >= PRIVACY_RANKING[detected_privacy]:
                privacy = hint_val
            else:
                # Downgrade attempt blocked: retain the more restrictive detected privacy
                privacy = detected_privacy
        else:
            privacy = detected_privacy

        # 2. Category & Capability classification
        category = TaskCategory.GENERAL
        if hints.get("category"):
            try:
                category = TaskCategory(str(hints["category"]).lower())
            except ValueError:
                pass
        elif hints.get("task_type") == "coding" or any(re.search(pat, p_lower) for pat in cls.CODE_PATTERNS):
            category = TaskCategory.CODING
            caps.add(ModelCapability.CODE)
        elif hints.get("has_images") or any(re.search(pat, p_lower) for pat in cls.VISION_PATTERNS):
            category = TaskCategory.VISION
            caps.add(ModelCapability.VISION)
        elif any(re.search(pat, p_lower) for pat in cls.SUMMARIZE_PATTERNS):
            category = TaskCategory.SUMMARIZATION
        elif any(re.search(pat, p_lower) for pat in cls.REASONING_PATTERNS):
            category = TaskCategory.REASONING

        if category == TaskCategory.VISION:
            caps.add(ModelCapability.VISION)
            caps.discard(ModelCapability.TEXT_GENERATION)

        # Explicit capabilities in hints override or augment
        if hints.get("required_capabilities"):
            for cap in hints["required_capabilities"]:
                if isinstance(cap, ModelCapability):
                    caps.add(cap)
                elif isinstance(cap, str):
                    try:
                        caps.add(ModelCapability(cap.lower()))
                    except ValueError:
                        pass

        # Tool calling check
        if hints.get("tools") or hints.get("requires_tools"):
            category = TaskCategory.TOOL_CALLING
            caps.add(ModelCapability.TOOL_CALLING)

        # Streaming preference
        requires_streaming = bool(hints.get("stream", False))
        if requires_streaming:
            caps.add(ModelCapability.STREAMING)

        # Estimate input tokens conservatively (approx 4 chars per token)
        estimated_tokens = hints.get("estimated_input_tokens") or max(10, len(prompt) // 4)

        requires_specialist = bool(
            hints.get("specialist")
            or hints.get("requires_specialist")
            or str(hints.get("task_profile", "")).lower() in {"formal_math", "specialist_reasoning"}
            or any(re.search(pat, p_lower) for pat in cls.SPECIALIST_PATTERNS)
        )

        return TaskRequirement(
            category=category,
            required_capabilities=caps,
            estimated_input_tokens=estimated_tokens,
            privacy_level=privacy,
            requires_vision=ModelCapability.VISION in caps,
            requires_tools=ModelCapability.TOOL_CALLING in caps,
            requires_streaming=requires_streaming,
            requires_specialist=requires_specialist,
        )
