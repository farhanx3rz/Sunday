"""Integration tests for shared cross-device conversation history API."""

from datetime import datetime, timedelta, timezone
import uuid

import pytest
from fastapi.testclient import TestClient

from sunday.api.app import _account_id, app
from sunday.core.config import settings
from sunday.core.security import auth_rate_limiter, token_store
from sunday.db.connection import Base, get_session_factory, init_engine, reset_engine
from sunday.db.models import Conversation, Message


client = TestClient(app)


@pytest.mark.asyncio
async def test_conversations_list_messages_and_cross_account_isolation(tmp_path, monkeypatch):
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'conv_api.db'}"
    monkeypatch.setattr(settings, "database_url", db_url)
    reset_engine()
    init_engine(db_url)
    import sunday.db.connection as db_conn
    async with db_conn._engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    token_store.clear()
    auth_rate_limiter.clear()

    tok_a = await token_store.generate_token_async(name="alice-mobile", scope="mobile")
    tok_b = await token_store.generate_token_async(name="bob-desktop", scope="desktop")
    rec_a = await token_store.validate_token_async(tok_a)
    rec_b = await token_store.validate_token_async(tok_b)
    acc_a = str(_account_id(rec_a))
    acc_b = str(_account_id(rec_b))

    conv_a = str(uuid.uuid4())
    conv_b = str(uuid.uuid4())
    now = datetime.now(timezone.utc).replace(tzinfo=None)

    factory = get_session_factory()
    async with factory() as session:
        session.add(
            Conversation(
                id=conv_a,
                account_id=acc_a,
                owner_id=acc_a,
                title="Repository summary",
                created_at=now - timedelta(minutes=5),
                updated_at=now - timedelta(minutes=1),
            )
        )
        session.add(
            Conversation(
                id=conv_b,
                account_id=acc_b,
                owner_id=acc_b,
                title="Bob private thread",
                created_at=now - timedelta(minutes=10),
                updated_at=now - timedelta(minutes=2),
            )
        )
        session.add(
            Message(
                id=str(uuid.uuid4()),
                conversation_id=conv_a,
                role="user",
                content="Summarize latest repo changes",
                created_at=now - timedelta(minutes=4),
                updated_at=now - timedelta(minutes=4),
            )
        )
        session.add(
            Message(
                id=str(uuid.uuid4()),
                conversation_id=conv_a,
                role="assistant",
                content="All tests are passing.",
                created_at=now - timedelta(minutes=3),
                updated_at=now - timedelta(minutes=3),
            )
        )
        await session.commit()

    # Alice sees only her conversation
    res_list = client.get("/conversations", headers={"Authorization": f"Bearer {tok_a}"})
    assert res_list.status_code == 200
    convs = res_list.json()["conversations"]
    assert [c["id"] for c in convs] == [conv_a]
    assert convs[0]["title"] == "Repository summary"

    # Alice sees chronological messages in her conversation
    res_msgs = client.get(f"/conversations/{conv_a}/messages", headers={"Authorization": f"Bearer {tok_a}"})
    assert res_msgs.status_code == 200
    msgs = res_msgs.json()["messages"]
    assert [m["role"] for m in msgs] == ["user", "assistant"]
    assert msgs[0]["content"] == "Summarize latest repo changes"
    assert msgs[1]["content"] == "All tests are passing."

    # Bob gets 404 accessing Alice's conversation
    res_foreign = client.get(f"/conversations/{conv_a}/messages", headers={"Authorization": f"Bearer {tok_b}"})
    assert res_foreign.status_code == 404

    # Bad UUID returns 400
    res_bad = client.get("/conversations/not-a-uuid/messages", headers={"Authorization": f"Bearer {tok_a}"})
    assert res_bad.status_code == 400
