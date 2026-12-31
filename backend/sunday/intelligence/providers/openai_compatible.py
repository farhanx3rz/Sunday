"""OpenAI-compatible provider adapter (OpenAI, vLLM, LM Studio, etc.)."""

import asyncio
import json
import random
import re
from typing import Any, AsyncIterator, List, Optional, Set

import httpx

from sunday.core.audit import redact_secrets
from ..credentials import CredentialResolver
from ..model_catalog import HealthStatus, ModelCapability, ModelEntry, ModelHealth
from ..types import GenerationResult, StreamChunk
from .base import (
    AuthenticationError,
    CapabilityNotSupportedError,
    InsufficientCreditsError,
    MalformedResponseError,
    ProviderAdapter,
    ProviderError,
    ProviderHealth,
    ProviderUnavailableError,
    RateLimitError,
    TimeoutError,
)


def _is_auth_error_response(status_code: int, body_text: str) -> bool:
    if status_code in {401, 403}:
        return True
    if status_code == 400:
        lower = body_text.lower()
        return any(
            phrase in lower
            for phrase in ("api key", "invalid key", "incorrect key", "authentication", "unauthorized", "invalid token")
        )
    return False


def _detect_base64_image_mime(b64_str: str) -> str:
    """Infer actual MIME type from base64 image header bytes so JPEG captures never get mislabeled as PNG."""
    s = (b64_str or "").strip()
    if s.startswith("/9j/"):
        return "image/jpeg"
    if s.startswith("iVBOR"):
        return "image/png"
    if s.startswith("UklGR"):
        return "image/webp"
    if s.startswith("R0lG"):
        return "image/gif"
    return "image/jpeg"


def _build_user_content(prompt: str, images: Any) -> Any:
    """Build plain string or OpenAI multimodal content blocks when images are attached."""
    if not images:
        return prompt
    cleaned = [img.strip() for img in images if isinstance(img, str) and img.strip()]
    if not cleaned:
        return prompt
    content: list[dict[str, Any]] = [{"type": "text", "text": prompt}]
    for img in cleaned:
        url = img if img.startswith("data:") else f"data:{_detect_base64_image_mime(img)};base64,{img}"
        content.append({"type": "image_url", "image_url": {"url": url}})
    return content


def _build_chat_messages(prompt: str, messages: Any, images: Any) -> list[dict[str, Any]]:
    """Build OpenAI-compatible chat messages, preserving tool_calls, reasoning_content, and tool messages."""
    if isinstance(messages, list) and messages:
        structured: list[dict[str, Any]] = []
        for m in messages:
            if not isinstance(m, dict):
                continue
            role = str(m.get("role") or "").strip().lower()
            content = m.get("content")
            if role == "tool":
                tool_msg: dict[str, Any] = {
                    "role": "tool",
                    "tool_call_id": str(m.get("tool_call_id") or ""),
                    "content": content if isinstance(content, str) else json.dumps(content, default=str),
                }
                if m.get("name"):
                    tool_msg["name"] = str(m["name"])
                structured.append(tool_msg)
            elif role == "assistant":
                has_tc = isinstance(m.get("tool_calls"), list) and len(m["tool_calls"]) > 0
                if isinstance(content, str) or has_tc:
                    asst_msg: dict[str, Any] = {
                        "role": "assistant",
                        "content": content if isinstance(content, str) else "",
                    }
                    if "reasoning_content" in m and m.get("reasoning_content") is not None:
                        asst_msg["reasoning_content"] = m["reasoning_content"]
                    if has_tc:
                        asst_msg["tool_calls"] = m["tool_calls"]
                    structured.append(asst_msg)
            elif role in {"system", "user"} and isinstance(content, str):
                structured.append({"role": role, "content": content})
        if structured:
            if images:
                last_user_idx = next(
                    (i for i in range(len(structured) - 1, -1, -1) if structured[i]["role"] == "user"),
                    None,
                )
                if last_user_idx is not None:
                    structured[last_user_idx]["content"] = _build_user_content(
                        structured[last_user_idx]["content"], images
                    )
                else:
                    structured.append({"role": "user", "content": _build_user_content(prompt, images)})
            return structured
    return [{"role": "user", "content": _build_user_content(prompt, images)}]


class OpenAICompatibleProvider(ProviderAdapter):
    """OpenAI-compatible REST API provider (optional, cloud or local)."""

    def __init__(
        self,
        base_url: str = "https://api.openai.com/v1",
        api_key: Optional[str] = None,
        timeout: float = 60.0,
        name: str = "openai_compatible",
        display_name: str = "OpenAI Compatible",
        is_local: bool = False,
        supported_capabilities: Optional[Set[ModelCapability]] = None,
        max_retries: int = 2,
        base_backoff_seconds: float = 0.25,
    ) -> None:
        caps = supported_capabilities or {
            ModelCapability.TEXT_GENERATION,
            ModelCapability.STREAMING,
            ModelCapability.TOOL_CALLING,
            ModelCapability.STRUCTURED_OUTPUT,
            ModelCapability.VISION,
        }
        super().__init__(
            name=name,
            display_name=display_name,
            base_url=base_url,
            timeout=timeout,
            is_local=is_local,
            supported_capabilities=caps,
        )
        self._explicit_api_key = api_key
        self.max_retries = max(0, int(max_retries))
        self.base_backoff_seconds = max(0.0, float(base_backoff_seconds))

    def _resolve_api_key(self) -> Optional[str]:
        if self._explicit_api_key:
            return self._explicit_api_key
        return CredentialResolver.get_api_key(self.name)

    def _resolve_api_keys(self) -> List[str]:
        if self._explicit_api_key:
            return [self._explicit_api_key]
        return CredentialResolver.get_all_api_keys(self.name)

    @property
    def api_key(self) -> Optional[str]:
        return self._resolve_api_key()

    @api_key.setter
    def api_key(self, value: Optional[str]) -> None:
        self._explicit_api_key = value

    def _get_headers(self, api_key_override: Optional[str] = None) -> dict[str, str]:
        key = api_key_override or self._resolve_api_key()
        headers = {"Content-Type": "application/json"}
        if key:
            headers["Authorization"] = f"Bearer {key}"
        return headers

    def _client_timeout(self) -> Any:
        if isinstance(self.timeout, (int, float)):
            t_val = max(0.5, float(self.timeout))
            return httpx.Timeout(t_val, connect=min(3.5, t_val))
        return self.timeout

    async def generate(
        self,
        prompt: str,
        model: str,
        temperature: float = 0.7,
        max_tokens: Optional[int] = None,
        **kwargs: Any,
    ) -> GenerationResult:
        """Generate a chat completion from OpenAI-compatible endpoint (rotating stacked keys on limit/auth errors)."""
        candidate_keys = self._resolve_api_keys()
        if not candidate_keys and not self.is_local:
            raise AuthenticationError(f"API key not configured for provider '{self.name}'", self.name)

        images = kwargs.pop("images", None)
        messages = kwargs.pop("messages", None)
        kwargs.pop("hints", None)
        kwargs.pop("task_id", None)
        payload: dict[str, Any] = {
            "model": model,
            "messages": _build_chat_messages(prompt, messages, images),
            "temperature": temperature,
            "stream": False,
        }
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens
        payload.update(kwargs)

        keys_to_try: List[Optional[str]] = list(candidate_keys) if candidate_keys else [None]
        last_exc: Optional[Exception] = None

        for key_idx, active_key in enumerate(keys_to_try):
            headers = self._get_headers(api_key_override=active_key)
            key_failed_retryable = False
            for attempt in range(self.max_retries + 1):
                try:
                    async with httpx.AsyncClient(timeout=self._client_timeout()) as client:
                        response = await client.post(
                            f"{self.base_url}/chat/completions",
                            json=payload,
                            headers=headers,
                        )
                        if _is_auth_error_response(response.status_code, response.text):
                            raise AuthenticationError(
                                redact_secrets(f"Authentication failed: {response.text}") or "Authentication failed",
                                self.name,
                            )
                        if response.status_code == 402:
                            raise InsufficientCreditsError(
                                redact_secrets(f"Insufficient credits: {response.text}") or "Insufficient credits",
                                self.name,
                            )
                        if response.status_code == 429:
                            retry_after = None
                            if "Retry-After" in response.headers:
                                try:
                                    retry_after = int(response.headers["Retry-After"])
                                except ValueError:
                                    pass
                            raise RateLimitError("Rate limit exceeded", self.name, retry_after=retry_after)
                        if 500 <= response.status_code < 600:
                            raise ProviderUnavailableError(
                                f"Upstream server error HTTP {response.status_code}",
                                self.name,
                            )

                        response.raise_for_status()
                        try:
                            data = response.json()
                        except Exception as exc:
                            raise MalformedResponseError(f"Invalid JSON from provider: {exc}", self.name) from exc

                        if not isinstance(data, dict):
                            raise MalformedResponseError("Provider response JSON must be an object", self.name)
                        choices = data.get("choices")
                        if not isinstance(choices, list) or not choices:
                            raise MalformedResponseError("Provider response missing non-empty choices", self.name)
                        first_choice = choices[0]
                        if not isinstance(first_choice, dict) or not isinstance(first_choice.get("message"), dict):
                            raise MalformedResponseError("Provider response missing message object", self.name)
                        message_obj = first_choice["message"]
                        tool_calls = message_obj.get("tool_calls")
                        has_tool_calls = isinstance(tool_calls, list) and len(tool_calls) > 0
                        text = message_obj.get("content")
                        reasoning_text = message_obj.get("reasoning_content") or message_obj.get("reasoning")
                        if has_tool_calls:
                            text = text if isinstance(text, str) else ""
                        else:
                            if (
                                (text is None or (isinstance(text, str) and not text.strip()))
                                and isinstance(reasoning_text, str)
                                and reasoning_text.strip()
                            ):
                                text = reasoning_text.strip()
                            if text is None or not isinstance(text, str):
                                raise MalformedResponseError("Provider response missing string message content", self.name)

                        meta: dict[str, Any] = {"finish_reason": first_choice.get("finish_reason")}
                        if has_tool_calls:
                            meta["tool_calls"] = tool_calls
                        if "reasoning_content" in message_obj:
                            meta["reasoning_content"] = message_obj.get("reasoning_content")

                        return GenerationResult(
                            text=text,
                            model=model,
                            provider=self.name,
                            usage=data.get("usage", {}),
                            metadata=meta,
                        )
                except asyncio.CancelledError:
                    raise
                except (AuthenticationError, InsufficientCreditsError) as exc:
                    last_exc = exc
                    key_failed_retryable = True
                    break
                except (MalformedResponseError, CapabilityNotSupportedError):
                    raise
                except httpx.ConnectError as exc:
                    last_exc = ProviderUnavailableError(f"Connection refused to {self.base_url}: {exc}", self.name)
                except httpx.TimeoutException:
                    last_exc = TimeoutError(f"Request timed out after {self.timeout}s", self.name)
                except (RateLimitError, ProviderUnavailableError, TimeoutError) as exc:
                    last_exc = exc
                except httpx.HTTPError as exc:
                    last_exc = ProviderError(redact_secrets(str(exc)), self.name, retryable=True)

                if attempt >= self.max_retries:
                    key_failed_retryable = True
                    break

                retry_after = getattr(last_exc, "retry_after", None)
                if retry_after is not None and self.base_backoff_seconds > 0:
                    delay = min(float(retry_after), 5.0)
                else:
                    delay = min(self.base_backoff_seconds * (2 ** attempt), 5.0)
                if delay > 0:
                    jitter = 0.5 + (random.random() * 0.5)
                    await asyncio.sleep(delay * jitter)

            if key_failed_retryable and key_idx + 1 < len(keys_to_try):
                if active_key and not self._explicit_api_key:
                    CredentialResolver.rotate_api_key(self.name, failed_key=active_key)
                continue
            break

        assert last_exc is not None
        raise last_exc

    async def stream(
        self,
        prompt: str,
        model: str,
        temperature: float = 0.7,
        max_tokens: Optional[int] = None,
        **kwargs: Any,
    ) -> AsyncIterator[StreamChunk]:
        """Stream chat completion tokens via Server-Sent Events (rotating stacked keys on limit/auth errors)."""
        candidate_keys = self._resolve_api_keys()
        if not candidate_keys and not self.is_local:
            raise AuthenticationError(f"API key not configured for provider '{self.name}'", self.name)

        images = kwargs.pop("images", None)
        messages = kwargs.pop("messages", None)
        kwargs.pop("hints", None)
        kwargs.pop("task_id", None)
        payload: dict[str, Any] = {
            "model": model,
            "messages": _build_chat_messages(prompt, messages, images),
            "temperature": temperature,
            "stream": True,
        }
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens
        payload.update(kwargs)

        keys_to_try: List[Optional[str]] = list(candidate_keys) if candidate_keys else [None]
        last_exc: Optional[Exception] = None

        for key_idx, active_key in enumerate(keys_to_try):
            headers = self._get_headers(api_key_override=active_key)
            yielded_any = False
            reasoning_chunks: List[str] = []
            last_finish_reason: Optional[str] = None
            try:
                async with httpx.AsyncClient(timeout=self._client_timeout()) as client:
                    async with client.stream("POST", f"{self.base_url}/chat/completions", json=payload, headers=headers) as response:
                        if response.status_code in {401, 403}:
                            raise AuthenticationError("Authentication failed during stream connect", self.name)
                        if response.status_code == 400:
                            body = (await response.aread()).decode("utf-8", errors="ignore")
                            if _is_auth_error_response(400, body):
                                raise AuthenticationError(
                                    redact_secrets(f"Authentication failed: {body}") or "Authentication failed",
                                    self.name,
                                )
                        if response.status_code == 402:
                            raise InsufficientCreditsError("Insufficient credits during stream connect", self.name)
                        if response.status_code == 429:
                            raise RateLimitError("Rate limited during stream connect", self.name)
                        if 500 <= response.status_code < 600:
                            raise ProviderUnavailableError(
                                f"Upstream server error HTTP {response.status_code} during stream",
                                self.name,
                            )
                        response.raise_for_status()

                        async for line in response.aiter_lines():
                            if not line or not line.strip():
                                continue
                            line = line.strip()
                            if line.startswith("data: "):
                                raw_data = line[6:].strip()
                                if raw_data == "[DONE]":
                                    yield StreamChunk(
                                        text="",
                                        done=True,
                                        metadata={
                                            "model": model,
                                            "finish_reason": last_finish_reason,
                                            **({"empty_content": True, "had_reasoning": bool(reasoning_chunks)} if not yielded_any else {}),
                                        },
                                    )
                                    break
                                try:
                                    chunk_json = json.loads(raw_data)
                                    choices = chunk_json.get("choices") or []
                                    if isinstance(choices, list) and choices and isinstance(choices[0], dict):
                                        delta = choices[0].get("delta") or {}
                                        delta_text = delta.get("content") or ""
                                        delta_reasoning = delta.get("reasoning_content") or delta.get("reasoning") or ""
                                        if delta_reasoning:
                                            reasoning_chunks.append(delta_reasoning)
                                        finish_reason = choices[0].get("finish_reason")
                                        if finish_reason is not None:
                                            last_finish_reason = finish_reason
                                        if delta_text:
                                            yielded_any = True
                                        yield StreamChunk(
                                            text=delta_text,
                                            done=finish_reason is not None,
                                            metadata={"finish_reason": finish_reason},
                                        )
                                except json.JSONDecodeError:
                                    continue
                        else:
                            if not yielded_any:
                                yield StreamChunk(
                                    text="",
                                    done=True,
                                    metadata={
                                        "model": model,
                                        "finish_reason": last_finish_reason,
                                        "empty_content": True,
                                        "had_reasoning": bool(reasoning_chunks),
                                    },
                                )
                return
            except asyncio.CancelledError:
                raise
            except (AuthenticationError, InsufficientCreditsError, RateLimitError) as exc:
                last_exc = exc
                if not yielded_any and key_idx + 1 < len(keys_to_try):
                    if active_key and not self._explicit_api_key:
                        CredentialResolver.rotate_api_key(self.name, failed_key=active_key)
                    continue
                raise
            except httpx.ConnectError as exc:
                raise ProviderUnavailableError(f"Connection refused to {self.base_url}", self.name) from exc
            except httpx.TimeoutException as exc:
                raise TimeoutError(f"Streaming timed out after {self.timeout}s", self.name) from exc
            except ProviderUnavailableError:
                raise
            except httpx.HTTPError as exc:
                raise ProviderError(redact_secrets(str(exc)), self.name, retryable=True) from exc

        if last_exc is not None:
            raise last_exc

    async def health(self, model: Optional[str] = None) -> ProviderHealth:
        """Lightweight health check querying /v1/models."""
        key = self._resolve_api_key()
        if not key and not self.is_local:
            return ProviderHealth(
                healthy=False,
                status=HealthStatus.AUTHENTICATION_FAILURE,
                message="API key not configured",
            )

        headers = self._get_headers()
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                response = await client.get(f"{self.base_url}/models", headers=headers)
                if _is_auth_error_response(response.status_code, response.text):
                    return ProviderHealth(
                        healthy=False,
                        status=HealthStatus.AUTHENTICATION_FAILURE,
                        message="Authentication failed (invalid API key)",
                    )
                if response.status_code == 429:
                    return ProviderHealth(
                        healthy=False,
                        status=HealthStatus.RATE_LIMITED,
                        message="Rate limit exceeded on provider",
                    )
                response.raise_for_status()
                models = [m.get("id", "") for m in response.json().get("data", [])]

                if model:
                    available = model in models
                    return ProviderHealth(
                        healthy=available,
                        status=HealthStatus.AVAILABLE if available else HealthStatus.UNAVAILABLE,
                        message=f"Model '{model}' {'available' if available else 'not found'}",
                        details={"models": models[:20]},
                    )

                return ProviderHealth(
                    healthy=True,
                    status=HealthStatus.AVAILABLE,
                    message=f"Provider responsive ({len(models)} models available)",
                    details={"model_count": len(models)},
                )
        except httpx.ConnectError as exc:
            return ProviderHealth(
                healthy=False,
                status=HealthStatus.UNAVAILABLE,
                message=f"Cannot reach {self.base_url}: connection refused",
            )
        except httpx.TimeoutException:
            return ProviderHealth(
                healthy=False,
                status=HealthStatus.UNAVAILABLE,
                message="Health check timed out",
            )
        except Exception as exc:
            return ProviderHealth(
                healthy=False,
                status=HealthStatus.UNAVAILABLE,
                message=redact_secrets(str(exc)),
            )

    async def list_models(self) -> List[str]:
        """List models from /v1/models."""
        key = self._resolve_api_key()
        if not key and not self.is_local:
            return []
        headers = self._get_headers()
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                response = await client.get(f"{self.base_url}/models", headers=headers)
                response.raise_for_status()
                return [m.get("id", "") for m in response.json().get("data", [])]
        except Exception:
            return []


class GrokProvider(OpenAICompatibleProvider):
    """xAI Grok cloud inference provider (OpenAI-compatible REST API)."""

    DEFAULT_MODELS = ("grok-3-mini", "grok-3", "grok-2-vision-1212", "grok-2-latest")

    def __init__(
        self,
        base_url: str = "https://api.x.ai/v1",
        api_key: Optional[str] = None,
        timeout: float = 60.0,
    ) -> None:
        super().__init__(
            base_url=base_url,
            api_key=api_key,
            timeout=timeout,
            name="grok",
            display_name="Grok (xAI)",
            is_local=False,
            supported_capabilities={
                ModelCapability.TEXT_GENERATION,
                ModelCapability.STREAMING,
                ModelCapability.TOOL_CALLING,
                ModelCapability.STRUCTURED_OUTPUT,
                ModelCapability.CODE,
                ModelCapability.VISION,
            },
        )

    @staticmethod
    def infer_capabilities(model_name: str) -> List[ModelCapability]:
        lower = model_name.lower()
        caps = [
            ModelCapability.TEXT_GENERATION,
            ModelCapability.STREAMING,
            ModelCapability.TOOL_CALLING,
            ModelCapability.STRUCTURED_OUTPUT,
        ]
        if any(tok in lower for tok in ("grok-3", "grok-4", "code", "reason", "mini")):
            caps.append(ModelCapability.CODE)
        if any(tok in lower for tok in ("vision", "2-vision", "grok-4", "grok-2-latest")):
            caps.append(ModelCapability.VISION)
        return caps

    @staticmethod
    def infer_metadata(model_name: str) -> dict[str, Any]:
        lower = model_name.lower()
        is_reasoning = (
            any(tok in lower for tok in ("reason", "grok-3", "grok-4", "mini"))
            and "non-reasoning" not in lower
        )
        return {
            "tier": "fast" if "mini" in lower else "frontier",
            "reasoning": is_reasoning,
        }

    async def discover_models(self) -> List[ModelEntry]:
        """Discover Grok models from /v1/models and populate capability metadata."""
        names = await self.list_models()
        filtered = [n for n in names if n and "image" not in n.lower()]
        if not filtered:
            filtered = list(self.DEFAULT_MODELS)
        entries: List[ModelEntry] = []
        for name in filtered:
            caps = self.infer_capabilities(name)
            entries.append(
                ModelEntry(
                    id=f"{self.name}:{name}",
                    name=name,
                    provider=self.name,
                    capabilities=caps,
                    is_local=False,
                    health=ModelHealth.HEALTHY,
                    health_status=HealthStatus.AVAILABLE,
                    context_window=131072,
                    input_modalities=["text", "image"] if ModelCapability.VISION in caps else ["text"],
                    metadata_source="provider",
                    metadata=self.infer_metadata(name),
                )
            )
        return entries


class NvidiaProvider(OpenAICompatibleProvider):
    """NVIDIA NIM cloud inference provider (OpenAI-compatible REST API)."""

    DEFAULT_MODELS = (
        "nvidia/nemotron-3.5-super-vl-120b-a12b",
        "nvidia/nemotron-3.5-lightning-30b-a3b",
        "nvidia/nemotron-3.5-bolt-e4b",
        "minimaxai/minimax-m3.1-flash",
    )

    def __init__(
        self,
        base_url: str = "https://integrate.api.nvidia.com/v1",
        api_key: Optional[str] = None,
        timeout: float = 60.0,
    ) -> None:
        super().__init__(
            base_url=base_url,
            api_key=api_key,
            timeout=timeout,
            name="nvidia",
            display_name="NVIDIA NIM",
            is_local=False,
            supported_capabilities={
                ModelCapability.TEXT_GENERATION,
                ModelCapability.STREAMING,
                ModelCapability.TOOL_CALLING,
                ModelCapability.STRUCTURED_OUTPUT,
                ModelCapability.CODE,
                ModelCapability.VISION,
            },
        )

    @staticmethod
    def infer_capabilities(model_name: str) -> List[ModelCapability]:
        lower = model_name.lower()
        caps = [
            ModelCapability.TEXT_GENERATION,
            ModelCapability.STREAMING,
            ModelCapability.TOOL_CALLING,
            ModelCapability.STRUCTURED_OUTPUT,
            ModelCapability.CODE,
        ]
        if any(tok in lower for tok in ("-vl", "vision", "omni")):
            caps.append(ModelCapability.VISION)
        return caps

    @staticmethod
    def infer_metadata(model_name: str) -> dict[str, Any]:
        lower = model_name.lower()
        return {
            "tier": "frontier" if "120b" in lower or "vl" in lower else "fast",
            "reasoning": False,
        }

    async def generate(
        self,
        prompt: str,
        model: str,
        temperature: float = 0.7,
        max_tokens: Optional[int] = None,
        **kwargs: Any,
    ) -> GenerationResult:
        if model.lower().startswith("nvidia/nemotron-") and "chat_template_kwargs" not in kwargs:
            kwargs["chat_template_kwargs"] = {"enable_thinking": False}
        return await super().generate(prompt=prompt, model=model, temperature=temperature, max_tokens=max_tokens, **kwargs)

    async def stream(
        self,
        prompt: str,
        model: str,
        temperature: float = 0.7,
        max_tokens: Optional[int] = None,
        **kwargs: Any,
    ) -> AsyncIterator[StreamChunk]:
        if model.lower().startswith("nvidia/nemotron-") and "chat_template_kwargs" not in kwargs:
            kwargs["chat_template_kwargs"] = {"enable_thinking": False}
        async for chunk in super().stream(prompt=prompt, model=model, temperature=temperature, max_tokens=max_tokens, **kwargs):
            yield chunk

    async def discover_models(self) -> List[ModelEntry]:
        """Discover verified NVIDIA NIM models."""
        return [
            ModelEntry(
                id=f"{self.name}:{name}",
                name=name,
                provider=self.name,
                capabilities=self.infer_capabilities(name),
                is_local=False,
                health=ModelHealth.HEALTHY,
                health_status=HealthStatus.AVAILABLE,
                context_window=131072,
                input_modalities=(
                    ["text", "image"]
                    if ModelCapability.VISION in self.infer_capabilities(name)
                    else ["text"]
                ),
                metadata_source="provider",
                metadata=self.infer_metadata(name),
            )
            for name in self.DEFAULT_MODELS
        ]


class DeepSeekProvider(OpenAICompatibleProvider):
    """DeepSeek cloud inference provider (OpenAI-compatible REST API)."""

    DEFAULT_MODELS = ("deepseek-flash", "deepseek-v4-pro", "deepseek-chat", "deepseek-reasoner")
    TIER_MODEL_MAP = {
        "flash": "deepseek-chat",
        "pro": "deepseek-reasoner",
    }

    def __init__(
        self,
        base_url: str = "https://api.deepseek.com/v1",
        api_key: Optional[str] = None,
        timeout: float = 60.0,
    ) -> None:
        super().__init__(
            base_url=base_url,
            api_key=api_key,
            timeout=timeout,
            name="deepseek",
            display_name="DeepSeek",
            is_local=False,
            supported_capabilities={
                ModelCapability.TEXT_GENERATION,
                ModelCapability.STREAMING,
                ModelCapability.TOOL_CALLING,
                ModelCapability.STRUCTURED_OUTPUT,
                ModelCapability.CODE,
            },
        )

    @classmethod
    def normalize_selected_model(cls, model_or_tier: Optional[str]) -> str:
        raw = (model_or_tier or "").strip()
        if not raw:
            return "deepseek-chat"
        mapped = cls.TIER_MODEL_MAP.get(raw.lower(), raw)
        return mapped if mapped in cls.DEFAULT_MODELS else "deepseek-chat"

    @staticmethod
    def infer_capabilities(model_name: str) -> List[ModelCapability]:
        return [
            ModelCapability.TEXT_GENERATION,
            ModelCapability.STREAMING,
            ModelCapability.TOOL_CALLING,
            ModelCapability.STRUCTURED_OUTPUT,
            ModelCapability.CODE,
        ]

    @staticmethod
    def infer_metadata(model_name: str) -> dict[str, Any]:
        lower = model_name.lower()
        is_pro = "reasoner" in lower or "r1" in lower
        return {
            "tier": "pro" if is_pro else "flash",
            "reasoning": is_pro,
            "fast_tier": not is_pro,
        }


class OmniRouteProvider(OpenAICompatibleProvider):
    """OmniRoute OpenAI-compatible gateway provider (non-local remote routing)."""

    DEFAULT_BASE_URL = "http://host.docker.internal:20128/v1"

    def __init__(
        self,
        base_url: Optional[str] = None,
        api_key: Optional[str] = None,
        timeout: float = 60.0,
    ) -> None:
        import os
        from sunday.core import config

        resolved_base_url = (
            base_url
            or os.environ.get("SUNDAY_OMNIROUTE_BASE_URL")
            or os.environ.get("OMNIROUTE_BASE_URL")
            or getattr(config.settings, "omniroute_base_url", "")
            or self.DEFAULT_BASE_URL
        ).rstrip("/")

        super().__init__(
            base_url=resolved_base_url,
            api_key=api_key,
            timeout=timeout,
            name="omniroute",
            display_name="OmniRoute",
            is_local=False,
        )


class GeminiProvider(OpenAICompatibleProvider):
    """Google Gemini OpenAI-compatible provider."""

    DEFAULT_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai"
    DEFAULT_MODELS = ("gemini-3.5-flash-lite", "gemini-3.5-flash", "gemini-2.5-flash", "gemini-2.5-pro")
    TIER_MODEL_MAP = {
        "flash": "gemini-3.5-flash-lite",
        "pro": "gemini-2.5-pro",
    }

    def __init__(
        self,
        base_url: Optional[str] = None,
        api_key: Optional[str] = None,
        timeout: float = 60.0,
    ) -> None:
        import os
        from sunday.core import config

        resolved_base_url = (
            base_url
            or os.environ.get("SUNDAY_GEMINI_BASE_URL")
            or os.environ.get("GEMINI_BASE_URL")
            or getattr(config.settings, "gemini_base_url", "")
            or self.DEFAULT_BASE_URL
        ).rstrip("/")

        super().__init__(
            base_url=resolved_base_url,
            api_key=api_key,
            timeout=timeout,
            name="gemini",
            display_name="Google Gemini",
            is_local=False,
            supported_capabilities={
                ModelCapability.TEXT_GENERATION,
                ModelCapability.STREAMING,
                ModelCapability.TOOL_CALLING,
                ModelCapability.STRUCTURED_OUTPUT,
                ModelCapability.CODE,
                ModelCapability.VISION,
            },
        )

    @classmethod
    def normalize_selected_model(cls, model_or_tier: Optional[str]) -> str:
        raw = (model_or_tier or "").strip()
        if not raw:
            return "gemini-3.5-flash-lite"
        if raw.startswith("models/"):
            raw = raw[len("models/"):]
        return cls.TIER_MODEL_MAP.get(raw.lower(), raw)

    @staticmethod
    def infer_capabilities(model_name: str) -> List[ModelCapability]:
        return [
            ModelCapability.TEXT_GENERATION,
            ModelCapability.STREAMING,
            ModelCapability.TOOL_CALLING,
            ModelCapability.STRUCTURED_OUTPUT,
            ModelCapability.CODE,
            ModelCapability.VISION,
        ]

    @staticmethod
    def infer_metadata(model_name: str) -> dict[str, Any]:
        lower = model_name.lower()
        is_pro = any(tok in lower for tok in ("pro", "carbon", "neon", "argon"))
        return {
            "tier": "pro" if is_pro else "flash",
            "reasoning": is_pro or "2.5" in lower or "thinking" in lower or "gemini-4" in lower,
            "fast_tier": "flash" in lower or "hydrogen" in lower or "lite" in lower,
        }

    async def list_models(self) -> List[str]:
        raw_names = await super().list_models()
        cleaned: List[str] = []
        for name in raw_names:
            norm = name[len("models/"):] if name.startswith("models/") else name
            lower = norm.lower()
            if not lower.startswith("gemini-"):
                continue
            if any(skip in lower for skip in ("embedding", "imagen", "veo", "tts", "aqa")):
                continue
            if norm not in cleaned:
                cleaned.append(norm)
        return cleaned

    async def discover_models(self) -> List[ModelEntry]:
        """Discover Gemini models from /v1/models and populate capability metadata."""
        names = await self.list_models()
        if not names:
            names = list(self.DEFAULT_MODELS)
        entries: List[ModelEntry] = []
        for name in names:
            caps = self.infer_capabilities(name)
            entries.append(
                ModelEntry(
                    id=f"{self.name}:{name}",
                    name=name,
                    provider=self.name,
                    capabilities=caps,
                    is_local=False,
                    health=ModelHealth.HEALTHY,
                    health_status=HealthStatus.AVAILABLE,
                    context_window=1048576,
                    input_modalities=["text", "image"],
                    metadata_source="provider",
                    metadata=self.infer_metadata(name),
                )
            )
        return entries


class SenseNovaProvider(OpenAICompatibleProvider):
    """SenseNova-Loop local inference provider (OpenAI-compatible REST API)."""

    DEFAULT_BASE_URL = "http://127.0.0.1:8008/v1"
    DEFAULT_MODELS = ("SenseNova-Loop-9B",)

    def __init__(
        self,
        base_url: Optional[str] = None,
        api_key: Optional[str] = "local-sensenova",
        timeout: float = 120.0,
    ) -> None:
        import os
        resolved_base_url = (
            base_url
            or os.environ.get("SUNDAY_SENSENOVA_BASE_URL")
            or os.environ.get("SENSENOVA_BASE_URL")
            or self.DEFAULT_BASE_URL
        ).rstrip("/")

        super().__init__(
            base_url=resolved_base_url,
            api_key=api_key,
            timeout=timeout,
            name="sensenova",
            display_name="SenseNova (Local)",
            is_local=True,
            supported_capabilities={
                ModelCapability.TEXT_GENERATION,
                ModelCapability.STREAMING,
                ModelCapability.STRUCTURED_OUTPUT,
                ModelCapability.CODE,
                ModelCapability.TOOL_CALLING,
            },
        )

    @classmethod
    def infer_capabilities(cls, model_name: str) -> List[ModelCapability]:
        return [
            ModelCapability.TEXT_GENERATION,
            ModelCapability.STREAMING,
            ModelCapability.STRUCTURED_OUTPUT,
            ModelCapability.CODE,
            ModelCapability.TOOL_CALLING,
        ]

    @classmethod
    def infer_metadata(cls, model_name: str) -> dict:
        return {
            "reasoning": True,
            "architecture": "looped_transformer",
            "quantization": "Q8_0",
        }

    @staticmethod
    def _strip_think_tags(text: str) -> str:
        """Remove leading <think>...</think> chain-of-thought blocks when final content is present."""
        if not text or "<think>" not in text:
            return text
        cleaned = re.sub(r"<think>[\s\S]*?</think>", "", text).strip()
        return cleaned if cleaned else text

    async def generate(
        self,
        prompt: str,
        model: str,
        temperature: float = 0.7,
        max_tokens: Optional[int] = None,
        **kwargs: Any,
    ) -> GenerationResult:
        """Generate completion with optional thinking-token suppression for fast interactive planning."""
        call_kwargs = dict(kwargs)
        enable_thinking = call_kwargs.pop("enable_thinking", None)
        if enable_thinking is False and "chat_template_kwargs" not in call_kwargs:
            call_kwargs["chat_template_kwargs"] = {"enable_thinking": False}
        res = await super().generate(
            prompt=prompt,
            model=model,
            temperature=temperature,
            max_tokens=max_tokens,
            **call_kwargs,
        )
        res.text = self._strip_think_tags(res.text)
        return res

    async def stream(
        self,
        prompt: str,
        model: str,
        temperature: float = 0.7,
        max_tokens: Optional[int] = None,
        **kwargs: Any,
    ) -> AsyncIterator[StreamChunk]:
        """Stream completion while forwarding thinking toggle and stripping leading <think> blocks."""
        call_kwargs = dict(kwargs)
        enable_thinking = call_kwargs.pop("enable_thinking", None)
        if enable_thinking is False and "chat_template_kwargs" not in call_kwargs:
            call_kwargs["chat_template_kwargs"] = {"enable_thinking": False}

        thinking_resolved = False
        in_think_block = False
        pending = ""

        async for chunk in super().stream(
            prompt=prompt,
            model=model,
            temperature=temperature,
            max_tokens=max_tokens,
            **call_kwargs,
        ):
            if thinking_resolved:
                yield chunk
                continue

            if chunk.text:
                pending += chunk.text
                if in_think_block:
                    if "</think>" in pending:
                        cleaned = re.sub(r"<think>[\s\S]*?</think>", "", pending).lstrip()
                        thinking_resolved = True
                        pending = ""
                        if cleaned or chunk.done:
                            yield StreamChunk(text=cleaned, done=chunk.done, metadata=chunk.metadata)
                    elif chunk.done:
                        cleaned = self._strip_think_tags(pending)
                        thinking_resolved = True
                        pending = ""
                        yield StreamChunk(text=cleaned, done=True, metadata=chunk.metadata)
                    continue

                stripped = pending.lstrip()
                if stripped.startswith("<think>"):
                    in_think_block = True
                    if "</think>" in pending:
                        cleaned = re.sub(r"<think>[\s\S]*?</think>", "", pending).lstrip()
                        thinking_resolved = True
                        pending = ""
                        if cleaned or chunk.done:
                            yield StreamChunk(text=cleaned, done=chunk.done, metadata=chunk.metadata)
                    elif chunk.done:
                        cleaned = self._strip_think_tags(pending)
                        thinking_resolved = True
                        pending = ""
                        yield StreamChunk(text=cleaned, done=True, metadata=chunk.metadata)
                    continue

                # Buffer only while leading whitespace/prefix could still become "<think>"
                if stripped and len(stripped) < 7 and "<think>".startswith(stripped):
                    if chunk.done:
                        thinking_resolved = True
                        out = pending
                        pending = ""
                        yield StreamChunk(text=out, done=True, metadata=chunk.metadata)
                    continue

                thinking_resolved = True
                out = pending
                pending = ""
                yield StreamChunk(text=out, done=chunk.done, metadata=chunk.metadata)
            elif chunk.done:
                cleaned = self._strip_think_tags(pending) if pending else ""
                thinking_resolved = True
                pending = ""
                yield StreamChunk(text=cleaned, done=True, metadata=chunk.metadata)

    async def discover_models(self) -> List[ModelEntry]:
        names = [n for n in await self.list_models() if n]
        if not names:
            return []
        entries: List[ModelEntry] = []
        for name in names:
            caps = self.infer_capabilities(name)
            entries.append(
                ModelEntry(
                    id=f"{self.name}:{name}",
                    name=name,
                    provider=self.name,
                    capabilities=caps,
                    is_local=True,
                    health=ModelHealth.HEALTHY,
                    health_status=HealthStatus.AVAILABLE,
                    context_window=8192,
                    input_modalities=["text"],
                    estimated_vram_mb=4200,
                    metadata_source="provider",
                    metadata=self.infer_metadata(name),
                )
            )
        return entries


class BonsaiLocalProvider(OpenAICompatibleProvider):
    """PrismML Ternary Bonsai 2.5 (27B) local inference provider via custom llama-server."""

    DEFAULT_BASE_URL = "http://127.0.0.1:11435/v1"
    DEFAULT_MODELS = ("bonsai-2.5-27b",)

    def __init__(
        self,
        base_url: Optional[str] = None,
        api_key: Optional[str] = "local-bonsai",
        timeout: float = 120.0,
    ) -> None:
        import os

        resolved_base_url = (
            base_url
            or os.environ.get("SUNDAY_BONSAI_BASE_URL")
            or self.DEFAULT_BASE_URL
        ).rstrip("/")

        super().__init__(
            base_url=resolved_base_url,
            api_key=api_key,
            timeout=timeout,
            name="bonsai_local",
            display_name="Bonsai 2.5 (PrismML)",
            is_local=True,
            supported_capabilities={
                ModelCapability.TEXT_GENERATION,
                ModelCapability.STREAMING,
                ModelCapability.CODE,
                ModelCapability.TOOL_CALLING,
                ModelCapability.STRUCTURED_OUTPUT,
            },
        )

    @classmethod
    def infer_capabilities(cls, model_name: str) -> List[ModelCapability]:
        return [
            ModelCapability.TEXT_GENERATION,
            ModelCapability.STREAMING,
            ModelCapability.CODE,
            ModelCapability.TOOL_CALLING,
            ModelCapability.STRUCTURED_OUTPUT,
        ]

    @classmethod
    def infer_metadata(cls, model_name: str) -> dict:
        return {
            "reasoning": True,
            "gui_grounding": False,
            "parameter_size": "26.9B",
            "quantization_level": "PQ2_0",
            "architecture": "qwen35_ternary",
        }

    @staticmethod
    def _normalize_thinking_kwargs(kwargs: dict[str, Any]) -> dict[str, Any]:
        call_kwargs = dict(kwargs)
        enable_thinking = call_kwargs.pop("enable_thinking", None)
        think = call_kwargs.pop("think", None)
        if (enable_thinking is False or think is False) and "chat_template_kwargs" not in call_kwargs:
            call_kwargs["chat_template_kwargs"] = {"enable_thinking": False}
        return call_kwargs

    async def generate(
        self,
        prompt: str,
        model: str,
        temperature: float = 0.7,
        max_tokens: Optional[int] = None,
        **kwargs: Any,
    ) -> GenerationResult:
        """Generate completion with optional thinking suppression for fast interactive turns."""
        call_kwargs = self._normalize_thinking_kwargs(kwargs)
        res = await super().generate(
            prompt=prompt,
            model=model,
            temperature=temperature,
            max_tokens=max_tokens,
            **call_kwargs,
        )
        res.text = SenseNovaProvider._strip_think_tags(res.text)
        return res

    async def stream(
        self,
        prompt: str,
        model: str,
        temperature: float = 0.7,
        max_tokens: Optional[int] = None,
        **kwargs: Any,
    ) -> AsyncIterator[StreamChunk]:
        """Stream completion while forwarding thinking toggle."""
        call_kwargs = self._normalize_thinking_kwargs(kwargs)
        async for chunk in super().stream(
            prompt=prompt,
            model=model,
            temperature=temperature,
            max_tokens=max_tokens,
            **call_kwargs,
        ):
            yield chunk

    async def health(self, model: Optional[str] = None) -> ProviderHealth:
        """Check PrismML llama-server availability; treat any loaded GGUF model as backing bonsai-2.5-27b."""
        result = await super().health(model=None)
        if not result.healthy:
            return result
        if model:
            models = await self.list_models()
            available = bool(models) and (
                model in models
                or model in self.DEFAULT_MODELS
                or any("sha256-103a11c94324029d8bae3f8152f30bba414730064cfb77438f8589db72e1aa85" in m for m in models)
            )
            return ProviderHealth(
                healthy=available,
                status=HealthStatus.AVAILABLE if available else HealthStatus.UNAVAILABLE,
                message=f"Model '{model}' {'available' if available else 'not found'}",
                details={"models": models[:10]},
            )
        return result

    async def discover_models(self) -> List[ModelEntry]:
        """Discover Bonsai 2.5 (27B) from the live PrismML llama-server."""
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                response = await client.get(f"{self.base_url}/models", headers=self._get_headers())
                response.raise_for_status()
                data = response.json().get("data", [])
        except Exception:
            return []
        if not data:
            return []
        first_meta = data[0].get("meta") if isinstance(data[0], dict) else {}
        n_ctx = int(first_meta.get("n_ctx") or 4096) if isinstance(first_meta, dict) else 4096
        return [
            ModelEntry(
                id="bonsai_local:bonsai-2.5-27b",
                name="bonsai-2.5-27b",
                provider="bonsai_local",
                capabilities=self.infer_capabilities("bonsai-2.5-27b"),
                is_local=True,
                health=ModelHealth.HEALTHY,
                health_status=HealthStatus.AVAILABLE,
                context_window=n_ctx,
                input_modalities=["text"],
                estimated_vram_mb=7500,
                metadata_source="provider",
                metadata=self.infer_metadata("bonsai-2.5-27b"),
            )
        ]


class VLLMProvider(OpenAICompatibleProvider):
    """Local OpenAI-compatible vLLM inference server adapter (OpenJarvis-inspired)."""

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:8001/v1",
        api_key: Optional[str] = None,
        timeout: float = 60.0,
    ) -> None:
        super().__init__(
            base_url=base_url,
            api_key=api_key,
            timeout=timeout,
            name="vllm",
            display_name="vLLM Local",
            is_local=True,
        )


class SGLangProvider(OpenAICompatibleProvider):
    """Local OpenAI-compatible SGLang inference server adapter (OpenJarvis-inspired)."""

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:30000/v1",
        api_key: Optional[str] = None,
        timeout: float = 60.0,
    ) -> None:
        super().__init__(
            base_url=base_url,
            api_key=api_key,
            timeout=timeout,
            name="sglang",
            display_name="SGLang Local",
            is_local=True,
        )


def validate_my_gpu_url(raw_url: str) -> str:
    """Validate and normalize a My GPU HTTPS endpoint URL to end with `/v1`."""
    from urllib.parse import urlparse

    cleaned = (raw_url or "").strip().rstrip("/")
    if not cleaned or any(ch.isspace() for ch in cleaned):
        raise ValueError("My GPU URL must be a valid https:// URL.")
    parsed = urlparse(cleaned)
    if parsed.scheme.lower() != "https" or not parsed.hostname:
        raise ValueError("My GPU URL must use https:// and include a valid host.")
    if parsed.username or parsed.password:
        raise ValueError("My GPU URL must not include embedded credentials.")
    path = parsed.path.rstrip("/")
    if not path.endswith("/v1"):
        path = f"{path}/v1" if path else "/v1"
    netloc = parsed.netloc
    return f"https://{netloc}{path}"


class MyGpuProvider(OpenAICompatibleProvider):
    """Private serverless GPU inference provider (Modal / OpenAI-compatible HTTPS).

    Passive health checks never send outbound HTTP requests so idle GPUs stay asleep.
    """

    DEFAULT_MODELS = ("brutal-ai/qwen3.8-27b-abliterated:q4km",)
    DEFAULT_TIMEOUT = 180.0

    def __init__(
        self,
        base_url: Optional[str] = None,
        api_key: Optional[str] = None,
        timeout: Optional[float] = None,
    ) -> None:
        import os

        if timeout is None:
            raw_timeout = os.environ.get("SUNDAY_MY_GPU_TIMEOUT", "").strip()
            try:
                resolved_timeout = max(30.0, float(raw_timeout)) if raw_timeout else self.DEFAULT_TIMEOUT
            except ValueError:
                resolved_timeout = self.DEFAULT_TIMEOUT
        else:
            resolved_timeout = max(30.0, float(timeout))

        self._explicit_base_url: Optional[str] = validate_my_gpu_url(base_url) if base_url else None
        super().__init__(
            base_url=self._explicit_base_url or "",
            api_key=api_key,
            timeout=resolved_timeout,
            name="my_gpu",
            display_name="My GPU",
            is_local=False,
            supported_capabilities={
                ModelCapability.TEXT_GENERATION,
                ModelCapability.STREAMING,
                ModelCapability.TOOL_CALLING,
                ModelCapability.STRUCTURED_OUTPUT,
                ModelCapability.CODE,
            },
        )

    @property
    def base_url(self) -> str:  # type: ignore[override]
        if self._explicit_base_url:
            return self._explicit_base_url
        stored = CredentialResolver.get_base_url(self.name)
        if not stored:
            return ""
        try:
            return validate_my_gpu_url(stored)
        except ValueError:
            return ""

    @base_url.setter
    def base_url(self, value: Optional[str]) -> None:  # type: ignore[override]
        cleaned = (value or "").strip()
        self._explicit_base_url = validate_my_gpu_url(cleaned) if cleaned else None

    def _client_timeout(self) -> Any:
        t_val = max(30.0, float(self.timeout)) if isinstance(self.timeout, (int, float)) else self.DEFAULT_TIMEOUT
        return httpx.Timeout(t_val, connect=min(30.0, t_val))

    def _require_configured_url(self) -> str:
        url = self.base_url
        if not url or not url.startswith("https://"):
            raise ProviderUnavailableError("My GPU HTTPS URL is not configured", self.name)
        return url

    async def generate(
        self,
        prompt: str,
        model: str,
        temperature: float = 0.7,
        max_tokens: Optional[int] = None,
        **kwargs: Any,
    ) -> GenerationResult:
        self._require_configured_url()
        return await super().generate(prompt, model, temperature=temperature, max_tokens=max_tokens, **kwargs)

    async def stream(
        self,
        prompt: str,
        model: str,
        temperature: float = 0.7,
        max_tokens: Optional[int] = None,
        **kwargs: Any,
    ) -> AsyncIterator[StreamChunk]:
        self._require_configured_url()
        async for chunk in super().stream(prompt, model, temperature=temperature, max_tokens=max_tokens, **kwargs):
            yield chunk

    async def health(self, model: Optional[str] = None) -> ProviderHealth:
        """Passive health check — never wakes the serverless GPU."""
        key = self._resolve_api_key()
        url = self.base_url
        if not url or not url.startswith("https://") or not key:
            return ProviderHealth(
                healthy=False,
                status=HealthStatus.AUTHENTICATION_FAILURE,
                message="My GPU URL or API key not configured",
            )
        return ProviderHealth(
            healthy=True,
            status=HealthStatus.AVAILABLE,
            message="Configured (on-demand GPU — sleeps when idle)",
            details={"passive_health": True, "wakes_gpu": False},
        )

    async def connect_probe(self) -> tuple[ProviderHealth, List[ModelEntry]]:
        """Explicit user-initiated Connect probe against /v1/models (allows cold-start timeout)."""
        url = self.base_url
        key = self._resolve_api_key()
        if not url or not url.startswith("https://"):
            return (
                ProviderHealth(
                    healthy=False,
                    status=HealthStatus.CONFIGURATION_ERROR,
                    message="My GPU URL must be a valid https:// URL.",
                ),
                [],
            )
        if not key:
            return (
                ProviderHealth(
                    healthy=False,
                    status=HealthStatus.AUTHENTICATION_FAILURE,
                    message="API key not configured",
                ),
                [],
            )

        headers = self._get_headers(api_key_override=key)
        try:
            async with httpx.AsyncClient(timeout=self._client_timeout()) as client:
                response = await client.get(f"{url}/models", headers=headers)
                if _is_auth_error_response(response.status_code, response.text):
                    return (
                        ProviderHealth(
                            healthy=False,
                            status=HealthStatus.AUTHENTICATION_FAILURE,
                            message="Authentication failed (invalid API key)",
                        ),
                        [],
                    )
                if response.status_code == 429:
                    return (
                        ProviderHealth(
                            healthy=False,
                            status=HealthStatus.RATE_LIMITED,
                            message="Rate limit exceeded on My GPU",
                        ),
                        [],
                    )
                response.raise_for_status()
                payload = response.json()
                raw_models = payload.get("data", []) if isinstance(payload, dict) else []
                model_ids = [
                    str(item.get("id")).strip()
                    for item in raw_models
                    if isinstance(item, dict) and isinstance(item.get("id"), str) and item.get("id").strip()
                ]
                if not model_ids:
                    model_ids = list(self.DEFAULT_MODELS)

                entries = [
                    ModelEntry(
                        id=f"my_gpu:{mid}",
                        name=mid,
                        provider="my_gpu",
                        capabilities=self.infer_capabilities(mid),
                        is_local=False,
                        health=ModelHealth.HEALTHY,
                        health_status=HealthStatus.AVAILABLE,
                        context_window=65536,
                        input_modalities=["text"],
                        metadata_source="provider",
                        metadata=self.infer_metadata(mid),
                    )
                    for mid in model_ids
                ]
                return (
                    ProviderHealth(
                        healthy=True,
                        status=HealthStatus.AVAILABLE,
                        message=f"Connected to My GPU ({len(entries)} model{'s' if len(entries) != 1 else ''})",
                        details={"models": model_ids[:20]},
                    ),
                    entries,
                )
        except httpx.ConnectError:
            return (
                ProviderHealth(
                    healthy=False,
                    status=HealthStatus.UNAVAILABLE,
                    message=f"Cannot reach {url}: connection refused",
                ),
                [],
            )
        except httpx.TimeoutException:
            return (
                ProviderHealth(
                    healthy=False,
                    status=HealthStatus.UNAVAILABLE,
                    message="Timed out waiting for My GPU to start",
                ),
                [],
            )
        except Exception as exc:
            return (
                ProviderHealth(
                    healthy=False,
                    status=HealthStatus.UNAVAILABLE,
                    message=redact_secrets(str(exc)) or "Failed to connect to My GPU",
                ),
                [],
            )

    @staticmethod
    def infer_capabilities(model_name: str) -> List[ModelCapability]:
        return [
            ModelCapability.TEXT_GENERATION,
            ModelCapability.STREAMING,
            ModelCapability.TOOL_CALLING,
            ModelCapability.STRUCTURED_OUTPUT,
            ModelCapability.CODE,
        ]

    @staticmethod
    def infer_metadata(model_name: str) -> dict[str, Any]:
        lower = model_name.lower()
        is_reasoning = "r1" in lower or "reason" in lower
        return {
            "tier": "pro" if is_reasoning else "standard",
            "reasoning": is_reasoning,
            "fast_tier": False,
        }



