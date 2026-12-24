"""REST API routes for 24-channel messaging adapters, DM pairing, outbound dispatch, and push alerts."""

from __future__ import annotations

from typing import Any, Dict, Optional
import json
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from sunday.channels import get_channel_gateway
from sunday.core.security import require_auth, require_scope
from sunday.devices.push import get_push_service
from sunday.api import runtime

router = APIRouter(tags=["channels"])


class ChannelApprovalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sender_id: str = Field(..., min_length=1, max_length=128)
    approval_id: str = Field(..., min_length=1, max_length=128)
    proposal_hash: str = Field(..., pattern=r"^[a-fA-F0-9]{64}$")
    expected_proposal_hash: str = Field(..., pattern=r"^[a-fA-F0-9]{64}$")
    decision: str = Field(..., pattern=r"^(approve|reject)$")


class ChannelConfigureRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: Optional[bool] = None
    webhook_secret: Optional[str] = Field(default=None, max_length=256)
    outbound_url: Optional[str] = Field(default=None, max_length=512)


class ChannelPairingDecisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pairing_code: str = Field(..., min_length=4, max_length=16)


class ChannelSendRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    chat_id: str = Field(..., min_length=1, max_length=256)
    text: str = Field(..., min_length=1, max_length=8000)
    reply_to_message_id: Optional[str] = Field(default=None, max_length=128)


class PushSubscriptionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    platform: str = Field(..., min_length=2, max_length=32)
    endpoint_or_token: str = Field(..., min_length=4, max_length=512)


def _account_name(auth: Any) -> str:
    if isinstance(auth, dict):
        return str(auth.get("account_id") or auth.get("sub") or auth.get("name") or "default")
    return str(
        getattr(auth, "account_id", None)
        or getattr(auth, "sub", None)
        or getattr(auth, "name", None)
        or getattr(auth, "id", None)
        or "default"
    )


async def _verify_device_ownership(device_id: str, auth: Any, *, require_existing: bool = False) -> None:
    existing_sub = get_push_service().get_subscription(device_id)
    caller_name = _account_name(auth)
    if existing_sub is not None and existing_sub.get("account_id") != caller_name:
        raise HTTPException(status_code=403, detail="Device does not belong to authenticated account")

    repo = runtime.get_device_repository() if hasattr(runtime, "get_device_repository") else None
    dev = None
    if repo is not None:
        try:
            dev_uuid = UUID(str(device_id))
        except ValueError:
            dev_uuid = None
        if dev_uuid is not None:
            acc_uuid = runtime._account_id(auth)
            dev = await repo.get_device(dev_uuid)
            if dev is not None and str(dev.account_id) != str(acc_uuid):
                raise HTTPException(status_code=403, detail="Device does not belong to authenticated account")

    if require_existing and dev is None and existing_sub is None:
        raise HTTPException(status_code=403, detail="Device is not registered to authenticated account")


@router.get("/channels")
async def list_channels(auth: Any = Depends(require_auth)) -> Dict[str, Any]:
    return {"channels": get_channel_gateway().list_channels()}


@router.post("/channels/{channel_id}/configure")
async def configure_channel(
    channel_id: str,
    payload: ChannelConfigureRequest,
    auth: Any = Depends(require_scope("desktop", "admin")),
) -> Dict[str, Any]:
    res = get_channel_gateway().configure_channel(
        channel_id,
        enabled=payload.enabled,
        webhook_secret=payload.webhook_secret,
        outbound_url=payload.outbound_url,
    )
    if not res.get("configured"):
        raise HTTPException(status_code=404, detail=res)
    return res


@router.get("/channels/pairings")
async def list_channel_pairings(
    channel_id: Optional[str] = Query(default=None),
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    return {"pairings": get_channel_gateway().list_pending_pairings(channel_id=channel_id)}


@router.post("/channels/{channel_id}/pairings/approve")
async def approve_channel_pairing(
    channel_id: str,
    payload: ChannelPairingDecisionRequest,
    auth: Any = Depends(require_scope("desktop", "admin")),
) -> Dict[str, Any]:
    res = get_channel_gateway().approve_pairing(channel_id, payload.pairing_code, _account_name(auth))
    if not res.get("approved"):
        raise HTTPException(status_code=404, detail=res)
    return res


@router.post("/channels/{channel_id}/pairings/reject")
async def reject_channel_pairing(
    channel_id: str,
    payload: ChannelPairingDecisionRequest,
    auth: Any = Depends(require_scope("desktop", "admin")),
) -> Dict[str, Any]:
    res = get_channel_gateway().reject_pairing(channel_id, payload.pairing_code)
    if not res.get("rejected"):
        raise HTTPException(status_code=404, detail=res)
    return res


@router.post("/channels/{channel_id}/send")
async def send_channel_message(
    channel_id: str,
    payload: ChannelSendRequest,
    auth: Any = Depends(require_scope("desktop", "admin")),
) -> Dict[str, Any]:
    res = get_channel_gateway().send_outbound(
        channel_id,
        payload.chat_id,
        payload.text,
        reply_to_message_id=payload.reply_to_message_id,
        require_delivery_target=True,
    )
    if not res.get("sent"):
        status = 403 if res.get("error") == "offline_lock_blocked" else 400
        raise HTTPException(status_code=status, detail=res)
    return res


@router.get("/channels/outbound")
async def list_channel_outbound(
    limit: int = Query(default=50, ge=1, le=200),
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    return {"messages": get_channel_gateway().list_outbound(limit=limit)}


@router.post("/channels/{channel_id}/webhook")
async def channel_webhook(
    channel_id: str,
    request: Request,
) -> Dict[str, Any]:
    raw_body = await request.body()
    try:
        payload = json.loads(raw_body.decode("utf-8")) if raw_body else {}
    except Exception:
        raise HTTPException(status_code=400, detail={"accepted": False, "error": "invalid_json"})
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail={"accepted": False, "error": "invalid_payload_type"})

    secret_header = (
        request.headers.get("x-telegram-bot-api-secret-token")
        or request.headers.get("x-webhook-secret")
        or request.headers.get("x-hub-signature-256")
        or request.headers.get("x-slack-signature")
    )
    res = get_channel_gateway().handle_inbound(
        channel_id,
        payload,
        secret_token=secret_header,
        raw_body=raw_body,
        headers=dict(request.headers),
        require_webhook_secret=True,
    )
    if not res.get("accepted"):
        status = (
            403
            if res.get("error")
            in {"sender_not_allowlisted", "invalid_webhook_secret", "webhook_secret_not_configured"}
            else 400
        )
        raise HTTPException(status_code=status, detail=res)
    return res


@router.post("/channels/{channel_id}/approval-action")
async def channel_approval_action(
    channel_id: str,
    payload: ChannelApprovalRequest,
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    rt = runtime.get_tool_executor() if hasattr(runtime, "get_tool_executor") else None
    store = getattr(rt, "approval_store", None) if rt is not None else None
    if store is None:
        raise HTTPException(status_code=503, detail={"error": "approval_store_unavailable"})
    try:
        app_uuid = UUID(payload.approval_id)
    except ValueError:
        raise HTTPException(status_code=400, detail={"error": "invalid_approval_id"})
    rec = store.get(app_uuid)
    if rec is None:
        raise HTTPException(status_code=404, detail={"error": "approval_not_found"})
    acc_str = str(runtime._account_id(auth))
    if rec.account_id != acc_str and rec.account_id != _account_name(auth):
        raise HTTPException(status_code=403, detail={"error": "approval_account_mismatch"})

    res = get_channel_gateway().verify_and_decide_approval(
        channel_id=channel_id,
        sender_id=payload.sender_id,
        approval_id=payload.approval_id,
        proposal_hash=payload.proposal_hash,
        expected_proposal_hash=rec.proposal_hash,
        decision=payload.decision,
    )
    if not res.get("ok"):
        status = 403 if res.get("error") == "sender_not_allowlisted" else 409
        raise HTTPException(status_code=status, detail=res)
    try:
        if payload.decision == "approve":
            store.approve(app_uuid, actor=f"channel:{channel_id}:{payload.sender_id}", client_id=f"channel:{channel_id}")
        else:
            store.reject(app_uuid, actor=f"channel:{channel_id}:{payload.sender_id}", reason=f"Rejected via {channel_id}")
    except Exception as exc:
        raise HTTPException(status_code=409, detail={"error": "approval_state_conflict", "detail": str(exc)})
    return res


@router.post("/devices/{device_id}/push-subscription")
async def register_device_push_subscription(
    device_id: str,
    payload: PushSubscriptionRequest,
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    await _verify_device_ownership(device_id, auth)
    sub = get_push_service().register_subscription(
        device_id=device_id,
        account_id=_account_name(auth),
        platform=payload.platform,
        endpoint_or_token=payload.endpoint_or_token,
    )
    return {"registered": True, "subscription": sub}


@router.get("/devices/{device_id}/notifications")
async def get_device_notifications(
    device_id: str,
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    await _verify_device_ownership(device_id, auth, require_existing=True)
    return {"device_id": device_id, "notifications": get_push_service().list_notifications(device_id)}
