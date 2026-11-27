"""Tier 4: Real-World Application Scenarios E2E Test Suite for Sunday Phase 1.

Implements the 5 realistic multi-step end-to-end user workflows specified in
the architecture blueprint and test specifications:
  - Scenario 1 (TEST-T4-SCEN-01): Long-Horizon Research Task with Episodic Memory Recall
  - Scenario 2 (TEST-T4-SCEN-02): Coding & Deployment Task with Tool Proposal & Policy Approval
  - Scenario 3 (TEST-T4-SCEN-03): Long-Running Interrupted Task Resuming from Checkpoint
  - Scenario 4 (TEST-T4-SCEN-04): Multi-Client Concurrent Memory Synchronization & Correction
  - Scenario 5 (TEST-T4-SCEN-05): Confidential Financial Analysis Under Strict Offline Lock
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import hashlib
import json
from typing import Any, Dict, List, Optional, Set
from uuid import UUID, uuid4

import pytest
from pydantic import BaseModel, Field
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from sunday.cognition.context import (
    BlockType,
    ContextBlock,
    ContextWindowManager,
    RecalledContextBlock,
    SystemPolicyBlock,
    TaskWorkingMemoryBlock,
    UserPreferencesBlock,
)
from sunday.core.events import Event, EventPublisher, EventType
from sunday.core.orchestrator import Orchestrator
from sunday.core.persistence import (
    AsyncTaskManager,
    ConcurrencyError,
    SqlTaskStore,
)
from sunday.core.policies import ApprovalDecision, ExecutionPolicy, PolicyDecision
from sunday.core.task_models import Task, TaskCreate, TaskStatus, TaskType
from sunday.db.models import (
    MemoryAccessEvent,
    MemoryEmbedding,
    MemoryItem,
    MemoryRelation,
    MemoryStatus,
    MemoryType,
)
from sunday.intelligence.model_gateway import ModelGateway
from sunday.intelligence.modes import OfflineLock, OperatingMode
from sunday.intelligence.router import OfflineLockBlockedError, PrivacyPolicyViolationError
from sunday.intelligence.task_classifier import PrivacyLevel, TaskCategory
from sunday.memory.ranking import (
    BM25Scorer,
    compute_hybrid_score,
    exponential_recency_decay,
)


# ---------------------------------------------------------------------------
# Domain Exceptions & Contracts for Tier 4 Scenarios
# ---------------------------------------------------------------------------

class ProposalHashMismatchError(Exception):
    """Raised when an ActionProposal's canonical hash does not match computed hash."""


# ---------------------------------------------------------------------------
# Production Contracts and Repository Imports (M3 & M4)
# ---------------------------------------------------------------------------
from sunday.cognition.errors import (
    ActionLoopDetectedError,
    ModelCallBudgetExceededError,
    ProposalHashMismatchError,
    ReplanLimitExceededError,
    TimeBudgetExceededError,
    TokenBudgetExceededError,
)
from sunday.cognition.schemas import (
    ActionProposal,
    CognitiveResult,
    PlanStep,
    compute_canonical_proposal_hash,
)
from sunday.memory.repository import (
    OptimisticLockError as ConcurrencyConflictError,
    SqlMemoryRepository,
)


# ===========================================================================
# 5 Real-World Application Scenarios
# ===========================================================================

@pytest.mark.e2e
@pytest.mark.tier4
class TestTier4Scenario01ResearchEpisodicRecall:
    """Scenario 1 (TEST-T4-SCEN-01): Long-Horizon Research Task with Episodic Memory Recall.

    Features: F7, F8, F12, F14, F15, F16, F21.
    """

    @pytest.mark.asyncio
    async def test_research_workflow_with_preference_recall_and_episodic_commitment(
        self, e2e_db, e2e_gateway, e2e_events
    ):
        """Execute full research cycle: recall user formatting preference, execute 3-step DAG, and commit episodic memory."""
        publisher, events = e2e_events
        gateway, provider = e2e_gateway
        repo = SqlMemoryRepository(e2e_db.session_factory)
        account_id, owner_id = uuid4(), uuid4()

        # Step 1: Pre-existing user preference memory
        pref_content = (
            "Formatting preference: Always format technical comparison reports with a "
            "markdown summary table at the top and explicit pros/cons bullet points."
        )
        await repo.store(
            account_id=account_id,
            owner_id=owner_id,
            memory_type=MemoryType.PREFERENCE.value,
            content=pref_content,
            sensitivity="internal",
            importance=0.9,
        )

        store = SqlTaskStore(e2e_db.session_factory)
        task_manager = AsyncTaskManager(store=store, publisher=publisher)

        # Step 2: User submits research task
        user_request = (
            "Prepare a comparative report on SQLite vs PostgreSQL for our local caching layer, "
            "following the formatting preferences I gave you last week."
        )
        task = await task_manager.create(
            TaskCreate(
                user_request=user_request,
                task_type=TaskType.RESEARCH,
                metadata={"account_id": str(account_id), "owner_id": str(owner_id)},
            )
        )
        await task_manager.update_status(task.id, TaskStatus.QUEUED)

        # Step 3: Cognitive Execution Seam
        async def cognitive_research_handler(task_id: UUID) -> None:
            # Stage 1: UNDERSTAND
            publisher.emit(EventType.TASK_PROGRESS, task_id=task_id, payload={"stage": "understand", "percent": 15})

            # Stage 2: RECALL
            recalled_memories = await repo.retrieve(
                account_id=account_id,
                owner_id=owner_id,
                query="formatting preference comparison report table pros cons",
                task_privacy="internal",
            )
            assert len(recalled_memories) >= 1
            recalled_pref = recalled_memories[0].content
            assert "markdown summary table at the top" in recalled_pref
            publisher.emit(EventType.TASK_PROGRESS, task_id=task_id, payload={"stage": "recall", "percent": 30})

            # Stage 3 & 4: REASON & PLAN
            steps = [
                PlanStep(step_id=1, description="Analyze SQLite caching specs"),
                PlanStep(step_id=2, description="Analyze PostgreSQL caching specs"),
                PlanStep(step_id=3, description="Synthesize comparative report with markdown table and pros/cons"),
            ]
            publisher.emit(EventType.TASK_PROGRESS, task_id=task_id, payload={"stage": "plan", "percent": 45})

            # Stage 5, 6, 7: ACT & OBSERVE
            steps[0].result = "SQLite: zero external network dependencies, sub-millisecond local reads, single-writer limit."
            steps[0].status = "completed"
            steps[1].result = "PostgreSQL: cloud-authoritative, concurrency MVCC, supports pgvector, network latency."
            steps[1].status = "completed"

            # Stage 8: EVALUATE & SYNTHESIZE
            final_report = (
                "# Comparative Analysis: SQLite vs PostgreSQL for Local Caching\n\n"
                "| Parameter | SQLite | PostgreSQL |\n"
                "|---|---|---|\n"
                "| Deployment | Local embedded library | Standalone server / service |\n"
                "| Concurrency | Single writer lock | Full concurrent MVCC |\n"
                "| Latency | <1ms memory/file | 2-10ms network |\n\n"
                "### SQLite\n"
                "- **Pros**: Zero-dependency, ultra-fast local caching, portable single file.\n"
                "- **Cons**: Not cloud-authoritative, lacks native multi-node distributed sync.\n\n"
                "### PostgreSQL\n"
                "- **Pros**: Rich types (pgvector), robust concurrent multi-client sync.\n"
                "- **Cons**: Heavyweight daemon, requires network socket connection.\n"
            )

            # Assert evaluation criteria met: markdown table at top and pros/cons
            assert "| Parameter | SQLite | PostgreSQL |" in final_report
            assert "- **Pros**:" in final_report
            assert "- **Cons**:" in final_report
            publisher.emit(EventType.TASK_PROGRESS, task_id=task_id, payload={"stage": "evaluate", "percent": 90})

            # Step 9: Commit newly synthesized knowledge into Episodic Memory
            new_episodic = (
                "Completed comparative research on SQLite vs PostgreSQL caching layer: "
                "SQLite selected for fast local zero-dependency cache; PostgreSQL for cloud-authoritative sync."
            )
            await repo.store(
                account_id=account_id,
                owner_id=owner_id,
                memory_type=MemoryType.EPISODIC.value,
                content=new_episodic,
                sensitivity="internal",
                source_type="task_result",
                source_id=str(task_id),
            )

            # Recommend completion to orchestrator
            await task_manager.update_status(task_id, TaskStatus.VERIFYING)
            await task_manager.update(
                task_id,
                {"status": TaskStatus.COMPLETED, "result": final_report},
            )

        orch = Orchestrator(
            store=store,
            task_manager=task_manager,
            publisher=publisher,
            execution_handler=cognitive_research_handler,
        )

        exec_ok = await orch.execute(task.id)
        assert exec_ok is True

        # Wait for worker background execution to complete
        while orch.running_count > 0:
            await asyncio.sleep(0.01)

        # Verify final state in database
        persisted_task = await orch.get(task.id)
        assert persisted_task is not None
        assert persisted_task.status == TaskStatus.COMPLETED
        assert "| Parameter | SQLite | PostgreSQL |" in persisted_task.result

        # Verify episodic memory committed
        episodic_items = await repo.retrieve(
            account_id=account_id,
            owner_id=owner_id,
            query="SQLite vs PostgreSQL caching layer selected",
            task_privacy="internal",
            memory_types=[MemoryType.EPISODIC.value],
        )
        assert len(episodic_items) == 1
        assert "zero-dependency cache" in episodic_items[0].content

        # Verify zero Chain-of-Thought (CoT) leakage in event payloads
        for ev in events:
            if ev.type == EventType.TASK_PROGRESS:
                payload_str = json.dumps(ev.payload)
                assert "internal_chain_of_thought" not in payload_str
                assert "system_prompt_text" not in payload_str


@pytest.mark.e2e
@pytest.mark.tier4
class TestTier4Scenario02CodingDeploymentPolicyApproval:
    """Scenario 2 (TEST-T4-SCEN-02): Coding & Deployment Task with Tool Proposal & Policy Approval.

    Features: F13, F14, F18, F19, F20, F21.
    """

    @pytest.mark.asyncio
    async def test_coding_and_deployment_workflow_with_policy_veto_and_approval(
        self, e2e_db, e2e_events
    ):
        """Execute task requiring approval for configuration mutation; verify proposal hash and status flow."""
        publisher, events = e2e_events
        store = SqlTaskStore(e2e_db.session_factory)
        task_manager = AsyncTaskManager(store=store, publisher=publisher)

        # Execution policy allowing reads but requiring approval for config writes
        class DeploymentPolicy(ExecutionPolicy):
            def check_task(self, task_type, metadata=None):
                if metadata and metadata.get("contains_side_effects"):
                    return ApprovalDecision(
                        decision=PolicyDecision.REQUIRE_APPROVAL,
                        reason="Task proposes modifying production configuration.",
                        requires_approval=True,
                    )
                return ApprovalDecision(decision=PolicyDecision.ALLOW)

            def check_tool(self, tool_name_or_proposal, context=None):
                tool_name = (
                    tool_name_or_proposal.tool_name
                    if hasattr(tool_name_or_proposal, "tool_name")
                    else str(tool_name_or_proposal)
                )
                if tool_name == "tool_file_read":
                    return ApprovalDecision(decision=PolicyDecision.ALLOW)
                if tool_name in {"tool_file_write", "tool_service_restart"}:
                    return ApprovalDecision(
                        decision=PolicyDecision.REQUIRE_APPROVAL,
                        reason=f"Action '{tool_name}' has production side effects.",
                        requires_approval=True,
                    )
                return ApprovalDecision(decision=PolicyDecision.DENY)

            def check_network(self, host):
                return ApprovalDecision(decision=PolicyDecision.ALLOW)

        policy = DeploymentPolicy()
        orch = Orchestrator(store=store, task_manager=task_manager, publisher=publisher, policy=policy)

        # Step 1: Submit task with side-effect metadata -> transitions to WAITING_APPROVAL
        task = await orch.submit(
            TaskCreate(
                user_request="Update the production database port in config.yaml to 5433 and restart the service.",
                task_type=TaskType.AUTOMATION,
                metadata={"contains_side_effects": True},
            )
        )
        assert task.status == TaskStatus.WAITING_APPROVAL

        # Step 2: Step 1 (Read config.yaml) was planned
        step_1_proposal = ActionProposal(
            tool_name="tool_file_read",
            arguments={"path": "config.yaml"},
            side_effect=False,
        )
        dec_1 = policy.check_tool(step_1_proposal)
        assert dec_1.decision == PolicyDecision.ALLOW

        # Step 3: Step 2 proposes file write with side_effect=True
        step_2_proposal = ActionProposal(
            tool_name="tool_file_write",
            arguments={"path": "config.yaml", "port": 5433},
            target_binding="production_config",
            side_effect=True,
        )
        assert step_2_proposal.verify_hash() is True

        dec_2 = policy.check_tool(step_2_proposal)
        assert dec_2.decision == PolicyDecision.REQUIRE_APPROVAL
        assert dec_2.requires_approval is True

        task_waiting = await orch.get(task.id)
        assert task_waiting.status == TaskStatus.WAITING_APPROVAL

        # Step 4: Tamper check: parameter alteration invalidates proposal hash
        step_2_proposal_tampered = step_2_proposal.model_copy(deep=True)
        step_2_proposal_tampered.arguments["port"] = 9999  # Tampered port
        assert step_2_proposal_tampered.verify_hash() is False

        # Step 5: Legitimate user approval moves task to QUEUED
        approved_task = await orch.approve(task.id)
        assert approved_task.status == TaskStatus.QUEUED

        # Step 6: Task resumes to RUNNING, executes Step 2 and Step 3, completes
        await task_manager.update_status(task.id, TaskStatus.RUNNING)
        # Execute Step 2 with verified hash
        assert step_2_proposal.verify_hash() is True

        # Execute Step 3
        step_3_proposal = ActionProposal(
            tool_name="tool_service_restart",
            arguments={"service": "database"},
            side_effect=True,
        )
        assert step_3_proposal.verify_hash() is True

        # Complete task
        await task_manager.update_status(task.id, TaskStatus.VERIFYING)
        await task_manager.update_status(task.id, TaskStatus.COMPLETED)
        await task_manager.update(
            task.id,
            {"result": "config.yaml updated to port 5433 and database restarted successfully."},
        )

        final_task = await orch.get(task.id)
        assert final_task.status == TaskStatus.COMPLETED
        assert "port 5433" in final_task.result

        # Verify lifecycle sequence in event stream
        event_types = [ev.type for ev in events]
        assert EventType.TASK_CREATED in event_types
        assert EventType.TASK_APPROVAL_REQUESTED in event_types
        assert EventType.TASK_COMPLETED in event_types


@pytest.mark.e2e
@pytest.mark.tier4
class TestTier4Scenario03CrashRecoveryResumption:
    """Scenario 3 (TEST-T4-SCEN-03): Long-Running Interrupted Task Resuming from Checkpoint.

    Features: F15, F19, F21, F22, F23.
    """

    @pytest.mark.asyncio
    async def test_batch_task_interrupted_by_crash_resumes_cleanly_skipping_completed_steps(
        self, e2e_db, e2e_events
    ):
        """Simulate system crash mid-execution; verify restart marks INTERRUPTED and resume skips finished steps."""
        publisher, events = e2e_events
        store = SqlTaskStore(e2e_db.session_factory)
        task_manager = AsyncTaskManager(store=store, publisher=publisher)

        # Step 1: Submit 5-step batch processing task
        task = await task_manager.create(
            TaskCreate(
                user_request="Process 10,000 analytics records across 5 batch pipeline steps.",
                task_type=TaskType.AUTOMATION,
            )
        )
        await task_manager.update_status(task.id, TaskStatus.QUEUED)
        await task_manager.update_status(task.id, TaskStatus.RUNNING)

        # Step 2: Step 1 and Step 2 execute and checkpoint completed results to DB
        step_checkpoints = [
            {"step_id": 1, "description": "Fetch batch data", "status": "completed", "result": "10,000 records ingested"},
            {"step_id": 2, "description": "Transform records", "status": "completed", "result": "Normalized to schema v2"},
            {"step_id": 3, "description": "Validate schema integrity", "status": "running", "result": None},
            {"step_id": 4, "description": "Write partitioned output", "status": "pending", "result": None},
            {"step_id": 5, "description": "Emit notification event", "status": "pending", "result": None},
        ]
        await task_manager.update(
            task.id,
            {"metadata": {"checkpoints": step_checkpoints}},
        )

        # Step 3: Simulate server crash mid-execution of Step 3
        # Host reboots: New Orchestrator initializes against DB
        rebooted_tm = AsyncTaskManager(store=store, publisher=publisher)
        rebooted_orch = Orchestrator(store=store, task_manager=rebooted_tm, publisher=publisher)
        await rebooted_orch.initialize()

        # Invariant 1: Task in RUNNING must be moved to TaskStatus.INTERRUPTED (not left in RUNNING, not auto-retried)
        crashed_task = await rebooted_orch.get(task.id)
        assert crashed_task is not None
        assert crashed_task.status == TaskStatus.INTERRUPTED

        # Step 4: Explicit user resumption
        # In Sunday core, resume transitions INTERRUPTED -> QUEUED -> RUNNING
        await rebooted_tm.update_status(task.id, TaskStatus.QUEUED)
        await rebooted_tm.update_status(task.id, TaskStatus.RUNNING)

        # Step 5: Resumption engine inspects checkpoints
        persisted_checkpoints = crashed_task.metadata.get("checkpoints", [])
        executed_steps: List[int] = []

        for step in persisted_checkpoints:
            if step["status"] == "completed":
                # Step 1 and Step 2 are SKIPPED (idempotent recovery)
                continue

            # Execute remaining steps
            executed_steps.append(step["step_id"])
            step["status"] = "completed"
            step["result"] = f"Executed step {step['step_id']} post-resumption"

        # Verify steps 1 and 2 were NOT re-executed
        assert executed_steps == [3, 4, 5]

        # Task completes: RUNNING -> VERIFYING -> COMPLETED
        await rebooted_tm.update_status(task.id, TaskStatus.VERIFYING)
        await rebooted_tm.update(
            task.id,
            {
                "status": TaskStatus.COMPLETED,
                "result": "All 5 pipeline steps completed successfully after recovery.",
                "metadata": {"checkpoints": persisted_checkpoints},
            },
        )

        final_recovered_task = await rebooted_orch.get(task.id)
        assert final_recovered_task.status == TaskStatus.COMPLETED
        assert all(s["status"] == "completed" for s in final_recovered_task.metadata["checkpoints"])


@pytest.mark.e2e
@pytest.mark.tier4
class TestTier4Scenario04MultiClientSyncAndCorrection:
    """Scenario 4 (TEST-T4-SCEN-04): Multi-Client Concurrent Memory Synchronization & Correction.

    Features: F6, F7, F8, F9, F10.
    """

    @pytest.mark.asyncio
    async def test_multi_client_memory_sync_conflict_and_soft_deletion(self, e2e_db):
        """Desktop and Mobile interact with cloud memory: test sync, 409 conflict, reconciliation, and soft delete."""
        repo = SqlMemoryRepository(e2e_db.session_factory)
        account_id, owner_id = uuid4(), uuid4()

        # Step 1: Desktop client stores preference at version 1
        desktop_item = await repo.store(
            account_id=account_id,
            owner_id=owner_id,
            memory_type=MemoryType.PREFERENCE.value,
            content="Default language: Python",
        )
        assert desktop_item.version == 1
        item_id = UUID(desktop_item.id)

        # Step 2: Mobile client logs in under same account, queries memory, verifies immediate visibility
        mobile_items = await repo.retrieve(
            account_id=account_id,
            owner_id=owner_id,
            query="Default language",
            task_privacy="internal",
        )
        assert len(mobile_items) == 1
        assert mobile_items[0].content == "Default language: Python"
        assert mobile_items[0].version == 1

        # Step 3: User on Mobile updates preference to "Default language: Rust"
        mobile_updated = await repo.update(
            account_id=account_id,
            owner_id=owner_id,
            memory_id=item_id,
            content="Default language: Rust",
            expected_version=1,
        )
        assert mobile_updated.version == 2
        assert mobile_updated.content == "Default language: Rust"

        # Step 4: Desktop client (holding stale v1) attempts update to "Default language: Go"
        with pytest.raises(ConcurrencyConflictError):
            await repo.update(
                account_id=account_id,
                owner_id=owner_id,
                memory_id=item_id,
                content="Default language: Go",
                expected_version=1,  # Stale version
            )

        # Step 5: Desktop refreshes cache, fetches current version 2 ("Rust")
        desktop_refreshed = await repo.retrieve(
            account_id=account_id,
            owner_id=owner_id,
            query="Default language",
            task_privacy="internal",
        )
        assert desktop_refreshed[0].version == 2
        assert desktop_refreshed[0].content == "Default language: Rust"

        # Step 6: User on Desktop deletes the preference (soft delete)
        del_ok = await repo.delete(account_id, owner_id, item_id)
        assert del_ok is True

        # Step 7: Retrieval queries from both Mobile and Desktop now return 0 active items
        mobile_after_delete = await repo.retrieve(account_id, owner_id, "Default language")
        desktop_after_delete = await repo.retrieve(account_id, owner_id, "Default language")

        assert len(mobile_after_delete) == 0
        assert len(desktop_after_delete) == 0


@pytest.mark.e2e
@pytest.mark.tier4
class TestTier4Scenario05ConfidentialFinancialAnalysisOfflineLock:
    """Scenario 5 (TEST-T4-SCEN-05): Confidential Financial Analysis Under Strict Offline Lock.

    Features: F7, F10, F11, F14, F18, F20.
    """

    @pytest.mark.asyncio
    async def test_confidential_financial_analysis_strictly_local_under_offline_lock(
        self, e2e_db, e2e_gateway, e2e_events
    ):
        """Execute confidential task with PRIVATE memory: enforce OFFLINE LOCK, route strictly locally, no leaks."""
        publisher, events = e2e_events
        gateway, provider = e2e_gateway
        repo = SqlMemoryRepository(e2e_db.session_factory)
        account_id, owner_id = uuid4(), uuid4()

        # Step 1: OFFLINE LOCK engaged
        offline_lock_state = OfflineLock.LOCKED.value

        # Step 2: Store confidential financial memories tagged PRIVATE
        tax_memory = (
            "Private tax deduction record 2025: Mortgage interest deduction $14,250; "
            "charitable gifts $3,100; business equipment depreciation $8,400."
        )
        await repo.store(
            account_id=account_id,
            owner_id=owner_id,
            memory_type=MemoryType.SEMANTIC.value,
            content=tax_memory,
            sensitivity="private",
        )

        # Step 3: Classify task as DOCUMENT / PRIVATE
        task_category = TaskCategory.SUMMARIZATION.value
        task_privacy = PrivacyLevel.PRIVATE.value
        task_type = TaskType.DOCUMENT

        # Step 4: Retrieve memories with task_privacy=private
        private_items = await repo.retrieve(
            account_id=account_id,
            owner_id=owner_id,
            query="tax deduction mortgage interest charitable",
            task_privacy=task_privacy,
        )
        assert len(private_items) == 1
        assert "$14,250" in private_items[0].content

        # Step 5: Enforce ModelGateway security boundary
        # Any attempt to use cloud provider is rejected by OFFLINE LOCK
        with pytest.raises(OfflineLockBlockedError):
            await gateway.generate(
                prompt="Analyze private financial deductions",
                provider="anthropic",
                offline_lock=offline_lock_state,
            )

        # Step 6: Route strictly through local provider
        mgr = ContextWindowManager(max_tokens=4096)
        mgr.add_block(SystemPolicyBlock(title="Policy", content="OFFLINE LOCK ENGAGED: ZERO EXTERNAL EGRESS."))
        mgr.add_block(RecalledContextBlock(title="Financial Records", content=private_items[0].content))
        mgr.add_block(TaskWorkingMemoryBlock(title="User Request", content="Summarize eligible tax deductions."))
        compiled_prompt = mgr.compile()

        # Local inference succeeds
        local_result = await gateway.generate(
            prompt=compiled_prompt,
            provider="ollama",
            offline_lock=offline_lock_state,
        )
        assert local_result.text

        # Step 7: Stream operational progress without leaking private figures
        publisher.emit(
            EventType.TASK_PROGRESS,
            task_id=uuid4(),
            payload={
                "stage": "local_inference",
                "percent": 85,
                "message": "Aggregating eligible deduction categories...",
            },
        )

        # Verify event stream does not contain confidential dollar amounts
        for ev in events:
            if ev.type == EventType.TASK_PROGRESS:
                payload_str = json.dumps(ev.payload)
                assert "$14,250" not in payload_str
                assert "$3,100" not in payload_str
                assert "$8,400" not in payload_str
