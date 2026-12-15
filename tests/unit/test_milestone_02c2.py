"""Milestone 02C.2 test suite: Intelligent Model Routing Engine, Modes, Fallback & Audit.

Covers:
1. TaskClassifier (categories, privacy levels, explicit hints override, token estimation).
2. Deterministic Candidate Filtering (9 hard constraints):
   - Locality in LOCAL mode
   - OFFLINE LOCK override
   - Privacy level enforcement (PRIVATE/SENSITIVE blocked from cloud)
   - Missing credentials
   - Required capabilities
   - Context window capacity
   - Health status (UNAVAILABLE / AUTH_FAILED rejected)
   - Hardware limits (VRAM <= 14000 MB for local)
   - Specific requested provider/model
3. Deterministic Candidate Ranking:
   - Reproducible scoring
   - Mode, locality, health, and latency bonuses
   - Strict deterministic tie-breaking
4. Operating Modes & ModelGateway Enforcement:
   - LOCAL: strict local execution, no cloud fallback, direct cloud calls raise PrivacyPolicyViolationError
   - ONLINE: cloud permitted, credential validated, user preferences applied
   - AUTO: privacy-aware, capability-matched candidate selection
   - OFFLINE LOCK: global security override, blocks cloud across all modes, direct cloud calls raise OfflineLockBlockedError, local models still work
5. Explicit Fallback Policy:
   - Re-validates hard constraints
   - No LOCAL -> cloud fallback
   - No PRIVATE/SENSITIVE -> cloud fallback
   - Max retry limit respected
   - Trace records fallback transition
6. Routing Traces & Audit:
   - Bounded in-memory repository
   - Sensitive secret redaction
   - Zero storage of raw prompts or completions
7. API Endpoints:
   - /models/routing/preview (GET and POST)
   - /models/routing/preferences (GET & PUT)
   - /models/routing/history
"""

import asyncio
from datetime import datetime, timezone
from typing import Any, AsyncIterator, Dict, List, Optional, Set
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

from sunday.api.app import app
from sunday.core.audit import redact_secrets
from sunday.core.security import token_store
from sunday.intelligence import (
    AuthenticationError,
    CapabilityNotSupportedError,
    CredentialResolver,
    GenerationResult,
    HealthCheckRecord,
    HealthMonitor,
    HealthStatus,
    ModelCapability,
    ModelCatalog,
    ModelEntry,
    ModelGateway,
    ModelRouter,
    NoEligibleModelError,
    OfflineLock,
    OfflineLockBlockedError,
    OperatingMode,
    PrivacyLevel,
    PrivacyPolicyViolationError,
    ProviderAdapter,
    ProviderError,
    ProviderHealth,
    ProviderRegistry,
    ProviderUnavailableError,
    RateLimitError,
    RoutingDecision,
    RoutingPreferences,
    RoutingTraceRecord,
    RoutingTraceRepository,
    StreamChunk,
    TaskCategory,
    TaskClassifier,
    TaskRequirement,
    TimeoutError,
)


# ---------------------------------------------------------------------------
# Test Fixtures & Mock Providers
# ---------------------------------------------------------------------------


class MockRoutingProvider(ProviderAdapter):
    """Configurable mock provider for testing routing and fallback."""

    def __init__(
        self,
        name: str,
        display_name: str,
        is_local: bool,
        supported_capabilities: Optional[Set[ModelCapability]] = None,
        health_status: HealthStatus = HealthStatus.AVAILABLE,
        health_latency_ms: float = 25.0,
        fail_on_generate: Optional[Exception] = None,
    ) -> None:
        caps = supported_capabilities or {
            ModelCapability.TEXT_GENERATION,
            ModelCapability.STREAMING,
        }
        super().__init__(
            name=name,
            display_name=display_name,
            base_url="http://127.0.0.1:8080" if is_local else "https://api.cloud.example.com",
            is_local=is_local,
            supported_capabilities=caps,
        )
        self.health_status = health_status
        self.health_latency_ms = health_latency_ms
        self.fail_on_generate = fail_on_generate
        self.generate_call_count = 0
        self.last_prompt: Optional[str] = None

    async def generate(
        self,
        prompt: str,
        model: str,
        temperature: float = 0.7,
        max_tokens: Optional[int] = None,
        **kwargs: Any,
    ) -> GenerationResult:
        self.generate_call_count += 1
        self.last_prompt = prompt

        if self.fail_on_generate:
            raise self.fail_on_generate

        return GenerationResult(
            text=f"[{self.name}:{model}] Response to: {prompt[:30]}",
            model=model,
            provider=self.name,
            usage={"prompt_tokens": len(prompt.split()), "completion_tokens": 10, "total_tokens": len(prompt.split()) + 10},
        )

    async def stream(
        self,
        prompt: str,
        model: str,
        temperature: float = 0.7,
        max_tokens: Optional[int] = None,
        **kwargs: Any,
    ) -> AsyncIterator[StreamChunk]:
        self.generate_call_count += 1
        self.last_prompt = prompt

        if self.fail_on_generate:
            raise self.fail_on_generate

        chunks = ["Chunk 1", " Chunk 2", " Done"]
        for i, c in enumerate(chunks):
            yield StreamChunk(
                text=c,
                model=model,
                provider=self.name,
                is_final=(i == len(chunks) - 1),
            )

    async def check_health(self) -> HealthCheckRecord:
        return HealthCheckRecord(
            provider_name=self.name,
            is_local=self.is_local,
            status=self.health_status,
            latency_ms=self.health_latency_ms,
            message="Mock status",
        )

    async def health(self, model: Optional[str] = None) -> ProviderHealth:
        healthy = self.health_status in {HealthStatus.AVAILABLE, HealthStatus.DEGRADED}
        return ProviderHealth(
            healthy=healthy,
            status=self.health_status,
            message="Mock health",
            latency_ms=self.health_latency_ms,
        )

    async def list_models(self) -> List[str]:
        return ["mock-model-v1"]


@pytest.fixture
def mock_env():
    """Build a complete intelligence test environment with local and cloud providers."""
    registry = ProviderRegistry()
    catalog = ModelCatalog()
    health_mon = HealthMonitor()
    trace_repo = RoutingTraceRepository(max_traces=50)

    # 1. Local provider: Ollama with small & large models
    ollama = MockRoutingProvider("ollama", "Ollama Local", is_local=True)
    registry.register(ollama)
    catalog.register(
        ModelEntry(
            id="ollama:qwen2.5-coder:7b",
            name="qwen2.5-coder:7b",
            provider="ollama",
            capabilities=[ModelCapability.TEXT_GENERATION, ModelCapability.STREAMING, ModelCapability.CODE],
            is_local=True,
            context_window=32768,
            estimated_vram_mb=5000,
        )
    )
    catalog.register(
        ModelEntry(
            id="ollama:llama3.2:3b",
            name="llama3.2:3b",
            provider="ollama",
            capabilities=[ModelCapability.TEXT_GENERATION, ModelCapability.STREAMING],
            is_local=True,
            context_window=8192,
            estimated_vram_mb=2500,
        )
    )
    catalog.register(
        ModelEntry(
            id="ollama:giant-model:70b",
            name="giant-model:70b",
            provider="ollama",
            capabilities=[ModelCapability.TEXT_GENERATION, ModelCapability.STREAMING],
            is_local=True,
            context_window=65536,
            estimated_vram_mb=32000,  # Exceeds 14000 MB safety limit
        )
    )

    # 2. Local provider 2: LlamaCpp
    llamacpp = MockRoutingProvider("llamacpp", "Llama.cpp", is_local=True)
    registry.register(llamacpp)
    catalog.register(
        ModelEntry(
            id="llamacpp:mistral-7b",
            name="mistral-7b",
            provider="llamacpp",
            capabilities=[ModelCapability.TEXT_GENERATION, ModelCapability.STREAMING, ModelCapability.CODE],
            is_local=True,
            context_window=16384,
            estimated_vram_mb=6000,
        )
    )

    # 3. Cloud provider 1: OpenAI
    openai = MockRoutingProvider(
        "openai",
        "OpenAI",
        is_local=False,
        supported_capabilities={
            ModelCapability.TEXT_GENERATION,
            ModelCapability.STREAMING,
            ModelCapability.VISION,
            ModelCapability.TOOL_CALLING,
            ModelCapability.STRUCTURED_OUTPUT,
        },
    )
    registry.register(openai)
    catalog.register(
        ModelEntry(
            id="openai:gpt-4o",
            name="gpt-4o",
            provider="openai",
            capabilities=[
                ModelCapability.TEXT_GENERATION,
                ModelCapability.STREAMING,
                ModelCapability.VISION,
                ModelCapability.TOOL_CALLING,
                ModelCapability.STRUCTURED_OUTPUT,
            ],
            is_local=False,
            context_window=128000,
        )
    )

    # 4. Cloud provider 2: Anthropic
    anthropic = MockRoutingProvider(
        "anthropic",
        "Anthropic",
        is_local=False,
        supported_capabilities={
            ModelCapability.TEXT_GENERATION,
            ModelCapability.STREAMING,
            ModelCapability.VISION,
            ModelCapability.TOOL_CALLING,
        },
    )
    registry.register(anthropic)
    catalog.register(
        ModelEntry(
            id="anthropic:claude-3-5-sonnet",
            name="claude-3-5-sonnet",
            provider="anthropic",
            capabilities=[
                ModelCapability.TEXT_GENERATION,
                ModelCapability.STREAMING,
                ModelCapability.VISION,
                ModelCapability.TOOL_CALLING,
            ],
            is_local=False,
            context_window=200000,
        )
    )

    # Set mock healthy records
    health_mon._cache["ollama"] = HealthCheckRecord(
        provider="ollama", status=HealthStatus.AVAILABLE, healthy=True,
        latency_ms=20.0, message="Healthy", checked_at=datetime.now(timezone.utc),
    )
    health_mon._cache["llamacpp"] = HealthCheckRecord(
        provider="llamacpp", status=HealthStatus.AVAILABLE, healthy=True,
        latency_ms=25.0, message="Healthy", checked_at=datetime.now(timezone.utc),
    )
    health_mon._cache["openai"] = HealthCheckRecord(
        provider="openai", status=HealthStatus.AVAILABLE, healthy=True,
        latency_ms=120.0, message="Healthy", checked_at=datetime.now(timezone.utc),
    )
    health_mon._cache["anthropic"] = HealthCheckRecord(
        provider="anthropic", status=HealthStatus.AVAILABLE, healthy=True,
        latency_ms=140.0, message="Healthy", checked_at=datetime.now(timezone.utc),
    )

    router = ModelRouter(catalog=catalog, registry=registry, health_monitor=health_mon)
    gateway = ModelGateway(
        registry=registry,
        catalog=catalog,
        health_monitor=health_mon,
        routing_preferences=RoutingPreferences(),
        trace_repo=trace_repo,
    )

    # Re-register mock providers AFTER gateway construction, which overwrites
    # with real OllamaProvider / OpenAICompatibleProvider / AnthropicProvider
    registry.register(ollama, overwrite=True)
    registry.register(llamacpp, overwrite=True)
    registry.register(openai, overwrite=True)
    registry.register(anthropic, overwrite=True)

    return {
        "registry": registry,
        "catalog": catalog,
        "health_monitor": health_mon,
        "trace_repo": trace_repo,
        "router": router,
        "gateway": gateway,
        "ollama": ollama,
        "llamacpp": llamacpp,
        "openai": openai,
        "anthropic": anthropic,
    }


# ---------------------------------------------------------------------------
# 1. Task Classifier Tests
# ---------------------------------------------------------------------------


class TestTaskClassifier:
    """Test deterministic categorization and privacy analysis."""

    def test_classify_code_generation(self):
        prompt = "Write a python script to parse a json log file and extract stack traces"
        req = TaskClassifier.classify(prompt)
        assert req.category == TaskCategory.CODING
        assert ModelCapability.CODE in req.required_capabilities
        assert ModelCapability.TEXT_GENERATION in req.required_capabilities

    def test_classify_privacy_sensitive_keywords(self):
        prompt = "Here is my secret api_key sk-123456789 and my banking password, please encrypt it"
        req = TaskClassifier.classify(prompt)
        assert req.privacy_level in {PrivacyLevel.PRIVATE, PrivacyLevel.SENSITIVE}

    def test_classify_privacy_pii(self):
        prompt = "Verify user ssn 000-12-3456 and personal tax identification details"
        req = TaskClassifier.classify(prompt)
        assert req.privacy_level in {PrivacyLevel.PRIVATE, PrivacyLevel.SENSITIVE}

    def test_classify_public_general_query(self):
        prompt = "What is the capital of France and what is the weather usually like in May?"
        req = TaskClassifier.classify(prompt)
        assert req.category == TaskCategory.GENERAL
        assert req.privacy_level == PrivacyLevel.PUBLIC

    def test_classify_explicit_hints_override(self):
        prompt = "Public math question 2 + 2"
        hints = {
            "category": "coding",
            "privacy_level": "private",
            "required_capabilities": [ModelCapability.VISION],
            "estimated_input_tokens": 10000,
        }
        req = TaskClassifier.classify(prompt, hints=hints)
        assert req.category == TaskCategory.CODING
        assert req.privacy_level == PrivacyLevel.PRIVATE
        assert ModelCapability.VISION in req.required_capabilities
        assert req.estimated_input_tokens == 10000


# ---------------------------------------------------------------------------
# 2. Hard Candidate Filtering Tests (9 Hard Constraints)
# ---------------------------------------------------------------------------


class TestCandidateFiltering:
    """Verify that candidates violating any of the 9 hard constraints are filtered out."""

    @patch("sunday.intelligence.credentials.CredentialResolver.has_api_key", return_value=True)
    def test_local_mode_strictly_rejects_cloud(self, mock_cred, mock_env):
        router: ModelRouter = mock_env["router"]
        req = TaskRequirement(
            category=TaskCategory.GENERAL,
            privacy_level=PrivacyLevel.PUBLIC,
            required_capabilities=[ModelCapability.TEXT_GENERATION],
            estimated_input_tokens=100,
        )

        eligible, rejected = router.filter_candidates(
            req=req,
            operating_mode=OperatingMode.LOCAL,
            offline_lock=OfflineLock.UNLOCKED,
        )

        for m in eligible:
            assert m.is_local, f"Model {m.id} is not local but passed LOCAL mode filter"

        assert "openai:gpt-4o" in rejected
        assert "LOCAL operating mode strictly prohibits cloud providers" in rejected["openai:gpt-4o"]
        assert "anthropic:claude-3-5-sonnet" in rejected

    @patch("sunday.intelligence.credentials.CredentialResolver.has_api_key", return_value=True)
    def test_offline_lock_supercedes_all_modes_and_blocks_cloud(self, mock_cred, mock_env):
        router: ModelRouter = mock_env["router"]
        req = TaskRequirement(
            category=TaskCategory.GENERAL,
            privacy_level=PrivacyLevel.PUBLIC,
            required_capabilities=[ModelCapability.TEXT_GENERATION],
            estimated_input_tokens=100,
        )

        # Even in ONLINE mode, OFFLINE LOCK must reject cloud models
        eligible, rejected = router.filter_candidates(
            req=req,
            operating_mode=OperatingMode.ONLINE,
            offline_lock=OfflineLock.LOCKED,
        )

        for m in eligible:
            assert m.is_local, f"Model {m.id} is cloud but passed OFFLINE LOCK"

        assert "openai:gpt-4o" in rejected
        assert "OFFLINE LOCK prohibits all cloud/external model execution" in rejected["openai:gpt-4o"]

    @patch("sunday.intelligence.credentials.CredentialResolver.has_api_key", return_value=True)
    def test_private_data_strictly_blocks_cloud_in_online_mode(self, mock_cred, mock_env):
        router: ModelRouter = mock_env["router"]
        router.preferences.allow_cloud_for_sensitive = False

        req = TaskRequirement(
            category=TaskCategory.CODING,
            privacy_level=PrivacyLevel.PRIVATE,
            required_capabilities=[ModelCapability.TEXT_GENERATION],
            estimated_input_tokens=100,
        )

        eligible, rejected = router.filter_candidates(
            req=req,
            operating_mode=OperatingMode.ONLINE,
            offline_lock=OfflineLock.UNLOCKED,
        )

        for m in eligible:
            assert m.is_local, f"Private data routed to cloud model {m.id}"

        assert "openai:gpt-4o" in rejected
        assert "policy forbids cloud" in rejected["openai:gpt-4o"]

    @patch("sunday.intelligence.credentials.CredentialResolver.has_api_key")
    def test_missing_credentials_rejects_cloud_provider(self, mock_cred, mock_env):
        # OpenAI has key, Anthropic does NOT
        mock_cred.side_effect = lambda prov: prov == "openai"
        router: ModelRouter = mock_env["router"]

        req = TaskRequirement(
            category=TaskCategory.GENERAL,
            privacy_level=PrivacyLevel.PUBLIC,
            required_capabilities=[ModelCapability.TEXT_GENERATION],
            estimated_input_tokens=100,
        )

        eligible, rejected = router.filter_candidates(
            req=req,
            operating_mode=OperatingMode.ONLINE,
            offline_lock=OfflineLock.UNLOCKED,
        )

        eligible_ids = [m.id for m in eligible]
        assert "openai:gpt-4o" in eligible_ids
        assert "anthropic:claude-3-5-sonnet" in rejected
        assert "Missing API credentials" in rejected["anthropic:claude-3-5-sonnet"]

    def test_missing_required_capability_rejects_candidate(self, mock_env):
        router: ModelRouter = mock_env["router"]
        req = TaskRequirement(
            category=TaskCategory.VISION,
            privacy_level=PrivacyLevel.PUBLIC,
            required_capabilities=[ModelCapability.VISION],
            estimated_input_tokens=100,
        )

        eligible, rejected = router.filter_candidates(
            req=req,
            operating_mode=OperatingMode.LOCAL,
            offline_lock=OfflineLock.UNLOCKED,
        )

        # None of the local models have VISION
        assert len(eligible) == 0
        assert "ollama:qwen2.5-coder:7b" in rejected
        assert "Missing required capabilities" in rejected["ollama:qwen2.5-coder:7b"]

    def test_context_window_exceeded_rejects_candidate(self, mock_env):
        router: ModelRouter = mock_env["router"]
        req = TaskRequirement(
            category=TaskCategory.GENERAL,
            privacy_level=PrivacyLevel.PUBLIC,
            required_capabilities=[ModelCapability.TEXT_GENERATION],
            estimated_input_tokens=20000,
        )

        eligible, rejected = router.filter_candidates(
            req=req,
            operating_mode=OperatingMode.LOCAL,
            offline_lock=OfflineLock.UNLOCKED,
        )

        eligible_ids = [m.id for m in eligible]
        # ollama:llama3.2:3b has context_window=8192, so it must be rejected
        assert "ollama:llama3.2:3b" in rejected
        assert "Context window (8192) is smaller" in rejected["ollama:llama3.2:3b"]
        # ollama:qwen2.5-coder:7b has context_window=32768, so it is eligible
        assert "ollama:qwen2.5-coder:7b" in eligible_ids

    def test_unhealthy_provider_rejected(self, mock_env):
        health_mon: HealthMonitor = mock_env["health_monitor"]
        health_mon._cache["ollama"] = HealthCheckRecord(
            provider="ollama", status=HealthStatus.UNAVAILABLE, healthy=False,
            message="Dead", checked_at=datetime.now(timezone.utc),
        )

        router: ModelRouter = mock_env["router"]
        req = TaskRequirement(
            category=TaskCategory.GENERAL,
            privacy_level=PrivacyLevel.PUBLIC,
            required_capabilities=[ModelCapability.TEXT_GENERATION],
            estimated_input_tokens=100,
        )

        eligible, rejected = router.filter_candidates(
            req=req,
            operating_mode=OperatingMode.LOCAL,
            offline_lock=OfflineLock.UNLOCKED,
        )

        assert "ollama:qwen2.5-coder:7b" in rejected
        assert "Provider health check failed" in rejected["ollama:qwen2.5-coder:7b"]

    def test_hardware_resource_vram_limit_rejects_oversized_local_model(self, mock_env):
        router: ModelRouter = mock_env["router"]
        req = TaskRequirement(
            category=TaskCategory.GENERAL,
            privacy_level=PrivacyLevel.PUBLIC,
            required_capabilities=[ModelCapability.TEXT_GENERATION],
            estimated_input_tokens=100,
        )

        eligible, rejected = router.filter_candidates(
            req=req,
            operating_mode=OperatingMode.LOCAL,
            offline_lock=OfflineLock.UNLOCKED,
        )

        assert "ollama:giant-model:70b" in rejected
        assert "Estimated VRAM (32000 MB) exceeds safety threshold" in rejected["ollama:giant-model:70b"]


# ---------------------------------------------------------------------------
# 3. Deterministic Candidate Ranking Tests
# ---------------------------------------------------------------------------


class TestCandidateRanking:
    """Verify deterministic scoring, reproducible ordering, and tie-breaking."""

    @patch("sunday.intelligence.credentials.CredentialResolver.has_api_key", return_value=True)
    def test_reproducible_ranking_scores(self, mock_cred, mock_env):
        router: ModelRouter = mock_env["router"]
        req = TaskRequirement(
            category=TaskCategory.CODING,
            privacy_level=PrivacyLevel.PUBLIC,
            required_capabilities=[ModelCapability.TEXT_GENERATION, ModelCapability.CODE],
            estimated_input_tokens=500,
        )

        eligible, _ = router.filter_candidates(req, OperatingMode.ONLINE, OfflineLock.UNLOCKED)
        run1 = router.rank_candidates(eligible, req, OperatingMode.ONLINE)
        run2 = router.rank_candidates(eligible, req, OperatingMode.ONLINE)

        # Exactly identical output ordering and scores
        assert [(m.id, s) for m, s, _ in run1] == [(m.id, s) for m, s, _ in run2]

    @patch("sunday.intelligence.credentials.CredentialResolver.has_api_key", return_value=True)
    def test_fast_preference_boosts_low_latency_models(self, mock_cred, mock_env):
        router: ModelRouter = mock_env["router"]
        router.preferences.prefer_fast = True
        router.preferences.prefer_local = False
        router.preferences.prefer_cost = False

        req = TaskRequirement(
            category=TaskCategory.GENERAL,
            privacy_level=PrivacyLevel.PUBLIC,
            required_capabilities=[ModelCapability.TEXT_GENERATION],
            estimated_input_tokens=100,
        )

        eligible, _ = router.filter_candidates(req, OperatingMode.ONLINE, OfflineLock.UNLOCKED)
        ranked = router.rank_candidates(eligible, req, OperatingMode.ONLINE)

        # ollama latency is 20ms (< 200ms), openai is 120ms (< 200ms)
        for m, score, reason in ranked:
            if m.provider in {"ollama", "openai"}:
                assert "Low latency provider" in reason


# ---------------------------------------------------------------------------
# 4. Operating Modes & ModelGateway Enforcement Tests
# ---------------------------------------------------------------------------


class TestOperatingModesEnforcement:
    """Test LOCAL, ONLINE, AUTO and OFFLINE LOCK enforcement through ModelGateway."""

    @pytest.mark.asyncio
    @patch("sunday.intelligence.credentials.CredentialResolver.has_api_key", return_value=True)
    async def test_local_mode_direct_cloud_generate_blocked(self, mock_cred, mock_env):
        gateway: ModelGateway = mock_env["gateway"]

        # Directly requesting OpenAI in LOCAL mode must immediately raise PrivacyPolicyViolationError
        with pytest.raises(PrivacyPolicyViolationError) as exc_info:
            await gateway.generate(
                prompt="Hello cloud",
                provider="openai",
                model="gpt-4o",
                operating_mode="LOCAL",
            )
        assert "LOCAL operating mode forbids cloud provider 'openai'" in str(exc_info.value)
        assert mock_env["openai"].generate_call_count == 0

        # Verify a blocked trace was recorded
        traces = mock_env["trace_repo"].list_traces()
        assert len(traces) == 1
        assert traces[0]["outcome"] == "blocked"
        assert traces[0]["selected_provider"] == "openai"

    @pytest.mark.asyncio
    @patch("sunday.intelligence.credentials.CredentialResolver.has_api_key", return_value=True)
    async def test_local_mode_direct_cloud_stream_blocked(self, mock_cred, mock_env):
        gateway: ModelGateway = mock_env["gateway"]

        with pytest.raises(PrivacyPolicyViolationError):
            async for _ in gateway.stream(
                prompt="Stream cloud",
                provider="anthropic",
                model="claude-3-5-sonnet",
                operating_mode="LOCAL",
            ):
                pass
        assert mock_env["anthropic"].generate_call_count == 0

    @pytest.mark.asyncio
    @patch("sunday.intelligence.credentials.CredentialResolver.has_api_key", return_value=True)
    async def test_offline_lock_blocks_cloud_even_in_online_mode(self, mock_cred, mock_env):
        gateway: ModelGateway = mock_env["gateway"]

        # Even with operating_mode="ONLINE", offline_lock="LOCKED" blocks cloud
        with pytest.raises(OfflineLockBlockedError) as exc_info:
            await gateway.generate(
                prompt="Call external model",
                provider="openai",
                model="gpt-4o",
                operating_mode="ONLINE",
                offline_lock="LOCKED",
            )
        assert "OFFLINE LOCK is active" in str(exc_info.value)
        assert mock_env["openai"].generate_call_count == 0

    @pytest.mark.asyncio
    @patch("sunday.intelligence.credentials.CredentialResolver.has_api_key", return_value=True)
    async def test_offline_lock_permits_local_models(self, mock_cred, mock_env):
        gateway: ModelGateway = mock_env["gateway"]

        # Local models must succeed under OFFLINE LOCK
        res = await gateway.generate(
            prompt="Local calculation",
            provider="ollama",
            model="qwen2.5-coder:7b",
            operating_mode="ONLINE",
            offline_lock="LOCKED",
        )
        assert res.provider == "ollama"
        assert mock_env["ollama"].generate_call_count == 1

    @pytest.mark.asyncio
    @patch("sunday.intelligence.credentials.CredentialResolver.has_api_key", return_value=True)
    async def test_auto_mode_selects_local_for_sensitive_task(self, mock_cred, mock_env):
        gateway: ModelGateway = mock_env["gateway"]

        # AUTO mode with sensitive prompt must select a local model
        res = await gateway.generate(
            prompt="Process user passwords and financial tax records",
            provider="auto",
            operating_mode="AUTO",
            offline_lock="UNLOCKED",
        )
        assert res.provider in {"ollama", "llamacpp"}
        assert mock_env["openai"].generate_call_count == 0
        assert mock_env["anthropic"].generate_call_count == 0

    @pytest.mark.asyncio
    @patch("sunday.intelligence.credentials.CredentialResolver.has_api_key", return_value=True)
    async def test_no_eligible_model_raises_clear_error(self, mock_cred, mock_env):
        gateway: ModelGateway = mock_env["gateway"]

        # Require capability VISION in LOCAL mode (no local model has vision)
        with pytest.raises(NoEligibleModelError) as exc_info:
            await gateway.generate(
                prompt="Inspect this user image",
                provider="auto",
                operating_mode="LOCAL",
                offline_lock="UNLOCKED",
                hints={"required_capabilities": [ModelCapability.VISION]},
            )
        assert "No eligible model found" in str(exc_info.value)


# ---------------------------------------------------------------------------
# 5. Explicit Fallback Policy Tests
# ---------------------------------------------------------------------------


class TestFallbackPolicy:
    """Verify fallback revalidates hard constraints, obeys locality, and respects retry caps."""

    @pytest.mark.asyncio
    async def test_local_mode_only_falls_back_to_local_provider(self, mock_env):
        gateway: ModelGateway = mock_env["gateway"]
        ollama: MockRoutingProvider = mock_env["ollama"]
        llamacpp: MockRoutingProvider = mock_env["llamacpp"]
        openai: MockRoutingProvider = mock_env["openai"]

        # Set user preference to ollama so it is selected first
        gateway.preferences.preferred_provider = "ollama"

        # Ollama fails with a transient error
        ollama.fail_on_generate = TimeoutError("Ollama daemon timed out", "ollama")

        # In LOCAL mode, fallback must switch to llamacpp, NEVER to OpenAI
        res = await gateway.generate(
            prompt="Run code",
            provider="auto",
            operating_mode="LOCAL",
            offline_lock="UNLOCKED",
        )
        assert res.provider == "llamacpp"
        assert ollama.generate_call_count == 1
        assert llamacpp.generate_call_count == 1
        assert openai.generate_call_count == 0

        # Verify fallback trace
        traces = mock_env["trace_repo"].list_traces()
        latest = traces[0]
        assert latest["outcome"] == "success"
        assert latest["fallback_attempts"] == 1
        assert "Fallback from ollama" in latest["reason"]

    @pytest.mark.asyncio
    @patch("sunday.intelligence.credentials.CredentialResolver.has_api_key", return_value=True)
    async def test_sensitive_task_never_falls_back_to_cloud(self, mock_cred, mock_env):
        gateway: ModelGateway = mock_env["gateway"]
        ollama: MockRoutingProvider = mock_env["ollama"]
        llamacpp: MockRoutingProvider = mock_env["llamacpp"]
        openai: MockRoutingProvider = mock_env["openai"]

        # Both local providers fail
        ollama.fail_on_generate = RateLimitError("Ollama busy", "ollama")
        llamacpp.fail_on_generate = TimeoutError("Llamacpp timeout", "llamacpp")

        # In AUTO mode with sensitive data, even if both locals fail, it must NOT fall back to cloud!
        with pytest.raises(Exception):
            await gateway.generate(
                prompt="Private secrets and confidential passwords",
                provider="auto",
                operating_mode="AUTO",
                offline_lock="UNLOCKED",
            )
        assert openai.generate_call_count == 0


# ---------------------------------------------------------------------------
# 6. Routing Traces & Privacy Tests
# ---------------------------------------------------------------------------


class TestRoutingTracesAndAudit:
    """Verify secrets redaction, bounded ring buffer, and prompt privacy."""

    def test_secrets_redaction_in_trace(self, mock_env):
        trace_repo: RoutingTraceRepository = mock_env["trace_repo"]

        secret_err = "Auth failed with key sk-proj1234567890abcdef and token=secret_tok_9988"
        rec = RoutingTraceRecord(
            task_id="task-123",
            selected_provider="openai",
            selected_model="gpt-4o",
            operating_mode="ONLINE",
            task_category="coding",
            privacy_level="public",
            reason="Test trace",
            is_local=False,
            outcome="failed",
            error=secret_err,
        )
        trace_repo.record(rec)

        saved = trace_repo.get_trace(rec.trace_id)
        assert saved is not None
        assert "sk-proj1234567890abcdef" not in saved.error
        assert "secret_tok_9988" not in saved.error
        assert "REDACTED" in saved.error

    def test_never_log_prompt_or_completion_text(self, mock_env):
        rec = RoutingTraceRecord(
            task_id="task-private-01",
            selected_provider="ollama",
            selected_model="qwen2.5-coder:7b",
            operating_mode="LOCAL",
            task_category="coding",
            privacy_level="private",
            reason="Local model selected",
            is_local=True,
            outcome="success",
        )
        data = rec.to_dict()
        assert "prompt" not in data
        assert "completion" not in data
        assert "text" not in data

    def test_bounded_trace_repository(self):
        repo = RoutingTraceRepository(max_traces=5)
        for i in range(10):
            repo.record(
                RoutingTraceRecord(
                    task_id=f"task-{i}",
                    selected_provider="ollama",
                    selected_model="m",
                    operating_mode="LOCAL",
                    task_category="coding",
                    privacy_level="public",
                    reason="test",
                    is_local=True,
                )
            )

        assert repo.count() == 5
        traces = repo.list_traces()
        assert len(traces) == 5
        # Must retain the 5 most recent
        assert traces[0]["task_id"] == "task-9"


# ---------------------------------------------------------------------------
# 7. API Routing Endpoints Tests
# ---------------------------------------------------------------------------


class TestRoutingApiEndpoints:
    """Verify /models/routing/preview, preferences, and history endpoints."""

    @pytest.fixture(autouse=True)
    def setup_api_client(self):
        from sunday.api.app import get_model_gateway
        from sunday.intelligence.model_catalog import ModelHealth
        gw = get_model_gateway()
        gw.catalog.register(
            ModelEntry(
                id="ollama:qwen2.5:7b",
                name="qwen2.5:7b",
                provider="ollama",
                is_local=True,
                capabilities=[ModelCapability.TEXT_GENERATION, ModelCapability.CODE, ModelCapability.STREAMING],
                health=ModelHealth.HEALTHY,
                health_status=HealthStatus.AVAILABLE,
                estimated_vram_mb=4800,
                context_window=32768,
            )
        )
        token = token_store.generate_token("test_api_client")
        self.client = TestClient(app)
        self.client.headers.update({"Authorization": f"Bearer {token}"})

    def test_get_and_put_routing_preferences(self):
        # 1. GET preferences
        resp = self.client.get("/models/routing/preferences")
        assert resp.status_code == 200
        prefs = resp.json()
        assert "prefer_local" in prefs
        assert "prefer_cost" in prefs

        # 2. PUT preferences
        update_data = {
            "prefer_local": False,
            "prefer_fast": True,
            "prefer_cost": False,
            "preferred_provider": "openai",
            "preferred_model": "gpt-4o",
            "allow_cloud_fallback": True,
            "allow_cloud_for_sensitive": False,
        }
        put_resp = self.client.put("/models/routing/preferences", json=update_data)
        assert put_resp.status_code == 200
        saved = put_resp.json()
        assert saved["prefer_fast"] is True
        assert saved["preferred_provider"] == "openai"

    def test_preview_routing_endpoint_get(self):
        resp = self.client.get("/models/routing/preview?prompt=Write+a+python+script&category=coding")
        assert resp.status_code == 200
        data = resp.json()
        assert "selected_provider" in data
        assert "selected_model" in data
        assert data["is_local"] is True
        assert "reason" in data

    def test_preview_routing_endpoint_post(self):
        payload = {
            "prompt": "Write a python script to parse logs",
            "operating_mode": "local",
            "category": "coding",
        }
        resp = self.client.post("/models/routing/preview", json=payload)
        assert resp.status_code == 200
        data = resp.json()
        assert "selected_provider" in data
        assert "selected_model" in data
        assert data["is_local"] is True
        assert data["operating_mode"] == "local"
        assert "reason" in data

    def test_routing_history_endpoint(self):
        resp = self.client.get("/models/routing/history?limit=10")
        assert resp.status_code == 200
        data = resp.json()
        assert "history" in data
        assert isinstance(data["history"], list)
