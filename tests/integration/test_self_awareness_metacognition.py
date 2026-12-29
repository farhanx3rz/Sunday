"""Integration tests for Sunday's extreme self-awareness, diagnostics, confidence, and closed-loop learning."""

from __future__ import annotations

import importlib
from pathlib import Path
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from sunday.autonomy.calibration import CalibratedCompetenceModel
from sunday.autonomy.trust_ledger import EarnedAutonomyLedger, VerifiedOutcomeRecord
from sunday.cognition.capability_registry import CapabilityRegistry
from sunday.cognition.cycle import AdaptiveCycleController
from sunday.cognition.experience_learner import (
    ExperienceLearningStore,
    reset_experience_learning_store,
    wire_self_awareness_consumers,
)
from sunday.cognition.introspection import IntrospectionEngine
from sunday.cognition.outcome_verifier import VerificationStatus
from sunday.cognition.self_diagnostics import SelfDiagnosticsEngine
from sunday.cognition.self_model import SelfModelGenerator
from sunday.cognition.task_confidence import TaskConfidenceAssessor
from sunday.core.execution_events import (
    AuthoritativeOutcomePublisher,
    ExecutionEvent,
    ExecutionEventRepository,
    ExecutionStatus,
    FailureCategory,
)
from sunday.core.health_monitor import SystemHealthMonitor
from sunday.core.security import token_store
from sunday.tools.registry import create_default_tool_registry


def _make_healthy_registry_and_monitor():
    reg = CapabilityRegistry()
    tr = create_default_tool_registry()
    reg.discover_builtin_capabilities(tool_registry=tr)
    hm = SystemHealthMonitor()
    for dep in (
        "local_inference",
        "postgresql",
        "pgvector",
        "memory",
        "pc_worker",
        "file_operations",
        "browser_runtime",
        "windows_uia",
        "vision_runtime",
        "voice_stt",
        "voice_tts",
        "voice_cloud_tts",
        "cloud_inference",
    ):
        hm.record_passive_signal(dep, healthy=True, detail=f"{dep} ready")
    return reg, hm, tr


def test_complete_tool_to_capability_mapping():
    reg, _, tr = _make_healthy_registry_and_monitor()
    all_tool_ids = {t.tool_id for t in tr.list_tools(include_disabled=True)}
    mapped_tools = {t for c in reg.list_all() for t in c.tools}
    assert all_tool_ids - mapped_tools == set()
    assert reg.resolve_capability_for_tool("terminal.open") == "terminal.sessions"
    assert reg.resolve_capability_for_tool("process.start") == "process.management"
    assert reg.resolve_capability_for_tool("system.info") == "windows.administration"
    assert reg.resolve_capability_for_tool("windows.registry") == "windows.administration"
    assert reg.resolve_capability_for_tool("worker.batch") == "pc.automation"
    assert reg.resolve_capability_for_tool("files.write") == "files.operations"


def test_closed_loop_experience_learning_and_consumer_wiring(tmp_path: Path):
    reset_experience_learning_store()
    try:
        repo = ExecutionEventRepository(tmp_path / "events.db")
        pub = AuthoritativeOutcomePublisher(repo)
        exp = ExperienceLearningStore(tmp_path / "exp.db")
        b1 = CalibratedCompetenceModel(str(tmp_path / "autonomy.db"))
        a1 = EarnedAutonomyLedger(str(tmp_path / "autonomy.db"))

        wired_first = wire_self_awareness_consumers(
            publisher=pub,
            experience_store=exp,
            competence_model=b1,
            autonomy_ledger=a1,
        )
        assert all(wired_first.values())
        wired_second = wire_self_awareness_consumers(
            publisher=pub,
            experience_store=exp,
            competence_model=b1,
            autonomy_ledger=a1,
        )
        assert not any(wired_second.values())

        # 1. Verified failure creates an active mistake lesson (with secret redacted)
        fail_ev = ExecutionEvent(
            account_id="acct-1",
            task_id="t-fail-1",
            invocation_id="inv-fail-1",
            capability_id="files.operations",
            tool_id="files.write",
            execution_status=ExecutionStatus.FAILED,
            verification_status=VerificationStatus.FAILED,
            failure_category=FailureCategory.VALIDATION_ERROR,
            evidence_references=["Bearer sk-secret-token-12345 missing path arg"],
            source_component="tool_executor",
        )
        pub.publish(fail_ev)
        # Duplicate publish is idempotent
        pub.publish(fail_ev)

        mistakes = exp.list_lessons(account_id="acct-1", lesson_type="mistake")
        assert len(mistakes) == 1
        assert mistakes[0].status == "active"
        assert mistakes[0].occurrence_count == 1
        assert "sk-secret-token-12345" not in mistakes[0].guidance

        # Account isolation check
        assert exp.list_lessons(account_id="acct-2") == []

        # 2. NOT_VERIFIED completion must NOT reinforce success or mitigate mistakes
        unver_ev = ExecutionEvent(
            account_id="acct-1",
            task_id="t-unver-1",
            invocation_id="inv-unver-1",
            capability_id="files.operations",
            tool_id="files.write",
            execution_status=ExecutionStatus.COMPLETED,
            verification_status=VerificationStatus.NOT_VERIFIED,
            source_component="tool_executor",
        )
        pub.publish(unver_ev)
        assert exp.list_lessons(account_id="acct-1", lesson_type="success") == []
        assert exp.list_lessons(account_id="acct-1", lesson_type="mistake")[0].status == "active"

        # 3. Verified successes mitigate on 1st and resolve on 3rd consecutive verified pass
        for idx in range(3):
            ok_ev = ExecutionEvent(
                account_id="acct-1",
                task_id=f"t-ok-{idx}",
                invocation_id=f"inv-ok-{idx}",
                capability_id="files.operations",
                tool_id="files.write",
                execution_status=ExecutionStatus.COMPLETED,
                verification_status=VerificationStatus.PASSED,
                source_component="tool_executor",
            )
            pub.publish(ok_ev)

        mistakes_after = exp.list_lessons(account_id="acct-1", lesson_type="mistake")
        assert mistakes_after[0].status == "resolved"
        assert mistakes_after[0].resolved_at is not None

        successes = exp.list_lessons(account_id="acct-1", lesson_type="success")
        assert len(successes) == 1
        assert successes[0].reinforcement_count == 3

        # 4. Subsequent failure re-activates the resolved mistake
        regress_ev = ExecutionEvent(
            account_id="acct-1",
            task_id="t-fail-2",
            invocation_id="inv-fail-2",
            capability_id="files.operations",
            tool_id="files.write",
            execution_status=ExecutionStatus.FAILED,
            verification_status=VerificationStatus.FAILED,
            failure_category=FailureCategory.VALIDATION_ERROR,
            source_component="tool_executor",
        )
        pub.publish(regress_ev)
        re_activated = exp.list_lessons(account_id="acct-1", lesson_type="mistake")[0]
        assert re_activated.status == "active"
        assert re_activated.occurrence_count == 2
        assert re_activated.resolved_at is None
    finally:
        reset_experience_learning_store()


def test_self_diagnostics_engine_detects_failures_clusters_and_fixes(tmp_path: Path):
    reg, hm, _ = _make_healthy_registry_and_monitor()
    hm.record_passive_signal("pc_worker", healthy=False, detail="Worker disconnected")
    hm.record_passive_signal("file_operations", healthy=False, detail="Requires online paired PC worker")

    repo = ExecutionEventRepository(tmp_path / "diag_events.db")
    pub = AuthoritativeOutcomePublisher(repo)
    exp = ExperienceLearningStore(tmp_path / "diag_exp.db")
    b1 = CalibratedCompetenceModel(str(tmp_path / "diag_autonomy.db"))
    a1 = EarnedAutonomyLedger(str(tmp_path / "diag_autonomy.db"))

    # Create a recurring failure cluster on research.web_intelligence
    for idx in range(4):
        ev = ExecutionEvent(
            account_id="acct-d",
            task_id=f"td-{idx}",
            invocation_id=f"invd-{idx}",
            capability_id="research.web_intelligence",
            tool_id="research.fetch",
            execution_status=ExecutionStatus.FAILED,
            verification_status=VerificationStatus.FAILED,
            failure_category=FailureCategory.TIMEOUT,
            evidence_references=["Timed out after 30s"],
            source_component="tool_executor",
        )
        pub.publish(ev)
        exp.ingest_canonical_event(ev)

    # Demote system_commands to L0
    a1.record_outcome(
        VerifiedOutcomeRecord(
            category="system_commands",
            verification_passed=False,
            consequential=True,
            tool_id="system.run_command",
            task_id="t-demote",
            invocation_id="inv-demote",
        ),
        account_id="acct-d",
        verification_status="failed",
    )

    sm = SelfModelGenerator(reg, hm).generate(
        account_id="acct-d",
        event_repo=repo,
        experience_store=exp,
        competence_model=b1,
        autonomy_ledger=a1,
    )
    report = SelfDiagnosticsEngine.diagnose(
        self_model=sm,
        event_repo=repo,
        account_id="acct-d",
        experience_store=exp,
        competence_model=b1,
        autonomy_ledger=a1,
    )

    assert report.overall_health in {"degraded", "impaired"}
    assert report.health_score < 0.85
    issue_cats = {i.category for i in report.issues}
    assert "dependency" in issue_cats
    assert "reliability" in issue_cats
    assert "failure_cluster" in issue_cats
    assert "autonomy" in issue_cats
    assert len(report.top_fixes) >= 2
    assert any("pc_worker" in i.component for i in report.issues)


def test_task_confidence_assessor_blockers_untested_and_calibrated(tmp_path: Path):
    reg, hm, _ = _make_healthy_registry_and_monitor()
    repo = ExecutionEventRepository(tmp_path / "conf_events.db")
    exp = ExperienceLearningStore(tmp_path / "conf_exp.db")
    b1 = CalibratedCompetenceModel(str(tmp_path / "conf_autonomy.db"))
    a1 = EarnedAutonomyLedger(str(tmp_path / "conf_autonomy.db"))

    # 1. Untested operational capability -> honest untested_prior
    sm_untested = SelfModelGenerator(reg, hm).generate(account_id="acct-c", event_repo=repo)
    untested = TaskConfidenceAssessor.assess(
        "Read the quarterly report PDF and summarize it",
        self_model=sm_untested,
        account_id="acct-c",
        experience_store=exp,
        competence_model=b1,
        autonomy_ledger=a1,
    )
    assert untested.can_execute is True
    assert untested.epistemic_status == "untested_prior"
    assert any("files.operations" == m.capability_id for m in untested.matched_capabilities)

    # 2. Hard blocker (Offline Lock on browser task) -> blocked & capped <= 0.15
    sm_locked = SelfModelGenerator(reg, hm).generate(
        operating_mode="online",
        offline_lock="locked",
        account_id="acct-c",
        event_repo=repo,
    )
    blocked = TaskConfidenceAssessor.assess(
        "Open browser and scrape pricing from https://example.com",
        self_model=sm_locked,
        account_id="acct-c",
        experience_store=exp,
    )
    assert blocked.can_execute is False
    assert blocked.confidence_band == "blocked"
    assert blocked.confidence_score <= 0.15
    assert blocked.routing_recommendation == "fix_blockers_first"
    assert len(blocked.recommended_fixes) >= 1

    # 3. Verified high-reliability capability + proven successes -> empirically_calibrated & high
    for idx in range(5):
        ev = ExecutionEvent(
            account_id="acct-c",
            task_id=f"tc-{idx}",
            invocation_id=f"invc-{idx}",
            capability_id="files.operations",
            tool_id="files.read_text",
            execution_status=ExecutionStatus.COMPLETED,
            verification_status=VerificationStatus.PASSED,
            source_component="tool_executor",
        )
        repo.append_idempotent(ev)
        exp.ingest_canonical_event(ev)
        b1.ingest_canonical_event(ev, predicted_local_prob=0.85)

    sm_cal = SelfModelGenerator(reg, hm).generate(
        account_id="acct-c",
        event_repo=repo,
        experience_store=exp,
        competence_model=b1,
    )
    strong = TaskConfidenceAssessor.assess(
        "Read report.md and extract key points",
        self_model=sm_cal,
        account_id="acct-c",
        experience_store=exp,
        competence_model=b1,
        autonomy_ledger=a1,
    )
    assert strong.can_execute is True
    assert strong.epistemic_status == "empirically_calibrated"
    assert strong.confidence_band == "high"
    assert strong.confidence_score >= 0.80


def test_introspection_engine_handles_diagnostics_confidence_and_learning(tmp_path: Path):
    reg, hm, _ = _make_healthy_registry_and_monitor()
    hm.record_passive_signal("pc_worker", healthy=False, detail="Offline")
    exp = ExperienceLearningStore(tmp_path / "intro_exp.db")
    b1 = CalibratedCompetenceModel(str(tmp_path / "intro_autonomy.db"))
    repo = ExecutionEventRepository(tmp_path / "intro_events.db")

    ev = ExecutionEvent(
        account_id="acct-i",
        task_id="ti-1",
        invocation_id="invi-1",
        capability_id="files.operations",
        tool_id="files.write",
        execution_status=ExecutionStatus.FAILED,
        verification_status=VerificationStatus.FAILED,
        failure_category=FailureCategory.PERMISSION_DENIED,
        source_component="tool_executor",
    )
    repo.append_idempotent(ev)
    exp.ingest_canonical_event(ev)

    sm = SelfModelGenerator(reg, hm).generate(account_id="acct-i", event_repo=repo, experience_store=exp)
    engine = IntrospectionEngine(reg)

    assert IntrospectionEngine.is_introspection_query("What is wrong and what needs to be fixed?")
    assert IntrospectionEngine.is_introspection_query("How confident are you to edit my files?")
    assert IntrospectionEngine.is_introspection_query("What have you learned from past mistakes?")

    diag_ans = engine.answer(
        "What is wrong and what needs to be fixed?",
        self_model=sm,
        account_id="acct-i",
        experience_store=exp,
        competence_model=b1,
        event_repo=repo,
    )
    assert diag_ans["category"] == "diagnostics"
    assert "Recommended Fixes" in diag_ans["answer"]

    conf_ans = engine.answer(
        "How confident are you to edit my files?",
        self_model=sm,
        account_id="acct-i",
        experience_store=exp,
        competence_model=b1,
    )
    assert conf_ans["category"] == "task_confidence"
    assert "BLOCKED" in conf_ans["answer"]

    learn_ans = engine.answer(
        "What have you learned from past mistakes?",
        self_model=sm,
        account_id="acct-i",
        experience_store=exp,
        competence_model=b1,
    )
    assert learn_ans["category"] == "learning_and_experience"
    assert "files.write failed" in learn_ans["answer"]


@pytest.mark.asyncio
async def test_cognitive_cycle_records_preflight_confidence_without_cot_leakage():
    mock_gw = MagicMock()
    mock_res = MagicMock()
    mock_res.text = '{"is_direct_answer": true, "direct_answer": "4", "goal": "Add 2+2", "steps": []}'
    mock_res.usage = {"prompt_tokens": 10, "completion_tokens": 10, "total_tokens": 20}
    mock_res.provider = "ollama"
    mock_res.model = "qwen3.5-9b:latest"
    mock_gw.generate = MagicMock(return_value=mock_res)

    async def _async_gen(*args, **kwargs):
        return mock_res

    mock_gw.generate = _async_gen
    ctrl = AdaptiveCycleController(model_gateway=mock_gw)
    chunks = []

    res = await ctrl.execute_cycle(
        task_id=uuid4(),
        user_request="What is 2 + 2?",
        context={"account_id": "acct-cycle"},
        chunk_callback=lambda ch: chunks.append(ch),
    )
    assert res.final_status_recommendation == "completed"
    assert "confidence_assessment" in res.verification_evidence
    assert res.verification_evidence["confidence_assessment"]["confidence_score"] > 0.0
    assert any("Self-assessment:" in c.action_summary for c in chunks)


def test_intelligence_api_endpoints_diagnostics_assess_and_lessons():
    app_mod = importlib.import_module("sunday.api.app")
    tok = token_store.generate_token("metacog-api-test", scope="desktop")
    hdrs = {"Authorization": f"Bearer {tok}"}
    try:
        with TestClient(app_mod.app) as client:
            r_intel = client.get("/system/intelligence", headers=hdrs)
            assert r_intel.status_code == 200
            d_intel = r_intel.json()
            assert "self_model" in d_intel
            assert "diagnostics" in d_intel
            assert "learning_summary" in d_intel

            r_diag = client.get("/system/intelligence/diagnostics", headers=hdrs)
            assert r_diag.status_code == 200
            assert "overall_health" in r_diag.json()
            assert "health_score" in r_diag.json()

            r_assess = client.post(
                "/system/intelligence/assess-task",
                json={"task": "Summarize a local markdown document"},
                headers=hdrs,
            )
            assert r_assess.status_code == 200
            d_assess = r_assess.json()
            assert "confidence_score" in d_assess
            assert "epistemic_status" in d_assess

            r_lessons = client.get("/system/intelligence/lessons", headers=hdrs)
            assert r_lessons.status_code == 200
            assert "summary" in r_lessons.json()
            assert "lessons" in r_lessons.json()

            r_intro = client.get(
                "/system/intelligence/introspect",
                params={"q": "What is wrong and what needs to be fixed?"},
                headers=hdrs,
            )
            assert r_intro.status_code == 200
            assert r_intro.json()["category"] == "diagnostics"
    finally:
        token_store.revoke_token(tok)


def test_self_model_generator_forwards_resolved_event_repo_to_diagnostics(tmp_path: Path, monkeypatch):
    reg, hm, _ = _make_healthy_registry_and_monitor()
    repo = ExecutionEventRepository(tmp_path / "fwd_events.db")
    for idx in range(3):
        repo.append_idempotent(
            ExecutionEvent(
                account_id="acct-fwd",
                task_id=f"tf-{idx}",
                invocation_id=f"invf-{idx}",
                capability_id="files.operations",
                tool_id="files.read_text",
                execution_status=ExecutionStatus.FAILED,
                verification_status=VerificationStatus.FAILED,
                failure_category=FailureCategory.TIMEOUT,
                source_component="tool_executor",
            )
        )

    monkeypatch.setattr("sunday.core.execution_events.get_execution_event_repository", lambda: repo)
    sm = SelfModelGenerator(reg, hm).generate(account_id="acct-fwd", event_repo=None, include_diagnostics=True)
    assert sm.diagnostics is not None
    issue_cats = {i["category"] for i in sm.diagnostics.get("issues", [])}
    assert "failure_cluster" in issue_cats


@pytest.mark.asyncio
async def test_build_live_self_model_wires_all_four_stores(tmp_path: Path, monkeypatch):
    from sunday.api import runtime as api_runtime

    repo = ExecutionEventRepository(tmp_path / "rt_events.db")
    exp = ExperienceLearningStore(tmp_path / "rt_exp.db")
    b1 = CalibratedCompetenceModel(str(tmp_path / "rt_autonomy.db"))
    a1 = EarnedAutonomyLedger(str(tmp_path / "rt_autonomy.db"))

    for idx in range(3):
        ev = ExecutionEvent(
            account_id="acct-rt",
            task_id=f"tr-{idx}",
            invocation_id=f"invr-{idx}",
            capability_id="files.operations",
            tool_id="files.write",
            execution_status=ExecutionStatus.FAILED,
            verification_status=VerificationStatus.FAILED,
            failure_category=FailureCategory.TIMEOUT,
            source_component="tool_executor",
        )
        repo.append_idempotent(ev)
        exp.ingest_canonical_event(ev)

    a1.record_outcome(
        VerifiedOutcomeRecord(
            category="system_commands",
            verification_passed=False,
            consequential=True,
            tool_id="system.run_command",
            task_id="t-rt-demote",
            invocation_id="inv-rt-demote",
        ),
        account_id="acct-rt",
        verification_status="failed",
    )

    monkeypatch.setattr("sunday.core.execution_events.get_execution_event_repository", lambda: repo)
    monkeypatch.setattr("sunday.cognition.experience_learner.get_experience_learning_store", lambda: exp)
    monkeypatch.setattr("sunday.autonomy.calibration.get_competence_model", lambda: b1)
    monkeypatch.setattr("sunday.autonomy.trust_ledger.get_autonomy_ledger", lambda: a1)
    monkeypatch.setattr(api_runtime, "_account_id", lambda _auth: "acct-rt")

    sm = await api_runtime.build_live_self_model(auth=object(), force_refresh=False)
    assert sm.diagnostics is not None
    issue_cats = {i["category"] for i in sm.diagnostics.get("issues", [])}
    assert "failure_cluster" in issue_cats
    assert "autonomy" in issue_cats
    assert "Self-Health:" in sm.compact_awareness_block()


@pytest.mark.asyncio
async def test_prepare_conversation_context_wires_all_four_stores_to_introspection(tmp_path: Path, monkeypatch):
    from types import SimpleNamespace
    from sunday.api import conversation_stream_helpers as csh
    from sunday.api import runtime as api_runtime

    reg, hm, _ = _make_healthy_registry_and_monitor()
    repo = ExecutionEventRepository(tmp_path / "csh_events.db")
    exp = ExperienceLearningStore(tmp_path / "csh_exp.db")
    b1 = CalibratedCompetenceModel(str(tmp_path / "csh_autonomy.db"))
    a1 = EarnedAutonomyLedger(str(tmp_path / "csh_autonomy.db"))

    sm = SelfModelGenerator(reg, hm).generate(
        account_id="acct-csh",
        event_repo=repo,
        experience_store=exp,
        competence_model=b1,
        autonomy_ledger=a1,
    )

    captured: dict = {}

    def _fake_answer(self, question, **kwargs):
        captured.update(kwargs)
        return {"category": "diagnostics", "answer": "mocked diagnostics"}

    async def _fake_build_live_self_model(**kwargs):
        return sm

    async def _fake_harvest(*args, **kwargs):
        return None

    async def _fake_extract(*args, **kwargs):
        return []

    monkeypatch.setattr(api_runtime, "get_memory_bridge", lambda: None)
    monkeypatch.setattr(api_runtime, "build_live_self_model", _fake_build_live_self_model)
    monkeypatch.setattr("sunday.cognition.capability_registry.get_capability_registry", lambda: reg)
    monkeypatch.setattr("sunday.core.execution_events.get_execution_event_repository", lambda: repo)
    monkeypatch.setattr("sunday.cognition.experience_learner.get_experience_learning_store", lambda: exp)
    monkeypatch.setattr("sunday.autonomy.calibration.get_competence_model", lambda: b1)
    monkeypatch.setattr("sunday.autonomy.trust_ledger.get_autonomy_ledger", lambda: a1)
    monkeypatch.setattr(IntrospectionEngine, "answer", _fake_answer)
    monkeypatch.setattr("sunday.api.conversation_screen._harvest_companion_screen_context", _fake_harvest)
    monkeypatch.setattr("sunday.api.conversation_prompt._extract_chat_url_documents", _fake_extract)

    req = SimpleNamespace(client=SimpleNamespace(host="127.0.0.1"))
    payload = SimpleNamespace(
        message="What is wrong and what needs to be fixed?",
        history=[],
        voice_mode=False,
        conversation_id=None,
    )
    _, _, intro_ans, _, _, _, _ = await csh._prepare_conversation_context(
        request=req,
        payload=payload,
        auth=object(),
        account_uuid=uuid4(),
        conversation_id="conv-1",
        is_local_model=True,
        op_mode="local",
        eff_lock="unlocked",
    )
    assert intro_ans == "mocked diagnostics"
    assert captured["experience_store"] is exp
    assert captured["competence_model"] is b1
    assert captured["autonomy_ledger"] is a1
    assert captured["event_repo"] is repo


@pytest.mark.asyncio
async def test_cognitive_cycle_wires_diagnostics_and_all_four_stores(tmp_path: Path):
    repo = ExecutionEventRepository(tmp_path / "cyc_events.db")
    exp = ExperienceLearningStore(tmp_path / "cyc_exp.db")
    b1 = CalibratedCompetenceModel(str(tmp_path / "cyc_autonomy.db"))
    a1 = EarnedAutonomyLedger(str(tmp_path / "cyc_autonomy.db"))

    for idx in range(5):
        ev = ExecutionEvent(
            account_id="acct-cyc",
            task_id=f"tc-{idx}",
            invocation_id=f"invc-{idx}",
            capability_id="files.operations",
            tool_id="files.read_text",
            execution_status=ExecutionStatus.COMPLETED,
            verification_status=VerificationStatus.PASSED,
            source_component="tool_executor",
        )
        repo.append_idempotent(ev)
        exp.ingest_canonical_event(ev)
        b1.ingest_canonical_event(ev, predicted_local_prob=0.85)

    a1.record_outcome(
        VerifiedOutcomeRecord(
            category="files_mutation",
            verification_passed=False,
            consequential=True,
            tool_id="files.write",
            task_id="t-cyc-demote",
            invocation_id="inv-cyc-demote",
        ),
        account_id="acct-cyc",
        verification_status="failed",
    )

    mock_gw = MagicMock()
    mock_res = MagicMock()
    mock_res.text = '{"is_direct_answer": true, "direct_answer": "done", "goal": "Read file", "steps": []}'
    mock_res.usage = {"prompt_tokens": 10, "completion_tokens": 10, "total_tokens": 20}
    mock_res.provider = "ollama"
    mock_res.model = "qwen3.5-9b:latest"

    async def _async_gen(*args, **kwargs):
        return mock_res

    mock_gw.generate = _async_gen
    ctrl = AdaptiveCycleController(model_gateway=mock_gw)

    res = await ctrl.execute_cycle(
        task_id=uuid4(),
        user_request="Read report.md and summarize it",
        context={
            "account_id": "acct-cyc",
            "event_repo": repo,
            "experience_store": exp,
            "competence_model": b1,
            "autonomy_ledger": a1,
        },
    )
    assert res.final_status_recommendation == "completed"
    assert "self_diagnostics" in res.verification_evidence
    assert any(
        i["category"] == "autonomy"
        for i in res.verification_evidence["self_diagnostics"].get("issues", [])
    )
    conf = res.verification_evidence["confidence_assessment"]
    assert conf["epistemic_status"] == "empirically_calibrated"
    assert any(
        "L0" in r or "demoted" in r.lower()
        for r in conf.get("risks", [])
    )
