"""Integration tests for Sunday Personal Intelligence, Living Memory & Emotional Awareness."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import uuid
import pytest
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from sunday.cognition.emotional_intelligence import EmotionalIntelligenceEngine
from sunday.db.connection import Base
from sunday.memory.bridge import CognitiveMemoryBridge
from sunday.memory.models import MemoryRelation, MemoryStatus, MemoryType


@pytest.fixture
async def memory_bridge():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)

    @event.listens_for(engine.sync_engine, "connect")
    def enable_fk(dbapi_connection, connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    bridge = CognitiveMemoryBridge(session_factory=session_factory, model_gateway=None)
    yield bridge, session_factory, engine
    await engine.dispose()


@pytest.mark.asyncio
async def test_cross_conversation_recall_and_project_continuity(memory_bridge):
    bridge, session_factory, _ = memory_bridge
    acc = str(uuid.uuid4())

    # Turn 1: User states project context
    await bridge.process_conversation_turn_async(
        account_id=acc,
        owner_id=acc,
        conversation_id=str(uuid.uuid4()),
        user_message="I'm currently building Sunday using FastAPI, PostgreSQL and Tauri.",
        assistant_message="Got it.",
    )

    # Turn 2 in a brand new conversation: recall should surface Sunday project context
    ctx = await bridge.prepare_conversation_context(
        account_id=acc,
        owner_id=acc,
        message="What stack am I using for Sunday?",
        history=[],
    )
    recalled_texts = [r.content for r in ctx["recalled_memories"]]
    assert any("FastAPI" in t and "PostgreSQL" in t for t in recalled_texts)
    assert "Sunday" in ctx["project_summaries"]

    # Restart simulation: brand new CognitiveMemoryBridge against same DB
    bridge_restarted = CognitiveMemoryBridge(session_factory=session_factory, model_gateway=None)
    items_after_restart = await bridge_restarted.list_memories(account_id=acc, owner_id=acc)
    assert any("FastAPI" in item["content"] for item in items_after_restart)


@pytest.mark.asyncio
async def test_preference_extraction_and_procedural_correction(memory_bridge):
    bridge, _, _ = memory_bridge
    acc = str(uuid.uuid4())

    await bridge.process_conversation_turn_async(
        account_id=acc,
        owner_id=acc,
        conversation_id=str(uuid.uuid4()),
        user_message="I usually prefer direct answers. I don't like explanations that repeat the same thing.",
        assistant_message="Understood.",
    )
    await bridge.process_conversation_turn_async(
        account_id=acc,
        owner_id=acc,
        conversation_id=str(uuid.uuid4()),
        user_message="I prefer that you test everything before saying it works.",
        assistant_message="Will do.",
    )

    items = await bridge.list_memories(account_id=acc, owner_id=acc)
    types = {i["memory_type"] for i in items}
    assert MemoryType.PREFERENCE.value in types or MemoryType.PROCEDURAL.value in types
    assert any("test everything" in i["content"].lower() for i in items)


@pytest.mark.asyncio
async def test_temporary_context_not_stored_as_permanent_fact(memory_bridge):
    bridge, _, _ = memory_bridge
    acc = str(uuid.uuid4())

    await bridge.process_conversation_turn_async(
        account_id=acc,
        owner_id=acc,
        conversation_id=str(uuid.uuid4()),
        user_message="I'm tired today and have a meeting in 10 minutes.",
        assistant_message="Take it easy.",
    )

    items = await bridge.list_memories(account_id=acc, owner_id=acc)
    assert len(items) >= 1
    assert all(i["memory_type"] == MemoryType.WORKING.value for i in items)
    assert items[0]["expires_at"] is not None


@pytest.mark.asyncio
async def test_duplicate_consolidation_and_contradiction_handling(memory_bridge):
    bridge, _, _ = memory_bridge
    acc = str(uuid.uuid4())

    # Duplicate statement twice
    await bridge.process_conversation_turn_async(
        account_id=acc,
        owner_id=acc,
        conversation_id=str(uuid.uuid4()),
        user_message="I usually prefer concise answers.",
        assistant_message="Noted.",
    )
    await bridge.process_conversation_turn_async(
        account_id=acc,
        owner_id=acc,
        conversation_id=str(uuid.uuid4()),
        user_message="I usually prefer concise answers.",
        assistant_message="Noted.",
    )
    items = await bridge.list_memories(account_id=acc, owner_id=acc, memory_type=MemoryType.PREFERENCE.value)
    assert len(items) == 1

    # Explicit contradiction updates preference and archives old one
    await bridge.process_conversation_turn_async(
        account_id=acc,
        owner_id=acc,
        conversation_id=str(uuid.uuid4()),
        user_message="Actually, I prefer detailed answers.",
        assistant_message="Updated.",
    )
    active_prefs = await bridge.list_memories(account_id=acc, owner_id=acc, memory_type=MemoryType.PREFERENCE.value)
    assert len(active_prefs) == 1
    assert "detailed" in active_prefs[0]["content"].lower()


@pytest.mark.asyncio
async def test_tenant_isolation_and_deleted_memories(memory_bridge):
    bridge, _, _ = memory_bridge
    user_a = str(uuid.uuid4())
    user_b = str(uuid.uuid4())

    await bridge.process_conversation_turn_async(
        account_id=user_a,
        owner_id=user_a,
        conversation_id=str(uuid.uuid4()),
        user_message="My name is Farhan and I live in Karachi.",
        assistant_message="Hi Farhan.",
    )

    # User B cannot see User A's memories
    b_items = await bridge.list_memories(account_id=user_b, owner_id=user_b)
    assert b_items == []

    # Delete memory for User A -> no longer retrieved
    a_items = await bridge.list_memories(account_id=user_a, owner_id=user_a)
    assert len(a_items) >= 1
    deleted = await bridge.delete_memory_item(account_id=user_a, owner_id=user_a, memory_id=a_items[0]["id"])
    assert deleted is True
    assert await bridge.list_memories(account_id=user_a, owner_id=user_a) == []


@pytest.mark.asyncio
async def test_emotional_intelligence_strategy_and_reset(memory_bridge):
    bridge, _, _ = memory_bridge
    acc = str(uuid.uuid4())
    engine = EmotionalIntelligenceEngine()

    frustrated = engine.analyze("This is still not working again! Why doesn't it connect?")
    assert frustrated.signals.get("frustration", 0.0) >= 0.4
    assert frustrated.response_strategy.approach == "step_by_step"
    assert frustrated.response_strategy.tone == "calm"

    excited = engine.analyze("Awesome! It finally works, nailed it!")
    assert excited.signals.get("excitement", 0.0) >= 0.4
    assert excited.response_strategy.tone == "warm"

    tech_uncertain = engine.analyze("I'm not sure about the pgvector SQL schema architecture, can we do a deep dive?")
    assert any("technical depth" in n.lower() for n in tech_uncertain.response_strategy.guidance_notes)

    # Voice & text share same memory context
    await bridge.process_conversation_turn_async(
        account_id=acc,
        owner_id=acc,
        conversation_id=str(uuid.uuid4()),
        user_message="I'm building Sunday using FastAPI.",
        assistant_message="Nice.",
    )
    voice_ctx = await bridge.prepare_conversation_context(
        account_id=acc,
        owner_id=acc,
        message="What am I building?",
        voice_mode=True,
    )
    assert voice_ctx["emotional_assessment"].response_strategy.verbosity == "concise"
    assert any("FastAPI" in r.content for r in voice_ctx["recalled_memories"])

    # Emotional reset
    await bridge.profile_service.clear_emotional_state(acc, acc)
    _, emo = await bridge.profile_service.get_profile(acc, acc)
    assert emo == {}
