"""Persistence and crash recovery tests for Sunday Core plans (Features 22 & 23).

Validates:
1. Plan and step checkpointing across simulated crash and restart (InMemory & SQLite).
2. Crash recovery policy: RUNNING/VERIFYING tasks become INTERRUPTED; QUEUED and WAITING_APPROVAL preserved.
3. Safe resumption: skips completed steps, verifies preconditions for non-idempotent actions.
4. Concurrency safety: optimistic locking on task version during checkpoint saves.
5. Atomic event persistence: save_with_event commits task state and event record atomically.
"""

from __future__ import annotations

import asyncio
from datetime import datetime
import json
from uuid import UUID, uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from sunday.core.events import EventPublisher, EventType
from sunday.core.orchestrator import Orchestrator
from sunday.core.persistence import (
    AsyncTaskManager,
    ConcurrencyError,
    InMemoryTaskStore,
    SqlTaskStore,
    can_safely_resume_action,
    get_resumable_steps,
    truncate_step_observation,
)
from sunday.core.planner import DeterministicPlanner, Plan, PlanStep as PlannerStep
from sunday.core.task_models import Task, TaskCreate, TaskStatus, TaskType
from sunday.cognition.schemas import ActionProposal, PlanStep, StepStatus
from sunday.db.connection import Base
from sunday.db import models  # noqa: F401


@pytest.fixture
async def sqlite_engine_and_factory(tmp_path):
    """Create a fresh SQLite database and session factory."""
    db_path = tmp_path / "test_plan_persistence.db"
    url = f"sqlite+aiosqlite:///{db_path}"

    engine = create_async_engine(url, echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    yield engine, factory
    await engine.dispose()


@pytest.fixture
async def sqlite_task_store(sqlite_engine_and_factory):
    _, factory = sqlite_engine_and_factory
    return SqlTaskStore(factory)


# ===========================================================================
# 1. Plan and Step Checkpointing Tests
# ===========================================================================

@pytest.mark.asyncio
class TestPlanAndStepCheckpointing:
    """Validate plan state checkpointing and persistence across stores."""

    async def test_plan_steps_checkpointed_in_task_metadata_in_memory(self):
        store = InMemoryTaskStore()
        task_mgr = AsyncTaskManager(store=store)

        task = await task_mgr.create(
            TaskCreate(
                user_request="Build microservice",
                task_type=TaskType.AUTOMATION,
                metadata={
                    "plan_steps": [
                        {"step_id": "1", "description": "Scaffold repository", "status": "pending"},
                        {"step_id": "2", "description": "Add database migrations", "status": "pending"},
                    ]
                },
            )
        )

        loaded = await store.get(task.id)
        assert loaded is not None
        assert len(loaded.metadata["plan_steps"]) == 2
        assert loaded.metadata["plan_steps"][0]["step_id"] == "1"

    async def test_plan_steps_checkpointed_in_sql_task_store(self, sqlite_task_store):
        store = sqlite_task_store
        task_mgr = AsyncTaskManager(store=store)

        task = await task_mgr.create(
            TaskCreate(
                user_request="Process large dataset",
                task_type=TaskType.RESEARCH,
                metadata={
                    "plan_steps": [
                        {"step_id": "s1", "description": "Fetch CSV", "status": "pending"},
                        {"step_id": "s2", "description": "Normalize columns", "status": "pending"},
                    ]
                },
            )
        )

        loaded = await store.get(task.id)
        assert loaded is not None
        assert len(loaded.metadata["plan_steps"]) == 2
        assert loaded.metadata["plan_steps"][1]["description"] == "Normalize columns"

    async def test_step_progress_checkpointing_across_execution(self, sqlite_task_store):
        store = sqlite_task_store
        task_mgr = AsyncTaskManager(store=store)

        task = await task_mgr.create(
            TaskCreate(
                user_request="Multi-step workflow",
                task_type=TaskType.AUTOMATION,
                metadata={
                    "plan_steps": [
                        {"step_id": "1", "status": "pending"},
                        {"step_id": "2", "status": "pending"},
                    ]
                },
            )
        )

        # Checkpoint Step 1 started
        task.metadata["plan_steps"][0]["status"] = "running"
        task.metadata["plan_steps"][0]["started_at"] = datetime.utcnow().isoformat()
        await task_mgr.update(task.id, {"metadata": task.metadata})

        mid_check = await store.get(task.id)
        assert mid_check.metadata["plan_steps"][0]["status"] == "running"
        assert mid_check.metadata["plan_steps"][1]["status"] == "pending"

        # Checkpoint Step 1 completed with result
        task.metadata["plan_steps"][0]["status"] = "completed"
        task.metadata["plan_steps"][0]["result"] = {"file_path": "/tmp/output.json"}
        task.metadata["plan_steps"][0]["completed_at"] = datetime.utcnow().isoformat()
        await task_mgr.checkpoint_plan(task.id, task.metadata["plan_steps"])

        final_check = await store.get(task.id)
        assert final_check.metadata["plan_steps"][0]["status"] == "completed"
        assert final_check.metadata["plan_steps"][0]["result"]["file_path"] == "/tmp/output.json"
        assert final_check.metadata["plan_steps"][1]["status"] == "pending"

    async def test_checkpoint_plan_method_on_task_store(self, sqlite_task_store):
        store = sqlite_task_store
        task = Task(
            id=uuid4(),
            user_request="Direct store checkpoint",
            task_type=TaskType.QUERY,
            status=TaskStatus.RUNNING,
            metadata={},
        )
        await store.create(task)

        steps = [
            {"step_id": "step-1", "status": "completed", "result": "OK"},
            {"step_id": "step-2", "status": "pending"},
        ]
        updated = await store.checkpoint_plan(
            task.id,
            plan_steps=steps,
            proposal_hash="hash-1234567890abcdef",
            extra_metadata={"checkpoint_author": "worker_m5"},
        )

        assert updated.metadata["plan_steps"] == steps
        assert updated.metadata["proposal_hash"] == "hash-1234567890abcdef"
        assert updated.metadata["checkpoint_author"] == "worker_m5"

        reloaded = await store.get(task.id)
        assert reloaded.metadata["plan_steps"][0]["status"] == "completed"
        assert reloaded.metadata["proposal_hash"] == "hash-1234567890abcdef"

    async def test_proposal_hash_persisted_in_step_checkpoint(self, sqlite_task_store):
        store = sqlite_task_store
        proposal = ActionProposal(
            action_id="p-100",
            tool_name="verify_file_checksum",
            arguments={"path": "data.bin", "expected_sha256": "abcdef"},
            side_effect=False,
        )

        task = Task(
            id=uuid4(),
            user_request="Hash persist test",
            task_type=TaskType.SYSTEM,
            status=TaskStatus.RUNNING,
            metadata={"proposal_hash": proposal.canonical_proposal_hash},
        )
        await store.create(task)

        loaded = await store.get(task.id)
        assert loaded.metadata["proposal_hash"] == proposal.canonical_proposal_hash
        assert len(loaded.metadata["proposal_hash"]) == 64

    async def test_optimistic_concurrency_lock_on_checkpoint_save(self, sqlite_task_store):
        store = sqlite_task_store
        task = Task(
            id=uuid4(),
            user_request="Concurrency lock test",
            task_type=TaskType.QUERY,
            version=1,
            metadata={"plan_steps": []},
        )
        await store.create(task)

        task_a = await store.get(task.id)
        task_b = await store.get(task.id)

        task_a.metadata["plan_steps"] = [{"step_id": "1", "status": "completed"}]
        await store.save(task_a)

        task_b.metadata["plan_steps"] = [{"step_id": "1", "status": "failed"}]
        with pytest.raises(ConcurrencyError):
            await store.save(task_b)

    async def test_checkpoint_atomic_event_emission(self, sqlite_task_store):
        store = sqlite_task_store
        task = Task(
            id=uuid4(),
            user_request="Atomic event test",
            task_type=TaskType.QUERY,
            status=TaskStatus.RUNNING,
            metadata={},
        )
        await store.create(task)

        steps = [{"step_id": "s1", "status": "completed"}]
        await store.checkpoint_plan(task.id, steps)

        events = await store.get_events(task.id)
        progress_events = [e for e in events if e[0] == EventType.TASK_PROGRESS.value]
        assert len(progress_events) >= 1

    async def test_large_step_observation_bounded_checkpointing(self):
        massive_text = "Standard execution output line\n" * 10_000
        truncated = truncate_step_observation(massive_text, max_bytes=5_000)
        assert len(truncated) <= 5_025
        assert truncated.endswith("... [TRUNCATED]")

    async def test_checkpoint_plan_truncates_large_step_observations(self, sqlite_task_store):
        store = sqlite_task_store
        task_mgr = AsyncTaskManager(store=store)

        task = await task_mgr.create(
            TaskCreate(
                user_request="Oversized observation checkpointing",
                task_type=TaskType.AUTOMATION,
            )
        )

        massive_obs = "X" * 25_000
        massive_res = "Y" * 20_000
        plan_steps = [
            {
                "step_id": "step-1",
                "status": "completed",
                "observation": massive_obs,
                "result": {"output": massive_res},
            }
        ]

        checkpointed = await store.checkpoint_plan(task.id, plan_steps)
        persisted = checkpointed.metadata["plan_steps"][0]
        assert len(persisted["observation"]) <= 10_020
        assert persisted["observation"].endswith("... [TRUNCATED]")
        assert len(persisted["result"]["output"]) <= 10_020
        assert persisted["result"]["output"].endswith("... [TRUNCATED]")

        task2 = await task_mgr.create(
            TaskCreate(
                user_request="Oversized observation via task manager",
                task_type=TaskType.AUTOMATION,
            )
        )
        checkpointed2 = await task_mgr.checkpoint_plan(task2.id, plan_steps)
        persisted2 = checkpointed2.metadata["plan_steps"][0]
        assert len(persisted2["observation"]) <= 10_020
        assert persisted2["observation"].endswith("... [TRUNCATED]")
        assert len(persisted2["result"]["output"]) <= 10_020
        assert persisted2["result"]["output"].endswith("... [TRUNCATED]")


# ===========================================================================
# 2. Crash Recovery Policy Tests
# ===========================================================================

@pytest.mark.asyncio
class TestCrashRecoveryPolicy:
    """Validate crash recovery invariants per docs/task-recovery-policy.md."""

    async def test_crash_recovery_running_tasks_become_interrupted(self):
        store = InMemoryTaskStore()
        task = Task(
            id=uuid4(),
            user_request="Active execution crashed",
            task_type=TaskType.QUERY,
            status=TaskStatus.RUNNING,
        )
        await store.create(task)

        orch = Orchestrator(store=store)
        await orch.initialize()

        reloaded = await orch.get(task.id)
        assert reloaded.status == TaskStatus.INTERRUPTED

        events = await store.get_events(task.id)
        assert any(e[0] == EventType.TASK_INTERRUPTED.value for e in events)

    async def test_crash_recovery_verifying_tasks_become_interrupted(self):
        store = InMemoryTaskStore()
        task = Task(
            id=uuid4(),
            user_request="Verification interrupted",
            task_type=TaskType.QUERY,
            status=TaskStatus.VERIFYING,
        )
        await store.create(task)

        orch = Orchestrator(store=store)
        await orch.initialize()

        reloaded = await orch.get(task.id)
        assert reloaded.status == TaskStatus.INTERRUPTED

    async def test_crash_recovery_queued_tasks_remain_queued(self):
        store = InMemoryTaskStore()
        task = Task(
            id=uuid4(),
            user_request="Scheduled but unstarted",
            task_type=TaskType.QUERY,
            status=TaskStatus.QUEUED,
        )
        await store.create(task)

        orch = Orchestrator(store=store)
        await orch.initialize()

        reloaded = await orch.get(task.id)
        assert reloaded.status == TaskStatus.QUEUED

    async def test_crash_recovery_waiting_approval_preserved(self):
        store = InMemoryTaskStore()
        task = Task(
            id=uuid4(),
            user_request="Waiting for admin approval",
            task_type=TaskType.QUERY,
            status=TaskStatus.WAITING_APPROVAL,
        )
        await store.create(task)

        orch = Orchestrator(store=store)
        await orch.initialize()

        reloaded = await orch.get(task.id)
        assert reloaded.status == TaskStatus.WAITING_APPROVAL

    async def test_crash_recovery_terminal_tasks_immutable(self):
        store = InMemoryTaskStore()
        comp = Task(id=uuid4(), user_request="A", task_type=TaskType.QUERY, status=TaskStatus.COMPLETED)
        fail = Task(id=uuid4(), user_request="B", task_type=TaskType.QUERY, status=TaskStatus.FAILED)
        canc = Task(id=uuid4(), user_request="C", task_type=TaskType.QUERY, status=TaskStatus.CANCELLED)

        await store.create(comp)
        await store.create(fail)
        await store.create(canc)

        orch = Orchestrator(store=store)
        await orch.initialize()

        assert (await orch.get(comp.id)).status == TaskStatus.COMPLETED
        assert (await orch.get(fail.id)).status == TaskStatus.FAILED
        assert (await orch.get(canc.id)).status == TaskStatus.CANCELLED

    async def test_crash_recovery_restores_plans_into_orchestrator(self):
        store = InMemoryTaskStore()
        task_id = uuid4()
        task = Task(
            id=task_id,
            user_request="Plan restore test",
            task_type=TaskType.AUTOMATION,
            status=TaskStatus.RUNNING,
            metadata={
                "plan": {
                    "goal": "Rebuild cache",
                    "steps": [
                        {"id": "step-1", "description": "Flush old cache", "status": "completed"},
                        {"id": "step-2", "description": "Warm new cache", "status": "pending"},
                    ],
                }
            },
        )
        await store.create(task)

        orch = Orchestrator(store=store)
        await orch.initialize()

        plan = orch.get_plan(task_id)
        assert plan is not None
        assert plan.goal == "Rebuild cache"
        assert len(plan.steps) == 2
        assert plan.steps[0].status == "completed"
        assert plan.steps[1].status == "pending"

    async def test_crash_recovery_sqlite_full_cycle(self, sqlite_task_store):
        store = sqlite_task_store
        t_run = Task(id=uuid4(), user_request="Running", task_type=TaskType.QUERY, status=TaskStatus.RUNNING)
        t_ver = Task(id=uuid4(), user_request="Verifying", task_type=TaskType.QUERY, status=TaskStatus.VERIFYING)
        t_que = Task(id=uuid4(), user_request="Queued", task_type=TaskType.QUERY, status=TaskStatus.QUEUED)
        t_app = Task(id=uuid4(), user_request="Approval", task_type=TaskType.QUERY, status=TaskStatus.WAITING_APPROVAL)
        t_com = Task(id=uuid4(), user_request="Completed", task_type=TaskType.QUERY, status=TaskStatus.COMPLETED)

        for t in [t_run, t_ver, t_que, t_app, t_com]:
            await store.create(t)

        orch = Orchestrator(store=store)
        await orch.initialize()

        assert (await orch.get(t_run.id)).status == TaskStatus.INTERRUPTED
        assert (await orch.get(t_ver.id)).status == TaskStatus.INTERRUPTED
        assert (await orch.get(t_que.id)).status == TaskStatus.QUEUED
        assert (await orch.get(t_app.id)).status == TaskStatus.WAITING_APPROVAL
        assert (await orch.get(t_com.id)).status == TaskStatus.COMPLETED


# ===========================================================================
# 3. Safe Resumption & Idempotency Protection Tests
# ===========================================================================

@pytest.mark.asyncio
class TestIdempotentResumptionAndSideEffectProtection:
    """Validate safe resumption, step skipping, and side-effect barriers."""

    async def test_get_resumable_steps_skips_completed(self):
        steps = [
            {"step_id": "1", "status": "completed"},
            {"step_id": "2", "status": "completed"},
            {"step_id": "3", "status": "pending"},
            {"step_id": "4", "status": "pending"},
        ]
        resumable = get_resumable_steps(steps)
        assert len(resumable) == 2
        assert resumable[0]["step_id"] == "3"
        assert resumable[1]["step_id"] == "4"

    async def test_get_resumable_steps_with_typed_plan_steps(self):
        steps = [
            PlanStep(step_id="s1", description="A", status=StepStatus.COMPLETED),
            PlanStep(step_id="s2", description="B", status=StepStatus.PENDING),
        ]
        resumable = get_resumable_steps(steps)
        assert len(resumable) == 1
        assert resumable[0].step_id == "s2"

    async def test_can_safely_resume_action_idempotent(self):
        action_read_only = {"action_id": "a1", "side_effect": False}
        can_res, reason = can_safely_resume_action(action_read_only)
        assert can_res is True
        assert "no external side effects" in reason

        action_idempotent = {"action_id": "a2", "side_effect": True, "idempotent": True}
        can_res, _ = can_safely_resume_action(action_idempotent)
        assert can_res is True

        action_with_key = {"action_id": "a3", "side_effect": True, "idempotency_key": "key-xyz"}
        can_res, _ = can_safely_resume_action(action_with_key)
        assert can_res is True

    async def test_can_safely_resume_action_non_idempotent_blocked(self):
        action_unsafe = {
            "action_id": "a-unsafe",
            "side_effect": True,
            "precondition": "check_balance",
        }
        can_res, reason = can_safely_resume_action(action_unsafe, precondition_verified=False)
        assert can_res is False
        assert "Unsafe" in reason

        can_res_verified, reason_ver = can_safely_resume_action(action_unsafe, precondition_verified=True)
        assert can_res_verified is True
        assert "precondition verified" in reason_ver

    async def test_orchestrator_resume_interrupted_blocks_non_idempotent_action(self):
        store = InMemoryTaskStore()
        task = Task(
            id=uuid4(),
            user_request="Charge credit card",
            task_type=TaskType.AUTOMATION,
            status=TaskStatus.INTERRUPTED,
            metadata={
                "plan_steps": [
                    {"step_id": "1", "status": "completed"},
                    {
                        "step_id": "2",
                        "status": "pending",
                        "proposed_action": {
                            "action_id": "charge-act",
                            "tool_id": "stripe_charge",
                            "side_effect": True,
                            "expected_precondition": None,
                        },
                    },
                ]
            },
        )
        await store.create(task)

        orch = Orchestrator(store=store)
        await orch.task_manager.restore()

        with pytest.raises(ValueError, match="Cannot safely resume task"):
            await orch.resume_interrupted(task.id)

    async def test_orchestrator_resume_interrupted_allows_force_override(self):
        store = InMemoryTaskStore()
        task = Task(
            id=uuid4(),
            user_request="Charge with operator override",
            task_type=TaskType.AUTOMATION,
            status=TaskStatus.INTERRUPTED,
            metadata={
                "plan_steps": [
                    {
                        "step_id": "2",
                        "status": "pending",
                        "proposed_action": {
                            "action_id": "charge-act",
                            "side_effect": True,
                        },
                    },
                ]
            },
        )
        await store.create(task)

        orch = Orchestrator(store=store)
        await orch.task_manager.restore()

        resumed = await orch.resume_interrupted(task.id, force=True)
        assert resumed.status == TaskStatus.QUEUED

    async def test_orchestrator_resume_interrupted_allows_idempotent_action(self):
        store = InMemoryTaskStore()
        task = Task(
            id=uuid4(),
            user_request="Safe query resume",
            task_type=TaskType.QUERY,
            status=TaskStatus.INTERRUPTED,
            metadata={
                "plan_steps": [
                    {
                        "step_id": "1",
                        "status": "pending",
                        "proposed_action": {
                            "action_id": "query-act",
                            "side_effect": False,
                        },
                    },
                ]
            },
        )
        await store.create(task)

        orch = Orchestrator(store=store)
        await orch.task_manager.restore()

        resumed = await orch.resume_interrupted(task.id)
        assert resumed.status == TaskStatus.QUEUED

    async def test_resuming_non_interrupted_task_rejected(self):
        store = InMemoryTaskStore()
        task = Task(
            id=uuid4(),
            user_request="Completed task",
            task_type=TaskType.QUERY,
            status=TaskStatus.COMPLETED,
        )
        await store.create(task)

        orch = Orchestrator(store=store)
        await orch.task_manager.restore()

        with pytest.raises(ValueError, match="is not interrupted"):
            await orch.resume_interrupted(task.id)

    async def test_orchestrator_resume_interrupted_unverified_precondition_requires_verification_or_force(self):
        """Action with side_effect=True and unverified precondition raises ValueError on resume unless verified or forced."""
        store = InMemoryTaskStore()
        task = Task(
            id=uuid4(),
            user_request="Charge with unverified precondition",
            task_type=TaskType.AUTOMATION,
            status=TaskStatus.INTERRUPTED,
            metadata={
                "plan_steps": [
                    {
                        "step_id": "step-1",
                        "status": "pending",
                        "proposed_action": {
                            "action_id": "charge-1",
                            "side_effect": True,
                            "precondition": "check_balance",
                            "precondition_verified": False,
                        },
                    }
                ]
            },
        )
        await store.create(task)

        orch = Orchestrator(store=store)
        await orch.task_manager.restore()

        # 1. Unverified precondition with force=False must raise ValueError
        with pytest.raises(ValueError, match="Cannot safely resume task"):
            await orch.resume_interrupted(task.id, force=False)

        # 2. Resuming with force=True succeeds
        resumed_forced = await orch.resume_interrupted(task.id, force=True)
        assert resumed_forced.status == TaskStatus.QUEUED

        # 3. Setting precondition_verified=True allows safe resumption with force=False
        task_verified = Task(
            id=uuid4(),
            user_request="Charge with verified precondition",
            task_type=TaskType.AUTOMATION,
            status=TaskStatus.INTERRUPTED,
            metadata={
                "plan_steps": [
                    {
                        "step_id": "step-2",
                        "status": "pending",
                        "proposed_action": {
                            "action_id": "charge-2",
                            "side_effect": True,
                            "precondition": "check_balance",
                            "precondition_verified": True,
                        },
                    }
                ]
            },
        )
        await store.create(task_verified)
        await orch.task_manager.restore()

        resumed_verified = await orch.resume_interrupted(task_verified.id, force=False)
        assert resumed_verified.status == TaskStatus.QUEUED
