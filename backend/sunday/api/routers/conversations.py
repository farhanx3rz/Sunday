"""Shared cross-device conversation history API routes."""
from __future__ import annotations

import importlib
from typing import Any, Dict, List
import uuid

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse
from sqlalchemy import or_, select

from sunday.core.security import require_auth
from sunday.db.connection import get_session_factory
from sunday.db.models import Conversation, Message

router = APIRouter(tags=["conversations"])


def _app_mod():
    return importlib.import_module("sunday.api.app")


def _conversation_belongs_to_account(conv: Conversation, account_id: uuid.UUID) -> bool:
    acc_str = str(account_id)
    conv_acc = getattr(conv, "account_id", None)
    conv_owner = getattr(conv, "owner_id", None)
    if conv_acc is not None and str(conv_acc) == acc_str:
        return True
    if conv_owner is not None and str(conv_owner) == acc_str:
        return True
    return False


@router.get("/conversations")
async def list_conversations(
    limit: int = Query(default=50, ge=1, le=200),
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    """List conversations belonging to the authenticated account, newest first."""
    acc_str = str(_app_mod()._account_id(auth))
    factory = get_session_factory()
    async with factory() as session:
        stmt = (
            select(Conversation)
            .where(or_(Conversation.account_id == acc_str, Conversation.owner_id == acc_str))
            .order_by(Conversation.updated_at.desc())
            .limit(limit)
        )
        rows = (await session.execute(stmt)).scalars().all()

    items: List[Dict[str, Any]] = [
        {
            "id": str(c.id),
            "title": c.title or "Sunday Conversation",
            "created_at": c.created_at.isoformat() if c.created_at else None,
            "updated_at": c.updated_at.isoformat() if c.updated_at else None,
        }
        for c in rows
    ]
    return {"conversations": items}


@router.get("/conversations/{conversation_id}/messages")
async def get_conversation_messages(
    conversation_id: str,
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    """Fetch chronological messages for a caller-owned conversation."""
    try:
        uid = uuid.UUID(conversation_id)
    except ValueError:
        return JSONResponse(status_code=400, content={"error": "invalid_conversation_id"})

    acc_uuid = _app_mod()._account_id(auth)
    factory = get_session_factory()
    async with factory() as session:
        conv = (
            await session.execute(select(Conversation).where(Conversation.id == str(uid)))
        ).scalar_one_or_none()
        if conv is None or not _conversation_belongs_to_account(conv, acc_uuid):
            return JSONResponse(status_code=404, content={"error": "conversation_not_found"})

        msg_stmt = (
            select(Message)
            .where(Message.conversation_id == str(uid))
            .order_by(Message.created_at.asc())
        )
        msgs = (await session.execute(msg_stmt)).scalars().all()

    return {
        "conversation_id": str(conv.id),
        "title": conv.title or "Sunday Conversation",
        "messages": [
            {
                "id": str(m.id),
                "role": m.role,
                "content": m.content,
                "created_at": m.created_at.isoformat() if m.created_at else None,
            }
            for m in msgs
        ],
    }
