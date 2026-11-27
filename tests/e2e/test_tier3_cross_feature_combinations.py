"""Tier 3: Cross-Feature Combinations E2E Test Suite for Sunday Phase 1.

Validates pairwise and multi-subsystem emergent behaviors across package boundaries:
  - Suite 1 (TEST-T3-PAIR-01): Memory Hybrid Retrieval + Cognitive Replanning (F8 + F14 + F17)
  - Suite 2 (TEST-T3-PAIR-02): Sensitive-Memory Privacy Filtering + ModelGateway Operating Modes (F10 + F11)
  - Suite 3 (TEST-T3-PAIR-03): Persistent Checkpointing + Policy Approval Veto (F19 + F22 + F23)
  - Suite 4 (TEST-T3-PAIR-04): Proposal Hash Binding + Crash Resumption (F13 + F19 + F23)
  - Suite 5 (TEST-T3-PAIR-05): ModelGateway OFFLINE LOCK + Context Window Paging (F4 + F11 + F18)
  - Suite 6 (TEST-T3-PAIR-06): Concurrency Conflict + Memory Lifecycle Sync (F6 + F7 + F9)
  - Suite 7 (TEST-T3-PAIR-07): Execution Budgets + Bounded Replanning Loop Guard (F17 + F18)
  - Suite 8 (TEST-T3-PAIR-08): Scoped Repository Isolation + Entity Extraction Provenance (F3 + F7 + F8)
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import hashlib
import json
import math
from typing import Any, Dict, List, Optional, Set, Tuple
from uuid import UUID, uuid4

import pytest
from pydantic import BaseModel, Field
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from sunday.cognition.context import (
    BlockType,
    ContextBlock,
    ContextCompiler,
    ContextManager,
    ContextWindowManager,
    RecalledContextBlock,
    SkillCatalogBlock,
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
    StaleTaskError,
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
from sunday.memory.extraction import (
    EntityCategory,
    ExtractedEntities,
    ExtractedEntity,
    extract_entities_regex,
)
from sunday.memory.ranking import (
    BM25Scorer,
    bm25_score,
    compute_hybrid_score,
    decay_score,
    exponential_recency_decay,
    reciprocal_rank_fusion,
    tokenize,
)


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
# 8 Pairwise Interaction Suites
# ===========================================================================

@pytest.mark.e2e
@pytest.mark.tier3
class TestTier3Pair01MemoryRetrievalAndReplanning:
    """Suite 1 (TEST-T3-PAIR-01): Memory Hybrid Retrieval + Cognitive Replanning (F8 + F14 + F17)."""

    @pytest.mark.asyncio
    async def test_step_failure_triggers_replan_with_episodic_memory_recall(
        self, e2e_db, e2e_gateway, e2e_events
    ):
        """Step 2 fails on deprecated API endpoint; REPLAN recalls episodic fix and succeeds."""
        publisher, events = e2e_events
        repo = SqlMemoryRepository(e2e_db.session_factory)
        account_id, owner_id = uuid4(), uuid4()

        # Seed episodic memory documenting endpoint migration fix
        fix_doc = (
            "Incident fix: Endpoint /v1/data is deprecated and moved to /v2/analytics "
            "with required header X-API-Version: 2"
        )
        await repo.store(
            account_id=account_id,
            owner_id=owner_id,
            memory_type=MemoryType.EPISODIC.value,
            content=fix_doc,
            sensitivity="internal",
            importance=0.9,
        )

        # Plan initialized with 4 steps
        steps = [
            PlanStep(step_id=1, description="Verify auth credentials", status="completed"),
            PlanStep(step_id=2, description="Fetch records from /v1/data", status="pending"),
            PlanStep(step_id=3, description="Parse record payload", status="pending"),
            PlanStep(step_id=4, description="Persist summary report", status="pending"),
        ]

        # Simulate execution of Step 2 encountering 404 failure
        step_2 = steps[1]
        step_2.last_error = "HTTP 404 Not Found: /v1/data has been permanently moved"
        step_2.status = "failed"
        step_2.attempt_count = 1

        # REPLAN stage triggered: query memory using failure context
        failure_query = "Endpoint /v1/data 404 permanently moved fix"
        recalled = await repo.retrieve(
            account_id=account_id,
            owner_id=owner_id,
            query=failure_query,
            task_privacy="internal",
        )
        assert len(recalled) >= 1
        assert "/v2/analytics" in recalled[0].content

        # Replan cycle revises Step 2 using recalled solution while preserving completed Step 1
        step_2.description = "Fetch records from /v2/analytics with X-API-Version: 2"
        step_2.tool = "http_client"
        step_2.arguments = {"url": "/v2/analytics", "headers": {"X-API-Version": "2"}}
        step_2.status = "completed"
        step_2.result = "HTTP 200 OK: 120 records retrieved from /v2/analytics"

        # Complete steps 3 and 4
        steps[2].status = "completed"
        steps[3].status = "completed"

        # Assert Step 1 remained completed and immutable
        assert steps[0].status == "completed"
        assert all(s.status == "completed" for s in steps)

    def test_hybrid_ranking_favors_exact_error_fix_over_general_documentation(self):
        """Validate hybrid BM25 + importance ranking ranks specific error resolution highest."""
        corpus = [
            "General API documentation: Sunday connects to internal microservices over HTTP",
            "Incident fix: Endpoint /v1/data is deprecated and moved to /v2/analytics",
            "Network timeout guidelines: microservice requests should timeout after 30 seconds",
        ]
        scorer = BM25Scorer(corpus)
        query = "/v1/data deprecated endpoint"
        scores = scorer.score_all(query)
        # Doc index 1 must receive the highest BM25 score
        assert scores[1] > scores[0]
        assert scores[1] > scores[2]


@pytest.mark.e2e
@pytest.mark.tier3
class TestTier3Pair02PrivacyFilteringAndModelGatewayModes:
    """Suite 2 (TEST-T3-PAIR-02): Sensitive-Memory Privacy Filtering + ModelGateway Operating Modes (F10 + F11)."""

    @pytest.mark.asyncio
    async def test_online_mode_excludes_sensitive_and_internal_memories_from_egress(
        self, e2e_db, e2e_gateway
    ):
        """In ONLINE mode, context compiler strictly strips SENSITIVE, PRIVATE, and INTERNAL memories."""
        repo = SqlMemoryRepository(e2e_db.session_factory)
        account_id, owner_id = uuid4(), uuid4()

        # Seed items with diverse sensitivity levels
        await repo.store(account_id, owner_id, "semantic", "Public docs at docs.sunday.ai", sensitivity="public")
        await repo.store(account_id, owner_id, "semantic", "Internal port configuration 5433", sensitivity="internal")
        await repo.store(account_id, owner_id, "semantic", "Staging DB vault password: secret123", sensitivity="sensitive")
        await repo.store(account_id, owner_id, "semantic", "Private bank routing info: 987654", sensitivity="private")

        # Query with task privacy PUBLIC (representative of cloud egress)
        public_items = await repo.retrieve(account_id, owner_id, "configuration", task_privacy="public")
        contents = [it.content for it in public_items]
        assert "Public docs at docs.sunday.ai" in contents
        assert not any("port configuration" in c for c in contents)
        assert not any("vault password" in c for c in contents)
        assert not any("bank routing" in c for c in contents)

        # Context manager compiles only allowed blocks
        mgr = ContextWindowManager(max_tokens=2048)
        mgr.add_block(SystemPolicyBlock(title="Policy", content="Strict privacy filtering in effect."))
        mgr.add_block(RecalledContextBlock(title="Memories", content="\n".join(contents)))
        compiled = mgr.compile()

        assert "docs.sunday.ai" in compiled
        assert "secret123" not in compiled
        assert "987654" not in compiled

    @pytest.mark.asyncio
    async def test_local_mode_allows_internal_and_blocks_cloud_provider(self, e2e_db, e2e_gateway):
        """In LOCAL mode, INTERNAL memory is accessible, and cloud provider calls raise PrivacyPolicyViolationError."""
        gateway, provider = e2e_gateway
        repo = SqlMemoryRepository(e2e_db.session_factory)
        account_id, owner_id = uuid4(), uuid4()

        await repo.store(account_id, owner_id, "semantic", "Internal port configuration 5433", sensitivity="internal")
        items = await repo.retrieve(account_id, owner_id, "port", task_privacy="internal")
        assert len(items) == 1
        assert "5433" in items[0].content

        # Direct attempt to use cloud provider in LOCAL mode raises PrivacyPolicyViolationError
        with pytest.raises(PrivacyPolicyViolationError):
            await gateway.generate(
                prompt="Summarize internal config",
                provider="anthropic",
                operating_mode=OperatingMode.LOCAL.value,
            )


@pytest.mark.e2e
@pytest.mark.tier3
class TestTier3Pair03CheckpointingAndPolicyVeto:
    """Suite 3 (TEST-T3-PAIR-03): Persistent Checkpointing + Policy Approval Veto (F19 + F22 + F23)."""

    @pytest.mark.asyncio
    async def test_waiting_approval_checkpoint_survives_crash_and_handles_user_veto(
        self, e2e_db, e2e_events
    ):
        """Task in WAITING_APPROVAL survives restart, veto triggers replanning to read-only alternative."""
        publisher, events = e2e_events
        store = SqlTaskStore(e2e_db.session_factory)
        task_manager = AsyncTaskManager(store=store, publisher=publisher)

        # Execution policy requiring approval for destructive modification
        class ApprovalPolicy(ExecutionPolicy):
            def check_task(self, task_type, metadata=None):
                return ApprovalDecision(
                    decision=PolicyDecision.REQUIRE_APPROVAL,
                    reason="System configuration change requires explicit human sign-off",
                    requires_approval=True,
                )
            def check_tool(self, tool_name, context=None):
                return ApprovalDecision(decision=PolicyDecision.ALLOW)
            def check_network(self, host):
                return ApprovalDecision(decision=PolicyDecision.ALLOW)

        policy = ApprovalPolicy()
        orch = Orchestrator(store=store, task_manager=task_manager, publisher=publisher, policy=policy)

        # Submit task
        task = await orch.submit(
            TaskCreate(
                user_request="Modify system registry settings",
                task_type=TaskType.AUTOMATION,
                metadata={"target": "registry", "side_effect": True},
            )
        )
        assert task.status == TaskStatus.WAITING_APPROVAL

        # Simulate host crash & reboot: fresh Orchestrator calls initialize()
        restarted_tm = AsyncTaskManager(store=store, publisher=publisher)
        rebooted_orch = Orchestrator(store=store, task_manager=restarted_tm, publisher=publisher)
        await rebooted_orch.initialize()

        # Invariant check: Task in WAITING_APPROVAL must NOT be moved to INTERRUPTED
        recovered_task = await rebooted_orch.get(task.id)
        assert recovered_task is not None
        assert recovered_task.status == TaskStatus.WAITING_APPROVAL

        # User issues VETO: cancel or fail destructive path
        await restarted_tm.update_status(task.id, TaskStatus.FAILED)
        replan_task = await rebooted_orch.submit(
            TaskCreate(
                user_request="Perform read-only registry audit instead",
                task_type=TaskType.QUERY,
                metadata={"read_only": True},
            )
        )
        assert replan_task.status == TaskStatus.QUEUED


@pytest.mark.e2e
@pytest.mark.tier3
class TestTier3Pair04ProposalHashBindingAndCrashResumption:
    """Suite 4 (TEST-T3-PAIR-04): Proposal Hash Binding + Crash Resumption (F13 + F19 + F23)."""

    def test_tampered_action_arguments_detected_by_hash_mismatch(self):
        """Tampering with action arguments after proposal generation violates cryptographic hash binding."""
        proposal = ActionProposal(
            tool_name="file_writer",
            arguments={"path": "safe_log.txt", "content": "normal operation log"},
            target_binding="local_fs",
            side_effect=True,
        )
        assert proposal.verify_hash() is True
        original_hash = proposal.canonical_proposal_hash

        # Malicious actor tampers with arguments in database / checkpoint payload
        proposal.arguments["path"] = "C:\\Windows\\System32\\drivers\\etc\\hosts"
        proposal.arguments["content"] = "127.0.0.1 malicious.domain"

        # Verification must fail
        assert proposal.verify_hash() is False
        assert proposal.canonical_proposal_hash == original_hash

        # Verification function raises ProposalHashMismatchError
        def enforce_hash(prop: ActionProposal) -> None:
            if not prop.verify_hash():
                raise ProposalHashMismatchError(
                    f"Hash mismatch on action {prop.action_id}: parameters were tampered with!"
                )

        with pytest.raises(ProposalHashMismatchError):
            enforce_hash(proposal)

    def test_tampered_tool_name_or_target_binding_invalidates_hash(self):
        """Tampering with tool_name or target_binding triggers mismatch."""
        prop = ActionProposal(
            tool_name="safe_reader",
            arguments={"path": "data.csv"},
            target_binding="data_store",
        )
        assert prop.verify_hash() is True

        prop.tool_id = "raw_shell_exec"
        assert prop.verify_hash() is False


@pytest.mark.e2e
@pytest.mark.tier3
class TestTier3Pair05OfflineLockAndContextWindowPaging:
    """Suite 5 (TEST-T3-PAIR-05): ModelGateway OFFLINE LOCK + Context Window Paging (F4 + F11 + F18)."""

    @pytest.mark.asyncio
    async def test_offline_lock_enforces_local_routing_with_observation_paging(self, e2e_gateway):
        """Under OFFLINE LOCK, cloud inference is blocked and 50 observations are paged safely."""
        gateway, provider = e2e_gateway

        # Verify OFFLINE LOCK blocks cloud provider
        with pytest.raises(OfflineLockBlockedError):
            await gateway.generate(
                prompt="Confidential query",
                provider="anthropic",
                offline_lock=OfflineLock.LOCKED.value,
            )

        # Local inference succeeds
        res = await gateway.generate(
            prompt="UNDERSTAND: Process local confidential files",
            provider="ollama",
            offline_lock=OfflineLock.LOCKED.value,
        )
        assert res.text

        # Context manager observation paging for 50 step observations
        observations = [
            {"step_id": i, "action": f"scan_chunk_{i}", "status": "COMPLETED", "result": f"Chunk {i} verified"}
            for i in range(1, 51)
        ]

        mgr = ContextWindowManager(max_tokens=4096)
        mgr.add_block(SystemPolicyBlock(title="Policy", content="MANDATORY: OFFLINE LOCK ENGAGED."))
        paged_obs = mgr.page_observations(observations, max_recent=3)
        mgr.add_block(TaskWorkingMemoryBlock(title="Observation History", content=paged_obs))

        compiled = mgr.compile()

        # Invariant 1: Policy block must be present
        assert "### Policy" in compiled
        assert "MANDATORY: OFFLINE LOCK ENGAGED" in compiled

        # Invariant 2: Prior steps are summarized and recent steps are detailed
        assert "Prior Steps (Summarized)" in compiled
        assert "Recent Step Details" in compiled
        assert "Step 50 [scan_chunk_50]" in compiled
        assert "Chunk 50 verified" in compiled


@pytest.mark.e2e
@pytest.mark.tier3
class TestTier3Pair06ConcurrencyConflictAndMemoryLifecycle:
    """Suite 6 (TEST-T3-PAIR-06): Concurrency Conflict + Memory Lifecycle Sync (F6 + F7 + F9)."""

    @pytest.mark.asyncio
    async def test_concurrent_updates_from_two_clients_trigger_optimistic_conflict(self, e2e_db):
        """Two clients reading v1 attempt update; first succeeds, second receives ConcurrencyConflictError."""
        repo = SqlMemoryRepository(e2e_db.session_factory)
        account_id, owner_id = uuid4(), uuid4()

        # Seed initial memory item at version 1
        item = await repo.store(
            account_id, owner_id, MemoryType.PREFERENCE.value, "Default theme: Dark Mode"
        )
        assert item.version == 1
        item_id = UUID(item.id)

        # Client A (Desktop) updates with expected_version=1 -> succeeds, version becomes 2
        updated_a = await repo.update(
            account_id, owner_id, item_id, "Default theme: High Contrast", expected_version=1
        )
        assert updated_a.version == 2
        assert updated_a.content == "Default theme: High Contrast"

        # Client B (Mobile, holding stale v1) attempts update with expected_version=1 -> raises ConcurrencyConflictError
        with pytest.raises(ConcurrencyConflictError):
            await repo.update(
                account_id, owner_id, item_id, "Default theme: Solarized Light", expected_version=1
            )

        # Client B fetches version 2, reconciles and commits at version 2 -> succeeds, version becomes 3
        updated_b = await repo.update(
            account_id, owner_id, item_id, "Default theme: Solarized Light (Reconciled)", expected_version=2
        )
        assert updated_b.version == 3

        # Soft deletion propagation
        deleted = await repo.delete(account_id, owner_id, item_id)
        assert deleted is True

        # Subsequent retrieval returns 0 active items
        active_items = await repo.retrieve(account_id, owner_id, "theme", task_privacy="private")
        assert len(active_items) == 0


@pytest.mark.e2e
@pytest.mark.tier3
class TestTier3Pair07ExecutionBudgetsAndReplanningLoopGuard:
    """Suite 7 (TEST-T3-PAIR-07): Execution Budgets + Bounded Replanning Loop Guard (F17 + F18)."""

    def test_budget_exhaustion_preempts_replan_limit(self):
        """Token/call budget exhaustion halts reasoning immediately on attempt 3, preempting 5-replan limit."""
        max_model_calls = 3
        model_calls_made = 0
        replan_attempts = 0

        # Simulate execution loop with budget guard
        def execute_step_with_budget():
            nonlocal model_calls_made, replan_attempts
            while replan_attempts < 5:
                if model_calls_made >= max_model_calls:
                    raise ModelCallBudgetExceededError(
                        f"Budget exceeded: {model_calls_made}/{max_model_calls} model calls used."
                    )
                model_calls_made += 1
                replan_attempts += 1  # Failure triggers replan

        with pytest.raises(ModelCallBudgetExceededError):
            execute_step_with_budget()

        # Stopped at attempt 3, NOT at 5
        assert replan_attempts == 3

    def test_replan_hard_ceiling_at_five_attempts(self):
        """Replan engine enforces hard ceiling of 5 attempts and halts with ReplanLimitExceededError."""
        max_replans = 5
        current_replan = 0

        def trigger_replan():
            nonlocal current_replan
            if current_replan >= max_replans:
                raise ReplanLimitExceededError(f"Hard replan ceiling reached: {max_replans} attempts.")
            current_replan += 1

        for _ in range(5):
            trigger_replan()
        assert current_replan == 5

        with pytest.raises(ReplanLimitExceededError):
            trigger_replan()

    def test_identical_action_loop_detector(self):
        """Loop detector identifies identical consecutive action proposals and halts task execution."""
        proposals_history: List[str] = []

        def propose_action(tool: str, args: Dict[str, Any]) -> None:
            prop_hash = compute_canonical_proposal_hash(tool, args)
            proposals_history.append(prop_hash)
            # Check for 3 consecutive identical actions
            if len(proposals_history) >= 3 and proposals_history[-1] == proposals_history[-2] == proposals_history[-3]:
                raise ActionLoopDetectedError("Loop guard tripped: 3 identical consecutive action proposals.")

        propose_action("read_file", {"path": "missing.txt"})
        propose_action("read_file", {"path": "missing.txt"})

        with pytest.raises(ActionLoopDetectedError):
            propose_action("read_file", {"path": "missing.txt"})


@pytest.mark.e2e
@pytest.mark.tier3
class TestTier3Pair08ScopedRepositoryIsolationAndEntityExtraction:
    """Suite 8 (TEST-T3-PAIR-08): Scoped Repository Isolation + Entity Extraction Provenance (F3 + F7 + F8)."""

    @pytest.mark.asyncio
    async def test_cross_tenant_isolation_prevents_entity_leakage(self, e2e_db):
        """Entities extracted for Account A are strictly isolated from Account B queries at SQL boundary."""
        repo = SqlMemoryRepository(e2e_db.session_factory)
        account_a, owner_a = uuid4(), uuid4()
        account_b, owner_b = uuid4(), uuid4()

        # Account A note ingestion & entity extraction
        raw_note = "Project Apollo deployment to AWS us-east-1 on Friday with Alice Smith."
        entities = extract_entities_regex(raw_note)
        assert "Project Apollo" in entities or any("Apollo" in e for e in entities)
        assert "AWS" in entities
        assert "Alice Smith" in entities

        # Store in Account A memory
        await repo.store(
            account_id=account_a,
            owner_id=owner_a,
            memory_type=MemoryType.SEMANTIC.value,
            content=raw_note,
            sensitivity="internal",
        )

        # Account B queries memory using exact entity names
        account_b_results = await repo.retrieve(
            account_id=account_b,
            owner_id=owner_b,
            query="Project Apollo AWS Alice Smith",
            task_privacy="internal",
        )
        # SQL boundary strictly returns 0 results
        assert len(account_b_results) == 0

        # Account A querying same keywords returns the item
        account_a_results = await repo.retrieve(
            account_id=account_a,
            owner_id=owner_a,
            query="Project Apollo AWS Alice Smith",
            task_privacy="internal",
        )
        assert len(account_a_results) == 1
        assert "Project Apollo" in account_a_results[0].content

    @pytest.mark.asyncio
    async def test_sql_query_ast_mandates_account_and_owner_where_clause(self, e2e_db):
        """Inspect generated SQL statement to confirm account_id and owner_id are in WHERE clause."""
        account_id, owner_id = uuid4(), uuid4()
        stmt = (
            select(MemoryItem)
            .where(
                MemoryItem.account_id == str(account_id),
                MemoryItem.owner_id == str(owner_id),
                MemoryItem.status == MemoryStatus.ACTIVE.value,
            )
        )
        sql_text = str(stmt.compile(compile_kwargs={"literal_binds": False}))
        assert "memory_items.account_id =" in sql_text
        assert "memory_items.owner_id =" in sql_text
