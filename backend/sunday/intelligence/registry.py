"""Provider Registry for registering and discovering model inference adapters."""

from typing import Dict, List, Optional
from .providers.base import ProviderAdapter


class ProviderRegistry:
    """Manages registration and discovery of model provider adapters."""

    def __init__(self) -> None:
        self._providers: Dict[str, ProviderAdapter] = {}

    def register(self, provider: ProviderAdapter, overwrite: bool = False) -> None:
        """Register a provider adapter.

        Args:
            provider: The adapter instance to register.
            overwrite: If True, allow replacing an existing adapter with the same name.

        Raises:
            ValueError: If provider is already registered and overwrite is False.
            TypeError: If provider is not a valid ProviderAdapter instance.
        """
        if not isinstance(provider, ProviderAdapter):
            raise TypeError(f"Expected ProviderAdapter instance, got {type(provider).__name__}")

        name = provider.name.lower()
        if name in self._providers and not overwrite:
            raise ValueError(f"Provider '{name}' is already registered. Use overwrite=True to replace.")

        self._providers[name] = provider

    def get(self, name: str) -> Optional[ProviderAdapter]:
        """Retrieve a provider adapter by name (case-insensitive)."""
        return self._providers.get(name.lower())

    def has(self, name: str) -> bool:
        """Check if a provider adapter is registered."""
        return name.lower() in self._providers

    def list_providers(self) -> List[ProviderAdapter]:
        """Return all registered provider adapters."""
        return list(self._providers.values())

    def list_names(self) -> List[str]:
        """Return names of all registered providers."""
        return list(self._providers.keys())

    def list_local(self) -> List[ProviderAdapter]:
        """Return registered local providers."""
        return [p for p in self._providers.values() if p.is_local]

    def list_cloud(self) -> List[ProviderAdapter]:
        """Return registered cloud providers."""
        return [p for p in self._providers.values() if not p.is_local]

    def unregister(self, name: str) -> bool:
        """Unregister a provider by name."""
        k = name.lower()
        if k in self._providers:
            del self._providers[k]
            return True
        return False

    def clear(self) -> None:
        """Clear all registered providers."""
        self._providers.clear()

