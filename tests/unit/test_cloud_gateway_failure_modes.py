"""Mocked cloud gateway failure-mode, retry, cancellation, and failover tests."""
from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from sunday.intelligence.model_gateway import ModelGateway, ProviderRegistry
from sunday.intelligence.modes import OperatingMode, OfflineLock
from sunday.intelligence.providers.base import (
    AuthenticationError,
    InsufficientCreditsError,
    MalformedResponseError,
    ProviderUnavailableError,
    RateLimitError,
    TimeoutError as ProviderTimeoutError,
)
from sunday.intelligence.providers.openai_compatible import OpenAICompatibleProvider
from sunday.intelligence.types import GenerationResult


def _mock_response(status_code: int, json_body=None, text: str = "", headers: dict | None = None) -> MagicMock:
    resp = MagicMock()
    resp.status_code = status_code
    resp.headers = headers or {}
    if json_body is not None:
        resp.json.return_value = json_body
        resp.text = text or str(json_body)
    else:
        resp.json.side_effect = ValueError("invalid json")
        resp.text = text
    if status_code >= 400:
        req = httpx.Request("POST", "https://api.example.com/v1/chat/completions")
        http_resp = httpx.Response(status_code, request=req)
        resp.raise_for_status.side_effect = httpx.HTTPStatusError(
            f"HTTP {status_code}", request=req, response=http_resp
        )
    else:
        resp.raise_for_status.return_value = None
    return resp


def _patch_httpx_post(side_effect):
    client = AsyncMock()
    client.post = AsyncMock(side_effect=side_effect)
    cm = AsyncMock()
    cm.__aenter__.return_value = client
    cm.__aexit__.return_value = False
    return patch("sunday.intelligence.providers.openai_compatible.httpx.AsyncClient", return_value=cm), client


@pytest.mark.asyncio
async def test_successful_completion() -> None:
    provider = OpenAICompatibleProvider(
        base_url="https://api.example.com/v1",
        api_key="test-key",
        name="cloud_primary",
        max_retries=2,
        base_backoff_seconds=0.0,
    )
    ok = _mock_response(200, {"choices": [{"message": {"content": "hello"}, "finish_reason": "stop"}]})
    ctx, _ = _patch_httpx_post([ok])
    with ctx:
        res = await provider.generate("hi", model="gpt-4o-mini")
    assert res.text == "hello"
    assert res.provider == "cloud_primary"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status,body",
    [
        (401, "Invalid API key"),
        (403, "Forbidden"),
        (400, "Incorrect API key provided"),
    ],
)
async def test_invalid_credentials_never_retried(status: int, body: str) -> None:
    provider = OpenAICompatibleProvider(
        base_url="https://api.example.com/v1",
        api_key="bad-key",
        name="cloud_primary",
        max_retries=2,
        base_backoff_seconds=0.0,
    )
    resp = _mock_response(status, text=body)
    ctx, client = _patch_httpx_post([resp])
    with ctx:
        with pytest.raises(AuthenticationError):
            await provider.generate("hi", model="gpt-4o-mini")
    assert client.post.await_count == 1


@pytest.mark.asyncio
async def test_insufficient_credits_402_classified_and_not_retried() -> None:
    provider = OpenAICompatibleProvider(
        base_url="https://api.example.com/v1",
        api_key="test-key",
        name="openrouter",
        max_retries=2,
        base_backoff_seconds=0.0,
    )
    resp = _mock_response(402, text="Insufficient credits")
    ctx, client = _patch_httpx_post([resp])
    with ctx:
        with pytest.raises(InsufficientCreditsError):
            await provider.generate("hi", model="auto/free")
    assert client.post.await_count == 1


@pytest.mark.asyncio
async def test_rate_limit_429_retries_then_succeeds() -> None:
    provider = OpenAICompatibleProvider(
        base_url="https://api.example.com/v1",
        api_key="test-key",
        name="cloud_primary",
        max_retries=2,
        base_backoff_seconds=0.0,
    )
    r429 = _mock_response(429, text="rate limit", headers={"Retry-After": "1"})
    r200 = _mock_response(200, {"choices": [{"message": {"content": "recovered"}, "finish_reason": "stop"}]})
    ctx, client = _patch_httpx_post([r429, r429, r200])
    with ctx:
        res = await provider.generate("hi", model="gpt-4o-mini")
    assert res.text == "recovered"
    assert client.post.await_count == 3


@pytest.mark.asyncio
async def test_rate_limit_429_exhausts_retries() -> None:
    provider = OpenAICompatibleProvider(
        base_url="https://api.example.com/v1",
        api_key="test-key",
        name="cloud_primary",
        max_retries=1,
        base_backoff_seconds=0.0,
    )
    r429 = _mock_response(429, text="rate limit")
    ctx, client = _patch_httpx_post([r429, r429])
    with ctx:
        with pytest.raises(RateLimitError):
            await provider.generate("hi", model="gpt-4o-mini")
    assert client.post.await_count == 2


@pytest.mark.asyncio
async def test_5xx_retries_and_timeout_handling() -> None:
    provider = OpenAICompatibleProvider(
        base_url="https://api.example.com/v1",
        api_key="test-key",
        name="cloud_primary",
        max_retries=1,
        base_backoff_seconds=0.0,
    )
    r503 = _mock_response(503, text="service unavailable")
    ctx, client = _patch_httpx_post([r503, httpx.ReadTimeout("timed out")])
    with ctx:
        with pytest.raises(ProviderTimeoutError):
            await provider.generate("hi", model="gpt-4o-mini")
    assert client.post.await_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "json_body,text",
    [
        (None, "not-json"),
        ({"choices": []}, "{}"),
        ({"choices": [{"message": {}}]}, "{}"),
    ],
)
async def test_malformed_model_responses_rejected(json_body, text: str) -> None:
    provider = OpenAICompatibleProvider(
        base_url="https://api.example.com/v1",
        api_key="test-key",
        name="cloud_primary",
        max_retries=2,
        base_backoff_seconds=0.0,
    )
    bad = _mock_response(200, json_body=json_body, text=text)
    ctx, client = _patch_httpx_post([bad])
    with ctx:
        with pytest.raises(MalformedResponseError):
            await provider.generate("hi", model="gpt-4o-mini")
    assert client.post.await_count == 1


@pytest.mark.asyncio
async def test_provider_failover_on_402_and_cancellation_propagates() -> None:
    registry = ProviderRegistry()
    primary = OpenAICompatibleProvider(
        base_url="https://api.openrouter.ai/api/v1",
        api_key="k1",
        name="openrouter",
        max_retries=0,
        base_backoff_seconds=0.0,
    )
    backup = OpenAICompatibleProvider(
        base_url="https://api.openai.com/v1",
        api_key="k2",
        name="openai",
        max_retries=0,
        base_backoff_seconds=0.0,
    )
    primary.generate = AsyncMock(side_effect=InsufficientCreditsError("no credits", "openrouter"))
    backup.generate = AsyncMock(
        return_value=GenerationResult(text="from backup", model="gpt-4o-mini", provider="openai")
    )
    registry.register(primary)
    registry.register(backup)

    gateway = ModelGateway(registry=registry)
    res = await gateway.generate(
        "hello",
        provider="openrouter",
        model="auto/free",
        operating_mode=OperatingMode.ONLINE.value,
        offline_lock=OfflineLock.UNLOCKED.value,
        fallback_providers=["openai"],
    )
    assert res.text == "from backup"
    assert res.provider == "openai"

    # Cancellation during generation must propagate immediately without failover
    primary.generate = AsyncMock(side_effect=asyncio.CancelledError())
    backup.generate.reset_mock()
    with pytest.raises(asyncio.CancelledError):
        await gateway.generate(
            "hello",
            provider="openrouter",
            model="auto/free",
            operating_mode=OperatingMode.ONLINE.value,
            offline_lock=OfflineLock.UNLOCKED.value,
            fallback_providers=["openai"],
        )
    assert backup.generate.await_count == 0
