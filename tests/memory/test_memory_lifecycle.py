"""Tests for MemoryLifecycleManager: OCC versioning, soft deletion, expiration, and purge."""

from __future__ import annotations

from datetime import datetime, timedelta
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from sunday.memory.lifecycle import (
    MemoryLifecycleManager,
    MemoryNotFoundError,
    OptimisticConcurrencyError,
)
from sunday.memory.models import MemoryItem, MemoryStatus, MemoryType
from sunday.memory.repository import SqlMemoryRepository
from tests.memory.conftest import ACCOUNT_A, OWNER_1


def test_occ_version_increment_sync(sync_session: Session):
    """Optimistic concurrency control increments version and updates timestamp (sync)."""
    manager = MemoryLifecycleManager()

    item = MemoryItem(
        account_id=ACCOUNT_A,
        owner_id=OWNER_1,
        memory_type=MemoryType.WORKING.value,
        content="Step 1 of execution",
        version=1,
        status=MemoryStatus.ACTIVE.value,
    )
    sync_session.add(item)
    sync_session.flush()

    assert item.version == 1

    # First OCC update
    updated = manager.update_with_occ(
        sync_session,
        ACCOUNT_A,
        OWNER_1,
        item.id,
        expected_version=1,
        content="Step 2 of execution",
        importance=0.8,
    )
    assert updated.version == 2
    assert updated.content == "Step 2 of execution"
    assert updated.importance == 0.8

    # Second OCC update
    updated2 = manager.update_with_occ(
        sync_session,
        ACCOUNT_A,
        OWNER_1,
        item.id,
        expected_version=2,
        content="Step 3 of execution",
    )
    assert updated2.version == 3
    assert updated2.content == "Step 3 of execution"


def test_occ_conflict_detection_sync(sync_session: Session):
    """Attempting an update with stale version raises OptimisticConcurrencyError."""
    manager = MemoryLifecycleManager()

    item = MemoryItem(
        account_id=ACCOUNT_A,
        owner_id=OWNER_1,
        memory_type=MemoryType.WORKING.value,
        content="Baseline content",
        version=1,
        status=MemoryStatus.ACTIVE.value,
    )
    sync_session.add(item)
    sync_session.flush()

    # Worker A updates version to 2
    manager.update_with_occ(
        sync_session,
        ACCOUNT_A,
        OWNER_1,
        item.id,
        expected_version=1,
        content="Worker A content",
    )
    assert item.version == 2

    # Worker B attempts update with stale expected_version=1
    with pytest.raises(OptimisticConcurrencyError) as exc_info:
        manager.update_with_occ(
            sync_session,
            ACCOUNT_A,
            OWNER_1,
            item.id,
            expected_version=1,
            content="Worker B content (stale)",
        )
    assert exc_info.value.expected_version == 1
    assert exc_info.value.actual_version == 2


def test_soft_delete_and_restoration_sync(sync_session: Session):
    """Soft deletion sets status='deleted', restoration returns to status='active'."""
    manager = MemoryLifecycleManager()

    item = MemoryItem(
        account_id=ACCOUNT_A,
        owner_id=OWNER_1,
        memory_type=MemoryType.EPISODIC.value,
        content="Temporary task observation",
        version=1,
        status=MemoryStatus.ACTIVE.value,
    )
    sync_session.add(item)
    sync_session.flush()

    # Soft delete
    deleted = manager.soft_delete(
        sync_session, ACCOUNT_A, OWNER_1, item.id, expected_version=1
    )
    assert deleted.status == MemoryStatus.DELETED.value
    assert deleted.version == 2

    # Restore
    restored = manager.restore(sync_session, ACCOUNT_A, OWNER_1, item.id)
    assert restored.status == MemoryStatus.ACTIVE.value
    assert restored.version == 3


def test_expire_stale_memories_sweep_sync(sync_session: Session):
    """Sweeping expired items marks only active items with expires_at <= as_of as deleted."""
    manager = MemoryLifecycleManager()
    now = datetime.utcnow()

    # 1. Expired item (expired 1 hour ago)
    item_expired = MemoryItem(
        account_id=ACCOUNT_A,
        owner_id=OWNER_1,
        memory_type=MemoryType.WORKING.value,
        content="Expired ephemeral scratchpad",
        expires_at=now - timedelta(hours=1),
        status=MemoryStatus.ACTIVE.value,
        version=1,
    )
    # 2. Future item (expires in 2 days)
    item_future = MemoryItem(
        account_id=ACCOUNT_A,
        owner_id=OWNER_1,
        memory_type=MemoryType.WORKING.value,
        content="Active working context",
        expires_at=now + timedelta(days=2),
        status=MemoryStatus.ACTIVE.value,
        version=1,
    )
    # 3. Permanent item (no expires_at)
    item_permanent = MemoryItem(
        account_id=ACCOUNT_A,
        owner_id=OWNER_1,
        memory_type=MemoryType.SEMANTIC.value,
        content="Permanent core knowledge",
        expires_at=None,
        status=MemoryStatus.ACTIVE.value,
        version=1,
    )

    sync_session.add_all([item_expired, item_future, item_permanent])
    sync_session.flush()

    swept_count = manager.expire_stale_memories(sync_session, ACCOUNT_A, OWNER_1, as_of=now)
    assert swept_count == 1

    sync_session.refresh(item_expired)
    sync_session.refresh(item_future)
    sync_session.refresh(item_permanent)

    assert item_expired.status == MemoryStatus.DELETED.value
    assert item_future.status == MemoryStatus.ACTIVE.value
    assert item_permanent.status == MemoryStatus.ACTIVE.value


def test_purge_deleted_and_expired_retention_sync(sync_session: Session):
    """Purge removes items soft-deleted older than retention threshold."""
    manager = MemoryLifecycleManager()
    now = datetime.utcnow()

    # Old deleted item (35 days old)
    old_deleted = MemoryItem(
        account_id=ACCOUNT_A,
        owner_id=OWNER_1,
        memory_type=MemoryType.EPISODIC.value,
        content="Old deleted log entry",
        status=MemoryStatus.DELETED.value,
        version=2,
    )
    # Recently deleted item (2 days old)
    recent_deleted = MemoryItem(
        account_id=ACCOUNT_A,
        owner_id=OWNER_1,
        memory_type=MemoryType.EPISODIC.value,
        content="Recently deleted item",
        status=MemoryStatus.DELETED.value,
        version=2,
    )

    sync_session.add_all([old_deleted, recent_deleted])
    sync_session.flush()

    # Backdate old_deleted updated_at to 35 days ago
    old_deleted.updated_at = now - timedelta(days=35)
    recent_deleted.updated_at = now - timedelta(days=2)
    sync_session.flush()

    purged = manager.purge_deleted_and_expired(
        sync_session, ACCOUNT_A, OWNER_1, retention_days=30
    )
    assert purged == 1

    remaining_old = sync_session.execute(
        select(MemoryItem).where(MemoryItem.id == old_deleted.id)
    ).scalars().first()
    assert remaining_old is None

    remaining_recent = sync_session.execute(
        select(MemoryItem).where(MemoryItem.id == recent_deleted.id)
    ).scalars().first()
    assert remaining_recent is not None


@pytest.mark.asyncio
async def test_async_lifecycle_methods(async_session: AsyncSession):
    """Async lifecycle methods operate identically under AsyncSession."""
    manager = MemoryLifecycleManager()
    repo = SqlMemoryRepository(async_session)

    item = await repo.store(
        ACCOUNT_A, OWNER_1, MemoryType.SEMANTIC, "Initial async content",
    )
    assert item.version == 1

    # Async update with OCC
    updated = await manager.aupdate_with_occ(
        async_session, ACCOUNT_A, OWNER_1, item.id, expected_version=1,
        content="Updated async content",
    )
    assert updated.version == 2
    assert updated.content == "Updated async content"

    # Async soft delete
    deleted = await manager.asoft_delete(
        async_session, ACCOUNT_A, OWNER_1, item.id, expected_version=2
    )
    assert deleted.status == MemoryStatus.DELETED.value
    assert deleted.version == 3

    # Async restore
    restored = await manager.arestore(async_session, ACCOUNT_A, OWNER_1, item.id)
    assert restored.status == MemoryStatus.ACTIVE.value
    assert restored.version == 4

    # Async hard delete
    hard_deleted = await manager.ahard_delete(async_session, ACCOUNT_A, OWNER_1, item.id)
    assert hard_deleted is True

    # Confirm item no longer exists
    assert await repo.get_by_id(ACCOUNT_A, OWNER_1, item.id) is None


@pytest.mark.asyncio
async def test_occ_concurrency_race_condition(async_engine):
    """Simultaneous concurrent updates with same expected_version must result in 1 success and N-1 OptimisticConcurrencyErrors."""
    import asyncio
    from sqlalchemy.ext.asyncio import async_sessionmaker

    session_factory = async_sessionmaker(async_engine, class_=AsyncSession, expire_on_commit=False)
    manager = MemoryLifecycleManager()

    # Store initial item
    async with session_factory() as init_session:
        repo = SqlMemoryRepository(init_session)
        item = await repo.store(
            ACCOUNT_A, OWNER_1, MemoryType.WORKING, "Initial concurrent item"
        )
        await init_session.commit()
        item_id = item.id

    success_count = 0
    conflict_count = 0

    async def worker_update(idx: int):
        nonlocal success_count, conflict_count
        async with session_factory() as worker_session:
            try:
                await manager.aupdate_with_occ(
                    worker_session,
                    ACCOUNT_A,
                    OWNER_1,
                    item_id,
                    expected_version=1,
                    content=f"Worker {idx} content",
                )
                await worker_session.commit()
                success_count += 1
            except OptimisticConcurrencyError:
                conflict_count += 1

    tasks = [worker_update(i) for i in range(10)]
    await asyncio.gather(*tasks)

    assert success_count == 1, f"Expected exactly 1 success, got {success_count}"
    assert conflict_count == 9, f"Expected 9 conflicts, got {conflict_count}"

    # Verify final item version in DB is 2
    async with session_factory() as check_session:
        repo = SqlMemoryRepository(check_session)
        final_item = await repo.get_by_id(ACCOUNT_A, OWNER_1, item_id)
        assert final_item is not None
        assert final_item.version == 2
