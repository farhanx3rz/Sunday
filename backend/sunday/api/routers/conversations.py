"""Shared cross-device conversation history API routes."""
from __future__ import annotations

from typing import Any, Dict, List, Optional
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import or_, select

from sunday.core.security import require_auth
from sunday.db.connection import get_session_factory
from sunday.db.models import Conversation, Message
from sunday.memory.session_recall import get_session_recall_store
from sunday.memory.user_model import get_dialectic_user_model
from sunday.api import runtime

router = APIRouter(tags=["conversations"])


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
    acc_str = str(runtime._account_id(auth))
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

    acc_uuid = runtime._account_id(auth)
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


class ConversationRenameRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(..., min_length=1, max_length=200)


@router.patch("/conversations/{conversation_id}")
async def rename_conversation(
    conversation_id: str,
    payload: ConversationRenameRequest,
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    """Rename a caller-owned conversation."""
    try:
        uid = uuid.UUID(conversation_id)
    except ValueError:
        return JSONResponse(status_code=400, content={"error": "invalid_conversation_id"})

    clean_title = payload.title.strip()
    if not clean_title:
        raise HTTPException(status_code=400, detail="Conversation title must not be empty.")

    acc_uuid = runtime._account_id(auth)
    factory = get_session_factory()
    async with factory() as session:
        conv = (
            await session.execute(select(Conversation).where(Conversation.id == str(uid)))
        ).scalar_one_or_none()
        if conv is None or not _conversation_belongs_to_account(conv, acc_uuid):
            return JSONResponse(status_code=404, content={"error": "conversation_not_found"})

        conv.title = clean_title
        await session.commit()
        await session.refresh(conv)

    return {
        "id": str(conv.id),
        "title": conv.title or "Sunday Conversation",
        "created_at": conv.created_at.isoformat() if conv.created_at else None,
        "updated_at": conv.updated_at.isoformat() if conv.updated_at else None,
    }


@router.delete("/conversations/{conversation_id}")
async def delete_conversation(
    conversation_id: str,
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    """Delete a caller-owned conversation and cascade-delete its messages."""
    try:
        uid = uuid.UUID(conversation_id)
    except ValueError:
        return JSONResponse(status_code=400, content={"error": "invalid_conversation_id"})

    acc_uuid = runtime._account_id(auth)
    factory = get_session_factory()
    async with factory() as session:
        conv = (
            await session.execute(select(Conversation).where(Conversation.id == str(uid)))
        ).scalar_one_or_none()
        if conv is None or not _conversation_belongs_to_account(conv, acc_uuid):
            return JSONResponse(status_code=404, content={"error": "conversation_not_found"})

        await session.delete(conv)
        await session.commit()

    return {"deleted": True, "conversation_id": str(uid)}


class SessionIndexRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    session_id: str = Field(..., min_length=1, max_length=128)
    role: str = Field(default="user", min_length=1, max_length=32)
    content: str = Field(..., min_length=1, max_length=20000)
    summary: str = Field(default="", max_length=2000)


class UserModelUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    category: str = Field(..., min_length=1, max_length=64)
    key: str = Field(..., min_length=1, max_length=128)
    value: Any = True
    note: Optional[str] = Field(default=None, max_length=500)


@router.post("/memory/sessions/index")
async def index_session_turn(
    payload: SessionIndexRequest,
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    acc_str = str(runtime._account_id(auth))
    res = get_session_recall_store().index_turn(
        acc_str,
        payload.session_id,
        payload.role,
        payload.content,
        summary=payload.summary,
    )
    return {"indexed": True, "record": res}


@router.get("/memory/sessions/search")
async def search_session_recall(
    q: str = Query(..., min_length=1, max_length=500),
    session_id: Optional[str] = Query(default=None),
    limit: int = Query(default=10, ge=1, le=50),
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    acc_str = str(runtime._account_id(auth))
    hits = get_session_recall_store().search(acc_str, q, limit=limit, session_id=session_id)
    return {"query": q, "results": hits}


@router.get("/memory/sessions/{session_id}/summary")
async def get_session_summary(
    session_id: str,
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    acc_str = str(runtime._account_id(auth))
    return get_session_recall_store().summarize_session(acc_str, session_id)


@router.get("/memory/user-model")
async def get_user_model(auth: Any = Depends(require_auth)) -> Dict[str, Any]:
    acc_str = str(runtime._account_id(auth))
    return {"user_model": get_dialectic_user_model().get_profile(acc_str)}


@router.post("/memory/user-model/update")
async def update_user_model(
    payload: UserModelUpdateRequest,
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    acc_str = str(runtime._account_id(auth))
    try:
        prof = get_dialectic_user_model().record_signal(
            acc_str,
            category=payload.category,
            key=payload.key,
            value=payload.value,
            note=payload.note,
        )
        return {"user_model": prof}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
