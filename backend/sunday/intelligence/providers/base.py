"""Provider base class, adapter contract, and error hierarchy."""

from abc import ABC, abstractmethod
from datetime import datetime, timezone
from typing import Any, AsyncIterator, Dict, List, Optional, Set

from ..model_catalog import HealthStatus, ModelCapability, ModelEntry
from ..types import GenerationResult, StreamChunk


class ProviderError(Exception):
    """Raised when a provider operation fails."""

    def __init__(self, message: str, provider: str, retryable: bool = False) -> None:
        super().__init__(message)
        self.provider = provider
        self.retryable = retryable


class AuthenticationError(ProviderError):
    """Raised when provider authentication fails (invalid or missing API key)."""

    def __init__(self, message: str, provider: str) -> None:
        super().__init__(message=message, provider=provider, retryable=False)


class RateLimitError(ProviderError):
    """Raised when provider rate limits requests (HTTP 429)."""

    def __init__(self, message: str, provider: str, retry_after: Optional[int] = None) -> None:
        super().__init__(message=message, provider=provider, retryable=True)
        self.retry_after = retry_after


class TimeoutError(ProviderError):
    """Raised when a provider request times out."""

    def __init__(self, message: str, provider: str) -> None:
        super().__init__(message=message, provider=provider, retryable=True)


class ProviderUnavailableError(ProviderError):
    """Raised when a provider cannot be reached (connection refused / service down)."""

    def __init__(self, message: str, provider: str) -> None:
        super().__init__(message=message, provider=provider, retryable=True)


class CapabilityNotSupportedError(ProviderError):
    """Raised when an operation requested is not supported by the provider."""

    def __init__(self, message: str, provider: str) -> None:
        super().__init__(message=message, provider=provider, retryable=False)


class InsufficientCreditsError(ProviderError):
    """Raised when provider rejects request due to insufficient credits/quota (HTTP 402)."""

    def __init__(self, message: str, provider: str) -> None:
        super().__init__(message=message, provider=provider, retryable=False)


class MalformedResponseError(ProviderError):
    """Raised when provider returns malformed JSON or an unexpected payload schema."""

    def __init__(self, message: str, provider: str) -> None:
        super().__init__(message=message, provider=provider, retryable=False)


class ProviderHealth:
    """Health status of a provider adapter."""

    def __init__(
        self,
        healthy: bool,
        message: str = "",
        details: Optional[Dict[str, Any]] = None,
        status: HealthStatus = HealthStatus.UNKNOWN,
        latency_ms: Optional[float] = None,
        timestamp: Optional[datetime] = None,
    ) -> None:
        self.healthy = healthy
        self.message = message
        self.details = details or {}
        self.status = status if status != HealthStatus.UNKNOWN else (
            HealthStatus.AVAILABLE if healthy else HealthStatus.UNAVAILABLE
        )
        self.latency_ms = latency_ms
        self.timestamp = timestamp or datetime.now(timezone.utc)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "healthy": self.healthy,
            "status": self.status.value,
            "message": self.message,
            "latency_ms": self.latency_ms,
            "timestamp": self.timestamp.isoformat() if self.timestamp else None,
            "details": self.details,
        }


class ProviderAdapter(ABC):
    """Abstract provider adapter contract.

    Provider-independent interface for model inference backends.
    Normalizes provider-specific API behaviors and explicitly declares capabilities.
    """

    def __init__(
        self,
        name: str,
        display_name: str = "",
        base_url: Optional[str] = None,
        timeout: float = 30.0,
        is_local: bool = True,
        supported_capabilities: Optional[Set[ModelCapability]] = None,
    ) -> None:
        self.name = name
        self.display_name = display_name or name.title()
        self.base_url = base_url
        self.timeout = timeout
        self.is_local = is_local
        self.supported_capabilities = supported_capabilities or {ModelCapability.TEXT_GENERATION}

    def supports_capability(self, capability: ModelCapability) -> bool:
        """Check whether this adapter genuinely supports the given capability."""
        return capability in self.supported_capabilities

    @abstractmethod
    async def generate(
        self,
        prompt: str,
        model: str,
        temperature: float = 0.7,
        max_tokens: Optional[int] = None,
        **kwargs: Any,
    ) -> GenerationResult:
        """Generate a complete text completion."""
        raise NotImplementedError

    @abstractmethod
    async def stream(
        self,
        prompt: str,
        model: str,
        temperature: float = 0.7,
        max_tokens: Optional[int] = None,
        **kwargs: Any,
    ) -> AsyncIterator[StreamChunk]:
        """Stream token chunks."""
        raise NotImplementedError

    @abstractmethod
    async def health(self, model: Optional[str] = None) -> ProviderHealth:
        """Check availability and responsiveness of the provider and/or specific model."""
        raise NotImplementedError

    @abstractmethod
    async def list_models(self) -> List[str]:
        """Return raw list of model identifiers."""
        raise NotImplementedError

    async def discover_models(self) -> List[ModelEntry]:
        """Discover and return rich ModelEntry descriptors."""
        model_names = await self.list_models()
        entries: List[ModelEntry] = []
        for name in model_names:
            entries.append(
                ModelEntry(
                    id=f"{self.name}:{name}",
                    name=name,
                    provider=self.name,
                    capabilities=list(self.supported_capabilities),
                    is_local=self.is_local,
                    metadata_source="provider",
                )
            )
        return entries


# Alias for backward compatibility
Provider = ProviderAdapter
