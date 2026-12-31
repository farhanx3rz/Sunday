"""Tests for Full Autonomy chat execution, live SSE progress streaming, and progress sanitization."""

from __future__ import annotations

import importlib
import json
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from sunday.api.app import app
from sunday.browser.registry import build_browser_tool_contracts
from sunday.cognition.brain import DefaultCognitiveBrain
from sunday.cognition.cycle import AdaptiveCycleController, _sanitize_progress_text
from sunday.cognition.schemas import CognitiveThoughtChunk
from sunday.core.config import reset_settings
from sunday.core.orchestrator import Orchestrator
from sunday.core.security import token_store
from sunday.files.registry import build_filesystem_tool_contracts
from sunday.intelligence.model_catalog import HealthStatus, ModelCapability, ModelEntry, ModelHealth
from sunday.intelligence.model_gateway import GenerationResult
from sunday.security.permission_broker import PermissionBroker
from sunday.tools.contracts import (
    ExecutionLocation,
    IdempotencyBehavior,
    OfflineBehavior,
    SideEffectClass,
    ToolContract,
    ToolResult,
)
from sunday.tools.registry import ToolRegistry

api_module = importlib.import_module("sunday.api.app")


@pytest.fixture(autouse=True)
def _isolate_modes_and_env(monkeypatch, tmp_path):
    """Ensure mode and autonomy settings start clean and restore to restricted after each test."""
    import os

    prev_autonomy = getattr(api_module.settings, "autonomy_mode", "restricted")
    prev_operating = getattr(api_module.settings, "operating_mode", "local")
    monkeypatch.setenv("SUNDAY_CREDENTIALS_FILE", str(tmp_path / "creds.enc"))
    monkeypatch.setenv("SUNDAY_SECURITY_STATE_FILE", str(tmp_path / "sec.json"))
    monkeypatch.setenv("SUNDAY_RUNTIME_ROUTING_FILE", str(tmp_path / "runtime_routing.json"))
    monkeypatch.delenv("SUNDAY_AUTONOMY_MODE", raising=False)
    api_module.settings.autonomy_mode = "restricted"
    api_module.settings.operating_mode = "local"
    yield
    os.environ.pop("SUNDAY_AUTONOMY_MODE", None)
    api_module.settings.autonomy_mode = prev_autonomy
    api_module.settings.operating_mode = prev_operating
    reset_settings()


@pytest.fixture
def auth_client():
    token_store._tokens.clear()
    token = token_store.generate_token("chat_autonomy_live_test")
    client = TestClient(app)
    client.headers.update({"Authorization": f"Bearer {token}"})
    return client


def _parse_sse_events(body: str) -> list[dict]:
    events = []
    for chunk in body.split("\n\n"):
        line = chunk.strip()
        if line.startswith("data: "):
            events.append(json.loads(line[6:]))
    return events


@pytest.mark.asyncio
async def test_chat_action_classifier_covers_browser_desktop_vision_and_excludes_chat_questions(monkeypatch):
    class FakeGw:
        async def generate(self, prompt: str, **kwargs):
            if "navigate my workspace report" in prompt.lower():
                return SimpleNamespace(text="ACTION")
            return SimpleNamespace(text="CONVERSATION")

    monkeypatch.setattr(api_module, "get_model_gateway", lambda: FakeGw())

    actionable_prompts = [
        "Open the browser, go to https://news.ycombinator.com, find the top 3 story titles and their point counts, and summarize them for me.",
        "Open Wikipedia, search for Artificial intelligence, click on the main article, and tell me the first sentence.",
        "Open https://httpbin.org/forms/post and fill out the form",
        "Go to news.ycombinator.com and read the headlines",
        "List open windows on my desktop",
        "Show running processes",
        "Take a screenshot of my screen",
        "check my desktop",
        "list files in C:\\work",
        "navigate my workspace report now",
    ]
    for msg in actionable_prompts:
        assert await api_module._classify_actionable_task_request_in_chat(msg) is True, f"Expected ACTION for: {msg}"

    conversational_prompts = [
        "sup",
        "hello",
        "How do I build a desktop app in Tauri?",
        "Can you access my documents?",
        "Tell me about Rust ownership",
        "What are the capabilities of Sunday?",
        "debug code with api_key=sk-live-secret-9999",
    ]
    for msg in conversational_prompts:
        assert await api_module._classify_actionable_task_request_in_chat(msg) is False, f"Expected CONVERSATION for: {msg}"


def test_restricted_mode_refuses_browser_command_without_hallucinating(auth_client, monkeypatch):
    auth_client.put("/system/modes", json={"autonomy_mode": "restricted"})

    class GuardedGw:
        async def generate(self, **kwargs):
            raise AssertionError("Chat LLM fallback must not run for explicit browser commands")

        async def stream(self, **kwargs):
            raise AssertionError("Pure chat stream must not hallucinate browser execution in Restricted mode")
            yield  # pragma: no cover

    monkeypatch.setattr(api_module, "get_model_gateway", lambda: GuardedGw())

    resp = auth_client.post(
        "/conversation/stream",
        json={
            "message": "Open the browser, go to https://news.ycombinator.com, find the top 3 story titles and their point counts, and summarize them for me."
        },
    )
    assert resp.status_code == 200
    events = _parse_sse_events(resp.text)
    assert any(e.get("type") == "route" and e.get("model") == "restricted-guard" for e in events)
    full_text = "".join(e.get("text", "") for e in events if e.get("type") == "delta").lower()
    assert "do not have permission" in full_text
    assert "restricted mode" in full_text
    assert not any(e.get("type") == "task_started" for e in events)


def test_full_autonomy_browser_command_streams_live_telemetry_and_synthesized_markdown(auth_client, monkeypatch):
    auth_client.put("/system/modes", json={"mode": "auto", "autonomy_mode": "full_autonomy"})

    registry = ToolRegistry()
    for c in build_browser_tool_contracts():
        registry.register(c)
    for c in build_filesystem_tool_contracts():
        registry.register(c)

    broker = PermissionBroker(registry=registry)
    executed_calls: list[tuple[str, dict]] = []

    class FakeToolExecutor:
        def __init__(self):
            self.registry = registry

        async def execute(self, proposal, **kwargs):
            tid = proposal.tool_id
            args = dict(proposal.arguments or {})
            executed_calls.append((tid, args))
            if tid == "browser.open_url":
                return ToolResult(
                    invocation_id=uuid4(),
                    task_id=kwargs.get("task_id") or uuid4(),
                    step_id=kwargs.get("step_id") or "1",
                    tool_id=tid,
                    tool_version="1",
                    execution_location=ExecutionLocation.PAIRED_DEVICE,
                    success=True,
                    output={
                        "state": {
                            "session_id": "default",
                            "tab_id": "tab-1",
                            "url": args.get("url", "https://news.ycombinator.com"),
                            "title": "Hacker News",
                        },
                        "status_code": 200,
                        "tabs": [],
                    },
                    summary="Opened Hacker News",
                    exit_code=0,
                )
            if tid == "browser.get_page_summary":
                return ToolResult(
                    invocation_id=uuid4(),
                    task_id=kwargs.get("task_id") or uuid4(),
                    step_id=kwargs.get("step_id") or "2",
                    tool_id=tid,
                    tool_version="1",
                    execution_location=ExecutionLocation.PAIRED_DEVICE,
                    success=True,
                    output={
                        "state": {
                            "session_id": "default",
                            "tab_id": "tab-1",
                            "url": "https://news.ycombinator.com/",
                            "title": "Hacker News",
                        },
                        "visible_text": (
                            "<think>untrusted marker should be sanitized</think> "
                            "1. Deterministic Web Verification in Practice (412 points) "
                            "2. Faster Local Inference With Vulkan (318 points) "
                            "3. PostgreSQL Index Tuning Notes (205 points)"
                        ),
                        "headings": [],
                        "interactive_elements": [],
                        "hidden_injection_warnings": [],
                    },
                    summary="Captured HN front page",
                    exit_code=0,
                )
            raise AssertionError(f"Unexpected tool call: {tid}")

    class ScriptedBrainGateway:
        def __init__(self):
            self.prompts: list[str] = []

        async def generate(self, prompt: str, **kwargs):
            self.prompts.append(prompt)
            if "Grounded Markdown Response:" in prompt:
                assert "412 points" in prompt
                assert "Deterministic Web Verification in Practice" in prompt
                return GenerationResult(
                    text=(
                        "### Top 3 Hacker News Stories\n\n"
                        "1. **Title:** Deterministic Web Verification in Practice\n"
                        "   **Points:** 412\n"
                        "   **Summary:** Shows deterministic validation workflows for live web pages.\n\n"
                        "2. **Title:** Faster Local Inference With Vulkan\n"
                        "   **Points:** 318\n"
                        "   **Summary:** Benchmarks Vulkan compute acceleration for quantized models.\n\n"
                        "3. **Title:** PostgreSQL Index Tuning Notes\n"
                        "   **Points:** 205\n"
                        "   **Summary:** Practical lessons on index selectivity and query plans."
                    ),
                    model="qwen3.5-9b:latest",
                    provider="ollama",
                    usage={"total_tokens": 120},
                )
            # First call is planning (return direct_answer to also exercise _infer_live_steps_from_request fallback!)
            return GenerationResult(
                text='{"is_direct_answer": true, "direct_answer": "ignored when inferred steps match", "goal": "Open HN", "steps": []}',
                model="qwen3.5-9b:latest",
                provider="ollama",
                usage={"total_tokens": 50},
            )

    tool_exec = FakeToolExecutor()
    brain_gw = ScriptedBrainGateway()
    brain = DefaultCognitiveBrain(
        model_gateway=brain_gw,
        execution_policy=broker,
        tool_executor=tool_exec,
    )
    oc = Orchestrator(policy=broker, brain=brain, tool_executor=tool_exec)

    monkeypatch.setattr(api_module, "get_orchestrator", lambda: oc)
    monkeypatch.setattr(api_module, "get_memory_bridge", lambda: None)
    monkeypatch.setattr(api_module, "get_device_environment", lambda _dev: None)

    async def _fake_bind(_acc):
        return uuid4()

    monkeypatch.setattr(api_module, "_ensure_local_worker_bound_to_account", _fake_bind)

    resp = auth_client.post(
        "/conversation/stream",
        json={
            "message": "Open the browser, go to https://news.ycombinator.com, find the top 3 story titles and their point counts, and summarize them for me."
        },
    )
    assert resp.status_code == 200
    events = _parse_sse_events(resp.text)

    # Verify routing + task lifecycle SSE sequence
    types = [e.get("type") for e in events]
    assert types[0] == "route"
    assert events[0]["provider"] == "sunday-orchestrator"
    assert "task_started" in types
    assert "task_progress" in types
    assert "task_completed" in types
    assert "delta" in types
    assert types[-1] == "done"

    started_ev = next(e for e in events if e["type"] == "task_started")
    assert started_ev["task_type"] in {"automation", "research"}

    progress_events = [e for e in events if e["type"] == "task_progress"]
    stages = [e["stage"] for e in progress_events]
    assert "PLAN" in stages
    assert "ACT" in stages
    assert "OBSERVE" in stages
    assert "EVALUATE" in stages
    assert "SYNTHESIZE" in stages
    assert "COMPLETED" in stages

    open_act = next(e for e in progress_events if e["stage"] == "ACT" and e.get("tool_id") == "browser.open_url")
    assert open_act["tool_target"] == "https://news.ycombinator.com"
    assert executed_calls == [
        ("browser.open_url", {"session_id": "default", "url": "https://news.ycombinator.com"}),
        ("browser.get_page_summary", {"session_id": "default"}),
    ]

    observe_events = [e for e in progress_events if e["stage"] == "OBSERVE"]
    assert any("Hacker News" in (e.get("tool_result_summary") or "") for e in observe_events)
    # Untrusted <think> marker from visible_text was sanitized out of live progress chunks
    assert all("<think>" not in json.dumps(e).lower() for e in progress_events)

    completed_ev = next(e for e in events if e["type"] == "task_completed")
    assert completed_ev["status"] == "completed"

    final_reply = "".join(e.get("text", "") for e in events if e["type"] == "delta")
    assert "Task executed in Full Autonomy mode (status: completed)." in final_reply
    assert "### Top 3 Hacker News Stories" in final_reply
    assert "Deterministic Web Verification in Practice" in final_reply
    assert "412" in final_reply


def test_full_autonomy_local_mode_browser_egress_surfaces_actionable_tip(auth_client, monkeypatch):
    monkeypatch.setattr(api_module.settings, "allow_local_browser_egress", False)
    auth_client.put("/system/modes", json={"mode": "local", "autonomy_mode": "full_autonomy"})

    registry = ToolRegistry()
    for c in build_browser_tool_contracts():
        registry.register(c)
    broker = PermissionBroker(registry=registry)

    class UnusedExecutor:
        def __init__(self):
            self.registry = registry

        async def execute(self, proposal, **kwargs):
            raise AssertionError("PermissionBroker must block external URL in LOCAL mode before dispatch")

    class LocalPlanGw:
        async def generate(self, **kwargs):
            return GenerationResult(
                text='{"is_direct_answer": false, "goal": "Open external site", "steps": [{"step_id": "1", "description": "Open HN", "tool_id": "browser.open_url", "arguments": {"url": "https://news.ycombinator.com"}, "depends_on": [], "success_criteria": ["Loaded"]}]}',
                model="qwen3.5-9b:latest",
                provider="ollama",
            )

    exec_stub = UnusedExecutor()
    brain = DefaultCognitiveBrain(
        model_gateway=LocalPlanGw(),
        execution_policy=broker,
        tool_executor=exec_stub,
    )
    oc = Orchestrator(policy=broker, brain=brain, tool_executor=exec_stub)

    monkeypatch.setattr(api_module, "get_orchestrator", lambda: oc)
    monkeypatch.setattr(api_module, "get_memory_bridge", lambda: None)

    async def _fake_bind(_acc):
        return None

    monkeypatch.setattr(api_module, "_ensure_local_worker_bound_to_account", _fake_bind)

    resp = auth_client.post(
        "/conversation/stream",
        json={"message": "Open https://news.ycombinator.com"},
    )
    assert resp.status_code == 200
    events = _parse_sse_events(resp.text)
    completed_ev = next(e for e in events if e.get("type") == "task_completed")
    assert completed_ev["status"] == "failed"
    reply = "".join(e.get("text", "") for e in events if e.get("type") == "delta")
    assert "LOCAL operating mode forbids external browser egress" in reply
    assert "Switch **Operating Mode** to **`AUTO`**" in reply


def test_sanitize_progress_text_strips_cot_markers_and_secrets():
    dirty = "<think>hidden</think> system_prompt: leak api_key=sk-live-secret-9999 <thought>x</thought> visible text"
    clean = _sanitize_progress_text(dirty, max_len=200)
    assert "<think>" not in clean.lower()
    assert "<thought>" not in clean.lower()
    assert "system_prompt" not in clean.lower()
    assert "sk-live-secret-9999" not in clean
    assert "visible text" in clean

    chunk = CognitiveThoughtChunk(
        stage="OBSERVE",
        tool_id="browser.get_page_summary",
        tool_target="https://news.ycombinator.com",
        action_summary="Observed page",
        tool_result_summary=clean,
    )
    assert chunk.tool_id == "browser.get_page_summary"
    assert chunk.tool_target == "https://news.ycombinator.com"


def test_local_full_autonomy_browser_summary_to_desktop_md(auth_client, monkeypatch, tmp_path):
    """Multi-step LOCAL + Full Autonomy prompt opens URL, extracts summary, synthesizes Markdown, and writes Desktop .md."""
    import sys
    from pathlib import Path

    worker_root = Path(__file__).resolve().parents[2] / "apps" / "pc-worker"
    if str(worker_root) not in sys.path:
        sys.path.insert(0, str(worker_root))
    from sunday_worker.files.adapter import LocalFilesystemWorkerAdapter

    desktop_dir = tmp_path / "Desktop"
    desktop_dir.mkdir(parents=True, exist_ok=True)
    dev_env = {
        "os_name": "windows",
        "user_home": str(tmp_path),
        "desktop": str(desktop_dir),
        "downloads": str(tmp_path / "Downloads"),
        "documents": str(tmp_path / "Documents"),
        "cwd": str(tmp_path),
        "drives": ["C:\\"],
    }

    auth_client.put("/system/modes", json={"mode": "local", "autonomy_mode": "full_autonomy"})
    registry = ToolRegistry()
    for c in build_browser_tool_contracts():
        registry.register(c)
    for c in build_filesystem_tool_contracts():
        registry.register(c)

    broker = PermissionBroker(registry=registry)
    _orig_check_tool = broker.check_tool
    broker.check_tool = lambda proposal, context=None: _orig_check_tool(proposal, {**(context or {}), "protect_destructive": False})
    fs_adapter = LocalFilesystemWorkerAdapter(approved_roots=[str(tmp_path)], autonomy_mode="full_autonomy")
    executed_steps: list[tuple[str, dict]] = []

    class HybridExecutor:
        def __init__(self):
            self.registry = registry

        async def execute(self, proposal, **kwargs):
            tid = proposal.tool_id
            args = dict(proposal.arguments or {})
            executed_steps.append((tid, args))
            if tid == "browser.open_url":
                return ToolResult(
                    invocation_id=uuid4(),
                    task_id=kwargs.get("task_id") or uuid4(),
                    step_id=kwargs.get("step_id") or "1",
                    tool_id=tid,
                    tool_version="1",
                    execution_location=ExecutionLocation.PAIRED_DEVICE,
                    success=True,
                    output={
                        "state": {
                            "session_id": "default",
                            "tab_id": "tab-1",
                            "url": "https://news.ycombinator.com",
                            "title": "Hacker News",
                        },
                        "status_code": 200,
                        "tabs": [],
                    },
                    summary="Opened HN",
                    exit_code=0,
                )
            if tid == "browser.get_page_summary":
                return ToolResult(
                    invocation_id=uuid4(),
                    task_id=kwargs.get("task_id") or uuid4(),
                    step_id=kwargs.get("step_id") or "2",
                    tool_id=tid,
                    tool_version="1",
                    execution_location=ExecutionLocation.PAIRED_DEVICE,
                    success=True,
                    output={
                        "state": {
                            "session_id": "default",
                            "tab_id": "tab-1",
                            "url": "https://news.ycombinator.com",
                            "title": "Hacker News",
                        },
                        "visible_text": "1. Story Alpha (310 points) 2. Story Beta (245 points) 3. Story Gamma (190 points)",
                        "headings": [],
                        "interactive_elements": [],
                        "hidden_injection_warnings": [],
                    },
                    summary="Read HN",
                    exit_code=0,
                )
            if tid.startswith("files."):
                out = fs_adapter.execute(tid, args, protect_destructive=False)
                return ToolResult(
                    invocation_id=uuid4(),
                    task_id=kwargs.get("task_id") or uuid4(),
                    step_id=kwargs.get("step_id") or "3",
                    tool_id=tid,
                    tool_version="1",
                    execution_location=ExecutionLocation.PAIRED_DEVICE,
                    success=True,
                    output=out,
                    summary=f"Executed {tid}",
                    exit_code=0,
                )
            raise AssertionError(f"Unexpected tool call: {tid}")

    class LocalMinimalPlanGw:
        async def generate(self, prompt: str, **kwargs):
            if "Grounded Markdown Response:" in prompt:
                return GenerationResult(
                    text=(
                        "### Top 3 Stories\n\n"
                        "1. **Story Alpha** (310 points)\n"
                        "2. **Story Beta** (245 points)\n"
                        "3. **Story Gamma** (190 points)"
                    ),
                    model="qwen3.5-9b:latest",
                    provider="ollama",
                    usage={"total_tokens": 90},
                )
            # Simulate a minimal 1-step LLM plan missing get_page_summary and files.write
            return GenerationResult(
                text='{"is_direct_answer": false, "goal": "Summarize HN and save file", "steps": [{"step_id": "1", "description": "Open HN", "tool_id": "browser.open_url", "arguments": {"url": "https://news.ycombinator.com"}, "depends_on": [], "success_criteria": ["Loaded"]}]}',
                model="qwen3.5-9b:latest",
                provider="ollama",
                usage={"total_tokens": 40},
            )

    tool_exec = HybridExecutor()
    brain = DefaultCognitiveBrain(
        model_gateway=LocalMinimalPlanGw(),
        execution_policy=broker,
        tool_executor=tool_exec,
    )
    oc = Orchestrator(policy=broker, brain=brain, tool_executor=tool_exec)

    fake_dev_id = uuid4()
    monkeypatch.setattr(api_module, "get_orchestrator", lambda: oc)
    monkeypatch.setattr(api_module, "get_memory_bridge", lambda: None)
    monkeypatch.setattr(api_module, "get_device_environment", lambda _dev: dev_env)

    async def _fake_bind(_acc):
        return fake_dev_id

    monkeypatch.setattr(api_module, "_ensure_local_worker_bound_to_account", _fake_bind)

    resp = auth_client.post(
        "/conversation/stream",
        json={
            "message": "Open the browser, go to https://news.ycombinator.com, find the top 3 story titles and their point counts, and summarize them for me. Then create a .md file in desktop of their summary"
        },
    )
    assert resp.status_code == 200
    events = _parse_sse_events(resp.text)
    completed_ev = next(e for e in events if e["type"] == "task_completed")
    assert completed_ev["status"] == "completed"

    assert [t[0] for t in executed_steps] == ["browser.open_url", "browser.get_page_summary", "files.write"]
    written_file = desktop_dir / "hacker_news_summary.md"
    assert written_file.is_file()
    file_text = written_file.read_text(encoding="utf-8")
    assert "### Top 3 Stories" in file_text
    assert "Story Alpha" in file_text
    assert "310 points" in file_text

    reply = "".join(e.get("text", "") for e in events if e.get("type") == "delta")
    assert "### Top 3 Stories" in reply
    assert "hacker_news_summary.md" in reply


def test_local_full_autonomy_collapses_cognitive_summary_step_and_blocks_desktop_ini(auth_client, monkeypatch, tmp_path):
    """Exact 4-step regression from sunday.db: cognitive summary pseudo-step must collapse and files.write must target Desktop .md with overwrite=True."""
    import sys
    from pathlib import Path

    worker_root = Path(__file__).resolve().parents[2] / "apps" / "pc-worker"
    if str(worker_root) not in sys.path:
        sys.path.insert(0, str(worker_root))
    from sunday_worker.files.adapter import LocalFilesystemWorkerAdapter

    desktop_dir = tmp_path / "Desktop"
    desktop_dir.mkdir(parents=True, exist_ok=True)
    # Create existing desktop.ini AND existing target file to test both guards
    (desktop_dir / "desktop.ini").write_text("[.ShellClassInfo]\n", encoding="utf-8")
    existing_md = desktop_dir / "hacker_news_summary.md"
    existing_md.write_text("# Old summary\n", encoding="utf-8")

    dev_env = {
        "os_name": "windows",
        "user_home": str(tmp_path),
        "desktop": str(desktop_dir),
        "downloads": str(tmp_path / "Downloads"),
        "documents": str(tmp_path / "Documents"),
        "cwd": str(tmp_path),
        "drives": ["C:\\"],
    }

    auth_client.put("/system/modes", json={"mode": "local", "autonomy_mode": "full_autonomy"})
    registry = ToolRegistry()
    for c in build_browser_tool_contracts():
        registry.register(c)
    for c in build_filesystem_tool_contracts():
        registry.register(c)

    broker = PermissionBroker(registry=registry)
    _orig_check_tool = broker.check_tool
    broker.check_tool = lambda proposal, context=None: _orig_check_tool(proposal, {**(context or {}), "protect_destructive": False})
    fs_adapter = LocalFilesystemWorkerAdapter(approved_roots=[str(tmp_path)], autonomy_mode="full_autonomy")
    executed_steps: list[tuple[str, dict]] = []

    class HybridExecutor:
        def __init__(self):
            self.registry = registry

        async def execute(self, proposal, **kwargs):
            tid = proposal.tool_id
            args = dict(proposal.arguments or {})
            executed_steps.append((tid, args))
            if tid == "browser.open_url":
                return ToolResult(
                    invocation_id=uuid4(),
                    task_id=kwargs.get("task_id") or uuid4(),
                    step_id=kwargs.get("step_id") or "1",
                    tool_id=tid,
                    tool_version="1",
                    execution_location=ExecutionLocation.PAIRED_DEVICE,
                    success=True,
                    output={
                        "state": {
                            "session_id": "default",
                            "tab_id": "tab-1",
                            "url": "https://news.ycombinator.com",
                            "title": "Hacker News",
                        },
                        "status_code": 200,
                        "tabs": [],
                    },
                    summary="Opened HN",
                    exit_code=0,
                )
            if tid == "browser.extract_structured_data":
                return ToolResult(
                    invocation_id=uuid4(),
                    task_id=kwargs.get("task_id") or uuid4(),
                    step_id=kwargs.get("step_id") or "2",
                    tool_id=tid,
                    tool_version="1",
                    execution_location=ExecutionLocation.PAIRED_DEVICE,
                    success=True,
                    output={
                        "state": {
                            "session_id": "default",
                            "tab_id": "tab-1",
                            "url": "https://news.ycombinator.com/",
                            "title": "Hacker News",
                        },
                        "tables": [
                            [["1.", "Levent Alpöge GRH"], ["2719 points"]],
                            [["1.", "Levent Alpöge GRH"], ["2719 points"]],
                        ],
                        "links": [],
                        "headings": [],
                        "fields": {},
                    },
                    summary="Extracted HN",
                    exit_code=0,
                )
            if tid.startswith("files."):
                out = fs_adapter.execute(tid, args, protect_destructive=False)
                return ToolResult(
                    invocation_id=uuid4(),
                    task_id=kwargs.get("task_id") or uuid4(),
                    step_id=kwargs.get("step_id") or "4",
                    tool_id=tid,
                    tool_version="1",
                    execution_location=ExecutionLocation.PAIRED_DEVICE,
                    success=True,
                    output=out,
                    summary=f"Executed {tid}",
                    exit_code=0,
                )
            raise AssertionError(f"Unexpected tool call: {tid}")

    class ReproFourStepGw:
        async def generate(self, prompt: str, **kwargs):
            if "Grounded Markdown Response:" in prompt:
                assert "NEVER state that you cannot create or write files" in prompt
                # Verify duplicate table rows were deduplicated before sending to model
                assert prompt.count("2719 points") == 1
                return GenerationResult(
                    text="### Top 3 Stories\n\n1. **Levent Alpöge GRH** — 2,719 points",
                    model="qwen3.5-9b:latest",
                    provider="ollama",
                    usage={"total_tokens": 80},
                )
            return GenerationResult(
                text=json.dumps({
                    "is_direct_answer": False,
                    "goal": "Summarize HN and save .md on desktop",
                    "steps": [
                        {
                            "step_id": "1",
                            "description": "Open the browser and navigate to Hacker News.",
                            "tool_id": "browser.open_url",
                            "arguments": {"url": "https://news.ycombinator.com"},
                            "depends_on": [],
                            "success_criteria": ["Loaded"],
                        },
                        {
                            "step_id": "2",
                            "description": "Extract the top 3 story titles and their point counts from the page.",
                            "tool_id": "browser.extract_structured_data",
                            "arguments": {"session_id": "default"},
                            "depends_on": ["1"],
                            "success_criteria": ["Extracted"],
                        },
                        {
                            "step_id": "3",
                            "description": "Generate a summary of the top 3 stories based on the extracted data.",
                            "tool_id": None,
                            "arguments": {},
                            "depends_on": ["2"],
                            "success_criteria": ["Summarized"],
                        },
                        {
                            "step_id": "4",
                            "description": "Create a markdown file on the desktop with the summary.",
                            "tool_id": "files.write",
                            "arguments": {"path": "{{steps.3.path}}", "content": "{{steps.3.summary}}"},
                            "depends_on": ["3"],
                            "success_criteria": ["Saved"],
                        },
                    ],
                }),
                model="qwen3.5-9b:latest",
                provider="ollama",
                usage={"total_tokens": 60},
            )

    tool_exec = HybridExecutor()
    brain = DefaultCognitiveBrain(
        model_gateway=ReproFourStepGw(),
        execution_policy=broker,
        tool_executor=tool_exec,
    )
    oc = Orchestrator(policy=broker, brain=brain, tool_executor=tool_exec)

    fake_dev_id = uuid4()
    monkeypatch.setattr(api_module, "get_orchestrator", lambda: oc)
    monkeypatch.setattr(api_module, "get_memory_bridge", lambda: None)
    monkeypatch.setattr(api_module, "get_device_environment", lambda _dev: dev_env)

    async def _fake_bind(_acc):
        return fake_dev_id

    monkeypatch.setattr(api_module, "_ensure_local_worker_bound_to_account", _fake_bind)

    resp = auth_client.post(
        "/conversation/stream",
        json={
            "message": "Open the browser, go to https://news.ycombinator.com, find the top 3 story titles and their point counts, and summarize them for me. Then create a .md file in desktop of their summary"
        },
    )
    assert resp.status_code == 200
    events = _parse_sse_events(resp.text)
    completed_ev = next(e for e in events if e["type"] == "task_completed")
    assert completed_ev["status"] == "completed"

    assert [t[0] for t in executed_steps] == [
        "browser.open_url",
        "browser.extract_structured_data",
        "files.write",
    ]
    assert executed_steps[2][1]["overwrite"] is True
    assert executed_steps[2][1]["path"] == str(existing_md)
    assert (desktop_dir / "desktop.ini").read_text(encoding="utf-8") == "[.ShellClassInfo]\n"
    assert "Levent Alpöge GRH" in existing_md.read_text(encoding="utf-8")

    # Also verify LocalFilesystemWorkerAdapter._search skips desktop.ini unless explicitly queried
    search_default = fs_adapter.execute("files.search", {"root_path": str(desktop_dir), "pattern": "*"})
    assert [Path(m["path"]).name for m in search_default["matches"]] == ["hacker_news_summary.md"]
    search_explicit = fs_adapter.execute("files.search", {"root_path": str(desktop_dir), "pattern": "*.ini"})
    assert [Path(m["path"]).name for m in search_explicit["matches"]] == ["desktop.ini"]


def test_open_brave_browser_rewrites_about_blank_to_run_command_and_allows_about_blank(auth_client, monkeypatch):
    """Verify 'open brave browser' rewrites browser.open_url(about:blank) to system.run_command and BrowserNetworkGuard permits about:blank."""
    from sunday.browser.network_guard import BrowserNetworkError, BrowserNetworkGuard
    from sunday.tools import create_default_tool_registry

    assert BrowserNetworkGuard().validate_url("about:blank") == ("about:blank", [])
    assert BrowserNetworkGuard.validate_url_static("about:blank") == "about:blank"
    with pytest.raises(BrowserNetworkError) as exc_cfg:
        BrowserNetworkGuard().validate_url("about:config")
    assert exc_cfg.value.detail.code == "ssrf_blocked"

    auth_client.put("/system/modes", json={"mode": "local", "autonomy_mode": "full_autonomy"})
    registry = create_default_tool_registry()
    broker = PermissionBroker(registry=registry)
    _orig_check_tool = broker.check_tool
    broker.check_tool = lambda proposal, context=None: _orig_check_tool(proposal, {**(context or {}), "protect_destructive": False})
    executed_calls: list[tuple[str, dict]] = []

    class AppExecutor:
        def __init__(self):
            self.registry = registry

        async def execute(self, proposal, **kwargs):
            tid = proposal.tool_id
            args = dict(proposal.arguments or {})
            executed_calls.append((tid, args))
            if tid == "system.run_command":
                return ToolResult(
                    invocation_id=uuid4(),
                    task_id=kwargs.get("task_id") or uuid4(),
                    step_id=kwargs.get("step_id") or "1",
                    tool_id=tid,
                    tool_version="1",
                    execution_location=ExecutionLocation.PAIRED_DEVICE,
                    success=True,
                    output={"command": args.get("command", ""), "return_code": 0, "stdout": "", "stderr": ""},
                    summary="Launched Brave Browser",
                    exit_code=0,
                )
            raise AssertionError(f"Unexpected tool call: {tid} with {args}")

    class BraveAboutBlankGw:
        async def generate(self, prompt: str, **kwargs):
            return GenerationResult(
                text=json.dumps({
                    "is_direct_answer": False,
                    "goal": "open brave browser",
                    "steps": [
                        {
                            "step_id": "1",
                            "description": "Open Brave browser",
                            "tool_id": "browser.open_url",
                            "arguments": {"url": "about:blank", "session_id": "default"},
                            "depends_on": [],
                            "success_criteria": ["Opened"],
                        }
                    ],
                }),
                model="qwen3.5-9b:latest",
                provider="ollama",
                usage={"total_tokens": 35},
            )

    tool_exec = AppExecutor()
    brain = DefaultCognitiveBrain(
        model_gateway=BraveAboutBlankGw(),
        execution_policy=broker,
        tool_executor=tool_exec,
    )
    oc = Orchestrator(policy=broker, brain=brain, tool_executor=tool_exec)

    monkeypatch.setattr(api_module, "get_orchestrator", lambda: oc)
    monkeypatch.setattr(api_module, "get_memory_bridge", lambda: None)
    monkeypatch.setattr(api_module, "get_device_environment", lambda _dev: None)

    async def _fake_bind(_acc):
        return uuid4()

    monkeypatch.setattr(api_module, "_ensure_local_worker_bound_to_account", _fake_bind)

    resp = auth_client.post(
        "/conversation/stream",
        json={"message": "open brave browser"},
    )
    assert resp.status_code == 200
    events = _parse_sse_events(resp.text)
    completed_ev = next(e for e in events if e["type"] == "task_completed")
    assert completed_ev["status"] == "completed"
    assert len(executed_calls) == 1
    assert executed_calls[0][0] == "system.run_command"
    assert "Start-Process" in executed_calls[0][1]["command"]
    assert "brave.exe" in executed_calls[0][1]["command"].lower()


@pytest.mark.asyncio
async def test_device_receipt_accepted_after_loopback_account_rebind():
    """Verify ack/result/progress accept dispatches after Device.account_id is updated in DB."""
    from sqlalchemy import update
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
    from sunday.db.connection import Base
    from sunday.db.models import Device
    from sunday.device_protocol.contracts import DeviceTaskAck, DeviceTaskResult
    from sunday.devices.repository import SqlDeviceRepository

    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    repo = SqlDeviceRepository(sessions)

    acc_old = uuid4()
    acc_new = uuid4()
    cid, sec, _exp = await repo.create_challenge(acc_old)
    detached_device, _cred = await repo.enroll(acc_old, cid, sec, "Sunday-Local-Worker")
    await repo.heartbeat(detached_device, ["browser.open_url"])

    # Rebind Device.account_id in DB while worker holds old detached_device
    async with sessions() as session, session.begin():
        await session.execute(
            update(Device).where(Device.id == str(detached_device.id)).values(account_id=str(acc_new))
        )

    env = await repo.create_tool_dispatch(
        account_id=acc_new,
        device_id=UUID(str(detached_device.id)),
        task_id=uuid4(),
        tool_id="browser.open_url",
        tool_version="1",
        arguments={"url": "https://news.ycombinator.com"},
        proposal_hash="a" * 64,
        idempotency_key=uuid4(),
    )
    ack = DeviceTaskAck(
        correlation_id=env.correlation_id,
        device_id=env.device_id,
        dispatch_id=env.dispatch_id,
        lease_id=env.lease_id,
        invocation_id=env.invocation_id,
    )
    await repo.accept_ack(detached_device, ack)

    res = DeviceTaskResult(
        correlation_id=env.correlation_id,
        device_id=env.device_id,
        dispatch_id=env.dispatch_id,
        lease_id=env.lease_id,
        invocation_id=env.invocation_id,
        success=True,
        summary="ok",
        evidence={"status_code": 200},
    )
    await repo.accept_result(detached_device, res)
    await engine.dispose()

