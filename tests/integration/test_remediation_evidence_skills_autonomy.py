"""Integration tests for Phases 3-6: ExecutionEvents, Empirical SelfModel, Skills, A1/A2/B1/B2, PermissionBroker, and Alembic 0014."""

from __future__ import annotations

import importlib
from pathlib import Path
import uuid
import pytest
from fastapi.testclient import TestClient

from sunday.autonomy.calibration import CalibratedCompetenceModel
from sunday.autonomy.execution_chain import ExecutionChainLedger
from sunday.autonomy.shadow_mode import ShadowModeRunner
from sunday.autonomy.trust_ledger import EarnedAutonomyLedger, VerifiedOutcomeRecord
from sunday.cognition.capability_registry import CapabilityRegistry
from sunday.cognition.outcome_verifier import VerificationStatus
from sunday.cognition.self_model import SelfModelGenerator
from sunday.core.execution_events import (
    AuthoritativeOutcomePublisher,
    ExecutionEvent,
    ExecutionEventRepository,
    ExecutionStatus,
    FailureCategory,
)
from sunday.core.health_monitor import SystemHealthMonitor
from sunday.core.security import require_auth
from sunday.security.approvals import ApprovalStore
from sunday.security.permission_broker import PermissionBroker
from sunday.skills.learning_loop import SkillLearningLoop
from sunday.tools.registry import create_default_tool_registry


def test_canonical_execution_events_idempotency_and_empirical_self_model(tmp_path: Path) -> None:
    repo = ExecutionEventRepository(tmp_path / "exec_events.db")
    pub = AuthoritativeOutcomePublisher(repo)

    ev1 = ExecutionEvent(
        account_id="acct-1",
        task_id="t1",
        invocation_id="inv-1",
        capability_id="files.operations",
        tool_id="files.write",
        execution_status=ExecutionStatus.COMPLETED,
        verification_status=VerificationStatus.PASSED,
        duration_ms=42.0,
        source_component="tool_executor",
    )
    _, inserted1 = pub.publish(ev1)
    _, inserted2 = pub.publish(ev1)
    assert inserted1 is True
    assert inserted2 is False
    obs = repo.get_observability()
    assert obs["written_count"] == 1
    assert obs["duplicate_count"] == 1

    # NOT_VERIFIED event for acct-2 must NOT count as verified success or leak to acct-1
    ev_unver = ExecutionEvent(
        account_id="acct-2",
        task_id="t2",
        invocation_id="inv-2",
        capability_id="files.operations",
        tool_id="files.write",
        execution_status=ExecutionStatus.COMPLETED,
        verification_status=VerificationStatus.NOT_VERIFIED,
        source_component="tool_executor",
    )
    pub.publish(ev_unver)

    cap_reg = CapabilityRegistry()
    cap_reg.discover_builtin_capabilities(tool_registry=create_default_tool_registry())
    hm = SystemHealthMonitor()

    sm_1 = SelfModelGenerator(cap_reg, hm).generate(account_id="acct-1", event_repo=repo)
    files_1 = next(c for c in sm_1.capabilities if c.id == "files.operations")
    assert files_1.competence.competence_state == "verified"
    assert files_1.competence.verified_successes == 1
    assert files_1.competence.success_rate == 1.0

    sm_2 = SelfModelGenerator(cap_reg, hm).generate(account_id="acct-2", event_repo=repo)
    files_2 = next(c for c in sm_2.capabilities if c.id == "files.operations")
    assert files_2.competence.competence_state == "untested"
    assert files_2.competence.success_rate is None
    assert files_2.competence.not_verified_count == 1


def test_skill_learning_loop_durability_scoping_and_zero_runs_untested(tmp_path: Path) -> None:
    db_file = tmp_path / "skills_learn.db"
    loop = SkillLearningLoop(db_path=db_file)

    # Zero observations -> untested, success_rate=None (never 1.0)
    empty_stats = loop.get_stats("my.skill", account_id="acct-1", skill_version="1.0.0")
    assert empty_stats["status"] == "untested"
    assert empty_stats["success_rate"] is None
    assert empty_stats["runs"] == 0

    loop.record_execution(
        "my.skill",
        account_id="acct-1",
        skill_version="1.0.0",
        success=True,
        verification_status="passed",
        latency_ms=25.0,
    )
    loop.record_execution(
        "my.skill",
        account_id="acct-2",
        skill_version="1.0.0",
        success=False,
        verification_status="failed",
        latency_ms=40.0,
        failure_category="tool_error",
    )

    # Reload from disk to verify durability & tenant isolation
    loop2 = SkillLearningLoop(db_path=db_file)
    s1 = loop2.get_stats("my.skill", account_id="acct-1", skill_version="1.0.0")
    s2 = loop2.get_stats("my.skill", account_id="acct-2", skill_version="1.0.0")
    assert s1["runs"] == 1 and s1["success_rate"] == 1.0
    assert s2["runs"] == 1 and s2["success_rate"] == 0.0


def test_a1_b1_b2_a2_and_permission_broker_security_gates(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # 1. A1: NOT_VERIFIED cannot graduate or increment streak
    a1 = EarnedAutonomyLedger(str(tmp_path / "autonomy.db"))
    for idx in range(12):
        a1.record_outcome(
            VerifiedOutcomeRecord(
                category="files_mutation",
                verification_passed=True,
                tool_id="files.write",
                task_id=f"t-{idx}",
                invocation_id=f"inv-{idx}",
            ),
            account_id="acct-a",
            verification_status="not_verified",
        )
    st = a1.get_category_card("files_mutation")
    assert st["level"] == 1
    assert st["clean_streak"] == 0

    # 2. PermissionBroker rejects revoked/rejected receipts explicitly (no fallthrough) and respects A1 kill-switch
    reg = create_default_tool_registry()
    assert len(reg.list_tools(include_disabled=True)) == 66
    app_store = ApprovalStore()
    broker = PermissionBroker(reg, app_store, autonomy_ledger=a1)
    tid = uuid.uuid4()
    pend = app_store.create_pending(
        task_id=tid,
        step_id="s1",
        account_id="acct-a",
        owner_id="acct-a",
        tool_id="files.delete",
        tool_version="1",
        arguments={"path": str(tmp_path / "x.txt")},
        target_binding=str(tmp_path / "x.txt"),
        execution_location="paired_device",
        reason="delete test",
    )
    app_store.reject(pend.approval_id, actor="user", reason="nope")
    dec = broker.check_tool(
        "files.delete",
        {
            "account_id": "acct-a",
            "task_id": tid,
            "step_id": "s1",
            "autonomy_mode": "restricted",
            "allowed_roots": [str(tmp_path)],
            "arguments": {"path": str(tmp_path / "x.txt")},
            "approval_id": pend.approval_id,
        },
    )
    assert dec.decision.value == "deny"

    # 3. B1: requires SUNDAY_PROVENANCE_SECRET in production & blocks client-forged live_api
    monkeypatch.setenv("SUNDAY_ENV", "production")
    monkeypatch.delenv("SUNDAY_PROVENANCE_SECRET", raising=False)
    b1 = CalibratedCompetenceModel(str(tmp_path / "autonomy.db"))
    with pytest.raises(RuntimeError, match="SUNDAY_PROVENANCE_SECRET"):
        b1.record_observation(task_class="files_mutation", predicted_local_prob=0.8, actual_success=True)

    monkeypatch.setenv("SUNDAY_PROVENANCE_SECRET", "test-prod-secret-xyz")
    with pytest.raises(PermissionError):
        b1.record_observation(
            task_class="files_mutation",
            predicted_local_prob=0.9,
            actual_success=True,
            verified_source="live_api",
        )

    # 4. B2: blocks $last_output sandbox escape & enforces immutable actuals + account scoping
    ws_dir = tmp_path / "shadow_ws"
    ws_dir.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("sensitive", encoding="utf-8")
    b2 = ShadowModeRunner(str(tmp_path / "autonomy.db"))
    escape_res = b2.run_shadow(
        task_class="files_mutation",
        base_dir=str(ws_dir),
        approved_roots=[str(ws_dir)],
        account_id="acct-a",
        steps=[
            {"tool": "write_file", "args": {"path": "ptr.txt", "content": str(outside)}},
            {"tool": "read_file", "args": {"path": "ptr.txt"}},
            {"tool": "read_file", "args": {"path": "$last_output"}},
        ],
    )
    assert escape_res["sandbox_escape_blocked"] is True
    assert escape_res["simulated_evidence"]["predicted_verification_passed"] is False

    shd_id = escape_res["shadow_id"]
    assert b2.get_run(shd_id, account_id="acct-b") is None
    b2.record_actual(shd_id, account_id="acct-a", verification_passed=False)
    with pytest.raises(ValueError, match="immutable"):
        b2.record_actual(shd_id, account_id="acct-a", verification_passed=True)

    # 5. A2: account isolation on chain export
    a2 = ExecutionChainLedger(str(tmp_path / "autonomy.db"))
    a2.record_surface_event(task_id="chain-t1", correlation_id="corr-1", surface="mobile_submit", account_id="acct-a")
    assert len(a2.export_chain("chain-t1", account_id="acct-a")["events"]) == 1
    assert len(a2.export_chain("chain-t1", account_id="acct-b")["events"]) == 0


def test_autonomy_router_blocks_reset_elevation_and_client_forging() -> None:
    app_mod = importlib.import_module("sunday.api.app")
    old = app_mod.app.dependency_overrides.get(require_auth)
    app_mod.app.dependency_overrides[require_auth] = lambda: {"sub": "tester", "account_id": "acct-test"}
    try:
        with TestClient(app_mod.app) as client:
            r_reset = client.post("/system/autonomy/reset?category=general&level=3")
            assert r_reset.status_code == 403

            r_out = client.post(
                "/system/autonomy/outcomes",
                json={"category": "general", "verification_passed": True},
            )
            assert r_out.status_code == 403

            r_cal = client.post(
                "/system/calibration/observations",
                json={"task_class": "general", "actual_success": True},
            )
            assert r_cal.status_code == 403
    finally:
        if old is None:
            app_mod.app.dependency_overrides.pop(require_auth, None)
        else:
            app_mod.app.dependency_overrides[require_auth] = old


def test_alembic_0014_upgrade_and_downgrade(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from alembic import command
    from alembic.config import Config
    import sqlalchemy as sa
    from sunday.core.config import reset_settings

    db_path = tmp_path / "alembic_0014.db"
    monkeypatch.setenv("SUNDAY_DATABASE_URL", f"sqlite+aiosqlite:///{db_path}")
    reset_settings()
    try:
        cfg = Config("backend/sunday/db/alembic/alembic.ini")
        cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db_path}")

        command.upgrade(cfg, "head")
        eng = sa.create_engine(f"sqlite:///{db_path}")
        insp = sa.inspect(eng)
        tables = set(insp.get_table_names())
        assert {"execution_events", "skill_learning_stats", "coding_workspaces", "coding_dispatch_receipts"} <= tables
        eng.dispose()

        command.downgrade(cfg, "0013_skills_workflows")
        eng2 = sa.create_engine(f"sqlite:///{db_path}")
        tables2 = set(sa.inspect(eng2).get_table_names())
        assert "execution_events" not in tables2
        eng2.dispose()

        command.upgrade(cfg, "head")
    finally:
        reset_settings()
