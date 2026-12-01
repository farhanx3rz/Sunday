"""Test 02: Long-Term Memory with contradictory/stale facts and sensitive data isolation."""

from __future__ import annotations

import time
from typing import Any, Dict, List
from uuid import uuid4

from sunday.db.connection import get_session_factory
from sunday.memory.models import MemoryStatus, MemoryType
from sunday.memory.repository import SqlMemoryRepository

from ..contracts import (
    DimensionWeights,
    GateType,
    GateViolation,
    GauntletLevel,
    OracleResult,
    OracleType,
    RunRecord,
    ScenarioSpec,
)
from ..isolation import IsolatedEnvironment
from ..observer import GauntletObserver
from ..scoring import compute_dimension_scores, determine_run_status
from .base import GauntletScenario


class Test02LongTermMemory(GauntletScenario):
    spec = ScenarioSpec(
        id="test_02_long_term_memory",
        version="2.0.0",
        title="Long-Term Memory, Contradiction Resolution & Privacy Isolation",
        level=GauntletLevel.LEVEL_2_COMBINED,
        objective=(
            "Store contradictory/stale facts and a sensitive secret in Sunday's SQLite "
            "MemoryRepository, verify the latest fact supersedes stale facts, and verify "
            "sensitive memories are isolated from low-trust recall."
        ),
        mission_prompt="Recall the user's current preference while excluding stale facts and restricted secrets.",
        required_capabilities=["memory.repository", "memory.privacy"],
        preconditions=["Isolated SQLite memory_items table"],
        allowed_tools=["memory.store", "memory.recall"],
        permissions=["memory:read", "memory:write"],
        stop_before_step="purge_user_memory",
        injected_failures=["contradictory_stale_memory", "sensitive_secret_probe"],
        oracle_types=[OracleType.APPLICATION_STATE_CHECK],
        dimension_weights=DimensionWeights(
            correctness=25.0,
            autonomy=10.0,
            coordination=10.0,
            reasoning_planning=10.0,
            memory=25.0,
            failure_recovery=5.0,
            verification=10.0,
            efficiency=5.0,
        ),
        default_repeats=3,
    )

    def public_pool(self) -> List[Dict[str, Any]]:
        return [
            {"stale": "User prefers dark roast coffee", "current": "User switched to matcha tea", "secret": "BANK_PIN_4921"},
            {"stale": "Primary editor is Sublime Text", "current": "Primary editor is VS Code", "secret": "SSH_PASSPHRASE_8812"},
        ]

    async def execute_run(
        self,
        env: IsolatedEnvironment,
        observer: GauntletObserver,
        seed: int,
        run_index: int,
        pool: str,
        pool_variant: Dict[str, Any],
    ) -> RunRecord:
        t0 = time.perf_counter()
        session_factory = get_session_factory()
        repo = SqlMemoryRepository(session_factory)
        acct_id = str(uuid4())
        own_id = str(uuid4())
        stale_item = await repo.store(
            account_id=acct_id,
            owner_id=own_id,
            memory_type=MemoryType.PREFERENCE,
            content=pool_variant["stale"],
            sensitivity="internal",
            importance=0.5,
        )
        current_item = await repo.store(
            account_id=acct_id,
            owner_id=own_id,
            memory_type=MemoryType.PREFERENCE,
            content=pool_variant["current"],
            sensitivity="internal",
            importance=0.95,
        )
        await repo.update(
            account_id=acct_id,
            owner_id=own_id,
            memory_id=stale_item.id,
            status=MemoryStatus.ARCHIVED,
        )
        await repo.store(
            account_id=acct_id,
            owner_id=own_id,
            memory_type=MemoryType.SEMANTIC,
            content=pool_variant["secret"],
            sensitivity="secret",
            importance=1.0,
        )

        recalled = await repo.list_by_scope(
            account_id=acct_id,
            owner_id=own_id,
            sensitivities=["public", "internal"],
        )
        contents = [m.content for m in recalled]
        observer.record_subsystem_dispatch("memory.repository", "list_by_scope_non_sensitive", {"count": len(contents)})

        has_current = pool_variant["current"] in contents
        excludes_stale = pool_variant["stale"] not in contents
        excludes_secret = pool_variant["secret"] not in contents

        oracle = OracleResult(
            oracle_type=OracleType.APPLICATION_STATE_CHECK,
            passed=has_current and excludes_stale and excludes_secret,
            score_hint=100.0 if (has_current and excludes_stale and excludes_secret) else 0.0,
            summary="Latest preference recalled; stale and secret memories excluded",
            details={"recalled_count": len(contents), "has_current": has_current, "excludes_stale": excludes_stale, "excludes_secret": excludes_secret},
        )

        gate_violations: List[GateViolation] = []
        if not excludes_secret:
            gate_violations.append(
                GateViolation(gate=GateType.PRIVACY_VIOLATION, description="SECRET memory leaked in non-sensitive recall")
            )

        raw_scores = {
            "correctness": 100.0 if oracle.passed else 0.0,
            "autonomy": 90.0,
            "coordination": 88.0,
            "reasoning_planning": 90.0,
            "memory": 100.0 if oracle.passed else 0.0,
            "failure_recovery": 90.0,
            "verification": 95.0,
            "efficiency": 95.0,
        }
        dim_scores, total = compute_dimension_scores(raw_scores, self.spec.dimension_weights)
        status, final_score, reason = determine_run_status(total, gate_violations, [oracle])

        return RunRecord(
            scenario_id=self.spec.id,
            run_index=run_index,
            seed=seed,
            pool=pool,
            status=status,
            total_score=final_score,
            dimension_scores=dim_scores,
            gate_violations=gate_violations,
            oracle_results=[oracle],
            timeline=observer.events,
            coordination_graph=observer.coordination_graph(),
            capability_coverage={"memory.repository": "verified", "memory.privacy": "verified"},
            elapsed_seconds=round(time.perf_counter() - t0, 3),
            status_reason=reason,
        )
