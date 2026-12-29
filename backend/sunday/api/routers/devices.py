"""Paired PC worker enrollment, capability reporting, dispatch leases, and WebSocket channel router."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import hashlib
import hmac
import json
import logging
import os
import sqlite3
import sys
from typing import Any, Dict, Optional
import uuid

from fastapi import APIRouter, Depends, HTTPException, WebSocket, WebSocketDisconnect, status
from sqlalchemy.exc import SQLAlchemyError

from sunday.core.security import DatabaseAuthError, require_auth, require_scope
from sunday.device_protocol.contracts import (
    DeviceCapabilityReport,
    DeviceHello,
    DeviceHeartbeat,
    DeviceStreamSignalReply,
    DeviceTaskAck,
    DeviceTaskProgress,
    DeviceTaskReject,
    DeviceTaskResult,
    export_protocol_schemas,
)
from sunday.api import runtime

logger = logging.getLogger("sunday.api.routers.devices")

router = APIRouter(tags=["devices"])


@router.post("/devices/pairing-challenges")
async def create_device_pairing_challenge(auth: Any = Depends(require_scope("desktop", "mobile", "admin"))) -> Dict[str, Any]:
    challenge_id, secret, expires_at = await runtime.get_device_repository().create_challenge(runtime._account_id(auth))
    return {"challenge_id": str(challenge_id), "challenge": secret, "expires_at": expires_at.isoformat()}


@router.post("/devices/enroll")
async def enroll_device(payload: Dict[str, Any], auth: Any = Depends(require_scope("desktop", "admin"))) -> Dict[str, Any]:
    try:
        device, credential = await runtime.get_device_repository().enroll(
            runtime._account_id(auth),
            uuid.UUID(payload["challenge_id"]),
            payload["challenge"],
            payload.get("name", "Sunday PC Worker"),
        )
    except (KeyError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="invalid pairing enrollment") from exc
    return {"device_id": str(device.id), "credential": credential, "credential_epoch": device.credential_epoch}


@router.get("/devices/protocol/schemas")
async def get_device_protocol_schemas(auth: Any = Depends(require_auth)) -> Dict[str, Any]:
    return {"protocol_version": "1.0", "schemas": export_protocol_schemas()}


def _evaluate_all_capabilities_for_current_mode(account_id: Any = None) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]], dict[str, Any]]:
    """Evaluate all registered tools against the active autonomy, operating, and offline-lock policies."""
    from sunday.core.network_policy import network_policy
    from sunday.core.policies import PolicyDecision
    from sunday.security.action_gate import resolve_server_approved_roots
    from sunday.security.approvals import ApprovalStore
    from sunday.security.permission_broker import PermissionBroker
    from sunday.tools.registry import create_default_tool_registry

    autonomy_mode = str(getattr(runtime.settings, "autonomy_mode", "restricted") or "restricted").lower()
    if autonomy_mode not in {"restricted", "full_autonomy"}:
        autonomy_mode = "restricted"
    operating_mode = str(getattr(runtime.settings, "operating_mode", "local") or "local").lower()
    if operating_mode not in {"local", "online", "auto"}:
        operating_mode = "local"
    try:
        offline_lock = str(network_policy.state_store.load().offline_lock.value).lower()
    except (OSError, ValueError, RuntimeError) as exc:
        logger.warning("Offline lock read fallback to locked: %s", exc)
        offline_lock = "locked"

    try:
        te = runtime.get_tool_executor()
        reg = te.registry
        broker = te.broker
    except (RuntimeError, ValueError, OSError) as exc:
        logger.warning("Tool executor fallback to default registry: %s", exc)
        reg = create_default_tool_registry()
        broker = PermissionBroker(reg, ApprovalStore())

    approved_roots = resolve_server_approved_roots(runtime)
    acct_str = str(account_id) if account_id is not None else "default"
    probe_args = {
        "hwnd": 1,
        "binding_token": "capability-probe",
        "candidate": {"confidence": 0.95},
        "min_confidence": 0.70,
    }

    system_capabilities: list[dict[str, Any]] = []
    policy_by_id: dict[str, dict[str, Any]] = {}
    allow_count = 0
    approval_count = 0
    deny_count = 0

    for contract in sorted(reg.list_tools(include_disabled=True), key=lambda c: c.tool_id):
        loc = getattr(contract.execution_location, "value", str(contract.execution_location))
        if not contract.enabled:
            decision_val = PolicyDecision.DENY.value
            reason: Optional[str] = "Tool disabled in registry"
        else:
            dec = broker.check_tool(
                contract.tool_id,
                {
                    "account_id": acct_str,
                    "owner_id": acct_str,
                    "autonomy_mode": autonomy_mode,
                    "operating_mode": operating_mode,
                    "offline_lock": offline_lock,
                    "read_only": False,
                    "approved_roots": approved_roots,
                    "arguments": probe_args,
                    "target_binding": "capability-probe",
                },
            )
            decision_val = dec.decision.value
            reason = dec.reason if decision_val == PolicyDecision.DENY.value else None

        if decision_val == PolicyDecision.ALLOW.value:
            allow_count += 1
        elif decision_val == PolicyDecision.REQUIRE_APPROVAL.value:
            approval_count += 1
        else:
            deny_count += 1

        entry = {
            "capability_id": contract.tool_id,
            "name": contract.name,
            "execution_location": loc,
            "healthy": bool(contract.enabled),
            "available": decision_val != PolicyDecision.DENY.value,
            "policy_decision": decision_val,
            "requires_approval": decision_val == PolicyDecision.REQUIRE_APPROVAL.value,
            "blocked_reason": reason,
        }
        system_capabilities.append(entry)
        policy_by_id[contract.tool_id] = entry

    summary = {
        "total": len(system_capabilities),
        "available": allow_count + approval_count,
        "allowed": allow_count,
        "requires_approval": approval_count,
        "blocked": deny_count,
        "autonomy_mode": autonomy_mode,
        "operating_mode": operating_mode,
        "offline_lock": offline_lock,
    }
    return system_capabilities, policy_by_id, summary


def _annotate_device_for_mode(item: dict[str, Any], policy_by_id: dict[str, dict[str, Any]]) -> None:
    annotated_caps: list[dict[str, Any]] = []
    for cap in item.get("capabilities") or []:
        cid = str(cap.get("capability_id") or "")
        healthy = bool(cap.get("healthy", False))
        pol = policy_by_id.get(cid)
        if pol is not None:
            decision = pol["policy_decision"]
            annotated_caps.append({
                "capability_id": cid,
                "name": pol["name"],
                "execution_location": pol["execution_location"],
                "healthy": healthy,
                "available": bool(healthy and decision != "deny"),
                "policy_decision": decision,
                "requires_approval": bool(pol["requires_approval"]),
                "blocked_reason": pol["blocked_reason"],
            })
        else:
            annotated_caps.append({
                "capability_id": cid,
                "execution_location": "paired_device",
                "healthy": healthy,
                "available": healthy,
                "policy_decision": "allow" if healthy else "deny",
                "requires_approval": False,
                "blocked_reason": None if healthy else "Reported unhealthy by device",
            })
    item["capabilities"] = annotated_caps


@router.get("/devices")
async def list_registered_devices(auth: Any = Depends(require_auth)) -> Dict[str, Any]:
    account_id = runtime._account_id(auth)
    await runtime._ensure_local_worker_bound_to_account(account_id)
    devices = await runtime.get_device_repository().list_devices_detailed(account_id)
    system_capabilities, policy_by_id, capability_summary = _evaluate_all_capabilities_for_current_mode(account_id)
    async with runtime._device_connections_lock:
        online_ids = {str(k) for k in runtime._device_connections.keys()}
        envs = {str(k): v for k, v in runtime._device_environments.items()}
    for item in devices:
        item["online"] = item["id"] in online_ids and not item["revoked"]
        item["environment"] = envs.get(item["id"])
        _annotate_device_for_mode(item, policy_by_id)
    return {
        "devices": devices,
        "system_capabilities": system_capabilities,
        "capability_summary": capability_summary,
    }


@router.post("/devices/refresh")
async def refresh_registered_devices(auth: Any = Depends(require_auth)) -> Dict[str, Any]:
    """Request live capability reports from connected workers and return mode-evaluated device/system capabilities."""
    account_id = runtime._account_id(auth)
    await runtime._ensure_local_worker_bound_to_account(account_id)
    devices = await runtime.get_device_repository().list_devices_detailed(account_id)
    account_device_ids = {uuid.UUID(d["id"]) for d in devices if not d.get("revoked")}
    pinged = 0
    async with runtime._device_connections_lock:
        sockets = [
            ws for dev_uid, ws in runtime._device_connections.items() if dev_uid in account_device_ids
        ]
    for ws in sockets:
        try:
            await ws.send_text(json.dumps({"message_type": "device.refresh_capabilities"}))
            pinged += 1
        except (WebSocketDisconnect, RuntimeError, OSError, ConnectionError) as exc:
            logger.debug("Device refresh ping failed: %s", exc)
    if pinged > 0:
        await asyncio.sleep(0.25)
    payload = await list_registered_devices(auth=auth)
    payload["refreshed_at"] = datetime.now(timezone.utc).isoformat()
    payload["workers_pinged"] = pinged
    return payload


@router.get("/devices/{device_id}")
async def get_registered_device(device_id: str, auth: Any = Depends(require_auth)) -> Dict[str, Any]:
    try:
        uuid.UUID(device_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="invalid device_id") from exc
    account_id = runtime._account_id(auth)
    devices = await runtime.get_device_repository().list_devices_detailed(account_id)
    _, policy_by_id, _ = _evaluate_all_capabilities_for_current_mode(account_id)
    async with runtime._device_connections_lock:
        online_ids = {str(k) for k in runtime._device_connections.keys()}
        envs = {str(k): v for k, v in runtime._device_environments.items()}
    for item in devices:
        if item["id"] == device_id:
            item["online"] = item["id"] in online_ids and not item["revoked"]
            item["environment"] = envs.get(item["id"])
            _annotate_device_for_mode(item, policy_by_id)
            return item
    raise HTTPException(status_code=404, detail="device not found")


@router.post("/devices/{device_id}/rotate-credential")
async def rotate_device_credential(device_id: str, auth: Any = Depends(require_scope("desktop", "mobile", "admin"))) -> Dict[str, Any]:
    try:
        uid = uuid.UUID(device_id)
        device, new_credential = await runtime.get_device_repository().rotate_credential(runtime._account_id(auth), uid)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="device not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    async with runtime._device_connections_lock:
        active_ws = runtime._device_connections.pop(uid, None)
        runtime._device_environments.pop(uid, None)
    if active_ws is not None:
        try:
            await active_ws.send_text(json.dumps({
                "message_type": "device.stream_signal",
                "protocol_version": "1.0",
                "request_id": str(uuid.uuid4()),
                "device_id": str(uid),
                "action": "stop",
                "payload": {},
            }))
        except (WebSocketDisconnect, RuntimeError, OSError, ConnectionError):
            pass
        try:
            await active_ws.close(code=1008, reason="Device credential rotated")
        except (WebSocketDisconnect, RuntimeError, OSError, ConnectionError) as exc:
            logger.debug("Device socket close on credential rotate skipped: %s", exc)
    return {
        "device_id": str(device.id),
        "credential": new_credential,
        "credential_epoch": device.credential_epoch,
    }


@router.post("/devices/{device_id}/revoke")
async def revoke_registered_device(device_id: str, auth: Any = Depends(require_scope("desktop", "mobile", "admin"))) -> Dict[str, Any]:
    try:
        uid = uuid.UUID(device_id)
        await runtime.get_device_repository().revoke(runtime._account_id(auth), uid)
    except (KeyError, ValueError) as exc:
        raise HTTPException(status_code=404, detail="device not found") from exc
    async with runtime._device_connections_lock:
        active_ws = runtime._device_connections.pop(uid, None)
        runtime._device_environments.pop(uid, None)
    if active_ws is not None:
        try:
            await active_ws.send_text(json.dumps({
                "message_type": "device.stream_signal",
                "protocol_version": "1.0",
                "request_id": str(uuid.uuid4()),
                "device_id": str(uid),
                "action": "stop",
                "payload": {},
            }))
        except (WebSocketDisconnect, RuntimeError, OSError, ConnectionError):
            pass
        try:
            await active_ws.close(code=1008, reason="Device revoked")
        except (WebSocketDisconnect, RuntimeError, OSError, ConnectionError) as exc:
            logger.debug("Device socket close on revoke skipped: %s", exc)
    return {"revoked": True, "device_id": device_id}


@router.get("/devices/{device_id}/dispatches")
async def list_device_dispatches(device_id: str, auth: Any = Depends(require_auth)) -> Dict[str, Any]:
    try:
        uid = uuid.UUID(device_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="invalid device_id") from exc
    rows = await runtime.get_device_repository().list_dispatches(runtime._account_id(auth), uid)
    return {
        "dispatches": [
            {
                "id": str(r.id),
                "task_id": str(r.task_id),
                "invocation_id": str(r.invocation_id),
                "lease_id": str(r.lease_id),
                "state": r.state,
                "idempotent": r.idempotent,
                "cancellation_version": r.cancellation_version,
                "expires_at": r.expires_at.isoformat(),
                "rejection_reason": r.rejection_reason,
                "result_metadata": json.loads(r.result_metadata) if r.result_metadata else None,
            }
            for r in rows
        ]
    }


@router.post("/devices/{device_id}/fixture-dispatch")
async def dispatch_fixture(device_id: str, payload: Dict[str, Any], auth: Any = Depends(require_auth)) -> Dict[str, Any]:
    """Create a lease for the sole harmless Phase-0.5 fixture capability."""
    try:
        envelope = await runtime.get_device_repository().create_fixture_dispatch(
            runtime._account_id(auth),
            uuid.UUID(device_id),
            uuid.UUID(payload["task_id"]),
            payload["proposal_hash"],
            uuid.UUID(payload["idempotency_key"]),
            idempotent=bool(payload.get("idempotent", True)),
            target_binding=str(payload.get("target_binding", "local:diagnostics")),
            approval_receipt=payload.get("approval_receipt"),
            data_classification=str(payload.get("data_classification", "internal")),
        )
    except (KeyError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="fixture dispatch rejected") from exc
    serialized = envelope.model_dump(mode="json")
    runtime._dispatch_task_map[str(envelope.dispatch_id)] = str(envelope.task_id)
    async with runtime._device_connections_lock:
        connection = runtime._device_connections.get(uuid.UUID(device_id))
    if connection:
        try:
            await connection.send_text(json.dumps(serialized))
            serialized["delivery"] = "sent"
            runtime._record_live_chain_surface(
                task_id=str(envelope.task_id),
                correlation_id=str(envelope.correlation_id),
                surface="cloud_dispatch",
                invocation_id=str(envelope.invocation_id),
                payload={"tool_id": envelope.tool_id, "dispatch_id": str(envelope.dispatch_id), "fixture": True},
                account_id=str(envelope.account_id),
            )
        except (WebSocketDisconnect, RuntimeError, OSError, ConnectionError) as exc:
            logger.warning("Fixture dispatch send failed, pending reconnect: %s", exc)
            serialized["delivery"] = "pending_reconnect"
    else:
        serialized["delivery"] = "pending_reconnect"
    return serialized


@router.post("/devices/{device_id}/dispatches/{dispatch_id}/cancel")
async def cancel_device_dispatch(
    device_id: str,
    dispatch_id: str,
    payload: Optional[Dict[str, Any]] = None,
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    reason = str((payload or {}).get("reason", "user_cancelled"))
    try:
        dev_uid = uuid.UUID(device_id)
        disp_uid = uuid.UUID(dispatch_id)
        dispatch, cancel_msg = await runtime.get_device_repository().cancel_dispatch(
            runtime._account_id(auth), dev_uid, disp_uid, reason=reason
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="dispatch not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    async with runtime._device_connections_lock:
        connection = runtime._device_connections.get(dev_uid)
    delivered = False
    if connection is not None:
        try:
            await connection.send_text(cancel_msg.model_dump_json())
            delivered = True
        except (WebSocketDisconnect, RuntimeError, OSError, ConnectionError) as exc:
            logger.warning("Cancel dispatch send failed: %s", exc)
            delivered = False
    return {
        "dispatch_id": str(dispatch.id),
        "state": dispatch.state,
        "cancellation_version": dispatch.cancellation_version,
        "delivered": delivered,
    }


def _sync_worker_health_on_event(
    file_ops_healthy: bool,
    *,
    browser_healthy: bool = False,
    desktop_healthy: bool = False,
    vision_healthy: bool = False,
) -> None:
    """Update SystemHealthMonitor passive signals when a paired PC worker reports live state."""
    from sunday.cognition.capability_registry import get_capability_registry
    from sunday.core.health_monitor import get_system_health_monitor

    hm = get_system_health_monitor()
    hm.record_passive_signal("pc_worker", healthy=True, detail="1 paired PC worker(s) online")
    if file_ops_healthy:
        hm.record_passive_signal("file_operations", healthy=True, detail="Ready via paired PC worker")
    if browser_healthy:
        hm.record_passive_signal("browser_runtime", healthy=True, detail="Playwright ready via paired PC worker")
    if desktop_healthy:
        hm.record_passive_signal("windows_uia", healthy=True, detail="Windows UIA ready via paired PC worker")
    if vision_healthy:
        hm.record_passive_signal("vision_runtime", healthy=True, detail="Screen capture & RapidOCR ready via paired PC worker")
    hm._last_full_check = None
    hm.sync_registry(get_capability_registry())


async def _resolve_desktop_account_id() -> uuid.UUID:
    """Resolve the active desktop token owner account UUID for local worker pairing."""
    target_account = uuid.uuid5(uuid.NAMESPACE_URL, "sunday-account:desktop")
    default_shared = "false" if os.environ.get("SUNDAY_PROFILE", "").lower() == "cloud" else "true"
    if (
        not os.environ.get("PYTEST_CURRENT_TEST")
        and os.environ.get("SUNDAY_SHARED_PERSONAL_ACCOUNT", default_shared).lower() in {"1", "true", "yes"}
    ):
        return target_account
    try:
        tokens = await runtime.token_store.list_tokens_async()
        desktop_tokens = [
            v for v in tokens.values()
            if not v.get("revoked") and v.get("scope", "desktop") == "desktop"
        ]
        if desktop_tokens:
            desktop_tokens.sort(
                key=lambda v: (v.get("last_used_at") or 0.0, v.get("created_at") or 0.0),
                reverse=True,
            )
            best = desktop_tokens[0]
            tok_id_or_name = best.get("id") or best.get("name") or "desktop"
            target_account = uuid.uuid5(uuid.NAMESPACE_URL, f"sunday-account:{tok_id_or_name}")
    except (DatabaseAuthError, SQLAlchemyError, OSError, RuntimeError) as exc:
        logger.warning("Desktop account lookup fallback to default: %s", exc)
    return target_account


def _read_local_os_worker_credential() -> Optional[str]:
    """Read the local PC worker secret from OS Credential Manager when available."""
    worker_pkg_dir = os.path.abspath(
        os.path.join(os.path.dirname(__file__), "..", "..", "..", "apps", "pc-worker")
    )
    if os.path.isdir(worker_pkg_dir) and worker_pkg_dir not in sys.path:
        sys.path.insert(0, worker_pkg_dir)

    try:
        from sunday_worker.security import get_device_credential

        return get_device_credential() or None
    except (ImportError, OSError, RuntimeError) as exc:
        logger.warning("Local OS worker credential read skipped: %s", exc)
        return None


async def _account_id_for_plaintext_token(raw_token: str) -> Optional[uuid.UUID]:
    """Derive account UUID for an active plaintext token without mutating use_count."""
    if not raw_token:
        return None
    token_hash = runtime.token_store._hash_token(raw_token)
    factory = runtime.token_store._get_session_factory()
    if factory is not None:
        from sqlalchemy import select
        from sunday.db.models import ApiToken

        async with factory() as session:
            row = await session.scalar(select(ApiToken).where(ApiToken.token_hash == token_hash))
            if row is not None and not row.revoked:
                return runtime._account_id(row)
        return None

    with runtime.token_store._sync_lock:
        for rec in runtime.token_store._tokens.values():
            if not rec.revoked and hmac.compare_digest(rec.token_hash, token_hash):
                return runtime._account_id(rec)
    return None


async def _bind_verified_local_worker_to_account(
    target_account: uuid.UUID,
    *,
    client_host: Optional[str],
) -> bool:
    """Bind the verified loopback local worker (matching OS credential hash) to target_account."""
    from sunday.core.config import settings as active_settings

    env_val = str(getattr(active_settings, "environment", "") or "").lower()
    if env_val in {"prod", "production"} or not active_settings.database_url:
        return False
    if client_host not in {"127.0.0.1", "::1", "localhost", "testclient"}:
        return False

    local_os_cred = _read_local_os_worker_credential()
    if not local_os_cred:
        return False

    cred_hash = hashlib.sha256(local_os_cred.encode()).hexdigest()
    from sqlalchemy import select
    from sunday.core.health_monitor import get_system_health_monitor
    from sunday.db.connection import get_session_factory
    from sunday.db.models import Device, PersonalProfileRecord
    from sunday.memory.models import MemoryItem

    factory = get_session_factory()
    now_naive = datetime.now(timezone.utc).replace(tzinfo=None)
    rebound = False
    prior_accounts: set[str] = set()
    async with factory() as session, session.begin():
        rows = (
            await session.scalars(
                select(Device).where(
                    Device.revoked == False,
                    Device.name == "Sunday-Local-Worker",
                    Device.credential_hash == cred_hash,
                )
            )
        ).all()
        for row in rows:
            if str(row.account_id) != str(target_account):
                prior_accounts.add(str(row.account_id))
                row.account_id = str(target_account)
                row.updated_at = now_naive
            rebound = True

        if prior_accounts and not os.environ.get("PYTEST_CURRENT_TEST"):
            target_str = str(target_account)
            for old_acc in prior_accounts:
                mem_rows = (
                    await session.scalars(
                        select(MemoryItem).where(MemoryItem.account_id == old_acc)
                    )
                ).all()
                for mr in mem_rows:
                    mr.account_id = target_str
                    mr.owner_id = target_str
                target_has_profile = await session.scalar(
                    select(PersonalProfileRecord.id).where(
                        PersonalProfileRecord.account_id == target_str,
                        PersonalProfileRecord.owner_id == target_str,
                    )
                )
                if not target_has_profile:
                    prof_rows = (
                        await session.scalars(
                            select(PersonalProfileRecord).where(PersonalProfileRecord.account_id == old_acc)
                        )
                    ).all()
                    for pr in prof_rows:
                        pr.account_id = target_str
                        pr.owner_id = target_str
    if rebound:
        get_system_health_monitor()._last_full_check = None
    return rebound


async def _migrate_account_devices(old_account: uuid.UUID, new_account: uuid.UUID) -> None:
    """Preserve paired worker ownership across explicit /auth/rotate token rotation."""
    from sunday.core.config import settings as active_settings

    if not active_settings.database_url:
        return
    from sqlalchemy import select
    from sunday.core.health_monitor import get_system_health_monitor
    from sunday.db.connection import get_session_factory
    from sunday.db.models import Device

    factory = get_session_factory()
    now_naive = datetime.now(timezone.utc).replace(tzinfo=None)
    changed = False
    async with factory() as session, session.begin():
        rows = (
            await session.scalars(
                select(Device).where(Device.account_id == str(old_account), Device.revoked == False)
            )
        ).all()
        for row in rows:
            row.account_id = str(new_account)
            row.updated_at = now_naive
            changed = True
    if changed:
        get_system_health_monitor()._last_full_check = None


async def _authenticate_or_heal_local_worker(
    ws: WebSocket,
    device_id: uuid.UUID,
    credential: str,
    epoch: int,
) -> Any:
    """Authenticate an inbound worker WebSocket, healing missing schema or wiped local worker rows on loopback."""
    await runtime.token_store.init_db()
    repo = runtime.get_device_repository()
    try:
        try:
            return await repo.authenticate(device_id, credential, epoch)
        except (SQLAlchemyError, sqlite3.Error, OSError, RuntimeError) as exc:
            if runtime.token_store._is_missing_relation_error(exc):
                logger.warning("Missing devices relation during worker auth; forcing schema init: %s", exc)
                await runtime.token_store.init_db(force=True)
                return await repo.authenticate(device_id, credential, epoch)
            raise
    except ValueError:
        client_host = ws.client.host if ws.client else None
        is_prod = str(getattr(runtime.settings, "environment", "") or "").lower() in {"prod", "production"}
        if is_prod or client_host not in {"127.0.0.1", "::1", "localhost"}:
            raise

        local_os_cred = _read_local_os_worker_credential()
        if not local_os_cred or not hmac.compare_digest(credential, local_os_cred):
            raise

        from sunday.db.connection import get_session_factory
        from sunday.db.models import Device

        target_account = await _resolve_desktop_account_id()
        cred_hash = hashlib.sha256(credential.encode()).hexdigest()
        factory = get_session_factory()
        async with factory() as session, session.begin():
            existing = await session.get(Device, str(device_id))
            if existing is not None:
                raise ValueError("device credential rejected")
            session.add(
                Device(
                    id=str(device_id),
                    account_id=str(target_account),
                    name="Sunday-Local-Worker",
                    credential_hash=cred_hash,
                    credential_epoch=epoch,
                    revoked=False,
                    revoked_at=None,
                )
            )

        logger.warning("Seeded missing local Sunday PC Worker device row %s via Windows Credential Manager", device_id)
        return await repo.authenticate(device_id, credential, epoch)


@router.websocket("/devices/connect")
async def device_connect(ws: WebSocket) -> None:
    """Dedicated outbound worker channel; never a client task or tool endpoint."""
    raw_device_id, raw_epoch = ws.headers.get("x-sunday-device-id"), ws.headers.get("x-sunday-device-epoch")
    auth_header = ws.headers.get("Authorization", "")
    if not raw_device_id or not raw_epoch or not auth_header.startswith("Bearer "):
        await ws.close(code=status.WS_1008_POLICY_VIOLATION, reason="Device authentication required")
        return
    try:
        device = await _authenticate_or_heal_local_worker(ws, uuid.UUID(raw_device_id), auth_header[7:], int(raw_epoch))
    except (ValueError, TypeError):
        await ws.close(code=status.WS_1008_POLICY_VIOLATION, reason="Invalid device credential")
        return
    except Exception as exc:
        logger.warning("Device connection failed due to internal error: %s", exc)
        await ws.close(code=status.WS_1011_INTERNAL_ERROR, reason="Device authentication error")
        return
    await ws.accept()
    device_uuid = uuid.UUID(str(device.id))
    async with runtime._device_connections_lock:
        runtime._device_connections[device_uuid] = ws
    try:
        while True:
            data = json.loads(await ws.receive_text())
            kind = data.get("message_type")
            if kind == "device.hello":
                hello = DeviceHello.model_validate(data)
                if hello.device_id != device_uuid or hello.credential_epoch != device.credential_epoch:
                    raise ValueError("hello binding rejected")
                repo = runtime.get_device_repository()
                await repo.record_device_hello(device, hello)
                if hello.environment is not None:
                    async with runtime._device_connections_lock:
                        runtime._device_environments[device_uuid] = hello.environment.model_dump(mode="json")
                _sync_worker_health_on_event(
                    "files.list_directory" in hello.capabilities,
                    browser_healthy="browser.open_url" in hello.capabilities,
                    desktop_healthy="desktop.list_windows" in hello.capabilities,
                    vision_healthy="vision.capture_region" in hello.capabilities,
                )
                pending = await repo.list_reconcilable_dispatches(uuid.UUID(str(device.account_id)), device_uuid)
                for envelope in pending:
                    await ws.send_text(envelope.model_dump_json())
            elif kind == "device.capability_report":
                report = DeviceCapabilityReport.model_validate(data)
                if report.device_id != device_uuid or report.credential_epoch != device.credential_epoch:
                    raise ValueError("capability report binding rejected")
                await runtime.get_device_repository().update_capabilities(device, report)
                healthy_ids = {c.capability for c in report.capabilities if c.healthy}
                _sync_worker_health_on_event(
                    "files.list_directory" in healthy_ids,
                    browser_healthy="browser.open_url" in healthy_ids,
                    desktop_healthy="desktop.list_windows" in healthy_ids,
                    vision_healthy="vision.capture_region" in healthy_ids,
                )
            elif kind == "device.heartbeat":
                beat = DeviceHeartbeat.model_validate(data)
                if beat.device_id != device_uuid or beat.credential_epoch != device.credential_epoch:
                    raise ValueError("heartbeat binding rejected")
                await runtime.get_device_repository().heartbeat(device, beat.capabilities)
                _sync_worker_health_on_event(
                    "files.list_directory" in beat.capabilities,
                    browser_healthy="browser.open_url" in beat.capabilities,
                    desktop_healthy="desktop.list_windows" in beat.capabilities,
                    vision_healthy="vision.capture_region" in beat.capabilities,
                )
            elif kind == "device.progress":
                progress = DeviceTaskProgress.model_validate(data)
                if progress.device_id != device_uuid:
                    raise ValueError("progress device binding rejected")
                await runtime.get_device_repository().accept_progress(device, progress)
            elif kind == "device.result":
                from sunday.device_protocol.contracts import DeviceResultAck

                result = DeviceTaskResult.model_validate(data)
                if result.device_id != device_uuid:
                    raise ValueError("result device binding rejected")
                await runtime.get_device_repository().accept_result(device, result)
                runtime._record_live_chain_surface(
                    task_id=str(getattr(result, "task_id", "") or runtime._dispatch_task_map.get(str(result.dispatch_id), "")),
                    correlation_id=str(result.correlation_id),
                    surface="pc_worker_execute",
                    invocation_id=str(result.invocation_id),
                    payload={
                        "dispatch_id": str(result.dispatch_id),
                        "success": bool(result.success),
                        "summary": str(result.summary or "")[:200],
                    },
                    account_id=str(device.account_id),
                )
                ack_msg = DeviceResultAck(
                    correlation_id=result.correlation_id,
                    device_id=device_uuid,
                    dispatch_id=result.dispatch_id,
                    lease_id=result.lease_id,
                    invocation_id=result.invocation_id,
                    result_message_id=result.message_id,
                )
                await ws.send_text(ack_msg.model_dump_json())
                fut = runtime._pending_device_dispatches.pop(result.dispatch_id, None)
                if fut is not None and not fut.done():
                    fut.set_result(result)
            elif kind == "device.reject":
                reject = DeviceTaskReject.model_validate(data)
                if reject.device_id != device_uuid:
                    raise ValueError("reject device binding rejected")
                await runtime.get_device_repository().accept_reject(device, reject)
                fut = runtime._pending_device_dispatches.pop(reject.dispatch_id, None)
                if fut is not None and not fut.done():
                    fut.set_result(
                        DeviceTaskResult(
                            correlation_id=reject.correlation_id,
                            device_id=device_uuid,
                            dispatch_id=reject.dispatch_id,
                            lease_id=reject.lease_id,
                            invocation_id=reject.invocation_id,
                            success=False,
                            summary=reject.reason,
                            evidence={"error_code": "rejected_by_worker"},
                        )
                    )
            elif kind == "device.ack":
                ack = DeviceTaskAck.model_validate(data)
                if ack.device_id != device_uuid:
                    raise ValueError("ack device binding rejected")
                await runtime.get_device_repository().accept_ack(device, ack)
            elif kind == "device.stream_signal_reply":
                sig_reply = DeviceStreamSignalReply.model_validate(data)
                if sig_reply.device_id != device_uuid:
                    raise ValueError("stream signal reply device binding rejected")
                runtime._pending_stream_signal_owners.pop(sig_reply.request_id, None)
                sfut = runtime._pending_stream_signals.pop(sig_reply.request_id, None)
                if sfut is not None and not sfut.done():
                    sfut.set_result(sig_reply.model_dump(mode="json"))
            else:
                raise ValueError(f"unsupported device message: {kind!r}")
    except WebSocketDisconnect:
        pass
    except (ValueError, TypeError) as exc:
        logger.warning("Device channel message rejected: %s", exc)
        await ws.close(code=status.WS_1008_POLICY_VIOLATION)
    finally:
        async with runtime._device_connections_lock:
            is_current_conn = runtime._device_connections.get(device_uuid) is ws
            if is_current_conn:
                runtime._device_connections.pop(device_uuid, None)
                runtime._device_environments.pop(device_uuid, None)
            no_devices = len(runtime._device_connections) == 0
        if is_current_conn:
            for disp_id in [k for k, owner in list(runtime._pending_device_dispatch_owners.items()) if owner == device_uuid]:
                runtime._pending_device_dispatch_owners.pop(disp_id, None)
                pfut = runtime._pending_device_dispatches.pop(disp_id, None)
                if pfut is not None and not pfut.done():
                    pfut.set_exception(RuntimeError(f"Paired device '{device_uuid}' disconnected during execution"))
            for req_id in [k for k, owner in list(runtime._pending_stream_signal_owners.items()) if owner == device_uuid]:
                runtime._pending_stream_signal_owners.pop(req_id, None)
                sfut = runtime._pending_stream_signals.pop(req_id, None)
                if sfut is not None and not sfut.done():
                    sfut.set_exception(RuntimeError(f"Paired device '{device_uuid}' disconnected during stream signaling"))
        if no_devices:
            from sunday.core.health_monitor import get_system_health_monitor

            get_system_health_monitor()._last_full_check = None
