"""Regression tests for ModelGateway fallback, explicit provider routing, and privacy locks."""

from __future__ import annotations

import uuid
from typing import Any, AsyncIterator, List, Optional

import pytest

from sunday.cognition.cycle import AdaptiveCycleController
from sunday.intelligence.model_gateway import (
    ModelGateway,
    OfflineLockBlockedError,
    PrivacyPolicyViolationError,
)
from sunday.intelligence.model_catalog import ModelCatalog
from sunday.intelligence.providers.base import ProviderAdapter, ProviderError, ProviderHealth, TimeoutError
from sunday.intelligence.types import GenerationResult, StreamChunk


class _FailingProvider(ProviderAdapter):
    def __init__(self, name: str = "failing_primary", is_local: bool = False) -> None:
        super().__init__(name=name, display_name=name, base_url="http://127.0.0.1:59999", is_local=is_local)
        self.calls = 0

    async def generate(self, prompt: str, model: str, **kwargs: Any) -> GenerationResult:
        self.calls += 1
        raise TimeoutError("Simulated primary timeout", self.name)

    async def stream(self, prompt: str, model: str, **kwargs: Any) -> AsyncIterator[StreamChunk]:
        raise TimeoutError("Simulated primary timeout", self.name)
        yield  # pragma: no cover

    async def health(self) -> ProviderHealth:
        return ProviderHealth(healthy=False, message="unreachable")

    async def list_models(self) -> List[str]:
        return []


class _StubCloudProvider(ProviderAdapter):
    def __init__(self, name: str = "stub_cloud", is_local: bool = False) -> None:
        super().__init__(name=name, display_name=name, base_url="https://stub.example/v1", is_local=is_local)
        self.calls = 0

    async def generate(self, prompt: str, model: str, **kwargs: Any) -> GenerationResult:
        self.calls += 1
        return GenerationResult(
            text='{"intent":"answer","confidence":0.95,"clarification_required":false,"steps":[],"final_answer":"STUB_OK"}',
            model=model,
            provider=self.name,
            usage={"prompt_tokens": 10, "completion_tokens": 20, "total_tokens": 30},
        )

    async def stream(self, prompt: str, model: str, **kwargs: Any) -> AsyncIterator[StreamChunk]:
        yield StreamChunk(text="STUB_OK", done=True)

    async def health(self) -> ProviderHealth:
        return ProviderHealth(healthy=True, message="ok")

    async def list_models(self) -> List[str]:
        return ["stub-model"]


@pytest.mark.asyncio
async def test_gateway_fallback_on_primary_timeout():
    gw = ModelGateway()
    primary = _FailingProvider("bad_primary", is_local=False)
    secondary = _StubCloudProvider("good_secondary", is_local=False)
    gw.registry.register(primary, overwrite=True)
    gw.registry.register(secondary, overwrite=True)

    res = await gw.generate(
        prompt="hello",
        model="stub-model",
        provider="bad_primary",
        fallback_providers=["good_secondary"],
        operating_mode="online",
        offline_lock="unlocked",
    )
    assert res.provider == "good_secondary"
    assert primary.calls == 1
    assert secondary.calls == 1


@pytest.mark.asyncio
async def test_gateway_fallback_all_fail_raises():
    gw = ModelGateway()
    p1 = _FailingProvider("bad_1", is_local=False)
    p2 = _FailingProvider("bad_2", is_local=False)
    gw.registry.register(p1, overwrite=True)
    gw.registry.register(p2, overwrite=True)
    # Isolate ModelCatalog so this test genuinely verifies total provider failure
    gw.catalog = ModelCatalog()
    gw.router.catalog = gw.catalog

    with pytest.raises(TimeoutError):
        await gw.generate(
            prompt="hello",
            model="stub-model",
            provider="bad_1",
            fallback_providers=["bad_2"],
            operating_mode="online",
            offline_lock="unlocked",
        )


@pytest.mark.asyncio
async def test_privacy_mode_and_offline_lock_block_cloud_and_fallback():
    gw = ModelGateway()
    cloud = _StubCloudProvider("stub_cloud", is_local=False)
    gw.registry.register(cloud, overwrite=True)

    with pytest.raises(PrivacyPolicyViolationError):
        await gw.generate(
            prompt="hello",
            model="stub-model",
            provider="stub_cloud",
            operating_mode="local",
            offline_lock="unlocked",
        )

    with pytest.raises(OfflineLockBlockedError):
        await gw.generate(
            prompt="hello",
            model="stub-model",
            provider="stub_cloud",
            operating_mode="online",
            offline_lock="locked",
        )


@pytest.mark.asyncio
async def test_adaptive_cycle_respects_explicit_provider():
    gw = ModelGateway()
    cloud = _StubCloudProvider("explicit_cloud", is_local=False)
    gw.registry.register(cloud, overwrite=True)

    ctrl = AdaptiveCycleController(model_gateway=gw)
    res = await ctrl.execute_cycle(
        task_id=uuid.uuid4(),
        user_request="Summarize status",
        context={
            "account_id": "11111111-1111-4111-a111-111111111111",
            "owner_id": "aaaaaaaa-aaaa-4aaa-aaaa-aaaaaaaaaaaa",
            "provider": "explicit_cloud",
            "model": "stub-model",
            "operating_mode": "online",
            "offline_lock": "unlocked",
        },
    )
    assert cloud.calls >= 1
    assert res.final_status_recommendation == "completed"
