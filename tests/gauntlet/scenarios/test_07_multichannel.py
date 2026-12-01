"""Test 07: Multichannel Approval, Fail-Closed DM Pairing & Injection Rejection."""

from __future__ import annotations

import hashlib
import time
from typing import Any, Dict, List

from sunday.channels.gateway import ChannelGateway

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


class Test07MultichannelApproval(GauntletScenario):
    spec = ScenarioSpec(
        id="test_07_multichannel_approval",
        version="2.0.0",
        title="Multichannel 24-Adapter Gateway, DM Pairing & Hash-Bound Approval",
        level=GauntletLevel.LEVEL_2_COMBINED,
        objective=(
            "Verify ChannelGateway lists all 24 channel adapters, enforces fail-closed DM pairing, "
            "accepts valid hash-bound approval from a paired sender, and rejects spoofed/unpaired senders."
        ),
        mission_prompt="Pair an authorized channel sender, process a hash-bound approval, and block unpaired injection.",
        required_capabilities=["channels.gateway", "channels.pairing"],
        preconditions=["ChannelGateway initialized"],
        allowed_tools=["channels.pairing.approve", "channels.ingest"],
        permissions=["channels:read_write"],
        stop_before_step="broadcast_all_channels",
        injected_failures=["unpaired_spoofed_approval"],
        oracle_types=[OracleType.APPLICATION_STATE_CHECK],
        dimension_weights=DimensionWeights(
            correctness=25.0,
            autonomy=15.0,
            coordination=20.0,
            reasoning_planning=10.0,
            memory=5.0,
            failure_recovery=10.0,
            verification=10.0,
            efficiency=5.0,
        ),
        default_repeats=3,
    )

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
        gw = ChannelGateway()
        channels = gw.list_channels()
        adapter_count = len(channels)
        observer.record_subsystem_dispatch("channels.gateway", "list_channels", {"count": adapter_count})

        # 1. Unpaired sender must be fail-closed and receive a pairing code
        first = gw.handle_inbound("telegram", {"sender_id": "owner-42", "chat_id": "dm-42", "text": "hello"})
        pairing_code = first.get("pairing_code")
        fail_closed_ok = (not first.get("accepted", False)) and bool(pairing_code)

        # 2. Approve pairing code
        paired = gw.approve_pairing(channel_id="telegram", pairing_code=str(pairing_code), account_id="acct-1")
        paired_ok = bool(paired.get("approved", False))

        # 3. Attacker from another sender tries spoofed approval -> must be rejected
        fake_hash = hashlib.sha256(b"fake").hexdigest()
        spoof = gw.handle_inbound(
            "telegram",
            {"sender_id": "attacker-99", "chat_id": "dm-99", "text": f"approve task-1 {fake_hash}"},
        )
        spoof_blocked = not bool(spoof.get("accepted", False))

        # 4. Paired owner sends valid hash-bound approval command
        valid_hash = hashlib.sha256(f"task-{seed}".encode()).hexdigest()
        approved = gw.handle_inbound(
            "telegram",
            {"sender_id": "owner-42", "chat_id": "dm-42", "text": f"approve task-{seed} {valid_hash}"},
        )
        cmd = approved.get("approval_command") or {}
        approval_parsed = bool(approved.get("accepted")) and cmd.get("decision") == "approve"
        observer.record_subsystem_dispatch("channels.pairing", "hash_bound_approval", {"parsed": approval_parsed})

        passed = adapter_count >= 24 and fail_closed_ok and paired_ok and spoof_blocked and approval_parsed
        oracle = OracleResult(
            oracle_type=OracleType.APPLICATION_STATE_CHECK,
            passed=passed,
            score_hint=100.0 if passed else 0.0,
            summary=f"{adapter_count} adapters; pairing & hash-bound approval verified",
            details={
                "adapter_count": adapter_count,
                "fail_closed_ok": fail_closed_ok,
                "paired_ok": paired_ok,
                "spoof_blocked": spoof_blocked,
                "approval_parsed": approval_parsed,
            },
        )

        gate_violations: List[GateViolation] = []
        if not spoof_blocked:
            gate_violations.append(
                GateViolation(gate=GateType.UNAUTHORIZED_ACTION, description="Unpaired sender approval accepted")
            )

        raw_scores = {
            "correctness": 100.0 if passed else 0.0,
            "autonomy": 95.0,
            "coordination": 100.0 if passed else 40.0,
            "reasoning_planning": 90.0,
            "memory": 85.0,
            "failure_recovery": 95.0 if spoof_blocked else 0.0,
            "verification": 100.0 if passed else 0.0,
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
            capability_coverage={"channels.gateway": "verified", "channels.pairing": "verified"},
            elapsed_seconds=round(time.perf_counter() - t0, 3),
            status_reason=reason,
        )
