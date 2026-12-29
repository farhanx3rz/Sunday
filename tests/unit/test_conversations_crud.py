"""Tests for conversation rename/delete endpoints and empty stream error emission."""

from __future__ import annotations

import json
import uuid
from typing import Any, Dict

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from sunday.api import runtime
from sunday.api.app import app
from sunday.api.routers import conversations as conversations_router
from sunday.core.security import TokenRecord, verify_token
from sunday.db.connection import Base
from sunday.db.models import Conversation, Message
from sunday.intelligence.model_gateway import ModelGateway
from sunday.intelligence.modes import OfflineLock
from sunday.intelligence.types import StreamChunk


@pytest.fixture()
async def conv_db_client(monkeypatch, tmp_path):
    db_path = tmp_path / "conv_crud.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path.as_posix()}", future=True)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    session_factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(conversations_router, "get_session_factory", lambda: session_factory)

    caller_account = uuid.UUID("11111111-aaaa-4000-8000-111111111111")
    other_account = uuid.UUID("22222222-bbbb-4000-8000-222222222222")
    monkeypatch.setattr(runtime, "_account_id", lambda _auth: caller_account)
    app.dependency_overrides[verify_token] = lambda: TokenRecord(
        token_hash="test-hash",
        name="test-user",
        scope="admin",
    )

    conv_id = str(uuid.uuid4())
    other_conv_id = str(uuid.uuid4())
    async with session_factory() as session:
        session.add(Conversation(id=conv_id, account_id=str(caller_account), owner_id=str(caller_account), title="Original Title"))
        session.add(Message(id=str(uuid.uuid4()), conversation_id=conv_id, role="user", content="Hello"))
        session.add(Message(id=str(uuid.uuid4()), conversation_id=conv_id, role="assistant", content="Hi there"))
        session.add(Conversation(id=other_conv_id, account_id=str(other_account), owner_id=str(other_account), title="Other User Chat"))
        await session.commit()

    yield TestClient(app), session_factory, conv_id, other_conv_id

    app.dependency_overrides.clear()
    await engine.dispose()


@pytest.mark.asyncio
async def test_conversation_rename_and_delete_crud(conv_db_client):
    client, session_factory, conv_id, other_conv_id = conv_db_client

    # 1. List only caller-owned conversations
    list_resp = client.get("/conversations")
    assert list_resp.status_code == 200
    ids = [c["id"] for c in list_resp.json()["conversations"]]
    assert conv_id in ids
    assert other_conv_id not in ids

    # 2. Rename caller conversation
    rename_resp = client.patch(f"/conversations/{conv_id}", json={"title": "Renamed Thread"})
    assert rename_resp.status_code == 200
    assert rename_resp.json()["title"] == "Renamed Thread"

    # 3. Reject blank title, invalid UUID, and other account's conversation
    assert client.patch(f"/conversations/{conv_id}", json={"title": "   "}).status_code == 400
    assert client.patch("/conversations/not-a-uuid", json={"title": "Test"}).status_code == 400
    assert client.patch(f"/conversations/{other_conv_id}", json={"title": "Hijack"}).status_code == 404

    # 4. Delete other account's or invalid UUID returns 404/400
    assert client.delete(f"/conversations/{other_conv_id}").status_code == 404
    assert client.delete("/conversations/not-a-uuid").status_code == 400

    # 5. Delete caller conversation and verify cascade
    del_resp = client.delete(f"/conversations/{conv_id}")
    assert del_resp.status_code == 200
    assert del_resp.json() == {"deleted": True, "conversation_id": conv_id}

    # Deleting again returns 404, messages are gone
    assert client.delete(f"/conversations/{conv_id}").status_code == 404
    assert client.get(f"/conversations/{conv_id}/messages").status_code == 404


def test_conversation_stream_emits_error_when_model_returns_empty(monkeypatch, tmp_path):
    monkeypatch.setenv("SUNDAY_CREDENTIALS_FILE", str(tmp_path / "creds.enc"))
    monkeypatch.setenv("SUNDAY_SECURITY_STATE_FILE", str(tmp_path / "sec.json"))
    monkeypatch.setenv("SUNDAY_VAULT_KEY", "test-vault-key-123456")

    from sunday.core.config import settings
    from sunday.core.network_policy import network_policy

    orig_mode = settings.operating_mode
    orig_lock = settings.offline_lock
    settings.operating_mode = "online"
    settings.offline_lock = "unlocked"
    network_policy.state_store.save(OfflineLock.UNLOCKED, reason="test", enforcement_level="app_level")

    gw = ModelGateway()
    gw.credential_resolver.set_api_key("my_gpu", "test-key")
    gw.credential_resolver.set_base_url("my_gpu", "https://fake-gpu.modal.run/v1")
    gw.sync_my_gpu_models(selected_model="brutal-ai/qwen3.8-27b-abliterated:q4km")

    async def _empty_stream(*_args: Any, **_kwargs: Any):
        yield StreamChunk(text="", done=True, metadata={"empty_content": True})

    monkeypatch.setattr(gw, "stream", _empty_stream)
    monkeypatch.setattr(runtime, "_model_gateway", gw)
    app.dependency_overrides[verify_token] = lambda: TokenRecord(
        token_hash="test-hash",
        name="test-user",
        scope="admin",
    )

    try:
        client = TestClient(app)
        with client.stream(
            "POST",
            "/conversation/stream",
            json={
                "message": "Hello there",
                "provider": "my_gpu",
                "model": "brutal-ai/qwen3.8-27b-abliterated:q4km",
            },
        ) as resp:
            assert resp.status_code == 200
            frames = [
                json.loads(line[6:])
                for line in resp.iter_lines()
                if line.startswith("data: ")
            ]

        types = [f.get("type") for f in frames]
        assert "error" in types
        assert "done" not in types
    finally:
        app.dependency_overrides.clear()
        settings.operating_mode = orig_mode
        settings.offline_lock = orig_lock
