"""Deterministic model routing engine with hard eligibility filtering and policy ranking."""

from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import os
from typing import Any, Dict, List, Optional, Set, Tuple

from sunday.core.audit import redact_secrets
from .credentials import CredentialResolver
from .health import HealthCheckRecord, HealthMonitor, HealthStatus
from .model_catalog import ModelCapability, ModelCatalog, ModelEntry, ModelHealth
from .modes import OfflineLock, OperatingMode
from .orchestration import AdaptiveHybridPolicy, QuotaAndCooldownManager
from .providers.base import ProviderAdapter, ProviderError
from .registry import ProviderRegistry
from .task_classifier import PrivacyLevel, TaskCategory, TaskClassifier, TaskRequirement
import logging
logger = logging.getLogger(__name__)


class NoEligibleModelError(ProviderError):
    """Raised when no model candidate satisfies hard routing constraints."""

    def __init__(self, message: str, reasons: Optional[Dict[str, str]] = None) -> None:
        super().__init__(message=message, provider="router", retryable=False)
        self.reasons = reasons or {}


class OfflineLockBlockedError(ProviderError):
    """Raised when OFFLINE LOCK prevents an external/cloud model execution."""

    def __init__(self, message: str = "OFFLINE LOCK is active: external network calls are prohibited") -> None:
        super().__init__(message=message, provider="offline_lock", retryable=False)


class PrivacyPolicyViolationError(ProviderError):
    """Raised when privacy constraints forbid routing to cloud providers."""

    def __init__(self, message: str = "Privacy policy forbids cloud model execution for this request") -> None:
        super().__init__(message=message, provider="privacy_policy", retryable=False)


@dataclass
class RoutingPreferences:
    """User-configurable routing preferences."""

    prefer_local: bool = True
    prefer_fast: bool = False
    prefer_cost: bool = True
    preferred_provider: Optional[str] = None
    preferred_model: Optional[str] = None
    allow_cloud_fallback: bool = False
    allow_cloud_for_sensitive: bool = field(
        default_factory=lambda: (
            not os.environ.get("PYTEST_CURRENT_TEST")
            and os.environ.get("SUNDAY_ALLOW_CLOUD_FOR_SENSITIVE", "").strip().lower() in {"1", "true", "yes"}
        )
    )
    max_cost_per_request: Optional[float] = None
    provider_priority: List[str] = field(default_factory=list)
    enable_collaborative_stacking: bool = True
    adaptive_complexity_routing: bool = True
    local_preferred_provider: Optional[str] = None
    local_preferred_model: Optional[str] = None
    online_preferred_provider: Optional[str] = None
    online_preferred_model: Optional[str] = None
    auto_preferred_provider: Optional[str] = None
    auto_preferred_model: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "prefer_local": self.prefer_local,
            "prefer_fast": self.prefer_fast,
            "prefer_cost": self.prefer_cost,
            "preferred_provider": self.preferred_provider,
            "preferred_model": self.preferred_model,
            "allow_cloud_fallback": self.allow_cloud_fallback,
            "allow_cloud_for_sensitive": self.allow_cloud_for_sensitive,
            "max_cost_per_request": self.max_cost_per_request,
            "provider_priority": list(self.provider_priority),
            "enable_collaborative_stacking": self.enable_collaborative_stacking,
            "adaptive_complexity_routing": self.adaptive_complexity_routing,
            "local_preferred_provider": self.local_preferred_provider,
            "local_preferred_model": self.local_preferred_model,
            "online_preferred_provider": self.online_preferred_provider,
            "online_preferred_model": self.online_preferred_model,
            "auto_preferred_provider": self.auto_preferred_provider,
            "auto_preferred_model": self.auto_preferred_model,
        }


@dataclass
class RoutingDecision:
    """Complete, transparent routing decision with candidate audit."""

    selected_provider: str
    selected_model: str
    operating_mode: OperatingMode
    task_category: TaskCategory
    required_capabilities: List[ModelCapability]
    privacy_level: PrivacyLevel
    reason: str
    rejected_candidates: Dict[str, str] = field(default_factory=dict)
    is_local: bool = True
    task_id: Optional[str] = None
    estimated_latency_ms: Optional[float] = None
    estimated_cost: Optional[float] = None
    routing_policy_version: str = "1.0"
    timestamp: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    requires_confirmation: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "selected_provider": self.selected_provider,
            "selected_model": self.selected_model,
            "operating_mode": self.operating_mode.value,
            "task_category": self.task_category.value,
            "required_capabilities": [c.value for c in self.required_capabilities],
            "privacy_level": self.privacy_level.value,
            "reason": self.reason,
            "rejected_candidates": self.rejected_candidates,
            "is_local": self.is_local,
            "task_id": self.task_id,
            "estimated_latency_ms": self.estimated_latency_ms,
            "estimated_cost": self.estimated_cost,
            "routing_policy_version": self.routing_policy_version,
            "timestamp": self.timestamp.isoformat(),
            "requires_confirmation": self.requires_confirmation,
        }


@dataclass
class EscalationStateEnvelope:
    """Structured state transfer envelope when escalating a partially completed or failed task."""

    task_id: Optional[str] = None
    original_prompt: str = ""
    constraints: List[str] = field(default_factory=list)
    completed_steps: List[Dict[str, Any]] = field(default_factory=list)
    failed_step: Optional[Dict[str, Any]] = None
    remaining_steps: List[Dict[str, Any]] = field(default_factory=list)
    failure_reason: str = ""
    escalation_trigger: str = "objective_validation_failure"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "task_id": self.task_id,
            "original_prompt": self.original_prompt,
            "constraints": list(self.constraints),
            "completed_steps": list(self.completed_steps),
            "failed_step": self.failed_step,
            "remaining_steps": list(self.remaining_steps),
            "failure_reason": self.failure_reason,
            "escalation_trigger": self.escalation_trigger,
        }

    def build_recovery_prompt(self) -> str:
        """Construct a structured state-preserving prompt for the specialist recovery model."""
        sections: List[str] = [
            "[ESCALATION RECOVERY ENVELOPE — DO NOT REPEAT COMPLETED STEPS]",
            f"Trigger: {self.escalation_trigger}",
            f"Failure Reason: {self.failure_reason or 'Primary model validation failure'}",
        ]
        if self.original_prompt:
            sections.append(f"Original Objective:\n{self.original_prompt}")
        if self.constraints:
            sections.append("Required Constraints:\n" + "\n".join(f"- {c}" for c in self.constraints))
        if self.completed_steps:
            comp_json = json.dumps(self.completed_steps, ensure_ascii=False, indent=2)
            sections.append(f"Verified Completed Steps (Immutable — do not re-execute):\n{comp_json}")
        if self.failed_step:
            fail_json = json.dumps(self.failed_step, ensure_ascii=False, indent=2)
            sections.append(f"Failed Step Requiring Recovery:\n{fail_json}")
        if self.remaining_steps:
            rem_json = json.dumps(self.remaining_steps, ensure_ascii=False, indent=2)
            sections.append(f"Remaining Pending Steps:\n{rem_json}")
        sections.append(
            "Instruction: Resolve the failed step and satisfy all required constraints "
            "while preserving completed steps."
        )
        return "\n\n".join(sections)


class ModelRouter:
    """Sunday Core deterministic model router.

    Enforces 9 hard eligibility filters, deterministic scoring, and transparent reasoning.
    """

    def __init__(
        self,
        catalog: ModelCatalog,
        registry: ProviderRegistry,
        health_monitor: HealthMonitor,
        preferences: Optional[RoutingPreferences] = None,
        cooldown_manager: Optional[QuotaAndCooldownManager] = None,
        competence_model: Optional[Any] = None,
    ) -> None:
        self.catalog = catalog
        self.registry = registry
        self.health_monitor = health_monitor
        self.preferences = preferences or RoutingPreferences()
        self.cooldown_manager = cooldown_manager or QuotaAndCooldownManager()
        self.competence_model = competence_model

    def filter_candidates(
        self,
        req: TaskRequirement,
        operating_mode: OperatingMode,
        offline_lock: OfflineLock,
        requested_provider: Optional[str] = None,
        requested_model: Optional[str] = None,
    ) -> Tuple[List[ModelEntry], Dict[str, str]]:
        """Apply the 9 hard eligibility filters before any ranking.

        Returns:
            Tuple of (eligible_candidates, rejected_candidates_with_reasons)
        """
        eligible: List[ModelEntry] = []
        rejected: Dict[str, str] = {}

        # If catalog has no local baseline (e.g. empty startup or only auto-synced Grok entries),
        # populate baseline entries for any registered provider not yet represented in the catalog.
        candidates = self.catalog.list()
        if not candidates or (
            not self.catalog.list_local() and all(m.provider in {"grok", "deepseek", "gemini", "nvidia", "my_gpu"} for m in candidates)
        ):
            existing_providers = {m.provider for m in candidates}
            for p in self.registry.list_providers():
                if p.name in existing_providers:
                    continue
                default_m = ModelEntry(
                    id=f"{p.name}:default",
                    name="default",
                    provider=p.name,
                    capabilities=list(p.supported_capabilities),
                    is_local=p.is_local,
                    metadata_source="configured",
                )
                self.catalog.register(default_m)
            candidates = self.catalog.list()

        for model in candidates:
            cid = model.id

            # 0. Catalog enable/disable check
            if not getattr(model, "enabled", True):
                rejected[cid] = "Model is disabled in catalog"
                continue

            # If user explicitly requested a specific provider or model
            if requested_provider and model.provider.lower() != requested_provider.lower():
                rejected[cid] = f"Did not match explicitly requested provider '{requested_provider}'"
                continue
            if requested_model and model.name != requested_model and model.id != requested_model:
                rejected[cid] = f"Did not match explicitly requested model '{requested_model}'"
                continue

            # 1. Provider is configured and registered
            provider_inst = self.registry.get(model.provider)
            if not provider_inst:
                rejected[cid] = f"Provider '{model.provider}' is not registered"
                continue

            # Exclude embedding-only models from text/generation tasks
            if ModelCapability.EMBEDDING not in req.required_capabilities and (
                model.capabilities == [ModelCapability.EMBEDDING]
                or (
                    "embed" in model.name.lower()
                    and not model.supports(ModelCapability.TEXT_GENERATION)
                    and not model.supports(ModelCapability.VISION)
                )
            ):
                rejected[cid] = "Embedding-only model cannot execute text/generation tasks"
                continue

            # 3. Model supports all mandatory capabilities
            missing_caps = [c for c in req.required_capabilities if not model.supports(c)]
            if missing_caps:
                rejected[cid] = f"Missing required capabilities: {[c.value for c in missing_caps]}"
                continue

            # 5. OFFLINE LOCK check (Supersedes all modes and credential checks)
            if offline_lock == OfflineLock.LOCKED and not model.is_local:
                rejected[cid] = "OFFLINE LOCK prohibits all cloud/external model execution"
                continue

            # 2. Credentials available when required
            if not provider_inst.is_local and not CredentialResolver.has_api_key(model.provider):
                rejected[cid] = f"Missing API credentials for cloud provider '{model.provider}'"
                continue

            # 4. Context capacity check (if known)
            if model.context_window and model.context_window < req.estimated_input_tokens:
                rejected[cid] = f"Context window ({model.context_window}) is smaller than estimated tokens ({req.estimated_input_tokens})"
                continue

            # 6. Operating mode locality filter
            if operating_mode == OperatingMode.LOCAL and not model.is_local:
                rejected[cid] = "LOCAL operating mode strictly prohibits cloud providers"
                continue

            # 7. Privacy policy enforcement
            if (
                req.privacy_level in {PrivacyLevel.PRIVATE, PrivacyLevel.SENSITIVE}
                and not model.is_local
                and not self.preferences.allow_cloud_for_sensitive
            ):
                rejected[cid] = f"Task contains {req.privacy_level.value} data; policy forbids cloud processing"
                continue

            # 8. Provider / Model health status check
            if model.health == ModelHealth.UNHEALTHY or model.health_status == HealthStatus.UNAVAILABLE:
                rejected[cid] = f"Model health is unavailable/unhealthy ({model.health.value})"
                continue
            health_rec = self.health_monitor.get_record(model.provider)
            if health_rec and health_rec.status in {
                HealthStatus.UNAVAILABLE,
                HealthStatus.AUTHENTICATION_FAILURE,
                HealthStatus.CONFIGURATION_ERROR,
            }:
                rejected[cid] = f"Provider health check failed with status: {health_rec.status.value}"
                continue

            # 9. Hardware resource constraints (local models only)
            if model.is_local and model.estimated_vram_mb and model.estimated_vram_mb > 14000:
                rejected[cid] = f"Estimated VRAM ({model.estimated_vram_mb} MB) exceeds safety threshold (14000 MB)"
                continue

            # All 9 hard filters passed!
            eligible.append(model)

        # If any eligible candidates are healthy & NOT quota-exhausted, filter out quota-exhausted providers
        if len(eligible) > 1:
            non_exhausted = []
            exhausted = []
            for m in eligible:
                st = self.cooldown_manager.get_state(m.provider)
                if st and st.failure_kind == "quota_exhausted":
                    exhausted.append(m)
                else:
                    non_exhausted.append(m)
            if non_exhausted and exhausted:
                for ex in exhausted:
                    st = self.cooldown_manager.get_state(ex.provider)
                    rejected[ex.id] = f"Provider quota exhausted (in cooldown: {st.reason if st else 'quota'})"
                eligible = non_exhausted

        return eligible, rejected

    def rank_candidates(
        self,
        eligible: List[ModelEntry],
        req: TaskRequirement,
        operating_mode: OperatingMode,
        hints: Optional[Dict[str, Any]] = None,
        prompt: str = "",
    ) -> List[Tuple[ModelEntry, float, str]]:
        """Score eligible candidates deterministically."""
        scored: List[Tuple[ModelEntry, float, str]] = []
        analysis = AdaptiveHybridPolicy.analyze_request(
            prompt=prompt,
            req=req,
            hints=hints,
            allow_cloud_for_sensitive=bool(getattr(self.preferences, "allow_cloud_for_sensitive", False)),
        )

        for model in eligible:
            score = 50.0
            reasons = []

            # Capability match bonus
            matched_caps = [c for c in req.required_capabilities if model.supports(c)]
            score += len(matched_caps) * 15.0
            if matched_caps:
                reasons.append(f"Supports capabilities: {[c.value for c in matched_caps]}")

            # Task-specific specialization bonuses
            lower_name = model.name.lower()
            prov_lower = model.provider.lower()
            is_qwen = "qwen" in lower_name
            is_sensenova = "sensenova" in lower_name or prov_lower == "sensenova"
            is_deepseek = prov_lower == "deepseek"
            is_gemini = prov_lower == "gemini"
            is_grok = prov_lower == "grok"
            is_nvidia = prov_lower == "nvidia"
            is_reasoning = bool(model.metadata.get("reasoning")) or (
                any(tok in lower_name for tok in ("qwen3", "r1", "qwq", "reason", "grok-3", "grok-4", "sensenova", "pro"))
                and "non-reasoning" not in lower_name
            )
            is_gui_grounding = bool(model.metadata.get("gui_grounding")) or (
                "ui-tars" in lower_name or "uitars" in lower_name
            )
            is_complex_or_specialist = (
                bool(getattr(req, "requires_specialist", False))
                or req.estimated_input_tokens > 4000
                or req.category in {TaskCategory.RESEARCH, TaskCategory.CODING, TaskCategory.REASONING}
            )

            if req.category != TaskCategory.VISION and is_gui_grounding:
                score -= 40.0
                reasons.append("Specialized GUI grounding model deprioritized for text task")

            if getattr(req, "requires_specialist", False) and req.category != TaskCategory.VISION:
                if is_sensenova:
                    score += 55.0
                    reasons.append("SenseNova-Loop specialist selected for explicit specialist / formal derivation request")
                elif not model.is_local and is_reasoning:
                    score += 40.0
                    reasons.append("Online reasoning specialist selected for complex request")
                elif is_qwen:
                    score += 25.0
                    reasons.append("Primary Qwen engine available as fallback for specialist request")
                elif is_reasoning:
                    score += 20.0
                    reasons.append("Reasoning-capable model matched for specialist request")
            elif req.category == TaskCategory.VISION and model.supports(ModelCapability.VISION):
                score += 35.0
                reasons.append("Dedicated vision/multimodal model for image input")
                if is_gemini or is_nvidia or is_grok:
                    score += 25.0
                    if is_nvidia and "super-vl" in lower_name:
                        score += 8.0
                    reasons.append("Multimodal cloud vision model prioritized")
                if is_gui_grounding and model.is_local and (model.estimated_vram_mb or 0) <= 2500:
                    score += 25.0
                    reasons.append("Compact local GUI-grounding specialist (UI-TARS 2B) preferred for low-VRAM grounding")
            elif req.category in {TaskCategory.REASONING, TaskCategory.TOOL_CALLING}:
                if is_qwen:
                    score += 35.0
                    reasons.append("Qwen primary intelligence engine selected for reasoning / tool execution")
                elif is_sensenova:
                    score += 28.0
                    reasons.append("SenseNova-Loop specialist available for escalation on reasoning / tool task")
                elif is_reasoning:
                    score += 25.0
                    reasons.append("Reasoning-capable model matched for reasoning task")
            elif req.category == TaskCategory.CODING:
                if is_qwen and model.supports(ModelCapability.CODE):
                    score += 32.0
                    reasons.append("Qwen primary coding engine selected for code task")
                elif is_sensenova:
                    score += 22.0
                    reasons.append("SenseNova-Loop specialist available for deep code analysis escalation")
                elif model.supports(ModelCapability.CODE):
                    score += 20.0
                    reasons.append("Code-specialized model matched for coding task")
            elif req.category in {
                TaskCategory.GENERAL,
                TaskCategory.SUMMARIZATION,
                TaskCategory.RESEARCH,
                TaskCategory.EXTRACTION,
            }:
                # Prefer interactive Qwen ahead of generic Ollama models to prevent alphabetical ties
                if is_qwen:
                    score += 35.0
                    reasons.append("Fast interactive Qwen local model preferred for general task")
                elif model.provider == "ollama":
                    score += 25.0
                    reasons.append("Local Ollama model preferred for general task")
                elif is_sensenova or is_reasoning:
                    score += 22.0
                    reasons.append("General reasoning-capable model preferred for text task")

            # Stacked online provider capability & stage specialization
            if not model.is_local:
                if is_deepseek and (
                    req.category in {TaskCategory.CODING, TaskCategory.REASONING}
                    or analysis.cognitive_stage in {"PLAN", "REPLAN"}
                ):
                    score += 35.0
                    reasons.append("DeepSeek specialist affinity for structured planning / coding")
                elif is_gemini and (
                    req.category in {TaskCategory.VISION, TaskCategory.RESEARCH, TaskCategory.SUMMARIZATION}
                    or analysis.cognitive_stage == "SYNTHESIZE"
                    or req.estimated_input_tokens > 6000
                ):
                    score += 35.0
                    if req.estimated_input_tokens > 6000 and (model.context_window or 0) >= 500000:
                        score += 20.0
                    reasons.append("Google Gemini specialist affinity for multimodal / long-context synthesis & research")
                elif is_grok and req.category in {TaskCategory.REASONING, TaskCategory.RESEARCH, TaskCategory.GENERAL}:
                    score += 20.0
                    reasons.append("Grok specialized for real-time/reasoning queries")
                elif is_nvidia:
                    if "super-vl" in lower_name and req.category in {TaskCategory.VISION, TaskCategory.RESEARCH, TaskCategory.CODING, TaskCategory.REASONING}:
                        score += 36.0
                        reasons.append("NVIDIA Nemotron 3.5 Super VL 120B prioritized for complex/multimodal cloud task")
                    elif "lightning" in lower_name:
                        score += 34.0
                        reasons.append("NVIDIA Nemotron 3.5 Lightning 30B prioritized for fast balanced cloud performance")
                    elif "bolt" in lower_name and req.category in {TaskCategory.GENERAL, TaskCategory.SUMMARIZATION, TaskCategory.EXTRACTION}:
                        score += 34.0
                        reasons.append("NVIDIA Nemotron 3.5 Bolt prioritized for ultra-low-latency cloud response")
                    elif "minimax" in lower_name:
                        score += 26.0
                        reasons.append("MiniMax M3.1 Flash available for fast cross-family cloud redundancy")
                    else:
                        score += 24.0
                        reasons.append("NVIDIA NIM cloud model available")

                if analysis.specialist_affinity == prov_lower:
                    score += 30.0
                    reasons.append(f"Matched stage/task specialist affinity '{prov_lower}'")

                if (
                    analysis.cognitive_stage in {"PLAN", "REPLAN"}
                    and model.supports(ModelCapability.STRUCTURED_OUTPUT)
                    and model.supports(ModelCapability.TOOL_CALLING)
                ):
                    score += 20.0
                    reasons.append("Structured output + tool-calling capability bonus for planning stage")

                if (
                    operating_mode == OperatingMode.AUTO
                    and getattr(self.preferences, "adaptive_complexity_routing", True)
                    and not analysis.privacy_pinned_local
                    and analysis.complexity_score >= 0.65
                    and (not self.preferences.prefer_local or getattr(req, "requires_specialist", False))
                    and (analysis.specialist_affinity == prov_lower or is_reasoning)
                ):
                    score += 45.0
                    reasons.append("Adaptive AUTO: high-complexity task escalated to cloud specialist")

            # Adaptive AUTO low-complexity local routing bonus (only when local is preferred or no primary cloud provider is pinned)
            if (
                model.is_local
                and operating_mode == OperatingMode.AUTO
                and analysis.complexity_score < 0.45
                and (self.preferences.prefer_local or not self.preferences.preferred_provider)
            ):
                score += 45.0
                reasons.append("Adaptive AUTO: low-complexity task routed locally for speed, zero cost & privacy")

            # Compact / fast-tier model bonus for lightweight classification, routing, and short extractions
            is_compact_fast = bool(model.metadata.get("fast_tier")) or (
                (model.estimated_vram_mb is not None and model.estimated_vram_mb <= 3500)
                or any(tok in lower_name for tok in ("0.5b", "1b", "1.5b", "2b", "3b", "4b", "mini", "nano", "fast", "flash", "lightning", "bolt"))
            )
            is_lightweight_task = (
                self.preferences.prefer_fast
                or (
                    analysis.complexity_score < 0.45
                    and analysis.cognitive_stage not in {"PLAN", "REPLAN"}
                    and req.category in {TaskCategory.GENERAL, TaskCategory.EXTRACTION, TaskCategory.SUMMARIZATION}
                    and not getattr(req, "requires_specialist", False)
                    and req.estimated_input_tokens <= 1500
                )
            )
            if is_lightweight_task and is_compact_fast and not is_gui_grounding:
                score += 30.0
                reasons.append("Compact fast-tier model prioritized for lightweight classification/extraction")
            elif (
                model.is_local
                and "bonsai" in lower_name
                and operating_mode in {OperatingMode.LOCAL, OperatingMode.AUTO}
                and (
                    analysis.complexity_score >= 0.45
                    or analysis.cognitive_stage in {"PLAN", "REPLAN"}
                    or req.category in {TaskCategory.CODING, TaskCategory.REASONING}
                    or any(
                        kw in (prompt or "").lower()
                        for kw in (
                            "hard",
                            "complex",
                            "coding",
                            "code",
                            "debug",
                            "refactor",
                            "architecture",
                            "algorithm",
                            "math",
                            "proof",
                            "plan",
                            "design",
                        )
                    )
                )
            ):
                score += 65.0
                reasons.append("Bonsai 2.5 (27B) prioritized for complex local reasoning, coding & planning")
            elif (
                model.is_local
                and is_qwen
                and not is_compact_fast
                and operating_mode in {OperatingMode.LOCAL, OperatingMode.AUTO}
                and analysis.complexity_score < 0.45
                and (
                    is_lightweight_task
                    or req.category in {TaskCategory.TOOL_CALLING, TaskCategory.GENERAL, TaskCategory.EXTRACTION, TaskCategory.SUMMARIZATION}
                )
            ):
                score += 24.0
                reasons.append("Qwen 3.5 (9B) prioritized for fast tool-calling & low-latency local routing")
            elif (
                model.is_local
                and is_qwen
                and not is_compact_fast
                and not is_gui_grounding
                and not self.preferences.prefer_fast
                and (
                    analysis.complexity_score >= 0.45
                    or analysis.cognitive_stage in {"PLAN", "REPLAN"}
                    or req.category in {TaskCategory.CODING, TaskCategory.REASONING, TaskCategory.TOOL_CALLING}
                )
            ):
                score += 12.0
                reasons.append("Full-capacity local Qwen model prioritized for complex planning/reasoning")

            # Locality / operating mode preferences
            if model.is_local:
                if operating_mode == OperatingMode.LOCAL:
                    score += 50.0
                    reasons.append("Local execution enforced by LOCAL mode")
                elif operating_mode == OperatingMode.AUTO and self.preferences.prefer_local:
                    score += 35.0
                    reasons.append("Preferred local model execution")
                if operating_mode != OperatingMode.ONLINE and self.preferences.prefer_cost:
                    score += 20.0
                    reasons.append("Zero API cost (local model)")
            elif operating_mode == OperatingMode.ONLINE:
                score += 60.0
                reasons.append("Cloud execution prioritized in ONLINE mode")

            # Health & active cooldown penalty
            health_rec = self.health_monitor.get_record(model.provider)
            if health_rec and health_rec.status == HealthStatus.AVAILABLE:
                score += 25.0
                reasons.append("Provider verified healthy and available")
            elif health_rec and health_rec.status == HealthStatus.DEGRADED:
                score -= 30.0
                reasons.append("Provider is degraded (deprioritized)")

            cd_penalty, cd_reason = self.cooldown_manager.get_cooldown_penalty(model.provider)
            if cd_penalty < 0 and cd_reason:
                score += cd_penalty
                reasons.append(cd_reason)

            # Stacked provider priority & user configuration (suppressed while provider is in cooldown)
            if cd_penalty == 0.0:
                stack_order = [p.lower() for p in getattr(self.preferences, "provider_priority", []) or []]
                if prov_lower in stack_order:
                    idx = stack_order.index(prov_lower)
                    stack_bonus = max(4.0, 20.0 - (idx * 8.0))
                    score += stack_bonus
                    reasons.append(f"Stacked provider priority #{idx + 1}")

                if operating_mode == OperatingMode.LOCAL:
                    eff_prov = getattr(self.preferences, "local_preferred_provider", None) or self.preferences.preferred_provider
                    eff_model = getattr(self.preferences, "local_preferred_model", None) or self.preferences.preferred_model
                elif operating_mode == OperatingMode.ONLINE:
                    eff_prov = getattr(self.preferences, "online_preferred_provider", None) or self.preferences.preferred_provider
                    eff_model = getattr(self.preferences, "online_preferred_model", None) or self.preferences.preferred_model
                else:
                    eff_prov = getattr(self.preferences, "auto_preferred_provider", None) or self.preferences.preferred_provider
                    eff_model = getattr(self.preferences, "auto_preferred_model", None) or self.preferences.preferred_model

                pref_prov_bonus = (
                    85.0
                    if operating_mode == OperatingMode.ONLINE
                    else (
                        45.0
                        if (operating_mode == OperatingMode.AUTO and not self.preferences.prefer_local)
                        else (15.0 if operating_mode == OperatingMode.AUTO else 25.0)
                    )
                )
                pref_model_bonus = (
                    40.0
                    if operating_mode == OperatingMode.ONLINE
                    else (
                        30.0
                        if (operating_mode == OperatingMode.AUTO and not self.preferences.prefer_local)
                        else (15.0 if operating_mode == OperatingMode.AUTO else 25.0)
                    )
                )
                if eff_prov and prov_lower == eff_prov.lower():
                    score += pref_prov_bonus
                    reasons.append(f"Matches preferred provider '{eff_prov}'")
                if eff_model and (model.name == eff_model or model.id == eff_model):
                    score += pref_model_bonus
                    reasons.append(f"Matches preferred model '{eff_model}'")

            # Fast execution preference
            if self.preferences.prefer_fast:
                if health_rec and health_rec.latency_ms and health_rec.latency_ms < 200.0:
                    score += 15.0
                    reasons.append(f"Low latency provider ({health_rec.latency_ms:.1f}ms)")

            # OpenJarvis-inspired B1 CalibratedCompetenceModel trace feedback (local candidates only)
            if self.competence_model is not None and model.is_local:
                try:
                    pred = self.competence_model.predict_local_confidence(req.category.value)
                    if bool(pred.get("calibrated")) and int(pred.get("sample_size", 0)) >= 5:
                        conf = float(pred.get("local_confidence", 0.5))
                        delta = max(-15.0, min(15.0, (conf - 0.5) * 30.0))
                        score += delta
                        reasons.append(
                            f"B1 calibrated competence ({req.category.value}={conf:.2f}, adj={delta:+.1f})"
                        )
                except Exception as exc:
                    logger.debug("Ignored error in rank_candidates: %s", exc)

            reason_str = "; ".join(reasons) if reasons else "Eligible candidate"
            scored.append((model, score, reason_str))

        # Deterministic sort: score DESC, is_local DESC, provider ASC, id ASC
        scored.sort(key=lambda item: (-item[1], -int(item[0].is_local), item[0].provider, item[0].id))
        return scored

    def route(
        self,
        prompt: str,
        task_id: Optional[str] = None,
        hints: Optional[Dict[str, Any]] = None,
        operating_mode: Optional[OperatingMode] = None,
        offline_lock: Optional[OfflineLock] = None,
        requested_provider: Optional[str] = None,
        requested_model: Optional[str] = None,
    ) -> RoutingDecision:
        """Calculate and return the deterministic routing decision.

        Raises:
            OfflineLockBlockedError: If OFFLINE LOCK prevents an external request.
            PrivacyPolicyViolationError: If privacy policy forbids cloud routing.
            NoEligibleModelError: If no candidate satisfies constraints.
        """
        hints = hints or {}
        from sunday.core.config import settings
        from sunday.core.network_policy import network_policy

        # Resolve mode and lock from parameters, settings, and durable offline lock state
        mode = operating_mode or OperatingMode(settings.operating_mode)
        durable_state = network_policy.state_store.load()
        if durable_state.offline_lock == OfflineLock.LOCKED or str(settings.offline_lock).lower() == "locked":
            lock = OfflineLock.LOCKED
        else:
            lock = offline_lock or OfflineLock(settings.offline_lock)

        req = TaskClassifier.classify(prompt, hints)

        eligible, rejected = self.filter_candidates(
            req=req,
            operating_mode=mode,
            offline_lock=lock,
            requested_provider=requested_provider,
            requested_model=requested_model,
        )

        if not eligible:
            # Check if specific security/privacy override triggered the emptiness
            if lock == OfflineLock.LOCKED and (
                (
                    requested_provider
                    and not (self.registry.get(requested_provider) and self.registry.get(requested_provider).is_local)
                )
                or any("OFFLINE LOCK prohibits" in r for r in rejected.values())
            ):
                raise OfflineLockBlockedError(
                    f"OFFLINE LOCK is active: cannot execute request with cloud provider '{requested_provider}'"
                    if requested_provider
                    else "OFFLINE LOCK prohibits all cloud/external model execution"
                )

            if mode == OperatingMode.LOCAL and requested_provider and not (self.registry.get(requested_provider) and self.registry.get(requested_provider).is_local):
                raise PrivacyPolicyViolationError(f"LOCAL operating mode forbids cloud provider '{requested_provider}'")

            req_prov_inst = self.registry.get(requested_provider) if requested_provider else None
            if req.privacy_level in {PrivacyLevel.PRIVATE, PrivacyLevel.SENSITIVE} and any(
                "policy forbids cloud" in r for r in rejected.values()
            ) and not (req_prov_inst is not None and req_prov_inst.is_local):
                raise PrivacyPolicyViolationError(
                    f"Request contains sensitive data but no eligible local models were found. Cloud processing is blocked by privacy policy."
                )

            raise NoEligibleModelError(
                f"No eligible model found for task '{req.category.value}' in mode '{mode.value}'.",
                reasons=rejected,
            )

        ranked = self.rank_candidates(eligible, req, mode, hints=hints, prompt=prompt)
        winner, win_score, win_reason = ranked[0]

        return RoutingDecision(
            selected_provider=winner.provider,
            selected_model=winner.name,
            operating_mode=mode,
            task_category=req.category,
            required_capabilities=list(req.required_capabilities),
            privacy_level=req.privacy_level,
            reason=f"Selected {winner.id} (Score: {win_score:.1f}): {win_reason}",
            rejected_candidates=rejected,
            is_local=winner.is_local,
            task_id=task_id,
            estimated_latency_ms=getattr(self.health_monitor.get_record(winner.provider), "latency_ms", None),
            estimated_cost=0.0 if winner.is_local else None,
            timestamp=datetime.now(timezone.utc),
            requires_confirmation=False,
        )

    def preview(
        self,
        prompt: str,
        hints: Optional[Dict[str, Any]] = None,
        operating_mode: Optional[OperatingMode] = None,
        offline_lock: Optional[OfflineLock] = None,
        requested_provider: Optional[str] = None,
        requested_model: Optional[str] = None,
    ) -> RoutingDecision:
        """Preview routing decision without executing model inference."""
        return self.route(
            prompt=prompt,
            task_id="preview",
            hints=hints,
            operating_mode=operating_mode,
            offline_lock=offline_lock,
            requested_provider=requested_provider,
            requested_model=requested_model,
        )

