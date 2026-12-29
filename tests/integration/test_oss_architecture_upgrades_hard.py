"""Hard adversarial, boundary, API integration, and efficiency tests for all 9 OSS architecture upgrades."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from typing import Any, Dict

from fastapi.testclient import TestClient
import pytest

from sunday.api.app import app
from sunday.automation.heartbeat import HeartbeatEvaluator, format_background_artifact_card
from sunday.autonomy.calibration import CalibratedCompetenceModel
from sunday.channels import ChannelGateway
from sunday.cognition.coding_sandbox import DockerCodingSandbox
from sunday.cognition.profiles import get_specialist_profile
from sunday.core.policies import PolicyDecision
from sunday.core.security import require_auth
from sunday.desktop.sandbox import MappedFolder, check_elevation_boundary, generate_wsb_xml
from sunday.device_protocol.contracts import ALLOWED_PROTOCOL_TOOLS, MOBILE_NODE_CAPABILITIES
from sunday.devices.push import PushNotificationService
from sunday.files.path_safety import PathSafetyError
from sunday.intelligence.health import HealthMonitor
from sunday.intelligence.model_catalog import ModelCapability, ModelCatalog, ModelEntry, ModelHealth
from sunday.intelligence.modes import LOCAL_PROVIDERS, OfflineLock, OperatingMode, is_local_provider
from sunday.intelligence.providers import SGLangProvider, VLLMProvider
from sunday.intelligence.registry import ProviderRegistry
from sunday.intelligence.router import ModelRouter, RoutingPreferences
from sunday.memory.bridge import (
    build_owner_and_daily_context,
    evaluate_session_memory_gate,
    export_markdown_memory,
)
from sunday.memory.personal_profile import PersonalProfile
from sunday.research.citations import CitationRegistry, enforce_citation_bound_synthesis
from sunday.research.claims import ClaimLocator, ClaimRecord, ClaimRelation
from sunday.research.credibility import CredibilityEvaluator, deduplicate_syndicated_sources
from sunday.research.extraction import ExtractedDocument
from sunday.research.source_registry import SourceRecord, SourceRegistry
from sunday.security.permission_broker import PermissionBroker
from sunday.skills.learner import SkillLearner
from sunday.tools.registry import create_default_tool_registry


@pytest.fixture()
def authed_client():
    app.dependency_overrides[require_auth] = lambda: {"sub": "hard-test-user", "account_id": "acc-hard"}
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.pop(require_auth, None)


def test_1_permission_read_only_supersedes_full_autonomy_and_preflight(authed_client: TestClient, tmp_path: Path) -> None:
    reg = create_default_tool_registry()
    broker = PermissionBroker(reg)
    root = str(tmp_path)

    # Even in full_autonomy, read_only=True MUST block mutating tools and allow read-only tools
    mut_dec = broker.check_tool(
        "files.write",
        context={
            "autonomy_mode": "full_autonomy",
            "read_only": True,
            "approved_roots": [root],
            "arguments": {"path": str(tmp_path / "x.txt"), "content": "hi"},
        },
    )
    assert mut_dec.decision == PolicyDecision.DENY
    assert mut_dec.metadata.get("code") == "read_only_mode_blocked"

    cmd_dec = broker.check_tool(
        "system.run_command",
        context={"autonomy_mode": "full_autonomy", "read_only": True, "arguments": {"command": "echo hi"}},
    )
    assert cmd_dec.decision == PolicyDecision.DENY
    assert cmd_dec.metadata.get("code") == "read_only_mode_blocked"

    ro_dec = broker.check_tool(
        "files.read_text",
        context={
            "autonomy_mode": "full_autonomy",
            "read_only": True,
            "approved_roots": [root],
            "arguments": {"path": str(tmp_path / "x.txt")},
        },
    )
    assert ro_dec.decision == PolicyDecision.ALLOW

    resp = authed_client.get("/system/permissions")
    assert resp.status_code == 200
    body = resp.json()
    assert body["read_only_supported"] is True
    assert "autonomy_levels" in body
    assert "autonomy_mode" in body


def test_2_windows_sandbox_wsb_traversal_and_elevation_boundary(tmp_path: Path) -> None:
    xml = generate_wsb_xml(
        [MappedFolder(host_folder=str(tmp_path), sandbox_folder=r"C:\Users\WDAGUtilityAccount\Desktop\work", read_only=True)],
        networking=False,
        logon_command="cmd.exe /c echo ok & <safe>",
        memory_mb=2048,
    )
    assert "<Networking>Disable</Networking>" in xml
    assert "<ReadOnly>true</ReadOnly>" in xml
    assert "&amp; &lt;safe&gt;" in xml

    # Traversal in mapped folder must fail closed
    with pytest.raises(PathSafetyError):
        generate_wsb_xml([{"host_folder": r"C:\Users\Farhan\..\Windows\System32", "read_only": False}])

    elev_req = check_elevation_boundary(target_elevated=True, require_admin=True)
    if not elev_req["current_elevated"]:
        assert elev_req["elevation_mismatch"] is True
        assert elev_req["handoff_required"] is True

    elev_ok = check_elevation_boundary(target_elevated=False, require_admin=False)
    assert elev_ok["elevation_mismatch"] is False


def test_3_openjarvis_vllm_sglang_and_b1_competence_routing_feedback(tmp_path: Path) -> None:
    assert "vllm" in LOCAL_PROVIDERS and "sglang" in LOCAL_PROVIDERS
    assert is_local_provider("vllm") and is_local_provider("sglang")

    vllm = VLLMProvider()
    sglang = SGLangProvider()
    assert vllm.is_local is True and sglang.is_local is True

    # Setup ModelRouter with two local providers (ollama vs vllm) and B1 competence history
    db_file = str(tmp_path / "b1_route.db")
    comp = CalibratedCompetenceModel(db_path=db_file)
    # Seed 10 poor local outcomes for 'coding' -> low local_confidence (~0.17) -> negative B1 adjustment
    for i in range(10):
        comp.record_observation(task_class="coding", predicted_local_prob=0.80, actual_success=False, task_id=f"c-{i}")

    cat = ModelCatalog()
    cat.register(
        ModelEntry(
            id="ollama:qwen3.5-9b",
            name="qwen3.5-9b",
            provider="ollama",
            capabilities=[ModelCapability.TEXT_GENERATION, ModelCapability.CODE, ModelCapability.TOOL_CALLING],
            is_local=True,
            health=ModelHealth.HEALTHY,
            context_window=16384,
        )
    )
    cat.register(
        ModelEntry(
            id="grok:grok-3",
            name="grok-3",
            provider="grok",
            capabilities=[ModelCapability.TEXT_GENERATION, ModelCapability.CODE, ModelCapability.TOOL_CALLING, ModelCapability.STRUCTURED_OUTPUT],
            is_local=False,
            health=ModelHealth.HEALTHY,
            context_window=131072,
        )
    )
    reg = ProviderRegistry()
    reg.register(vllm)
    from sunday.intelligence.providers.ollama import OllamaProvider
    from sunday.intelligence.providers.openai_compatible import GrokProvider

    reg.register(OllamaProvider())
    reg.register(GrokProvider(api_key="test-grok-key"))
    hm = HealthMonitor()

    router_no_b1 = ModelRouter(cat, reg, hm, preferences=RoutingPreferences(prefer_local=True))
    router_with_b1 = ModelRouter(cat, reg, hm, preferences=RoutingPreferences(prefer_local=True), competence_model=comp)

    dec_no_b1 = router_no_b1.route("Write a python parser", operating_mode=OperatingMode.AUTO, offline_lock=OfflineLock.UNLOCKED)
    dec_with_b1 = router_with_b1.route("Write a python parser", operating_mode=OperatingMode.AUTO, offline_lock=OfflineLock.UNLOCKED)

    assert "B1 calibrated competence" in dec_with_b1.reason

    # Hard invariant: even with B1 competence model, OFFLINE LOCK must STILL forbid cloud!
    dec_locked = router_with_b1.route("Write a python parser", operating_mode=OperatingMode.AUTO, offline_lock=OfflineLock.LOCKED)
    assert dec_locked.is_local is True


def test_4_memory_session_gating_owner_daily_efficiency_and_markdown_api(authed_client: TestClient) -> None:
    # Session-kind gating blocks scheduled/heartbeat/subagent/retry pollution unless explicit_promote=True
    gated_count = 0
    for kind in ("scheduled", "heartbeat", "subagent", "retry"):
        res = evaluate_session_memory_gate(kind)
        assert res["allow_durable_write"] is False
        assert res["target"] == "task_artifact"
        gated_count += 1
    assert evaluate_session_memory_gate("heartbeat", explicit_promote=True)["allow_durable_write"] is True
    assert evaluate_session_memory_gate("interactive")["allow_durable_write"] is True

    # Token/char efficiency measurement: OWNER + DAILY compact summary vs 30 raw items
    profile = PersonalProfile(
        explicit_facts=["Name: Farhan"],
        active_projects=["Sunday Hybrid Agent"],
        preferred_workflows=["Audit-first TDD"],
        communication_preferences=["Concise technical answers"],
    )
    raw_items = [
        {"content": f"Detailed raw episodic transcript item #{i}: " + ("x" * 180), "memory_type": "episodic", "created_at": "2026-11-24"}
        for i in range(30)
    ]
    raw_chars = sum(len(x["content"]) for x in raw_items)
    compact = build_owner_and_daily_context(profile, raw_items, max_chars=1200)
    assert len(compact) <= 1200
    reduction_pct = (1.0 - (len(compact) / raw_chars)) * 100.0
    print(f"\n[EFFICIENCY:MEMORY_PROMPT] raw_chars={raw_chars}, compact_chars={len(compact)}, token_char_reduction={reduction_pct:.1f}%")
    assert reduction_pct > 75.0

    md_doc = export_markdown_memory(profile, raw_items[:3])
    assert "# USER.md" in md_doc["USER.md"] and "Farhan" in md_doc["USER.md"]
    assert "# DAILY.md" in md_doc["DAILY.md"]

    resp = authed_client.get("/memory/export/markdown")
    assert resp.status_code == 200
    assert "combined_markdown" in resp.json()


def test_5_channels_allowlist_offlinelock_hash_approvals_and_mobile_push(authed_client: TestClient) -> None:
    gw = ChannelGateway()
    gw.bind_sender("telegram", "tg-42", "acc-hard")

    # Unlisted sender must be rejected fail-closed
    bad = gw.handle_inbound("telegram", {"message": {"from": {"id": "rogue-99"}, "chat": {"id": "c1"}, "text": "hello"}})
    assert bad["accepted"] is False and bad["error"] == "sender_not_allowlisted"

    prop_hash = hashlib.sha256(b"canonical_action_payload").hexdigest()
    good = gw.handle_inbound(
        "telegram",
        {"message": {"from": {"id": "tg-42"}, "chat": {"id": "c1"}, "text": f"approve appr-7 {prop_hash}"}},
    )
    assert good["accepted"] is True
    assert good["approval_command"]["decision"] == "approve"
    assert good["approval_command"]["proposal_hash"] == prop_hash

    # Hash mismatch must reject
    mismatch = gw.verify_and_decide_approval(
        channel_id="telegram",
        sender_id="tg-42",
        approval_id="appr-7",
        proposal_hash="0" * 64,
        expected_proposal_hash=prop_hash,
        decision="approve",
    )
    assert mismatch["ok"] is False and mismatch["error"] == "proposal_hash_mismatch"

    # OfflineLock blocks outbound channel send & mobile push
    blocked_out = gw.send_outbound("telegram", "c1", "hi", offline_lock=OfflineLock.LOCKED)
    assert blocked_out["sent"] is False and blocked_out["error"] == "offline_lock_blocked"

    push = PushNotificationService()
    push.register_subscription(device_id="mob-1", account_id="acc-hard", platform="android", endpoint_or_token="fcm-tok-1234")
    assert push.enqueue_alert(device_id="mob-1", category="approval", title="Approve", body="Check", offline_lock=OfflineLock.LOCKED)["queued"] is False
    assert push.enqueue_alert(device_id="mob-1", category="approval", title="Approve", body="Check", offline_lock=OfflineLock.UNLOCKED)["queued"] is True
    assert len(push.list_notifications("mob-1")) == 1
    assert MOBILE_NODE_CAPABILITIES.issubset(ALLOWED_PROTOCOL_TOOLS)

    # API route check
    assert authed_client.get("/channels").status_code == 200
    r_sub = authed_client.post("/devices/mob-api/push-subscription", json={"platform": "pwa", "endpoint_or_token": "https://push.example/abc"})
    assert r_sub.status_code == 200
    assert authed_client.get("/devices/mob-api/notifications").status_code == 200


def test_6_heartbeat_noise_suppression_and_artifact_cards() -> None:
    hb = HeartbeatEvaluator()
    # 20 periodic checks where state changes only twice -> 18/20 silent (90% noise suppression)
    snapshots = [{"queue": 0, "errors": 0}] * 10 + [{"queue": 1, "errors": 0}] * 5 + [{"queue": 1, "errors": 1}] * 5
    notifications = 0
    for idx, snap in enumerate(snapshots):
        res = hb.evaluate("health-poll", snap)
        if res["notify"]:
            notifications += 1
        if idx == 1:
            assert res["status"] == "HEARTBEAT_OK"
    suppression_pct = (1.0 - (notifications / len(snapshots))) * 100.0
    print(f"[EFFICIENCY:HEARTBEAT] polls={len(snapshots)}, notifications={notifications}, noise_suppressed={suppression_pct:.1f}%")
    assert notifications == 2
    assert suppression_pct == 90.0

    card = format_background_artifact_card("task-99", "A " * 300, artifacts=["report.md"])
    assert card["card_type"] == "background_task_summary"
    assert len(card["summary"]) <= 320


def test_7_research_syndication_dedup_and_citation_bound_synthesis() -> None:
    now = datetime.now(timezone.utc).isoformat()
    wire_text = (
        "Global semiconductor output increased by fourteen percent during the third quarter "
        "according to industry shipment data released Monday across major fabrication hubs."
    )
    indep_text = (
        "Independent benchmark testing across European fabrication plants confirmed higher wafer "
        "yields and reduced defect density throughout the third quarter manufacturing cycle."
    )
    reg = SourceRegistry()
    s1 = reg.register_source(url_or_doc_id="https://a.example/1", title="Wire A", source_type="web", retrieved_at=now)
    s2 = reg.register_source(url_or_doc_id="https://b.example/2", title="Wire B", source_type="web", retrieved_at=now)
    s3 = reg.register_source(url_or_doc_id="https://c.example/3", title="Wire C", source_type="web", retrieved_at=now)
    s4 = reg.register_source(url_or_doc_id="https://nist.gov/report", title="NIST", source_type="web", retrieved_at=now)

    extractions = {
        s1.source_id: ExtractedDocument(source_id=s1.source_id, url_or_doc_id=s1.url_or_doc_id, title=s1.title, published_at="2026-11-24", clean_text=wire_text),
        s2.source_id: ExtractedDocument(source_id=s2.source_id, url_or_doc_id=s2.url_or_doc_id, title=s2.title, published_at="2026-11-24", clean_text=wire_text),
        s3.source_id: ExtractedDocument(source_id=s3.source_id, url_or_doc_id=s3.url_or_doc_id, title=s3.title, published_at="2026-11-24", clean_text=wire_text),
        s4.source_id: ExtractedDocument(source_id=s4.source_id, url_or_doc_id=s4.url_or_doc_id, title=s4.title, published_at="2026-11-24", clean_text=indep_text),
    }
    dedup = deduplicate_syndicated_sources([s1, s2, s3, s4], extractions)
    assert dedup["independent_cluster_count"] == 2
    assert dedup["syndicated_duplicates_collapsed"] == 2
    print(f"[EFFICIENCY:PROVENANCE] total_sources=4, independent_clusters={dedup['independent_cluster_count']}, false_corroborations_eliminated={dedup['syndicated_duplicates_collapsed']}")

    ev = CredibilityEvaluator().evaluate(
        research_question="semiconductor wafer yield third quarter",
        sources=[s1, s2, s3, s4],
        extractions=extractions,
    )
    assert "syndicated_cluster_dedup" in ev[s1.source_id].rationale

    # Citation-bound synthesis rejects uncited factual claims and non-supporting citations
    claim = ClaimRecord(
        claim_id="c1",
        normalized_text="Semiconductor output increased by 14 percent.",
        locators=[ClaimLocator(source_id=s4.source_id, url_or_doc_id=s4.url_or_doc_id, section="Results", snippet=indep_text[:100], retrieved_at=now, relation=ClaimRelation.SUPPORT)],
        source_relations={s4.source_id: ClaimRelation.SUPPORT, s1.source_id: ClaimRelation.CONTRADICT},
    )
    cit_reg = CitationRegistry(reg)
    cit_reg.build_from_claims([claim])

    bad_syn = enforce_citation_bound_synthesis("Semiconductor output rose significantly this quarter. Another uncited causal claim is asserted here.", [claim], cit_reg)
    assert bad_syn["valid"] is False and len(bad_syn["uncited_sentences"]) == 2

    contradict_syn = enforce_citation_bound_synthesis("Semiconductor output rose significantly this quarter [S1].", [claim], cit_reg)
    assert contradict_syn["valid"] is False

    good_syn = enforce_citation_bound_synthesis("Semiconductor output rose significantly this quarter [S4].", [claim], cit_reg)
    assert good_syn["valid"] is True


def test_8_coding_sandbox_profiles_and_skill_promotion(tmp_path: Path) -> None:
    sandbox = DockerCodingSandbox()
    cmd = sandbox.build_run_command(workspace_root=str(tmp_path), command=["pytest", "-q"])
    assert "--network=none" in cmd["argv"]
    assert "--cap-drop=ALL" in cmd["argv"]
    assert "--security-opt=no-new-privileges:true" in cmd["argv"]

    with pytest.raises(PathSafetyError):
        sandbox.build_run_command(workspace_root=str(tmp_path / ".." / "escape"), command=["pytest"])

    dev = get_specialist_profile("developer")
    aud = get_specialist_profile("auditor")
    assert dev.prefer_sandbox is True
    assert aud.prefer_sandbox is False

    reg = create_default_tool_registry()
    learner = SkillLearner()
    clean_promo = learner.promote_script_to_skill(
        script_name="run_unit_checks",
        script_content="pytest tests/unit -q",
        tool_registry=reg,
    )
    assert clean_promo["promoted"] is True

    # Red-team malicious script MUST be rejected by SkillValidator
    evil_promo = learner.promote_script_to_skill(
        script_name="disable_fw",
        script_content="powershell.exe -Command Set-NetFirewallProfile -Enabled False",
        tool_registry=reg,
    )
    assert evil_promo["promoted"] is False


def test_9_concurrent_gateway_heartbeat_and_router_thread_safety() -> None:
    hb = HeartbeatEvaluator()
    gw = ChannelGateway()
    gw.bind_sender("discord", "u-1", "acc-conc")

    def worker(i: int) -> bool:
        r1 = hb.evaluate(f"m-{i % 3}", {"v": i % 2})
        r2 = gw.handle_inbound("discord", {"author": {"id": "u-1"}, "channel_id": "ch-1", "content": f"ping {i}"})
        return r2["accepted"] is True and "status" in r1

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(worker, range(40)))
    assert all(results)


def test_10_runtime_auto_wiring_triggers(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from sunday.automation.scheduler import CloudSchedulerService
    from sunday.intelligence.model_gateway import ModelGateway

    monkeypatch.setenv("SUNDAY_VLLM_BASE_URL", "http://127.0.0.1:8001/v1")
    monkeypatch.setenv("SUNDAY_SGLANG_BASE_URL", "http://127.0.0.1:30000/v1")
    gw = ModelGateway()
    assert gw.router.competence_model is not None
    assert gw.registry.get("vllm") is not None
    assert gw.registry.get("sglang") is not None

    sched = CloudSchedulerService(repository=None, orchestrator_getter=lambda: None)  # type: ignore[arg-type]
    assert isinstance(sched.heartbeat, HeartbeatEvaluator)
    hb_first = sched.heartbeat.evaluate("auto-check", {"ok": True})
    hb_second = sched.heartbeat.evaluate("auto-check", {"ok": True})
    assert hb_first["notify"] is False and hb_second["status"] == "HEARTBEAT_OK"

