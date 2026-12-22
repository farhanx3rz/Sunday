"""Regression tests for all 4 bugs discovered during live E2E QA."""
from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from sunday.core.config import Settings
from sunday.intelligence.model_gateway import ModelGateway
from sunday.intelligence.providers import GrokProvider
from sunday.intelligence.providers.base import GenerationResult
from sunday.intelligence.router import PrivacyPolicyViolationError
from sunday.intelligence.task_classifier import PrivacyLevel, TaskClassifier


@pytest.mark.asyncio
async def test_bug1_classification_text_avoids_system_prompt_false_positive(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("SUNDAY_CREDENTIALS_FILE", str(tmp_path / "creds.enc"))
    monkeypatch.setenv("SUNDAY_SECURITY_STATE_FILE", str(tmp_path / "sec.json"))

    from sunday.core import config as cfg_mod

    cfg_mod.reset_settings()
    cfg_mod.settings.operating_mode = "online"
    cfg_mod.settings.offline_lock = "unlocked"

    gw = ModelGateway()
    grok = GrokProvider(api_key="xai-test-key")
    grok.generate = AsyncMock(
        return_value=GenerationResult(text="ok-rate-limiter", model="grok-3-mini", provider="grok")
    )
    gw.register_provider("grok", grok)

    # 1. Benign user message with classification_text succeeds even if assembled prompt has boilerplate words
    res = await gw.generate(
        "System note: do not store passwords or tokens.\n\nUser: Design a rate limiter.",
        provider="grok",
        model="grok-3-mini",
        hints={"classification_text": "Design a rate limiter."},
    )
    assert res.text == "ok-rate-limiter"

    # 2. Sensitive user message STILL blocked when classification_text contains api_key
    with pytest.raises(PrivacyPolicyViolationError):
        await gw.generate(
            "System note\n\nUser: Here is my api_key=sk-123",
            provider="grok",
            model="grok-3-mini",
            hints={"classification_text": "Here is my api_key=sk-123"},
        )


def test_bug1_conversation_prompt_with_memory_blocks_not_classified_sensitive() -> None:
    import importlib

    app_mod = importlib.import_module("sunday.api.app")
    prompt = app_mod._conversation_prompt(
        [],
        "Explain how TCP 3-way handshake works.",
        personal_context={
            "memory_active": True,
            "user_name": "QA",
            "profile_summary": "User prefers concise answers.",
            "core_blocks_text": "<human>QA</human>",
            "recalled_memories": [],
        },
    )
    req = TaskClassifier.classify(prompt)
    assert req.privacy_level not in {PrivacyLevel.PRIVATE, PrivacyLevel.SENSITIVE}


@pytest.mark.asyncio
async def test_bug2_fresh_sqlite_creates_tasks_table(tmp_path: Path) -> None:
    from sqlalchemy import text
    from sunday.db import connection, models

    db_file = tmp_path / "fresh_qa.db"
    url = f"sqlite+aiosqlite:///{db_file.as_posix()}"
    connection.reset_engine()
    connection.init_engine(url)
    try:
        async with connection._engine.begin() as conn:
            await conn.run_sync(models.Base.metadata.create_all)
        async with connection._engine.connect() as conn:
            row = await conn.execute(
                text("SELECT name FROM sqlite_master WHERE type='table' AND name='tasks'")
            )
            assert row.scalar_one_or_none() == "tasks"
    finally:
        connection.reset_engine()


def test_bug3_companion_auth_account_id_matches_app_account_id() -> None:
    import importlib
    from sunday.api.routers import companion as companion_router

    app_mod = importlib.import_module("sunday.api.app")
    fake_auth = SimpleNamespace(id="tok-123", name="desktop", account_id="different-acc", sub="sub-1")
    assert companion_router._auth_account_id(fake_auth) == str(app_mod._account_id(fake_auth))


def test_bug4_cors_auto_adds_tauri_http_origins_when_tauri_scheme_present() -> None:
    s = Settings(cors_allowed_origins="http://localhost:5173,tauri://localhost")
    assert "tauri://localhost" in s.cors_allowed_origins
    assert "http://tauri.localhost" in s.cors_allowed_origins
    assert "https://tauri.localhost" in s.cors_allowed_origins

    # TestClient OPTIONS preflight with http://tauri.localhost returns 200
    from fastapi.testclient import TestClient
    import importlib

    app_mod = importlib.import_module("sunday.api.app")
    assert "http://tauri.localhost" in app_mod._explicit_cors_origins
    client = TestClient(app_mod.app, raise_server_exceptions=False)
    res = client.options(
        "/voice/desktop-session",
        headers={
            "Origin": "http://tauri.localhost",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "Content-Type, Authorization",
        },
    )
    assert res.status_code == 200
