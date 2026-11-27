"""Multi-model intelligence orchestration layer for Sunday.

Unifies four orchestration pillars atop Sunday's existing Cognitive Core:
1. Resilient fallback: per-provider cooldowns and quota exhaustion tracking.
2. Stage- & modality-aware capability routing: matches cognitive stage & task traits.
3. Collaborative stacking: pairs scout/vision analysts with specialized lead models.
4. Adaptive local/cloud routing: keeps routine and sensitive tasks local while escalating
   high-complexity, multimodal, or long-context tasks when policy allows.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import threading
import time
from typing import TYPE_CHECKING, Any, Dict, List, Literal, Optional, Tuple

from sunday.core.audit import redact_secrets
from .model_catalog import ModelCapability, ModelEntry
from .modes import OfflineLock, OperatingMode, is_local_provider
from .providers.base import GenerationResult, RateLimitError
from .task_classifier import PrivacyLevel, TaskCategory, TaskClassifier, TaskRequirement

if TYPE_CHECKING:
    from .model_gateway import ModelGateway


@dataclass
class ProviderCooldownState:
    """Cooldown status for a provider after rate-limit, quota, or transient errors."""

    provider: str
    failure_kind: Literal["rate_limited", "quota_exhausted", "transient_error"]
    reason: str
    cooldown_until: float
    failure_count: int = 1
    last_model: Optional[str] = None

    def is_active(self, now: Optional[float] = None) -> bool:
        current = time.monotonic() if now is None else now
        return current < self.cooldown_until

    def remaining_seconds(self, now: Optional[float] = None) -> float:
        current = time.monotonic() if now is None else now
        return max(0.0, self.cooldown_until - current)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "provider": self.provider,
            "failure_kind": self.failure_kind,
            "reason": self.reason,
            "remaining_seconds": round(self.remaining_seconds(), 1),
            "failure_count": self.failure_count,
            "last_model": self.last_model,
        }


class QuotaAndCooldownManager:
    """Thread-safe tracker for rate limits, quota exhaustion, and transient error cooldowns."""

    RATE_LIMIT_COOLDOWN_SECONDS = 60.0
    QUOTA_EXHAUSTED_COOLDOWN_SECONDS = 3600.0
    TRANSIENT_COOLDOWN_SECONDS = 15.0

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._states: Dict[str, ProviderCooldownState] = {}

    @staticmethod
    def classify_failure(exc: Exception) -> Tuple[Literal["rate_limited", "quota_exhausted", "transient_error"], float]:
        msg = str(exc).lower()
        if any(
            tok in msg
            for tok in (
                "insufficient_quota",
                "insufficient balance",
                "quota exceeded",
                "credit",
                "billing",
            )
        ):
            return ("quota_exhausted", QuotaAndCooldownManager.QUOTA_EXHAUSTED_COOLDOWN_SECONDS)
        if isinstance(exc, RateLimitError) or any(
            tok in msg
            for tok in (
                "429",
                "rate limit",
                "ratelimit",
                "too many requests",
                "resource_exhausted",
                "quota",
            )
        ):
            return ("rate_limited", QuotaAndCooldownManager.RATE_LIMIT_COOLDOWN_SECONDS)
        return ("transient_error", QuotaAndCooldownManager.TRANSIENT_COOLDOWN_SECONDS)

    def record_failure(self, provider: str, model: Optional[str], exc: Exception) -> ProviderCooldownState:
        prov = (provider or "").strip().lower()
        kind, duration = self.classify_failure(exc)
        safe_reason = redact_secrets(str(exc))[:200] or kind
        now = time.monotonic()
        with self._lock:
            prev = self._states.get(prov)
            count = (prev.failure_count + 1) if (prev and prev.is_active(now)) else 1
            if kind == "transient_error" and count > 1:
                duration = min(120.0, duration * count)
            state = ProviderCooldownState(
                provider=prov,
                failure_kind=kind,
                reason=safe_reason,
                cooldown_until=now + duration,
                failure_count=count,
                last_model=model,
            )
            self._states[prov] = state
            return state

    def record_success(self, provider: str) -> None:
        prov = (provider or "").strip().lower()
        with self._lock:
            self._states.pop(prov, None)

    def clear(self, provider: Optional[str] = None) -> None:
        with self._lock:
            if provider is None:
                self._states.clear()
            else:
                self._states.pop(provider.strip().lower(), None)

    def get_state(self, provider: str) -> Optional[ProviderCooldownState]:
        prov = (provider or "").strip().lower()
        now = time.monotonic()
        with self._lock:
            state = self._states.get(prov)
            if state is None:
                return None
            if not state.is_active(now):
                self._states.pop(prov, None)
                return None
            return state

    def is_in_cooldown(self, provider: str) -> bool:
        return self.get_state(provider) is not None

    def get_cooldown_penalty(self, provider: str) -> Tuple[float, Optional[str]]:
        state = self.get_state(provider)
        if state is None:
            return (0.0, None)
        if state.failure_kind == "quota_exhausted":
            return (-250.0, f"Quota exhausted ({state.reason})")
        if state.failure_kind == "rate_limited":
            return (-200.0, f"Rate-limit cooldown active ({state.reason})")
        return (-100.0, f"Transient failure cooldown ({state.reason})")

    def to_dict(self) -> Dict[str, Dict[str, Any]]:
        now = time.monotonic()
        with self._lock:
            active: Dict[str, Dict[str, Any]] = {}
            for prov, state in list(self._states.items()):
                if state.is_active(now):
                    active[prov] = state.to_dict()
                else:
                    self._states.pop(prov, None)
            return active


@dataclass
class AdaptiveComplexityAnalysis:
    """Complexity, privacy, stage, and specialist affinity assessment for routing."""

    complexity_score: float
    cognitive_stage: str
    privacy_pinned_local: bool
    recommended_tier: Literal["local_fast", "local_reasoning", "cloud_specialist", "collaborative_stack"]
    specialist_affinity: Optional[str] = None
    reasons: List[str] = field(default_factory=list)


class AdaptiveHybridPolicy:
    """Evaluates complexity, privacy, and cognitive stage for adaptive local/cloud routing."""

    COMPLEXITY_KEYWORDS = (
        "architecture",
        "refactor",
        "audit",
        "root cause",
        "traceback",
        "benchmark",
        "compare",
        "synthesize",
        "multi-step",
        "formal",
        "proof",
        "algorithm",
        "optimize",
        "security",
        "debug",
    )

    @classmethod
    def analyze_request(
        cls,
        prompt: str,
        req: TaskRequirement,
        hints: Optional[Dict[str, Any]] = None,
        allow_cloud_for_sensitive: bool = False,
    ) -> AdaptiveComplexityAnalysis:
        hints = hints or {}
        stage = str(hints.get("cognitive_stage") or "GENERAL").strip().upper()
        privacy_pinned = (
            req.privacy_level in {PrivacyLevel.PRIVATE, PrivacyLevel.SENSITIVE}
            and not allow_cloud_for_sensitive
        )
        reasons: List[str] = []

        base_map = {
            TaskCategory.GENERAL: 0.20,
            TaskCategory.EXTRACTION: 0.20,
            TaskCategory.SUMMARIZATION: 0.35,
            TaskCategory.TOOL_CALLING: 0.50,
            TaskCategory.VISION: 0.60,
            TaskCategory.CODING: 0.65,
            TaskCategory.REASONING: 0.65,
            TaskCategory.RESEARCH: 0.65,
        }
        score = base_map.get(req.category, 0.30)

        if req.estimated_input_tokens > 6000:
            score += 0.30
            reasons.append("long_context_gt_6000")
        elif req.estimated_input_tokens > 1500:
            score += 0.15
            reasons.append("medium_context_gt_1500")

        lower = (prompt or "").lower()
        if any(kw in lower for kw in cls.COMPLEXITY_KEYWORDS):
            score += 0.20
            reasons.append("architectural_or_analytical_keywords")

        if getattr(req, "requires_specialist", False):
            score += 0.25
            reasons.append("explicit_specialist_requested")

        score = min(1.0, max(0.0, score))

        affinity: Optional[str] = None
        if req.category == TaskCategory.VISION or stage == "VISION" or hints.get("has_images"):
            affinity = "gemini"
        elif req.category == TaskCategory.CODING or stage in {"PLAN", "REPLAN"}:
            affinity = "deepseek"
        elif (
            req.category in {TaskCategory.RESEARCH, TaskCategory.SUMMARIZATION}
            or stage == "SYNTHESIZE"
            or req.estimated_input_tokens > 6000
        ):
            affinity = "gemini"
        elif req.category == TaskCategory.REASONING:
            affinity = "deepseek"

        if privacy_pinned:
            tier: Literal["local_fast", "local_reasoning", "cloud_specialist", "collaborative_stack"] = (
                "local_reasoning" if score >= 0.45 else "local_fast"
            )
            reasons.append(f"privacy_pinned_{req.privacy_level.value}")
        elif score >= 0.75:
            tier = "collaborative_stack"
        elif score >= 0.55:
            tier = "cloud_specialist"
        else:
            tier = "local_fast"

        return AdaptiveComplexityAnalysis(
            complexity_score=round(score, 3),
            cognitive_stage=stage,
            privacy_pinned_local=privacy_pinned,
            recommended_tier=tier,
            specialist_affinity=affinity,
            reasons=reasons,
        )


@dataclass
class CollaborationStepTrace:
    """Telemetry for a single stage inside a collaborative multi-model stack."""

    role: str
    provider: str
    model: str
    is_local: bool
    summary: str

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class CollaborationResult:
    """Result from running a two-stage collaborative multi-model stack."""

    result: GenerationResult
    steps: List[CollaborationStepTrace]
    summary: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "summary": self.summary,
            "steps": [s.to_dict() for s in self.steps],
        }


class MultiModelStackOrchestrator:
    """Coordinates genuine multi-model collaboration across stacked local and cloud providers."""

    @staticmethod
    def select_collaborative_roles(
        gateway: ModelGateway,
        prompt: str,
        hints: Optional[Dict[str, Any]],
        mode: OperatingMode,
        lock: OfflineLock,
    ) -> Optional[Dict[str, ModelEntry]]:
        """Select distinct Stage A (analyst/vision) and Stage B (lead specialist) models."""
        if lock == OfflineLock.LOCKED or mode == OperatingMode.LOCAL:
            return None
        if not getattr(gateway.preferences, "enable_collaborative_stacking", True):
            return None

        hints = hints or {}
        req = TaskClassifier.classify(prompt, hints)
        if (
            req.privacy_level in {PrivacyLevel.PRIVATE, PrivacyLevel.SENSITIVE}
            and not getattr(gateway.preferences, "allow_cloud_for_sensitive", False)
        ):
            return None

        eligible, _ = gateway.router.filter_candidates(
            req=req,
            operating_mode=mode,
            offline_lock=lock,
        )
        if not eligible:
            return None

        analysis = AdaptiveHybridPolicy.analyze_request(
            prompt,
            req,
            hints,
            allow_cloud_for_sensitive=bool(getattr(gateway.preferences, "allow_cloud_for_sensitive", False)),
        )

        # Case 1: Multimodal + Code/Reasoning split
        if hints.get("has_images") or req.category == TaskCategory.VISION:
            vision_req = TaskRequirement(
                category=TaskCategory.VISION,
                required_capabilities=[ModelCapability.VISION],
                privacy_level=req.privacy_level,
                estimated_input_tokens=req.estimated_input_tokens,
            )
            vision_eligible, _ = gateway.router.filter_candidates(
                req=vision_req,
                operating_mode=mode,
                offline_lock=lock,
            )
            if not vision_eligible:
                return None
            vision_ranked = gateway.router.rank_candidates(vision_eligible, vision_req, mode, hints=hints)
            vision_analyst = vision_ranked[0][0]

            text_req = TaskRequirement(
                category=TaskCategory.CODING if "code" in prompt.lower() else TaskCategory.REASONING,
                required_capabilities=[ModelCapability.TEXT_GENERATION],
                privacy_level=req.privacy_level,
                estimated_input_tokens=req.estimated_input_tokens,
            )
            text_eligible, _ = gateway.router.filter_candidates(
                req=text_req,
                operating_mode=mode,
                offline_lock=lock,
            )
            specialist_candidates = [
                m for m in text_eligible
                if (m.provider, m.name) != (vision_analyst.provider, vision_analyst.name) and not m.is_local
            ]
            if specialist_candidates:
                lead_ranked = gateway.router.rank_candidates(specialist_candidates, text_req, mode, hints=hints)
                return {"vision_analyst": vision_analyst, "lead_specialist": lead_ranked[0][0]}
            return None

        # Only trigger text-only collaboration for complex coding, reasoning, or research tasks
        if analysis.complexity_score < 0.55 and not hints.get("force_collaborative_stack"):
            return None

        online_candidates = [m for m in eligible if not m.is_local and m.name != "default"]
        local_candidates = [m for m in eligible if m.is_local and m.name != "default"]
        if not online_candidates:
            return None

        lead_ranked = gateway.router.rank_candidates(online_candidates, req, mode, hints=hints)
        lead_specialist = lead_ranked[0][0]

        # Case 2: AUTO mode Local Scout + Cloud Specialist
        if mode == OperatingMode.AUTO and local_candidates:
            local_ranked = gateway.router.rank_candidates(local_candidates, req, OperatingMode.LOCAL, hints=hints)
            scout_analyst = local_ranked[0][0]
            return {"scout_analyst": scout_analyst, "lead_specialist": lead_specialist}

        # Case 3: Cross-cloud collaborative stack (2+ distinct online providers)
        other_cloud = [m for m in online_candidates if m.provider != lead_specialist.provider]
        if other_cloud:
            fast_first = sorted(
                other_cloud,
                key=lambda m: (
                    0 if ("flash" in m.name.lower() or "mini" in m.name.lower()) else 1,
                    m.provider,
                ),
            )
            return {"scout_analyst": fast_first[0], "lead_specialist": lead_specialist}

        return None

    async def run_collaborative_stack(
        self,
        gateway: ModelGateway,
        prompt: str,
        hints: Optional[Dict[str, Any]],
        mode: OperatingMode,
        lock: OfflineLock,
        temperature: float = 0.3,
        max_tokens: Optional[int] = None,
        **kwargs: Any,
    ) -> Optional[CollaborationResult]:
        """Run Stage A analyst followed by Stage B capability-matched lead specialist."""
        req = TaskClassifier.classify(prompt or "", hints)
        if (
            req.privacy_level in {PrivacyLevel.PRIVATE, PrivacyLevel.SENSITIVE}
            and not getattr(gateway.preferences, "allow_cloud_for_sensitive", False)
        ):
            return None

        roles = self.select_collaborative_roles(gateway, prompt, hints, mode, lock)
        if not roles:
            return None

        stage_a_role = "vision_analyst" if "vision_analyst" in roles else "scout_analyst"
        stage_a = roles[stage_a_role]
        stage_b = roles["lead_specialist"]

        stage_a_inst = gateway.registry.get(stage_a.provider)
        stage_b_inst = gateway.registry.get(stage_b.provider)
        if stage_a_inst is None or stage_b_inst is None:
            return None
        try:
            gateway._validate_provider_access(
                stage_a.provider,
                stage_a_inst,
                mode,
                lock,
                model_name=stage_a.name,
                prompt=prompt,
                hints=hints,
            )
            gateway._validate_provider_access(
                stage_b.provider,
                stage_b_inst,
                mode,
                lock,
                model_name=stage_b.name,
                prompt=prompt,
                hints=hints,
            )
        except Exception:
            return None

        if stage_a_role == "vision_analyst":
            stage_a_prompt = (
                "Extract all relevant visual details, text, error messages, UI elements, and code visible in the image(s) "
                "concisely so a specialist model can solve the user's request.\n\n"
                f"User Request: {prompt}"
            )
        else:
            stage_a_prompt = (
                "Analyze this request concisely, surface key constraints, suspected root causes, edge cases, and an "
                "initial technical outline for the lead specialist model.\n\n"
                f"Request: {prompt}"
            )

        stage_a_kwargs = gateway._sanitize_provider_kwargs(stage_a.provider, kwargs)
        stage_a_kwargs.pop("hints", None)
        stage_a_kwargs.pop("collaborative_stack", None)
        if stage_a_role != "vision_analyst":
            stage_a_kwargs.pop("images", None)

        try:
            res_a = await stage_a_inst.generate(
                prompt=stage_a_prompt,
                model=stage_a.name,
                temperature=0.2,
                max_tokens=320,
                **stage_a_kwargs,
            )
            gateway.cooldown_manager.record_success(stage_a.provider)
            brief_a = (res_a.text or "").strip()
        except Exception as exc:
            gateway.cooldown_manager.record_failure(stage_a.provider, stage_a.name, exc)
            return None

        if not brief_a:
            return None

        stage_b_prompt = (
            f"{prompt}\n\n"
            f"[Collaborative Stack — Stage A ({stage_a_role}: {stage_a.provider}/{stage_a.name}) Analysis]\n"
            f"{brief_a[:2500]}\n\n"
            "Synthesize the complete, verified response using the analysis above."
        )
        stage_b_kwargs = gateway._sanitize_provider_kwargs(stage_b.provider, kwargs)
        stage_b_kwargs.pop("hints", None)
        stage_b_kwargs.pop("collaborative_stack", None)
        if stage_a_role == "vision_analyst":
            stage_b_kwargs.pop("images", None)

        try:
            res_b = await stage_b_inst.generate(
                prompt=stage_b_prompt,
                model=stage_b.name,
                temperature=temperature,
                max_tokens=max_tokens,
                **stage_b_kwargs,
            )
            gateway.cooldown_manager.record_success(stage_b.provider)
        except Exception as exc:
            gateway.cooldown_manager.record_failure(stage_b.provider, stage_b.name, exc)
            return None

        summary = (
            f"Collaborative Stack: {stage_a.provider}/{stage_a.name} ({stage_a_role}) -> "
            f"{stage_b.provider}/{stage_b.name} (lead_specialist)"
        )
        traces = [
            CollaborationStepTrace(
                role=stage_a_role,
                provider=stage_a.provider,
                model=stage_a.name,
                is_local=bool(stage_a.is_local or is_local_provider(stage_a.provider)),
                summary=brief_a[:400],
            ),
            CollaborationStepTrace(
                role="lead_specialist",
                provider=stage_b.provider,
                model=stage_b.name,
                is_local=bool(stage_b.is_local or is_local_provider(stage_b.provider)),
                summary=(res_b.text or "")[:400],
            ),
        ]
        if res_b.metadata is None or not isinstance(res_b.metadata, dict):
            res_b.metadata = {}
        res_b.metadata["collaboration"] = {"summary": summary, "steps": [t.to_dict() for t in traces]}
        return CollaborationResult(result=res_b, steps=traces, summary=summary)
