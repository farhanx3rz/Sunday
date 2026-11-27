"""Common inference interface."""

from abc import ABC, abstractmethod
from typing import Any, AsyncIterator, Dict, Optional

from .types import GenerationResult, StreamChunk


class InferenceEngine(ABC):
    """Abstract inference engine interface.

    All inference engines (Ollama, llama.cpp, cloud providers) implement
    this Sunday-owned interface.
    """

    @abstractmethod
    async def generate(
        self,
        prompt: str,
        model: str,
        temperature: float = 0.7,
        max_tokens: Optional[int] = None,
        **kwargs: Any,
    ) -> GenerationResult:
        """Generate a completion for a prompt."""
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
        """Stream a completion for a prompt."""
        raise NotImplementedError

    @abstractmethod
    async def health(self, model: str) -> bool:
        """Check if a model is available and healthy."""
        raise NotImplementedError

    @abstractmethod
    async def list_models(self) -> list[str]:
        """List available models."""
        raise NotImplementedError
