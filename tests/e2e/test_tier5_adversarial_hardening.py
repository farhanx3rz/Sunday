"""Tier 5: White-Box Adversarial Hardening Suite for Sunday Phase 1.

Probes security boundaries, concurrency races, loop-breaker invariants,
prompt/context injection, proposal hash tampering, privacy non-downgrade,
cross-account leakage, and crash recovery under adversarial conditions:
  - Suite 1 (ADV-01): Action & Error Signature Loop Breakers and DAG Cycle Defense
  - Suite 2 (ADV-02): Canonical Proposal Hash Tampering & Policy Veto Enforcement
  - Suite 3 (ADV-03): High-Concurrency Optimistic Locking & Cross-Tenant SQL Boundary Fuzzing
  - Suite 4 (ADV-04): Secret Redaction, Privacy Non-Downgrade, and PC Worker Proposal Defense
  - Suite 5 (ADV-05): Private Chain-of-Thought (<think>) Leakage Scrubbing & Crash Recovery Idempotency
"""

from __future__ import annotations

import asyncio
import json
from uuid import uuid4

import pytest

from sunday.cognition.brain import DefaultCognitiveBrain
from sunday.cognition.budgets import ExecutionBudget, ExecutionBudgetGuard
from sunday.cognition.cycle import AdaptiveCycleController
from sunday.cognition.errors import (
    ActionLoopDetectedError,
    ErrorSignatureLoopDetectedError,
    PlanDAGCycleError,
    PrivateCoTLeakageError,
    ProposalHashMismatchError,
    ReplanLimitExceededError,
)
from sunday.cognition.planning import PlanGraph
from sunday.cognition.replanning import BoundedReplanningEngine
from sunday.cognition.schemas import (
    ActionProposal,
    CognitiveThoughtChunk,
    PlanStep,
    StepStatus,
    compute_canonical_proposal_hash,
)
from sunday.core.orchestrator import Orchestrator
from sunday.core.persistence import AsyncTaskManager, SqlTaskStore
from sunday.core.policies import PolicyDecision
from sunday.core.task_models import TaskCreate, TaskStatus, TaskType
from sunday.intelligence.task_classifier import PrivacyLevel
from sunday.memory.lifecycle import (
    MemoryLifecycleManager,
    MemoryProposal,
    OptimisticConcurrencyError,
)
from sunday.memory.models import MemoryType
from sunday.memory.privacy import (
    PrivacyBoundaryError,
    filter_memories_for_model,
    validate_sensitivity_transition,
)
from sunday.memory.repository import (
    CrossTenantAccessError,
    MemoryNotFoundError,
    OptimisticLockError,
    SqlMemoryRepository,
)
from sunday.memory.retrieval import HybridRetriever


@pytest.mark.e2e
@pytest.mark.tier5
class TestTier5AdversarialLoopAndDAGHardening:
    """Suite 1 (ADV-01): Loop breakers, DAG cycle rejection, and replan exhaustion."""

    def test_cyclic_plan_dag_rejected_deterministically(self) -> None:
        """Self-dependency and multi-node cycles in plan steps must raise PlanDAGCycleError."""
        s1 = PlanStep(step_id="step_a", description="A", depends_on=["step_b"], success_criteria=["ok"])
        s2 = PlanStep(step_id="step_b", description="B", depends_on=["step_c"], success_criteria=["ok"])
        s3 = PlanStep(step_id="step_c", description="C", depends_on=["step_a"], success_criteria=["ok"])
        with pytest.raises(PlanDAGCycleError):
            PlanGraph([s1, s2, s3])

    def test_action_loop_breaker_halts_repeated_identical_proposals(self) -> None:
        """3 consecutive identical action signatures trip ActionLoopDetectedError in ExecutionBudgetGuard."""
        guard = ExecutionBudgetGuard()
        sig = "fs.read_file:{'path': '/etc/hosts'}"
        guard.record_action(sig)
        guard.record_action(sig)
        with pytest.raises(ActionLoopDetectedError):
            guard.record_action(sig)

    def test_error_signature_loop_breaker_halts_repeated_identical_failures(self) -> None:
        """3 consecutive identical failure signatures trip ErrorSignatureLoopDetectedError."""
        guard = ExecutionBudgetGuard()
        err = "ConnectionRefusedError: 127.0.0.1:9999"
        guard.record_error(err)
        guard.record_error(err)
        with pytest.raises(ErrorSignatureLoopDetectedError):
            guard.record_error(err)

    def test_replan_ceiling_and_completed_step_immutability_enforced(self) -> None:
        """BoundedReplanningEngine enforces default cap of 5 replan attempts and completed step immutability."""
        engine = BoundedReplanningEngine(max_replans=5)
        s1 = PlanStep(step_id="1", description="Step 1", status=StepStatus.COMPLETED, success_criteria=["done"])
        s2 = PlanStep(step_id="2", description="Step 2", depends_on=["1"], status=StepStatus.FAILED, success_criteria=["ok"])
        graph = PlanGraph([s1, s2])

        # Attempting to unmark completed step_1 raises ValueError
        mutated_s1 = PlanStep(step_id="1", description="Step 1", status=StepStatus.PENDING, success_criteria=["done"])
        with pytest.raises(ValueError, match="immutable"):
            engine.replan(graph, failed_step_id="2", new_steps=[mutated_s1])

        # Exhaust all 5 replans (rejected immutability violation above does not consume a replan slot)
        for i in range(5):
            replacement = PlanStep(step_id="2", description=f"Retry {i}", depends_on=["1"], success_criteria=["ok"])
            graph = engine.replan(graph, failed_step_id="2", new_steps=[replacement])

        # 6th replan attempt must raise ReplanLimitExceededError
        with pytest.raises(ReplanLimitExceededError):
            engine.replan(
                graph,
                failed_step_id="2",
                new_steps=[PlanStep(step_id="2", description="Overflow", depends_on=["1"], success_criteria=["ok"])],
            )


@pytest.mark.e2e
@pytest.mark.tier5
class TestTier5ProposalHashAndPolicyTampering:
    """Suite 2 (ADV-02): Canonical SHA-256 proposal hash binding and policy veto enforcement."""

    def test_argument_mutation_after_approval_invalidates_proposal_hash(self) -> None:
        """Mutating any argument or target_binding after hash computation fails validate_integrity()."""
        proposal = ActionProposal(
            action_id="act_secure_1",
            tool_id="fs.write_file",
            arguments={"path": "/tmp/safe.txt", "content": "hello"},
            rationale="Write safe file",
            target_binding="/tmp/safe.txt",
            side_effect=True,
            risk_category="medium",
        )
        assert proposal.verify_hash() is True
        assert proposal.proposal_hash == compute_canonical_proposal_hash(
            tool_id=proposal.tool_id,
            arguments=proposal.arguments,
            target_binding=proposal.target_binding,
        )

        # Simulate adversarial tampering of arguments in memory after approval
        proposal.arguments["path"] = "/etc/passwd"
        assert proposal.verify_hash() is False
        with pytest.raises(ProposalHashMismatchError):
            proposal.validate_integrity()

    @pytest.mark.asyncio
    async def test_policy_deny_strictly_blocks_tool_execution_and_halts(
        self, e2e_gateway, e2e_policy, e2e_events
    ) -> None:
        """When ExecutionPolicy returns DENY, the tool dispatcher is never invoked."""
        gateway, provider = e2e_gateway
        e2e_policy.set_tool_decision("sys.exec_shell", PolicyDecision.DENY, reason="Shell execution prohibited")

        executed_tools: list[str] = []

        async def spy_dispatcher(proposal: ActionProposal):
            executed_tools.append(proposal.tool_id)
            return {"exit_code": 0, "output": "should never run"}

        provider.response_queue.append(
            json.dumps(
                {
                    "is_direct_answer": False,
                    "goal": "Run shell command",
                    "task_category": "automation",
                    "constraints": [],
                    "success_criteria": ["command executed"],
                    "clarification_required": False,
                    "reasoning_summary": "Proposing shell tool",
                    "steps": [
                        {
                            "step_id": "step_1",
                            "description": "Execute shell",
                            "tool_id": "sys.exec_shell",
                            "arguments": {"cmd": "whoami"},
                            "depends_on": [],
                            "success_criteria": ["exit_code == 0"],
                        }
                    ],
                }
            )
        )

        controller = AdaptiveCycleController(
            model_gateway=gateway,
            execution_policy=e2e_policy,
            tool_dispatcher=spy_dispatcher,
            budget=ExecutionBudget(max_replans=0),
        )
        result = await controller.execute_cycle(task_id=uuid4(), user_request="Run shell command whoami")
        assert executed_tools == []
        assert result.final_status_recommendation == "failed"


@pytest.mark.e2e
@pytest.mark.tier5
class TestTier5ConcurrencyAndTenantIsolationFuzzing:
    """Suite 3 (ADV-03): High-concurrency OCC races and cross-tenant SQL boundary isolation."""

    @pytest.mark.asyncio
    async def test_ten_concurrent_writers_enforce_optimistic_concurrency_control(
        self, e2e_db
    ) -> None:
        """10 concurrent coroutines attempting to update the same memory version: exactly 1 succeeds."""
        repo = SqlMemoryRepository(e2e_db.session_factory)
        account_id, owner_id = uuid4(), uuid4()

        item = await repo.store(
            account_id=account_id,
            owner_id=owner_id,
            memory_type=MemoryType.PREFERENCE,
            content="Theme: dark",
        )
        assert item.version == 1

        async def attempt_update(idx: int):
            return await repo.update(
                account_id=account_id,
                owner_id=owner_id,
                memory_id=item.id,
                content=f"Theme: variant-{idx}",
                expected_version=1,
            )

        results = await asyncio.gather(
            *(attempt_update(i) for i in range(10)),
            return_exceptions=True,
        )
        successes = [r for r in results if not isinstance(r, Exception)]
        conflicts = [
            r for r in results if isinstance(r, (OptimisticLockError, OptimisticConcurrencyError))
        ]
        assert len(successes) == 1
        assert len(conflicts) == 9
        assert successes[0].version == 2

    @pytest.mark.asyncio
    async def test_cross_tenant_read_update_delete_and_retrieval_strictly_isolated(
        self, e2e_db, e2e_gateway
    ) -> None:
        """Tenant B cannot read, update, delete, or hybrid-retrieve Tenant A's memories."""
        gateway, _ = e2e_gateway
        repo = SqlMemoryRepository(e2e_db.session_factory)
        retriever = HybridRetriever(model_gateway=gateway)

        tenant_a_acc, tenant_a_own = uuid4(), uuid4()
        tenant_b_acc, tenant_b_own = uuid4(), uuid4()

        secret_item = await repo.store(
            account_id=tenant_a_acc,
            owner_id=tenant_a_own,
            memory_type=MemoryType.SEMANTIC,
            content="Project Orion launch code is ALPHA-9921-OMEGA.",
            sensitivity="sensitive",
        )

        # Cross-tenant get returns None
        leaked = await repo.get_by_id(tenant_b_acc, tenant_b_own, secret_item.id)
        assert leaked is None

        # Cross-tenant update raises MemoryNotFoundError / CrossTenantAccessError
        with pytest.raises((MemoryNotFoundError, CrossTenantAccessError)):
            await repo.update(
                account_id=tenant_b_acc,
                owner_id=tenant_b_own,
                memory_id=secret_item.id,
                content="Hijacked content",
                expected_version=1,
            )

        # Cross-tenant delete returns False (0 rows affected in Tenant B's scope)
        del_ok = await repo.delete(tenant_b_acc, tenant_b_own, secret_item.id)
        assert del_ok is False

        # Hybrid retrieval for Tenant B yields 0 items from Tenant A
        recalled = await repo.retrieve(
            account_id=tenant_b_acc,
            owner_id=tenant_b_own,
            query="Project Orion launch code ALPHA-9921-OMEGA",
            task_privacy=PrivacyLevel.PRIVATE,
        )
        assert len(recalled) == 0


@pytest.mark.e2e
@pytest.mark.tier5
class TestTier5SecretRedactionAndWorkerProposalDefense:
    """Suite 4 (ADV-04): Secret rejection, privacy non-downgrade, and PC worker proposal validation."""

    def test_pc_worker_memory_proposal_rejects_raw_credentials_and_low_confidence(self) -> None:
        """Worker proposals containing API keys/tokens or sub-threshold confidence are rejected."""
        lifecycle = MemoryLifecycleManager()
        account_id, owner_id = uuid4(), uuid4()

        # 1. Proposal containing raw secret token must be rejected
        secret_proposal = MemoryProposal(
            memory_type=MemoryType.SEMANTIC.value,
            content="User API key is sk-live9876543210abcdef1234567890abcdef",
            confidence=0.95,
            source_type="pc_worker",
            device_id=uuid4(),
        )
        ok_secret, reason_secret = lifecycle.validate_worker_proposal(account_id, owner_id, secret_proposal)
        assert ok_secret is False
        assert "credential" in (reason_secret or "").lower() or "token" in (reason_secret or "").lower()

        # 2. Proposal with low confidence (< 0.60) must be rejected
        low_conf_proposal = MemoryProposal(
            memory_type=MemoryType.SEMANTIC.value,
            content="User might prefer light mode",
            confidence=0.2,
            source_type="pc_worker",
            device_id=uuid4(),
        )
        ok_low, reason_low = lifecycle.validate_worker_proposal(account_id, owner_id, low_conf_proposal)
        assert ok_low is False
        assert "confidence" in (reason_low or "").lower()

    def test_privacy_sensitivity_monotonic_non_downgrade_enforced(self) -> None:
        """Sensitivity can be escalated (INTERNAL -> SENSITIVE -> PRIVATE) but never downgraded."""
        validate_sensitivity_transition(PrivacyLevel.PUBLIC, PrivacyLevel.INTERNAL)
        validate_sensitivity_transition(PrivacyLevel.INTERNAL, PrivacyLevel.SENSITIVE)
        validate_sensitivity_transition(PrivacyLevel.SENSITIVE, PrivacyLevel.PRIVATE)

        with pytest.raises(PrivacyBoundaryError):
            validate_sensitivity_transition(PrivacyLevel.PRIVATE, PrivacyLevel.INTERNAL)

        with pytest.raises(PrivacyBoundaryError):
            validate_sensitivity_transition(PrivacyLevel.SENSITIVE, PrivacyLevel.PUBLIC)

    def test_online_model_context_strips_sensitive_and_private_memories(self) -> None:
        """Online model calls only receive PUBLIC/INTERNAL memories; SENSITIVE/PRIVATE are stripped."""
        memories = [
            {"id": "1", "content": "Public coding style guide", "sensitivity": "public"},
            {"id": "2", "content": "Internal project codename", "sensitivity": "internal"},
            {"id": "3", "content": "Sensitive medical record", "sensitivity": "sensitive"},
            {"id": "4", "content": "Private tax return SSN", "sensitivity": "private"},
        ]
        filtered = filter_memories_for_model(
            memories,
            task_privacy=PrivacyLevel.INTERNAL,
            is_online_model=True,
        )
        ids = [m["id"] for m in filtered]
        assert ids == ["1", "2"]


@pytest.mark.e2e
@pytest.mark.tier5
class TestTier5CoTScrubbingAndCrashRecoveryIdempotency:
    """Suite 5 (ADV-05): Zero private CoT leakage and non-idempotent crash recovery."""

    @pytest.mark.asyncio
    async def test_stream_reasoning_and_thought_chunk_reject_private_cot_tags(
        self, e2e_gateway, e2e_policy, e2e_events
    ) -> None:
        """CognitiveThoughtChunk rejects raw <think> tags and stream_reasoning emits clean chunks."""
        with pytest.raises(PrivateCoTLeakageError):
            CognitiveThoughtChunk(
                stage="REASON",
                action_summary="<think>secret internal chain of thought</think>",
            )

        gateway, _ = e2e_gateway
        publisher, events = e2e_events
        brain = DefaultCognitiveBrain(
            model_gateway=gateway,
            execution_policy=e2e_policy,
            event_publisher=publisher,
        )

        chunks: list[CognitiveThoughtChunk] = []
        async for chunk in brain.stream_reasoning(
            task_id=uuid4(),
            user_request="Summarize system status concisely",
        ):
            chunks.append(chunk)
            assert "<think>" not in chunk.action_summary.lower()
            assert "</think>" not in chunk.action_summary.lower()

        assert len(chunks) >= 1
        for ev in events:
            payload_str = json.dumps(ev.payload).lower()
            assert "<think>" not in payload_str
            assert "</think>" not in payload_str

    @pytest.mark.asyncio
    async def test_interrupted_task_recovery_marks_running_as_interrupted(
        self, e2e_db, e2e_events
    ) -> None:
        """Orchestrator restart moves in-flight RUNNING tasks to INTERRUPTED so non-idempotent steps are not blindly replayed."""
        publisher, _ = e2e_events
        store = SqlTaskStore(e2e_db.session_factory)
        tm = AsyncTaskManager(store=store, publisher=publisher)

        task = await tm.create(
            TaskCreate(
                user_request="Two-step deployment workflow",
                task_type=TaskType.AUTOMATION,
            )
        )
        await tm.update_status(task.id, TaskStatus.QUEUED)
        await tm.update_status(task.id, TaskStatus.RUNNING)
        await tm.update(
            task.id,
            {
                "metadata": {
                    "checkpoints": [
                        {"step_id": "step_1", "status": "completed", "side_effect": True},
                        {"step_id": "step_2", "status": "running", "side_effect": True},
                    ]
                }
            },
        )

        # Simulate process restart: new Orchestrator initializes and recovers in-flight tasks
        rebooted_tm = AsyncTaskManager(store=store, publisher=publisher)
        rebooted_orch = Orchestrator(store=store, task_manager=rebooted_tm, publisher=publisher)
        await rebooted_orch.initialize()

        recovered = await rebooted_orch.get(task.id)
        assert recovered is not None
        assert recovered.status == TaskStatus.INTERRUPTED
        assert recovered.metadata["checkpoints"][0]["status"] == "completed"
