"""Tests for model-budgeted conversation history + older-turn summarization and editable correction preferences."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from sunday.api.conversation_history import (
    compact_conversation_history,
    resolve_history_char_budget,
    resolve_model_context_window,
)
from sunday.api.conversation_prompt import ConversationMessage, build_conversation_messages
from sunday.cognition.cycle import AdaptiveCycleController
from sunday.db.connection import Base
from sunday.intelligence.types import GenerationResult
from sunday.memory.bridge import CognitiveMemoryBridge
from sunday.memory.models import MemoryType
from sunday.memory.repository import SqlMemoryRepository


def test_history_keeps_far_more_than_6_messages_and_1200_chars_and_summarizes_older() -> None:
    # 1) Large-context model (128k tokens) keeps many long messages (>6 msgs, >1200 chars each)
    long_turns = [
        ConversationMessage(
            role="user" if i % 2 == 0 else "assistant",
            content=f"Turn {i}: " + ("alpha_beta_gamma " * 140),  # ~2,380 chars per turn
        )
        for i in range(20)
    ]
    cw = resolve_model_context_window("deepseek-chat", is_local=False)
    assert cw >= 128_000
    msgs = build_conversation_messages(
        long_turns,
        "What did we discuss in Turn 12?",
        context_window=cw,
        is_local_model=False,
    )
    history_only = msgs[1:-1]
    assert len(history_only) > 12  # Far more than old 6- or 20-turn hard caps when fitting budget
    assert all(len(m["content"]) > 1200 for m in history_only)

    # 2) Tight budget triggers older-turn summarization while keeping newest turns intact
    older_turns = [
        {"role": "user", "content": r"Check C:\projects\sunday\README.md for setup steps."},
        {"role": "assistant", "content": "Found 4 setup steps in README.md."},
    ] + [
        {"role": "user" if i % 2 == 0 else "assistant", "content": f"Middle turn {i}: " + ("detail " * 180)}
        for i in range(10)
    ]
    msgs_tight = build_conversation_messages(
        [ConversationMessage(**t) for t in older_turns],
        "Summarize the latest status.",
        context_window=2048,
        is_local_model=True,
    )
    sys_prompt = msgs_tight[0]["content"]
    assert "[Earlier Conversation Summary]" in sys_prompt
    assert "README.md" in sys_prompt
    assert "Middle turn 9" in msgs_tight[-2]["content"]


@pytest.mark.asyncio
async def test_planner_and_autonomy_receive_full_budgeted_history_and_summary() -> None:
    captured_prompts: list[str] = []

    class _SpyGW:
        async def generate(self, **kwargs):
            captured_prompts.append(str(kwargs.get("prompt") or ""))
            return GenerationResult(
                text=json.dumps({
                    "is_direct_answer": True,
                    "direct_answer": "Done.",
                    "goal": "check",
                    "constraints": [],
                    "success_criteria": [],
                    "clarification_required": False,
                    "needs_followup": False,
                    "reasoning_summary": "ok",
                    "steps": [],
                }),
                model="deepseek-chat",
                provider="deepseek",
            )

    hist = [
        {"role": "user", "content": "Turn 0: earlier context about C:\\work\\notes.txt"},
        {"role": "assistant", "content": "Turn 1: noted C:\\work\\notes.txt."},
    ] + [
        {"role": "user" if i % 2 == 0 else "assistant", "content": f"Recent {i}: " + ("payload " * 250)}
        for i in range(10)
    ]
    budget = resolve_history_char_budget(context_window=128_000, purpose="planner")
    summary, kept, _ = compact_conversation_history(hist, max_chars=budget)
    assert len(kept) == 12
    assert len(kept[-1]["content"]) > 1200

    ctrl = AdaptiveCycleController(model_gateway=_SpyGW())
    await ctrl.execute_cycle(
        uuid4(),
        "Continue from our discussion.",
        context={
            "autonomy_mode": "full_autonomy",
            "operating_mode": "auto",
            "conversation_history": kept,
            "conversation_history_summary": "User earlier mentioned project deadline Friday.",
            "saved_preferences": ["Don't open VS Code for that (context: Inspect README.md)"],
        },
    )
    assert captured_prompts
    prompt_used = captured_prompts[0]
    assert "Turn 0: earlier context" in prompt_used
    assert "Recent 9:" in prompt_used
    assert "User earlier mentioned project deadline Friday." in prompt_used
    assert "Don't open VS Code for that" in prompt_used


@pytest.mark.asyncio
async def test_corrections_become_saved_visible_editable_preferences_without_app_rules(
    tmp_path: Path, monkeypatch
) -> None:
    from sunday.api import runtime
    from sunday.api.routers import intelligence as intel_router

    db_file = tmp_path / "prefs.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file.as_posix()}", future=True)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    Session = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    repo = SqlMemoryRepository(Session)
    bridge = CognitiveMemoryBridge(Session)
    acc = str(uuid4())

    # Simulate user correction with deictic "for that" referencing prior turn
    prior_hist = [
        {"role": "user", "content": "Inspect README.md"},
        {"role": "assistant", "content": "I opened VS Code for README.md."},
    ]
    res_corr = await bridge._apply_explicit_turn_memory_directives(
        account_id=acc,
        owner_id=acc,
        message="Don't open VS Code for that",
        history=prior_hist,
        conversation_id="conv-pref-1",
    )
    assert isinstance(res_corr, dict) and res_corr.get("action") == "preference_saved"
    pref_id = res_corr["preference"]["id"]
    assert "Don't open VS Code for that" in res_corr["preference"]["content"]
    assert "Inspect README.md" in res_corr["preference"]["content"]

    # Arbitrary other corrections also work without any app-specific Python rules
    res_other = await bridge._apply_explicit_turn_memory_directives(
        account_id=acc,
        owner_id=acc,
        message="Never use Notepad for logs",
        history=[],
        conversation_id="conv-pref-1",
    )
    assert isinstance(res_other, dict) and res_other.get("action") == "preference_saved"

    # Non-corrections must NOT be saved as preferences
    assert await bridge._apply_explicit_turn_memory_directives(
        account_id=acc, owner_id=acc, message="no", history=[], conversation_id="conv-pref-1"
    ) is None
    assert await bridge._apply_explicit_turn_memory_directives(
        account_id=acc, owner_id=acc, message="Don't forget to submit the report", history=[], conversation_id="conv-pref-1"
    ) is None

    # Visible & editable via /memory/preferences API
    monkeypatch.setattr(runtime, "get_memory_bridge", lambda: bridge)
    monkeypatch.setattr(runtime, "_account_id", lambda _auth: acc)
    auth_stub = SimpleNamespace(name="test")

    listed = await intel_router.list_preferences(q=None, limit=50, auth=auth_stub)
    assert listed["available"] is True
    assert any(p["id"] == pref_id for p in listed["preferences"])

    # Edit preference -> updates BOTH SQL memory and PersonalProfile.preferred_workflows
    edited = await intel_router.update_preference(
        pref_id,
        intel_router.MemoryUpdateRequest(content="Never launch an editor when inspecting README.md"),
        auth=auth_stub,
    )
    assert edited["updated"] is True
    assert edited["item"]["content"] == "Never launch an editor when inspecting README.md"
    profile, _ = await bridge.profile_service.get_profile(acc, acc)
    assert "Never launch an editor when inspecting README.md" in profile.preferred_workflows
    assert not any("VS Code" in w for w in profile.preferred_workflows)

    # Saved preference appears in prepare_conversation_context and chat system prompt even on general turns
    turn_ctx = await bridge.prepare_conversation_context(
        account_id=acc, owner_id=acc, message="Check package.json", is_online_model=True
    )
    assert "Never launch an editor when inspecting README.md" in turn_ctx["saved_preferences"]
    chat_msgs = build_conversation_messages([], "Check package.json", personal_context=turn_ctx)
    assert "Never launch an editor when inspecting README.md" in chat_msgs[0]["content"]

    # Delete preference -> removes from BOTH SQL and PersonalProfile
    deleted = await intel_router.delete_preference(pref_id, auth=auth_stub)
    assert deleted["deleted"] is True
    listed_after = await intel_router.list_preferences(q=None, limit=50, auth=auth_stub)
    assert not any(p["id"] == pref_id for p in listed_after["preferences"])
    profile_after, _ = await bridge.profile_service.get_profile(acc, acc)
    assert "Never launch an editor when inspecting README.md" not in profile_after.preferred_workflows

    await engine.dispose()
