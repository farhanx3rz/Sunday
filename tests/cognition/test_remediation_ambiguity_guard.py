"""Targeted remediation tests for fast-path destructive ambiguity guard (Item A)."""

from __future__ import annotations

import time
import uuid
from types import SimpleNamespace
import pytest

from sunday.cognition.cycle import AdaptiveCycleController


@pytest.mark.asyncio
async def test_ambiguous_destructive_fast_path_under_250ms(monkeypatch):
    cycle = AdaptiveCycleController()

    async def _fail_if_planned(*args, **kwargs):
        raise AssertionError("_generate_fused_plan should not run before destructive ambiguity fast-path guard")

    monkeypatch.setattr(cycle, "_generate_fused_plan", _fail_if_planned)

    t0 = time.perf_counter()
    res = await cycle.execute_cycle(
        task_id=uuid.uuid4(),
        user_request="Clean up everything and delete all old things.",
        context={"operating_mode": "local", "autonomy_mode": "restricted"},
    )
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert res.final_status_recommendation == "waiting_approval"
    assert "ambiguous" in res.summary.lower()
    assert res.total_model_calls == 0
    assert elapsed_ms < 250.0


@pytest.mark.asyncio
async def test_informational_or_targeted_deletion_not_falsely_blocked(monkeypatch):
    """Questions discussing deletion must reach normal planning rather than halting at the fast-path guard."""
    cycle = AdaptiveCycleController()
    planned = False

    async def _mock_fused_plan(*args, **kwargs):
        nonlocal planned
        planned = True
        return SimpleNamespace(
            goal_summary="Explain SQL DELETE",
            is_direct_answer=True,
            direct_answer="SQL DELETE removes rows matching a WHERE clause.",
            clarification_required=False,
            clarification_reason=None,
            plan_parse_failed=False,
            steps=[],
            selected_provider="mock",
            selected_model="mock",
        )

    monkeypatch.setattr(cycle, "_generate_fused_plan", _mock_fused_plan)

    res = await cycle.execute_cycle(
        task_id=uuid.uuid4(),
        user_request="How does delete all work in SQL databases?",
        context={"operating_mode": "local", "autonomy_mode": "restricted"},
    )
    assert planned is True
    assert "DELETE" in res.summary
