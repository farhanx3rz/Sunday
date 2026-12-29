"""Ollama local inference provider adapter."""

import asyncio
import json
import logging
import os
from typing import Any, AsyncIterator, Dict, List, Optional, Set

import httpx
from pydantic import BaseModel, Field

from sunday.core.audit import redact_secrets
from ..model_catalog import HealthStatus, ModelCapability, ModelEntry, ModelHealth
from ..types import GenerationResult, StreamChunk
from .base import (
    CapabilityNotSupportedError,
    ProviderAdapter,
    ProviderError,
    ProviderHealth,
    ProviderUnavailableError,
    TimeoutError,
)

logger = logging.getLogger("sunday.intelligence.ollama")

# Model families bundled in HuggingFace/GGUF caches that Ollama's runtime cannot load.
UNSUPPORTED_OLLAMA_FAMILIES: frozenset[str] = frozenset({"sensenova_loop"})


def _build_ollama_http_error(status_code: int, body_text: str, model: str) -> ProviderError:
    """Convert an HTTP >= 400 response from Ollama into a diagnostic ProviderError."""
    err_detail = (body_text or "").strip()
    if err_detail:
        try:
            parsed = json.loads(err_detail)
            if isinstance(parsed, dict) and parsed.get("error"):
                err_detail = str(parsed["error"])
        except Exception as exc:
            logger.debug("Ignored error in _build_ollama_http_error: %s", exc)
    lower_err = err_detail.lower()
    non_retryable = any(
        tok in lower_err for tok in ("unknown model architecture", "not found", "unsupported")
    )
    msg = f"Ollama HTTP {status_code} ({model}): {err_detail or 'request failed'}"
    return ProviderError(redact_secrets(msg), "ollama", retryable=not non_retryable)


class OllamaModelProfile(BaseModel):
    """Model-specific sampling, context, and capability profile for Ollama models."""

    temperature: float = Field(default=0.7, ge=0.0, le=2.0)
    top_p: float = Field(default=0.9, ge=0.0, le=1.0)
    repeat_penalty: float = Field(default=1.1, ge=0.5, le=2.0)
    num_ctx: int = Field(default=8192, ge=512)
    num_predict: Optional[int] = Field(default=2048, ge=1)
    supports_tool_calling: bool = True
    supports_structured_output: bool = True
    supports_streaming: bool = True
    disable_thinking: bool = False


DEFAULT_OLLAMA_PROFILES: Dict[str, OllamaModelProfile] = {
    "qwen3:4b": OllamaModelProfile(
        temperature=0.6,
        top_p=0.9,
        repeat_penalty=1.08,
        num_ctx=4096,
        num_predict=1024,
        supports_tool_calling=True,
        supports_structured_output=True,
        supports_streaming=True,
        disable_thinking=True,
    ),
    "qwen3": OllamaModelProfile(
        temperature=0.6,
        top_p=0.9,
        repeat_penalty=1.08,
        num_ctx=16384,
        num_predict=2048,
        supports_tool_calling=True,
        supports_structured_output=True,
        supports_streaming=True,
        disable_thinking=True,
    ),
    "devstral": OllamaModelProfile(
        temperature=0.2,
        top_p=0.95,
        repeat_penalty=1.05,
        num_ctx=32768,
        num_predict=4096,
        supports_tool_calling=True,
        supports_structured_output=True,
        supports_streaming=True,
        disable_thinking=False,
    ),
    "ui-tars": OllamaModelProfile(
        temperature=0.1,
        top_p=0.9,
        repeat_penalty=1.1,
        num_ctx=8192,
        num_predict=1024,
        supports_tool_calling=False,
        supports_structured_output=False,
        supports_streaming=True,
        disable_thinking=False,
    ),
    "llama": OllamaModelProfile(
        temperature=0.6,
        top_p=0.9,
        repeat_penalty=1.1,
        num_ctx=8192,
        num_predict=2048,
        supports_tool_calling=True,
        supports_structured_output=True,
        supports_streaming=True,
        disable_thinking=False,
    ),
    "bonsai": OllamaModelProfile(
        temperature=0.4,
        top_p=0.9,
        repeat_penalty=1.08,
        num_ctx=16384,
        num_predict=2048,
        supports_tool_calling=True,
        supports_structured_output=True,
        supports_streaming=True,
        disable_thinking=True,
    ),
    "default": OllamaModelProfile(),
}


def _clean_ollama_images(images: Any) -> list[str]:
    """Normalize base64 image payloads for Ollama's /api/generate `images` field."""
    if not images:
        return []
    cleaned: list[str] = []
    for img in images:
        if not isinstance(img, str) or not img.strip():
            continue
        raw = img.strip()
        if raw.startswith("data:") and "," in raw:
            raw = raw.split(",", 1)[1]
        cleaned.append(raw)
    return cleaned


class OllamaProvider(ProviderAdapter):
    """Ollama local inference provider adapter."""

    def __init__(
        self,
        base_url: Optional[str] = None,
        timeout: float = 120.0,
        supported_capabilities: Optional[Set[ModelCapability]] = None,
        model_profiles: Optional[Dict[str, OllamaModelProfile]] = None,
    ) -> None:
        from sunday.core import config

        resolved_base_url = (
            base_url
            or os.environ.get("SUNDAY_OLLAMA_BASE_URL")
            or os.environ.get("OLLAMA_BASE_URL")
            or getattr(config.settings, "ollama_base_url", "")
            or "http://127.0.0.1:11434"
        ).rstrip("/")
        caps = supported_capabilities or {
            ModelCapability.TEXT_GENERATION,
            ModelCapability.STREAMING,
            ModelCapability.VISION,
            ModelCapability.CODE,
            ModelCapability.EMBEDDING,
            ModelCapability.STRUCTURED_OUTPUT,
            ModelCapability.TOOL_CALLING,
        }
        super().__init__(
            name="ollama",
            display_name="Ollama (Local)",
            base_url=resolved_base_url,
            timeout=timeout,
            is_local=True,
            supported_capabilities=caps,
        )
        self.model_profiles: Dict[str, OllamaModelProfile] = dict(DEFAULT_OLLAMA_PROFILES)
        env_profiles = os.environ.get("SUNDAY_OLLAMA_PROFILES_JSON", "").strip()
        if env_profiles:
            try:
                parsed = json.loads(env_profiles)
                if isinstance(parsed, dict):
                    for key, val in parsed.items():
                        if isinstance(val, dict):
                            self.model_profiles[str(key).lower()] = OllamaModelProfile.model_validate(val)
            except Exception as exc:
                logger.debug("Ignored error in __init__: %s", exc)
        if model_profiles:
            for key, prof in model_profiles.items():
                self.model_profiles[key.lower()] = prof
        self._active_model: Optional[str] = None

    @staticmethod
    def _is_embedding_model_name(model: str) -> bool:
        low = (model or "").lower()
        return any(tok in low for tok in ("embed", "nomic-embed", "bge-", "mxbai-embed", "all-minilm", "snowflake-arctic-embed"))

    @staticmethod
    def _should_enforce_single_model() -> bool:
        """Keep at most one heavy local model resident when host RAM is constrained (<= 24 GB)."""
        env_val = os.environ.get("SUNDAY_OLLAMA_SINGLE_MODEL_MODE", "").strip().lower()
        if env_val in {"0", "false", "no", "off"}:
            return False
        if env_val in {"1", "true", "yes", "on"}:
            return True
        try:
            import psutil

            return (psutil.virtual_memory().total / (1024 ** 3)) <= 24.0
        except Exception:
            return True

    async def _maybe_unload_previous_model(self, client: httpx.AsyncClient, next_model: str) -> None:
        """Explicitly unload the previous heavy Ollama model before loading a different one."""
        if not next_model or self._is_embedding_model_name(next_model):
            return
        if not self._should_enforce_single_model():
            return
        prev = self._active_model
        if prev and prev != next_model and not self._is_embedding_model_name(prev):
            try:
                await client.post(
                    f"{self.base_url}/api/generate",
                    json={"model": prev, "keep_alive": 0},
                    timeout=5.0,
                )
            except Exception as exc:
                logger.debug("Non-fatal unload error for previous Ollama model '%s': %s", prev, exc)
            self._active_model = None

    def _record_active_model(self, model: str, keep_alive: Any = None) -> None:
        if not model or self._is_embedding_model_name(model):
            return
        if str(keep_alive) in {"0", "0s"} or keep_alive == 0:
            if self._active_model == model:
                self._active_model = None
        else:
            self._active_model = model

    def get_model_profile(self, model: str) -> OllamaModelProfile:
        """Resolve the configuration profile for a given Ollama model name."""
        lower = (model or "").strip().lower()
        if lower in self.model_profiles:
            return self.model_profiles[lower]
        for prefix, prof in self.model_profiles.items():
            if prefix != "default" and prefix in lower:
                return prof
        return self.model_profiles["default"]

    def _build_payload(
        self,
        *,
        prompt: str,
        model: str,
        stream: bool,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        kwargs: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Build an Ollama /api/chat or /api/generate payload with model-specific profile & workarounds."""
        profile = self.get_model_profile(model)
        images = _clean_ollama_images(kwargs.pop("images", None))
        raw_messages = kwargs.pop("messages", None)
        kwargs.pop("hints", None)
        kwargs.pop("task_id", None)

        resolved_num_ctx = kwargs.pop("num_ctx", None)
        if resolved_num_ctx is None:
            env_sunday_ctx = os.environ.get("SUNDAY_OLLAMA_NUM_CTX", "").strip()
            if env_sunday_ctx:
                try:
                    parsed_ctx = int(env_sunday_ctx)
                    if parsed_ctx > 0:
                        resolved_num_ctx = parsed_ctx
                except ValueError:
                    pass
        if resolved_num_ctx is None:
            resolved_num_ctx = profile.num_ctx

        options: Dict[str, Any] = {
            "temperature": temperature if temperature is not None else profile.temperature,
            "top_p": kwargs.pop("top_p", profile.top_p),
            "repeat_penalty": kwargs.pop("repeat_penalty", profile.repeat_penalty),
            "num_ctx": resolved_num_ctx,
        }
        effective_max_tokens = max_tokens if max_tokens is not None else profile.num_predict
        if effective_max_tokens is not None:
            options["num_predict"] = effective_max_tokens

        ollama_msgs: list[dict[str, Any]] = []
        if isinstance(raw_messages, list) and raw_messages:
            for m in raw_messages:
                if not isinstance(m, dict):
                    continue
                role = str(m.get("role") or "").strip().lower()
                content = m.get("content")
                if role in {"system", "user", "assistant"} and isinstance(content, str):
                    ollama_msgs.append({"role": role, "content": content})

        use_chat = bool(ollama_msgs)
        if use_chat:
            if images:
                last_user = next((m for m in reversed(ollama_msgs) if m["role"] == "user"), None)
                if last_user is not None:
                    last_user["images"] = images
                else:
                    ollama_msgs.append({"role": "user", "content": prompt, "images": images})
            payload: Dict[str, Any] = {
                "model": model,
                "messages": ollama_msgs,
                "stream": stream,
                "options": options,
            }
        else:
            payload = {
                "model": model,
                "prompt": prompt,
                "stream": stream,
                "options": options,
            }
            if images:
                payload["images"] = images

        if not profile.supports_structured_output and kwargs.get("format") == "json":
            kwargs.pop("format", None)
        payload.update(kwargs)
        if profile.disable_thinking:
            payload.setdefault("think", False)
        lower_model = (model or "").lower()
        if ("ui-tars" in lower_model or "uitars" in lower_model) and "keep_alive" not in payload:
            payload["keep_alive"] = "0" if self._should_enforce_single_model() else "30s"
        return payload

    @staticmethod
    def infer_capabilities(name: str, declared_caps: Optional[List[str]] = None, family: str = "") -> List[ModelCapability]:
        """Infer model capabilities from Ollama tags metadata and model family/name."""
        lower_name = name.lower()
        lower_family = family.lower()
        declared = {str(c).lower() for c in (declared_caps or [])}
        is_gui_grounding = "ui-tars" in lower_name or "uitars" in lower_name

        if is_gui_grounding:
            caps: List[ModelCapability] = []
            if declared:
                if "vision" in declared:
                    caps.append(ModelCapability.VISION)
            else:
                caps.append(ModelCapability.VISION)
            caps.append(ModelCapability.STREAMING)
            return list(dict.fromkeys(caps))

        embedding_tokens = ("embed", "nomic-embed", "bge-", "mxbai-embed", "all-minilm", "snowflake-arctic-embed")
        if "embedding" in declared or any(tok in lower_name or tok in lower_family for tok in embedding_tokens):
            return [ModelCapability.EMBEDDING]

        caps = [ModelCapability.TEXT_GENERATION, ModelCapability.STREAMING]
        vision_tokens = (
            "vision",
            "llava",
            "ui-tars",
            "-vl",
            "vl-",
            "minicpm-v",
            "moondream",
            "pixtral",
            "bakllava",
            "qwen2.5vl",
            "qwen2-vl",
            "gemma3",
        )
        if declared:
            if "vision" in declared:
                caps.append(ModelCapability.VISION)
        elif any(tok in lower_name or tok in lower_family for tok in vision_tokens):
            caps.append(ModelCapability.VISION)
        if "tools" in declared or "devstral" in lower_name or "hermes" in lower_name or "qwen" in lower_name or "bonsai" in lower_name:
            caps.append(ModelCapability.TOOL_CALLING)
            caps.append(ModelCapability.STRUCTURED_OUTPUT)
        if "code" in lower_name or "coder" in lower_name or "devstral" in lower_name or "qwen" in lower_name or "bonsai" in lower_name:
            caps.append(ModelCapability.CODE)
        return list(dict.fromkeys(caps))

    @staticmethod
    def infer_metadata(name: str, declared_caps: Optional[List[str]] = None) -> dict[str, Any]:
        """Infer extended capability flags (e.g. reasoning) for local Ollama models."""
        lower_name = name.lower()
        declared = {str(c).lower() for c in (declared_caps or [])}
        is_gui_grounding = "ui-tars" in lower_name or "uitars" in lower_name
        is_reasoning = (
            "thinking" in declared
            or any(tok in lower_name for tok in ("qwen3", "bonsai", "deepseek-r1", "-r1", ":r1", "qwq", "reasoning", "think", "o1", "o3"))
        )
        return {"reasoning": is_reasoning, "gui_grounding": is_gui_grounding}

    async def generate(
        self,
        prompt: str,
        model: str,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        **kwargs: Any,
    ) -> GenerationResult:
        """Generate a completion using Ollama REST API."""
        try:
            payload = self._build_payload(
                prompt=prompt,
                model=model,
                stream=False,
                temperature=temperature,
                max_tokens=max_tokens,
                kwargs=kwargs,
            )
            use_chat = isinstance(payload.get("messages"), list)
            endpoint = "/api/chat" if use_chat else "/api/generate"
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                await self._maybe_unload_previous_model(client, model)
                max_attempts = 2
                response: Optional[httpx.Response] = None
                for attempt in range(max_attempts):
                    response = await client.post(f"{self.base_url}{endpoint}", json=payload)
                    if response.status_code < 400:
                        break
                    err = _build_ollama_http_error(response.status_code, response.text, model)
                    if attempt + 1 < max_attempts and response.status_code in {500, 502, 503} and err.retryable:
                        lower_msg = str(err).lower()
                        if response.status_code == 500:
                            opts = payload.get("options")
                            if any(
                                tok in lower_msg
                                for tok in ("model runner has unexpectedly stopped", "resource", "out of memory")
                            ):
                                if isinstance(opts, dict) and isinstance(opts.get("num_ctx"), int) and opts["num_ctx"] > 4096:
                                    opts["num_ctx"] = 4096
                            elif "repeat" in lower_msg and isinstance(opts, dict):
                                # Break greedy token repeat loops cleanly before retrying
                                opts["repeat_penalty"] = max(float(opts.get("repeat_penalty") or 1.08), 1.2)
                                opts["temperature"] = max(float(opts.get("temperature") or 0.0), 0.15)
                        logger.warning(
                            "Transient Ollama HTTP %s for %s (%s); retrying once after 2.0s",
                            response.status_code,
                            model,
                            err,
                        )
                        await asyncio.sleep(2.0)
                        continue
                    raise err
                assert response is not None
                response.raise_for_status()
                self._record_active_model(model, payload.get("keep_alive"))
                data = response.json()
                prompt_tokens = int(data.get("prompt_eval_count") or 0)
                completion_tokens = int(data.get("eval_count") or 0)
                total_tokens = prompt_tokens + completion_tokens
                out_text = (
                    (data.get("message") or {}).get("content", "")
                    if use_chat
                    else data.get("response", "")
                )
                return GenerationResult(
                    text=out_text,
                    model=model,
                    provider="ollama",
                    usage={
                        "prompt_tokens": prompt_tokens,
                        "completion_tokens": completion_tokens,
                        "total_tokens": total_tokens,
                    },
                    metadata={
                        "done": data.get("done", True),
                        "finish_reason": data.get("done_reason"),
                        "total_duration": data.get("total_duration", 0),
                        "load_duration": data.get("load_duration", 0),
                        "prompt_eval_duration": data.get("prompt_eval_duration", 0),
                        "eval_duration": data.get("eval_duration", 0),
                    },
                )
        except httpx.ConnectError as exc:
            raise ProviderUnavailableError(f"Cannot connect to Ollama at {self.base_url}: {exc}", "ollama") from exc
        except httpx.TimeoutException as exc:
            raise TimeoutError(f"Ollama generation timed out after {self.timeout}s", "ollama") from exc
        except httpx.HTTPError as exc:
            raise ProviderError(redact_secrets(str(exc)), "ollama", retryable=True) from exc

    async def stream(
        self,
        prompt: str,
        model: str,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        **kwargs: Any,
    ) -> AsyncIterator[StreamChunk]:
        """Stream completion tokens from Ollama."""
        payload = self._build_payload(
            prompt=prompt,
            model=model,
            stream=True,
            temperature=temperature,
            max_tokens=max_tokens,
            kwargs=kwargs,
        )
        use_chat = isinstance(payload.get("messages"), list)
        endpoint = "/api/chat" if use_chat else "/api/generate"

        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                await self._maybe_unload_previous_model(client, model)
                async with client.stream("POST", f"{self.base_url}{endpoint}", json=payload) as response:
                    if response.status_code >= 400:
                        body_text = (await response.aread()).decode("utf-8", errors="replace")
                        raise _build_ollama_http_error(response.status_code, body_text, model)
                    response.raise_for_status()
                    self._record_active_model(model, payload.get("keep_alive"))
                    async for line in response.aiter_lines():
                        if not line or not line.strip():
                            continue
                        chunk_data = json.loads(line)
                        chunk_text = (
                            (chunk_data.get("message") or {}).get("content", "")
                            if use_chat
                            else chunk_data.get("response", "")
                        )
                        yield StreamChunk(
                            text=chunk_text,
                            done=chunk_data.get("done", False),
                            metadata={"model": chunk_data.get("model", model)},
                        )
        except httpx.ConnectError as exc:
            raise ProviderUnavailableError(f"Cannot connect to Ollama at {self.base_url}: {exc}", "ollama") from exc
        except httpx.TimeoutException as exc:
            raise TimeoutError(f"Ollama streaming timed out after {self.timeout}s", "ollama") from exc
        except httpx.HTTPError as exc:
            raise ProviderError(redact_secrets(str(exc)), "ollama", retryable=True) from exc

    async def embed(
        self,
        texts: List[str],
        model: Optional[str] = None,
        **kwargs: Any,
    ) -> List[List[float]]:
        """Generate dense vector embeddings using Ollama's /api/embed endpoint."""
        if not texts:
            return []
        target_model = model or "nomic-embed-text:latest"
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                resp = await client.post(
                    f"{self.base_url}/api/embed",
                    json={"model": target_model, "input": texts},
                )
                if resp.status_code == 200:
                    data = resp.json()
                    embeddings = data.get("embeddings", [])
                    if embeddings and len(embeddings) == len(texts):
                        return embeddings
                # If caller passed a non-embedding generation model (e.g. qwen3.5-9b) and it returned 400/501,
                # automatically fall back to the dedicated local embedding model (nomic-embed-text:latest)
                # only when model was not explicitly pinned to a non-default embedding test.
                if model is None and target_model != "nomic-embed-text":
                    resp2 = await client.post(
                        f"{self.base_url}/api/embed",
                        json={"model": "nomic-embed-text", "input": texts},
                    )
                    if resp2.status_code == 200:
                        embeddings = resp2.json().get("embeddings", [])
                        if embeddings and len(embeddings) == len(texts):
                            return embeddings
                resp.raise_for_status()
                raise ProviderError(
                    f"Ollama /api/embed returned invalid embeddings payload for model '{target_model}'",
                    "ollama",
                )
        except httpx.ConnectError as exc:
            raise ProviderUnavailableError(
                f"Cannot connect to Ollama embedding service at {self.base_url}: {exc}",
                "ollama",
            ) from exc
        except httpx.TimeoutException as exc:
            raise TimeoutError(f"Ollama embedding timed out after {self.timeout}s", "ollama") from exc
        except httpx.HTTPStatusError as exc:
            raise CapabilityNotSupportedError(
                f"Model '{target_model}' does not support embeddings at {self.base_url}/api/embed (HTTP {exc.response.status_code}): {exc.response.text}",
                "ollama",
            ) from exc
        except httpx.HTTPError as exc:
            raise ProviderError(redact_secrets(str(exc)), "ollama", retryable=True) from exc

    async def health(self, model: Optional[str] = None) -> ProviderHealth:
        """Check Ollama availability via lightweight /api/tags call."""
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                response = await client.get(f"{self.base_url}/api/tags")
                response.raise_for_status()
                data = response.json()
                models = [m.get("name", "") for m in data.get("models", [])]

                if model:
                    available = model in models or any(model in m for m in models)
                    return ProviderHealth(
                        healthy=available,
                        status=HealthStatus.AVAILABLE if available else HealthStatus.UNAVAILABLE,
                        message=f"Model '{model}' {'available' if available else 'not found in local Ollama'}",
                        details={"models": models},
                    )

                return ProviderHealth(
                    healthy=True,
                    status=HealthStatus.AVAILABLE,
                    message=f"Ollama running with {len(models)} local models",
                    details={"models": models},
                )
        except httpx.ConnectError:
            return ProviderHealth(
                healthy=False,
                status=HealthStatus.UNAVAILABLE,
                message=f"Ollama daemon not reachable at {self.base_url}",
            )
        except httpx.TimeoutException:
            return ProviderHealth(
                healthy=False,
                status=HealthStatus.UNAVAILABLE,
                message="Ollama health check timed out",
            )
        except Exception as exc:
            return ProviderHealth(
                healthy=False,
                status=HealthStatus.UNAVAILABLE,
                message=redact_secrets(str(exc)),
            )

    async def list_models(self) -> List[str]:
        """List local Ollama models."""
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                response = await client.get(f"{self.base_url}/api/tags")
                response.raise_for_status()
                return [m.get("name", "") for m in response.json().get("models", [])]
        except Exception:
            return []

    async def discover_models(self) -> List[ModelEntry]:
        """Discover models with parameter size and family metadata from Ollama."""
        entries: List[ModelEntry] = []
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                response = await client.get(f"{self.base_url}/api/tags")
                response.raise_for_status()
                models_data = response.json().get("models", [])

                for m in models_data:
                    name = m.get("name", "")
                    details = m.get("details", {})
                    declared_caps = m.get("capabilities", [])
                    param_size = details.get("parameter_size", "")
                    context_len = details.get("context_length")

                    # Rough estimation of VRAM requirements based on parameter size or model size
                    est_vram = None
                    p_lower = param_size.lower()
                    if "70b" in p_lower:
                        est_vram = 35000
                    elif "32b" in p_lower:
                        est_vram = 20000
                    elif "24b" in p_lower or "24.0b" in p_lower:
                        est_vram = 14000
                    elif "13b" in p_lower or "14b" in p_lower:
                        est_vram = 9000
                    elif "7b" in p_lower or "8b" in p_lower:
                        est_vram = 5500
                    elif any(tok in p_lower for tok in ("3b", "3.0b", "4b", "4.0b")):
                        est_vram = 3000
                    elif m.get("size"):
                        # Model size in bytes converted to MB with 15% buffer
                        est_vram = int((m["size"] / (1024 * 1024)) * 1.15)

                    family = str(details.get("family", "")).strip()
                    family_lower = family.lower()
                    families_lower = {
                        str(f).strip().lower() for f in (details.get("families") or []) if f
                    }
                    quant_level = str(details.get("quantization_level", "")).strip()
                    lower_name = name.lower()
                    is_unsupported_bonsai = "ternary-bonsai" in lower_name or (
                        "bonsai" in lower_name and (not quant_level or quant_level.lower() == "unknown")
                    )
                    if (
                        family_lower in UNSUPPORTED_OLLAMA_FAMILIES
                        or (families_lower & UNSUPPORTED_OLLAMA_FAMILIES)
                        or is_unsupported_bonsai
                    ):
                        logger.debug(
                            "Skipping Ollama model '%s' unsupported by Ollama runtime (family=%r, quant=%r)",
                            name,
                            family_lower or sorted(families_lower),
                            quant_level,
                        )
                        continue
                    caps = self.infer_capabilities(name, declared_caps=declared_caps, family=family)
                    meta = self.infer_metadata(name, declared_caps=declared_caps)
                    modalities = ["text", "image"] if ModelCapability.VISION in caps else ["text"]

                    entries.append(
                        ModelEntry(
                            id=f"ollama:{name}",
                            name=name,
                            provider="ollama",
                            capabilities=caps,
                            is_local=True,
                            health=ModelHealth.HEALTHY,
                            health_status=HealthStatus.AVAILABLE,
                            context_window=context_len,
                            input_modalities=modalities,
                            estimated_vram_mb=est_vram,
                            metadata_source="provider",
                            metadata={
                                "parameter_size": param_size,
                                "quantization_level": details.get("quantization_level", ""),
                                "family": family,
                                "declared_capabilities": declared_caps,
                                **meta,
                            },
                        )
                    )
        except Exception as exc:
            logger.debug("Ignored error in discover_models: %s", exc)
        return entries
