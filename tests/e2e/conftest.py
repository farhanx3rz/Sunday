"""E2E Test Configuration and Fixtures for Sunday Phase 1.

Provides deterministic, hermetic test fixtures for opaque-box testing of the
Sunday Cognitive Core and Durable Memory Subsystem:
  - DeterministicCognitiveProvider: Local provider returning valid Pydantic v2
    structured JSON responses for UNDERSTAND, RECALL, REASON, PLAN, EVALUATE, REPLAN.
  - ConfigurableExecutionPolicy: Subclass of ExecutionPolicy for testing tool decisions
    (ALLOW, REQUIRE_APPROVAL, DENY) and recording proposal inspections.
  - e2e_db: Function-scoped async fixture supporting dual-mode database engine
    (PostgreSQL via SUNDAY_TEST_DB_URL or local hermetic SQLite with NullPool).
  - e2e_gateway: ModelGateway wired with DeterministicCognitiveProvider.
  - e2e_policy: ConfigurableExecutionPolicy instance.
  - e2e_events: Captures emitted events for verification.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, AsyncIterator, Callable, Dict, List, Optional, Set, Tuple, Union

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

# Ensure backend/ is in sys.path
backend_dir = str(Path(__file__).resolve().parents[2] / "backend")
if backend_dir not in sys.path:
    sys.path.insert(0, backend_dir)

from sunday.core.events import Event, EventPublisher, EventType
from sunday.core.policies import ApprovalDecision, ExecutionPolicy, PolicyDecision
from sunday.db.connection import Base, reset_engine
from sunday.intelligence.model_catalog import (
    HealthStatus,
    ModelCapability,
    ModelEntry,
    ModelHealth,
)
from sunday.intelligence.model_gateway import ModelGateway
from sunday.intelligence.providers.base import (
    ProviderAdapter,
    ProviderHealth,
    TimeoutError as ProviderTimeoutError,
)
from sunday.intelligence.types import GenerationResult, StreamChunk


def pytest_configure(config: pytest.Config) -> None:
    """Register custom markers to avoid PytestUnknownMarkWarning."""
    config.addinivalue_line("markers", "e2e: end-to-end opaque-box tests for Sunday Phase 1")
    config.addinivalue_line("markers", "tier1: Tier 1 feature coverage tests")
    config.addinivalue_line("markers", "tier2: Tier 2 boundary and corner case tests")
    config.addinivalue_line("markers", "tier3: Tier 3 cross-feature combination tests")
    config.addinivalue_line("markers", "tier4: Tier 4 real-world application scenarios")
    config.addinivalue_line("markers", "tier5: Tier 5 adversarial hardening tests")
    config.addinivalue_line("markers", "postgresql: tests requiring live PostgreSQL with pgvector")


def pytest_runtest_setup(item: pytest.Item) -> None:
    """Conditionally skip tests requiring live PostgreSQL if SUNDAY_TEST_DB_URL is not set."""
    if item.get_closest_marker("postgresql"):
        pg_url = os.environ.get("SUNDAY_TEST_DB_URL")
        if not (pg_url and pg_url.startswith("postgresql")):
            pytest.skip("PostgreSQL not available. Set SUNDAY_TEST_DB_URL=postgresql+asyncpg://... to enable.")


# ---------------------------------------------------------------------------
# 1. Deterministic Cognitive Provider
# ---------------------------------------------------------------------------

class DeterministicCognitiveProvider(ProviderAdapter):
    """Native ProviderAdapter subclass returning valid Pydantic v2 structured JSON.

    Provides predictable cognitive responses for UNDERSTAND, RECALL, REASON, PLAN,
    EVALUATE, REPLAN without requiring external network egress or live LLM backends.
    Supports configurable prompt responses, simulated latency/delays, and cancellation/timeout handling.
    """

    def __init__(
        self,
        name: str = "ollama",
        model_name: str = "qwen3.5-9b:latest",
        base_url: str = "http://127.0.0.1:11434",
        timeout: float = 30.0,
        simulated_delay: float = 0.0,
    ) -> None:
        super().__init__(
            name=name,
            display_name="Deterministic Local Cognitive Provider",
            base_url=base_url,
            timeout=timeout,
            is_local=True,
            supported_capabilities={
                ModelCapability.TEXT_GENERATION,
                ModelCapability.STREAMING,
                ModelCapability.EMBEDDING,
                ModelCapability.STRUCTURED_OUTPUT,
                ModelCapability.TOOL_CALLING,
            },
        )
        self.model_name = model_name
        self.simulated_delay = simulated_delay
        self.simulated_stream_chunk_delay: float = 0.0
        self.simulate_timeout: bool = False
        self.simulate_error: Optional[Exception] = None

        self.generated_prompts: List[str] = []
        self.streamed_prompts: List[str] = []
        self.custom_responses: Dict[str, Any] = {}
        self.response_queue: List[str] = []
        self.call_history: List[Dict[str, Any]] = []

    # Configuration API
    def set_response(
        self,
        stage_or_keyword: str,
        response: Union[str, Dict[str, Any], List[Any], Callable[[str], str]],
    ) -> None:
        """Map a keyword or stage to a specific response (string, dict, list, or callable)."""
        self.custom_responses[stage_or_keyword] = response

    def set_responses(self, responses: Dict[str, Any]) -> None:
        """Set multiple custom responses simultaneously."""
        self.custom_responses.update(responses)

    def queue_response(self, response: Union[str, Dict[str, Any], List[Any]]) -> None:
        """Queue a sequential response for FIFO consumption."""
        if isinstance(response, (dict, list)):
            self.response_queue.append(json.dumps(response))
        else:
            self.response_queue.append(str(response))

    def set_delay(self, seconds: float) -> None:
        """Configure simulated latency/delay in seconds."""
        self.simulated_delay = max(0.0, seconds)

    def set_timeout_simulation(self, enabled: bool = True) -> None:
        """Toggle simulated provider timeout exception."""
        self.simulate_timeout = enabled

    def set_error_simulation(self, error: Optional[Exception]) -> None:
        """Configure simulated exception to raise on inference."""
        self.simulate_error = error

    def reset(self) -> None:
        """Reset state, history, queues, and custom mappings."""
        self.generated_prompts.clear()
        self.streamed_prompts.clear()
        self.custom_responses.clear()
        self.response_queue.clear()
        self.call_history.clear()
        self.simulated_delay = 0.0
        self.simulated_stream_chunk_delay = 0.0
        self.simulate_timeout = False
        self.simulate_error = None

    # Stage Detection & Default Schemas
    @staticmethod
    def _detect_stage(prompt: str) -> str:
        prompt_upper = prompt.upper()
        # Evaluate specific early stages before generic reasoning keywords
        if "UNDERSTAND" in prompt_upper or "INTENT" in prompt_upper:
            return "UNDERSTAND"
        if "RECALL" in prompt_upper or "RETRIEVE" in prompt_upper or "MEMORY" in prompt_upper:
            return "RECALL"
        if "REPLAN" in prompt_upper or "REVISE" in prompt_upper or "ADAPT" in prompt_upper:
            return "REPLAN"
        if "EVALUATE" in prompt_upper or "CRITERIA" in prompt_upper or "ASSESS" in prompt_upper:
            return "EVALUATE"
        if "PLAN" in prompt_upper or "STEPS" in prompt_upper or "PLAN_GRAPH" in prompt_upper:
            return "PLAN"
        if "REASON" in prompt_upper or "RATIONALE" in prompt_upper or "STRATEGY" in prompt_upper:
            return "REASON"
        return "GENERAL"

    @staticmethod
    def default_understand_response(prompt: str = "") -> str:
        return json.dumps({
            "category": "query",
            "goal": "Analyze user request and plan execution",
            "confidence": 0.95,
            "ambiguity": False,
            "constraints": [],
            "success_criteria": ["Accurate response produced", "All criteria satisfied"],
            "required_capabilities": ["text_generation"],
        })

    @staticmethod
    def default_recall_response(prompt: str = "") -> str:
        return json.dumps({
            "recalled_memories": [
                {
                    "memory_id": "00000000-0000-0000-0000-000000000001",
                    "memory_type": "semantic",
                    "content": "User prefers concise technical responses",
                    "confidence": 0.95,
                    "importance": 0.8,
                    "relevance_score": 0.92,
                }
            ],
            "context_summary": "User prefers concise technical responses",
            "retrieval_count": 1,
        })

    @staticmethod
    def default_reason_response(prompt: str = "") -> str:
        return json.dumps({
            "analysis": "The request is deterministic and requires structured inspection.",
            "proposed_strategy": "Execute inspection and synthesize final result",
            "identified_risks": [],
            "confidence": 0.95,
            "requires_tools": True,
        })

    @staticmethod
    def default_plan_response(prompt: str = "") -> str:
        return json.dumps({
            "plan_id": "00000000-0000-0000-0000-000000000002",
            "goal": "Execute user request safely and effectively",
            "steps": [
                {
                    "step_id": 1,
                    "description": "Read and verify required target resource",
                    "tool": "file_reader",
                    "arguments": {"path": "test.txt"},
                    "success_criteria": "Resource verified successfully",
                    "status": "pending",
                    "attempt_count": 0,
                    "depends_on": [],
                    "proposed_action": {
                        "action_id": "act-1",
                        "tool_name": "file_reader",
                        "arguments": {"path": "test.txt"},
                        "rationale": "Read target file for analysis",
                        "target_binding": "local_filesystem",
                        "side_effect": False,
                        "risk_category": "low",
                        "privacy_classification": "internal",
                        "timeout": 30,
                        "canonical_proposal_hash": "a3822f29db9234fb488f1ab23856aac540fb473568f335259e36967e4b2434d4",
                    },
                }
            ],
        })

    @staticmethod
    def default_evaluate_response(prompt: str = "") -> str:
        return json.dumps({
            "passed": True,
            "score": 1.0,
            "reasoning": "Step criteria met with complete fidelity",
            "step_status": "completed",
            "goal_satisfied": True,
            "recommendation": "complete",
            "metacognitive_notes": "Step execution completed successfully without divergence.",
        })

    @staticmethod
    def default_replan_response(prompt: str = "") -> str:
        return json.dumps({
            "replan_reason": "Execution required alternative pathway",
            "attempt": 1,
            "revised_steps": [
                {
                    "step_id": 2,
                    "description": "Execute alternate recovery step",
                    "tool": "fallback_reader",
                    "arguments": {"path": "test_fallback.txt"},
                    "success_criteria": "Fallback content read successfully",
                    "status": "pending",
                    "attempt_count": 0,
                    "depends_on": [],
                }
            ],
        })

    def _resolve_response(self, prompt: str) -> str:
        # 1. FIFO Queue check
        if self.response_queue:
            return self.response_queue.pop(0)

        # 2. Custom response keyword match
        for key, val in self.custom_responses.items():
            if key.lower() in prompt.lower():
                if callable(val):
                    return str(val(prompt))
                if isinstance(val, (dict, list)):
                    return json.dumps(val)
                return str(val)

        # 3. Stage-specific default
        stage = self._detect_stage(prompt)
        if stage == "UNDERSTAND":
            return self.default_understand_response(prompt)
        if stage == "RECALL":
            return self.default_recall_response(prompt)
        if stage == "REASON":
            return self.default_reason_response(prompt)
        if stage == "PLAN":
            return self.default_plan_response(prompt)
        if stage == "EVALUATE":
            return self.default_evaluate_response(prompt)
        if stage == "REPLAN":
            return self.default_replan_response(prompt)

        # 4. Fallback response
        return json.dumps({
            "status": "success",
            "content": "Deterministic cognitive response completed",
        })

    async def _handle_latency_and_cancellation(
        self,
        delay: float,
        cancellation_event: Optional[asyncio.Event] = None,
    ) -> None:
        if self.simulate_timeout:
            raise ProviderTimeoutError("Simulated provider timeout", provider=self.name)
        if self.simulate_error is not None:
            raise self.simulate_error
        if cancellation_event and cancellation_event.is_set():
            raise asyncio.CancelledError("Cognitive operation cancelled before execution")

        if delay > 0:
            if cancellation_event is not None:
                try:
                    await asyncio.wait_for(cancellation_event.wait(), timeout=delay)
                    raise asyncio.CancelledError("Cognitive operation cancelled during execution")
                except asyncio.TimeoutError:
                    pass  # Delay elapsed without cancellation
            else:
                await asyncio.sleep(delay)

    # ProviderAdapter Implementation
    async def generate(
        self,
        prompt: str,
        model: str,
        temperature: float = 0.7,
        max_tokens: Optional[int] = None,
        **kwargs: Any,
    ) -> GenerationResult:
        self.generated_prompts.append(prompt)
        cancellation_event = kwargs.get("cancellation_event")
        await self._handle_latency_and_cancellation(self.simulated_delay, cancellation_event)

        text = self._resolve_response(prompt)
        result = GenerationResult(
            text=text,
            model=model or self.model_name,
            provider=self.name,
            usage={
                "prompt_tokens": len(prompt.split()),
                "completion_tokens": len(text.split()),
                "total_tokens": len(prompt.split()) + len(text.split()),
            },
            metadata={"simulated": True, "stage_detected": self._detect_stage(prompt)},
        )
        self.call_history.append({
            "method": "generate",
            "prompt": prompt,
            "model": model,
            "result": text,
        })
        return result

    async def stream(
        self,
        prompt: str,
        model: str,
        temperature: float = 0.7,
        max_tokens: Optional[int] = None,
        **kwargs: Any,
    ) -> AsyncIterator[StreamChunk]:
        self.streamed_prompts.append(prompt)
        cancellation_event = kwargs.get("cancellation_event")
        await self._handle_latency_and_cancellation(self.simulated_delay, cancellation_event)

        chunks = kwargs.get("stream_chunks") or self.custom_responses.get("__stream_chunks__")
        if chunks is None:
            stage = self._detect_stage(prompt)
            chunks = [
                StreamChunk(
                    text=f"Reasoning stage [{stage}] initiated.",
                    done=False,
                    metadata={"stage": stage},
                ),
                StreamChunk(
                    text=f"Executing deterministic logic for {stage}...",
                    done=False,
                    metadata={"stage": stage},
                ),
                StreamChunk(
                    text="Stage completed.",
                    done=True,
                    metadata={"stage": stage, "completed": True},
                ),
            ]

        for chunk in chunks:
            if cancellation_event and cancellation_event.is_set():
                raise asyncio.CancelledError("Streaming cancelled by token")
            if self.simulated_stream_chunk_delay > 0:
                await asyncio.sleep(self.simulated_stream_chunk_delay)
            yield chunk

    async def embed(
        self,
        texts: List[str],
        model: Optional[str] = None,
        **kwargs: Any,
    ) -> List[List[float]]:
        """Generate deterministic unit-normalized pseudo-embeddings for testing."""
        cancellation_event = kwargs.get("cancellation_event")
        await self._handle_latency_and_cancellation(self.simulated_delay, cancellation_event)
        embeddings = []
        for text in texts:
            h = hashlib.sha256(text.encode("utf-8")).digest()
            vec = [(h[i % len(h)] - 128.0) / 128.0 for i in range(384)]
            norm = math.sqrt(sum(x * x for x in vec)) or 1.0
            embeddings.append([x / norm for x in vec])
        return embeddings

    async def health(self, model: Optional[str] = None) -> ProviderHealth:
        if self.simulate_timeout:
            return ProviderHealth(
                healthy=False,
                message="Provider timeout",
                status=HealthStatus.UNAVAILABLE,
            )
        return ProviderHealth(
            healthy=True,
            message="Deterministic Cognitive Provider healthy",
            status=HealthStatus.AVAILABLE,
            latency_ms=self.simulated_delay * 1000,
        )

    async def list_models(self) -> List[str]:
        return [self.model_name]


# ---------------------------------------------------------------------------
# 2. Configurable Execution Policy
# ---------------------------------------------------------------------------

class ConfigurableExecutionPolicy(ExecutionPolicy):
    """Dynamic policy engine double for E2E tests.

    Allows tests to configure decisions (ALLOW, REQUIRE_APPROVAL, DENY), inspect
    tool proposals, check proposal hash bindings, and verify authorization vetoes.
    """

    def __init__(
        self,
        default_decision: PolicyDecision = PolicyDecision.ALLOW,
        verify_hashes: bool = False,
    ) -> None:
        self.default_decision = default_decision
        self.verify_hashes = verify_hashes
        self.tool_rules: Dict[str, ApprovalDecision] = {}
        self.task_rules: Dict[str, ApprovalDecision] = {}
        self.network_rules: Dict[str, ApprovalDecision] = {}
        self.checked_proposals: List[Any] = []
        self.checked_tasks: List[Tuple[str, Optional[Dict[str, Any]]]] = []
        self.checked_networks: List[str] = []

    def set_tool_decision(
        self,
        tool_name: str,
        decision: PolicyDecision,
        reason: str = "",
        requires_approval: Optional[bool] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> None:
        """Set decision for a specific tool."""
        req_approval = (decision == PolicyDecision.REQUIRE_APPROVAL) if requires_approval is None else requires_approval
        normalized = tool_name.strip().lower()
        self.tool_rules[normalized] = ApprovalDecision(
            decision=decision,
            reason=reason or f"Configured tool policy: {decision.value}",
            requires_approval=req_approval,
            metadata=metadata or {},
        )

    def set_task_decision(
        self,
        task_type: str,
        decision: PolicyDecision,
        reason: str = "",
        requires_approval: Optional[bool] = None,
    ) -> None:
        """Set decision for a specific task type."""
        req_approval = (decision == PolicyDecision.REQUIRE_APPROVAL) if requires_approval is None else requires_approval
        self.task_rules[task_type] = ApprovalDecision(
            decision=decision,
            reason=reason or f"Configured task policy: {decision.value}",
            requires_approval=req_approval,
        )

    def set_network_decision(
        self,
        host: str,
        decision: PolicyDecision,
        reason: str = "",
    ) -> None:
        """Set decision for network host access."""
        self.network_rules[host] = ApprovalDecision(
            decision=decision,
            reason=reason or f"Configured network policy: {decision.value}",
            requires_approval=(decision == PolicyDecision.REQUIRE_APPROVAL),
        )

    def set_default_decision(self, decision: PolicyDecision) -> None:
        """Set the default fallback decision."""
        self.default_decision = decision

    def check_tool(
        self,
        tool_name_or_proposal: Any,
        context: Optional[Dict[str, Any]] = None,
    ) -> ApprovalDecision:
        """Check execution authorization for a tool or ActionProposal."""
        self.checked_proposals.append(tool_name_or_proposal)

        # Hash verification check when verify_hashes is True
        if self.verify_hashes:
            if hasattr(tool_name_or_proposal, "verify_hash"):
                if not tool_name_or_proposal.verify_hash():
                    return ApprovalDecision(
                        decision=PolicyDecision.DENY,
                        reason="Proposal hash tampering detected: recorded hash does not match computed parameters",
                        requires_approval=False,
                    )
            elif isinstance(tool_name_or_proposal, dict) and "canonical_proposal_hash" in tool_name_or_proposal:
                rec_hash = tool_name_or_proposal["canonical_proposal_hash"]
                args = tool_name_or_proposal.get("arguments", {})
                tb = tool_name_or_proposal.get("target_binding")
                t_name = tool_name_or_proposal.get("tool_name") or tool_name_or_proposal.get("tool_id", "")
                from sunday.cognition.schemas import compute_canonical_proposal_hash
                comp = compute_canonical_proposal_hash(tool_id=t_name, arguments=args, target_binding=tb)
                if comp != rec_hash:
                    return ApprovalDecision(
                        decision=PolicyDecision.DENY,
                        reason="Proposal hash tampering detected: recorded hash does not match computed parameters",
                        requires_approval=False,
                    )

        # Path traversal check on target binding
        target_binding = ""
        if hasattr(tool_name_or_proposal, "target_binding"):
            target_binding = getattr(tool_name_or_proposal, "target_binding") or ""
        elif isinstance(tool_name_or_proposal, dict):
            target_binding = tool_name_or_proposal.get("target_binding", "")
        if target_binding and (".." in target_binding or target_binding.startswith("/") or ":\\" in target_binding):
            return ApprovalDecision(
                decision=PolicyDecision.DENY,
                reason=f"Path traversal detected in target binding: {target_binding}",
                requires_approval=False,
            )

        # Extract tool name from str, dict, or object
        tool_name = ""
        if isinstance(tool_name_or_proposal, str):
            tool_name = tool_name_or_proposal
        elif hasattr(tool_name_or_proposal, "tool_name"):
            tool_name = getattr(tool_name_or_proposal, "tool_name")
        elif hasattr(tool_name_or_proposal, "tool_id"):
            tool_name = getattr(tool_name_or_proposal, "tool_id")
        elif isinstance(tool_name_or_proposal, dict):
            tool_name = tool_name_or_proposal.get("tool_name") or tool_name_or_proposal.get("tool_id", "")
        else:
            tool_name = str(tool_name_or_proposal)

        # Check explicit rules with normalized name
        normalized_name = tool_name.strip().lower()
        if normalized_name in self.tool_rules:
            return self.tool_rules[normalized_name]

        return ApprovalDecision(
            decision=self.default_decision,
            reason=f"Default tool policy: {self.default_decision.value}",
            requires_approval=(self.default_decision == PolicyDecision.REQUIRE_APPROVAL),
        )

    def check_task(
        self,
        task_type: str,
        context: Optional[Dict[str, Any]] = None,
    ) -> ApprovalDecision:
        """Check authorization for task intake."""
        self.checked_tasks.append((task_type, context))
        if task_type in self.task_rules:
            return self.task_rules[task_type]

        return ApprovalDecision(
            decision=self.default_decision,
            reason=f"Default task policy: {self.default_decision.value}",
            requires_approval=(self.default_decision == PolicyDecision.REQUIRE_APPROVAL),
        )

    def check_network(self, host: str) -> ApprovalDecision:
        """Check network egress authorization."""
        self.checked_networks.append(host)
        if host in self.network_rules:
            return self.network_rules[host]

        return ApprovalDecision(
            decision=self.default_decision,
            reason=f"Default network policy: {self.default_decision.value}",
            requires_approval=(self.default_decision == PolicyDecision.REQUIRE_APPROVAL),
        )

    @property
    def last_proposal(self) -> Optional[Any]:
        """Return the most recently inspected proposal or tool name."""
        return self.checked_proposals[-1] if self.checked_proposals else None

    @property
    def proposal_count(self) -> int:
        """Return count of inspected proposals."""
        return len(self.checked_proposals)

    def reset(self) -> None:
        """Clear recorded proposals and configured rules."""
        self.checked_proposals.clear()
        self.checked_tasks.clear()
        self.checked_networks.clear()
        self.tool_rules.clear()
        self.task_rules.clear()
        self.network_rules.clear()
        self.default_decision = PolicyDecision.ALLOW


# ---------------------------------------------------------------------------
# 3. ModelGateway E2E Fixture Helper
# ---------------------------------------------------------------------------

class E2EModelGateway(ModelGateway):
    """ModelGateway subclass pre-wired with DeterministicCognitiveProvider.

    Supports direct gateway method calls, property access to provider,
    and tuple unpacking `gateway, provider = e2e_gateway`.
    """

    def __init__(self, provider: DeterministicCognitiveProvider, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.provider = provider
        self.registry.register(provider, overwrite=True)
        self.catalog.register(
            ModelEntry(
                id=f"{provider.name}:{provider.model_name}",
                name=provider.model_name,
                provider=provider.name,
                capabilities=[
                    ModelCapability.TEXT_GENERATION,
                    ModelCapability.STREAMING,
                    ModelCapability.EMBEDDING,
                    ModelCapability.STRUCTURED_OUTPUT,
                    ModelCapability.TOOL_CALLING,
                ],
                is_local=True,
                health=ModelHealth.HEALTHY,
                health_status=HealthStatus.AVAILABLE,
            )
        )

    def __iter__(self):
        return iter((self, self.provider))

    def __getitem__(self, index: int) -> Any:
        return (self, self.provider)[index]


# ---------------------------------------------------------------------------
# 4. Database Fixture Helper
# ---------------------------------------------------------------------------

@dataclass
class E2EDatabaseInfo:
    """Database descriptor returned by e2e_db fixture."""
    engine: AsyncEngine
    session_factory: async_sessionmaker[AsyncSession]
    is_postgres: bool
    url: str

    def __getitem__(self, key: str) -> Any:
        return getattr(self, key)

    def get(self, key: str, default: Any = None) -> Any:
        return getattr(self, key, default)


# ---------------------------------------------------------------------------
# 5. Pytest Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
async def e2e_db(tmp_path: Path) -> AsyncIterator[E2EDatabaseInfo]:
    """Function-scoped dual-mode database fixture.

    Uses PostgreSQL via SUNDAY_TEST_DB_URL if present, otherwise creates a local
    hermetic SQLite database using aiosqlite and NullPool.
    """
    reset_engine()
    pg_url = os.environ.get("SUNDAY_TEST_DB_URL")
    use_pg = bool(pg_url and pg_url.startswith("postgresql"))

    if use_pg:
        url = str(pg_url)
    else:
        db_file = tmp_path / "e2e_test_sunday.db"
        url = f"sqlite+aiosqlite:///{db_file}"

    engine = create_async_engine(url, poolclass=NullPool, echo=False)

    # Register all available models with Base
    try:
        from sunday.db import models as _db_models  # noqa: F401
    except ImportError:
        pass
    try:
        from sunday.memory import models as _mem_models  # noqa: F401
    except ImportError:
        pass

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    db_info = E2EDatabaseInfo(
        engine=engine,
        session_factory=factory,
        is_postgres=use_pg,
        url=url,
    )

    try:
        yield db_info
    finally:
        try:
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.drop_all)
        except Exception:
            pass
        await engine.dispose()
        reset_engine()


@pytest.fixture
def e2e_gateway() -> E2EModelGateway:
    """Function-scoped ModelGateway wired with DeterministicCognitiveProvider.

    Can be used as `gateway = e2e_gateway` or unpacked as `gateway, provider = e2e_gateway`.
    """
    provider = DeterministicCognitiveProvider()
    gateway = E2EModelGateway(provider=provider)
    return gateway


@pytest.fixture
def e2e_policy() -> ConfigurableExecutionPolicy:
    """Function-scoped ConfigurableExecutionPolicy fixture."""
    return ConfigurableExecutionPolicy()


@pytest.fixture
def e2e_events() -> Tuple[EventPublisher, List[Event]]:
    """Function-scoped event capture fixture returning (publisher, events_list)."""
    publisher = EventPublisher()
    events: List[Event] = []
    publisher.subscribe(events.append)
    return publisher, events
