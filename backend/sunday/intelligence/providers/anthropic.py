"""Anthropic provider adapter."""

import json
from typing import Any, AsyncIterator, List, Optional, Set

import httpx

from sunday.core.audit import redact_secrets
from ..credentials import CredentialResolver
from ..model_catalog import HealthStatus, ModelCapability, ModelEntry, ModelHealth
from ..types import GenerationResult, StreamChunk
from .base import (
    AuthenticationError,
    CapabilityNotSupportedError,
    ProviderAdapter,
    ProviderError,
    ProviderHealth,
    ProviderUnavailableError,
    RateLimitError,
    TimeoutError,
)


class AnthropicProvider(ProviderAdapter):
    """Anthropic Claude API provider adapter."""

    def __init__(
        self,
        base_url: str = "https://api.anthropic.com/v1",
        api_key: Optional[str] = None,
        timeout: float = 60.0,
        supported_capabilities: Optional[Set[ModelCapability]] = None,
    ) -> None:
        caps = supported_capabilities or {
            ModelCapability.TEXT_GENERATION,
            ModelCapability.STREAMING,
            ModelCapability.TOOL_CALLING,
            ModelCapability.VISION,
        }
        super().__init__(
            name="anthropic",
            display_name="Anthropic (Claude)",
            base_url=base_url,
            timeout=timeout,
            is_local=False,
            supported_capabilities=caps,
        )
        self._explicit_api_key = api_key

    def _resolve_api_key(self) -> Optional[str]:
        if self._explicit_api_key:
            return self._explicit_api_key
        return CredentialResolver.get_api_key("anthropic")

    @property
    def api_key(self) -> Optional[str]:
        return self._resolve_api_key()

    @api_key.setter
    def api_key(self, value: Optional[str]) -> None:
        self._explicit_api_key = value

    def _get_headers(self) -> dict[str, str]:
        key = self._resolve_api_key()
        headers = {
            "Content-Type": "application/json",
            "anthropic-version": "2023-06-01",
        }
        if key:
            headers["x-api-key"] = key
        return headers

    async def generate(
        self,
        prompt: str,
        model: str,
        temperature: float = 0.7,
        max_tokens: Optional[int] = None,
        **kwargs: Any,
    ) -> GenerationResult:
        """Generate a message completion using Anthropic messages API."""
        key = self._resolve_api_key()
        if not key:
            raise AuthenticationError("API key not configured for Anthropic", "anthropic")

        kwargs.pop("images", None)
        kwargs.pop("hints", None)
        kwargs.pop("task_id", None)
        kwargs.pop("images", None)
        kwargs.pop("hints", None)
        kwargs.pop("task_id", None)
        headers = self._get_headers()
        payload: dict[str, Any] = {
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": max_tokens or 1024,
            "temperature": temperature,
        }
        payload.update(kwargs)

        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                response = await client.post(f"{self.base_url}/messages", json=payload, headers=headers)
                if response.status_code in {401, 403}:
                    raise AuthenticationError(
                        redact_secrets(f"Anthropic authentication failed: {response.text}") or "Anthropic authentication failed",
                        "anthropic",
                    )
                if response.status_code == 429:
                    retry_after = None
                    if "retry-after" in response.headers:
                        try:
                            retry_after = int(response.headers["retry-after"])
                        except ValueError:
                            pass
                    raise RateLimitError("Anthropic rate limit exceeded", "anthropic", retry_after=retry_after)

                response.raise_for_status()
                data = response.json()
                content_blocks = data.get("content", [])
                text = "".join(b.get("text", "") for b in content_blocks if b.get("type") == "text")
                usage = data.get("usage", {})
                return GenerationResult(
                    text=text,
                    model=model,
                    provider="anthropic",
                    usage=usage,
                    metadata={"stop_reason": data.get("stop_reason")},
                )
        except httpx.ConnectError as exc:
            raise ProviderUnavailableError(f"Connection refused to {self.base_url}", "anthropic") from exc
        except httpx.TimeoutException as exc:
            raise TimeoutError(f"Anthropic request timed out after {self.timeout}s", "anthropic") from exc
        except (AuthenticationError, RateLimitError):
            raise
        except httpx.HTTPError as exc:
            raise ProviderError(redact_secrets(str(exc)), "anthropic", retryable=True) from exc

    async def stream(
        self,
        prompt: str,
        model: str,
        temperature: float = 0.7,
        max_tokens: Optional[int] = None,
        **kwargs: Any,
    ) -> AsyncIterator[StreamChunk]:
        """Stream message completion tokens from Anthropic."""
        key = self._resolve_api_key()
        if not key:
            raise AuthenticationError("API key not configured for Anthropic", "anthropic")

        kwargs.pop("images", None)
        kwargs.pop("hints", None)
        kwargs.pop("task_id", None)
        headers = self._get_headers()
        payload: dict[str, Any] = {
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": max_tokens or 1024,
            "temperature": temperature,
            "stream": True,
        }
        payload.update(kwargs)

        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                async with client.stream("POST", f"{self.base_url}/messages", json=payload, headers=headers) as response:
                    if response.status_code in {401, 403}:
                        raise AuthenticationError("Anthropic authentication failed", "anthropic")
                    if response.status_code == 429:
                        raise RateLimitError("Anthropic rate limited", "anthropic")
                    response.raise_for_status()

                    async for line in response.aiter_lines():
                        if not line or not line.strip():
                            continue
                        line = line.strip()
                        if line.startswith("data: "):
                            raw_data = line[6:].strip()
                            try:
                                chunk_json = json.loads(raw_data)
                                event_type = chunk_json.get("type")
                                if event_type == "content_block_delta":
                                    delta = chunk_json.get("delta", {})
                                    yield StreamChunk(text=delta.get("text", ""))
                                elif event_type == "message_stop":
                                    yield StreamChunk(text="", done=True)
                            except json.JSONDecodeError:
                                continue
        except httpx.ConnectError as exc:
            raise ProviderUnavailableError(f"Connection refused to {self.base_url}", "anthropic") from exc
        except httpx.TimeoutException as exc:
            raise TimeoutError(f"Anthropic streaming timed out after {self.timeout}s", "anthropic") from exc
        except (AuthenticationError, RateLimitError):
            raise
        except httpx.HTTPError as exc:
            raise ProviderError(redact_secrets(str(exc)), "anthropic", retryable=True) from exc

    async def health(self, model: Optional[str] = None) -> ProviderHealth:
        """Lightweight health check against Anthropic API (queries /v1/models with strict timeout)."""
        key = self._resolve_api_key()
        if not key:
            return ProviderHealth(
                healthy=False,
                status=HealthStatus.AUTHENTICATION_FAILURE,
                message="API key not configured",
            )

        kwargs.pop("images", None)
        kwargs.pop("hints", None)
        kwargs.pop("task_id", None)
        headers = self._get_headers()
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                response = await client.get(f"{self.base_url}/models", headers=headers)
                if response.status_code in {401, 403}:
                    return ProviderHealth(
                        healthy=False,
                        status=HealthStatus.AUTHENTICATION_FAILURE,
                        message="Invalid Anthropic API key",
                    )
                if response.status_code == 429:
                    return ProviderHealth(
                        healthy=False,
                        status=HealthStatus.RATE_LIMITED,
                        message="Anthropic API rate limit exceeded",
                    )
                response.raise_for_status()
                models = [m.get("id", "") for m in response.json().get("data", [])]

                if model:
                    available = model in models
                    return ProviderHealth(
                        healthy=available,
                        status=HealthStatus.AVAILABLE if available else HealthStatus.UNAVAILABLE,
                        message=f"Model '{model}' {'available' if available else 'not found'}",
                    )

                return ProviderHealth(
                    healthy=True,
                    status=HealthStatus.AVAILABLE,
                    message="Anthropic API reachable and authenticated",
                    details={"model_count": len(models)},
                )
        except httpx.ConnectError:
            return ProviderHealth(
                healthy=False,
                status=HealthStatus.UNAVAILABLE,
                message="Cannot connect to Anthropic API",
            )
        except httpx.TimeoutException:
            return ProviderHealth(
                healthy=False,
                status=HealthStatus.UNAVAILABLE,
                message="Anthropic health check timed out",
            )
        except Exception as exc:
            return ProviderHealth(
                healthy=False,
                status=HealthStatus.UNAVAILABLE,
                message=redact_secrets(str(exc)),
            )

    async def list_models(self) -> List[str]:
        """List models available from Anthropic."""
        key = self._resolve_api_key()
        if not key:
            return []
        kwargs.pop("images", None)
        kwargs.pop("hints", None)
        kwargs.pop("task_id", None)
        headers = self._get_headers()
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                response = await client.get(f"{self.base_url}/models", headers=headers)
                response.raise_for_status()
                return [m.get("id", "") for m in response.json().get("data", [])]
        except Exception:
            return []

