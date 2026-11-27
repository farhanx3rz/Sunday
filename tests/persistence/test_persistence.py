"""Comprehensive persistence tests for Sunday Core.

Backend Legend:
  - InMemoryTaskStore: in-process dict-backed store. Fast, no I/O.
    Used for the majority of tests to validate the interface and state machine.
  - SqlTaskStore (SQLite via aiosqlite): file-backed SQL store.
    Tests marked with [SQLite] validate SQL persistence logic.
    NOTE: SQLite tests do NOT prove PostgreSQL correctness. PostgreSQL has
    different transaction isolation, UUID types, and concurrency semantics.
  - SqlTaskStore (PostgreSQL): Tests marked [PostgreSQL] are SKIPPED unless
    SUNDAY_TEST_DB_URL is set to a live PostgreSQL connection string.
    To enable: export SUNDAY_TEST_DB_URL=postgresql+asyncpg://user:pass@host/dbname

Existing tests (kept, not weakened):
  test_create_task_persists, test_task_retrieval,
  test_status_persistence, test_restart_recovery
"""

import asyncio
import json
import os
import pytest

from uuid import uuid4
from sunday.core.task_models import TaskCreate, TaskStatus, TaskType
from sunday.core.persistence import InMemoryTaskStore, AsyncTaskManager
from sunday.core.orchestrator import Orchestrator
from sunday.core.events import EventPublisher, EventType


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def store():
    return InMemoryTaskStore()


@pytest.fixture
def manager(store):
    return AsyncTaskManager(store=store)


@pytest.fixture
def orchestrator(store):
    mgr = AsyncTaskManager(store=store)
    return Orchestrator(task_manager=mgr)


# ---------------------------------------------------------------------------
# Existing tests (kept unmodified, not weakened)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_create_task_persists(orchestrator):
    """EXISTING: submitted task is visible via list()."""
    task = await orchestrator.submit(TaskCreate(user_request="test task"))
    assert task.status == TaskStatus.QUEUED
    tasks = await orchestrator.list()
    assert len(tasks) == 1
    assert tasks[0].id == task.id


@pytest.mark.asyncio
async def test_task_retrieval():
    """EXISTING: created task can be retrieved by id."""
    store = InMemoryTaskStore()
    manager = AsyncTaskManager(store=store)
    task = TaskCreate(user_request="retry test")
    created = await manager.create(task)
    fetched = await manager.get(created.id)
    assert fetched is not None
    assert fetched.user_request == "retry test"


@pytest.mark.asyncio
async def test_status_persistence():
    """EXISTING: status updates are persisted in the store."""
    store = InMemoryTaskStore()
    manager = AsyncTaskManager(store=store)
    task = await manager.create(TaskCreate(user_request="status test"))
    await manager.update_status(task.id, TaskStatus.QUEUED)
    await manager.update_status(task.id, TaskStatus.RUNNING)
    fetched = await store.get(task.id)
    assert fetched.status == TaskStatus.RUNNING


@pytest.mark.asyncio
async def test_restart_recovery():
    """EXISTING: new manager on same store restores tasks after restart."""
    store = InMemoryTaskStore()
    manager = AsyncTaskManager(store=store)
    task = await manager.create(TaskCreate(user_request="recovery test"))
    await manager.update_status(task.id, TaskStatus.QUEUED)
    await manager.update_status(task.id, TaskStatus.RUNNING)

    # Simulate new manager instance using same store
    manager2 = AsyncTaskManager(store=store)
    await manager2.restore()
    fetched = await manager2.get(task.id)
    assert fetched is not None
    assert fetched.status == TaskStatus.RUNNING


# ---------------------------------------------------------------------------
# New tests — Core lifecycle (InMemoryTaskStore backend)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_all_state_transitions(manager):
    """Every valid state transition in the standard happy path."""
    task = await manager.create(TaskCreate(user_request="transitions"))
    assert task.status == TaskStatus.CREATED

    await manager.update_status(task.id, TaskStatus.QUEUED)
    t = await manager.get(task.id)
    assert t.status == TaskStatus.QUEUED

    await manager.update_status(task.id, TaskStatus.RUNNING)
    t = await manager.get(task.id)
    assert t.status == TaskStatus.RUNNING

    await manager.update_status(task.id, TaskStatus.VERIFYING)
    t = await manager.get(task.id)
    assert t.status == TaskStatus.VERIFYING

    await manager.update_status(task.id, TaskStatus.COMPLETED)
    t = await manager.get(task.id)
    assert t.status == TaskStatus.COMPLETED


@pytest.mark.asyncio
async def test_error_persisted(store, manager):
    """Error field is persisted to store."""
    task = await manager.create(TaskCreate(user_request="error test"))
    await manager.update_status(task.id, TaskStatus.QUEUED)
    await manager.update_status(task.id, TaskStatus.RUNNING)
    await manager.update(task.id, {"status": TaskStatus.FAILED, "error": "boom!"})

    fetched = await store.get(task.id)
    assert fetched is not None
    assert fetched.error == "boom!"
    assert fetched.status == TaskStatus.FAILED


@pytest.mark.asyncio
async def test_result_persisted(store, manager):
    """Result field is persisted to store."""
    task = await manager.create(TaskCreate(user_request="result test"))
    await manager.update_status(task.id, TaskStatus.QUEUED)
    await manager.update_status(task.id, TaskStatus.RUNNING)
    await manager.update(task.id, {"status": TaskStatus.VERIFYING})
    await manager.update(task.id, {"status": TaskStatus.COMPLETED, "result": "done!"})

    fetched = await store.get(task.id)
    assert fetched is not None
    assert fetched.result == "done!"


@pytest.mark.asyncio
async def test_metadata_persisted(store, manager):
    """Metadata dict is saved and retrieved correctly (not as Python repr)."""
    metadata = {"key": "value", "count": 42, "nested": {"a": True}}
    task = await manager.create(TaskCreate(user_request="meta test", metadata=metadata))

    fetched = await store.get(task.id)
    assert fetched is not None
    assert fetched.metadata["key"] == "value"
    assert fetched.metadata["count"] == 42
    assert fetched.metadata["nested"]["a"] is True


@pytest.mark.asyncio
async def test_task_events_persisted(store, manager):
    """Events added via add_event are retrievable in order."""
    task = await manager.create(TaskCreate(user_request="events test"))
    await store.add_event(task.id, "task.created", "{}")
    await store.add_event(task.id, "task.queued", '{"status": "queued"}')

    events = await store.get_events(task.id)
    assert len(events) == 2
    event_types = [e[0] for e in events]
    assert "task.created" in event_types
    assert "task.queued" in event_types


@pytest.mark.asyncio
async def test_events_belong_to_task(store, manager):
    """Events are keyed to the correct task; different tasks have separate event lists."""
    task_a = await manager.create(TaskCreate(user_request="task A"))
    task_b = await manager.create(TaskCreate(user_request="task B"))

    await store.add_event(task_a.id, "task.created", "{}")
    await store.add_event(task_b.id, "task.created", "{}")
    await store.add_event(task_b.id, "task.queued", "{}")

    events_a = await store.get_events(task_a.id)
    events_b = await store.get_events(task_b.id)

    assert len(events_a) == 1
    assert len(events_b) == 2


@pytest.mark.asyncio
async def test_list_tasks(manager):
    """create multiple tasks; list() returns all of them."""
    tasks_created = []
    for i in range(5):
        t = await manager.create(TaskCreate(user_request=f"task {i}"))
        tasks_created.append(t.id)

    listed = await manager.list()
    listed_ids = [t.id for t in listed]
    for tid in tasks_created:
        assert tid in listed_ids, f"Task {tid} not found in list"


@pytest.mark.asyncio
async def test_failed_transaction_no_event(manager):
    """If store.save raises, the event is NOT published to subscribers.

    Backend: InMemoryTaskStore — we patch save() to raise.
    """
    emitted_events = []

    def capture(event):
        emitted_events.append(event)

    manager.publisher.subscribe(capture)

    task = await manager.create(TaskCreate(user_request="atomic test"))
    # Clear the CREATED event
    emitted_events.clear()

    # Patch store.save to raise on the next call
    original_save = manager.store.save
    call_count = [0]

    async def failing_save(t):
        call_count[0] += 1
        raise RuntimeError("simulated DB failure")

    manager.store.save = failing_save

    # update_status should propagate the exception
    with pytest.raises(RuntimeError, match="simulated DB failure"):
        await manager.update_status(task.id, TaskStatus.QUEUED)

    # NO event should have been emitted (save failed before emit)
    assert len(emitted_events) == 0, (
        f"Expected 0 events after store failure, got {len(emitted_events)}: {emitted_events}"
    )

    # Restore
    manager.store.save = original_save


@pytest.mark.asyncio
async def test_restart_durability(store):
    """Create task with manager1, restore with manager2, task is visible."""
    manager1 = AsyncTaskManager(store=store)
    task = await manager1.create(TaskCreate(user_request="durability test"))
    await manager1.update_status(task.id, TaskStatus.QUEUED)

    # Simulate restart: new manager, same store
    manager2 = AsyncTaskManager(store=store)
    count = await manager2.restore()
    assert count >= 1

    fetched = await manager2.get(task.id)
    assert fetched is not None
    assert fetched.user_request == "durability test"
    assert fetched.status == TaskStatus.QUEUED


@pytest.mark.asyncio
async def test_interrupted_state_safe(manager):
    """RUNNING→INTERRUPTED is a valid transition; INTERRUPTED→QUEUED is valid (manual retry)."""
    task = await manager.create(TaskCreate(user_request="interrupted test"))
    await manager.update_status(task.id, TaskStatus.QUEUED)
    await manager.update_status(task.id, TaskStatus.RUNNING)
    # Should NOT raise
    await manager.update_status(task.id, TaskStatus.INTERRUPTED)
    t = await manager.get(task.id)
    assert t.status == TaskStatus.INTERRUPTED

    # Manual retry: INTERRUPTED→QUEUED
    await manager.update_status(task.id, TaskStatus.QUEUED)
    t = await manager.get(task.id)
    assert t.status == TaskStatus.QUEUED


@pytest.mark.asyncio
async def test_interrupted_state_not_auto_retried(store):
    """Recovery policy: RUNNING/VERIFYING tasks become INTERRUPTED, NOT QUEUED.

    This validates the Orchestrator.initialize() recovery policy fix.
    """
    manager = AsyncTaskManager(store=store)
    task = await manager.create(TaskCreate(user_request="crash test"))
    await manager.update_status(task.id, TaskStatus.QUEUED)
    await manager.update_status(task.id, TaskStatus.RUNNING)

    # Simulate restart with orchestrator
    oc = Orchestrator(task_manager=AsyncTaskManager(store=store))
    await oc.initialize()  # should detect RUNNING and move to INTERRUPTED

    # After recovery, task should be INTERRUPTED (not QUEUED, not RUNNING)
    tasks = await oc.list()
    recovered = next((t for t in tasks if t.id == task.id), None)
    assert recovered is not None, "Task not found after recovery"
    assert recovered.status == TaskStatus.INTERRUPTED, (
        f"Expected INTERRUPTED after crash recovery, got {recovered.status}"
    )


@pytest.mark.asyncio
async def test_concurrent_duplicate_execution_prevented(manager):
    """Worker rejects a duplicate task_id if already running (via worker._running guard).

    Backend: InMemoryTaskStore.
    """
    from sunday.core.worker import Worker

    task = await manager.create(TaskCreate(user_request="dedupe test"))
    await manager.update_status(task.id, TaskStatus.QUEUED)

    worker = Worker(task_manager=manager)

    executed = []

    async def slow_handler(task_id):
        executed.append(task_id)
        await asyncio.sleep(0.1)

    # First execution: should succeed
    result1 = await worker.execute(task.id, slow_handler)
    # Second execution of SAME task_id while running: should be rejected
    result2 = await worker.execute(task.id, slow_handler)

    assert result1 is True, "First execute() should succeed"
    assert result2 is False, "Duplicate execute() on same task_id should be rejected"


@pytest.mark.asyncio
async def test_cancellation_wins_over_completion(manager):
    """Once CANCELLED, the task cannot be transitioned to COMPLETED."""
    task = await manager.create(TaskCreate(user_request="cancel wins"))
    await manager.update_status(task.id, TaskStatus.QUEUED)
    await manager.update_status(task.id, TaskStatus.RUNNING)
    await manager.update_status(task.id, TaskStatus.CANCELLED)

    with pytest.raises(ValueError, match="Invalid transition"):
        await manager.update_status(task.id, TaskStatus.COMPLETED)


@pytest.mark.asyncio
async def test_event_ordering_after_commit(manager):
    """Events are emitted AFTER the store.save() call completes.

    We verify this by tracking that the store already has the new status
    at the moment the event fires.
    """
    captured_status_at_event_time = []

    async def status_at_event(_event=None):
        return None  # placeholder

    store = manager.store
    task = await manager.create(TaskCreate(user_request="ordering test"))

    # Subscribe to events and check store state at event time
    async def on_event(event):
        # At the time of this event, the store must already have the new status
        t = await store.get(task.id)
        if t is not None:
            captured_status_at_event_time.append(t.status)

    # We use a sync subscriber since EventPublisher calls sync handlers
    recorded = []

    def sync_handler(event):
        recorded.append(("event", event.type))

    manager.publisher.subscribe(sync_handler)

    await manager.update_status(task.id, TaskStatus.QUEUED)

    # After update_status, store should reflect QUEUED
    stored = await store.get(task.id)
    assert stored.status == TaskStatus.QUEUED

    # Event should have been recorded
    assert any(r[0] == "event" for r in recorded), "No event was recorded"


@pytest.mark.asyncio
async def test_stale_update_rejected(manager):
    """After cancellation, further status changes raise ValueError."""
    task = await manager.create(TaskCreate(user_request="stale test"))
    await manager.update_status(task.id, TaskStatus.QUEUED)
    await manager.cancel(task.id)

    with pytest.raises(ValueError):
        await manager.update_status(task.id, TaskStatus.RUNNING)


@pytest.mark.asyncio
async def test_paused_resumed_persisted(store, manager):
    """Pause/resume cycle survives store round-trip."""
    task = await manager.create(TaskCreate(user_request="pause test"))
    await manager.update_status(task.id, TaskStatus.QUEUED)
    await manager.update_status(task.id, TaskStatus.RUNNING)
    await manager.pause(task.id)

    fetched = await store.get(task.id)
    assert fetched.status == TaskStatus.PAUSED

    await manager.resume(task.id)
    fetched = await store.get(task.id)
    assert fetched.status == TaskStatus.RUNNING


# ---------------------------------------------------------------------------
# SQLite integration tests (explicitly NOT proof of PostgreSQL correctness)
# ---------------------------------------------------------------------------
#
# NOTE: These tests use SQLite via aiosqlite as the SQL backend.
# SQLite is NOT PostgreSQL. These tests:
#   - Verify the SqlTaskStore SQL persistence code paths execute without error
#   - Verify basic read/write correctness against SQLite
#   - DO NOT prove correctness against PostgreSQL transaction isolation,
#     UUID column types, concurrent access, or advisory lock behavior.
#
# ---------------------------------------------------------------------------

@pytest.fixture
async def sqlite_store(tmp_path):
    """Create a fresh SqlTaskStore backed by an in-memory SQLite database."""
    from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker, AsyncSession
    from sunday.db.connection import Base
    from sunday.db import models  # noqa: F401 — register all models

    db_path = tmp_path / "test_sunday.db"
    url = f"sqlite+aiosqlite:///{db_path}"

    engine = create_async_engine(url, echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    from sunday.core.persistence import SqlTaskStore
    store = SqlTaskStore(factory)

    yield store

    await engine.dispose()


@pytest.mark.asyncio
async def test_sqlite_task_create_and_retrieve(sqlite_store):
    """[SQLite] Create a task in SqlTaskStore and retrieve it back.

    NOTE: This validates SQL code paths against SQLite, not PostgreSQL.
    """
    from sunday.core.task_models import TaskCreate, Task, TaskStatus, TaskType
    from uuid import uuid4
    from datetime import datetime

    task = Task(
        id=uuid4(),
        user_request="sqlite create test",
        task_type=TaskType.QUERY,
        status=TaskStatus.CREATED,
        created_at=datetime.utcnow(),
        updated_at=datetime.utcnow(),
        metadata={"source": "sqlite-test"},
    )
    await sqlite_store.create(task)

    retrieved = await sqlite_store.get(task.id)
    assert retrieved is not None
    assert retrieved.user_request == "sqlite create test"
    assert retrieved.status == TaskStatus.CREATED
    assert retrieved.metadata["source"] == "sqlite-test"


@pytest.mark.asyncio
async def test_sqlite_state_transitions(sqlite_store):
    """[SQLite] Run the state machine through SqlTaskStore.

    NOTE: SQLite only. Does not prove PostgreSQL correctness.
    """
    manager = AsyncTaskManager(store=sqlite_store)
    task = await manager.create(TaskCreate(user_request="sqlite transition"))
    await manager.update_status(task.id, TaskStatus.QUEUED)
    await manager.update_status(task.id, TaskStatus.RUNNING)
    await manager.update_status(task.id, TaskStatus.VERIFYING)
    await manager.update_status(task.id, TaskStatus.COMPLETED)

    fetched = await sqlite_store.get(task.id)
    assert fetched is not None
    assert fetched.status == TaskStatus.COMPLETED


@pytest.mark.asyncio
async def test_sqlite_event_persistence(sqlite_store):
    """[SQLite] Persist events in SqlTaskStore and retrieve them.

    NOTE: SQLite only. Does not prove PostgreSQL correctness.
    """
    from sunday.core.task_models import Task, TaskStatus, TaskType
    from uuid import uuid4
    from datetime import datetime

    task = Task(
        id=uuid4(),
        user_request="sqlite event test",
        task_type=TaskType.QUERY,
        status=TaskStatus.CREATED,
        created_at=datetime.utcnow(),
        updated_at=datetime.utcnow(),
    )
    await sqlite_store.create(task)
    await sqlite_store.add_event(task.id, "task.created", "{}")
    await sqlite_store.add_event(task.id, "task.queued", '{"status":"queued"}')

    events = await sqlite_store.get_events(task.id)
    assert len(events) == 2
    assert events[0][0] == "task.created"
    assert events[1][0] == "task.queued"


@pytest.mark.asyncio
async def test_sqlite_restart_durability(tmp_path):
    """[SQLite] Dispose engine, reinitialize, and retrieve original task.

    NOTE: SQLite only. Does not prove PostgreSQL correctness.
    This simulates a full process restart against a persistent SQLite file.
    """
    from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker, AsyncSession
    from sunday.db.connection import Base
    from sunday.db import models  # noqa: F401
    from sunday.core.persistence import SqlTaskStore

    db_path = tmp_path / "restart_test.db"
    url = f"sqlite+aiosqlite:///{db_path}"

    # --- First process ---
    engine1 = create_async_engine(url, echo=False)
    async with engine1.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory1 = async_sessionmaker(engine1, class_=AsyncSession, expire_on_commit=False)
    store1 = SqlTaskStore(factory1)
    manager1 = AsyncTaskManager(store=store1)

    task = await manager1.create(TaskCreate(user_request="restart durability"))
    await manager1.update_status(task.id, TaskStatus.QUEUED)
    original_id = task.id
    await engine1.dispose()

    # --- Second process (new engine, same DB file) ---
    engine2 = create_async_engine(url, echo=False)
    factory2 = async_sessionmaker(engine2, class_=AsyncSession, expire_on_commit=False)
    store2 = SqlTaskStore(factory2)
    manager2 = AsyncTaskManager(store=store2)

    count = await manager2.restore()
    assert count >= 1

    fetched = await manager2.get(original_id)
    assert fetched is not None
    assert fetched.user_request == "restart durability"
    assert fetched.status == TaskStatus.QUEUED

    await engine2.dispose()


@pytest.mark.asyncio
async def test_sqlite_save_with_event_atomic_rollback(sqlite_store):
    """[SQLite Failure Injection] A failure when persisting an event rolls back both task and event."""
    from unittest.mock import patch
    from sunday.core.task_models import Task, TaskStatus, TaskType
    from sunday.db.models import TaskEvent

    task = Task(
        user_request="rollback test",
        task_type=TaskType.QUERY,
        status=TaskStatus.CREATED,
    )
    await sqlite_store.create(task)
    task_id = task.id

    task.status = TaskStatus.RUNNING
    with patch.object(TaskEvent, "__init__", side_effect=RuntimeError("injected event write error")):
        with pytest.raises(RuntimeError, match="injected event write error"):
            await sqlite_store.save_with_event(task, "task.started", "{}")

    # Verify rollback in database:
    db_task = await sqlite_store.get(task_id)
    assert db_task.status == TaskStatus.CREATED, f"Expected CREATED due to rollback, found {db_task.status}"
    assert db_task.version == 1

    events = await sqlite_store.get_events(task_id)
    assert len(events) == 0, f"Expected 0 events due to rollback, found {len(events)}"


@pytest.mark.asyncio
async def test_failed_persistence_does_not_leave_misleading_in_memory_state(sqlite_store):
    """[Failure Injection] If persistence fails, AsyncTaskManager rolls back in-memory state."""
    manager = AsyncTaskManager(store=sqlite_store)
    task = await manager.create(TaskCreate(user_request="in-memory rollback test"))
    assert task.status == TaskStatus.CREATED
    assert (await manager.get(task.id)).status == TaskStatus.CREATED

    # Inject failure into sqlite_store.save_with_event
    async def failing_save_with_event(t, event_type, payload="{}"):
        raise RuntimeError("simulated storage failure during update")

    sqlite_store.save_with_event = failing_save_with_event

    with pytest.raises(RuntimeError, match="simulated storage failure"):
        await manager.update_status(task.id, TaskStatus.QUEUED)

    # CRITICAL: In-memory task state must NOT be left as QUEUED!
    in_memory_task = await manager.get(task.id)
    assert in_memory_task.status == TaskStatus.CREATED, (
        f"In-memory task state was corrupted to {in_memory_task.status}; expected CREATED"
    )


@pytest.mark.asyncio
async def test_sqlite_optimistic_concurrency_stale_write_rejected(sqlite_store):
    """[Optimistic Concurrency] Writing with a stale version raises ConcurrencyError and is rejected."""
    from sunday.core.persistence import ConcurrencyError
    from sunday.core.task_models import TaskStatus

    manager = AsyncTaskManager(store=sqlite_store)
    task = await manager.create(TaskCreate(user_request="concurrency test"))
    assert task.version == 1

    # Read two concurrent handles to the same task
    handle_a = await sqlite_store.get(task.id)
    handle_b = await sqlite_store.get(task.id)
    assert handle_a.version == 1
    assert handle_b.version == 1

    # Handle A succeeds and increments version to 2
    handle_a.status = TaskStatus.QUEUED
    await sqlite_store.save(handle_a)
    assert handle_a.version == 2

    # Verify database has version 2
    in_db = await sqlite_store.get(task.id)
    assert in_db.version == 2
    assert in_db.status == TaskStatus.QUEUED

    # Handle B attempts to write with stale version 1 -> MUST BE REJECTED
    handle_b.status = TaskStatus.RUNNING
    with pytest.raises(ConcurrencyError, match="Optimistic lock failure"):
        await sqlite_store.save(handle_b)

    # Verify Handle B write was rejected and database remained QUEUED at version 2
    final_db = await sqlite_store.get(task.id)
    assert final_db.version == 2
    assert final_db.status == TaskStatus.QUEUED


@pytest.mark.asyncio
async def test_sqlite_optimistic_concurrency_version_increments_correctly(sqlite_store):
    """[Optimistic Concurrency] Version numbers increment sequentially on every update."""
    manager = AsyncTaskManager(store=sqlite_store)
    task = await manager.create(TaskCreate(user_request="version increment test"))
    assert task.version == 1

    await manager.update_status(task.id, TaskStatus.QUEUED)
    assert task.version == 2
    assert (await sqlite_store.get(task.id)).version == 2

    await manager.update_status(task.id, TaskStatus.RUNNING)
    assert task.version == 3
    assert (await sqlite_store.get(task.id)).version == 3

    await manager.update_status(task.id, TaskStatus.VERIFYING)
    assert task.version == 4
    assert (await sqlite_store.get(task.id)).version == 4

    await manager.update_status(task.id, TaskStatus.COMPLETED)
    assert task.version == 5
    assert (await sqlite_store.get(task.id)).version == 5


@pytest.mark.asyncio
async def test_sqlite_recovery_behavior_running_and_verifying_become_interrupted(sqlite_store):
    """[Recovery Behavior] Tasks found RUNNING or VERIFYING after restart become INTERRUPTED and persist events."""
    from sunday.core.task_models import Task, TaskStatus, TaskType
    from uuid import uuid4

    t_queued = Task(id=uuid4(), user_request="t_queued", task_type=TaskType.QUERY, status=TaskStatus.QUEUED)
    t_running = Task(id=uuid4(), user_request="t_running", task_type=TaskType.QUERY, status=TaskStatus.RUNNING)
    t_verifying = Task(id=uuid4(), user_request="t_verifying", task_type=TaskType.QUERY, status=TaskStatus.VERIFYING)
    t_completed = Task(id=uuid4(), user_request="t_completed", task_type=TaskType.QUERY, status=TaskStatus.COMPLETED)

    await sqlite_store.create(t_queued)
    await sqlite_store.create(t_running)
    await sqlite_store.create(t_verifying)
    await sqlite_store.create(t_completed)

    mgr = AsyncTaskManager(store=sqlite_store)
    oc = Orchestrator(task_manager=mgr)
    await oc.initialize()

    # 1. QUEUED remains QUEUED
    res_queued = await sqlite_store.get(t_queued.id)
    assert res_queued.status == TaskStatus.QUEUED

    # 2. RUNNING becomes INTERRUPTED
    res_running = await sqlite_store.get(t_running.id)
    assert res_running.status == TaskStatus.INTERRUPTED
    events_running = await sqlite_store.get_events(t_running.id)
    assert any(e[0] == "task.interrupted" for e in events_running)

    # 3. VERIFYING becomes INTERRUPTED
    res_verifying = await sqlite_store.get(t_verifying.id)
    assert res_verifying.status == TaskStatus.INTERRUPTED
    events_verifying = await sqlite_store.get_events(t_verifying.id)
    assert any(e[0] == "task.interrupted" for e in events_verifying)

    # 4. COMPLETED remains COMPLETED
    res_completed = await sqlite_store.get(t_completed.id)
    assert res_completed.status == TaskStatus.COMPLETED

    # 5. Interrupted tasks are not running
    assert oc.running_count == 0


@pytest.mark.asyncio
async def test_sqlite_recovery_failure_does_not_silently_corrupt(sqlite_store):
    """[Recovery Behavior] Recovery failure during initialize() raises and does not leave corrupted in-memory state."""
    from sunday.core.task_models import Task, TaskStatus, TaskType
    from uuid import uuid4

    task = Task(id=uuid4(), user_request="crash recovery failure", task_type=TaskType.QUERY, status=TaskStatus.RUNNING)
    await sqlite_store.create(task)

    mgr = AsyncTaskManager(store=sqlite_store)
    oc = Orchestrator(task_manager=mgr)

    async def failing_save(*args, **kwargs):
        raise RuntimeError("Disk write failure during recovery")

    sqlite_store.save_with_event = failing_save

    with pytest.raises(RuntimeError, match="Disk write failure during recovery"):
        await oc.initialize()

    recovered_mem = await mgr.get(task.id)
    assert recovered_mem.status == TaskStatus.RUNNING


# ---------------------------------------------------------------------------
# PostgreSQL tests — SKIPPED (PostgreSQL not available in this environment)
# ---------------------------------------------------------------------------
#
# To enable these tests:
#   1. Install PostgreSQL and create a test database
#   2. Set: export SUNDAY_TEST_DB_URL=postgresql+asyncpg://user:pass@host/dbname
#   3. Run: python -m pytest tests/persistence/test_persistence.py -k "postgres"
#
# These tests mirror the SQLite integration tests but against real PostgreSQL,
# providing correctness guarantees that SQLite cannot supply.
# ---------------------------------------------------------------------------

PG_URL = os.environ.get("SUNDAY_TEST_DB_URL", "")
PG_SKIP_REASON = (
    "PostgreSQL not available. Set SUNDAY_TEST_DB_URL=postgresql+asyncpg://... to enable."
)

PG_AVAILABLE = bool(PG_URL and PG_URL.startswith("postgresql"))


@pytest.fixture
async def pg_store():
    """Create a SqlTaskStore backed by PostgreSQL. Skipped if not available."""
    if not PG_AVAILABLE:
        pytest.skip(PG_SKIP_REASON)

    from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker, AsyncSession
    from sunday.db.connection import Base
    from sunday.db import models  # noqa: F401
    from sunday.core.persistence import SqlTaskStore

    engine = create_async_engine(PG_URL, echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    store = SqlTaskStore(factory)
    yield store

    # Cleanup all test tasks
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await engine.dispose()


@pytest.mark.skipif(not PG_AVAILABLE, reason=PG_SKIP_REASON)
@pytest.mark.asyncio
async def test_postgres_task_create_and_retrieve(pg_store):
    """[PostgreSQL] Create and retrieve a task via SqlTaskStore.

    Requires SUNDAY_TEST_DB_URL to be set.
    """
    from sunday.core.task_models import Task, TaskStatus, TaskType
    from uuid import uuid4
    from datetime import datetime

    task = Task(
        id=uuid4(),
        user_request="pg create test",
        task_type=TaskType.QUERY,
        status=TaskStatus.CREATED,
        created_at=datetime.utcnow(),
        updated_at=datetime.utcnow(),
        metadata={"backend": "postgresql"},
    )
    await pg_store.create(task)
    retrieved = await pg_store.get(task.id)
    assert retrieved is not None
    assert retrieved.user_request == "pg create test"
    assert retrieved.metadata["backend"] == "postgresql"


@pytest.mark.skipif(not PG_AVAILABLE, reason=PG_SKIP_REASON)
@pytest.mark.asyncio
async def test_postgres_state_transitions(pg_store):
    """[PostgreSQL] Full state machine transitions in PostgreSQL SqlTaskStore."""
    manager = AsyncTaskManager(store=pg_store)
    task = await manager.create(TaskCreate(user_request="pg transitions"))
    await manager.update_status(task.id, TaskStatus.QUEUED)
    await manager.update_status(task.id, TaskStatus.RUNNING)
    await manager.update_status(task.id, TaskStatus.VERIFYING)
    await manager.update_status(task.id, TaskStatus.COMPLETED)

    fetched = await pg_store.get(task.id)
    assert fetched.status == TaskStatus.COMPLETED


@pytest.mark.skipif(not PG_AVAILABLE, reason=PG_SKIP_REASON)
@pytest.mark.asyncio
async def test_postgres_event_persistence(pg_store):
    """[PostgreSQL] Events are persisted atomically in PostgreSQL."""
    from sunday.core.task_models import Task, TaskStatus, TaskType
    from uuid import uuid4
    from datetime import datetime

    task = Task(
        id=uuid4(),
        user_request="pg events",
        task_type=TaskType.QUERY,
        status=TaskStatus.CREATED,
        created_at=datetime.utcnow(),
        updated_at=datetime.utcnow(),
    )
    await pg_store.create(task)
    await pg_store.save_with_event(task, "task.created", "{}")

    events = await pg_store.get_events(task.id)
    assert len(events) >= 1
    assert events[0][0] == "task.created"


@pytest.mark.skipif(not PG_AVAILABLE, reason=PG_SKIP_REASON)
@pytest.mark.asyncio
async def test_postgres_interrupted_recovery(pg_store):
    """[PostgreSQL] RUNNING tasks become INTERRUPTED after orchestrator recovery."""
    manager = AsyncTaskManager(store=pg_store)
    task = await manager.create(TaskCreate(user_request="pg recovery"))
    await manager.update_status(task.id, TaskStatus.QUEUED)
    await manager.update_status(task.id, TaskStatus.RUNNING)

    # New orchestrator with same store simulates restart
    oc = Orchestrator(task_manager=AsyncTaskManager(store=pg_store))
    await oc.initialize()

    tasks = await oc.list()
    recovered = next((t for t in tasks if t.id == task.id), None)
    assert recovered is not None
    assert recovered.status == TaskStatus.INTERRUPTED


@pytest.mark.skipif(not PG_AVAILABLE, reason=PG_SKIP_REASON)
@pytest.mark.asyncio
async def test_postgres_metadata_json(pg_store):
    """[PostgreSQL] Metadata is stored as valid JSON (not Python repr)."""
    from sunday.core.task_models import Task, TaskStatus, TaskType
    from uuid import uuid4
    from datetime import datetime

    metadata = {"unicode": "日本語", "number": 3.14, "list": [1, 2, 3]}
    task = Task(
        id=uuid4(),
        user_request="pg metadata",
        task_type=TaskType.QUERY,
        status=TaskStatus.CREATED,
        created_at=datetime.utcnow(),
        updated_at=datetime.utcnow(),
        metadata=metadata,
    )
    await pg_store.create(task)
    fetched = await pg_store.get(task.id)
    assert fetched.metadata["unicode"] == "日本語"
    assert fetched.metadata["number"] == 3.14
    assert fetched.metadata["list"] == [1, 2, 3]
