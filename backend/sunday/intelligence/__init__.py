"""Sunday Intelligence Gateway package."""

from .credentials import CredentialResolver
from .engine import InferenceEngine
from .health import HealthCheckRecord, HealthMonitor
from .model_catalog import HealthStatus, ModelCapability, ModelCatalog, ModelEntry, ModelHealth
from .model_gateway import ModelGateway
from .modes import ModeConfig, ModeEnforcer, OfflineLock, OperatingMode
from .providers import (
    AnthropicProvider,
    AuthenticationError,
    CapabilityNotSupportedError,
    OllamaProvider,
    OpenAICompatibleProvider,
    Provider,
    ProviderAdapter,
    ProviderError,
    ProviderHealth,
    ProviderUnavailableError,
    RateLimitError,
    TimeoutError,
)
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

__all__ = [
    "ModelGateway",
    "GenerationResult",
    "StreamChunk",
    "ModelCatalog",
    "ModelEntry",
    "ModelCapability",
    "ModelHealth",
    "HealthStatus",
    "InferenceEngine",
    "Provider",
    "ProviderAdapter",
    "ProviderError",
    "AuthenticationError",
    "RateLimitError",
    "TimeoutError",
    "ProviderUnavailableError",
    "CapabilityNotSupportedError",
    "ProviderHealth",
    "OllamaProvider",
    "OpenAICompatibleProvider",
    "AnthropicProvider",
    "ProviderRegistry",
    "HealthMonitor",
    "HealthCheckRecord",
    "CredentialResolver",
    "OperatingMode",
    "OfflineLock",
    "ModeConfig",
    "ModeEnforcer",
    "ModelRouter",
    "EscalationStateEnvelope",
    "RoutingPreferences",
    "RoutingDecision",
    "NoEligibleModelError",
    "OfflineLockBlockedError",
    "PrivacyPolicyViolationError",
    "TaskCategory",
    "PrivacyLevel",
    "TaskRequirement",
    "TaskClassifier",
    "RoutingTraceRecord",
    "RoutingTraceRepository",
]
