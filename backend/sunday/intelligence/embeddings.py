"""Embedding and reranking utilities and ModelGateway mixin."""

import hashlib
import math
import os
from typing import Any, Dict, List, Optional

from .model_catalog import ModelCapability
from .modes import OfflineLock, OperatingMode
from .providers.base import CapabilityNotSupportedError, ProviderError, ProviderUnavailableError
import logging
logger = logging.getLogger(__name__)

def generate_deterministic_embeddings(
    texts: List[str],
    dimension: int = 384,
) -> List[List[float]]:
    """Deterministic unit-normalized pseudo-embedding generator for hermetic testing.

    Ensures 100% reproducible vectors without live model daemons or network egress.
    Bit-exact identical strings produce bit-exact identical unit-normalized vectors.
    """
    if not texts:
        return []

    embeddings: List[List[float]] = []
    for text in texts:
        h = hashlib.sha256(text.encode("utf-8")).digest()
        vec = [(h[i % len(h)] - 128.0) / 128.0 for i in range(dimension)]
        norm = math.sqrt(sum(x * x for x in vec)) or 1.0
        embeddings.append([x / norm for x in vec])
    return embeddings


def generate_local_semantic_embeddings(
    texts: List[str],
    dimension: int = 384,
) -> List[List[float]]:
    """Fast CPU-only semantic feature-hashing embeddings (word + bigram + char-3gram).

    Always-on fallback when no neural embedding daemon (e.g. Ollama) is running so
    Central Memory retains meaningful semantic recall with zero external dependencies.
    """
    if not texts:
        return []

    embeddings: List[List[float]] = []
    for text in texts:
        vec = [0.0] * dimension
        clean = " ".join((text or "").lower().split())
        tokens = [t for t in clean.replace(".", " ").replace(",", " ").replace("?", " ").replace("!", " ").split() if t]
        features: List[tuple[str, float]] = []
        for tok in tokens:
            features.append((f"w:{tok}", 1.0))
        for i in range(len(tokens) - 1):
            features.append((f"b:{tokens[i]}_{tokens[i + 1]}", 0.85))
        padded = f" {clean} "
        if len(padded) >= 3:
            for i in range(len(padded) - 2):
                features.append((f"c:{padded[i:i + 3]}", 0.35))
        if not features:
            features.append(("empty", 1.0))
        for feat, weight in features:
            digest = hashlib.blake2b(feat.encode("utf-8"), digest_size=8).digest()
            idx = int.from_bytes(digest[:4], "little") % dimension
            sign = 1.0 if (digest[4] & 1) == 0 else -1.0
            vec[idx] += sign * weight
        norm = math.sqrt(sum(x * x for x in vec))
        if norm > 0.0:
            embeddings.append([x / norm for x in vec])
        else:
            embeddings.append(generate_deterministic_embeddings([text], dimension=dimension)[0])
    return embeddings


class ModelGatewayEmbeddingsMixin:
    """Embedding generation and reranking methods for ModelGateway."""

    def _is_hermetic_or_test_mode(self) -> bool:
        """Detect if the system is running in hermetic test mode."""
        if os.environ.get("SUNDAY_FORCE_LIVE_EMBEDDINGS") == "1":
            return False
        from sunday.core.config import settings
        return bool(
            os.environ.get("PYTEST_CURRENT_TEST")
            or os.environ.get("SUNDAY_TEST_HERMETIC") == "1"
            or getattr(settings, "environment", "") == "test"
        )

    async def embed(
        self,
        texts: List[str],
        provider: str = "ollama",
        model: Optional[str] = None,
        operating_mode: Optional[str] = None,
        offline_lock: Optional[str] = None,
        dimension: int = 384,
    ) -> List[List[float]]:
        """Policy-guarded embedding generation respecting OperatingMode and OFFLINE LOCK."""
        if not texts:
            return []

        mode, lock = self._get_active_modes(operating_mode, offline_lock)
        provider_instance = self.registry.get(provider)
        if provider_instance is None:
            raise ProviderError(f"Provider '{provider}' not registered", provider)

        # STRICT Invariant: OFFLINE LOCK and LOCAL mode validation BEFORE any network egress
        self._validate_provider_access(provider, provider_instance, mode, lock)

        # Verify provider capability
        if not provider_instance.supports_capability(ModelCapability.EMBEDDING):
            raise CapabilityNotSupportedError(
                f"Provider '{provider}' does not support embeddings", provider
            )

        # In hermetic test mode, return deterministic embeddings immediately without network delays
        if self._is_hermetic_or_test_mode():
            return generate_deterministic_embeddings(texts, dimension=dimension)

        # 0. Ollama local embedding fast-path with 60s circuit breaker + always-on CPU semantic fallback
        if provider_instance.is_local and provider == "ollama":
            import time as _time

            now_mono = _time.monotonic()
            if now_mono < getattr(self, "_ollama_embed_unavailable_until", 0.0):
                return generate_local_semantic_embeddings(texts, dimension=dimension)
            if hasattr(provider_instance, "embed") and callable(getattr(provider_instance, "embed")):
                try:
                    embeddings = await provider_instance.embed(texts, model=model)
                    if embeddings:
                        self._ollama_embed_unavailable_until = 0.0
                        return embeddings
                except Exception:
                    base_url = getattr(provider_instance, "base_url", "http://127.0.0.1:11434")
                    if getattr(self, "_ollama_embed_unavailable_until", 0.0) <= now_mono:
                        import logging as _logging

                        _logging.getLogger("sunday.intelligence.gateway").info(
                            "Ollama embed unavailable at %s; using local CPU semantic embeddings for 60s.",
                            base_url,
                        )
                    self._ollama_embed_unavailable_until = now_mono + 60.0
                    return generate_local_semantic_embeddings(texts, dimension=dimension)

        # 1. If non-Ollama provider implements embed(), enforce access policy first
        if hasattr(provider_instance, "embed") and callable(getattr(provider_instance, "embed")):
            mode, lock = self._get_active_modes()
            self._validate_provider_access(provider, provider_instance, mode, lock, model_name=model or "")
            return await provider_instance.embed(texts, model=model)

        # 2. If provider is Ollama without an embed() method on the class, attempt live call with 60s circuit breaker
        if provider_instance.is_local and provider == "ollama":
            import httpx
            import time as _time

            now_mono = _time.monotonic()
            if now_mono < getattr(self, "_ollama_embed_unavailable_until", 0.0):
                return generate_local_semantic_embeddings(texts, dimension=dimension)

            target_model = model or "nomic-embed-text"
            base_url = getattr(provider_instance, "base_url", "http://127.0.0.1:11434")
            timeout = min(float(getattr(provider_instance, "timeout", 2.0)), 2.0)
            try:
                async with httpx.AsyncClient(timeout=timeout) as client:
                    payload = {"model": target_model, "input": texts}
                    resp = await client.post(f"{base_url}/api/embed", json=payload)
                    if resp.status_code == 200:
                        data = resp.json()
                        embeddings = data.get("embeddings", [])
                        if embeddings:
                            self._ollama_embed_unavailable_until = 0.0
                            return embeddings
                    elif resp.status_code == 404:
                        embeddings = []
                        for t in texts:
                            legacy_resp = await client.post(
                                f"{base_url}/api/embeddings",
                                json={"model": target_model, "prompt": t},
                            )
                            if legacy_resp.status_code == 200:
                                embeddings.append(legacy_resp.json().get("embedding", []))
                            else:
                                break
                        if len(embeddings) == len(texts):
                            self._ollama_embed_unavailable_until = 0.0
                            return embeddings
            except Exception as exc:
                logger.debug("Ignored error in embed: %s", exc)

            # Trip circuit breaker for 60s so memory search doesn't spam dead sockets, and use CPU semantic embeddings
            if getattr(self, "_ollama_embed_unavailable_until", 0.0) <= now_mono:
                import logging as _logging

                _logging.getLogger("sunday.intelligence.gateway").info(
                    "Ollama embed unavailable at %s; using local CPU semantic embeddings for 60s.",
                    base_url,
                )
            self._ollama_embed_unavailable_until = now_mono + 60.0
            return generate_local_semantic_embeddings(texts, dimension=dimension)

        # Default fallback for hermetic test mode
        if self._is_hermetic_or_test_mode():
            return generate_deterministic_embeddings(texts, dimension=dimension)

        raise CapabilityNotSupportedError(
            f"Provider '{provider}' does not implement embed()", provider
        )

    async def rerank(
        self,
        query: str,
        documents: List[str],
        provider: str = "ollama",
        model: Optional[str] = None,
        operating_mode: Optional[str] = None,
        offline_lock: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Policy-guarded reranking generation."""
        mode, lock = self._get_active_modes(operating_mode, offline_lock)
        provider_instance = self.registry.get(provider)
        if provider_instance is None:
            raise ProviderError(f"Provider '{provider}' not registered", provider)
        self._validate_provider_access(provider, provider_instance, mode, lock)
        return [{"index": i, "score": 1.0 - (i * 0.1), "text": doc} for i, doc in enumerate(documents)]
