"""Tests for Cognee-style Knowledge Graph Engine, Hermes/MemGPT Real-Time Self-Editing Tools,
inline <memory_edit .../> stream execution, and Memory Graph API endpoints.
"""

from __future__ import annotations

import asyncio
import importlib
import json
from types import SimpleNamespace
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

app_mod = importlib.import_module("sunday.api.app")
from sunday.cognition.schemas import ActionProposal
from sunday.core.security import token_store
from sunday.db.connection import Base
from sunday.memory.bridge import CognitiveMemoryBridge
from sunday.memory.knowledge_graph import extract_knowledge_triples
from sunday.memory.tools import register_memory_tools
from sunday.tools import ToolExecutor, create_default_tool_registry


@pytest.mark.asyncio
async def test_cognee_knowledge_graph_triples_and_multihop_retrieval(tmp_path):
    db_file = tmp_path / "cognee_kg.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file.as_posix()}", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    try:
        bridge = CognitiveMemoryBridge(session_factory=session_factory, model_gateway=None)
        acc = str(uuid4())

        # Extract Cognee triples directly
        extracted = extract_knowledge_triples(
            "Farhan is building Sunday using FastAPI, Ollama, and Playwright",
            subject_name="Farhan",
            project_tag="Sunday",
        )
        assert extracted["hub_key"] == "Projects"
        assert any(t["predicate"] == "works_on_project" and t["object"] == "Sunday" for t in extracted["triples"])
        assert any("FastAPI" in e for e in extracted["entities"])

        # Store two linked memories via archival_insert
        r1 = await bridge.execute_self_edit(
            account_id=acc,
            owner_id=acc,
            action="archival_insert",
            content="Sunday uses FastAPI and Ollama for local intelligence",
            project_tag="Sunday",
        )
        r2 = await bridge.execute_self_edit(
            account_id=acc,
            owner_id=acc,
            action="archival_insert",
            content="User prefers Monochrome UI and Minimal Design",
            memory_type="preference",
            relation_target="Sunday",
            relation_type="relates_to",
        )
        assert r1["memory_id"] != r2["memory_id"]

        # Cognify & verify graph endpoint structure
        graph = await bridge.get_memory_graph(account_id=acc, owner_id=acc, user_name="Farhan")
        assert graph["user_name"] == "Farhan"
        assert graph["stats"]["total_memories"] >= 2
        assert graph["stats"]["total_connections"] >= 7  # 6 hub spokes + leaf branches + relation
        node_labels = [n["label"] for n in graph["nodes"]]
        assert "Farhan" in node_labels
        assert "Projects" in node_labels
        assert "Tech & Tools" in node_labels
        assert "Preferences" in node_labels
        assert any(e["kind"] == "relation" for e in graph["edges"])

        # Multi-hop retrieval: searching "Ollama" should also recall related node via graph hop when needed
        recalled = await bridge.retrieve(account_id=acc, owner_id=acc, query="Ollama", limit=5)
        assert any("FastAPI" in item.content for item in recalled)
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_hermes_memgpt_tools_and_inline_realtime_self_editing(tmp_path):
    db_file = tmp_path / "hermes_mem.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file.as_posix()}", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    try:
        bridge = CognitiveMemoryBridge(session_factory=session_factory, model_gateway=None)
        acc = str(uuid4())

        # Register Hermes memory tools on isolated ToolRegistry backed by test bridge
        reg = create_default_tool_registry()
        register_memory_tools(reg, memory_bridge_getter=lambda: bridge)
        # Re-register with custom getter cleanly via build_memory_tool_contracts
        from sunday.memory.tools import build_memory_tool_contracts
        for c in build_memory_tool_contracts(memory_bridge_getter=lambda: bridge):
            reg.register(c, allow_override=True)
        executor = ToolExecutor(registry=reg)
        task_id = uuid4()

        # 1. memory.core_append
        res_app = await executor.execute(
            ActionProposal(
                tool_id="memory.core_append",
                arguments={"block": "human", "content": "Builds Sunday on an AMD RX 9060 XT workstation"},
            ),
            task_id=task_id,
            step_id="m1",
            account_id=acc,
            owner_id=acc,
        )
        assert res_app.success is True
        assert "RX 9060 XT" in res_app.output["updated_text"]
        assert res_app.output["mirrored_memory_id"] is not None

        # 2. memory.core_replace
        res_rep = await executor.execute(
            ActionProposal(
                tool_id="memory.core_replace",
                arguments={
                    "block": "human",
                    "old_content": "AMD RX 9060 XT",
                    "new_content": "AMD Radeon RX 9060 XT (16GB)",
                },
            ),
            task_id=task_id,
            step_id="m2",
            account_id=acc,
            owner_id=acc,
        )
        assert res_rep.success is True
        assert res_rep.output["replaced"] is True
        assert "16GB" in res_rep.output["updated_text"]

        # 3. memory.archival_insert & memory.archival_search
        res_ins = await executor.execute(
            ActionProposal(
                tool_id="memory.archival_insert",
                arguments={"content": "Goal is shipping Memory Graph + Mobile PWA", "memory_type": "working", "project_tag": "Sunday"},
            ),
            task_id=task_id,
            step_id="m3",
            account_id=acc,
            owner_id=acc,
        )
        assert res_ins.success is True
        assert res_ins.output["memory_id"]

        res_search = await executor.execute(
            ActionProposal(
                tool_id="memory.archival_search",
                arguments={"query": "Mobile PWA"},
            ),
            task_id=task_id,
            step_id="m4",
            account_id=acc,
            owner_id=acc,
        )
        assert res_search.success is True
        assert res_search.output["total"] >= 1

        # 4. Real-time inline <memory_edit .../> parsing & stripping during generation
        raw_reply = (
            'Got it! <memory_edit action="core_append" block="active_goals" content="Integrate Cognee knowledge graph into Sunday" />'
            "I've added Cognee knowledge graph integration to your active goals."
        )
        cleaned_reply, edits = await bridge.apply_inline_memory_edits(
            account_id=acc,
            owner_id=acc,
            text=raw_reply,
        )
        assert "<memory_edit" not in cleaned_reply
        assert "I've added Cognee knowledge graph integration" in cleaned_reply
        assert len(edits) == 1
        assert edits[0]["block"] == "active_goals"

        profile, _ = await bridge.profile_service.get_profile(acc, acc)
        assert "Cognee knowledge graph" in profile.core_memory_blocks["active_goals"]
    finally:
        await engine.dispose()


def test_memory_graph_api_endpoints_and_stream_inline_edit(tmp_path, monkeypatch):
    db_file = tmp_path / "api_kg.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file.as_posix()}", echo=False)

    async def _init():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    asyncio.run(_init())
    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    bridge = CognitiveMemoryBridge(session_factory=session_factory, model_gateway=None)

    class _FakeStreamGateway:
        async def stream(self, **kwargs):
            yield SimpleNamespace(text='Understood! <memory_edit action="core_append" block="human" ', done=False)
            yield SimpleNamespace(text='content="Prefers dark orange UI graphs" />I updated your preferences.', done=False)
            yield SimpleNamespace(text="", done=True)

    fake_gw = _FakeStreamGateway()
    monkeypatch.setattr(app_mod, "get_memory_bridge", lambda: bridge)
    monkeypatch.setattr(app_mod, "get_model_gateway", lambda: fake_gw)

    try:
        tok = token_store.generate_token("test-kg-ui")
        client = TestClient(app_mod.app)
        headers = {"Authorization": f"Bearer {tok}"}

        # 1. Create a memory node via POST /memory/items
        r_create = client.post(
            "/memory/items",
            headers=headers,
            json={"content": "Building Sunday using FastAPI and React", "project_tag": "Sunday"},
        )
        assert r_create.status_code == 200
        assert r_create.json()["created"] is True

        # 2. Mutate Hermes working block via POST /memory/core-blocks
        r_blk = client.post(
            "/memory/core-blocks",
            headers=headers,
            json={"block": "active_goals", "action": "append", "content": "Build Sunday Mobile Companion"},
        )
        assert r_blk.status_code == 200
        assert "Mobile Companion" in r_blk.json()["updated_text"]

        # 3. Stream conversation producing split-chunk inline <memory_edit .../>
        with client.stream(
            "POST",
            "/conversation/stream",
            headers=headers,
            json={"message": "Remember I like dark orange UI graphs", "model": "qwen3.5-9b:latest"},
        ) as resp:
            assert resp.status_code == 200
            raw_sse = "".join(resp.iter_text())

        assert '"type": "memory_edit"' in raw_sse
        assert "<memory_edit" not in raw_sse
        assert "I updated your preferences." in raw_sse

        # 4. Trigger Cognify & inspect GET /memory/graph
        r_cog = client.post("/memory/cognify", headers=headers)
        assert r_cog.status_code == 200
        assert r_cog.json()["cognified"] is True

        r_graph = client.get("/memory/graph", headers=headers)
        assert r_graph.status_code == 200
        gdata = r_graph.json()
        assert gdata["available"] is True
        assert gdata["stats"]["total_memories"] >= 2
        assert "Prefers dark orange UI graphs" in gdata["core_memory_blocks"]["human"]
    finally:
        asyncio.run(engine.dispose())


@pytest.mark.asyncio
async def test_multi_section_structured_turn_populates_all_graph_hubs_and_hermes_blocks(tmp_path):
    db_file = tmp_path / "multi_section_kg.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file.as_posix()}", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    structured_msg = """1. Core identity and creator
Farhan — Creator and Owner
- Created Sunday as a long-term personal AI assistant and autonomous agent.
- Wants to build and own an AI system rather than depend entirely on third-party assistants.
- Takes an active role in software development, architecture, testing, and product decisions.
- Values technical independence, privacy, reliability, and control.

2. Sunday — Main project
Sunday — Personal AI Agent
- Designed to understand natural-language goals, remember context, plan tasks, and execute actions.
- Combines cloud intelligence with a local Windows device worker.
- Includes persistent memory, knowledge graphs, GraphRAG, browser automation, desktop automation, voice, and tool execution.
- Should become a capable personal agent that can independently complete meaningful computer-based tasks.
- Must maintain one coherent cognitive architecture rather than multiple disconnected agents.

3. Technical interests
- Artificial intelligence and large language models.
- Autonomous agents and agentic workflows.
- Knowledge graphs, GraphRAG, and retrieval-augmented generation.
- Long-term memory and working-memory architectures.
- Backend engineering, APIs, Python, React, and TypeScript.
- Computer automation, tool calling, and model orchestration.
- Security, privacy, and local-first computing.
4. Working preferences
- Prefers complete, working implementations over superficial demonstrations.
- Wants root causes fixed rather than temporary workarounds.
- Expects tests, regression checks, and honest implementation reports.
- Prefers existing architecture to be inspected before changes are made.
- Values direct feedback and wants architectural weaknesses identified.
- Dislikes unnecessary complexity, dependencies, and technical debt.
5. Design preferences
- Professional, modern, polished interfaces.
- Clean layouts, consistent typography, and thoughtful spacing.
- Dark themes are preferred for relevant existing projects, with carefully chosen accent colors.
- Avoid generic AI-generated aesthetics, excessive gradients, clutter, and unnecessary animations.
- Advanced functionality should remain accessible without overwhelming the main interface."""

    try:
        bridge = CognitiveMemoryBridge(session_factory=session_factory, model_gateway=None)
        acc = str(uuid4())
        res = await bridge.process_conversation_turn_async(
            account_id=acc,
            owner_id=acc,
            conversation_id=str(uuid4()),
            user_message=structured_msg,
            assistant_message="Captured.",
        )
        assert len(res["stored_ids"]) == 27

        graph = await bridge.get_memory_graph(account_id=acc, owner_id=acc, user_name="Farhan")
        hub_counts = {h["key"]: h["child_count"] for h in graph["hubs"]}
        assert hub_counts["Personal"] == 4
        assert hub_counts["Projects"] == 5
        assert hub_counts["Interests"] == 5
        assert hub_counts["Tech & Tools"] == 2
        assert hub_counts["Preferences"] == 11

        all_contents = " ".join(n["content"] for n in graph["nodes"] if n["kind"] == "memory")
        assert "Dark themes" in all_contents
        assert "Avoid generic AI-generated aesthetics" in all_contents

        project_labels = [
            n["label"] for n in graph["nodes"]
            if n["kind"] in ("memory", "profile") and n["hub_key"] == "Projects"
        ]
        assert len(set(project_labels)) == len(project_labels)  # No duplicate 'Sunday' collapses
        assert "Farhan" in graph["core_memory_blocks"]["human"] or "privacy" in graph["core_memory_blocks"]["human"]
        assert "Prefers complete" in graph["core_memory_blocks"]["persona"]
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_architecture_knowledge_document_full_ingestion(tmp_path):
    db_file = tmp_path / "arch_kg.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file.as_posix()}", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    arch_doc = """# SUNDAY — ARCHITECTURE KNOWLEDGE

**Knowledge Type:** System Architecture

## 1. System Overview

Sunday is a hybrid autonomous AI system combining a centralized cloud backend, paired local Windows PC execution workers, and client applications.

## 2. Core Architecture

**Sunday Core**
- The central authoritative backend of the system.
**Cloud API**
- Built with FastAPI and provides HTTPS interfaces.
**Orchestrator**
- Owns the authoritative task lifecycle.
**Cognitive Core**
- Responsible for reasoning, planning, and verification.

## 3. Memory Architecture

**Memory Service**
- Provides canonical persistent memory.
**Working Memory**
Contains four principal memory blocks:
- `human`
- `active_goals`

## 5. Tool and Execution Architecture

**Tool Executor**
- Routes cloud capabilities to cloud execution and local capabilities to paired device workers.
**Permission Broker**
- Central authorization authority returning ALLOW or DENY.

## 6. PC Device Worker Architecture

**PC Device Worker**
- A separate Windows process paired with Sunday Core.

## 7. Security and Autonomy

**Restricted Autonomy**
- Default operating configuration.
**Operating Modes**
- `LOCAL`, `ONLINE`, `AUTO`, `OFFLINE LOCK`
**OFFLINE LOCK**
- Enforces network-egress restrictions across external boundaries.

## 8. Client Architecture

**Desktop Application**
- Built using Tauri 2 and React 18.
**Mobile PWA**
- Planned client sharing the same cloud account.

## 9. Data and Persistence Architecture

**PostgreSQL**
- Canonical database for persistent system records.
**pgvector**
- Vector extension supporting semantic memory retrieval.

## 10. Architecture Relationships

- Sunday Core **contains** the Orchestrator.
- Cognitive Core **uses** Memory Service.

## 11. Architecture Evolution

- **Version 2.1:** Established the hybrid Cloud Core and PC Device Worker architecture.
- **Version 2.6:** Completed the latest implementation gap remediation and verification sign-off.

## 12. Future Architecture Components

The following capabilities are planned and must not be treated as implemented:

- Mobile PWA application."""

    try:
        bridge = CognitiveMemoryBridge(session_factory=session_factory, model_gateway=None)
        acc = str(uuid4())
        res = await bridge.process_conversation_turn_async(
            account_id=acc,
            owner_id=acc,
            conversation_id=str(uuid4()),
            user_message=arch_doc,
            assistant_message="Architecture captured.",
        )
        assert len(res["stored_ids"]) >= 18

        graph = await bridge.get_memory_graph(account_id=acc, owner_id=acc, user_name="Farhan")
        labels = {n["label"] for n in graph["nodes"] if n["kind"] == "memory"}
        assert "System Overview" in labels
        assert "Sunday Core" in labels
        assert "Cloud API" in labels
        assert "Orchestrator" in labels
        assert "Cognitive Core" in labels
        assert "Tool Executor" in labels
        assert "Permission Broker" in labels
        assert "PC Device Worker" in labels
        assert "Operating Modes" in labels
        assert "OFFLINE LOCK" in labels
        assert "Desktop Application" in labels
        assert "Mobile PWA" in labels
        assert "PostgreSQL" in labels
        assert "following capabilities" not in labels
        assert not any(n["kind"] == "profile" for n in graph["nodes"])
        assert any(e["kind"] == "relation" and e["relation_type"] in {"contains", "uses"} for e in graph["edges"])
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_hermes_overwrite_no_duplicate_and_cognify_all_batched(tmp_path):
    db_file = tmp_path / "hermes_batch_kg.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file.as_posix()}", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    try:
        bridge = CognitiveMemoryBridge(session_factory=session_factory, model_gateway=None)
        acc = str(uuid4())

        await bridge.execute_self_edit(
            account_id=acc,
            owner_id=acc,
            action="archival_insert",
            content="Sunday uses FastAPI and Ollama for local intelligence.",
            project_tag="Sunday",
        )
        await bridge.execute_self_edit(
            account_id=acc,
            owner_id=acc,
            action="archival_insert",
            content="Sunday Core uses PostgreSQL and pgvector.",
            project_tag="Sunday",
        )
        before_items = await bridge.list_memories(account_id=acc, owner_id=acc)
        assert len(before_items) == 2

        # Hermes core_overwrite must NOT insert a duplicate MemoryItem into SQL archival store
        ow_res = await bridge.execute_self_edit(
            account_id=acc,
            owner_id=acc,
            action="core_overwrite",
            block="human",
            content="- My name is Farhan\n- Builds Sunday",
        )
        assert ow_res["action"] == "core_overwrite"
        assert ow_res["memory_id"] is None
        after_items = await bridge.list_memories(account_id=acc, owner_id=acc)
        assert len(after_items) == 2

        # Batched cognify_all synthesizes triples & relations cleanly
        cog = await bridge.kg_engine.cognify_all(account_id=acc, owner_id=acc)
        assert cog["cognified_items"] == 2
        assert cog["total_triples"] >= 2

        graph = await bridge.get_memory_graph(account_id=acc, owner_id=acc, user_name="Farhan")
        assert graph["stats"]["sql_memories"] == 2
        assert "My name is Farhan" in graph["core_memory_blocks"]["human"]
        assert graph["stats"]["sql_relations"] >= 1
    finally:
        await engine.dispose()


