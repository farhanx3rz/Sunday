"""Unit tests for model gateway and providers (no network)."""

from unittest.mock import AsyncMock, MagicMock

import pytest

from sunday.intelligence.model_catalog import ModelCapability, ModelCatalog, ModelEntry, ModelHealth
from sunday.intelligence.model_gateway import ModelGateway
from sunday.intelligence.providers.base import ProviderError, ProviderHealth
from sunday.intelligence.providers.ollama import OllamaProvider
from sunday.intelligence.types import GenerationResult


def test_model_catalog_register_and_find():
    catalog = ModelCatalog()
    entry = ModelEntry(
        id="test:model",
        name="Test Model",
        provider="test",
        capabilities=[ModelCapability.TEXT_GENERATION],
        is_local=True,
        health=ModelHealth.HEALTHY,
    )
    catalog.register(entry)
    found = catalog.get("test:model")
    assert found is not None
    assert found.supports(ModelCapability.TEXT_GENERATION)
    assert found.is_local is True
    locals_ = catalog.list_local()
    assert len(locals_) == 1


def test_gateway_register_model():
    gateway = ModelGateway()
    entry = ModelEntry(
        id="ollama:llama3",
        name="Llama 3",
        provider="ollama",
        capabilities=[ModelCapability.TEXT_GENERATION],
        is_local=True,
        health=ModelHealth.UNKNOWN,
    )
    gateway.register_model(entry)
    assert gateway.catalog.get("ollama:llama3") is not None


def test_gateway_provider_not_registered():
    gateway = ModelGateway()
    with pytest.raises(ProviderError):
        import asyncio
        asyncio.run(gateway.generate("hi", "model", provider="nonexistent"))


def test_ollama_provider_health_not_available():
    provider = OllamaProvider(base_url="http://127.0.0.1:19999")
    health = __import__("asyncio").run(provider.health("llama3"))
    assert health.healthy is False


def test_generation_result_defaults():
    result = GenerationResult(text="hi", model="m", provider="p")
    assert result.text == "hi"
    assert result.model == "m"
    assert result.provider == "p"
    assert result.id is not None
