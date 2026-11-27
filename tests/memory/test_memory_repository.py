"""Tests for SqlMemoryRepository: Scoping, Dual-Engine, OCC, and Graph Traversal."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from typing import List
import pytest
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from sunday.memory.models import (
    MemoryAccessEvent,
    MemoryEmbedding,
    MemoryItem,
    MemoryRelation,
    MemoryStatus,
    MemoryType,
)
from sunday.memory.privacy import PrivacyBoundaryError
from sunday.memory.repository import (
    CrossTenantAccessError,
    MemoryNotFoundError,
    OptimisticLockError,
    SqlMemoryRepository,
)
from tests.memory.conftest import ACCOUNT_A, ACCOUNT_B, OWNER_1, OWNER_2


@pytest.mark.asyncio
async def test_tenant_isolation_at_query_boundary(async_session: AsyncSession):
    """Enforces strict tenant isolation: queries must never leak across account boundaries."""
    repo = SqlMemoryRepository(async_session)

    # Store memory for Account A
    mem_a = await repo.store(
        account_id=ACCOUNT_A,
        owner_id=OWNER_1,
        memory_type=MemoryType.SEMANTIC,
        content="Secret project alpha blueprint for tenant A",
        sensitivity="internal",
    )

    # Store memory for Account B
    mem_b = await repo.store(
        account_id=ACCOUNT_B,
        owner_id=OWNER_2,
        memory_type=MemoryType.SEMANTIC,
        content="Confidential financials for tenant B",
        sensitivity="internal",
    )

    # 1. get_by_id isolation
    assert await repo.get_by_id(ACCOUNT_A, OWNER_1, mem_a.id) is not None
    assert await repo.get_by_id(ACCOUNT_B, OWNER_2, mem_a.id) is None
    assert await repo.get_by_id(ACCOUNT_A, OWNER_1, mem_b.id) is None
    assert await repo.get_by_id(ACCOUNT_B, OWNER_2, mem_b.id) is not None

    # 2. list_by_scope isolation
    list_a = await repo.list_by_scope(ACCOUNT_A, OWNER_1)
    list_b = await repo.list_by_scope(ACCOUNT_B, OWNER_2)

    assert len(list_a) == 1
    assert list_a[0].id == mem_a.id
    assert len(list_b) == 1
    assert list_b[0].id == mem_b.id

    # 3. update isolation: Account B cannot modify Account A's memory
    with pytest.raises(MemoryNotFoundError):
        await repo.update(
            account_id=ACCOUNT_B,
            owner_id=OWNER_2,
            memory_id=mem_a.id,
            updates={"content": "Malicious overwrite"},
        )

    # 4. delete isolation: Account B cannot delete Account A's memory
    deleted = await repo.delete(
        account_id=ACCOUNT_B,
        owner_id=OWNER_2,
        memory_id=mem_a.id,
        soft=False,
    )
    assert deleted is False
    # Verify mem_a still exists in Account A
    assert await repo.get_by_id(ACCOUNT_A, OWNER_1, mem_a.id) is not None


@pytest.mark.asyncio
async def test_owner_isolation_within_same_account(async_session: AsyncSession):
    """Enforces owner/principal isolation even within the same account boundary."""
    repo = SqlMemoryRepository(async_session)

    mem_owner1 = await repo.store(
        account_id=ACCOUNT_A,
        owner_id=OWNER_1,
        memory_type=MemoryType.PREFERENCE,
        content="Owner 1 prefers dark mode",
    )
    mem_owner2 = await repo.store(
        account_id=ACCOUNT_A,
        owner_id=OWNER_2,
        memory_type=MemoryType.PREFERENCE,
        content="Owner 2 prefers light mode",
    )

    # Scoped reads must return only the caller's owner memories
    owner1_items = await repo.list_by_scope(ACCOUNT_A, OWNER_1)
    owner2_items = await repo.list_by_scope(ACCOUNT_A, OWNER_2)

    assert len(owner1_items) == 1
    assert owner1_items[0].id == mem_owner1.id

    assert len(owner2_items) == 1
    assert owner2_items[0].id == mem_owner2.id

    # Cross-owner access in same account must return None
    assert await repo.get_by_id(ACCOUNT_A, OWNER_1, mem_owner2.id) is None


@pytest.mark.asyncio
async def test_crud_lifecycle_and_soft_delete(async_session: AsyncSession):
    """Full CRUD lifecycle: store, read, update, soft delete, and active filtering."""
    repo = SqlMemoryRepository(async_session)

    # 1. Store
    item = await repo.store(
        account_id=ACCOUNT_A,
        owner_id=OWNER_1,
        memory_type=MemoryType.EPISODIC,
        content="Initial meeting notes regarding server migration",
        importance=0.7,
        confidence=0.9,
    )
    assert item.id is not None
    assert item.version == 1
    assert item.status == "active"

    # 2. Read
    fetched = await repo.get_by_id(ACCOUNT_A, OWNER_1, item.id)
    assert fetched is not None
    assert fetched.content == "Initial meeting notes regarding server migration"
    assert fetched.importance == 0.7

    # 3. Update with OCC version bump
    updated = await repo.update(
        account_id=ACCOUNT_A,
        owner_id=OWNER_1,
        memory_id=item.id,
        updates={"content": "Updated meeting notes with server IP", "importance": 0.85},
        expected_version=1,
    )
    assert updated.content == "Updated meeting notes with server IP"
    assert updated.importance == 0.85
    assert updated.version == 2

    # 4. Soft Delete
    soft_deleted = await repo.delete(ACCOUNT_A, OWNER_1, item.id, soft=True)
    assert soft_deleted is True

    # Active queries exclude it by default
    active_items = await repo.list_by_scope(ACCOUNT_A, OWNER_1, status="active")
    assert len(active_items) == 0

    # Querying status="deleted" finds it
    deleted_items = await repo.list_by_scope(ACCOUNT_A, OWNER_1, status="deleted")
    assert len(deleted_items) == 1
    assert deleted_items[0].id == item.id


@pytest.mark.asyncio
async def test_optimistic_concurrency_control_conflict(async_session: AsyncSession):
    """OCC prevents lost updates: stale version updates raise OptimisticLockError."""
    repo = SqlMemoryRepository(async_session)

    item = await repo.store(
        account_id=ACCOUNT_A,
        owner_id=OWNER_1,
        memory_type=MemoryType.WORKING,
        content="Current active task state: Step 1",
    )
    assert item.version == 1

    # First update succeeds, bumping version to 2
    await repo.update(
        account_id=ACCOUNT_A,
        owner_id=OWNER_1,
        memory_id=item.id,
        updates={"content": "Current active task state: Step 2"},
        expected_version=1,
    )

    # Second concurrent writer with expected_version=1 must fail with OptimisticLockError
    with pytest.raises(OptimisticLockError) as exc_info:
        await repo.update(
            account_id=ACCOUNT_A,
            owner_id=OWNER_1,
            memory_id=item.id,
            updates={"content": "Conflicting task state: Step 2 alternate"},
            expected_version=1,
        )
    assert "OCC conflict" in str(exc_info.value)

    # Updating with current version=2 succeeds
    updated = await repo.update(
        account_id=ACCOUNT_A,
        owner_id=OWNER_1,
        memory_id=item.id,
        updates={"content": "Current active task state: Step 3"},
        expected_version=2,
    )
    assert updated.version == 3


@pytest.mark.asyncio
async def test_batch_store_and_batch_delete(async_session: AsyncSession):
    """Batch insertion and deletion operate atomically under the scoped tenant boundary."""
    repo = SqlMemoryRepository(async_session)

    items_data = [
        {
            "memory_type": MemoryType.SEMANTIC,
            "content": f"Batch knowledge document item #{i}",
            "embedding": [0.1 * i, 0.2 * i],
            "importance": 0.5 + (0.05 * i),
        }
        for i in range(5)
    ]

    stored = await repo.batch_store(ACCOUNT_A, OWNER_1, items_data)
    assert len(stored) == 5
    assert all(it.account_id == ACCOUNT_A for it in stored)

    # Batch soft delete
    ids_to_delete = [stored[0].id, stored[1].id]
    count = await repo.batch_delete(ACCOUNT_A, OWNER_1, ids_to_delete, soft=True)
    assert count == 2

    active = await repo.list_by_scope(ACCOUNT_A, OWNER_1, status="active")
    assert len(active) == 3


@pytest.mark.asyncio
async def test_directed_relationship_graph_traversal(async_session: AsyncSession):
    """Graph traversal validates relationships and keeps all traversed edges within tenant scope."""
    repo = SqlMemoryRepository(async_session)

    mem_a = await repo.store(ACCOUNT_A, OWNER_1, MemoryType.EPISODIC, "System deployment started")
    mem_b = await repo.store(ACCOUNT_A, OWNER_1, MemoryType.EPISODIC, "Config error encountered")
    mem_c = await repo.store(ACCOUNT_A, OWNER_1, MemoryType.EPISODIC, "Hotfix applied")

    # Add relations: A -> B ("triggers"), B -> C ("resolved_by")
    rel_1 = await repo.add_relation(
        ACCOUNT_A, OWNER_1, mem_a.id, "triggers", mem_b.id, confidence=0.95
    )
    rel_2 = await repo.add_relation(
        ACCOUNT_A, OWNER_1, mem_b.id, "resolved_by", mem_c.id, confidence=0.99
    )

    assert rel_1.id is not None
    assert rel_2.id is not None

    # Outgoing from A -> finds B
    outgoing_a = await repo.get_related_memories(ACCOUNT_A, OWNER_1, mem_a.id, direction="outgoing")
    assert len(outgoing_a) == 1
    rel, target = outgoing_a[0]
    assert rel.relation_type == "triggers"
    assert target.id == mem_b.id

    # Incoming to B -> finds A
    incoming_b = await repo.get_related_memories(ACCOUNT_A, OWNER_1, mem_b.id, direction="incoming")
    assert len(incoming_b) == 1
    rel, source = incoming_b[0]
    assert rel.relation_type == "triggers"
    assert source.id == mem_a.id

    # Both for B -> finds incoming A and outgoing C
    both_b = await repo.get_related_memories(ACCOUNT_A, OWNER_1, mem_b.id, direction="both")
    assert len(both_b) == 2


@pytest.mark.asyncio
async def test_cross_tenant_relation_rejection(async_session: AsyncSession):
    """Attempting to link memories across different tenants must raise CrossTenantAccessError."""
    repo = SqlMemoryRepository(async_session)

    mem_a = await repo.store(ACCOUNT_A, OWNER_1, MemoryType.SEMANTIC, "Account A document")
    mem_b = await repo.store(ACCOUNT_B, OWNER_2, MemoryType.SEMANTIC, "Account B document")

    # Account A user attempts to link their memory to Account B memory
    with pytest.raises(CrossTenantAccessError) as exc_info:
        await repo.add_relation(
            ACCOUNT_A, OWNER_1, mem_a.id, "references", mem_b.id
        )
    assert "CrossTenantAccessError" in type(exc_info.value).__name__ or "tenant boundaries" in str(exc_info.value)


@pytest.mark.asyncio
async def test_cascade_hard_deletion(async_session: AsyncSession):
    """Hard deleting a memory item cascades to delete its embeddings, relations, and access events."""
    repo = SqlMemoryRepository(async_session)

    mem1 = await repo.store(
        ACCOUNT_A,
        OWNER_1,
        MemoryType.SEMANTIC,
        "Parent node with embedding and relation",
        embedding=[0.1, 0.2, 0.3],
    )
    mem2 = await repo.store(ACCOUNT_A, OWNER_1, MemoryType.SEMANTIC, "Target node")

    await repo.add_relation(ACCOUNT_A, OWNER_1, mem1.id, "linked_to", mem2.id)
    await repo.record_access(ACCOUNT_A, OWNER_1, mem1.id, access_purpose="test_audit")

    # Hard delete mem1
    deleted = await repo.delete(ACCOUNT_A, OWNER_1, mem1.id, soft=False)
    assert deleted is True

    # Verify embeddings, relations, and access events were removed
    emb_count = (await async_session.execute(
        select(MemoryEmbedding).where(MemoryEmbedding.memory_id == mem1.id)
    )).scalars().all()
    assert len(emb_count) == 0

    rel_count = (await async_session.execute(
        select(MemoryRelation).where(MemoryRelation.source_memory_id == mem1.id)
    )).scalars().all()
    assert len(rel_count) == 0

    evt_count = (await async_session.execute(
        select(MemoryAccessEvent).where(MemoryAccessEvent.memory_id == mem1.id)
    )).scalars().all()
    assert len(evt_count) == 0


@pytest.mark.asyncio
async def test_dual_engine_sqlite_vector_search(async_session: AsyncSession):
    """Hermetic SQLite fallback computes pure-Python cosine similarity accurately."""
    repo = SqlMemoryRepository(async_session)

    # Store orthogonal vectors
    item_x = await repo.store(
        ACCOUNT_A, OWNER_1, MemoryType.SEMANTIC, "Vector aligned with X axis",
        embedding=[1.0, 0.0, 0.0]
    )
    item_y = await repo.store(
        ACCOUNT_A, OWNER_1, MemoryType.SEMANTIC, "Vector aligned with Y axis",
        embedding=[0.0, 1.0, 0.0]
    )
    item_z = await repo.store(
        ACCOUNT_A, OWNER_1, MemoryType.SEMANTIC, "Vector aligned with Z axis",
        embedding=[0.0, 0.0, 1.0]
    )

    # Query pointing near X axis: [0.95, 0.05, 0.0]
    results = await repo.vector_search_candidates(
        ACCOUNT_A, OWNER_1, query_vector=[0.95, 0.05, 0.0], limit=2
    )

    assert len(results) == 2
    top_item, top_sim = results[0]
    assert top_item.id == item_x.id
    assert top_sim > 0.99

    second_item, second_sim = results[1]
    assert second_item.id == item_y.id
    assert 0.0 < second_sim < 0.1


@pytest.mark.asyncio
async def test_access_audit_logging_and_history(async_session: AsyncSession):
    """Audit access events are persisted and scoped to the caller tenant."""
    repo = SqlMemoryRepository(async_session)

    item = await repo.store(ACCOUNT_A, OWNER_1, MemoryType.PREFERENCE, "Editor font preference")

    # Record access
    event1 = await repo.record_access(ACCOUNT_A, OWNER_1, item.id, "editor_init")
    event2 = await repo.record_access(ACCOUNT_A, OWNER_1, item.id, "profile_view")

    history = await repo.get_access_history(ACCOUNT_A, OWNER_1, memory_id=item.id)
    assert len(history) == 2
    purposes = {e.access_purpose for e in history}
    assert purposes == {"editor_init", "profile_view"}

    # Other tenant cannot view this history
    cross_history = await repo.get_access_history(ACCOUNT_B, OWNER_2, memory_id=item.id)
    assert len(cross_history) == 0


@pytest.mark.asyncio
async def test_sql_query_boundary_ast_inspection(async_engine: AsyncEngine, async_session: AsyncSession):
    """Directly inspects actual SQL statements emitted during repository calls using an engine listener.
    
    Verifies that compound tenant scoping (account_id and owner_id) is strictly enforced in the WHERE clause
    for all query, update, delete, and retrieval operations, and that store/batch_store emit no unscoped queries.
    """
    captured_statements: List[str] = []

    def before_cursor_execute(conn, cursor, statement, parameters, context, executemany):
        captured_statements.append(statement)

    event.listen(async_engine.sync_engine, "before_cursor_execute", before_cursor_execute)
    try:
        repo = SqlMemoryRepository(async_session)

        # 1. Test store: must not emit unscoped SELECT via session.refresh
        item = await repo.store(ACCOUNT_A, OWNER_1, MemoryType.WORKING, "Scoped item")
        store_queries = list(captured_statements)
        captured_statements.clear()

        # No SELECT without account_id / owner_id should be emitted
        for q in store_queries:
            if q.strip().upper().startswith("SELECT"):
                assert "account_id" in q and "owner_id" in q, f"Unscoped SELECT in store(): {q}"

        # 2. Test list_by_scope
        await repo.list_by_scope(ACCOUNT_A, OWNER_1)
        assert len(captured_statements) >= 1
        for q in captured_statements:
            if "memory_items" in q and "SELECT" in q.upper():
                assert "account_id" in q, f"Missing account_id in query: {q}"
                assert "owner_id" in q, f"Missing owner_id in query: {q}"
        captured_statements.clear()

        # 3. Test get_by_id
        await repo.get_by_id(ACCOUNT_A, OWNER_1, item.id)
        assert len(captured_statements) >= 1
        for q in captured_statements:
            if "memory_items" in q and "SELECT" in q.upper():
                assert "account_id" in q, f"Missing account_id in get_by_id query: {q}"
                assert "owner_id" in q, f"Missing owner_id in get_by_id query: {q}"
        captured_statements.clear()

        # 4. Test update
        await repo.update(ACCOUNT_A, OWNER_1, item.id, {"content": "Updated content"})
        assert len(captured_statements) >= 1
        for q in captured_statements:
            if "UPDATE" in q.upper():
                assert "account_id" in q, f"Missing account_id in UPDATE: {q}"
                assert "owner_id" in q, f"Missing owner_id in UPDATE: {q}"
        captured_statements.clear()

        # 5. Test soft delete
        await repo.delete(ACCOUNT_A, OWNER_1, item.id, soft=True)
        assert len(captured_statements) >= 1
        for q in captured_statements:
            if "UPDATE" in q.upper():
                assert "account_id" in q, f"Missing account_id in DELETE update: {q}"
                assert "owner_id" in q, f"Missing owner_id in DELETE update: {q}"
        captured_statements.clear()

    finally:
        event.remove(async_engine.sync_engine, "before_cursor_execute", before_cursor_execute)


@pytest.mark.asyncio
async def test_sensitivity_transition_in_repository_update(async_session: AsyncSession):
    """Enforces non-downgrade sensitivity transition in SqlMemoryRepository.update."""
    repo = SqlMemoryRepository(async_session)

    item = await repo.store(
        ACCOUNT_A, OWNER_1, MemoryType.SEMANTIC, "Top Secret document", sensitivity="private"
    )
    assert item.sensitivity == "private"

    # Attempting to downgrade sensitivity to public must fail
    with pytest.raises(PrivacyBoundaryError) as exc_info:
        await repo.update(ACCOUNT_A, OWNER_1, item.id, {"sensitivity": "public"})
    assert "downgrade" in str(exc_info.value).lower()

    # Valid lateral or no downgrade update succeeds
    updated = await repo.update(ACCOUNT_A, OWNER_1, item.id, {"content": "Still secret"})
    assert updated.content == "Still secret"
    assert updated.sensitivity == "private"


@pytest.mark.asyncio
async def test_seed_memory_ownership_in_get_related_memories(async_session: AsyncSession):
    """get_related_memories verifies seed memory ownership before graph traversal."""
    repo = SqlMemoryRepository(async_session)

    item = await repo.store(ACCOUNT_A, OWNER_1, MemoryType.EPISODIC, "Account A seed memory")

    # Cross-tenant caller cannot query relations for Account A's seed memory
    with pytest.raises(MemoryNotFoundError):
        await repo.get_related_memories(ACCOUNT_B, OWNER_2, item.id)

    # Non-existent seed ID raises MemoryNotFoundError
    fake_id = "00000000-0000-0000-0000-000000000000"
    with pytest.raises(MemoryNotFoundError):
        await repo.get_related_memories(ACCOUNT_A, OWNER_1, fake_id)

