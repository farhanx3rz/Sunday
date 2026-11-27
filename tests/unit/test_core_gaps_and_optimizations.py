"""Unit tests covering architectural gap fixes, latency optimizations, and resumable timeout handling."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, Dict, List
from uuid import UUID, uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from sunday.cognition.budgets import ExecutionBudget
from sunday.cognition.capability_registry import CapabilityRegistry, CapabilitySpec, CapabilityStatus
from sunday.cognition.cycle import AdaptiveCycleController
from sunday.cognition.evaluation import MetacognitiveEvaluator
from sunday.cognition.introspection import IntrospectionEngine
from sunday.cognition.schemas import ActionProposal, StepObservation
from sunday.cognition.self_model import SelfModelGenerator
from sunday.core.health_monitor import SystemHealthMonitor
from sunday.core.orchestrator import Orchestrator
from sunday.core.persistence import AsyncTaskManager, InMemoryTaskStore
from sunday.core.policies import ApprovalDecision, ExecutionPolicy, PolicyDecision
from sunday.core.task_models import TaskCreate, TaskStatus, TaskType
from sunday.db.connection import Base
from sunday.devices.repository import SqlDeviceRepository
from sunday.devices.service import DeviceService
from sunday.intelligence.health import HealthMonitor, HealthStatus
from sunday.intelligence.model_catalog import ModelCapability, ModelCatalog, ModelEntry
from sunday.intelligence.model_gateway import ModelGateway
from sunday.intelligence.modes import OfflineLock, OperatingMode
from sunday.intelligence.providers.base import ProviderAdapter, TimeoutError as ProviderTimeoutError
from sunday.intelligence.providers.openai_compatible import SenseNovaProvider
from sunday.intelligence.registry import ProviderRegistry
from sunday.intelligence.router import ModelRouter, RoutingPreferences
from sunday.intelligence.task_classifier import TaskClassifier
from sunday.intelligence.types import GenerationResult, StreamChunk
from sunday.memory.extraction import extract_conversational_memories, extract_entities_model
from sunday.tools import ToolExecutor, create_default_tool_registry
from sunday_worker.config import WorkerConfig
from sunday_worker.transport import WorkerTransport


class _AllowAllPolicy(ExecutionPolicy):
    def check_task(self, task_type: str, context: Dict[str, Any] | None = None) -> ApprovalDecision:
        return ApprovalDecision(decision=PolicyDecision.ALLOW)

    def check_tool(self, tool_name: Any, context: Dict[str, Any] | None = None) -> ApprovalDecision:
        return ApprovalDecision(decision=PolicyDecision.ALLOW)

    def check_network(self, host: str) -> ApprovalDecision:
        return ApprovalDecision(decision=PolicyDecision.ALLOW)


class _FakeProvider(ProviderAdapter):
    def __init__(self, name: str = "sensenova", is_local: bool = True) -> None:
        super().__init__(
            name=name,
            display_name=name,
            base_url="http://127.0.0.1:8008/v1",
            timeout=10.0,
            is_local=is_local,
            supported_capabilities={
                ModelCapability.TEXT_GENERATION,
                ModelCapability.STRUCTURED_OUTPUT,
                ModelCapability.TOOL_CALLING,
                ModelCapability.CODE,
            },
        )
        self.calls: List[Dict[str, Any]] = []
        self.fail_first_timeout = False

    async def generate(
        self,
        prompt: str,
        model: str,
        temperature: float = 0.0,
        max_tokens: int | None = None,
        **kwargs: Any,
    ) -> GenerationResult:
        self.calls.append({"prompt": prompt, "model": model, "max_tokens": max_tokens, "kwargs": dict(kwargs)})
        if self.fail_first_timeout and len(self.calls) == 1:
            raise ProviderTimeoutError("Simulated planning timeout on attempt 1", self.name)
        return GenerationResult(
            text='{"is_direct_answer": false, "goal": "Read file", "steps": [{"step_id": "1", "description": "Read note", "tool_id": "files.read_text", "arguments": {"path": "note.txt"}, "depends_on": [], "success_criteria": ["Read note"]}]}',
            model=model,
            provider=self.name,
            usage={"prompt_tokens": 120, "completion_tokens": 45, "total_tokens": 165},
        )

    async def stream(self, prompt: str, model: str, **kwargs: Any):
        yield StreamChunk(text="", done=True)

    async def health(self, model: str | None = None):
        return None

    async def list_models(self) -> List[str]:
        return ["SenseNova-Loop-9B"]


@pytest.mark.asyncio
async def test_sql_device_repository_preserves_autonomy_mode(tmp_path: Path) -> None:
    db_path = tmp_path / "dev_repo.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path.as_posix()}", poolclass=NullPool)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sf = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    repo = SqlDeviceRepository(sf)
    acc = uuid4()
    chal_id, secret, _expiry = await repo.create_challenge(acc)
    dev, _ = await repo.enroll(acc, chal_id, secret, "Test-PC")
    await repo.heartbeat(dev, ["worker.diagnostics"])

    env = await repo.create_tool_dispatch(
        account_id=acc,
        device_id=UUID(str(dev.id)),
        task_id=uuid4(),
        tool_id="worker.diagnostics",
        tool_version="1.0.0",
        arguments={"probe": "health"},
        proposal_hash="a" * 64,
        idempotency_key=uuid4(),
        invocation_id=uuid4(),
        idempotent=True,
        required_capability="worker.diagnostics",
        autonomy_mode="full_autonomy",
    )
    assert env.autonomy_mode == "full_autonomy"
    await engine.dispose()


@pytest.mark.asyncio
async def test_orchestrator_cancel_aborts_running_worker_task() -> None:
    started = asyncio.Event()

    class _SlowBrain:
        async def process_task(self, task_id, user_request, context=None, **kwargs):
            started.set()
            await asyncio.sleep(30.0)

    tm = AsyncTaskManager(store=InMemoryTaskStore())
    orch = Orchestrator(task_manager=tm, policy=_AllowAllPolicy(), brain=_SlowBrain())
    await orch.initialize()

    task = await orch.submit(TaskCreate(user_request="Slow op", task_type=TaskType.AUTOMATION))
    assert await orch.execute(task.id) is True
    await asyncio.wait_for(started.wait(), timeout=2.0)

    cancelled = await orch.cancel(task.id)
    assert cancelled is not None
    assert cancelled.status == TaskStatus.CANCELLED
    await asyncio.sleep(0.05)
    assert task.id not in orch.worker._running


def test_introspection_engine_includes_phase_4_to_6_capabilities() -> None:
    reg = CapabilityRegistry()
    for cid, title in (
        ("browser.automation", "Playwright Browser Automation"),
        ("desktop.automation", "Windows UIA & Win32 Control"),
        ("vision.perception", "Local Screen Capture, OCR & Grounding"),
    ):
        reg.register(
            CapabilitySpec(
                id=cid,
                name=title,
                category="action",
                provider="pc-worker",
                status=CapabilityStatus.AVAILABLE,
                description=title,
            )
        )
    sm = SelfModelGenerator(reg, SystemHealthMonitor()).generate()
    engine = IntrospectionEngine(reg)

    ans_all = engine.answer("What can you do right now?", self_model=sm)
    assert "Playwright Browser Automation" in ans_all["answer"]
    assert "Windows UIA & Win32 Control" in ans_all["answer"]
    assert "Local Screen Capture, OCR & Grounding" in ans_all["answer"]

    ans_browser = engine.answer("Can you control my browser?", self_model=sm)
    assert "Playwright Browser Automation" in ans_browser["answer"]


@pytest.mark.asyncio
async def test_worker_transport_invokes_on_offline_lock_callback() -> None:
    triggered: List[bool] = []
    cfg = WorkerConfig(
        cloud_url="wss://cloud.example/devices/connect",
        device_id=str(uuid4()),
        credential_epoch=1,
    )
    transport = WorkerTransport(
        cfg,
        credential="test-cred",
        on_message=lambda msg, send: asyncio.sleep(0),
        offline_locked=lambda: True,
        on_offline_lock=lambda: triggered.append(True),
    )

    async def _run_briefly():
        t = asyncio.create_task(transport.run())
        await asyncio.sleep(0.15)
        transport.stop()
        await asyncio.wait_for(t, timeout=2.0)

    await _run_briefly()
    assert len(triggered) >= 1


def test_domain_scoped_tool_catalog_pruning_and_fallback() -> None:
    gw = ModelGateway()
    reg = create_default_tool_registry(model_gateway=gw)
    from sunday.security.approvals import ApprovalStore
    from sunday.security.permission_broker import PermissionBroker

    store = ApprovalStore()
    broker = PermissionBroker(reg, store)
    executor = ToolExecutor(registry=reg, broker=broker, approval_store=store)
    ctrl = AdaptiveCycleController(model_gateway=gw, execution_policy=broker, tool_executor=executor)

    full_catalog = ctrl._build_live_tool_catalog_prompt("")
    files_catalog = ctrl._build_live_tool_catalog_prompt("Read the text file notes.txt")
    browser_catalog = ctrl._build_live_tool_catalog_prompt("Open https://example.com in the browser")

    assert "files.read_text" in files_catalog
    assert "browser.open_url" not in files_catalog
    assert "desktop.list_windows" not in files_catalog
    assert len(files_catalog) < len(full_catalog) * 0.6

    assert "browser.open_url" in browser_catalog
    assert "files.read_text" not in browser_catalog


def test_sensenova_strip_think_tags_and_router_fast_tier_bonus() -> None:
    raw = "<think>\nLong internal monologue...\n</think>\n{\"is_direct_answer\": true, \"direct_answer\": \"42\"}"
    cleaned = SenseNovaProvider._strip_think_tags(raw)
    assert cleaned.startswith("{\"is_direct_answer\": true")
    assert "<think>" not in cleaned

    catalog = ModelCatalog()
    reg = ProviderRegistry()
    hm = HealthMonitor(reg)
    prov = _FakeProvider("ollama", is_local=True)
    reg.register(prov)

    heavy = ModelEntry(
        id="ollama:qwen3:9b",
        name="qwen3:9b",
        provider="ollama",
        capabilities=[ModelCapability.TEXT_GENERATION],
        is_local=True,
        estimated_vram_mb=6500,
    )
    fast = ModelEntry(
        id="ollama:qwen2.5:3b-fast",
        name="qwen2.5:3b-fast",
        provider="ollama",
        capabilities=[ModelCapability.TEXT_GENERATION],
        is_local=True,
        estimated_vram_mb=2200,
    )
    catalog.register(heavy)
    catalog.register(fast)

    router = ModelRouter(catalog, reg, hm, preferences=RoutingPreferences(prefer_local=True, prefer_fast=True))
    decision = router.route("Summarize this short note", operating_mode=OperatingMode.LOCAL, offline_lock=OfflineLock.UNLOCKED)
    assert decision.selected_model == "qwen2.5:3b-fast"


@pytest.mark.asyncio
async def test_zero_llm_fast_path_in_memory_extraction() -> None:
    class _ExplodingGateway:
        async def generate(self, **kwargs):
            raise AssertionError("LLM should not be called on deterministic fast path")

    gw = _ExplodingGateway()
    conv_res = await extract_conversational_memories(
        "I prefer concise bullet-point answers.",
        gateway=gw,
        prefer_fast=True,
    )
    assert conv_res.meaningful is True
    assert conv_res.used_model is False

    ent_res = await extract_entities_model(
        "Check ModelGateway in model_gateway.py for Task-404.",
        gateway=gw,
        prefer_fast=True,
    )
    names_lower = {e.name.lower() for e in ent_res.entities}
    assert "model_gateway.py" in names_lower


@pytest.mark.asyncio
async def test_cycle_stage_latency_breakdown_bounded_retry_and_deterministic_reflection() -> None:
    gw = ModelGateway()
    gw.clear_provider_models("ollama")
    fake_prov = _FakeProvider("sensenova", is_local=True)
    fake_prov.fail_first_timeout = True
    gw.register_provider("sensenova", fake_prov)
    gw.register_model(
        ModelEntry(
            id="sensenova:SenseNova-Loop-9B",
            name="SenseNova-Loop-9B",
            provider="sensenova",
            capabilities=[
                ModelCapability.TEXT_GENERATION,
                ModelCapability.STRUCTURED_OUTPUT,
                ModelCapability.TOOL_CALLING,
                ModelCapability.CODE,
            ],
            is_local=True,
            health_status=HealthStatus.AVAILABLE,
        )
    )
    gw.preferences.preferred_provider = "sensenova"

    reg = create_default_tool_registry(model_gateway=gw)
    from sunday.security.approvals import ApprovalStore
    from sunday.security.permission_broker import PermissionBroker
    from sunday.tools.contracts import ExecutionLocation, ToolResult

    store = ApprovalStore()
    broker = PermissionBroker(reg, store)
    executor = ToolExecutor(registry=reg, broker=broker, approval_store=store)

    async def _fake_exec(proposal: ActionProposal, **kwargs: Any) -> ToolResult:
        return ToolResult(
            invocation_id=uuid4(),
            task_id=kwargs.get("task_id") or uuid4(),
            step_id=kwargs.get("step_id") or "1",
            tool_id=proposal.tool_id,
            tool_version="1.0.0",
            execution_location=ExecutionLocation.PAIRED_DEVICE,
            success=True,
            output={"path": "note.txt", "content": "Revenue: $840,000", "size_bytes": 17},
            summary="Read note.txt",
        )

    executor.execute = _fake_exec  # type: ignore[method-assign]
    ctrl = AdaptiveCycleController(
        model_gateway=gw,
        execution_policy=broker,
        budget=ExecutionBudget(max_tokens=8000, max_model_calls=6, time_budget_seconds=30.0),
        tool_executor=executor,
    )

    res = await ctrl.execute_cycle(
        task_id=uuid4(),
        user_request="Read note.txt and summarize the revenue figure.",
        context={"operating_mode": "local", "offline_lock": "unlocked", "autonomy_mode": "full_autonomy"},
    )
    assert res.final_status_recommendation == "completed"
    # Attempt 1 timed out, Attempt 2 succeeded, and deterministic reflection skipped the 2nd synthesis LLM call!
    assert len(fake_prov.calls) == 2
    assert fake_prov.calls[0]["kwargs"].get("enable_thinking") is False
    assert "$840,000" in res.summary
    bd = res.verification_evidence.get("latency_breakdown_ms")
    assert isinstance(bd, dict)
    assert bd["planning_ms"] >= 0.0
    assert bd["tool_execution_ms"] >= 0.0
    assert bd["synthesis_ms"] == 0.0


@pytest.mark.asyncio
async def test_cycle_timeout_saves_resumable_plan_checkpoint() -> None:
    def _slow_dispatch(proposal: ActionProposal) -> StepObservation:
        raise ProviderTimeoutError("Tool step timed out", "worker")

    gw = ModelGateway()
    gw.clear_provider_models("ollama")
    fake_prov = _FakeProvider("sensenova", is_local=True)
    gw.register_provider("sensenova", fake_prov)
    gw.register_model(
        ModelEntry(
            id="sensenova:SenseNova-Loop-9B",
            name="SenseNova-Loop-9B",
            provider="sensenova",
            capabilities=[
                ModelCapability.TEXT_GENERATION,
                ModelCapability.STRUCTURED_OUTPUT,
                ModelCapability.TOOL_CALLING,
                ModelCapability.CODE,
            ],
            is_local=True,
            health_status=HealthStatus.AVAILABLE,
        )
    )
    gw.preferences.preferred_provider = "sensenova"

    ctrl = AdaptiveCycleController(
        model_gateway=gw,
        execution_policy=_AllowAllPolicy(),
        tool_dispatcher=_slow_dispatch,
        budget=ExecutionBudget(time_budget_seconds=10.0),
    )

    res = await ctrl.execute_cycle(
        task_id=uuid4(),
        user_request="Read file report.txt",
    )
    assert res.final_status_recommendation == "interrupted"
    assert "plan_checkpoint" in res.verification_evidence
    assert "latency_breakdown_ms" in res.verification_evidence
