"""WebRTC 120fps signaling proxy over Sunday's existing outbound device WebSocket."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import os
import time
from typing import Any, Dict, Optional
import uuid

from fastapi import APIRouter, Body, Depends, HTTPException, Request

from sunday.api import runtime
from sunday.core.network_policy import network_policy
from sunday.core.security import require_auth
from sunday.device_protocol.contracts import DeviceStreamSignal

router = APIRouter(tags=["stream"])


def _build_ice_config(device_id: str) -> Dict[str, Any]:
    """Mint ephemeral coturn REST credentials (RFC 5766) when SUNDAY_TURN_HOST is configured."""
    host = os.environ.get("SUNDAY_TURN_HOST", "").strip()
    if not host:
        return {"iceServers": [], "stunServer": None, "turnEnabled": False}

    raw_port = os.environ.get("SUNDAY_TURN_PORT", "3478").strip() or "3478"
    try:
        port = int(raw_port)
    except ValueError:
        port = 3478
    if port <= 0 or port > 65535:
        port = 3478

    secret = os.environ.get("SUNDAY_TURN_SECRET", "").strip()
    raw_ttl = os.environ.get("SUNDAY_TURN_TTL_SECONDS", "3600").strip() or "3600"
    try:
        ttl = max(60, min(86400, int(raw_ttl)))
    except ValueError:
        ttl = 3600

    ice_servers: list[Dict[str, Any]] = [{"urls": [f"stun:{host}:{port}"]}]
    turn_enabled = bool(secret)
    if secret:
        expiry = int(time.time()) + ttl
        username = f"{expiry}:sunday-{device_id[:8]}"
        digest = hmac.new(secret.encode("utf-8"), username.encode("utf-8"), hashlib.sha1).digest()
        credential = base64.b64encode(digest).decode("ascii")
        ice_servers.append(
            {
                "urls": [
                    f"turn:{host}:{port}?transport=udp",
                    f"turn:{host}:{port}?transport=tcp",
                ],
                "username": username,
                "credential": credential,
            }
        )

    return {
        "iceServers": ice_servers,
        "stunServer": {"host": host, "port": port},
        "turnEnabled": turn_enabled,
    }


def _is_loopback_request(request: Request) -> bool:
    host = request.client.host if request.client else None
    return host in {"127.0.0.1", "::1", "localhost", "testclient"}


async def proxy_stream_signal_for_account(
    account_id: uuid.UUID,
    device_id: str,
    action: str,
    payload: Optional[Dict[str, Any]],
    *,
    allow_when_locked: bool = False,
    timeout: float = 15.0,
) -> Dict[str, Any]:
    try:
        dev_uid = uuid.UUID(device_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="invalid device_id") from exc

    devices = await runtime.get_device_repository().list_devices_detailed(account_id)
    dev_row = next((d for d in devices if d["id"] == str(dev_uid) and not d.get("revoked")), None)
    if dev_row is None:
        raise HTTPException(status_code=404, detail="device not found")

    try:
        locked = network_policy.state_store.load().offline_lock.value == "locked"
    except Exception:
        locked = True
    if locked and not allow_when_locked:
        raise HTTPException(status_code=403, detail="OFFLINE LOCK active")

    async with runtime._device_connections_lock:
        ws = runtime._device_connections.get(dev_uid)
    if ws is None:
        raise HTTPException(status_code=503, detail="Paired PC worker is offline")

    req_id = uuid.uuid4().hex
    loop = asyncio.get_running_loop()
    fut: asyncio.Future[Dict[str, Any]] = loop.create_future()
    runtime._pending_stream_signals[req_id] = fut
    runtime._pending_stream_signal_owners[req_id] = dev_uid

    msg = DeviceStreamSignal(
        request_id=req_id,
        device_id=dev_uid,
        action=action,  # type: ignore[arg-type]
        payload=payload or {},
    )
    try:
        await ws.send_text(msg.model_dump_json())
        reply = await asyncio.wait_for(fut, timeout=timeout)
    except asyncio.TimeoutError as exc:
        raise HTTPException(status_code=504, detail="Stream signaling timed out") from exc
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Stream signaling failed: {exc}") from exc
    finally:
        runtime._pending_stream_signal_owners.pop(req_id, None)
        runtime._pending_stream_signals.pop(req_id, None)

    if not reply.get("ok", False):
        status_code = int(reply.get("status_code") or 500)
        detail = str(reply.get("error") or "Stream host error")
        raise HTTPException(status_code=status_code, detail=detail)
    data = reply.get("data")
    return data if isinstance(data, dict) else {}


async def _proxy_stream_signal(
    device_id: str,
    auth: Any,
    action: str,
    payload: Optional[Dict[str, Any]],
    *,
    request: Request,
    timeout: float = 15.0,
) -> Dict[str, Any]:
    return await proxy_stream_signal_for_account(
        runtime._account_id(auth),
        device_id,
        action,
        payload,
        allow_when_locked=_is_loopback_request(request),
        timeout=timeout,
    )


@router.get("/devices/{device_id}/stream/api/status")
async def stream_status(device_id: str, request: Request, auth: Any = Depends(require_auth)) -> Dict[str, Any]:
    data = await _proxy_stream_signal(device_id, auth, "status", {}, request=request)
    ice_cfg = _build_ice_config(device_id)
    out = dict(data)
    out["iceServers"] = ice_cfg["iceServers"]
    out["turnEnabled"] = ice_cfg["turnEnabled"]
    return out


@router.post("/devices/{device_id}/stream/api/offer")
async def stream_offer(
    device_id: str,
    request: Request,
    body: Dict[str, Any] = Body(...),
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    offer_payload = dict(body or {})
    ice_cfg = _build_ice_config(device_id)
    if "stunServer" not in offer_payload and ice_cfg["stunServer"] is not None:
        offer_payload["stunServer"] = ice_cfg["stunServer"]
    return await _proxy_stream_signal(device_id, auth, "offer", offer_payload, request=request, timeout=20.0)


@router.get("/devices/{device_id}/stream/api/sessions/{session_id}")
async def stream_session_diag(
    device_id: str,
    session_id: str,
    request: Request,
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    return await _proxy_stream_signal(
        device_id,
        auth,
        "session_diag",
        {"sessionId": session_id},
        request=request,
    )


@router.get("/devices/{device_id}/stream/api/sessions/{session_id}/stats")
async def stream_session_stats(
    device_id: str,
    session_id: str,
    request: Request,
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    return await _proxy_stream_signal(
        device_id,
        auth,
        "session_diag",
        {"sessionId": session_id},
        request=request,
    )


@router.patch("/devices/{device_id}/stream/api/sessions/{session_id}")
async def stream_session_update(
    device_id: str,
    session_id: str,
    request: Request,
    body: Dict[str, Any] = Body(default_factory=dict),
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    payload = dict(body or {})
    payload["sessionId"] = session_id
    return await _proxy_stream_signal(device_id, auth, "session_update", payload, request=request)


@router.post("/devices/{device_id}/stream/api/sessions/{session_id}/display")
async def stream_session_switch_display(
    device_id: str,
    session_id: str,
    request: Request,
    body: Dict[str, Any] = Body(default_factory=dict),
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    payload = dict(body or {})
    payload["sessionId"] = session_id
    return await _proxy_stream_signal(device_id, auth, "session_update", payload, request=request)


@router.post("/devices/{device_id}/stream/api/sessions/{session_id}/stream")
async def stream_session_update_post(
    device_id: str,
    session_id: str,
    request: Request,
    body: Dict[str, Any] = Body(default_factory=dict),
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    payload = dict(body or {})
    payload["sessionId"] = session_id
    return await _proxy_stream_signal(device_id, auth, "session_update", payload, request=request)


@router.delete("/devices/{device_id}/stream/api/sessions/{session_id}")
async def stream_session_close(
    device_id: str,
    session_id: str,
    request: Request,
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    return await _proxy_stream_signal(
        device_id,
        auth,
        "session_close",
        {"sessionId": session_id},
        request=request,
    )


@router.get("/devices/{device_id}/stream/api/control-state")
async def stream_control_state_get(
    device_id: str,
    request: Request,
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    return await _proxy_stream_signal(
        device_id,
        auth,
        "control_state",
        {"method": "GET"},
        request=request,
    )


@router.post("/devices/{device_id}/stream/api/control-state")
async def stream_control_state_post(
    device_id: str,
    request: Request,
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    return await _proxy_stream_signal(
        device_id,
        auth,
        "control_state",
        {"method": "POST"},
        request=request,
    )


@router.post("/devices/{device_id}/stream/stop")
async def stream_host_stop(
    device_id: str,
    request: Request,
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    return await _proxy_stream_signal(device_id, auth, "stop", {}, request=request)
