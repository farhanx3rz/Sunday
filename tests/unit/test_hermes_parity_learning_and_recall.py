"""Tests for FTS5 cross-session recall, dialectic user model, closed skill-learning loop, and SKILL.md (Pillar 4)."""

from __future__ import annotations

import importlib
import uuid

from fastapi.testclient import TestClient

from sunday.core.security import require_auth
from sunday.memory.session_recall import SessionRecallStore
from sunday.memory.user_model import DialecticUserModel
from sunday.skills.learning_loop import SkillLearningLoop
from sunday.skills.models import SkillDefinition, SkillStepTemplate


def test_fts5_session_recall_and_account_isolation() -> None:
    store = SessionRecallStore(":memory:")
    store.index_turn("acct-a", "sess-1", "user", "Configure kubernetes ingress with TLS certificates")
    store.index_turn("acct-a", "sess-1", "assistant", "Generated ingress manifest and cert-manager issuer")
    store.index_turn("acct-b", "sess-2", "user", "Secret kubernetes credentials for account B")

    hits_a = store.search("acct-a", "kubernetes certificates")
    assert len(hits_a) >= 1
    assert all(h["session_id"] == "sess-1" for h in hits_a)
    assert "kubernetes" in hits_a[0]["content"].lower()

    summary = store.summarize_session("acct-a", "sess-1")
    assert summary["turn_count"] == 2
    assert "kubernetes" in summary["summary"].lower()


def test_dialectic_user_model_and_nudges() -> None:
    um = DialecticUserModel()
    um.record_signal("acct-1", category="expertise", key="rust_tauri", value="advanced", note="Built Tauri v2 overlay")
    prof = um.record_signal("acct-1", category="expertise", key="rust_tauri", value="expert")
    assert prof["expertise"]["rust_tauri"]["evidence_count"] == 2
    assert prof["expertise"]["rust_tauri"]["confidence"] == 0.7

    nudges = um.generate_memory_nudges(
        ["Always run pytest before committing", "We are deploying the Sunday Cloud repo"]
    )
    assert {n["category"] for n in nudges} == {"preferences", "active_projects"}


def test_skill_learning_loop_and_agentskills_roundtrip(tmp_path) -> None:
    loop = SkillLearningLoop(tmp_path / "learning.db")
    skill = SkillDefinition(
        skill_id="learned.repo_check",
        name="Repo Check",
        description="List repository files and verify status.",
        version="1.0.0",
        required_tool_ids=["files.list_dir"],
        steps=[SkillStepTemplate(step_id="step-1", tool_id="files.list_dir", description="List workspace root")],
        verification_checks=["Exit code is 0"],
    )
    stats = loop.record_execution(
        skill.skill_id,
        success=False,
        latency_ms=42.5,
        error_summary="Permission denied on locked dir",
        user_feedback="Skip locked dirs",
    )
    assert stats["runs"] == 1
    assert stats["failures"] == 1

    refined = loop.refine_skill_definition(
        skill,
        failure_reason="Permission denied on locked dir",
        user_feedback="Skip locked dirs",
    )
    assert refined.version == "1.0.1"
    assert any("Permission denied" in p for p in refined.preconditions)
    assert any("Skip locked dirs" in c for c in refined.verification_checks)

    md = loop.export_agentskills_md(refined)
    assert "name: Repo Check" in md
    assert "allowed-tools: [files.list_dir]" in md
    reimported = loop.import_agentskills_md(md, skill_id="imported.repo_check_v2")
    assert reimported.skill_id == "imported.repo_check_v2"
    assert reimported.version == "1.0.1"
    assert reimported.required_tool_ids == ["files.list_dir"]


def test_recall_and_skill_learning_rest_endpoints(tmp_path, monkeypatch) -> None:
    import asyncio
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
    from sunday.db.connection import Base
    from sunday.skills import SkillService, SqlSkillRepository

    db_url = f"sqlite+aiosqlite:///{(tmp_path / 'hermes_skills.db').as_posix()}"
    monkeypatch.setenv("SUNDAY_DATABASE_URL", db_url)
    engine = create_async_engine(db_url, connect_args={"check_same_thread": False})

    async def _init_db() -> None:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    asyncio.run(_init_db())
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    app_mod = importlib.import_module("sunday.api.app")
    old_auth = app_mod.app.dependency_overrides.get(require_auth)
    old_skill_svc = app_mod.get_skill_service
    acc_uuid = str(uuid.uuid5(uuid.NAMESPACE_URL, "hermes-parity-owner"))
    app_mod.app.dependency_overrides[require_auth] = lambda: {"sub": acc_uuid, "account_id": acc_uuid}
    skill_svc = SkillService(repository=SqlSkillRepository(factory), tool_executor=app_mod.get_tool_executor())
    app_mod.get_skill_service = lambda: skill_svc
    try:
        with TestClient(app_mod.app) as client:
            idx = client.post(
                "/memory/sessions/index",
                json={"session_id": "s-100", "role": "user", "content": "Optimize Kokoro TTS latency on Windows"},
            )
            assert idx.status_code == 200

            srch = client.get("/memory/sessions/search", params={"q": "Kokoro latency"})
            assert srch.status_code == 200
            assert len(srch.json()["results"]) >= 1

            summ = client.get("/memory/sessions/s-100/summary")
            assert summ.status_code == 200
            assert summ.json()["turn_count"] >= 1

            upd = client.post(
                "/memory/user-model/update",
                json={"category": "preferences", "key": "local_first", "value": True, "note": "Prefers local TTS"},
            )
            assert upd.status_code == 200
            assert upd.json()["user_model"]["preferences"]["local_first"]["value"] is True

            skill_id = f"imported.test_{uuid.uuid4().hex[:8]}"
            md = f"---\nname: Quick Audit\ndescription: Audit files safely.\nversion: 1.0.0\nallowed-tools: [files.list_dir]\n---\n\n1. **step-1** (`files.list_dir`): List root\n"
            imp = client.post("/skills/import-md", json={"markdown": md, "skill_id": skill_id})
            assert imp.status_code == 200

            exp = client.get(f"/skills/{skill_id}/export-md")
            assert exp.status_code == 200
            assert exp.json()["format"] == "agentskills.io"

            fb = client.post(
                f"/skills/{skill_id}/feedback",
                json={"success": False, "latency_ms": 12.0, "error_summary": "Timeout", "user_feedback": "Retry once", "refine": True},
            )
            assert fb.status_code == 200
            assert fb.json()["refined_skill"]["version"] == "1.0.1"
    finally:
        app_mod.get_skill_service = old_skill_svc
        if old_auth is None:
            app_mod.app.dependency_overrides.pop(require_auth, None)
        else:
            app_mod.app.dependency_overrides[require_auth] = old_auth
        asyncio.run(engine.dispose())
