"""REST API routes for multi-channel messaging adapters and mobile companion push alerts."""

from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from sunday.channels import get_channel_gateway
from sunday.core.security import require_auth
from sunday.devices.push import get_push_service

router = APIRouter(tags=["channels"])


class ChannelApprovalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sender_id: str = Field(..., min_length=1, max_length=128)
    approval_id: str = Field(..., min_length=1, max_length=128)
    proposal_hash: str = Field(..., pattern=r"^[a-fA-F0-9]{64}$")
    expected_proposal_hash: str = Field(..., pattern=r"^[a-fA-F0-9]{64}$")
    decision: str = Field(..., pattern=r"^(approve|reject)$")


class PushSubscriptionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    platform: str = Field(..., min_length=2, max_length=32)
    endpoint_or_token: str = Field(..., min_length=4, max_length=512)


def _account_name(auth: Any) -> str:
    if isinstance(auth, dict):
        return str(auth.get("account_id") or auth.get("sub") or "default")
    return str(getattr(auth, "account_id", None) or getattr(auth, "sub", None) or "default")


@router.get("/channels")
async def list_channels(auth: Any = Depends(require_auth)) -> Dict[str, Any]:
    return {"channels": get_channel_gateway().list_channels()}


@router.post("/channels/{channel_id}/webhook")
async def channel_webhook(
    channel_id: str,
    payload: Dict[str, Any],
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    res = get_channel_gateway().handle_inbound(channel_id, payload)
    if not res.get("accepted"):
        status = 403 if res.get("error") == "sender_not_allowlisted" else 400
        raise HTTPException(status_code=status, detail=res)
    return res


@router.post("/channels/{channel_id}/approval-action")
async def channel_approval_action(
    channel_id: str,
    payload: ChannelApprovalRequest,
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    res = get_channel_gateway().verify_and_decide_approval(
        channel_id=channel_id,
        sender_id=payload.sender_id,
        approval_id=payload.approval_id,
        proposal_hash=payload.proposal_hash,
        expected_proposal_hash=payload.expected_proposal_hash,
        decision=payload.decision,
    )
    if not res.get("ok"):
        status = 403 if res.get("error") == "sender_not_allowlisted" else 409
        raise HTTPException(status_code=status, detail=res)
    return res


@router.post("/devices/{device_id}/push-subscription")
async def register_device_push_subscription(
    device_id: str,
    payload: PushSubscriptionRequest,
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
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
    return {"device_id": device_id, "notifications": get_push_service().list_notifications(device_id)}
