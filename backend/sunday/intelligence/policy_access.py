"""Operating mode, provider access, and error classification mixin for ModelGateway."""

import time
from typing import Any, Dict, Optional

from sunday.core.audit import redact_secrets
from .health import HealthCheckRecord
from .model_catalog import HealthStatus, ModelCapability, ModelHealth
from .modes import OfflineLock, OperatingMode, is_local_provider
from .providers.base import (
    AuthenticationError,
    ProviderAdapter,
    ProviderUnavailableError,
    RateLimitError,
)
from .providers.ollama import OllamaProvider
from .router import OfflineLockBlockedError, PrivacyPolicyViolationError, RoutingDecision
from .task_classifier import PrivacyLevel, TaskClassifier, TaskRequirement
from .traces import RoutingTraceRecord
import logging
logger = logging.getLogger(__name__)


class ModelGatewayPolicyMixin:
    """Mode enforcement, provider access validation, and failure classification."""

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
            cls_text = self._resolve_classification_text(prompt, hints)
            req = TaskClassifier.classify(cls_text, hints)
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
            except Exception as exc:
                logger.debug("Ignored error in _resolve_target_model_for_provider: %s", exc)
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
            if fmt == "json" and p_low in {"deepseek", "grok", "openai", "openai_compatible", "bonsai_local", "my_gpu"}:
                sanitized.setdefault("response_format", {"type": "json_object"})
        if p_low not in {"sensenova", "bonsai_local"}:
            sanitized.pop("enable_thinking", None)
        return sanitized

    @staticmethod
    def _resolve_classification_text(prompt: str, hints: Optional[Dict[str, Any]]) -> str:
        """Prefer explicit caller-provided classification_text over assembled prompt boilerplate."""
        if isinstance(hints, dict):
            ct = hints.get("classification_text")
            if isinstance(ct, str) and ct.strip():
                return ct
        return prompt or ""

    def _classify_effective_hints(
        self,
        prompt: str,
        hints: Optional[Dict[str, Any]],
    ) -> tuple[TaskRequirement, Dict[str, Any], bool]:
        """Classify request sensitivity once and propagate privacy_level consistently."""
        cls_text = self._resolve_classification_text(prompt, hints)
        req = TaskClassifier.classify(cls_text, hints)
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
