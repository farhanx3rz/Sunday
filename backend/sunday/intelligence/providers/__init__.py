"""Provider base class and shared error/health types."""

from .anthropic import AnthropicProvider
from .base import (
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
from .ollama import OllamaProvider
from .openai_compatible import GrokProvider, MyGpuProvider, NvidiaProvider, OpenAICompatibleProvider, SGLangProvider, VLLMProvider

__all__ = [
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
    "VLLMProvider",
    "SGLangProvider",
    "GrokProvider",
    "NvidiaProvider",
    "MyGpuProvider",
    "AnthropicProvider",
]
