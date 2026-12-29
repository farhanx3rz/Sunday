"""Model gateway - Sunday-owned inference gateway.

Common inference interface, provider registry, model catalog, health checking,
generation, streaming, intelligent routing, fallback, and privacy gating.
"""

import hashlib
import json
import math
import os
import re
import time
from typing import Any, AsyncIterator, Dict, List, Optional

from sunday.core.audit import redact_secrets
from .credentials import CredentialResolver
from .engine import InferenceEngine
from .health import HealthCheckRecord, HealthMonitor
from .model_catalog import HealthStatus, ModelCapability, ModelCatalog, ModelEntry, ModelHealth
from .modes import ModeConfig, ModeEnforcer, OfflineLock, OperatingMode, is_local_provider
from .orchestration import MultiModelStackOrchestrator, QuotaAndCooldownManager
from .providers.anthropic import AnthropicProvider
from .providers.base import (
    AuthenticationError,
    CapabilityNotSupportedError,
    Provider,
    ProviderAdapter,
    ProviderError,
    ProviderHealth,
    ProviderUnavailableError,
    RateLimitError,
    TimeoutError,
)
from .providers.ollama import OllamaProvider
from .providers.openai_compatible import BonsaiLocalProvider, DeepSeekProvider, GeminiProvider, GrokProvider, MyGpuProvider, NvidiaProvider, OmniRouteProvider, OpenAICompatibleProvider, SenseNovaProvider
from .registry import ProviderRegistry
from .router import (
    EscalationStateEnvelope,
    ModelRouter,
    NoEligibleModelError,
    OfflineLockBlockedError,
    PrivacyPolicyViolationError,
    RoutingDecision,
    RoutingPreferences,
)
from .task_classifier import PrivacyLevel, TaskCategory, TaskClassifier, TaskRequirement
from .traces import RoutingTraceRecord, RoutingTraceRepository
from .types import GenerationResult, StreamChunk

from .embeddings import (
    ModelGatewayEmbeddingsMixin,
    generate_deterministic_embeddings,
    generate_local_semantic_embeddings,
)
from .escalation import ModelGatewayEscalationMixin
from .policy_access import ModelGatewayPolicyMixin
from .provider_sync import ModelGatewayProviderSyncMixin

__all__ = [
    "ModelGateway",
    "ModelGatewayEmbeddingsMixin",
    "ModelGatewayEscalationMixin",
    "ModelGatewayPolicyMixin",
    "ModelGatewayProviderSyncMixin",
    "generate_deterministic_embeddings",
    "generate_local_semantic_embeddings",
    "GenerationResult",
    "StreamChunk",
    "OperatingMode",
    "OfflineLock",
    "ProviderRegistry",
]


class ModelGateway(
    ModelGatewayProviderSyncMixin,
    ModelGatewayPolicyMixin,
    ModelGatewayEscalationMixin,
    ModelGatewayEmbeddingsMixin,
):
    """Unified inference gateway owning provider lifecycle, routing, and model execution."""
    def __init__(
        self,
        catalog: Optional[ModelCatalog] = None,
        registry: Optional[ProviderRegistry] = None,
        health_monitor: Optional[HealthMonitor] = None,
        credential_resolver: Optional[CredentialResolver] = None,
        routing_preferences: Optional[RoutingPreferences] = None,
        trace_repo: Optional[RoutingTraceRepository] = None,
    ) -> None:
        self.catalog = catalog or ModelCatalog()
        self.registry = registry or ProviderRegistry()
        self.health_monitor = health_monitor or HealthMonitor()
        self.credential_resolver = credential_resolver or CredentialResolver()
        self.trace_repo = trace_repo or RoutingTraceRepository()
        self.cooldown_manager = QuotaAndCooldownManager()
        self.stack_orchestrator = MultiModelStackOrchestrator()
        _comp_model = None
        try:
            from sunday.autonomy.calibration import get_competence_model

            _comp_model = get_competence_model()
        except Exception:
            _comp_model = None
        self.router = ModelRouter(
            catalog=self.catalog,
            registry=self.registry,
            health_monitor=self.health_monitor,
            preferences=routing_preferences or RoutingPreferences(),
            cooldown_manager=self.cooldown_manager,
            competence_model=_comp_model,
        )
        self._engines: Dict[str, InferenceEngine] = {}
        self._provider_selected_models: Dict[str, str] = {}
        self._ollama_embed_unavailable_until: float = 0.0

        # Register standard default providers
        ollama_caps = {
            ModelCapability.TEXT_GENERATION,
            ModelCapability.STREAMING,
            ModelCapability.VISION,
            ModelCapability.CODE,
            ModelCapability.EMBEDDING,
        }
        self.registry.register(OllamaProvider(supported_capabilities=ollama_caps), overwrite=True)
        self.registry.register(OpenAICompatibleProvider(), overwrite=True)
        self.registry.register(AnthropicProvider(), overwrite=True)
        self.registry.register(GrokProvider(), overwrite=True)
        self.registry.register(NvidiaProvider(), overwrite=True)
        self.registry.register(DeepSeekProvider(), overwrite=True)
        self.registry.register(MyGpuProvider(), overwrite=True)
        self.registry.register(OmniRouteProvider(), overwrite=True)
        self.registry.register(GeminiProvider(), overwrite=True)
        self.registry.register(SenseNovaProvider(), overwrite=True)
        self.registry.register(BonsaiLocalProvider(), overwrite=True)
        if not os.environ.get("PYTEST_CURRENT_TEST"):
            from pathlib import Path

            prism_exe = Path.home() / ".sunday" / "runtimes" / "prism-llamacpp" / "llama-server.exe"
            if prism_exe.exists() or os.environ.get("SUNDAY_BONSAI_BASE_URL"):
                self.catalog.register(
                    ModelEntry(
                        id="bonsai_local:bonsai-2.5-27b",
                        name="bonsai-2.5-27b",
                        provider="bonsai_local",
                        capabilities=BonsaiLocalProvider.infer_capabilities("bonsai-2.5-27b"),
                        is_local=True,
                        context_window=4096,
                        input_modalities=["text"],
                        estimated_vram_mb=7500,
                        metadata_source="configured",
                        metadata=BonsaiLocalProvider.infer_metadata("bonsai-2.5-27b"),
                    )
                )
        if os.environ.get("SUNDAY_VLLM_BASE_URL"):
            from .providers import VLLMProvider

            self.registry.register(VLLMProvider(base_url=os.environ["SUNDAY_VLLM_BASE_URL"]), overwrite=True)
        if os.environ.get("SUNDAY_SGLANG_BASE_URL"):
            from .providers import SGLangProvider

            self.registry.register(SGLangProvider(base_url=os.environ["SUNDAY_SGLANG_BASE_URL"]), overwrite=True)

        # Register local SenseNova models only when explicitly enabled/configured via environment
        sensenova_configured = bool(
            os.environ.get("SUNDAY_SENSENOVA_BASE_URL")
            or os.environ.get("SENSENOVA_BASE_URL")
            or os.environ.get("SUNDAY_SENSENOVA_ENABLED", "").lower() in {"1", "true", "yes"}
        )
        if sensenova_configured and not os.environ.get("PYTEST_CURRENT_TEST"):
            self.sync_sensenova_models()

        self.sync_all_configured_online_providers()

    @property
    def _providers(self) -> Dict[str, ProviderAdapter]:
        """Backward compatibility dictionary accessor."""
        return self.registry._providers

    @property
    def preferences(self) -> RoutingPreferences:
        return self.router.preferences

    def register_provider(self, name: str, provider: ProviderAdapter) -> None:
        """Register a provider adapter under a given name."""
        if hasattr(provider, "name") and provider.name != name:
            provider.name = name
        self.registry.register(provider, overwrite=True)

    def register_engine(self, name: str, engine: InferenceEngine) -> None:
        """Register an inference engine (legacy interface)."""
        self._engines[name] = engine

    def register_model(self, entry: ModelEntry) -> None:
        """Register a model descriptor in the catalog."""
        self.catalog.register(entry)

    def get_provider(self, name: str) -> Optional[ProviderAdapter]:
        """Retrieve a registered provider adapter."""
        return self.registry.get(name)

    async def generate(
        self,
        prompt: str,
        model: Optional[str] = None,
        provider: Optional[str] = "ollama",
        temperature: float = 0.7,
        max_tokens: Optional[int] = None,
        operating_mode: Optional[str] = None,
        offline_lock: Optional[str] = None,
        fallback_providers: Optional[List[str]] = None,
        **kwargs: Any,
    ) -> GenerationResult:
        """Generate text completion with routing, privacy enforcement, and fallback."""
        mode, lock = self._get_active_modes(operating_mode, offline_lock)
        task_id = kwargs.get("task_id")
        _, effective_hints, privacy_pinned = self._classify_effective_hints(prompt, kwargs.get("hints"))

        # Determine target provider and model
        decision: Optional[RoutingDecision] = None
        explicit_provider = bool(provider and provider.lower() != "auto")
        if explicit_provider:
            target_provider = str(provider)
            provider_inst = self.registry.get(target_provider)
            if provider_inst is None:
                raise ProviderError(f"Provider '{target_provider}' not registered", target_provider)
            # Enforce hard security boundaries
            self._validate_provider_access(
                target_provider,
                provider_inst,
                mode,
                lock,
                task_id,
                model or "default",
                prompt=prompt,
                hints=effective_hints,
            )
            target_model, decision = await self._resolve_target_model_for_provider(
                target_provider=target_provider,
                provider_inst=provider_inst,
                model=model,
                prompt=prompt,
                task_id=task_id,
                hints=effective_hints,
                mode=mode,
                lock=lock,
            )
        else:
            # AUTO routing
            decision = self.router.route(
                prompt=prompt,
                task_id=task_id,
                hints=effective_hints,
                operating_mode=mode,
                offline_lock=lock,
                requested_model=model,
            )
            target_provider = decision.selected_provider
            target_model = decision.selected_model
            provider_inst = self.registry.get(target_provider)
            if provider_inst is None:
                raise ProviderError(f"Provider '{target_provider}' not registered", target_provider)
            self._validate_provider_access(
                target_provider,
                provider_inst,
                mode,
                lock,
                task_id,
                target_model,
                prompt=prompt,
                hints=effective_hints,
            )

        hints = effective_hints
        require_json = bool(kwargs.get("format") == "json" or hints.get("require_json"))
        start_time = time.perf_counter()
        fallback_attempts = 0

        if (
            not explicit_provider
            and not privacy_pinned
            and (hints.get("allow_collaborative_stack") or kwargs.get("collaborative_stack"))
            and getattr(self.preferences, "enable_collaborative_stacking", True)
        ):
            collab_kwargs = {k: v for k, v in kwargs.items() if k != "hints"}
            collab = await self.stack_orchestrator.run_collaborative_stack(
                gateway=self,
                prompt=prompt,
                hints=hints,
                mode=mode,
                lock=lock,
                temperature=temperature,
                max_tokens=max_tokens,
                **collab_kwargs,
            )
            if collab is not None:
                elapsed_ms = (time.perf_counter() - start_time) * 1000.0
                self.trace_repo.record(
                    RoutingTraceRecord(
                        task_id=task_id,
                        selected_provider=collab.result.provider or target_provider,
                        selected_model=collab.result.model or target_model,
                        operating_mode=mode.value,
                        task_category=decision.task_category.value if decision else "collaborative",
                        privacy_level=decision.privacy_level.value if decision else "unknown",
                        reason=collab.summary,
                        is_local=is_local_provider(collab.result.provider or target_provider),
                        actual_latency_ms=elapsed_ms,
                        token_usage=collab.result.usage,
                        fallback_attempts=0,
                        outcome="success",
                    )
                )
                return collab.result

        try:
            call_kwargs = self._sanitize_provider_kwargs(target_provider, kwargs)
            result = await provider_inst.generate(
                prompt=prompt,
                model=target_model,
                temperature=temperature,
                max_tokens=max_tokens,
                **call_kwargs,
            )
            self.cooldown_manager.record_success(target_provider)

            # Objective escalation: trigger strictly on verifiable failures (never CoT tags)
            esc_trigger_info = self._evaluate_escalation_triggers(
                result,
                hints=hints,
                require_json=require_json,
            )
            allow_escalation = (
                not privacy_pinned
                and (
                    not explicit_provider
                    or target_provider.lower() in {"ollama", "sensenova"}
                    or bool(fallback_providers)
                )
            )
            if esc_trigger_info and allow_escalation:
                trigger, reason_detail = esc_trigger_info
                esc_target = self._select_escalation_target(
                    failed_provider=target_provider,
                    failed_model=target_model,
                    prompt=prompt,
                    hints=effective_hints,
                    mode=mode,
                    lock=lock,
                    fallback_providers=fallback_providers,
                )
                if esc_target is not None:
                    esc_provider, esc_model, esc_inst = esc_target
                    self._validate_provider_access(
                        esc_provider,
                        esc_inst,
                        mode,
                        lock,
                        task_id=task_id,
                        model_name=esc_model,
                        prompt=prompt,
                        hints=effective_hints,
                    )
                    esc_prompt = self._build_escalation_prompt(
                        prompt=prompt,
                        trigger=trigger,
                        failure_reason=reason_detail,
                        hints=hints,
                        failed_output=result.text,
                    )
                    esc_kwargs = self._sanitize_provider_kwargs(esc_provider, kwargs)
                    fallback_attempts += 1
                    try:
                        fb_start = time.perf_counter()
                        escalated_result = await esc_inst.generate(
                            prompt=esc_prompt,
                            model=esc_model,
                            temperature=temperature,
                            max_tokens=max_tokens,
                            **esc_kwargs,
                        )
                        fb_elapsed = (time.perf_counter() - fb_start) * 1000.0
                        esc_still_failing = self._evaluate_escalation_triggers(
                            escalated_result,
                            hints=hints,
                            require_json=require_json,
                        )
                        if escalated_result.text and escalated_result.text.strip() and esc_still_failing is None:
                            self.trace_repo.record(
                                RoutingTraceRecord(
                                    task_id=task_id,
                                    selected_provider=esc_provider,
                                    selected_model=esc_model,
                                    operating_mode=mode.value,
                                    task_category=decision.task_category.value if decision else "fallback",
                                    privacy_level=decision.privacy_level.value if decision else "unknown",
                                    reason=(
                                        f"Objective escalation ({trigger}: {reason_detail}) "
                                        f"from {target_provider}/{target_model} to {esc_provider}/{esc_model}"
                                    ),
                                    is_local=esc_inst.is_local,
                                    actual_latency_ms=fb_elapsed,
                                    token_usage=escalated_result.usage,
                                    fallback_attempts=fallback_attempts,
                                    outcome="success",
                                )
                            )
                            return escalated_result
                        self.trace_repo.record(
                            RoutingTraceRecord(
                                task_id=task_id,
                                selected_provider=esc_provider,
                                selected_model=esc_model,
                                operating_mode=mode.value,
                                task_category=decision.task_category.value if decision else "fallback",
                                privacy_level=decision.privacy_level.value if decision else "unknown",
                                reason=(
                                    f"Objective escalation ({trigger}: {reason_detail}) "
                                    f"from {target_provider}/{target_model} to {esc_provider}/{esc_model} did not resolve trigger"
                                ),
                                is_local=esc_inst.is_local,
                                actual_latency_ms=fb_elapsed,
                                token_usage=escalated_result.usage,
                                fallback_attempts=fallback_attempts,
                                outcome="failed",
                                error=esc_still_failing[1] if esc_still_failing else "Empty escalated response",
                            )
                        )
                    except Exception as esc_exc:
                        self.trace_repo.record(
                            RoutingTraceRecord(
                                task_id=task_id,
                                selected_provider=esc_provider,
                                selected_model=esc_model,
                                operating_mode=mode.value,
                                task_category=decision.task_category.value if decision else "fallback",
                                privacy_level=decision.privacy_level.value if decision else "unknown",
                                reason=(
                                    f"Objective escalation ({trigger}: {reason_detail}) "
                                    f"from {target_provider}/{target_model} to {esc_provider}/{esc_model} raised error"
                                ),
                                is_local=esc_inst.is_local,
                                fallback_attempts=fallback_attempts,
                                outcome="failed",
                                error=redact_secrets(str(esc_exc)),
                            )
                        )

            elapsed_ms = (time.perf_counter() - start_time) * 1000.0

            # Record success trace
            self.trace_repo.record(
                RoutingTraceRecord(
                    task_id=task_id,
                    selected_provider=target_provider,
                    selected_model=target_model,
                    operating_mode=mode.value,
                    task_category=decision.task_category.value if decision else "explicit",
                    privacy_level=decision.privacy_level.value if decision else "unknown",
                    reason=decision.reason if decision else f"Explicitly requested {target_provider}",
                    rejected_candidates=decision.rejected_candidates if decision else {},
                    is_local=provider_inst.is_local,
                    actual_latency_ms=elapsed_ms,
                    token_usage=result.usage,
                    fallback_attempts=fallback_attempts,
                    outcome="success",
                )
            )
            return result

        except (
            OfflineLockBlockedError,
            PrivacyPolicyViolationError,
            CapabilityNotSupportedError,
        ):
            # Non-retryable policy/capability errors are raised immediately without fallback
            raise

        except Exception as exc:
            if isinstance(exc, AuthenticationError) and explicit_provider and not fallback_providers:
                raise
            # Check if fallback is permitted
            self._mark_model_unhealthy_on_load_error(target_provider, target_model, exc)
            elapsed_ms = (time.perf_counter() - start_time) * 1000.0
            can_fallback = False

            if fallback_providers:
                can_fallback = True
            elif explicit_provider:
                # Explicitly requested providers must not silently fail over unless fallback_providers were supplied
                can_fallback = False
            elif mode == OperatingMode.LOCAL:
                # Local mode may only fallback to another enabled local catalog provider
                can_fallback = len([m for m in self.catalog.list_local() if getattr(m, "enabled", True)]) > 1
            elif mode == OperatingMode.ONLINE and self.router.preferences.allow_cloud_fallback:
                can_fallback = True
            elif mode == OperatingMode.AUTO:
                can_fallback = True

            if can_fallback and fallback_attempts < 4:
                fb_prompt = (
                    self._build_escalation_prompt(
                        prompt=prompt,
                        trigger="provider_error",
                        failure_reason=redact_secrets(str(exc)),
                        hints=hints,
                    )
                    if hints.get("escalation_state")
                    else prompt
                )
                tried_pairs: set[tuple[str, str]] = {(target_provider, target_model)}
                # 1. Try explicitly requested fallback_providers first (respecting mode & lock)
                if fallback_providers:
                    for fb_provider in fallback_providers:
                        if fallback_attempts >= 4 or fb_provider == target_provider:
                            continue
                        fb_inst = self.registry.get(fb_provider)
                        if not fb_inst:
                            continue
                        try:
                            self._validate_provider_access(
                                fb_provider,
                                fb_inst,
                                mode,
                                lock,
                                prompt=prompt,
                                hints=hints,
                            )
                        except (OfflineLockBlockedError, PrivacyPolicyViolationError):
                            continue
                        fallback_attempts += 1
                        tried_pairs.add((fb_provider, target_model))
                        try:
                            fb_start = time.perf_counter()
                            fb_kwargs = self._sanitize_provider_kwargs(fb_provider, kwargs)
                            res = await fb_inst.generate(
                                prompt=fb_prompt,
                                model=target_model,
                                temperature=temperature,
                                max_tokens=max_tokens,
                                **fb_kwargs,
                            )
                            fb_elapsed = (time.perf_counter() - fb_start) * 1000.0
                            self.trace_repo.record(
                                RoutingTraceRecord(
                                    task_id=task_id,
                                    selected_provider=fb_provider,
                                    selected_model=target_model,
                                    operating_mode=mode.value,
                                    task_category=decision.task_category.value if decision else "fallback",
                                    privacy_level=decision.privacy_level.value if decision else "unknown",
                                    reason=f"Fallback from {target_provider} ({redact_secrets(str(exc))}) to {fb_provider}",
                                    is_local=fb_inst.is_local,
                                    actual_latency_ms=fb_elapsed,
                                    token_usage=res.usage,
                                    fallback_attempts=fallback_attempts,
                                    outcome="success",
                                )
                            )
                            return res
                        except Exception:
                            continue

                # 2. Attempt policy-controlled catalog fallback across all stacked providers/models
                # (skip if caller explicitly pinned both primary provider and fallback_providers)
                if not (explicit_provider and fallback_providers):
                    fb_req = TaskClassifier.classify(prompt, effective_hints)
                    fallback_candidates, _ = self.router.filter_candidates(
                        req=fb_req,
                        operating_mode=mode,
                        offline_lock=lock,
                    )
                    cross_provider = [
                        m for m in fallback_candidates
                        if m.provider != target_provider and (m.provider, m.name) not in tried_pairs
                    ]
                    same_provider_alt = [
                        m
                        for m in fallback_candidates
                        if m.provider == target_provider
                        and m.name != target_model
                        and m.name != "default"
                        and (m.provider, m.name) not in tried_pairs
                    ]
                    ranked_alts: List[Any] = []
                    if cross_provider:
                        ranked_alts.extend(self.router.rank_candidates(cross_provider, fb_req, mode))
                    if same_provider_alt:
                        ranked_alts.extend(self.router.rank_candidates(same_provider_alt, fb_req, mode))
                else:
                    ranked_alts = []

                for alt_model, _, _ in ranked_alts:
                    if fallback_attempts >= 4:
                        break
                    if (alt_model.provider, alt_model.name) in tried_pairs:
                        continue
                    alt_provider_inst = self.registry.get(alt_model.provider)
                    if not alt_provider_inst:
                        continue
                    try:
                        self._validate_provider_access(
                            alt_model.provider,
                            alt_provider_inst,
                            mode,
                            lock,
                            task_id=task_id,
                            model_name=alt_model.name,
                            prompt=prompt,
                            hints=effective_hints,
                        )
                    except (OfflineLockBlockedError, PrivacyPolicyViolationError):
                        continue
                    tried_pairs.add((alt_model.provider, alt_model.name))
                    fallback_attempts += 1
                    try:
                        fb_start = time.perf_counter()
                        alt_kwargs = self._sanitize_provider_kwargs(alt_model.provider, kwargs)
                        res = await alt_provider_inst.generate(
                            prompt=fb_prompt,
                            model=alt_model.name,
                            temperature=temperature,
                            max_tokens=max_tokens,
                            **alt_kwargs,
                        )
                        fb_elapsed = (time.perf_counter() - fb_start) * 1000.0
                        self.cooldown_manager.record_success(alt_model.provider)

                        self.trace_repo.record(
                            RoutingTraceRecord(
                                task_id=task_id,
                                selected_provider=alt_model.provider,
                                selected_model=alt_model.name,
                                operating_mode=mode.value,
                                task_category=decision.task_category.value if decision else "fallback",
                                privacy_level=decision.privacy_level.value if decision else "unknown",
                                reason=f"Fallback from {target_provider} ({redact_secrets(str(exc))}) to {alt_model.provider}",
                                is_local=alt_provider_inst.is_local,
                                actual_latency_ms=fb_elapsed,
                                token_usage=res.usage,
                                fallback_attempts=fallback_attempts,
                                outcome="success",
                            )
                        )
                        return res
                    except Exception as fb_exc:
                        self._mark_model_unhealthy_on_load_error(alt_model.provider, alt_model.name, fb_exc)
                        continue

            # Record failure trace
            self.trace_repo.record(
                RoutingTraceRecord(
                    task_id=task_id,
                    selected_provider=target_provider,
                    selected_model=target_model,
                    operating_mode=mode.value,
                    task_category=decision.task_category.value if decision else "explicit",
                    privacy_level=decision.privacy_level.value if decision else "unknown",
                    reason=decision.reason if decision else f"Explicitly requested {target_provider}",
                    rejected_candidates=decision.rejected_candidates if decision else {},
                    is_local=provider_inst.is_local,
                    actual_latency_ms=elapsed_ms,
                    fallback_attempts=fallback_attempts,
                    outcome="failed",
                    error=redact_secrets(str(exc)),
                )
            )
            raise

    async def stream(
        self,
        prompt: str,
        model: Optional[str] = None,
        provider: Optional[str] = "ollama",
        temperature: float = 0.7,
        max_tokens: Optional[int] = None,
        operating_mode: Optional[str] = None,
        offline_lock: Optional[str] = None,
        **kwargs: Any,
    ) -> AsyncIterator[StreamChunk]:
        """Stream completion tokens with routing, privacy enforcement, and auto-route fallback."""
        mode, lock = self._get_active_modes(operating_mode, offline_lock)
        task_id = kwargs.get("task_id")
        stream_hints = {"stream": True, **(kwargs.get("hints") or {})}
        _, effective_stream_hints, _ = self._classify_effective_hints(prompt, stream_hints)
        explicit_provider = bool(provider and provider.lower() != "auto")

        if explicit_provider:
            target_provider = str(provider)
            provider_inst = self.registry.get(target_provider)
            if provider_inst is None:
                raise ProviderError(f"Provider '{target_provider}' not registered", target_provider)
            self._validate_provider_access(
                target_provider,
                provider_inst,
                mode,
                lock,
                task_id,
                model or "default",
                prompt=prompt,
                hints=effective_stream_hints,
            )
            target_model, _ = await self._resolve_target_model_for_provider(
                target_provider=target_provider,
                provider_inst=provider_inst,
                model=model,
                prompt=prompt,
                task_id=task_id,
                hints=effective_stream_hints,
                mode=mode,
                lock=lock,
            )
        else:
            decision = self.router.route(
                prompt=prompt,
                task_id=task_id,
                hints=effective_stream_hints,
                operating_mode=mode,
                offline_lock=lock,
                requested_model=model,
            )
            target_provider = decision.selected_provider
            target_model = decision.selected_model
            provider_inst = self.registry.get(target_provider)
            if provider_inst is None:
                raise ProviderError(f"Provider '{target_provider}' not registered", target_provider)
            self._validate_provider_access(
                target_provider,
                provider_inst,
                mode,
                lock,
                task_id,
                target_model,
                prompt=prompt,
                hints=effective_stream_hints,
            )

        call_kwargs = self._sanitize_provider_kwargs(target_provider, kwargs)
        yielded_any = False
        try:
            async for chunk in provider_inst.stream(
                prompt=prompt,
                model=target_model,
                temperature=temperature,
                max_tokens=max_tokens,
                **call_kwargs,
            ):
                if chunk.text:
                    yielded_any = True
                yield chunk
            self.cooldown_manager.record_success(target_provider)
        except (
            OfflineLockBlockedError,
            PrivacyPolicyViolationError,
            CapabilityNotSupportedError,
        ):
            raise
        except Exception as exc:
            if isinstance(exc, AuthenticationError) and explicit_provider:
                raise
            self._mark_model_unhealthy_on_load_error(target_provider, target_model, exc)
            if yielded_any or explicit_provider:
                raise
            req = TaskClassifier.classify(prompt, effective_stream_hints)
            fallback_candidates, _ = self.router.filter_candidates(
                req=req,
                operating_mode=mode,
                offline_lock=lock,
            )
            alt_candidates = [
                m
                for m in fallback_candidates
                if not (m.provider == target_provider and m.name == target_model) and m.name != "default"
            ]
            if not alt_candidates:
                raise
            ranked_alts = self.router.rank_candidates(alt_candidates, req, mode, hints=effective_stream_hints, prompt=prompt)
            last_exc: Exception = exc
            for alt_model, _, _ in ranked_alts[:4]:
                alt_inst = self.registry.get(alt_model.provider)
                if alt_inst is None:
                    continue
                try:
                    self._validate_provider_access(
                        alt_model.provider,
                        alt_inst,
                        mode,
                        lock,
                        task_id=task_id,
                        model_name=alt_model.name,
                        prompt=prompt,
                        hints=effective_stream_hints,
                    )
                except (OfflineLockBlockedError, PrivacyPolicyViolationError):
                    continue
                alt_kwargs = self._sanitize_provider_kwargs(alt_model.provider, kwargs)
                alt_yielded = False
                try:
                    async for chunk in alt_inst.stream(
                        prompt=prompt,
                        model=alt_model.name,
                        temperature=temperature,
                        max_tokens=max_tokens,
                        **alt_kwargs,
                    ):
                        if chunk.text:
                            alt_yielded = True
                        yield chunk
                    self.cooldown_manager.record_success(alt_model.provider)
                    return
                except Exception as fb_exc:
                    last_exc = fb_exc
                    self._mark_model_unhealthy_on_load_error(alt_model.provider, alt_model.name, fb_exc)
                    if alt_yielded:
                        raise
                    continue
            raise last_exc

    def route(
        self,
        prompt: str,
        task_id: Optional[str] = None,
        hints: Optional[Dict[str, Any]] = None,
        operating_mode: Optional[str] = None,
        offline_lock: Optional[str] = None,
        requested_provider: Optional[str] = None,
        requested_model: Optional[str] = None,
    ) -> RoutingDecision:
        """Calculate model routing decision."""
        mode, lock = self._get_active_modes(operating_mode, offline_lock)
        return self.router.route(
            prompt=prompt,
            task_id=task_id,
            hints=hints,
            operating_mode=mode,
            offline_lock=lock,
            requested_provider=requested_provider,
            requested_model=requested_model,
        )

    def preview(
        self,
        prompt: str,
        hints: Optional[Dict[str, Any]] = None,
        operating_mode: Optional[str] = None,
        offline_lock: Optional[str] = None,
        requested_provider: Optional[str] = None,
        requested_model: Optional[str] = None,
    ) -> RoutingDecision:
        """Preview routing decision without running inference."""
        mode, lock = self._get_active_modes(operating_mode, offline_lock)
        return self.router.preview(
            prompt=prompt,
            hints=hints,
            operating_mode=mode,
            offline_lock=lock,
            requested_provider=requested_provider,
            requested_model=requested_model,
        )

    def get_routing_history(self, limit: int = 50) -> List[Dict[str, Any]]:
        """Return recent routing traces."""
        return self.trace_repo.list_traces(limit=limit)

    async def health(self, model: str, provider: str = "ollama") -> ProviderHealth:
        """Check health of a provider / model (returns ProviderHealth for backward compatibility)."""
        mode, lock = self._get_active_modes()
        provider_instance = self.registry.get(provider)
        if provider_instance is None:
            return ProviderHealth(healthy=False, message=f"Provider '{provider}' not registered")
        self._validate_provider_access(provider, provider_instance, mode, lock, model_name=model)
        return await provider_instance.health(model)

    async def check_health(
        self,
        provider: str = "ollama",
        model: Optional[str] = None,
        force_refresh: bool = False,
        operating_mode: str = "local",
        offline_lock: str = "unlocked",
    ) -> HealthCheckRecord:
        """Perform a cached, bounded, privacy-gated health check using the HealthMonitor."""
        mode, lock = self._get_active_modes(operating_mode, offline_lock)
        provider_instance = self.registry.get(provider)
        if provider_instance is None:
            return HealthCheckRecord(
                provider=provider,
                status=HealthStatus.CONFIGURATION_ERROR,
                healthy=False,
                message=f"Provider '{provider}' not registered",
            )
        record = await self.health_monitor.check_provider_health(
            provider=provider_instance,
            model=model,
            force_refresh=force_refresh,
            operating_mode=mode.value,
            offline_lock=lock.value,
        )
        if record.healthy:
            self.cooldown_manager.clear(provider)
        return record

    async def check_all_health(
        self,
        force_refresh: bool = False,
        operating_mode: str = "local",
        offline_lock: str = "unlocked",
    ) -> Dict[str, HealthCheckRecord]:
        """Check health across all registered providers."""
        mode, lock = self._get_active_modes(operating_mode, offline_lock)
        results: Dict[str, HealthCheckRecord] = {}
        for provider_instance in self.registry.list_providers():
            record = await self.health_monitor.check_provider_health(
                provider=provider_instance,
                force_refresh=force_refresh,
                operating_mode=mode.value,
                offline_lock=lock.value,
            )
            results[provider_instance.name] = record
        return results

    async def list_models(self, provider: str = "ollama") -> List[str]:
        """Return model identifiers available from the provider."""
        mode, lock = self._get_active_modes()
        provider_instance = self.registry.get(provider)
        if provider_instance is None:
            return []
        self._validate_provider_access(provider, provider_instance, mode, lock)
        return await provider_instance.list_models()

    def discover_models(self, provider: str = "ollama") -> List[ModelEntry]:
        """Synchronous discovery stub registering baseline model entries."""
        mode, lock = self._get_active_modes()
        provider_instance = self.registry.get(provider)
        if provider_instance and not provider_instance.is_local and (mode == OperatingMode.LOCAL or lock == OfflineLock.LOCKED):
            return []
        entries: List[ModelEntry] = []
        if provider == "ollama":
            entry = ModelEntry(
                id="ollama:local",
                name="Ollama local models",
                provider="ollama",
                capabilities=[ModelCapability.TEXT_GENERATION, ModelCapability.STREAMING],
                is_local=True,
                health=ModelHealth.UNKNOWN,
            )
            entries.append(entry)
            self.register_model(entry)
        return entries

    async def discover_models_async(self, provider: str = "ollama") -> List[ModelEntry]:
        """Asynchronously query provider and register discovered models in the catalog."""
        mode, lock = self._get_active_modes()
        provider_instance = self.registry.get(provider)
        if provider_instance is None:
            return []
        self._validate_provider_access(provider, provider_instance, mode, lock)
        discovered = await provider_instance.discover_models()
        for entry in discovered:
            self.register_model(entry)
        return discovered
