"""Regression tests for chat intent detection vs conceptual questions in Restricted mode."""
from __future__ import annotations

import importlib
import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from sunday.api.app import app
from sunday.api.conversation_intent import (
    _classify_actionable_task_request_in_chat,
    _is_actionable_task_request_in_chat,
    classify_chat_intent_deterministic,
)
from sunday.core.config import reset_settings
from sunday.core.security import token_store

api_module = importlib.import_module("sunday.api.app")


@pytest.fixture(autouse=True)
def _isolate_intent_env(monkeypatch, tmp_path):
    prev_autonomy = getattr(api_module.settings, "autonomy_mode", "restricted")
    prev_operating = getattr(api_module.settings, "operating_mode", "local")
    monkeypatch.setenv("SUNDAY_CREDENTIALS_FILE", str(tmp_path / "creds.enc"))
    monkeypatch.setenv("SUNDAY_SECURITY_STATE_FILE", str(tmp_path / "sec.json"))
    monkeypatch.setenv("SUNDAY_RUNTIME_ROUTING_FILE", str(tmp_path / "runtime_routing.json"))
    api_module.settings.autonomy_mode = "restricted"
    api_module.settings.operating_mode = "local"
    yield
    api_module.settings.autonomy_mode = prev_autonomy
    api_module.settings.operating_mode = prev_operating
    reset_settings()


@pytest.mark.parametrize(
    "question",
    [
        "How does a lock work in an operating system?",
        "Why does sleep mode drain battery on a laptop?",
        "What happens when you restart a computer?",
        "What type of process runs in kernel space?",
        "Can a mutex lock hang the whole system?",
        "Explain how Chrome manages tabs and memory",
        "When did Windows start supporting WSL?",
        "Compare Firefox and Brave privacy features",
        "Can you access my documents?",
        "How do I build a desktop app in Tauri?",
        "Tell me about Rust ownership",
        "How do I run tests with pytest?",
        "How do I list files in Linux?",
        "How do I take a screenshot on Windows?",
        "Explain how to open the browser in Playwright",
        "What does run pytest do?",
        "Tell me about running processes in Linux",
        "How to create a file in Rust?",
        "How does YouTube work?",
        "What is GitHub?",
    ],
)
def test_conceptual_questions_never_trigger_command_intent(question: str) -> None:
    assert classify_chat_intent_deterministic(question) is False
    assert _is_actionable_task_request_in_chat(question) is False


def test_declarative_sentence_with_command_phrase_is_not_action() -> None:
    msg = "In CI, you usually run tests before merging"
    assert classify_chat_intent_deterministic(msg) is not True
    assert _is_actionable_task_request_in_chat(msg) is False


@pytest.mark.parametrize(
    "command",
    [
        "Lock my PC",
        "Please shut down my laptop",
        "Restart the computer",
        "Lock screen",
        "Open Wikipedia, search for Artificial intelligence, click on the main article, and tell me the first sentence.",
        "List open windows on my desktop",
        "Take a screenshot of my screen",
        "check my desktop",
        "list files in C:\\work",
        "What's my CPU usage?",
        "Run pytest on tests/unit",
        "Please run tests",
        "Can you take a screenshot?",
        "open a new tab in brave",
        "open a new tab in brave and go to youtube",
        "open a new tab in brave on my device and go to youtube",
        "in brave open a new tab and go to youtube",
        "open youtube in brave",
        "open youtube on my device",
        "shutdown my pc",
        "shutdown my device",
    ],
)
def test_imperative_commands_still_trigger_action_intent(command: str) -> None:
    assert classify_chat_intent_deterministic(command) is True
    assert _is_actionable_task_request_in_chat(command) is True


@pytest.mark.asyncio
async def test_lock_os_question_skips_llm_fallback(monkeypatch) -> None:
    class FailingGw:
        async def generate(self, **kwargs):
            raise AssertionError("Conceptual question should not hit LLM fallback")

    monkeypatch.setattr(api_module, "get_model_gateway", lambda: FailingGw())
    res = await _classify_actionable_task_request_in_chat("How does a lock work in an operating system?")
    assert res is False


def test_restricted_mode_answers_lock_os_question_without_refusal(monkeypatch) -> None:
    token_store._tokens.clear()
    tok = token_store.generate_token("intent_regression_test")
    client = TestClient(app)
    client.headers.update({"Authorization": f"Bearer {tok}"})
    client.put("/system/modes", json={"mode": "local", "autonomy_mode": "restricted"})

    class StubChatGateway:
        async def stream(self, **kwargs):
            yield SimpleNamespace(text="A lock is a synchronization primitive used to coordinate shared resources.", done=False)
            yield SimpleNamespace(text="", done=True)

    monkeypatch.setattr(api_module, "get_model_gateway", lambda: StubChatGateway())
    monkeypatch.setattr(api_module, "get_memory_bridge", lambda: None)

    resp = client.post(
        "/conversation/stream",
        json={"message": "How does a lock work in an operating system?"},
    )
    assert resp.status_code == 200
    events = [
        json.loads(chunk.strip()[6:])
        for chunk in resp.text.split("\n\n")
        if chunk.strip().startswith("data: ")
    ]
    assert not any(e.get("model") == "restricted-guard" for e in events)
    full_text = "".join(e.get("text", "") for e in events if e.get("type") == "delta")
    assert "synchronization primitive" in full_text
    assert "do not have permission" not in full_text.lower()


@pytest.mark.parametrize(
    "question",
    [
        "How do I run tests with pytest?",
        "How do I list files in Linux?",
    ],
)
def test_restricted_mode_answers_howto_questions_with_command_phrases(monkeypatch, question: str) -> None:
    token_store._tokens.clear()
    tok = token_store.generate_token("intent_howto_regression_test")
    client = TestClient(app)
    client.headers.update({"Authorization": f"Bearer {tok}"})
    client.put("/system/modes", json={"mode": "local", "autonomy_mode": "restricted"})

    class StubChatGateway:
        async def stream(self, **kwargs):
            yield SimpleNamespace(text="You can run pytest from your terminal with `pytest -q`.", done=False)
            yield SimpleNamespace(text="", done=True)

    monkeypatch.setattr(api_module, "get_model_gateway", lambda: StubChatGateway())
    monkeypatch.setattr(api_module, "get_memory_bridge", lambda: None)

    resp = client.post("/conversation/stream", json={"message": question})
    assert resp.status_code == 200
    events = [
        json.loads(chunk.strip()[6:])
        for chunk in resp.text.split("\n\n")
        if chunk.strip().startswith("data: ")
    ]
    assert not any(e.get("model") == "restricted-guard" for e in events)
    full_text = "".join(e.get("text", "") for e in events if e.get("type") == "delta")
    assert "pytest" in full_text.lower()
    assert "do not have permission" not in full_text.lower()
