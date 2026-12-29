"""Focused unit and integration tests covering all 6 subsystem upgrades."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import importlib
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from sunday.cognition.experience_learner import (
    ExperienceLearningStore,
    reset_experience_learning_store,
)
from sunday.core.execution_events import (
    AuthoritativeOutcomePublisher,
    ExecutionEventRepository,
)
from sunday.core.health_monitor import SystemHealthMonitor
from sunday.core.security import token_store
from sunday.desktop.contracts import ControlInfo, ControlSelector, InspectWindowOutput, WindowIdentity
from sunday.memory.consolidation import MemoryConsolidator, _is_contradictory
from sunday.memory.models import Base, MemoryItem, MemoryStatus, MemoryType
from sunday.research.claims import ClaimLocator, ClaimRecord, ClaimRelation, ContradictionRecord
from sunday.research.credibility import CredibilityEvaluator
from sunday.research.extraction import ExtractedDocument
from sunday.research.source_registry import SourceRecord, SourceRegistry
from sunday.research.synthesis import ResearchSynthesizer
from sunday.tools.contracts import ToolError
from sunday_worker.windows import controls as win_controls


# ---------------------------------------------------------------------------
# Area 1: Human-feedback loop & per-site pattern learning
# ---------------------------------------------------------------------------


def test_experience_learner_user_feedback_and_site_patterns(tmp_path: Path):
    exp = ExperienceLearningStore(tmp_path / "exp_fb.db")

    neg = exp.record_user_feedback(
        account_id="acct-fb",
        rating="correction",
        feedback_text="Bearer sk-secret-99999999999999999999 wrong currency; always use EUR",
        capability_id="conversation.core",
        task_id="t-fb-1",
        user_request="Convert price to euros",
    )
    assert neg is not None
    assert neg.lesson_type == "mistake"
    assert neg.status == "active"
    assert neg.failure_category == "user_feedback_correction"
    assert "sk-secret-99999999999999999999" not in neg.guidance

    pos = exp.record_user_feedback(
        account_id="acct-fb",
        rating="positive",
        feedback_text="Used EUR correctly",
        capability_id="conversation.core",
        task_id="t-fb-2",
        user_request="Convert price to euros",
    )
    assert pos is not None
    assert pos.lesson_type == "success"
    mistakes = exp.list_lessons(account_id="acct-fb", lesson_type="mistake")
    assert mistakes[0].status == "mitigated"

    site_ok = exp.record_site_pattern(
        account_id="acct-fb",
        domain="https://docs.example.com/guide",
        action="click",
        locator_hint='role=button name="Accept"',
        success=True,
    )
    assert site_ok is not None
    assert site_ok.capability_id == "browser.automation"
    found = exp.get_relevant_lessons(
        account_id="acct-fb",
        query="docs.example.com",
        capability_ids=["browser.automation"],
    )
    assert any("docs.example.com" in l.title for l in found)


def test_intelligence_feedback_and_canary_api_endpoints(tmp_path: Path, monkeypatch):
    reset_experience_learning_store()
    app_mod = importlib.import_module("sunday.api.app")
    tok = token_store.generate_token("upgrades-api-test", scope="desktop")
    hdrs = {"Authorization": f"Bearer {tok}"}
    try:
        store = ExperienceLearningStore(tmp_path / "api_exp.db")
        monkeypatch.setattr("sunday.cognition.experience_learner.get_experience_learning_store", lambda: store)

        with TestClient(app_mod.app) as client:
            r_fb = client.post(
                "/system/intelligence/feedback",
                json={
                    "rating": "negative",
                    "feedback_text": "Skipped the summary bullets",
                    "capability_id": "conversation.core",
                },
                headers=hdrs,
            )
            assert r_fb.status_code == 200
            assert r_fb.json()["recorded"] is True
            assert r_fb.json()["lesson"]["lesson_type"] == "mistake"

            r_can = client.post("/system/intelligence/canary", headers=hdrs)
            assert r_can.status_code == 200
            d_can = r_can.json()
            assert "probes" in d_can
            assert len(d_can["probes"]) == 4
    finally:
        token_store.revoke_token(tok)
        reset_experience_learning_store()


# ---------------------------------------------------------------------------
# Area 2: Desktop UIA compact controls & safe single retry
# ---------------------------------------------------------------------------


def test_desktop_compact_controls_schema_and_click_retry(monkeypatch):
    ctrls = [
        ControlInfo(
            control_index=0,
            automation_id="btnSave",
            name="Save   Document",
            control_type="Button",
            is_enabled=True,
            is_password=False,
            has_keyboard_focus=True,
        ),
        ControlInfo(
            control_index=1,
            automation_id="txtPass",
            name="Password",
            control_type="Edit",
            is_enabled=False,
            is_password=True,
            has_keyboard_focus=False,
        ),
    ]
    compact = win_controls.format_compact_controls(ctrls)
    assert compact == [
        '[ctrl_0] Button "Save Document" (id=btnSave) [focused]',
        '[ctrl_1] Edit "Password" (id=txtPass) [disabled] [password]',
    ]

    win_ident = WindowIdentity(
        hwnd=1,
        pid=10,
        process_name="notepad.exe",
        class_name="Notepad",
        title="Untitled",
        rect={"left": 0, "top": 0, "right": 800, "bottom": 600},
    )
    out = InspectWindowOutput.model_validate(
        {
            "window": win_ident.model_dump(),
            "app_profile": {
                "app_id": "notepad",
                "process_names": ["notepad.exe"],
                "preferred_backend": "uia",
                "compatibility": "profiled",
                "notes": "",
            },
            "controls": [c.model_dump() for c in ctrls],
            "compact_controls": compact,
            "state": {
                "window": win_ident.model_dump(),
                "foreground_hwnd": 1,
                "control_count": 2,
                "state_hash": "abc",
                "observed_at": datetime.now(timezone.utc).isoformat(),
            },
        }
    )
    assert out.compact_controls == compact

    attempts = {"count": 0}
    fake_wrapper = MagicMock()

    def _flaky_resolve(*args, **kwargs):
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise ToolError("control_not_found", "Transiently missing", retryable=True)
        return fake_wrapper, ctrls[0], "uia"

    fake_driver = MagicMock()
    fake_focus = SimpleNamespace(assert_window_focused=lambda *a, **kw: None)
    monkeypatch.setattr(win_controls, "resolve_control_with_fallback", _flaky_resolve)
    monkeypatch.setattr(win_controls.time, "sleep", lambda _s: None)

    method = win_controls.click_control(
        fake_driver,
        fake_focus,
        1,
        ControlSelector(name="Save Document", control_type="Button"),
    )
    assert attempts["count"] == 2
    assert "uia" in method


# ---------------------------------------------------------------------------
# Area 3: Research source staleness & compact brief
# ---------------------------------------------------------------------------


def test_research_staleness_penalty_and_compact_brief():
    reg = SourceRegistry()
    old_src = reg.register_source(
        url_or_doc_id="https://example.org/old",
        source_type="web",
        title="Latest API overview",
        published_at="2019-05-01",
    )
    new_src = reg.register_source(
        url_or_doc_id="https://docs.python.org/3/whatsnew",
        source_type="web",
        title="Latest API overview",
        published_at="2026-02-01",
    )

    extractions = {
        old_src.source_id: ExtractedDocument(
            source_id=old_src.source_id,
            url_or_doc_id=old_src.url_or_doc_id,
            title=old_src.title,
            published_at=old_src.published_at,
            clean_text="Latest API overview details.",
        ),
        new_src.source_id: ExtractedDocument(
            source_id=new_src.source_id,
            url_or_doc_id=new_src.url_or_doc_id,
            title=new_src.title,
            published_at=new_src.published_at,
            clean_text="Latest API overview details.",
        ),
    }
    assessments = CredibilityEvaluator().evaluate(
        research_question="What is the latest API overview?",
        sources=[old_src, new_src],
        extractions=extractions,
    )
    assert "stale_source_warning" in assessments[old_src.source_id].rationale
    assert assessments[old_src.source_id].untrusted_penalty >= 0.10
    assert assessments[new_src.source_id].score > assessments[old_src.source_id].score

    claims = [
        ClaimRecord(
            claim_id="c1",
            normalized_text="API supports streaming responses.",
            source_ids=[new_src.source_id, old_src.source_id],
            source_relations={new_src.source_id: ClaimRelation.SUPPORT, old_src.source_id: ClaimRelation.SUPPORT},
            confidence=0.9,
            locators=[
                ClaimLocator(
                    source_id=new_src.source_id,
                    url_or_doc_id=new_src.url_or_doc_id,
                    section="overview",
                    snippet="supports streaming",
                    retrieved_at="2026-02-01T00:00:00Z",
                ),
                ClaimLocator(
                    source_id=old_src.source_id,
                    url_or_doc_id=old_src.url_or_doc_id,
                    section="overview",
                    snippet="supports streaming",
                    retrieved_at="2026-02-01T00:00:00Z",
                ),
            ],
        )
    ]
    contras = [
        ContradictionRecord(
            contradiction_id="con-1",
            claim_a_id="c1",
            claim_b_id="c2",
            claim_a_text="Rate limit is 100/min.",
            claim_b_text="Rate limit is 10/min.",
            source_a_id=new_src.source_id,
            source_b_id=old_src.source_id,
            reason="Different rate limit numbers reported.",
        )
    ]
    synth = ResearchSynthesizer().synthesize(
        research_question="Latest API streaming?",
        claims=claims,
        contradictions=contras,
        source_registry=reg,
        assessments=assessments,
    )
    brief = synth.compact_brief(max_chars=400)
    assert len(brief) <= 400
    assert "Research: Latest API streaming?" in brief
    assert "[CONTESTED]" in brief
    assert "[S2]" in brief


# ---------------------------------------------------------------------------
# Area 4: Memory contradiction expansion & pruning
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_memory_contradiction_pairs_and_prune_redundant_and_stale(tmp_path: Path):
    assert _is_contradictory("User prefers dark mode UI", "User prefers light mode UI") is True
    assert _is_contradictory("User switched to concise bullet answers", "User prefers detailed bullet answers") is True

    db_path = tmp_path / "mem_prune.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)

    from sunday.memory.repository import SqlMemoryRepository

    repo = SqlMemoryRepository(session_factory)
    consolidator = MemoryConsolidator(session_factory, repo)
    now_naive = datetime.now(timezone.utc).replace(tzinfo=None)

    async with session_factory() as session:
        session.add_all(
            [
                MemoryItem(
                    id="m-expired",
                    account_id="acct-m",
                    owner_id="acct-m",
                    content="Temporary session note about build error",
                    memory_type=MemoryType.WORKING.value,
                    confidence=0.9,
                    importance=0.5,
                    status=MemoryStatus.ACTIVE.value,
                    expires_at=now_naive - timedelta(days=1),
                ),
                MemoryItem(
                    id="m-keep",
                    account_id="acct-m",
                    owner_id="acct-m",
                    content="User prefers concise Python code examples",
                    memory_type=MemoryType.PREFERENCE.value,
                    confidence=0.95,
                    importance=0.8,
                    status=MemoryStatus.ACTIVE.value,
                ),
                MemoryItem(
                    id="m-dup",
                    account_id="acct-m",
                    owner_id="acct-m",
                    content="User prefers concise Python code examples!",
                    memory_type=MemoryType.PREFERENCE.value,
                    confidence=0.70,
                    importance=0.5,
                    status=MemoryStatus.ACTIVE.value,
                ),
            ]
        )
        await session.commit()

    stats = await consolidator.prune_redundant_and_stale(account_id="acct-m", owner_id="acct-m")
    assert stats["expired_archived"] == 1
    assert stats["duplicates_archived"] == 1
    assert stats["active_remaining"] == 1
    await engine.dispose()


# ---------------------------------------------------------------------------
# Area 5: Canary / smoke health checks
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_health_monitor_run_canary_checks_publishes_events(tmp_path: Path):
    hm = SystemHealthMonitor()
    repo = ExecutionEventRepository(tmp_path / "canary_events.db")
    pub = AuthoritativeOutcomePublisher(repo)

    fake_gw = SimpleNamespace(
        catalog=SimpleNamespace(
            list=lambda: [SimpleNamespace(id="ollama:qwen", enabled=True)]
        )
    )
    report = await hm.run_canary_checks(
        model_gateway=fake_gw,
        session_factory=None,
        account_id="acct-canary",
        event_publisher=pub,
    )
    assert report["passed"] >= 2
    assert len(report["probes"]) == 4

    events = repo.query(account_id="acct-canary", limit=20)
    assert len(events) == 4
    assert all(ev.source_component == "canary_probe" for ev in events)
