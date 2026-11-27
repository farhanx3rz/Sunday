"""Deep integration tests covering fixes across Tool Calling, Intent, Chat, Memory, Metacognition, and Voice."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import importlib
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from sunday.cognition.capability_registry import CapabilityRegistry
from sunday.cognition.context import ContextWindowManager
from sunday.cognition.cycle import AdaptiveCycleController, _resolve_natural_path_alias
from sunday.cognition.evaluation import MetacognitiveEvaluator
from sunday.cognition.introspection import IntrospectionEngine
from sunday.cognition.planning import PlanGraph
from sunday.cognition.replanning import BoundedReplanningEngine
from sunday.cognition.schemas import ActionProposal, CognitiveResult, PlanStep, StepObservation, StepStatus
from sunday.cognition.self_model import SelfModelGenerator
from sunday.core.health_monitor import SystemHealthMonitor
from sunday.core.security import token_store
from sunday.db.connection import Base
from sunday.db.models import Conversation, Device, Message
from sunday.intelligence.model_catalog import ModelCapability, ModelCatalog, ModelEntry
from sunday.intelligence.task_classifier import PrivacyLevel, TaskCategory, TaskClassifier
from sunday.memory.bridge import CognitiveMemoryBridge
from sunday.memory.models import MemoryEmbedding, MemoryItem, MemoryRelation, MemoryStatus, MemoryType
from sunday.memory.repository import OptimisticLockError
from sunday.tools.contracts import ExecutionLocation, ToolResult
from sunday.tools.registry import create_default_tool_registry
from sunday.tools.results import to_step_observation
from sunday.voice.kokoro import KokoroService
from sunday.voice.whistle import WhistleService

app_mod = importlib.import_module("sunday.api.app")


@pytest.mark.asyncio
async def test_tool_calling_paths_contextvars_observations_replan_and_returncode(tmp_path: Path):
    # 1. Full Windows paths are preserved, bare drives normalized, and bare filenames + desktop joined
    worker_env = {
        "os_name": "windows",
        "user_home": "C:\\Users\\Alice",
        "desktop": "C:\\Users\\Alice\\Desktop",
        "downloads": "C:\\Users\\Alice\\Downloads",
        "documents": "C:\\Users\\Alice\\Documents",
        "drives": ["C:\\", "D:\\"],
    }
    assert _resolve_natural_path_alias("C:\\Users\\Alice\\Desktop\\report.pdf", device_env=worker_env) == "C:\\Users\\Alice\\Desktop\\report.pdf"
    assert _resolve_natural_path_alias("D:", device_env=worker_env) == "D:\\"
    assert _resolve_natural_path_alias(".", "inspect D:\\work\\notes.md", device_env=worker_env) == "D:\\work\\notes.md"

    reg = create_default_tool_registry()
    dummy_executor = SimpleNamespace(registry=reg)
    ctrl = AdaptiveCycleController(tool_executor=dummy_executor)
    norm_args = ctrl._normalize_tool_arguments(
        "files.create",
        {"path": "notes.txt", "content": "hi"},
        "create a file called notes.txt on my desktop",
    )
    # Without worker device_env in ContextVar it falls back to local Desktop/notes.txt
    assert norm_args["path"].endswith("Desktop\\notes.txt") or norm_args["path"].endswith("Desktop/notes.txt")

    # 2. _infer_live_steps_from_request does not false-positive on "desktop"
    assert ctrl._infer_live_steps_from_request("Summarize desktop GPU specs and VRAM") == []

    # 3. ContextWindowManager.update_observations preserves paged observations into compile()
    cm = ContextWindowManager(max_tokens=2048)
    obs_list = [
        StepObservation(step_id=str(i), action="files.list_directory", status="completed", output=f"entry-{i}")
        for i in range(1, 6)
    ]
    cm.update_observations(obs_list, max_recent=2)
    compiled = cm.compile()
    assert "### Step Observations" in compiled
    assert "entry-5" in compiled

    # 4. Concurrent execute_cycle calls isolate ContextVar task contexts
    seen_contexts: dict[str, dict[str, dict]] = {}

    class SlowGateway:
        async def generate(self, prompt: str, **kwargs):
            key = "alpha" if "Task Alpha" in prompt else "beta"
            before = dict(conc_ctrl._current_task_context())
            # Yield cleanly while another concurrent execute_cycle runs
            await asyncio.sleep(0.03)
            after = dict(conc_ctrl._current_task_context())
            seen_contexts[key] = {"before": before, "after": after}
            return SimpleNamespace(
                text='{"is_direct_answer": true, "direct_answer": "ok", "goal": "g", "task_category": "general", "steps": []}',
                usage=SimpleNamespace(total_tokens=20),
            )

    conc_ctrl = AdaptiveCycleController(model_gateway=SlowGateway())
    await asyncio.gather(
        conc_ctrl.execute_cycle(uuid.uuid4(), "Task Alpha", context={"account_id": "acc-alpha", "autonomy_mode": "restricted"}),
        conc_ctrl.execute_cycle(uuid.uuid4(), "Task Beta", context={"account_id": "acc-beta", "autonomy_mode": "full_autonomy"}),
    )
    assert seen_contexts["alpha"]["before"]["account_id"] == "acc-alpha"
    assert seen_contexts["alpha"]["after"]["account_id"] == "acc-alpha"
    assert seen_contexts["alpha"]["after"]["autonomy_mode"] == "restricted"
    assert seen_contexts["beta"]["before"]["account_id"] == "acc-beta"
    assert seen_contexts["beta"]["after"]["account_id"] == "acc-beta"
    assert seen_contexts["beta"]["after"]["autonomy_mode"] == "full_autonomy"
    assert conc_ctrl._current_task_context() == {}  # cleanly reset after completion

    # 5. Replanning preserves completed AND downstream pending steps with rewired dependencies
    engine = BoundedReplanningEngine(max_replans=5)
    graph = PlanGraph([
        PlanStep(step_id="1", description="Done step", status="completed", tool="system.clock", success_criteria=["ok"]),
        PlanStep(step_id="2", description="Failing step", status="failed", tool="files.read_text", depends_on=["1"], success_criteria=["ok"]),
        PlanStep(step_id="3", description="Downstream summarize", status="pending", tool="files.list_directory", depends_on=["2"], success_criteria=["ok"]),
    ])
    patched = engine.replan(
        graph,
        failed_step_id="2",
        new_steps=[PlanStep(step_id="2_alt_1", description="Search instead", tool="files.search", depends_on=["1"], success_criteria=["ok"])],
        failed_action_signature="files.read_text:{}",
    )
    assert "1" in patched.steps and "2_alt_1" in patched.steps and "3" in patched.steps
    assert patched.steps["3"].depends_on == ["2_alt_1"]

    # 6. Subprocess non-zero return_code propagates as failure across results.py and evaluation.py
    tr = ToolResult(
        invocation_id=uuid.uuid4(),
        task_id=uuid.uuid4(),
        step_id="1",
        tool_id="system.run_command",
        tool_version="1.0",
        execution_location=ExecutionLocation.PAIRED_DEVICE,
        success=True,
        output={"command": "pytest", "return_code": 1, "stdout": "", "stderr": "1 failed"},
        summary="ran pytest",
        exit_code=0,
    )
    step_obs = to_step_observation(tr)
    assert step_obs.success is False
    assert step_obs.exit_code == 1
    eval_out = MetacognitiveEvaluator.evaluate_step(
        ["Command completed"],
        StepObservation(step_id="1", success=True, output={"command": "pytest", "return_code": 2, "stderr": "boom"}),
    )
    assert eval_out["passed"] is False
    assert eval_out["outcome"] == "FAILURE"


@pytest.mark.asyncio
async def test_intent_chat_team_mode_privacy_and_autonomy_persistence(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    # 1. Text-only conceptual prompts do not trigger VISION
    req_docker = TaskClassifier.classify("Explain how a Docker image works")
    assert req_docker.category != TaskCategory.VISION
    assert req_docker.requires_vision is False

    req_vis = TaskClassifier.classify("Inspect my screen and explain the error")
    assert req_vis.category == TaskCategory.VISION
    assert req_vis.requires_vision is True

    # 2. Chat intent classifier distinguishes conceptual/introspection questions vs real desktop actions
    class FakeGw:
        catalog = ModelCatalog()

        async def generate(self, prompt: str, **kwargs):
            return SimpleNamespace(text="CONVERSATION (NOT ACTION)")

    monkeypatch.setattr(app_mod, "get_model_gateway", lambda: FakeGw())
    assert await app_mod._classify_actionable_task_request_in_chat("How do I build a desktop app in Tauri?") is False
    assert await app_mod._classify_actionable_task_request_in_chat("Can you access my documents?") is False
    assert await app_mod._classify_actionable_task_request_in_chat("Tell me about Rust ownership") is False
    assert await app_mod._classify_actionable_task_request_in_chat("check my desktop") is True
    assert await app_mod._classify_actionable_task_request_in_chat("list files in C:\\work") is True

    # 3. Chat Team Mode stays local on SENSITIVE prompts + Full Autonomy persists turns to memory bridge
    from sunday.core.config import reset_settings, settings as live_settings
    from sunday.intelligence.credentials import CredentialResolver
    from sunday.intelligence.model_gateway import ModelGateway
    from sunday.intelligence.providers.openai_compatible import GrokProvider
    from sunday.intelligence.types import StreamChunk

    monkeypatch.setenv("SUNDAY_PROFILE", "hybrid")
    monkeypatch.setenv("SUNDAY_OPERATING_MODE", "auto")
    monkeypatch.setenv("SUNDAY_AUTONOMY_MODE", "full_autonomy")
    monkeypatch.setenv("SUNDAY_OFFLINE_LOCK", "unlocked")
    reset_settings()
    app_mod.settings = importlib.import_module("sunday.core.config").settings

    gw = ModelGateway()
    gw.catalog.register(
        ModelEntry(
            id="ollama:qwen3.5-9b:latest",
            name="qwen3.5-9b:latest",
            provider="ollama",
            is_local=True,
            capabilities=[ModelCapability.TEXT_GENERATION, ModelCapability.CODE, ModelCapability.STREAMING],
        )
    )
    gw.register_provider("grok", GrokProvider(api_key="xai-test-team-key"))
    CredentialResolver.set_api_key("grok", "xai-test-team-key")

    stream_providers: list[str] = []

    async def fake_stream(prompt: str, provider: str | None = None, model: str | None = None, **kwargs):
        stream_providers.append(str(provider))
        yield StreamChunk(text="local safe answer", done=True)

    gw.stream = fake_stream
    gw.generate = AsyncMock(return_value=SimpleNamespace(text="CONVERSATION"))
    monkeypatch.setattr(app_mod, "get_model_gateway", lambda: gw)
    monkeypatch.setattr(app_mod, "get_memory_bridge", lambda: None)

    token_store._tokens.clear()
    tok = token_store.generate_token("chat-audit")
    client = TestClient(app_mod.app)
    res = client.post(
        "/conversation/stream",
        headers={"Authorization": f"Bearer {tok}"},
        json={"message": "debug code with api_key=sk-live-secret-9999", "model": "auto"},
    )
    assert res.status_code == 200
    assert stream_providers == ["ollama"]
    assert all("Stage A" not in str(call) for call in gw.generate.call_args_list)
    CredentialResolver.delete_api_key("grok")

    # 4. Full Autonomy actionable chat execution persists turn to memory bridge
    fake_mem = SimpleNamespace(process_conversation_turn_async=AsyncMock(return_value={"stored_ids": []}))
    fake_task = SimpleNamespace(
        id=uuid.uuid4(),
        status="completed",
        result="Listed 3 items.",
        error=None,
        metadata={},
    )
    fake_oc = SimpleNamespace(
        submit=AsyncMock(return_value=fake_task),
        execute=AsyncMock(return_value=True),
        get=AsyncMock(return_value=fake_task),
    )
    monkeypatch.setattr(app_mod, "get_memory_bridge", lambda: fake_mem)
    monkeypatch.setattr(app_mod, "get_orchestrator", lambda: fake_oc)
    monkeypatch.setattr(app_mod, "_ensure_local_worker_bound_to_account", AsyncMock(return_value=None))

    res_act = client.post(
        "/conversation/stream",
        headers={"Authorization": f"Bearer {tok}"},
        json={"message": "check my desktop", "model": "auto"},
    )
    assert res_act.status_code == 200
    assert "Task executed in Full Autonomy mode" in res_act.text
    fake_mem.process_conversation_turn_async.assert_awaited_once()


@pytest.mark.asyncio
async def test_memory_tenant_collision_privacy_expiry_version_and_embedding():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)

    @event.listens_for(engine.sync_engine, "connect")
    def enable_fk(dbapi_connection, connection_record):
        cur = dbapi_connection.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        cur.close()

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    class EmbedGw:
        catalog = ModelCatalog()

        async def generate(self, prompt: str, **kwargs):
            return SimpleNamespace(text='{"meaningful": false, "candidates": []}')

        async def embed(self, texts: list[str], model: str | None = None):
            return [[0.25, 0.5, 0.75] for _ in texts]

    bridge = CognitiveMemoryBridge(session_factory=factory, model_gateway=EmbedGw())
    acc_a = str(uuid.uuid4())
    acc_b = str(uuid.uuid4())

    try:
        # 1. Cross-tenant colliding conversation_id never appends into Tenant A's thread
        shared_conv_id = str(uuid.uuid4())
        c1, _, _ = await bridge.persist_turn_messages(
            account_id=acc_a, owner_id=acc_a, conversation_id=shared_conv_id,
            user_message="Tenant A secret note", assistant_message="A reply",
        )
        assert c1 == shared_conv_id
        c2, _, _ = await bridge.persist_turn_messages(
            account_id=acc_b, owner_id=acc_b, conversation_id=shared_conv_id,
            user_message="Tenant B injection attempt", assistant_message="B reply",
        )
        assert c2 != shared_conv_id
        async with factory() as session:
            msgs_a = list((await session.scalars(select(Message).where(Message.conversation_id == shared_conv_id))).all())
            assert all("Tenant B" not in m.content for m in msgs_a)

        # 2. prepare_conversation_context(is_online_model=True) filters sensitive/private & expired goals
        past = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=2)
        await bridge.repo.store(
            acc_a, acc_a, MemoryType.WORKING, "Goal: Deploy secret production key",
            sensitivity="sensitive", source_type="conversation",
        )
        await bridge.repo.store(
            acc_a, acc_a, MemoryType.WORKING, "Goal: Expired sprint task",
            sensitivity="internal", source_type="conversation", expires_at=past,
        )
        ctx_online = await bridge.prepare_conversation_context(
            account_id=acc_a, owner_id=acc_a, message="status", is_online_model=True,
        )
        assert ctx_online["unfinished_goals"] == []

        # 3. list_memories filters expired memories & update_memory_content checks empty + optimistic version
        listed = await bridge.list_memories(account_id=acc_a, owner_id=acc_a)
        assert all("Expired" not in m["content"] for m in listed)

        live_item = await bridge.repo.store(
            acc_a, acc_a, MemoryType.SEMANTIC, "Initial project fact", sensitivity="internal"
        )
        with pytest.raises(ValueError):
            await bridge.update_memory_content(account_id=acc_a, owner_id=acc_a, memory_id=live_item.id, content="   ")
        with pytest.raises(OptimisticLockError):
            await bridge.update_memory_content(
                account_id=acc_a, owner_id=acc_a, memory_id=live_item.id, content="Updated fact", expected_version=99,
            )
        upd = await bridge.update_memory_content(
            account_id=acc_a, owner_id=acc_a, memory_id=live_item.id, content="Token sk-live1234567890abcdefghij", expected_version=1,
        )
        assert "***REDACTED***" in upd["content"]

        # 4. process_conversation_turn_async stores embedding via SqlMemoryRepository.add_embedding
        turn_res = await bridge.process_conversation_turn_async(
            account_id=acc_a,
            owner_id=acc_a,
            conversation_id=shared_conv_id,
            user_message="I prefer concise direct answers please",
            assistant_message="Got it.",
        )
        assert len(turn_res["stored_ids"]) >= 1
        async with factory() as session:
            embs = list((await session.scalars(
                select(MemoryEmbedding).where(MemoryEmbedding.memory_id == turn_res["stored_ids"][0])
            )).all())
            assert len(embs) == 1 and embs[0].dimension == 3
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_metacognition_sensenova_autonomy_health_isolation_and_cot_strip(tmp_path: Path):
    # 1. SelfModel includes SenseNova & llama.cpp in local_models and exposes autonomy_mode
    reg = CapabilityRegistry()
    reg.discover_builtin_capabilities(tool_registry=create_default_tool_registry())
    hm = SystemHealthMonitor()

    cat = ModelCatalog()
    cat.register(
        ModelEntry(
            id="sensenova:SenseNova-Loop-9B",
            name="SenseNova-Loop-9B",
            provider="sensenova",
            is_local=True,
            capabilities=[ModelCapability.TEXT_GENERATION, ModelCapability.STREAMING],
        )
    )
    gw = SimpleNamespace(catalog=cat, credential_resolver=SimpleNamespace(has_api_key=lambda p: False))

    sm = SelfModelGenerator(reg, hm).generate(
        model_gateway=gw,
        operating_mode="local",
        offline_lock="locked",
        autonomy_mode="full_autonomy",
    )
    assert "SenseNova-Loop-9B" in sm.operational_state["local_models"]
    assert sm.operational_state["active_model"] == "SenseNova-Loop-9B"
    assert sm.operational_state["autonomy_mode"] == "full_autonomy"

    intro = IntrospectionEngine(reg)
    assert IntrospectionEngine.is_introspection_query("What autonomy mode and permissions are active?")
    ans = intro.answer("What permissions do you have?", self_model=sm)
    assert ans["category"] == "permissions"
    assert "full_autonomy" in ans["answer"]

    # 2. SystemHealthMonitor never leaks Tenant A's worker to Tenant B or via stale cache
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'hm.db'}", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    acc_a = uuid.uuid4()
    acc_b = uuid.uuid4()
    try:
        async with factory() as session, session.begin():
            session.add(
                Device(
                    id=str(uuid.uuid4()),
                    account_id=str(acc_a),
                    name="Sunday-Local-Worker",
                    credential_hash="h",
                    credential_epoch=1,
                    revoked=False,
                    last_seen_at=datetime.now(timezone.utc).replace(tzinfo=None),
                )
            )
        from sunday.devices.repository import SqlDeviceRepository

        dev_repo = SqlDeviceRepository(factory)
        res_a = await hm.check_all(model_gateway=gw, session_factory=factory, device_repo=dev_repo, account_id=acc_a, capability_registry=reg)
        assert res_a["pc_worker"]["healthy"] is True

        # Different account_id must bypass cache & return unhealthy when Tenant B has no paired worker
        res_b = await hm.check_all(model_gateway=gw, session_factory=factory, device_repo=dev_repo, account_id=acc_b, capability_registry=reg)
        assert res_b["pc_worker"]["healthy"] is False
    finally:
        await engine.dispose()

    # 3. generate_reflection strips CoT tags without erasing file names containing "thought"
    obs = [
        StepObservation(step_id="1", action="files.read_text", status="completed", success=True, output={"path": "thoughts.md", "content": "note", "size_bytes": 4}),
        StepObservation(step_id="2", action="system.echo", status="completed", success=True, output={"echo": "<think>secret scratchpad</think>done"}),
    ]
    refl = MetacognitiveEvaluator.generate_reflection(obs)
    assert "thoughts.md" in refl
    assert "<think>" not in refl
    assert "secret scratchpad" not in refl


@pytest.mark.asyncio
async def test_voice_whistle_kokoro_and_nonblocking_synthesis(monkeypatch: pytest.MonkeyPatch):
    # 1. Whistle passes local_files_only=True by default
    captured_init: dict = {}

    class FakeWhisperModel:
        def __init__(self, *args, **kwargs):
            captured_init.update(kwargs)

    fake_fw = SimpleNamespace(WhisperModel=FakeWhisperModel)
    monkeypatch.setitem(__import__("sys").modules, "faster_whisper", fake_fw)
    monkeypatch.delenv("SUNDAY_STT_ALLOW_DOWNLOAD", raising=False)
    ws = WhistleService(executable=Path("nonexistent.exe"), model=Path("nonexistent.cact"))
    assert captured_init.get("local_files_only") is True

    # 2. Language tag normalization & 44-byte minimum WAV check
    with pytest.raises(ValueError, match="between 44 bytes"):
        await ws.transcribe(b"RIFF\x00\x00\x00\x00WAVE", language="en-US")

    # 3. Polite speech preserved on high speech probability, dropped on silence or YouTube phantom
    ws._whisper_model = SimpleNamespace(
        transcribe=lambda *a, **kw: (
            [
                SimpleNamespace(text="Thank you.", no_speech_prob=0.05, words=[]),
                SimpleNamespace(text="Thank you", no_speech_prob=0.80, words=[]),
                SimpleNamespace(text="Thanks for watching!", no_speech_prob=0.02, words=[]),
            ],
            SimpleNamespace(language="en"),
        )
    )
    fake_wav = b"RIFF" + (b"\x00" * 4) + b"WAVE" + (b"\x00" * 40)
    tr = await ws.transcribe(fake_wav, language="en-US")
    assert tr["text"] == "Thank you."
    assert tr["language"] == "en"

    # 4. Kokoro markdown cleaner
    cleaned = KokoroService._clean_speech_text("## Update\nSee **docs** (`app.py`) and [Guide](https://example.com)!")
    assert cleaned == "Update See docs (app.py) and Guide!"
