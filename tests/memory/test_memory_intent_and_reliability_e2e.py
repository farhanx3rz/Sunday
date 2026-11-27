"""Comprehensive end-to-end tests for intent-scoped memory retrieval, core-block hygiene,
response completeness, and cross-session reliability.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import importlib
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

app_mod = importlib.import_module("sunday.api.app")
from sunday.core.security import token_store
from sunday.db.connection import Base
from sunday.intelligence.task_classifier import PrivacyLevel
from sunday.intelligence.types import StreamChunk
from sunday.memory.bridge import CognitiveMemoryBridge, classify_memory_query_intent
from sunday.memory.models import MemoryType
from sunday.memory.personal_profile import (
    DEFAULT_CORE_MEMORY_BLOCKS,
    PersonalProfile,
    sanitize_profile,
)
from sunday.memory.retrieval import HybridRetriever


def test_intent_classification_coverage():
    assert classify_memory_query_intent("What do u know about me?") == "user_profile"
    assert classify_memory_query_intent("what knowledge do u have about me till now") == "user_profile"
    assert classify_memory_query_intent("Who am I?") == "user_profile"
    assert classify_memory_query_intent("What are my preferences?") == "user_profile"

    assert classify_memory_query_intent("who is sunday?") == "assistant_identity"
    assert classify_memory_query_intent("who are you?") == "assistant_identity"
    assert classify_memory_query_intent("Tell me about yourself") == "assistant_identity"

    assert classify_memory_query_intent("How does Sunday's ModelGateway work?") == "project_architecture"
    assert classify_memory_query_intent("Explain Sunday architecture and Permission Broker") == "project_architecture"
    assert classify_memory_query_intent("What stack am I using for Sunday?") == "project_architecture"

    assert classify_memory_query_intent("What is the capital of France?") == "specific_recall"
    assert classify_memory_query_intent("What is my dog's name?") == "specific_recall"

    assert classify_memory_query_intent("hi") == "chitchat"
    assert classify_memory_query_intent("thanks!") == "chitchat"


@pytest.mark.asyncio
async def test_hybrid_retriever_min_relevance_gating(tmp_path):
    db_file = tmp_path / "min_rel.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file.as_posix()}", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sf = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    try:
        bridge = CognitiveMemoryBridge(session_factory=sf, model_gateway=None)
        acc = str(uuid4())
        await bridge.repo.store(
            account_id=acc,
            owner_id=acc,
            memory_type=MemoryType.SEMANTIC,
            content="ModelGateway: Single inference and provider-routing entry point.",
            importance=0.95,
            source_type="user_statement",
        )
        await bridge.repo.store(
            account_id=acc,
            owner_id=acc,
            memory_type=MemoryType.SEMANTIC,
            content="Capability Registry: Maintains the system's available capability definitions.",
            importance=0.90,
            source_type="user_statement",
        )
        await bridge.repo.store(
            account_id=acc,
            owner_id=acc,
            memory_type=MemoryType.SEMANTIC,
            content="User fact: My dog's name is Atlas.",
            importance=0.75,
            source_type="user_statement",
        )

        async with sf() as session:
            # Unrelated query with min_relevance > 0 must NOT dump high-importance items
            unrelated = await bridge.retriever.retrieve(
                session,
                account_id=acc,
                owner_id=acc,
                query="What is the capital of France?",
                limit=5,
                min_relevance=0.25,
            )
            assert unrelated.total_recalled == 0

            # Relevant query finds the exact matching item cleanly without apostrophe 's false matches
            relevant = await bridge.retriever.retrieve(
                session,
                account_id=acc,
                owner_id=acc,
                query="What is my dog's name?",
                limit=5,
                min_relevance=0.25,
            )
            assert relevant.total_recalled == 1
            assert "Atlas" in relevant.items[0].content
            assert all("Capability Registry" not in it.content for it in relevant.items)

            # Default min_relevance=0.0 preserves backward-compatible broad recall
            unbounded = await bridge.retriever.retrieve(
                session,
                account_id=acc,
                owner_id=acc,
                query="What is the capital of France?",
                limit=5,
            )
            assert unbounded.total_recalled == 3
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_intent_scoped_context_assembly_isolates_architecture_spam(tmp_path):
    db_file = tmp_path / "intent_scope.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file.as_posix()}", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sf = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    personal_msg = """1. Core identity and creator
Farhan — Creator and Owner
- My name is Farhan.
- Values technical independence, privacy, reliability, and control.
2. Design preferences
- Dark themes are preferred for relevant existing projects, with carefully chosen accent colors."""

    arch_msg = """# SUNDAY — ARCHITECTURE KNOWLEDGE
## 1. System Overview
Sunday is a hybrid autonomous AI system combining a centralized cloud backend and local PC worker.
## 4. Model Intelligence
**ModelGateway**
- The single model-inference and provider-routing entry point.
## 5. Tool and Execution Architecture
**Permission Broker**
- Central authorization authority. Evaluates proposed actions and returns ALLOW or DENY.
## 7. Security and Autonomy
**Restricted Autonomy**
- Default operating configuration. Requires approval for elevated operations.
## 10. Architecture Relationships
- Cognitive Core **uses** Memory Service.
- Permission Broker **authorizes** proposed actions."""

    try:
        bridge = CognitiveMemoryBridge(session_factory=sf, model_gateway=None)
        acc = str(uuid4())
        await bridge.process_conversation_turn_async(
            account_id=acc,
            owner_id=acc,
            conversation_id=str(uuid4()),
            user_message=personal_msg,
            assistant_message="Saved.",
        )
        await bridge.process_conversation_turn_async(
            account_id=acc,
            owner_id=acc,
            conversation_id=str(uuid4()),
            user_message=arch_msg,
            assistant_message="Architecture saved.",
        )
        await bridge.repo.store(
            account_id=acc,
            owner_id=acc,
            memory_type=MemoryType.EPISODIC,
            content="Private note: dental appointment Tuesday.",
            sensitivity=PrivacyLevel.PRIVATE.value,
            importance=0.95,
            source_type="user_statement",
        )

        # Core blocks must remain clean of architecture spam after arch ingestion
        prof, _ = await bridge.profile_service.get_profile(acc, acc)
        assert "Permission Broker" not in prof.core_memory_blocks["human"]
        assert "**uses**" not in prof.core_memory_blocks["active_goals"]
        assert "Default operating configuration" not in prof.core_memory_blocks["persona"]

        # 1. user_profile intent: focuses on Farhan, excludes **uses** / Permission Broker spam
        ctx_user = await bridge.prepare_conversation_context(
            account_id=acc,
            owner_id=acc,
            message="What do u know about me?",
            is_online_model=False,
        )
        assert ctx_user["memory_intent"] == "user_profile"
        recalled_user_text = " ".join(r.content for r in ctx_user["recalled_memories"])
        assert "Farhan" in recalled_user_text or "Farhan" in ctx_user["profile_summary"]
        assert "**uses**" not in recalled_user_text
        assert "Permission Broker" not in recalled_user_text
        assert "dental appointment" in recalled_user_text

        # Online boundary still filters private memories on user_profile
        ctx_user_online = await bridge.prepare_conversation_context(
            account_id=acc,
            owner_id=acc,
            message="What do u know about me?",
            is_online_model=True,
        )
        assert all("dental appointment" not in r.content for r in ctx_user_online["recalled_memories"])

        # 2. assistant_identity intent: no user profile wall or component dump
        ctx_who = await bridge.prepare_conversation_context(
            account_id=acc,
            owner_id=acc,
            message="who is sunday?",
            is_online_model=False,
        )
        assert ctx_who["memory_intent"] == "assistant_identity"
        assert ctx_who["profile_summary"] == ""
        assert ctx_who["unfinished_goals"] == []
        assert "<human>" not in ctx_who["core_blocks_text"]
        assert "<persona>" in ctx_who["core_blocks_text"]

        # 3. project_architecture intent: retrieves ModelGateway when asked
        ctx_arch = await bridge.prepare_conversation_context(
            account_id=acc,
            owner_id=acc,
            message="How does Sunday's ModelGateway work?",
            is_online_model=False,
        )
        assert ctx_arch["memory_intent"] == "project_architecture"
        assert any("ModelGateway" in r.content for r in ctx_arch["recalled_memories"])

        # 4. specific_recall with unrelated general question: 0 irrelevant memories
        ctx_unrel = await bridge.prepare_conversation_context(
            account_id=acc,
            owner_id=acc,
            message="What is the capital of France?",
            is_online_model=False,
        )
        assert ctx_unrel["memory_intent"] == "specific_recall"
        assert ctx_unrel["recalled_memories"] == []

        # 5. chitchat intent: empty recalled memories & empty core blocks
        ctx_hi = await bridge.prepare_conversation_context(
            account_id=acc,
            owner_id=acc,
            message="hi",
            is_online_model=False,
        )
        assert ctx_hi["memory_intent"] == "chitchat"
        assert ctx_hi["recalled_memories"] == []
        assert ctx_hi["core_blocks_text"] == ""
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_core_block_trimming_line_boundaries_and_legacy_sanitize(tmp_path):
    db_file = tmp_path / "trim_sanitize.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file.as_posix()}", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sf = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    try:
        bridge = CognitiveMemoryBridge(session_factory=sf, model_gateway=None)
        acc = str(uuid4())

        # Overflow human block beyond 2500 chars: must trim cleanly at line boundaries
        for idx in range(45):
            await bridge.profile_service.update_core_block(
                acc,
                acc,
                block="human",
                action="append",
                content=f"Observation number {idx:02d} confirming clean architecture and reliable testing workflow.",
            )
        prof, _ = await bridge.profile_service.get_profile(acc, acc)
        human_block = prof.core_memory_blocks["human"]
        assert len(human_block) <= 2500
        for line in human_block.splitlines():
            assert line.startswith("- Observation number "), f"Mid-word cut detected: {line!r}"

        # Legacy corrupted profile cleanup (matching exact observed sunday.db corruption)
        corrupted = PersonalProfile(
            explicit_facts=["My name is Farhan", "Values technical independence."],
            active_projects=[
                "Cognitive Core **uses** Memory Service.",
                "** Established the hybrid Cloud Core and PC Device Worker architecture.",
                "Sunday Personal AI",
            ],
            technical_expertise=[
                "ModelGateway: The single model-inference and provider-routing entry point.",
                "Python and FastAPI",
            ],
            core_memory_blocks={
                "persona": (
                    f"{DEFAULT_CORE_MEMORY_BLOCKS['persona']}\n"
                    "Prefers complete, working implementations over superficial demonstrations.\n"
                    "Default operating configuration. Requires approval for designated destructive, external-mutating, or elevated operations."
                ),
                "human": "lection, model eligibility, and inference requests.\n- Maintains registered model provider integrations.",
                "active_goals": "ion proposals. Uses an adaptive nine-stage cognitive cycle.\n- Sunday Core **contains** the Orchestrator.",
                "scratchpad": "",
            },
        )
        repaired, changed = sanitize_profile(corrupted)
        assert changed is True
        assert repaired.active_projects == ["Sunday Personal AI"]
        assert repaired.technical_expertise == ["Python and FastAPI"]
        assert "lection" not in repaired.core_memory_blocks["human"]
        assert "My name is Farhan" in repaired.core_memory_blocks["human"]
        assert "ion proposals" not in repaired.core_memory_blocks["active_goals"]
        assert "**contains**" not in repaired.core_memory_blocks["active_goals"]
        assert "Default operating configuration" not in repaired.core_memory_blocks["persona"]
        assert "Prefers complete" in repaired.core_memory_blocks["persona"]

        # Idempotency check
        repaired_twice, changed_twice = sanitize_profile(repaired)
        assert changed_twice is False
        assert repaired_twice == repaired
    finally:
        await engine.dispose()


def test_conversation_prompt_style_and_stream_token_budget(tmp_path, monkeypatch):
    db_file = tmp_path / "stream_budget.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file.as_posix()}", echo=False)

    async def _init():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    import asyncio
    asyncio.run(_init())
    sf = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    bridge = CognitiveMemoryBridge(session_factory=sf, model_gateway=None)

    class _CaptureGateway:
        def __init__(self):
            self.calls = []

        async def stream(self, **kwargs):
            self.calls.append(kwargs)
            yield StreamChunk(text="Farhan prefers dark themes and complete implementations.", done=True)

    gw = _CaptureGateway()
    monkeypatch.setattr(app_mod, "get_memory_bridge", lambda: bridge)
    monkeypatch.setattr(app_mod, "get_model_gateway", lambda: gw)

    try:
        tok = token_store.generate_token("budget-test")
        client = TestClient(app_mod.app)
        with client.stream(
            "POST",
            "/conversation/stream",
            headers={"Authorization": f"Bearer {tok}"},
            json={"message": "What do u know about me?", "model": "qwen3.5-9b:latest"},
        ) as resp:
            assert resp.status_code == 200
            _ = "".join(resp.iter_text())

        assert len(gw.calls) == 1
        call = gw.calls[0]
        assert call["max_tokens"] >= 1536
        assert "balanced mix of concise paragraphs and selective bullet points" in call["prompt"]
        assert "Focus strictly on the user's intent" in call["prompt"]
        assert "[Response Intent: User Profile Summary]" in call["prompt"]
    finally:
        asyncio.run(engine.dispose())


@pytest.mark.asyncio
async def test_cross_session_lifecycle_reliability_e2e(tmp_path):
    db_file = tmp_path / "lifecycle_e2e.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file.as_posix()}", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sf = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    try:
        acc_a = str(uuid4())
        acc_b = str(uuid4())
        bridge_s1 = CognitiveMemoryBridge(session_factory=sf, model_gateway=None)

        # Session 1: learn personal facts & preferences; secrets must be skipped/redacted
        await bridge_s1.repo.store(
            account_id=acc_a,
            owner_id=acc_a,
            memory_type=MemoryType.SEMANTIC,
            content="User fact: My dog's name is Atlas and I brew Ethiopian pour-over coffee.",
            importance=0.85,
            source_type="user_statement",
        )
        await bridge_s1.process_conversation_turn_async(
            account_id=acc_a,
            owner_id=acc_a,
            conversation_id=str(uuid4()),
            user_message="I usually prefer concise answers.",
            assistant_message="Noted.",
        )
        await bridge_s1.process_conversation_turn_async(
            account_id=acc_a,
            owner_id=acc_a,
            conversation_id=str(uuid4()),
            user_message="My secret API key is sk-live1234567890abcdefghij",
            assistant_message="Not storing secret.",
        )

        # Session 2: simulated process restart (new CognitiveMemoryBridge instance)
        bridge_s2 = CognitiveMemoryBridge(session_factory=sf, model_gateway=None)
        ctx_dog = await bridge_s2.prepare_conversation_context(
            account_id=acc_a,
            owner_id=acc_a,
            message="What is my dog's name?",
            history=[],
        )
        dog_texts = [r.content for r in ctx_dog["recalled_memories"]]
        assert any("Atlas" in t for t in dog_texts)
        assert all("concise answers" not in t for t in dog_texts)

        # Contradiction / correction updates preference
        await bridge_s2.process_conversation_turn_async(
            account_id=acc_a,
            owner_id=acc_a,
            conversation_id=str(uuid4()),
            user_message="Actually, I prefer detailed answers.",
            assistant_message="Updated.",
        )
        prefs = await bridge_s2.list_memories(
            account_id=acc_a, owner_id=acc_a, memory_type=MemoryType.PREFERENCE.value
        )
        assert len(prefs) == 1
        assert "detailed" in prefs[0]["content"].lower()

        # Tenant B isolation
        ctx_b = await bridge_s2.prepare_conversation_context(
            account_id=acc_b,
            owner_id=acc_b,
            message="What is my dog's name?",
            history=[],
        )
        assert ctx_b["recalled_memories"] == []
        assert all("sk-live" not in m["content"] for m in await bridge_s2.list_memories(account_id=acc_a, owner_id=acc_a))

        # Expired temporary memory is never recalled
        past = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=1)
        await bridge_s2.repo.store(
            account_id=acc_a,
            owner_id=acc_a,
            memory_type=MemoryType.WORKING,
            content="Temporary context: having a headache today.",
            expires_at=past,
            source_type="user_statement",
        )
        ctx_exp = await bridge_s2.prepare_conversation_context(
            account_id=acc_a,
            owner_id=acc_a,
            message="What do u know about me?",
            history=[],
        )
        assert all("headache" not in r.content for r in ctx_exp["recalled_memories"])

        # Pure questions must never be stored as "The user is inquiring..." memories
        from unittest.mock import AsyncMock
        from sunday.intelligence.types import GenerationResult
        from sunday.memory.extraction import extract_conversational_memories

        fake_gw = AsyncMock()
        fake_gw.generate.return_value = GenerationResult(
            text='{"meaningful": true, "candidates": [{"memory_type": "semantic", "content": "The user is inquiring about ModelGateway."}]}',
            model="qwen3.5-9b:latest",
            provider="ollama",
        )
        q_res = await extract_conversational_memories(
            "How does Sunday's ModelGateway work?",
            gateway=fake_gw,
        )
        assert q_res.meaningful is False
        assert q_res.candidates == []
        assert fake_gw.generate.call_count == 0
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_pure_question_with_temporary_phrase_not_extracted_as_working_memory():
    from sunday.memory.extraction import (
        extract_conversational_memories,
        extract_conversational_memories_rules,
    )

    for q in (
        "What file tools are available right now?",
        "What of your features are disabled right now?",
        "Are you busy at the moment?",
    ):
        r_rules = extract_conversational_memories_rules(q)
        assert r_rules.meaningful is False
        assert r_rules.candidates == []
        r_async = await extract_conversational_memories(q)
        assert r_async.meaningful is False
        assert r_async.candidates == []


@pytest.mark.asyncio
async def test_process_conversation_turn_batches_embeddings_and_profile_saves(tmp_path):
    db_file = tmp_path / "batch_opt.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file.as_posix()}", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sf = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    class _SpyEmbedGateway:
        def __init__(self):
            self.embed_calls = []

        async def embed(self, texts, **kwargs):
            self.embed_calls.append(list(texts))
            return [[0.1] * 16 for _ in texts]

    gw = _SpyEmbedGateway()
    bridge = CognitiveMemoryBridge(session_factory=sf, model_gateway=gw)
    acc = str(uuid4())

    save_calls = 0
    orig_save = bridge.profile_service.save_profile

    async def _counting_save(*args, **kwargs):
        nonlocal save_calls
        save_calls += 1
        return await orig_save(*args, **kwargs)

    bridge.profile_service.save_profile = _counting_save

    multi_fact_msg = """1. Core identity and creator
- My name is Farhan.
- Values technical independence, privacy, and control.
2. Design preferences
- Dark themes are preferred for projects.
- Clean layouts and consistent typography."""

    try:
        res = await bridge.process_conversation_turn_async(
            account_id=acc,
            owner_id=acc,
            conversation_id=str(uuid4()),
            user_message=multi_fact_msg,
            assistant_message="Captured.",
        )
        assert len(res["stored_ids"]) == 4
        # All 4 memories embedded in ONE batched gateway.embed() call
        assert len(gw.embed_calls) == 1
        assert len(gw.embed_calls[0]) == 4
        # All profile updates committed in ONE batched save_profile() call
        assert save_calls == 1

        prof, _ = await bridge.profile_service.get_profile(acc, acc)
        assert any("Farhan" in f for f in prof.explicit_facts)
        assert any("Dark themes" in p for p in prof.communication_preferences)
        assert "Farhan" in prof.core_memory_blocks["human"]
        assert "Dark themes" in prof.core_memory_blocks["persona"]
    finally:
        await engine.dispose()
