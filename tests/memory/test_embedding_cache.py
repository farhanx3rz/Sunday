"""Query embedding cache tests; recalled memory remains uncached and scoped."""

import asyncio

import pytest

from sunday.memory.models import MemoryType
from sunday.memory.repository import SqlMemoryRepository
from sunday.memory.retrieval import HybridRetriever
from tests.memory.conftest import ACCOUNT_A, OWNER_1


class CountingEmbeddingGateway:
    def __init__(self):
        self.calls = 0

    async def embed(self, texts, **kwargs):
        self.calls += 1
        await asyncio.sleep(0.01)
        return [[1.0, 0.0, 0.0] for _ in texts]


@pytest.mark.asyncio
async def test_concurrent_identical_queries_share_one_embedding(async_session):
    gateway = CountingEmbeddingGateway()
    repo = SqlMemoryRepository(async_session)
    await repo.store(
        ACCOUNT_A, OWNER_1, MemoryType.SEMANTIC, "Sunday embedding cache fact",
        embedding=[1.0, 0.0, 0.0], embedding_model="test-embed",
    )
    retriever = HybridRetriever(model_gateway=gateway, embedding_cache_ttl_seconds=60)

    vectors = await asyncio.gather(*(
        retriever._get_query_embedding("embedding cache fact", "test-embed")
        for _ in range(8)
    ))

    bundle = await retriever.retrieve(
        async_session, ACCOUNT_A, OWNER_1, "embedding cache fact",
        embedding_model="test-embed", limit=1,
    )

    assert gateway.calls == 1
    assert all(vector == [1.0, 0.0, 0.0] for vector in vectors)
    assert bundle.items[0].content == "Sunday embedding cache fact"


@pytest.mark.asyncio
async def test_embedding_cache_key_is_model_scoped(async_session):
    gateway = CountingEmbeddingGateway()
    retriever = HybridRetriever(model_gateway=gateway, embedding_cache_ttl_seconds=60)

    await retriever._get_query_embedding("same query", "model-a")
    await retriever._get_query_embedding("same query", "model-b")

    assert gateway.calls == 2
