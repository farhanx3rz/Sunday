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
from .providers.openai_compatible import BonsaiLocalProvider, DeepSeekProvider, GeminiProvider, GrokProvider, NvidiaProvider, OmniRouteProvider, OpenAICompatibleProvider, SenseNovaProvider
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


def generate_deterministic_embeddings(
    texts: List[str],
    dimension: int = 384,
) -> List[List[float]]:
    """Deterministic unit-normalized pseudo-embedding generator for hermetic testing.

    Ensures 100% reproducible vectors without live model daemons or network egress.
    Bit-exact identical strings produce bit-exact identical unit-normalized vectors.
    """
    if not texts:
        return []

    embeddings: List[List[float]] = []
    for text in texts:
        h = hashlib.sha256(text.encode("utf-8")).digest()
        vec = [(h[i % len(h)] - 128.0) / 128.0 for i in range(dimension)]
        norm = math.sqrt(sum(x * x for x in vec)) or 1.0
        embeddings.append([x / norm for x in vec])
    return embeddings


def generate_local_semantic_embeddings(
    texts: List[str],
    dimension: int = 384,
) -> List[List[float]]:
    """Fast CPU-only semantic feature-hashing embeddings (word + bigram + char-3gram).

    Always-on fallback when no neural embedding daemon (e.g. Ollama) is running so
    Central Memory retains meaningful semantic recall with zero external dependencies.
    """
    if not texts:
        return []

    embeddings: List[List[float]] = []
    for text in texts:
        vec = [0.0] * dimension
        clean = " ".join((text or "").lower().split())
        tokens = [t for t in clean.replace(".", " ").replace(",", " ").replace("?", " ").replace("!", " ").split() if t]
        features: List[tuple[str, float]] = []
        for tok in tokens:
            features.append((f"w:{tok}", 1.0))
        for i in range(len(tokens) - 1):
            features.append((f"b:{tokens[i]}_{tokens[i + 1]}", 0.85))
        padded = f" {clean} "
        if len(padded) >= 3:
            for i in range(len(padded) - 2):
                features.append((f"c:{padded[i:i + 3]}", 0.35))
        if not features:
            features.append(("empty", 1.0))
        for feat, weight in features:
            digest = hashlib.blake2b(feat.encode("utf-8"), digest_size=8).digest()
            idx = int.from_bytes(digest[:4], "little") % dimension
            sign = 1.0 if (digest[4] & 1) == 0 else -1.0
            vec[idx] += sign * weight
        norm = math.sqrt(sum(x * x for x in vec))
        if norm > 0.0:
            embeddings.append([x / norm for x in vec])
        else:
            embeddings.append(generate_deterministic_embeddings([text], dimension=dimension)[0])
    return embeddings


class ModelGateway:
    """Sunday's model inference gateway.

    Provider-independent. Cloud providers are optional. No API key required
    to launch Sunday. Sunday Core retains sole execution authority.
    """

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

    def sync_sensenova_models(self) -> List[ModelEntry]:
        """Synchronize local SenseNova catalog entries."""
        for existing in list(self.catalog.list_by_provider("sensenova")):
            self.catalog.remove(existing.id)

        entries = [
            ModelEntry(
                id=f"sensenova:{model_name}",
                name=model_name,
                provider="sensenova",
                capabilities=SenseNovaProvider.infer_capabilities(model_name),
                is_local=True,
                health=ModelHealth.HEALTHY,
                health_status=HealthStatus.AVAILABLE,
                context_window=8192,
                input_modalities=["text"],
                estimated_vram_mb=4200,
                metadata_source="configured",
                metadata=SenseNovaProvider.infer_metadata(model_name),
            )
            for model_name in SenseNovaProvider.DEFAULT_MODELS
        ]
        for entry in entries:
            self.register_model(entry)
        self.cooldown_manager.clear("grok")
        return entries

    def sync_nvidia_models(self, discovered_models: Optional[List[ModelEntry]] = None) -> List[ModelEntry]:
        """Synchronize NVIDIA NIM catalog entries with configured credentials."""
        for existing in list(self.catalog.list_by_provider("nvidia")):
            self.catalog.remove(existing.id)

        if discovered_models is None:
            entries = [
                ModelEntry(
                    id=f"nvidia:{model_name}",
                    name=model_name,
                    provider="nvidia",
                    capabilities=NvidiaProvider.infer_capabilities(model_name),
                    is_local=False,
                    health=ModelHealth.HEALTHY,
                    health_status=HealthStatus.AVAILABLE,
                    context_window=131072,
                    input_modalities=(
                        ["text", "image"]
                        if ModelCapability.VISION in NvidiaProvider.infer_capabilities(model_name)
                        else ["text"]
                    ),
                    metadata_source="provider",
                    metadata=NvidiaProvider.infer_metadata(model_name),
                )
                for model_name in NvidiaProvider.DEFAULT_MODELS
            ]
        else:
            entries = discovered_models

        for entry in entries:
            self.register_model(entry)
        self.cooldown_manager.clear("nvidia")
        return entries

    def sync_deepseek_models(self, selected_model: Optional[str] = None) -> List[ModelEntry]:
        """Synchronize DeepSeek catalog with ONLY the selected Flash/Pro model."""
        for existing in list(self.catalog.list_by_provider("deepseek")):
            self.catalog.remove(existing.id)

        chosen = DeepSeekProvider.normalize_selected_model(selected_model)
        self._provider_selected_models["deepseek"] = chosen
        entry = ModelEntry(
            id=f"deepseek:{chosen}",
            name=chosen,
            provider="deepseek",
            capabilities=DeepSeekProvider.infer_capabilities(chosen),
            is_local=False,
            health=ModelHealth.HEALTHY,
            health_status=HealthStatus.AVAILABLE,
            context_window=65536,
            input_modalities=["text"],
            metadata_source="provider",
            metadata=DeepSeekProvider.infer_metadata(chosen),
        )
        self.register_model(entry)
        self.cooldown_manager.clear("deepseek")
        return [entry]

    def sync_gemini_models(
        self,
        discovered_models: Optional[List[ModelEntry]] = None,
        selected_model: Optional[str] = None,
    ) -> List[ModelEntry]:
        """Synchronize Google Gemini catalog entries with configured credentials."""
        for existing in list(self.catalog.list_by_provider("gemini")):
            self.catalog.remove(existing.id)

        if selected_model:
            self._provider_selected_models["gemini"] = GeminiProvider.normalize_selected_model(selected_model)

        if discovered_models is None:
            model_names = list(GeminiProvider.DEFAULT_MODELS)
            chosen = self._provider_selected_models.get("gemini")
            if chosen and chosen not in model_names:
                model_names.insert(0, chosen)
            entries = [
                ModelEntry(
                    id=f"gemini:{model_name}",
                    name=model_name,
                    provider="gemini",
                    capabilities=GeminiProvider.infer_capabilities(model_name),
                    is_local=False,
                    health=ModelHealth.HEALTHY,
                    health_status=HealthStatus.AVAILABLE,
                    context_window=1048576,
                    input_modalities=["text", "image"],
                    metadata_source="provider",
                    metadata=GeminiProvider.infer_metadata(model_name),
                )
                for model_name in model_names
            ]
        else:
            entries = discovered_models

        for entry in entries:
            self.register_model(entry)
        self.cooldown_manager.clear("gemini")
        return entries

    def sync_all_configured_online_providers(self) -> None:
        """Ensure all configured online providers are synced into the catalog for stacking."""
        if self.credential_resolver.has_api_key("grok") and not self.catalog.list_by_provider("grok"):
            self.sync_grok_models()
        if self.credential_resolver.has_api_key("nvidia") and not self.catalog.list_by_provider("nvidia"):
            self.sync_nvidia_models()
        if self.credential_resolver.has_api_key("deepseek") and not self.catalog.list_by_provider("deepseek"):
            selected_ds = self._provider_selected_models.get("deepseek") or (
                self.preferences.preferred_model
                if self.preferences.preferred_provider == "deepseek"
                else None
            )
            self.sync_deepseek_models(selected_model=selected_ds)
        if self.credential_resolver.has_api_key("gemini") and not self.catalog.list_by_provider("gemini"):
            selected_gem = self._provider_selected_models.get("gemini") or (
                self.preferences.preferred_model
                if self.preferences.preferred_provider == "gemini"
                else None
            )
            self.sync_gemini_models(selected_model=selected_gem)

    def sync_grok_models(self, discovered_models: Optional[List[ModelEntry]] = None) -> List[ModelEntry]:
        """Synchronize xAI Grok catalog entries with configured credentials."""
        for existing in list(self.catalog.list_by_provider("grok")):
            self.catalog.remove(existing.id)

        if discovered_models is None:
            entries = [
                ModelEntry(
                    id=f"grok:{model_name}",
                    name=model_name,
                    provider="grok",
                    capabilities=GrokProvider.infer_capabilities(model_name),
                    is_local=False,
                    health=ModelHealth.HEALTHY,
                    health_status=HealthStatus.AVAILABLE,
                    context_window=131072,
                    input_modalities=(
                        ["text", "image"]
                        if ModelCapability.VISION in GrokProvider.infer_capabilities(model_name)
                        else ["text"]
                    ),
                    metadata_source="provider",
                    metadata=GrokProvider.infer_metadata(model_name),
                )
                for model_name in GrokProvider.DEFAULT_MODELS
            ]
        else:
            entries = discovered_models

        for entry in entries:
            self.register_model(entry)
        self.cooldown_manager.clear("grok")
        return entries

    def sync_nvidia_models(self, discovered_models: Optional[List[ModelEntry]] = None) -> List[ModelEntry]:
        """Synchronize NVIDIA NIM catalog entries with configured credentials."""
        for existing in list(self.catalog.list_by_provider("nvidia")):
            self.catalog.remove(existing.id)

        if discovered_models is None:
            entries = [
                ModelEntry(
                    id=f"nvidia:{model_name}",
                    name=model_name,
                    provider="nvidia",
                    capabilities=NvidiaProvider.infer_capabilities(model_name),
                    is_local=False,
                    health=ModelHealth.HEALTHY,
                    health_status=HealthStatus.AVAILABLE,
                    context_window=131072,
                    input_modalities=(
                        ["text", "image"]
                        if ModelCapability.VISION in NvidiaProvider.infer_capabilities(model_name)
                        else ["text"]
                    ),
                    metadata_source="provider",
                    metadata=NvidiaProvider.infer_metadata(model_name),
                )
                for model_name in NvidiaProvider.DEFAULT_MODELS
            ]
        else:
            entries = discovered_models

        for entry in entries:
            self.register_model(entry)
        self.cooldown_manager.clear("nvidia")
        return entries

    def clear_provider_models(self, provider_name: str) -> None:
        """Remove all catalog entries registered for the given provider."""
        target = provider_name.strip().lower()
        for existing in list(self.catalog.list_by_provider(target)):
            self.catalog.remove(existing.id)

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

    def _get_active_modes(
        self,
        operating_mode: Optional[Any] = None,
        offline_lock: Optional[Any] = None,
    ) -> tuple[OperatingMode, OfflineLock]:
        # Config reset/reload replaces the module-level settings instance. Read
        # it here rather than retaining a stale import so every gateway path
        # sees the current OFFLINE LOCK before an adapter can make egress.
        from sunday.core.config import settings as active_settings

        raw_mode = operating_mode if operating_mode is not None else active_settings.operating_mode
        if isinstance(raw_mode, OperatingMode):
            mode = raw_mode
        else:
            mode = OperatingMode(str(raw_mode).lower())

        if offline_lock is not None:
            raw_lock = offline_lock
        else:
            from sunday.core.network_policy import network_policy
            durable_state = network_policy.state_store.load()
            if durable_state.offline_lock == OfflineLock.LOCKED or active_settings.offline_lock == "locked":
                raw_lock = OfflineLock.LOCKED
            else:
                raw_lock = active_settings.offline_lock

        if isinstance(raw_lock, OfflineLock):
            lock = raw_lock
        else:
            lock = OfflineLock(str(raw_lock).lower())

        return mode, lock

    def _validate_provider_access(
        self,
        provider_name: str,
        provider_inst: ProviderAdapter,
        mode: OperatingMode,
        lock: OfflineLock,
        task_id: Optional[str] = None,
        model_name: str = "",
        prompt: str = "",
        hints: Optional[Dict[str, Any]] = None,
    ) -> None:
        """Enforce that direct gateway calls cannot bypass operating mode, OFFLINE LOCK, or privacy policy."""
        is_local = bool(getattr(provider_inst, "is_local", False) or is_local_provider(provider_name))

        # Centralized network policy validation on target endpoint
        base_url = getattr(provider_inst, "base_url", None)
        if base_url:
            from sunday.core.network_policy import network_policy
            try:
                network_policy.validate_outbound_call(
                    base_url,
                    operating_mode=mode,
                    offline_lock=lock,
                    component=provider_name,
                )
            except Exception as exc:
                err_msg = str(exc)
                self.trace_repo.record(
                    RoutingTraceRecord(
                        task_id=task_id,
                        selected_provider=provider_name,
                        selected_model=model_name,
                        operating_mode=mode.value,
                        task_category="explicit",
                        privacy_level="unknown",
                        reason=f"Blocked by NetworkPolicy: {err_msg}",
                        is_local=is_local,
                        outcome="blocked",
                        error=err_msg,
                    )
                )
                if lock == OfflineLock.LOCKED:
                    raise OfflineLockBlockedError(f"OFFLINE LOCK is active: cannot execute request with cloud provider '{provider_name}' ({err_msg})")
                raise PrivacyPolicyViolationError(f"LOCAL operating mode forbids cloud provider '{provider_name}' ({err_msg})")

        # 1. OFFLINE LOCK overrides all
        if lock == OfflineLock.LOCKED and not is_local:
            err_msg = f"OFFLINE LOCK is active: cannot execute request with cloud provider '{provider_name}'"
            self.trace_repo.record(
                RoutingTraceRecord(
                    task_id=task_id,
                    selected_provider=provider_name,
                    selected_model=model_name,
                    operating_mode=mode.value,
                    task_category="explicit",
                    privacy_level="unknown",
                    reason="Blocked by OFFLINE LOCK",
                    is_local=False,
                    outcome="blocked",
                    error=err_msg,
                )
            )
            raise OfflineLockBlockedError(err_msg)

        # 2. LOCAL mode check
        if mode == OperatingMode.LOCAL and not is_local:
            err_msg = f"LOCAL operating mode forbids cloud provider '{provider_name}'"
            self.trace_repo.record(
                RoutingTraceRecord(
                    task_id=task_id,
                    selected_provider=provider_name,
                    selected_model=model_name,
                    operating_mode=mode.value,
                    task_category="explicit",
                    privacy_level="unknown",
                    reason="Blocked by LOCAL mode",
                    is_local=False,
                    outcome="blocked",
                    error=err_msg,
                )
            )
            raise PrivacyPolicyViolationError(err_msg)

        # 3. Data sensitivity / privacy classification enforcement on explicit cloud provider calls
        if not is_local and (prompt or hints):
            req = TaskClassifier.classify(prompt or "", hints)
            if (
                req.privacy_level in {PrivacyLevel.PRIVATE, PrivacyLevel.SENSITIVE}
                and not self.router.preferences.allow_cloud_for_sensitive
            ):
                err_msg = (
                    f"Privacy policy forbids cloud provider '{provider_name}' for {req.privacy_level.value} data"
                )
                self.trace_repo.record(
                    RoutingTraceRecord(
                        task_id=task_id,
                        selected_provider=provider_name,
                        selected_model=model_name,
                        operating_mode=mode.value,
                        task_category=req.category.value,
                        privacy_level=req.privacy_level.value,
                        reason=f"Blocked by PrivacyPolicy ({req.privacy_level.value})",
                        is_local=False,
                        outcome="blocked",
                        error=err_msg,
                    )
                )
                raise PrivacyPolicyViolationError(err_msg)

    async def _resolve_target_model_for_provider(
        self,
        target_provider: str,
        provider_inst: ProviderAdapter,
        model: Optional[str],
        prompt: str,
        task_id: Optional[str],
        hints: Optional[Dict[str, Any]],
        mode: OperatingMode,
        lock: OfflineLock,
    ) -> tuple[str, Optional[RoutingDecision]]:
        """Resolve an omitted/default model name to a discovered catalog model when available."""
        if model and model.lower() not in {"default", "auto"}:
            return model, None

        candidates = [
            m
            for m in self.catalog.list_by_provider(target_provider)
            if m.name not in {"default", "Ollama local models"}
            and m.supports(ModelCapability.TEXT_GENERATION)
        ]
        if (
            not candidates
            and target_provider.lower() == "ollama"
            and type(provider_inst) is OllamaProvider
            and not self._is_hermetic_or_test_mode()
        ):
            try:
                await self.discover_models_async("ollama")
            except Exception:
                pass
            candidates = [
                m
                for m in self.catalog.list_by_provider(target_provider)
                if m.name not in {"default", "Ollama local models"}
                and m.supports(ModelCapability.TEXT_GENERATION)
            ]

        if candidates:
            decision = self.router.route(
                prompt=prompt,
                task_id=task_id,
                hints=hints,
                operating_mode=mode,
                offline_lock=lock,
                requested_provider=target_provider,
            )
            return decision.selected_model, decision

        return model or "default", None

    @staticmethod
    def _sanitize_provider_kwargs(target_provider: str, raw_kwargs: Dict[str, Any]) -> Dict[str, Any]:
        """Strip provider-specific parameters incompatible with target endpoints."""
        sanitized = dict(raw_kwargs)
        sanitized.pop("prefer_local", None)
        p_low = target_provider.lower()
        fmt = sanitized.get("format")
        if p_low == "bonsai_local" and sanitized.get("think") is False:
            sanitized.setdefault("enable_thinking", False)
        if p_low != "ollama":
            for ollama_key in ("keep_alive", "think", "num_ctx", "num_predict", "repeat_penalty", "format"):
                sanitized.pop(ollama_key, None)
            if fmt == "json" and p_low in {"deepseek", "grok", "openai", "openai_compatible", "bonsai_local"}:
                sanitized.setdefault("response_format", {"type": "json_object"})
        if p_low not in {"sensenova", "bonsai_local"}:
            sanitized.pop("enable_thinking", None)
        return sanitized

    def _classify_effective_hints(
        self,
        prompt: str,
        hints: Optional[Dict[str, Any]],
    ) -> tuple[TaskRequirement, Dict[str, Any], bool]:
        """Classify request sensitivity once and propagate privacy_level consistently."""
        req = TaskClassifier.classify(prompt or "", hints)
        effective_hints = dict(hints) if hints else {}
        privacy_pinned = (
            req.privacy_level in {PrivacyLevel.PRIVATE, PrivacyLevel.SENSITIVE}
            and not bool(self.router.preferences.allow_cloud_for_sensitive)
        )
        if privacy_pinned:
            effective_hints["privacy_level"] = req.privacy_level.value
        return req, effective_hints, privacy_pinned

    @staticmethod
    def _is_rate_limit_or_quota_error(exc: Exception) -> bool:
        if isinstance(exc, RateLimitError):
            return True
        msg = str(exc).lower()
        return any(
            tok in msg
            for tok in (
                "429",
                "rate limit",
                "ratelimit",
                "quota",
                "insufficient_quota",
                "resource_exhausted",
                "overloaded",
                "too many requests",
                "insufficient balance",
                "credit",
            )
        )

    def _mark_model_unhealthy_on_load_error(self, provider: str, model: str, exc: Exception) -> None:
        """Mark a catalog entry unhealthy or provider degraded/cooldown on load, rate-limit, or quota errors."""
        self.cooldown_manager.record_failure(provider, model, exc)
        if self._is_rate_limit_or_quota_error(exc) or isinstance(exc, (TimeoutError, ProviderUnavailableError)):
            from datetime import datetime, timezone

            self.health_monitor._cache[provider] = HealthCheckRecord(
                provider=provider,
                status=HealthStatus.DEGRADED,
                healthy=True,
                message=redact_secrets(str(exc))[:200],
                checked_at=datetime.now(timezone.utc),
            )
        err_lower = str(exc).lower()
        if not any(tok in err_lower for tok in ("unknown model architecture", "not found", "unsupported")):
            return
        for cid in (f"{provider}:{model}", model):
            entry = self.catalog.get(cid)
            if entry is not None:
                entry.health = ModelHealth.UNHEALTHY
                entry.health_status = HealthStatus.UNAVAILABLE
        for entry in self.catalog.list_by_provider(provider):
            if entry.name == model or entry.id == f"{provider}:{model}":
                entry.health = ModelHealth.UNHEALTHY
                entry.health_status = HealthStatus.UNAVAILABLE

    def _evaluate_escalation_triggers(
        self,
        result: GenerationResult,
        hints: Optional[Dict[str, Any]] = None,
        require_json: bool = False,
    ) -> Optional[tuple[str, str]]:
        """Evaluate objective escalation triggers (never empty chain-of-thought tags)."""
        hints = hints or {}
        text = result.text or ""
        stripped = text.strip()

        if not stripped:
            return ("empty_response", "Model returned empty output")

        if "[ESCALATE_SPECIALIST]" in text or "@sensenova_escalate" in text.lower():
            return ("specialist_requested", "Model explicitly requested specialist assistance")

        if require_json or hints.get("require_json"):
            candidate = stripped
            if candidate.startswith("```"):
                lines = candidate.splitlines()
                if lines and lines[0].startswith("```"):
                    lines = lines[1:]
                if lines and lines[-1].strip() == "```":
                    lines = lines[:-1]
                candidate = "\n".join(lines).strip()
            try:
                json.loads(candidate)
            except Exception as exc:
                return ("invalid_structured_response", f"Structured JSON validation failed: {exc}")

        required_constraints = hints.get("required_constraints")
        if required_constraints:
            if isinstance(required_constraints, str):
                required_constraints = [required_constraints]
            lower_text = text.lower()
            for constraint in required_constraints:
                c_str = str(constraint)
                matched = False
                if c_str.startswith("regex:"):
                    try:
                        matched = bool(re.search(c_str[6:], text, re.IGNORECASE))
                    except re.error:
                        matched = False
                else:
                    matched = c_str.lower() in lower_text
                    if not matched and any(ch in c_str for ch in r"\^$*+?[]{}|()"):
                        try:
                            matched = bool(re.search(c_str, text, re.IGNORECASE))
                        except re.error:
                            matched = False
                if not matched:
                    return ("unsatisfied_constraint", f"Required constraint unsatisfied: {c_str}")

        validator = hints.get("validator")
        if callable(validator):
            try:
                verdict = validator(text)
            except Exception as exc:
                return ("validation_error", f"Independent validation raised error: {exc}")
            if isinstance(verdict, tuple):
                ok = bool(verdict[0])
                reason = str(verdict[1]) if len(verdict) > 1 and verdict[1] else "Independent validation failed"
                if not ok:
                    return ("validation_error", reason)
            elif not bool(verdict):
                return ("validation_error", "Independent validation failed")

        return None

    def _build_escalation_prompt(
        self,
        prompt: str,
        trigger: str,
        failure_reason: str,
        hints: Optional[Dict[str, Any]] = None,
        failed_output: Optional[str] = None,
    ) -> str:
        """Build a state-preserving prompt when escalating between models."""
        hints = hints or {}
        raw_state = hints.get("escalation_state")
        if isinstance(raw_state, EscalationStateEnvelope):
            env = EscalationStateEnvelope(
                task_id=raw_state.task_id,
                original_prompt=raw_state.original_prompt or prompt,
                constraints=list(raw_state.constraints),
                completed_steps=list(raw_state.completed_steps),
                failed_step=dict(raw_state.failed_step) if raw_state.failed_step else None,
                remaining_steps=list(raw_state.remaining_steps),
                failure_reason=raw_state.failure_reason or failure_reason,
                escalation_trigger=raw_state.escalation_trigger or trigger,
            )
            if failed_output:
                if env.failed_step is None:
                    env.failed_step = {"attempted_output": failed_output[:1500], "failure_reason": failure_reason}
                elif "attempted_output" not in env.failed_step:
                    env.failed_step["attempted_output"] = failed_output[:1500]
            return env.build_recovery_prompt()

        if isinstance(raw_state, dict):
            valid_fields = {
                "task_id",
                "original_prompt",
                "constraints",
                "completed_steps",
                "failed_step",
                "remaining_steps",
                "failure_reason",
                "escalation_trigger",
            }
            filtered = {k: v for k, v in raw_state.items() if k in valid_fields}
            filtered.setdefault("original_prompt", prompt)
            filtered.setdefault("failure_reason", failure_reason)
            filtered.setdefault("escalation_trigger", trigger)
            env = EscalationStateEnvelope(**filtered)
            if failed_output and env.failed_step is None:
                env.failed_step = {"attempted_output": failed_output[:1500], "failure_reason": failure_reason}
            return env.build_recovery_prompt()

        if (
            trigger in {"invalid_structured_response", "unsatisfied_constraint", "validation_error", "specialist_requested"}
            and failed_output
        ):
            env = EscalationStateEnvelope(
                original_prompt=prompt,
                constraints=[str(c) for c in (hints.get("required_constraints") or [])],
                failed_step={"attempted_output": failed_output[:1500], "failure_reason": failure_reason},
                failure_reason=failure_reason,
                escalation_trigger=trigger,
            )
            return env.build_recovery_prompt()

        return prompt

    def _select_escalation_target(
        self,
        failed_provider: str,
        failed_model: str,
        prompt: str,
        hints: Optional[Dict[str, Any]],
        mode: OperatingMode,
        lock: OfflineLock,
        fallback_providers: Optional[List[str]] = None,
    ) -> Optional[tuple[str, str, ProviderAdapter]]:
        """Select a policy-compliant specialist or recovery target for objective escalation."""
        req = TaskClassifier.classify(prompt, hints)
        privacy_pinned = (
            req.privacy_level in {PrivacyLevel.PRIVATE, PrivacyLevel.SENSITIVE}
            and not self.router.preferences.allow_cloud_for_sensitive
        )
        failed_prov_lower = failed_provider.lower()
        failed_prov_inst = self.registry.get(failed_provider)
        failed_is_local = bool(failed_prov_inst and failed_prov_inst.is_local)

        def _allowed(cand_prov: str, cand_model: str, cand_inst: ProviderAdapter) -> bool:
            if privacy_pinned and not (cand_inst.is_local or is_local_provider(cand_prov)):
                return False
            try:
                self._validate_provider_access(
                    cand_prov,
                    cand_inst,
                    mode,
                    lock,
                    model_name=cand_model,
                    prompt=prompt,
                    hints=hints,
                )
                return True
            except (OfflineLockBlockedError, PrivacyPolicyViolationError):
                return False

        if self.catalog.list():
            filtered, _ = self.router.filter_candidates(
                req=req,
                operating_mode=mode,
                offline_lock=lock,
            )
            alternatives = [m for m in filtered if m.provider.lower() != failed_prov_lower]

            if privacy_pinned or (
                failed_is_local and mode != OperatingMode.ONLINE and not self.router.preferences.allow_cloud_fallback
            ):
                alternatives = [m for m in alternatives if m.is_local]

            if failed_prov_lower == "ollama":
                sn_candidates = [m for m in alternatives if m.provider.lower() == "sensenova"]
                if sn_candidates:
                    sn_inst = self.registry.get("sensenova")
                    if sn_inst is not None and _allowed(sn_candidates[0].provider, sn_candidates[0].name, sn_inst):
                        return (sn_candidates[0].provider, sn_candidates[0].name, sn_inst)

            if failed_prov_lower == "sensenova":
                ol_candidates = [m for m in alternatives if m.provider.lower() == "ollama"]
                if ol_candidates:
                    preferred_ol = next(
                        (m for m in ol_candidates if "qwen" in m.name.lower()),
                        next((m for m in ol_candidates if m.name != "default"), ol_candidates[0]),
                    )
                    ol_inst = self.registry.get("ollama")
                    if ol_inst is not None and _allowed(preferred_ol.provider, preferred_ol.name, ol_inst):
                        return (preferred_ol.provider, preferred_ol.name, ol_inst)

            if alternatives:
                ranked = self.router.rank_candidates(alternatives, req, mode)
                for best, _, _ in ranked:
                    inst = self.registry.get(best.provider)
                    if inst is not None and _allowed(best.provider, best.name, inst):
                        return (best.provider, best.name, inst)

        if fallback_providers:
            for fb_provider in fallback_providers:
                if fb_provider.lower() == failed_prov_lower:
                    continue
                fb_inst = self.registry.get(fb_provider)
                if not fb_inst:
                    continue
                if _allowed(fb_provider, failed_model, fb_inst):
                    return (fb_provider, failed_model, fb_inst)

        return None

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

    def _is_hermetic_or_test_mode(self) -> bool:
        """Detect if the system is running in hermetic test mode."""
        if os.environ.get("SUNDAY_FORCE_LIVE_EMBEDDINGS") == "1":
            return False
        from sunday.core.config import settings
        return bool(
            os.environ.get("PYTEST_CURRENT_TEST")
            or os.environ.get("SUNDAY_TEST_HERMETIC") == "1"
            or getattr(settings, "environment", "") == "test"
        )

    async def embed(
        self,
        texts: List[str],
        provider: str = "ollama",
        model: Optional[str] = None,
        operating_mode: Optional[str] = None,
        offline_lock: Optional[str] = None,
        dimension: int = 384,
    ) -> List[List[float]]:
        """Policy-guarded embedding generation respecting OperatingMode and OFFLINE LOCK."""
        if not texts:
            return []

        mode, lock = self._get_active_modes(operating_mode, offline_lock)
        provider_instance = self.registry.get(provider)
        if provider_instance is None:
            raise ProviderError(f"Provider '{provider}' not registered", provider)

        # STRICT Invariant: OFFLINE LOCK and LOCAL mode validation BEFORE any network egress
        self._validate_provider_access(provider, provider_instance, mode, lock)

        # Verify provider capability
        if not provider_instance.supports_capability(ModelCapability.EMBEDDING):
            raise CapabilityNotSupportedError(
                f"Provider '{provider}' does not support embeddings", provider
            )

        # In hermetic test mode, return deterministic embeddings immediately without network delays
        if self._is_hermetic_or_test_mode():
            return generate_deterministic_embeddings(texts, dimension=dimension)

        # 0. Ollama local embedding fast-path with 60s circuit breaker + always-on CPU semantic fallback
        if provider_instance.is_local and provider == "ollama":
            import time as _time

            now_mono = _time.monotonic()
            if now_mono < getattr(self, "_ollama_embed_unavailable_until", 0.0):
                return generate_local_semantic_embeddings(texts, dimension=dimension)
            if hasattr(provider_instance, "embed") and callable(getattr(provider_instance, "embed")):
                try:
                    embeddings = await provider_instance.embed(texts, model=model)
                    if embeddings:
                        self._ollama_embed_unavailable_until = 0.0
                        return embeddings
                except Exception:
                    base_url = getattr(provider_instance, "base_url", "http://127.0.0.1:11434")
                    if getattr(self, "_ollama_embed_unavailable_until", 0.0) <= now_mono:
                        import logging as _logging

                        _logging.getLogger("sunday.intelligence.gateway").info(
                            "Ollama embed unavailable at %s; using local CPU semantic embeddings for 60s.",
                            base_url,
                        )
                    self._ollama_embed_unavailable_until = now_mono + 60.0
                    return generate_local_semantic_embeddings(texts, dimension=dimension)

        # 1. If non-Ollama provider implements embed(), enforce access policy first
        if hasattr(provider_instance, "embed") and callable(getattr(provider_instance, "embed")):
            mode, lock = self._get_active_modes()
            self._validate_provider_access(provider, provider_instance, mode, lock, model_name=model or "")
            return await provider_instance.embed(texts, model=model)

        # 2. If provider is Ollama without an embed() method on the class, attempt live call with 60s circuit breaker
        if provider_instance.is_local and provider == "ollama":
            import httpx
            import time as _time

            now_mono = _time.monotonic()
            if now_mono < getattr(self, "_ollama_embed_unavailable_until", 0.0):
                return generate_local_semantic_embeddings(texts, dimension=dimension)

            target_model = model or "nomic-embed-text"
            base_url = getattr(provider_instance, "base_url", "http://127.0.0.1:11434")
            timeout = min(float(getattr(provider_instance, "timeout", 2.0)), 2.0)
            try:
                async with httpx.AsyncClient(timeout=timeout) as client:
                    payload = {"model": target_model, "input": texts}
                    resp = await client.post(f"{base_url}/api/embed", json=payload)
                    if resp.status_code == 200:
                        data = resp.json()
                        embeddings = data.get("embeddings", [])
                        if embeddings:
                            self._ollama_embed_unavailable_until = 0.0
                            return embeddings
                    elif resp.status_code == 404:
                        embeddings = []
                        for t in texts:
                            legacy_resp = await client.post(
                                f"{base_url}/api/embeddings",
                                json={"model": target_model, "prompt": t},
                            )
                            if legacy_resp.status_code == 200:
                                embeddings.append(legacy_resp.json().get("embedding", []))
                            else:
                                break
                        if len(embeddings) == len(texts):
                            self._ollama_embed_unavailable_until = 0.0
                            return embeddings
            except Exception:
                pass

            # Trip circuit breaker for 60s so memory search doesn't spam dead sockets, and use CPU semantic embeddings
            if getattr(self, "_ollama_embed_unavailable_until", 0.0) <= now_mono:
                import logging as _logging

                _logging.getLogger("sunday.intelligence.gateway").info(
                    "Ollama embed unavailable at %s; using local CPU semantic embeddings for 60s.",
                    base_url,
                )
            self._ollama_embed_unavailable_until = now_mono + 60.0
            return generate_local_semantic_embeddings(texts, dimension=dimension)

        # Default fallback for hermetic test mode
        if self._is_hermetic_or_test_mode():
            return generate_deterministic_embeddings(texts, dimension=dimension)

        raise CapabilityNotSupportedError(
            f"Provider '{provider}' does not implement embed()", provider
        )

    async def rerank(
        self,
        query: str,
        documents: List[str],
        provider: str = "ollama",
        model: Optional[str] = None,
        operating_mode: Optional[str] = None,
        offline_lock: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Policy-guarded reranking generation."""
        mode, lock = self._get_active_modes(operating_mode, offline_lock)
        provider_instance = self.registry.get(provider)
        if provider_instance is None:
            raise ProviderError(f"Provider '{provider}' not registered", provider)
        self._validate_provider_access(provider, provider_instance, mode, lock)
        return [{"index": i, "score": 1.0 - (i * 0.1), "text": doc} for i, doc in enumerate(documents)]
