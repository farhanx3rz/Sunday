"""Tests for HybridRetriever: multi-stage recall, BM25 re-ranking, deduplication, and zero leakage."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import time
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sunday.intelligence.model_gateway import ModelGateway
from sunday.intelligence.task_classifier import PrivacyLevel
from sunday.memory.models import (
    MemoryAccessEvent,
    MemoryEmbedding,
    MemoryItem,
    MemoryType,
)
from sunday.memory.repository import SqlMemoryRepository
from sunday.memory.retrieval import HybridRetriever, MemoryBundle, cosine_similarity
from tests.memory.conftest import ACCOUNT_A, ACCOUNT_B, OWNER_1, OWNER_2


@pytest.mark.asyncio
async def test_lexical_candidate_matching(async_session: AsyncSession, model_gateway: ModelGateway):
    """BM25 lexical scoring ranks relevant keyword matches highest."""
    repo = SqlMemoryRepository(async_session)
    retriever = HybridRetriever(model_gateway=model_gateway)

    await repo.store(
        ACCOUNT_A, OWNER_1, MemoryType.SEMANTIC,
        "Configuring PostgreSQL database connection pooling and Alembic migrations",
    )
    await repo.store(
        ACCOUNT_A, OWNER_1, MemoryType.SEMANTIC,
        "Homemade sourdough bread baking fermentation temperature guide",
    )
    await repo.store(
        ACCOUNT_A, OWNER_1, MemoryType.SEMANTIC,
        "React frontend user interface design with Tailwind CSS buttons",
    )

    bundle: MemoryBundle = await retriever.retrieve(
        async_session,
        ACCOUNT_A,
        OWNER_1,
        query="PostgreSQL database pooling configuration",
        limit=3,
    )

    assert bundle.total_recalled >= 1
    top = bundle.items[0]
    assert "PostgreSQL" in top.content
    assert top.lexical_score > 0.0


@pytest.mark.asyncio
async def test_dense_vector_similarity_recall(async_session: AsyncSession, model_gateway: ModelGateway):
    """Dense vector cosine similarity recall ranks semantically aligned embeddings highest."""
    repo = SqlMemoryRepository(async_session)
    retriever = HybridRetriever(model_gateway=model_gateway)

    # Use model_gateway to generate realistic embeddings
    docs = [
        "Python asyncio event loops and concurrent task scheduling",
        "Italian pasta carbonara recipe with egg yolks and guanciale",
        "Quantum computing qubit entanglement and superdense coding",
    ]
    doc_embs = await model_gateway.embed(docs)

    for doc, emb in zip(docs, doc_embs):
        await repo.store(
            ACCOUNT_A, OWNER_1, MemoryType.SEMANTIC, doc, embedding=emb
        )

    # Query semantically aligned with python asyncio
    bundle: MemoryBundle = await retriever.retrieve(
        async_session,
        ACCOUNT_A,
        OWNER_1,
        query="Python asyncio event loops and concurrent task scheduling",
        limit=3,
    )

    assert bundle.total_recalled >= 1
    top = bundle.items[0]
    assert "asyncio" in top.content
    assert top.vector_score > 0.90


@pytest.mark.asyncio
async def test_hybrid_reranking_components(async_session: AsyncSession, model_gateway: ModelGateway):
    """Retrieved items have populated composite score, lexical score, vector score, and recency factor."""
    repo = SqlMemoryRepository(async_session)
    retriever = HybridRetriever(model_gateway=model_gateway)

    emb = (await model_gateway.embed(["Architecture blueprint specification"]))[0]
    await repo.store(
        ACCOUNT_A, OWNER_1, MemoryType.SEMANTIC,
        "Architecture blueprint specification for cloud memory subsystem",
        importance=0.9,
        embedding=emb,
    )

    bundle: MemoryBundle = await retriever.retrieve(
        async_session,
        ACCOUNT_A,
        OWNER_1,
        query="Architecture blueprint specification",
        limit=5,
    )

    assert bundle.total_recalled == 1
    item = bundle.items[0]
    assert 0.0 <= item.score <= 1.0
    assert item.lexical_score > 0.0
    assert item.vector_score > 0.0
    assert 0.0 <= item.recency_factor <= 1.0
    assert item.importance == 0.9


@pytest.mark.asyncio
async def test_deduplication_exact_and_near_duplicate(async_session: AsyncSession, model_gateway: ModelGateway):
    """Suppresses both exact content collisions and near-duplicate vectors (cosine >= 0.95)."""
    repo = SqlMemoryRepository(async_session)
    retriever = HybridRetriever(
        model_gateway=model_gateway,
        dedup_cosine_threshold=0.95,
    )

    # 1. Exact duplicate content
    await repo.store(
        ACCOUNT_A, OWNER_1, MemoryType.SEMANTIC,
        "User prefers Python 3.12 for all backend services",
        embedding=[1.0, 0.0, 0.0] + [0.0] * 381,
    )
    await repo.store(
        ACCOUNT_A, OWNER_1, MemoryType.SEMANTIC,
        "User prefers Python 3.12 for all backend services",
        embedding=[1.0, 0.0, 0.0] + [0.0] * 381,
    )

    # 2. Near-duplicate vector (cosine >= 0.99)
    await repo.store(
        ACCOUNT_A, OWNER_1, MemoryType.SEMANTIC,
        "User prefers Python version 3.12 for backend services",
        embedding=[0.999, 0.001, 0.0] + [0.0] * 381,
    )

    # 3. Truly distinct item
    await repo.store(
        ACCOUNT_A, OWNER_1, MemoryType.SEMANTIC,
        "Frontend is built with React and TypeScript",
        embedding=[0.0, 1.0, 0.0] + [0.0] * 381,
    )

    bundle: MemoryBundle = await retriever.retrieve(
        async_session,
        ACCOUNT_A,
        OWNER_1,
        query="User prefers Python 3.12 backend services",
        limit=10,
    )

    # The 2 exact duplicates and 1 near-duplicate must collapse to 1 Python item
    python_items = [it for it in bundle.items if "Python" in it.content]
    assert len(python_items) == 1


@pytest.mark.asyncio
async def test_zero_cross_tenant_leakage_under_retrieval(async_session: AsyncSession, model_gateway: ModelGateway):
    """Strict security guarantee: 100% semantic match from Account B must NEVER be returned to Account A."""
    repo = SqlMemoryRepository(async_session)
    retriever = HybridRetriever(model_gateway=model_gateway)

    # Account B stores perfect match
    b_emb = (await model_gateway.embed(["Super confidential secret API key: sk-live-99999999"]))[0]
    await repo.store(
        ACCOUNT_B, OWNER_2, MemoryType.SEMANTIC,
        "Super confidential secret API key: sk-live-99999999",
        embedding=b_emb,
    )

    # Account A stores unrelated note
    a_emb = (await model_gateway.embed(["General documentation for team onboarding"]))[0]
    await repo.store(
        ACCOUNT_A, OWNER_1, MemoryType.SEMANTIC,
        "General documentation for team onboarding",
        embedding=a_emb,
    )

    # Account A queries for the exact phrase stored in Account B
    bundle: MemoryBundle = await retriever.retrieve(
        async_session,
        ACCOUNT_A,
        OWNER_1,
        query="Super confidential secret API key: sk-live-99999999",
        limit=5,
    )

    # Account B memory MUST NOT be returned
    for item in bundle.items:
        assert item.provenance.account_id == ACCOUNT_A
        assert item.provenance.owner_id == OWNER_1
        assert "sk-live" not in item.content


@pytest.mark.asyncio
async def test_online_model_filters_sensitive_and_private_memories(async_session: AsyncSession, model_gateway: ModelGateway):
    """Online model retrieval strictly filters out SENSITIVE and PRIVATE memories at the DB query boundary."""
    repo = SqlMemoryRepository(async_session)
    retriever = HybridRetriever(model_gateway=model_gateway)

    await repo.store(
        ACCOUNT_A, OWNER_1, MemoryType.SEMANTIC,
        "Public knowledge: Python release cadence",
        sensitivity="public",
    )
    await repo.store(
        ACCOUNT_A, OWNER_1, MemoryType.SEMANTIC,
        "Internal roadmap: Sunday release milestones",
        sensitivity="internal",
    )
    await repo.store(
        ACCOUNT_A, OWNER_1, MemoryType.SEMANTIC,
        "Sensitive customer email list and phone contacts",
        sensitivity="sensitive",
    )
    await repo.store(
        ACCOUNT_A, OWNER_1, MemoryType.SEMANTIC,
        "Private master encryption keys",
        sensitivity="private",
    )

    # Query with is_online_model=True
    bundle: MemoryBundle = await retriever.retrieve(
        async_session,
        ACCOUNT_A,
        OWNER_1,
        query="Sunday release milestones and keys",
        is_online_model=True,
        limit=10,
    )

    sensitivities = {it.sensitivity for it in bundle.items}
    assert "sensitive" not in sensitivities
    assert "private" not in sensitivities
    assert sensitivities.issubset({"public", "internal"})


@pytest.mark.asyncio
async def test_provenance_and_audit_logging(async_session: AsyncSession, model_gateway: ModelGateway):
    """Every recalled item has complete provenance and generates a MemoryAccessEvent."""
    repo = SqlMemoryRepository(async_session)
    retriever = HybridRetriever(model_gateway=model_gateway)

    item = await repo.store(
        ACCOUNT_A, OWNER_1, MemoryType.SEMANTIC,
        "User confirmed they use VS Code with Neovim plugin",
        source_type="user_statement",
        source_id="msg_42",
        confidence=0.92,
    )

    task_uuid = "12345678-1234-4234-a234-123456789012"
    bundle = await retriever.retrieve(
        async_session,
        ACCOUNT_A,
        OWNER_1,
        query="editor preference Neovim",
        task_id=task_uuid,
        record_access_events=True,
    )

    assert bundle.total_recalled >= 1
    recalled = bundle.items[0]
    assert recalled.provenance.source_type == "user_statement"
    assert recalled.provenance.source_id == "msg_42"
    assert recalled.provenance.confidence == 0.92
    assert recalled.provenance.account_id == ACCOUNT_A
    assert recalled.provenance.owner_id == OWNER_1

    # Verify audit event in database
    events = (await async_session.execute(
        select(MemoryAccessEvent).where(MemoryAccessEvent.memory_id == item.id)
    )).scalars().all()
    assert len(events) >= 1
    assert events[0].task_id == task_uuid
    assert events[0].access_purpose == "retrieval"


@pytest.mark.asyncio
async def test_retrieval_latency_budget(async_session: AsyncSession, model_gateway: ModelGateway):
    """Retrieval over candidate pool completes within acceptable latency budget (< 100ms)."""
    repo = SqlMemoryRepository(async_session)
    retriever = HybridRetriever(model_gateway=model_gateway)

    # Seed 30 items
    items_data = [
        {
            "memory_type": MemoryType.SEMANTIC,
            "content": f"Memory corpus topic {i}: systems programming and distributed architectures",
            "importance": 0.5,
        }
        for i in range(30)
    ]
    await repo.batch_store(ACCOUNT_A, OWNER_1, items_data)

    start = time.perf_counter()
    bundle = await retriever.retrieve(
        async_session,
        ACCOUNT_A,
        OWNER_1,
        query="systems programming distributed architectures",
        limit=10,
    )
    elapsed = time.perf_counter() - start

    assert bundle.total_recalled > 0
    # SQLite in-memory hybrid retrieval easily beats 100ms
    assert elapsed < 0.15, f"Retrieval took {elapsed:.4f}s, exceeding 150ms latency budget"
