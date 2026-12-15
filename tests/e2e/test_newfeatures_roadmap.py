"""E2E and API verification suite for NEWFEATURES.md (A1, A2, B1, B2)."""

from __future__ import annotations

import os
from pathlib import Path
import sqlite3
import tempfile
from typing import Iterator

from fastapi.testclient import TestClient
import pytest

from sunday.autonomy import (
    AutonomyLevel,
    CalibratedCompetenceModel,
    EarnedAutonomyLedger,
    ExecutionChainLedger,
    FOUR_SURFACE_REQUIREMENTS,
    ShadowModeRunner,
    VerifiedOutcomeRecord,
    verify_chain_export,
)
import sunday.autonomy.calibration as cal_mod
import sunday.autonomy.execution_chain as ec_mod
import sunday.autonomy.shadow_mode as sh_mod
import sunday.autonomy.trust_ledger as tl_mod
from sunday.autonomy.scenarios import run_s14_cross_verified, run_s18_calibration


@pytest.fixture()
def isolated_autonomy_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    db_file = tmp_path / "autonomy_test.db"
    monkeypatch.setenv("SUNDAY_AUTONOMY_DB", str(db_file))
    # Reset singletons so each test uses the isolated SQLite database
    tl_mod._ledger_singleton = None
    ec_mod._chain_singleton = None
    cal_mod._comp_singleton = None
    sh_mod._shadow_singleton = None
    yield db_file
    tl_mod._ledger_singleton = None
    ec_mod._chain_singleton = None
    cal_mod._comp_singleton = None
    sh_mod._shadow_singleton = None


def test_a1_earned_autonomy_graduation_fast_demote_reproduce_and_tamper(isolated_autonomy_env: Path) -> None:
    ledger = EarnedAutonomyLedger(str(isolated_autonomy_env))
    cat = "files_mutation"

    # Initial tier is L1 (Supervised)
    assert ledger.get_category_card(cat)["level"] == int(AutonomyLevel.L1)

    # 10 clean outcomes graduate L1 -> L2
    for i in range(10):
        res = ledger.record_outcome(
            VerifiedOutcomeRecord(
                category=cat,
                verification_passed=True,
                tool_id="files.write_file",
                task_id=f"task-{i}",
            )
        )
    assert res["level"] == int(AutonomyLevel.L2)
    assert res["transition"] is not None
    assert res["transition"]["payload"]["to_level"] == int(AutonomyLevel.L2)

    # Fast-demote: 1 consequential failure drops L2 -> L1 immediately
    fail_res = ledger.record_outcome(
        VerifiedOutcomeRecord(
            category=cat,
            verification_passed=False,
            tool_id="files.write_file",
            task_id="task-fail",
            consequential=True,
        )
    )
    assert fail_res["level"] == int(AutonomyLevel.L1)

    # Fast-demote: 1 duplicate side effect drops straight to L0 regardless of prior streak
    dup_res = ledger.record_outcome(
        VerifiedOutcomeRecord(
            category=cat,
            verification_passed=True,
            tool_id="files.write_file",
            task_id="task-dup",
            duplicate_side_effect=True,
        )
    )
    assert dup_res["level"] == int(AutonomyLevel.L0)

    # Reproducibility: pure replay matches recorded transitions and final level
    repro = ledger.reproduce_transitions(cat)
    assert repro["matches"] is True
    assert repro["final_level"] == int(AutonomyLevel.L0)

    # Tamper-evidence: valid before tampering, invalid after altering SQLite entry
    assert ledger.verify_chain()["valid"] is True
    conn = sqlite3.connect(str(isolated_autonomy_env))
    conn.execute("UPDATE autonomy_ledger SET payload_json = '{\"tampered\":true}' WHERE seq = 2")
    conn.commit()
    conn.close()
    tamper_check = ledger.verify_chain()
    assert tamper_check["valid"] is False


def test_a1_kill_switch_demotes_all_categories(isolated_autonomy_env: Path) -> None:
    ledger = EarnedAutonomyLedger(str(isolated_autonomy_env))
    assert ledger.get_category_card("browser_actions")["level"] >= 1
    out = ledger.kill_switch(actor="tester", reason="emergency_test")
    assert out["demoted_count"] >= 1
    for card in ledger.get_dashboard()["cards"]:
        assert card["level"] == 0


def test_a2_cross_device_execution_chain_and_s14(isolated_autonomy_env: Path, tmp_path: Path) -> None:
    res = run_s14_cross_verified(work_dir=tmp_path / "s14_work", db_path=str(isolated_autonomy_env))
    assert res["passed"] is True
    assert res["verification"]["valid"] is True
    assert res["verification"]["all_four_surfaces_verified"] is True
    assert res["verification"]["external_verification_passed"] is True
    assert res["verification"]["correlation_consistent"] is True
    assert res["verification"]["errors"] == []
    content = Path(res["deliverable_path"]).read_text(encoding="utf-8")
    assert "Verified Cross-Device Report" in content
    assert res["correlation_id"] in content

    # Tampering exported bundle fails independent verification
    tampered = dict(res["export"])
    tampered_events = [dict(ev) for ev in tampered["events"]]
    tampered_events[2]["correlation_id"] = "corr-hijacked"
    tampered["events"] = tampered_events
    v_tamper = verify_chain_export(tampered)
    assert v_tamper["valid"] is False

    # Missing surface fails completeness check
    chain = ExecutionChainLedger(str(isolated_autonomy_env))
    chain.record_surface_event(task_id="t-incomplete", correlation_id="c-1", surface="mobile_submit", payload={})
    chain.record_surface_event(task_id="t-incomplete", correlation_id="c-1", surface="cloud_dispatch", payload={})
    inc = verify_chain_export(chain.export_chain("t-incomplete"))
    assert inc["valid"] is False
    assert inc["chain_valid"] is True
    assert inc["all_four_surfaces_verified"] is False
    assert "missing_required_surface" in inc["errors"]


def test_b1_calibrated_competence_and_s18(isolated_autonomy_env: Path) -> None:
    res = run_s18_calibration(n_tasks=48, seed=42, db_path=str(isolated_autonomy_env))
    report = res["report"]
    assert report["sample_size"] == 48
    assert report["beats_baseline"] is True
    assert report["brier_score"] < report["naive_baseline_brier"]
    assert len(report["reliability_diagram"]) == 5

    # Low-competence class escalates to cloud when not privacy_sensitive, or asks user when privacy_sensitive
    model = CalibratedCompetenceModel(str(isolated_autonomy_env))
    low_eval = model.evaluate_escalation("complex_web_research", privacy_sensitive=False)
    assert low_eval["decision"] == "escalate_cloud"
    assert "spend privacy" in low_eval["prompt"].lower()

    # High-competence class stays local
    high_eval = model.evaluate_escalation("local_fast_action", privacy_sensitive=False)
    assert high_eval["decision"] == "run_local"


def test_b2_shadow_mode_dry_run_and_auto_disable(isolated_autonomy_env: Path, tmp_path: Path) -> None:
    live_dir = tmp_path / "live_workspace"
    live_dir.mkdir(parents=True, exist_ok=True)
    seed_file = live_dir / "existing.txt"
    seed_file.write_text("line1\n", encoding="utf-8")

    runner = ShadowModeRunner(str(isolated_autonomy_env))
    sim = runner.run_shadow(
        task_class="files_mutation",
        base_dir=str(live_dir),
        steps=[
            {"tool_id": "files.write_file", "arguments": {"path": "existing.txt", "content": "line1\nline2\n"}},
            {"tool_id": "files.write_file", "arguments": {"path": "new_note.txt", "content": "shadow hello\n"}},
        ],
    )
    assert sim["enabled"] is True
    ev = sim["simulated_evidence"]
    assert ev["sandbox_isolated"] is True
    assert ev["files_created"] == ["new_note.txt"]
    assert ev["files_modified"] == ["existing.txt"]
    assert "existing.txt" in ev["diff_previews"]
    # Live workspace MUST be completely untouched by shadow simulation!
    assert seed_file.read_text(encoding="utf-8") == "line1\n"
    assert not (live_dir / "new_note.txt").exists()

    # Exact match gives accuracy 1.0
    acc = runner.record_actual(
        sim["shadow_id"],
        actual_created=["new_note.txt"],
        actual_modified=["existing.txt"],
        actual_deleted=[],
        verification_passed=True,
    )
    assert acc["accuracy_score"] == 1.0

    # Disabled class returns enabled=False
    disabled = runner.run_shadow(
        task_class="irreversible_os_admin",
        base_dir=str(live_dir),
        steps=[],
    )
    assert disabled["enabled"] is False

    # Four more mismatched actuals push rolling accuracy below 0.80 at 5 samples & auto-disable
    for idx in range(4):
        s_bad = runner.run_shadow(
            task_class="files_mutation",
            base_dir=str(live_dir),
            steps=[{"tool_id": "files.write_file", "arguments": {"path": f"pred_{idx}.txt", "content": "x"}}],
        )
        assert s_bad["enabled"] is True
        runner.record_actual(
            s_bad["shadow_id"],
            actual_created=[f"totally_different_{idx}.txt"],
            actual_modified=[],
            actual_deleted=[],
            verification_passed=False,
        )
    gate_after = runner.is_class_enabled("files_mutation")
    assert gate_after["enabled"] is False
    assert "Auto-disabled" in gate_after["reason"]


def test_autonomy_api_and_kill_switch_integration(
    isolated_autonomy_env: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import importlib
    from types import SimpleNamespace
    from sunday.core.security import require_auth, verify_token

    monkeypatch.setenv("SUNDAY_ALLOW_CLIENT_AUTONOMY_OUTCOMES", "1")

    app_mod = importlib.import_module("sunday.api.app")
    fastapi_app = app_mod.app
    stub = lambda: SimpleNamespace(name="e2e-user", sub="e2e-user", account_id="acc-1", scope="desktop")
    fastapi_app.dependency_overrides[require_auth] = stub
    fastapi_app.dependency_overrides[verify_token] = stub
    try:
        client = TestClient(fastapi_app)

        # Dashboard & outcome API
        r_dash = client.get("/system/autonomy")
        assert r_dash.status_code == 200
        assert r_dash.json()["verification"]["valid"] is True

        r_out = client.post(
            "/system/autonomy/outcomes",
            json={"category": "browser_actions", "verification_passed": True, "tool_id": "browser.open"},
        )
        assert r_out.status_code == 200
        assert r_out.json()["sample_size"] == 1

        # Calibration & S18 API
        r_s18 = client.post("/system/calibration/run-s18")
        assert r_s18.status_code == 200
        assert r_s18.json()["report"]["beats_baseline"] is True

        r_cal = client.get("/system/calibration")
        assert r_cal.status_code == 200
        assert r_cal.json()["sample_size"] == 48

        # Cross-device S14 & chain export API
        r_s14 = client.post("/system/chains/run-s14")
        assert r_s14.status_code == 200
        tid = r_s14.json()["task_id"]

        r_chain = client.get(f"/system/chains/{tid}/export")
        assert r_chain.status_code == 200
        assert r_chain.json()["verification"]["all_four_surfaces_verified"] is True
        assert r_chain.json()["verification"]["valid"] is True

        # Shadow run + actual recording API
        live_dir = tmp_path / "api_shadow"
        live_dir.mkdir(parents=True, exist_ok=True)
        r_sh = client.post(
            "/system/shadow-run",
            json={
                "task_class": "files_mutation",
                "base_dir": str(live_dir),
                "steps": [{"tool_id": "files.write_file", "arguments": {"path": "draft.txt", "content": "abc"}}],
            },
        )
        assert r_sh.status_code == 200
        sid = r_sh.json()["shadow_id"]

        r_act = client.post(
            f"/system/shadow-runs/{sid}/actual",
            json={"actual_created": ["draft.txt"], "verification_passed": True},
        )
        assert r_act.status_code == 200
        assert r_act.json()["accuracy_score"] == 1.0

        # System kill-switch endpoint also demotes all autonomy categories to L0
        r_kill = client.post("/system/kill-switch/engage")
        assert r_kill.status_code == 200
        assert r_kill.json()["autonomy_demoted_categories"] >= 1
        cards_after = client.get("/system/autonomy").json()["cards"]
        assert all(c["level"] == 0 for c in cards_after)
    finally:
        fastapi_app.dependency_overrides.pop(require_auth, None)
        fastapi_app.dependency_overrides.pop(verify_token, None)
        try:
            from sunday.core.network_policy import network_policy
            from sunday.core.windows_firewall import SocketInterceptor
            from sunday.intelligence.modes import OfflineLock

            SocketInterceptor.set_active(False)
            network_policy.state_store.save(OfflineLock.UNLOCKED, reason="test_cleanup")
        except Exception:
            pass
