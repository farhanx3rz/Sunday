"""Health monitor for model providers and models."""

import asyncio
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from sunday.core.audit import redact_secrets
from .model_catalog import HealthStatus, ModelCatalog, ModelHealth
from .providers.base import (
    AuthenticationError,
    ProviderAdapter,
    ProviderError,
    ProviderHealth,
    ProviderUnavailableError,
    RateLimitError,
    TimeoutError,
)

logger = logging.getLogger("sunday.health")


@dataclass
class HealthCheckRecord:
    """Historical and state tracking record for a provider health check."""

    provider: str
    status: HealthStatus = HealthStatus.UNKNOWN
    healthy: bool = False
    message: str = ""
    latency_ms: Optional[float] = None
    checked_at: Optional[datetime] = None
    last_success_at: Optional[datetime] = None
    last_failure_at: Optional[datetime] = None
    failure_reason: Optional[str] = None
    details: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "provider": self.provider,
            "status": self.status.value,
            "healthy": self.healthy,
            "message": redact_secrets(self.message),
            "latency_ms": round(self.latency_ms, 2) if self.latency_ms is not None else None,
            "checked_at": self.checked_at.isoformat() if self.checked_at else None,
            "last_success_at": self.last_success_at.isoformat() if self.last_success_at else None,
            "last_failure_at": self.last_failure_at.isoformat() if self.last_failure_at else None,
            "failure_reason": redact_secrets(self.failure_reason) if self.failure_reason else None,
            "details": self.details,
        }


class HealthMonitor:
    """Monitors provider and model availability with caching, deduplication, and privacy gates."""

    def __init__(
        self,
        cache_ttl_seconds: float = 60.0,
        check_timeout: float = 5.0,
    ) -> None:
        self.cache_ttl_seconds = cache_ttl_seconds
        self.check_timeout = check_timeout
        self._cache: Dict[str, HealthCheckRecord] = {}
        self._in_flight: Dict[str, asyncio.Future] = {}
        self._lock = asyncio.Lock()

    def get_cached(self, provider_name: str) -> Optional[HealthCheckRecord]:
        """Return cached health check record if still within TTL."""
        if self.cache_ttl_seconds <= 0:
            return None
        record = self._cache.get(provider_name.lower())
        if record and record.checked_at:
            age = (datetime.now(timezone.utc) - record.checked_at).total_seconds()
            if age < self.cache_ttl_seconds:
                return record
        return None

    def get_record(self, provider_name: str) -> Optional[HealthCheckRecord]:
        """Return the most recent record regardless of TTL."""
        return self._cache.get(provider_name.lower())

    async def check_provider_health(
        self,
        provider: ProviderAdapter,
        model: Optional[str] = None,
        force_refresh: bool = False,
        operating_mode: str = "local",
        offline_lock: str = "unlocked",
    ) -> HealthCheckRecord:
        """Check provider health safely.

        Guarantees:
        - Bounded execution with strict timeout.
        - Result cached for cache_ttl_seconds.
        - Deduplicates concurrent checks for the same provider.
        - Privacy enforcement: skips cloud calls if in LOCAL mode or OFFLINE LOCK is engaged.
        - Never logs or exposes credentials.
        """
        p_name = provider.name.lower()

        # 1. Check privacy & offline lock enforcement (durable state supersedes caller unlocked)
        from sunday.core.network_policy import network_policy
        from .modes import OfflineLock

        durable_locked = network_policy.state_store.load().offline_lock == OfflineLock.LOCKED
        is_cloud = not provider.is_local
        if is_cloud and (operating_mode.lower() == "local" or offline_lock.lower() == "locked" or durable_locked):
            # Local-only policy blocks outbound cloud health check
            record = HealthCheckRecord(
                provider=provider.name,
                status=HealthStatus.LOCAL_POLICY_BLOCKED,
                healthy=False,
                message="Cloud provider check blocked by LOCAL operating mode or OFFLINE LOCK",
                checked_at=datetime.now(timezone.utc),
                failure_reason="Operating policy blocked network check",
            )
            self._cache[p_name] = record
            return record

        # 2. Check cache unless force_refresh is requested
        if not force_refresh:
            cached = self.get_cached(p_name)
            if cached is not None and cached.status != HealthStatus.LOCAL_POLICY_BLOCKED:
                return cached

        # 3. Deduplicate concurrent checks for the same provider
        async with self._lock:
            # Re-check cache after acquiring lock
            if not force_refresh:
                cached = self.get_cached(p_name)
                if cached is not None and cached.status != HealthStatus.LOCAL_POLICY_BLOCKED:
                    return cached

            if p_name in self._in_flight:
                future = self._in_flight[p_name]
                # Await in-flight check outside lock
            else:
                loop = asyncio.get_running_loop()
                future = loop.create_future()
                self._in_flight[p_name] = future
                # Spawn task to perform the check
                asyncio.create_task(self._perform_check(provider, model, future))

        return await future

    async def _perform_check(
        self,
        provider: ProviderAdapter,
        model: Optional[str],
        future: asyncio.Future,
    ) -> None:
        """Internal worker executing the lightweight health check."""
        p_name = provider.name.lower()
        now = datetime.now(timezone.utc)
        prev_record = self._cache.get(p_name)
        start_time = time.perf_counter()
        record: Optional[HealthCheckRecord] = None

        try:
            # Run provider.health with strict timeout
            health_res: ProviderHealth = await asyncio.wait_for(
                provider.health(model=model),
                timeout=self.check_timeout,
            )
            elapsed_ms = (time.perf_counter() - start_time) * 1000.0

            # Determine HealthStatus from ProviderHealth
            status = health_res.status
            if status == HealthStatus.UNKNOWN:
                status = HealthStatus.AVAILABLE if health_res.healthy else HealthStatus.UNAVAILABLE

            record = HealthCheckRecord(
                provider=provider.name,
                status=status,
                healthy=health_res.healthy,
                message=redact_secrets(health_res.message),
                latency_ms=elapsed_ms,
                checked_at=now,
                last_success_at=now if health_res.healthy else (prev_record.last_success_at if prev_record else None),
                last_failure_at=now if not health_res.healthy else (prev_record.last_failure_at if prev_record else None),
                failure_reason=redact_secrets(health_res.message) if not health_res.healthy else None,
                details=health_res.details,
            )

        except asyncio.TimeoutError:
            elapsed_ms = (time.perf_counter() - start_time) * 1000.0
            record = HealthCheckRecord(
                provider=provider.name,
                status=HealthStatus.UNAVAILABLE,
                healthy=False,
                message=f"Health check timed out after {self.check_timeout:.1f}s",
                latency_ms=elapsed_ms,
                checked_at=now,
                last_success_at=prev_record.last_success_at if prev_record else None,
                last_failure_at=now,
                failure_reason=f"Timeout after {self.check_timeout:.1f}s",
            )

        except AuthenticationError as exc:
            elapsed_ms = (time.perf_counter() - start_time) * 1000.0
            record = HealthCheckRecord(
                provider=provider.name,
                status=HealthStatus.AUTHENTICATION_FAILURE,
                healthy=False,
                message=redact_secrets(str(exc)),
                latency_ms=elapsed_ms,
                checked_at=now,
                last_success_at=prev_record.last_success_at if prev_record else None,
                last_failure_at=now,
                failure_reason=redact_secrets(str(exc)),
            )

        except RateLimitError as exc:
            elapsed_ms = (time.perf_counter() - start_time) * 1000.0
            record = HealthCheckRecord(
                provider=provider.name,
                status=HealthStatus.RATE_LIMITED,
                healthy=False,
                message=redact_secrets(str(exc)),
                latency_ms=elapsed_ms,
                checked_at=now,
                last_success_at=prev_record.last_success_at if prev_record else None,
                last_failure_at=now,
                failure_reason=redact_secrets(str(exc)),
                details={"retry_after": getattr(exc, "retry_after", None)},
            )

        except ProviderUnavailableError as exc:
            elapsed_ms = (time.perf_counter() - start_time) * 1000.0
            record = HealthCheckRecord(
                provider=provider.name,
                status=HealthStatus.UNAVAILABLE,
                healthy=False,
                message=redact_secrets(str(exc)),
                latency_ms=elapsed_ms,
                checked_at=now,
                last_success_at=prev_record.last_success_at if prev_record else None,
                last_failure_at=now,
                failure_reason=redact_secrets(str(exc)),
            )

        except Exception as exc:
            elapsed_ms = (time.perf_counter() - start_time) * 1000.0
            msg = redact_secrets(str(exc))
            record = HealthCheckRecord(
                provider=provider.name,
                status=HealthStatus.UNAVAILABLE,
                healthy=False,
                message=f"Health check failed: {msg}",
                latency_ms=elapsed_ms,
                checked_at=now,
                last_success_at=prev_record.last_success_at if prev_record else None,
                last_failure_at=now,
                failure_reason=msg,
            )

        except asyncio.CancelledError:
            async with self._lock:
                self._in_flight.pop(p_name, None)
            if not future.done():
                future.cancel()
            raise

        finally:
            async with self._lock:
                self._in_flight.pop(p_name, None)
            if record is not None:
                self._cache[p_name] = record
                if not future.done():
                    future.set_result(record)
            elif not future.done():
                future.set_result(
                    HealthCheckRecord(
                        provider=provider.name,
                        status=HealthStatus.UNAVAILABLE,
                        healthy=False,
                        message="Health check aborted",
                        latency_ms=(time.perf_counter() - start_time) * 1000.0,
                        checked_at=now,
                        last_success_at=prev_record.last_success_at if prev_record else None,
                        last_failure_at=now,
                        failure_reason="Health check aborted",
                    )
                )

    def clear(self) -> None:
        """Clear cached records."""
        self._cache.clear()
