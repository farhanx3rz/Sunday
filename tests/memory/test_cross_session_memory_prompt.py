"""Tests verifying cross-session memory awareness, introspection, and broad-query recall."""

from __future__ import annotations

from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from sunday.api.app import ConversationMessage, _conversation_prompt
from sunday.cognition.capability_registry import CapabilityRegistry
from sunday.cognition.introspection import IntrospectionEngine
from sunday.cognition.self_model import SelfModel
from sunday.db.connection import Base
from sunday.intelligence.task_classifier import PrivacyLevel
from sunday.memory.bridge import CognitiveMemoryBridge
from sunday.memory.models import MemoryType


def test_introspection_engine_answers_cross_session_memory_questions():
    q = "is memory functional and do you have cross-session memory?"
    assert IntrospectionEngine.is_introspection_query(q) is True
    assert IntrospectionEngine.is_introspection_query("Is memory functional?") is True

    sm = SelfModel(
        operational_state={
            "operating_mode": "auto",
            "offline_lock": "unlocked",
            "memory": {"status": "operational", "backend": "sqlite/postgres"},
        }
    )
    ans = IntrospectionEngine(CapabilityRegistry()).answer(q, self_model=sm)
    assert ans["category"] == "memory"
    assert "operational" in ans["answer"].lower()
    assert "cross-session" in ans["answer"].lower()


@pytest.mark.asyncio
async def test_bridge_broad_user_knowledge_recall_and_online_privacy(tmp_path):
    db_file = tmp_path / "cross_session_mem.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file.as_posix()}", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    try:
        bridge = CognitiveMemoryBridge(session_factory=session_factory, model_gateway=None)
        acc = str(uuid4())

        await bridge.repo.store(
            account_id=acc,
            owner_id=acc,
            content="User works on an RX 9060 XT workstation with Sunday.",
            memory_type=MemoryType.SEMANTIC,
            sensitivity=PrivacyLevel.INTERNAL,
            confidence=0.95,
            importance=0.9,
            source_type="user_statement",
        )
        await bridge.repo.store(
            account_id=acc,
            owner_id=acc,
            content="Private local medical appointment reminder.",
            memory_type=MemoryType.EPISODIC,
            sensitivity=PrivacyLevel.PRIVATE,
            confidence=0.95,
            importance=0.95,
            source_type="user_statement",
        )

        # Local model gets both internal + private memories on broad meta-query
        local_ctx = await bridge.prepare_conversation_context(
            account_id=acc,
            owner_id=acc,
            message="what knowledge do u have about me till now",
            is_online_model=False,
        )
        assert local_ctx["memory_active"] is True
        local_texts = [r.content for r in local_ctx["recalled_memories"]]
        assert any("RX 9060 XT" in t for t in local_texts)
        assert any("medical appointment" in t for t in local_texts)

        # Online model receives non-private memories ONLY (never private/sensitive)
        online_ctx = await bridge.prepare_conversation_context(
            account_id=acc,
            owner_id=acc,
            message="what knowledge do u have about me till now",
            is_online_model=True,
        )
        assert online_ctx["memory_active"] is True
        online_texts = [r.content for r in online_ctx["recalled_memories"]]
        assert any("RX 9060 XT" in t for t in online_texts)
        assert all("medical appointment" not in t for t in online_texts)
    finally:
        await engine.dispose()


def test_conversation_prompt_always_announces_active_persistent_memory():
    prompt = _conversation_prompt(
        history=[ConversationMessage(role="user", content="hi")],
        message="is memory functional?",
        personal_context={
            "memory_active": True,
            "profile_summary": "",
            "recalled_memories": [],
            "unfinished_goals": [],
            "emotional_guidance": "",
        },
    )
    assert "[Persistent Cross-Session Memory]" in prompt
    assert "ACTIVE and attached to this account" in prompt
    assert "Never claim that persistent cross-session memory is disabled or unattached." in prompt
