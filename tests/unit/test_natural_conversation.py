"""Unit and integration regression tests for natural multi-turn conversation behavior."""
from __future__ import annotations

import importlib
import json

import pytest
from fastapi.testclient import TestClient

from sunday.api.conversation_intent import (
    _classify_actionable_task_request_in_chat,
    classify_chat_intent_deterministic,
)
from sunday.api.conversation_prompt import ConversationMessage, build_conversation_messages
from sunday.cognition.emotional_intelligence import EmotionalAssessment, ResponseStrategy
from sunday.core.security import token_store
from sunday.intelligence.providers.anthropic import _prepare_anthropic_messages
from sunday.intelligence.providers.ollama import OllamaProvider
from sunday.intelligence.providers.openai_compatible import _build_chat_messages
from sunday.intelligence.types import StreamChunk

api_module = importlib.import_module("sunday.api.app")


def test_build_conversation_messages_returns_structured_turns() -> None:
    msgs = build_conversation_messages(
        history=[
            ConversationMessage(role="user", content="Hey Sunday"),
            ConversationMessage(role="assistant", content="Hey! How's it going?"),
        ],
        message="What do you think about Rust vs Go for CLI tools?",
        enable_drawing=True,
        voice_mode=False,
        personal_context={
            "memory_active": True,
            "memory_intent": "specific_recall",
            "profile_summary": "",
            "recalled_memories": [],
            "emotional_assessment": EmotionalAssessment(
                is_ambiguous=True,
                response_strategy=ResponseStrategy(tone="calm", verbosity="balanced", approach="direct"),
            ),
            "emotional_guidance": "Communication strategy: tone=calm, verbosity=balanced, approach=direct.",
        },
    )
    assert len(msgs) == 4
    assert msgs[0]["role"] == "system"
    assert msgs[1] == {"role": "user", "content": "Hey Sunday"}
    assert msgs[2] == {"role": "assistant", "content": "Hey! How's it going?"}
    assert msgs[3] == {"role": "user", "content": "What do you think about Rust vs Go for CLI tools?"}

    sys_content = msgs[0]["content"]
    assert "<<<DRAW" not in sys_content
    assert "Active voice stack:" not in sys_content
    assert "[Communication Adaptation]" not in sys_content


def test_provider_message_adapters_preserve_roles() -> None:
    sample_msgs = [
        {"role": "system", "content": "You are Sunday."},
        {"role": "user", "content": "Hi"},
        {"role": "assistant", "content": "Hey!"},
        {"role": "user", "content": "Explain closures"},
    ]

    oai_msgs = _build_chat_messages("fallback", sample_msgs, None)
    assert oai_msgs == sample_msgs

    sys_txt, ant_msgs = _prepare_anthropic_messages("fallback", sample_msgs)
    assert sys_txt == "You are Sunday."
    assert ant_msgs == [
        {"role": "user", "content": "Hi"},
        {"role": "assistant", "content": "Hey!"},
        {"role": "user", "content": "Explain closures"},
    ]

    ollama_prov = OllamaProvider()
    payload = ollama_prov._build_payload(
        prompt="fallback",
        model="qwen3.5-9b:latest",
        stream=True,
        kwargs={"messages": sample_msgs},
    )
    use_chat = isinstance(payload.get("messages"), list)
    assert use_chat is True
    assert "messages" in payload and "prompt" not in payload
    assert payload["messages"] == sample_msgs


@pytest.mark.parametrize(
    "prompt",
    [
        "Hey, how's your day going?",
        "Write a Python script to read a CSV file",
        "Draft an email to my manager about the release",
        "Help me brainstorm weekend project ideas",
        "I had a really long day today",
    ],
)
@pytest.mark.asyncio
async def test_everyday_and_coding_help_prompts_skip_llm_classifier(monkeypatch, prompt: str) -> None:
    class FailingGw:
        async def generate(self, **kwargs):
            raise AssertionError("Everyday conversational prompt should not invoke LLM intent fallback")

    monkeypatch.setattr(api_module, "get_model_gateway", lambda: FailingGw())
    assert classify_chat_intent_deterministic(prompt) is not True
    assert await _classify_actionable_task_request_in_chat(prompt) is False


def test_conversation_stream_passes_structured_messages_and_natural_temperature(monkeypatch) -> None:
    token_store._tokens.clear()
    tok = token_store.generate_token("natural_conv_test")
    client = TestClient(api_module.app)
    client.headers.update({"Authorization": f"Bearer {tok}"})

    captured = []

    class CaptureGateway:
        async def stream(self, **kwargs):
            captured.append(kwargs)
            yield StreamChunk(text="Hey! Doing well — what's on your mind?", done=True)

    monkeypatch.setattr(api_module, "get_model_gateway", lambda: CaptureGateway())
    monkeypatch.setattr(api_module, "get_memory_bridge", lambda: None)

    resp = client.post(
        "/conversation/stream",
        json={
            "message": "Hey, how's it going?",
            "model": "qwen3.5-9b:latest",
            "enable_drawing": True,
            "history": [{"role": "user", "content": "Morning"}, {"role": "assistant", "content": "Morning!"}],
        },
    )
    assert resp.status_code == 200
    assert len(captured) == 1
    call = captured[0]
    assert call["temperature"] == 0.65
    assert isinstance(call.get("messages"), list)
    assert call["messages"][0]["role"] == "system"
    assert "<<<DRAW" not in call["messages"][0]["content"]
    assert "[Live System & Feature Awareness" not in call["messages"][0]["content"]
    assert call["messages"][-1] == {"role": "user", "content": "Hey, how's it going?"}
    events = [json.loads(c.strip()[6:]) for c in resp.text.split("\n\n") if c.strip().startswith("data: ")]
    assert any(e.get("type") == "done" for e in events)
