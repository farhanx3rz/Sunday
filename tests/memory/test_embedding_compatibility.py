"""Regression tests for model/dimension-safe vector retrieval."""

import pytest

from sunday.memory.models import MemoryType
from sunday.memory.repository import SqlMemoryRepository
from tests.memory.conftest import ACCOUNT_A, OWNER_1


@pytest.mark.asyncio
async def test_vector_search_rejects_cross_dimension_candidates(async_session):
    repo = SqlMemoryRepository(async_session)
    await repo.store(
        ACCOUNT_A, OWNER_1, MemoryType.SEMANTIC, "768 dimensional record",
        embedding=[1.0] + [0.0] * 767, embedding_model="embed-768",
    )
    await repo.store(
        ACCOUNT_A, OWNER_1, MemoryType.SEMANTIC, "1536 dimensional record",
        embedding=[1.0] + [0.0] * 1535, embedding_model="embed-1536",
    )

    results = await repo.vector_search_candidates(
        ACCOUNT_A, OWNER_1, [1.0] + [0.0] * 767,
        embedding_model="embed-768",
    )

    assert len(results) == 1
    assert results[0][0].content == "768 dimensional record"


@pytest.mark.asyncio
async def test_vector_search_rejects_same_dimension_other_model(async_session):
    repo = SqlMemoryRepository(async_session)
    await repo.store(
        ACCOUNT_A, OWNER_1, MemoryType.SEMANTIC, "model a",
        embedding=[1.0, 0.0, 0.0], embedding_model="model-a",
    )
    await repo.store(
        ACCOUNT_A, OWNER_1, MemoryType.SEMANTIC, "model b",
        embedding=[1.0, 0.0, 0.0], embedding_model="model-b",
    )

    results = await repo.vector_search_candidates(
        ACCOUNT_A, OWNER_1, [1.0, 0.0, 0.0], embedding_model="model-a",
    )

    assert [item.content for item, _ in results] == ["model a"]
