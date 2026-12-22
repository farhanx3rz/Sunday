"""Canonical SQL repository for Phase 0.5 device state.

This repository owns device-related records only; task state remains owned by
the existing TaskManager/Orchestrator path.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any, Literal
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from sunday.db.models import Device, DeviceCapability, DeviceDispatch, DevicePairingChallenge, DispatchLease, DispatchReceipt, Task
from sunday.device_protocol.contracts import (
    ALLOWED_PROTOCOL_TOOLS,
    DeviceCancel,
    DeviceCapabilityReport,
    DeviceHello,
    DeviceTaskAck,
    DeviceTaskEnvelope,
    DeviceTaskProgress,
    DeviceTaskReject,
    DeviceTaskResult,
)
import logging
logger = logging.getLogger(__name__)


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


class SqlDeviceRepository:
    CHALLENGE_TTL = timedelta(minutes=5)
    LEASE_TTL = timedelta(minutes=2)
    FIXTURE_TOOL = "worker.diagnostics"

    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self.sessions = sessions

    async def list_devices(self, account_id: UUID) -> list[Device]:
        async with self.sessions() as session:
            rows = (await session.scalars(select(Device).where(Device.account_id == str(account_id)).order_by(Device.created_at))).all()
            for row in rows:
                session.expunge(row)
            return rows

    async def list_devices_detailed(self, account_id: UUID) -> list[dict[str, Any]]:
        async with self.sessions() as session:
            devices = (await session.scalars(select(Device).where(Device.account_id == str(account_id)).order_by(Device.created_at))).all()
            if not devices:
                return []
            device_ids = [d.id for d in devices]
            cap_rows = (await session.scalars(select(DeviceCapability).where(DeviceCapability.device_id.in_(device_ids)))).all()
            caps_by_device: dict[str, list[dict[str, Any]]] = {}
            for cap in cap_rows:
                caps_by_device.setdefault(cap.device_id, []).append(
                    {"capability_id": cap.capability_id, "healthy": cap.healthy}
                )
            return [
                {
                    "id": str(d.id),
                    "name": d.name,
                    "revoked": d.revoked,
                    "revoked_at": d.revoked_at.isoformat() if d.revoked_at else None,
                    "last_seen_at": d.last_seen_at.isoformat() if d.last_seen_at else None,
                    "worker_version": d.worker_version,
                    "os_version": d.os_version,
                    "session_id": d.session_id,
                    "interactive_session": d.interactive_session,
                    "credential_epoch": d.credential_epoch,
                    "credential_expires_at": d.credential_expires_at.isoformat() if d.credential_expires_at else None,
                    "capabilities": caps_by_device.get(d.id, []),
                    "online": bool(not d.revoked and d.last_seen_at and (_now() - d.last_seen_at).total_seconds() < 120),
                }
                for d in devices
            ]

    async def create_challenge(self, account_id: UUID) -> tuple[UUID, str, datetime]:
        secret, challenge_id, expiry = secrets.token_urlsafe(32), str(uuid4()), _now() + self.CHALLENGE_TTL
        async with self.sessions() as session, session.begin():
            session.add(DevicePairingChallenge(id=challenge_id, account_id=str(account_id), secret_hash=_hash(secret), expires_at=expiry))
        return UUID(challenge_id), secret, expiry

    async def enroll(self, account_id: UUID, challenge_id: UUID, challenge_secret: str, name: str) -> tuple[Device, str]:
        async with self.sessions() as session, session.begin():
            challenge = await session.scalar(select(DevicePairingChallenge).where(DevicePairingChallenge.id == str(challenge_id)).with_for_update())
            if not challenge or challenge.account_id != str(account_id) or challenge.consumed_at or challenge.expires_at <= _now():
                raise ValueError("invalid or expired pairing challenge")
            if not hmac.compare_digest(challenge.secret_hash, _hash(challenge_secret)):
                raise ValueError("invalid pairing challenge")
            challenge.consumed_at = _now()
            credential, device_id = secrets.token_urlsafe(48), str(uuid4())
            device = Device(id=device_id, account_id=str(account_id), name=name[:255], credential_hash=_hash(credential), credential_epoch=1, revoked=False)
            session.add(device)
            await session.flush()
            await session.refresh(device)
            session.expunge(device)
            return device, credential

    async def rotate_credential(self, account_id: UUID, device_id: UUID) -> tuple[Device, str]:
        async with self.sessions() as session, session.begin():
            device = await session.scalar(select(Device).where(Device.id == str(device_id), Device.account_id == str(account_id)).with_for_update())
            if not device:
                raise KeyError("device not found")
            if device.revoked:
                raise ValueError("device revoked")
            credential = secrets.token_urlsafe(48)
            device.credential_epoch += 1
            device.credential_hash = _hash(credential)
            device.updated_at = _now()
            await session.flush()
            await session.refresh(device)
            session.expunge(device)
            return device, credential

    async def authenticate(self, device_id: UUID, credential: str, epoch: int) -> Device:
        async with self.sessions() as session:
            device = await session.get(Device, str(device_id))
            if (
                not device
                or device.revoked
                or device.credential_epoch != epoch
                or (device.credential_expires_at is not None and device.credential_expires_at <= _now())
                or not hmac.compare_digest(device.credential_hash, _hash(credential))
            ):
                raise ValueError("device credential rejected")
            session.expunge(device)
            return device

    async def record_device_hello(self, device: Device, hello: DeviceHello) -> Device:
        async with self.sessions() as session, session.begin():
            managed = await session.get(Device, device.id, with_for_update=True)
            if not managed or managed.revoked:
                raise ValueError("device credential rejected")
            managed.worker_version = hello.worker_version[:64]
            managed.os_version = hello.os_version[:128]
            managed.session_id = hello.session_id
            managed.interactive_session = hello.interactive_session
            managed.last_seen_at = _now()
            managed.updated_at = _now()
            allowed = {value for value in hello.capabilities if value in ALLOWED_PROTOCOL_TOOLS}
            existing = {row.capability_id: row for row in (await session.scalars(select(DeviceCapability).where(DeviceCapability.device_id == device.id))).all()}
            for cap_id, row in existing.items():
                if cap_id not in allowed:
                    row.healthy = False
            for capability in allowed:
                if capability not in existing:
                    session.add(DeviceCapability(id=str(uuid4()), device_id=device.id, capability_id=capability, healthy=True))
                else:
                    existing[capability].healthy = True
            await session.flush()
            await session.refresh(managed)
            session.expunge(managed)
            return managed

    async def update_capabilities(self, device: Device, report: DeviceCapabilityReport) -> None:
        async with self.sessions() as session, session.begin():
            managed = await session.get(Device, device.id, with_for_update=True)
            if not managed or managed.revoked:
                raise ValueError("device credential rejected")
            managed.worker_version = report.worker_version[:64]
            managed.os_version = report.os_version[:128]
            managed.session_id = report.session_id
            managed.interactive_session = report.interactive_session
            managed.last_seen_at = _now()
            existing = {row.capability_id: row for row in (await session.scalars(select(DeviceCapability).where(DeviceCapability.device_id == device.id))).all()}
            reported_caps: set[str] = set()
            for item in report.capabilities:
                if item.capability not in ALLOWED_PROTOCOL_TOOLS:
                    continue
                reported_caps.add(item.capability)
                if item.capability not in existing:
                    session.add(DeviceCapability(id=str(uuid4()), device_id=device.id, capability_id=item.capability, healthy=item.healthy))
                else:
                    existing[item.capability].healthy = item.healthy
            for cap_id, row in existing.items():
                if cap_id not in reported_caps:
                    row.healthy = False

    async def heartbeat(self, device: Device, capabilities: list[str]) -> None:
        async with self.sessions() as session, session.begin():
            managed = await session.get(Device, device.id, with_for_update=True)
            if not managed or managed.revoked:
                raise ValueError("device credential rejected")
            managed.last_seen_at = _now()
            allowed = {value for value in capabilities if value in ALLOWED_PROTOCOL_TOOLS}
            existing = {row.capability_id: row for row in (await session.scalars(select(DeviceCapability).where(DeviceCapability.device_id == device.id))).all()}
            for cap_id, row in existing.items():
                if cap_id not in allowed:
                    row.healthy = False
            for capability in allowed:
                if capability not in existing:
                    session.add(DeviceCapability(id=str(uuid4()), device_id=device.id, capability_id=capability, healthy=True))
                else:
                    existing[capability].healthy = True

    async def revoke(self, account_id: UUID, device_id: UUID) -> None:
        async with self.sessions() as session, session.begin():
            device = await session.scalar(select(Device).where(Device.id == str(device_id), Device.account_id == str(account_id)).with_for_update())
            if not device:
                raise KeyError("device not found")
            device.revoked, device.revoked_at, device.credential_epoch = True, _now(), device.credential_epoch + 1
            dispatches = (await session.scalars(select(DeviceDispatch).where(DeviceDispatch.device_id == device.id, DeviceDispatch.state.in_(["queued", "leased", "acknowledged"])).with_for_update())).all()
            for dispatch in dispatches:
                dispatch.state, dispatch.cancellation_version = "cancelled", dispatch.cancellation_version + 1

    async def list_dispatches(self, account_id: UUID, device_id: UUID, limit: int = 25) -> list[DeviceDispatch]:
        async with self.sessions() as session:
            rows = (
                await session.scalars(
                    select(DeviceDispatch)
                    .where(DeviceDispatch.account_id == str(account_id), DeviceDispatch.device_id == str(device_id))
                    .order_by(DeviceDispatch.created_at.desc())
                    .limit(limit)
                )
            ).all()
            for row in rows:
                session.expunge(row)
            return rows

    async def _ensure_task_anchor(self, session: AsyncSession, task_id: UUID) -> None:
        """Ensure parent Task row exists when non-SQL task stores (e.g. InMemoryTaskStore) dispatch to SQL devices."""
        if await session.get(Task, str(task_id)) is None:
            session.add(
                Task(
                    id=str(task_id),
                    user_request="device-dispatch-anchor",
                    task_type="query",
                    status="running",
                    task_metadata="{}",
                    version=1,
                    cancelled=False,
                )
            )
            await session.flush()

    async def create_fixture_dispatch(
        self,
        account_id: UUID,
        device_id: UUID,
        task_id: UUID,
        proposal_hash: str,
        idempotency_key: UUID,
        *,
        idempotent: bool = True,
        target_binding: str = "local:diagnostics",
        approval_receipt: str | None = None,
        data_classification: str = "internal",
        deadline: datetime | None = None,
    ) -> DeviceTaskEnvelope:
        async with self.sessions() as session, session.begin():
            device = await session.scalar(select(Device).where(Device.id == str(device_id), Device.account_id == str(account_id)).with_for_update())
            if not device or device.revoked:
                raise ValueError("device unavailable")
            dispatch = await session.scalar(select(DeviceDispatch).where(DeviceDispatch.device_id == device.id, DeviceDispatch.idempotency_key == str(idempotency_key)).with_for_update())
            if dispatch is None:
                await self._ensure_task_anchor(session, task_id)
                dispatch = DeviceDispatch(
                    id=str(uuid4()),
                    account_id=str(account_id),
                    device_id=device.id,
                    task_id=str(task_id),
                    invocation_id=str(uuid4()),
                    lease_id=str(uuid4()),
                    proposal_hash=proposal_hash,
                    idempotency_key=str(idempotency_key),
                    state="leased",
                    expires_at=_now() + self.LEASE_TTL,
                    cancellation_version=1,
                    idempotent=idempotent,
                )
                session.add(dispatch)
                await session.flush()
                session.add(DispatchLease(id=dispatch.lease_id, dispatch_id=dispatch.id, device_id=device.id, account_id=str(account_id), expires_at=dispatch.expires_at, cancellation_version=dispatch.cancellation_version))
            else:
                if dispatch.state in {"queued", "leased"} and dispatch.expires_at > _now():
                    dispatch.state = "leased"
            return DeviceTaskEnvelope(
                correlation_id=UUID(dispatch.id),
                account_id=account_id,
                device_id=device_id,
                dispatch_id=UUID(dispatch.id),
                lease_id=UUID(dispatch.lease_id),
                task_id=UUID(dispatch.task_id),
                invocation_id=UUID(dispatch.invocation_id),
                proposal_hash=dispatch.proposal_hash,
                idempotency_key=UUID(dispatch.idempotency_key),
                credential_epoch=device.credential_epoch,
                expires_at=dispatch.expires_at,
                deadline=deadline,
                cancellation_version=dispatch.cancellation_version,
                target_binding=target_binding,
                approval_receipt=approval_receipt,
                data_classification=data_classification,
                idempotent=bool(dispatch.idempotent),
            )

    @staticmethod
    def _compute_dispatch_payload_hash(
        *,
        tool_id: str,
        tool_version: str,
        arguments: dict[str, Any],
        proposal_hash: str,
        target_binding: str,
        autonomy_mode: str,
    ) -> str:
        canonical = json.dumps(
            {
                "tool_id": tool_id,
                "tool_version": tool_version,
                "arguments": arguments,
                "proposal_hash": proposal_hash,
                "target_binding": target_binding,
                "autonomy_mode": autonomy_mode,
            },
            sort_keys=True,
            default=str,
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    async def create_tool_dispatch(
        self,
        account_id: UUID,
        device_id: UUID,
        task_id: UUID,
        tool_id: str,
        tool_version: str,
        arguments: dict[str, Any],
        proposal_hash: str,
        idempotency_key: UUID,
        *,
        invocation_id: UUID | None = None,
        idempotent: bool = True,
        target_binding: str = "local:device",
        approval_receipt: str | None = None,
        required_capability: str | None = None,
        data_classification: str = "internal",
        deadline: datetime | None = None,
        autonomy_mode: Literal["restricted", "full_autonomy"] = "restricted",
    ) -> DeviceTaskEnvelope:
        """Create and persist a lease-bound envelope for any allowlisted paired_device tool."""
        req_cap = required_capability or tool_id
        payload_hash = self._compute_dispatch_payload_hash(
            tool_id=tool_id,
            tool_version=tool_version,
            arguments=arguments,
            proposal_hash=proposal_hash,
            target_binding=target_binding,
            autonomy_mode=autonomy_mode,
        )
        async with self.sessions() as session, session.begin():
            device = await session.scalar(
                select(Device).where(Device.id == str(device_id), Device.account_id == str(account_id)).with_for_update()
            )
            if not device or device.revoked:
                raise ValueError("device unavailable")
            cap_rows = (
                await session.scalars(select(DeviceCapability).where(DeviceCapability.device_id == device.id))
            ).all()
            cap_row = next((r for r in cap_rows if r.capability_id == req_cap), None)
            if cap_row is None or not cap_row.healthy:
                raise ValueError(f"device missing healthy capability '{req_cap}'")
            dispatch = await session.scalar(
                select(DeviceDispatch)
                .where(DeviceDispatch.device_id == device.id, DeviceDispatch.idempotency_key == str(idempotency_key))
                .with_for_update()
            )
            bound_meta: dict[str, Any] = {
                "tool_id": tool_id,
                "tool_version": tool_version,
                "arguments": arguments,
                "target_binding": target_binding,
                "approval_receipt": approval_receipt,
                "required_capability": req_cap,
                "data_classification": data_classification,
                "autonomy_mode": autonomy_mode,
            }
            if dispatch is None:
                await self._ensure_task_anchor(session, task_id)
                inv_id = str(invocation_id or uuid4())
                dispatch = DeviceDispatch(
                    id=str(uuid4()),
                    account_id=str(account_id),
                    device_id=device.id,
                    task_id=str(task_id),
                    invocation_id=inv_id,
                    lease_id=str(uuid4()),
                    proposal_hash=proposal_hash,
                    idempotency_key=str(idempotency_key),
                    state="leased",
                    expires_at=_now() + self.LEASE_TTL,
                    cancellation_version=1,
                    idempotent=idempotent,
                    payload_hash=payload_hash,
                    envelope_metadata=json.dumps(bound_meta, sort_keys=True, default=str),
                )
                session.add(dispatch)
                await session.flush()
                session.add(
                    DispatchLease(
                        id=dispatch.lease_id,
                        dispatch_id=dispatch.id,
                        device_id=device.id,
                        account_id=str(account_id),
                        expires_at=dispatch.expires_at,
                        cancellation_version=dispatch.cancellation_version,
                    )
                )
            else:
                if (dispatch.payload_hash and dispatch.payload_hash != payload_hash) or (
                    dispatch.proposal_hash != proposal_hash
                ):
                    raise ValueError("idempotency_key_payload_mismatch")
                if dispatch.envelope_metadata:
                    try:
                        loaded_meta = json.loads(dispatch.envelope_metadata)
                        if isinstance(loaded_meta, dict):
                            bound_meta.update(loaded_meta)
                    except (json.JSONDecodeError, TypeError, ValueError) as exc:
                        logger.warning("Corrupt dispatch arguments JSON in create_tool_dispatch: %s", exc)
                if dispatch.state in {"queued", "leased"} and dispatch.expires_at > _now():
                    dispatch.state = "leased"
            return DeviceTaskEnvelope(
                correlation_id=UUID(dispatch.id),
                account_id=account_id,
                device_id=device_id,
                dispatch_id=UUID(dispatch.id),
                lease_id=UUID(dispatch.lease_id),
                task_id=UUID(dispatch.task_id),
                invocation_id=UUID(dispatch.invocation_id),
                tool_id=str(bound_meta.get("tool_id") or tool_id),
                tool_version=str(bound_meta.get("tool_version") or tool_version),
                arguments=dict(bound_meta.get("arguments") or arguments),
                proposal_hash=dispatch.proposal_hash,
                idempotency_key=UUID(dispatch.idempotency_key),
                credential_epoch=device.credential_epoch,
                expires_at=dispatch.expires_at,
                deadline=deadline,
                cancellation_version=dispatch.cancellation_version,
                target_binding=str(bound_meta.get("target_binding") or target_binding),
                approval_receipt=bound_meta.get("approval_receipt"),
                required_capability=str(bound_meta.get("required_capability") or req_cap),
                data_classification=str(bound_meta.get("data_classification") or data_classification),
                idempotent=bool(dispatch.idempotent),
                autonomy_mode=str(bound_meta.get("autonomy_mode") or autonomy_mode),
            )

    async def list_reconcilable_dispatches(self, account_id: UUID, device_id: UUID) -> list[DeviceTaskEnvelope]:
        now = _now()
        async with self.sessions() as session, session.begin():
            device = await session.scalar(select(Device).where(Device.id == str(device_id), Device.account_id == str(account_id)))
            if not device or device.revoked:
                return []
            pending = (
                await session.scalars(
                    select(DeviceDispatch)
                    .where(
                        DeviceDispatch.account_id == str(account_id),
                        DeviceDispatch.device_id == str(device_id),
                        DeviceDispatch.state.in_(["queued", "leased"]),
                    )
                    .order_by(DeviceDispatch.created_at)
                    .with_for_update()
                )
            ).all()
            envelopes: list[DeviceTaskEnvelope] = []
            for dispatch in pending:
                if dispatch.expires_at <= now:
                    dispatch.state = "expired"
                    continue
                dispatch.state = "leased"
                envelopes.append(
                    DeviceTaskEnvelope(
                        correlation_id=UUID(dispatch.id),
                        account_id=account_id,
                        device_id=device_id,
                        dispatch_id=UUID(dispatch.id),
                        lease_id=UUID(dispatch.lease_id),
                        task_id=UUID(dispatch.task_id),
                        invocation_id=UUID(dispatch.invocation_id),
                        proposal_hash=dispatch.proposal_hash,
                        idempotency_key=UUID(dispatch.idempotency_key),
                        credential_epoch=device.credential_epoch,
                        expires_at=dispatch.expires_at,
                        cancellation_version=dispatch.cancellation_version,
                        idempotent=bool(dispatch.idempotent),
                    )
                )
            return envelopes

    async def cancel_dispatch(self, account_id: UUID, device_id: UUID, dispatch_id: UUID, reason: str = "user_cancelled") -> tuple[DeviceDispatch, DeviceCancel]:
        async with self.sessions() as session, session.begin():
            dispatch = await session.scalar(
                select(DeviceDispatch)
                .where(
                    DeviceDispatch.id == str(dispatch_id),
                    DeviceDispatch.device_id == str(device_id),
                    DeviceDispatch.account_id == str(account_id),
                )
                .with_for_update()
            )
            if not dispatch:
                raise KeyError("dispatch not found")
            dispatch.cancellation_version += 1
            if dispatch.state not in {"returned", "failed"}:
                dispatch.state = "cancelled"
                dispatch.rejection_reason = reason[:255]
            lease = await session.scalar(select(DispatchLease).where(DispatchLease.id == dispatch.lease_id).with_for_update())
            if lease:
                lease.cancellation_version = dispatch.cancellation_version
            cancel = DeviceCancel(
                correlation_id=UUID(dispatch.id),
                device_id=device_id,
                dispatch_id=UUID(dispatch.id),
                lease_id=UUID(dispatch.lease_id),
                invocation_id=UUID(dispatch.invocation_id),
                cancellation_version=dispatch.cancellation_version,
                reason=reason[:256],
            )
            await session.flush()
            await session.refresh(dispatch)
            session.expunge(dispatch)
            return dispatch, cancel

    async def accept_ack(self, device: Device, ack: DeviceTaskAck) -> None:
        await self._accept_receipt(device, ack.message_id, "ack", ack.dispatch_id, ack.lease_id, ack.invocation_id, None)

    async def accept_progress(self, device: Device, progress: DeviceTaskProgress) -> None:
        async with self.sessions() as session, session.begin():
            if await session.get(DispatchReceipt, str(progress.message_id)):
                return
            db_device = await session.get(Device, str(device.id))
            if not db_device or db_device.revoked:
                raise ValueError("late, revoked, or mismatched progress rejected")
            dispatch = await session.scalar(
                select(DeviceDispatch)
                .where(
                    DeviceDispatch.id == str(progress.dispatch_id),
                    DeviceDispatch.device_id == db_device.id,
                    DeviceDispatch.account_id == db_device.account_id,
                )
                .with_for_update()
            )
            if not dispatch or dispatch.lease_id != str(progress.lease_id) or dispatch.invocation_id != str(progress.invocation_id) or dispatch.expires_at <= _now() or dispatch.state in {"cancelled", "returned", "failed", "rejected"}:
                raise ValueError("late, revoked, or mismatched progress rejected")
            session.add(DispatchReceipt(id=str(progress.message_id), dispatch_id=dispatch.id, receipt_type="progress"))
            dispatch.progress_metadata = json.dumps(progress.model_dump(mode="json"), default=str)

    async def accept_reject(self, device: Device, reject: DeviceTaskReject) -> None:
        await self._accept_receipt(device, reject.message_id, "reject", reject.dispatch_id, reject.lease_id, reject.invocation_id, reject.model_dump(mode="json"))

    async def accept_result(self, device: Device, result: DeviceTaskResult) -> None:
        await self._accept_receipt(device, result.message_id, "result", result.dispatch_id, result.lease_id, result.invocation_id, result.model_dump(mode="json"))

    async def _accept_receipt(self, device: Device, receipt_id: UUID, kind: str, dispatch_id: UUID, lease_id: UUID, invocation_id: UUID, payload: dict | None) -> None:
        async with self.sessions() as session, session.begin():
            if await session.get(DispatchReceipt, str(receipt_id)):
                return
            db_device = await session.get(Device, str(device.id))
            if not db_device or db_device.revoked:
                raise ValueError("late, revoked, or mismatched receipt rejected")
            dispatch = await session.scalar(
                select(DeviceDispatch)
                .where(
                    DeviceDispatch.id == str(dispatch_id),
                    DeviceDispatch.device_id == db_device.id,
                    DeviceDispatch.account_id == db_device.account_id,
                )
                .with_for_update()
            )
            if not dispatch or dispatch.lease_id != str(lease_id) or dispatch.invocation_id != str(invocation_id) or dispatch.state == "cancelled":
                raise ValueError("late, revoked, or mismatched receipt rejected")
            if dispatch.expires_at <= _now() and kind != "reject":
                raise ValueError("late, revoked, or mismatched receipt rejected")
            lease = await session.scalar(select(DispatchLease).where(DispatchLease.id == str(lease_id), DispatchLease.dispatch_id == dispatch.id).with_for_update())
            if not lease or (lease.expires_at <= _now() and kind != "reject") or lease.cancellation_version != dispatch.cancellation_version:
                raise ValueError("lease rejected")
            if kind == "result" and dispatch.state in {"returned", "failed"}:
                session.add(DispatchReceipt(id=str(receipt_id), dispatch_id=dispatch.id, receipt_type=kind))
                return
            if kind == "reject" and dispatch.state == "rejected":
                session.add(DispatchReceipt(id=str(receipt_id), dispatch_id=dispatch.id, receipt_type=kind))
                return
            session.add(DispatchReceipt(id=str(receipt_id), dispatch_id=dispatch.id, receipt_type=kind))
            if kind == "ack":
                if dispatch.state in {"queued", "leased"}:
                    dispatch.state = "acknowledged"
                lease.acknowledged_at = lease.acknowledged_at or _now()
            elif kind == "reject":
                dispatch.state = "rejected"
                dispatch.rejection_reason = str((payload or {}).get("reason", "rejected"))[:255]
                dispatch.result_metadata = json.dumps(payload, default=str)
                lease.completed_at = _now()
            else:
                success = bool((payload or {}).get("success", True))
                dispatch.state = "returned" if success else "failed"
                dispatch.result_metadata = json.dumps(payload, default=str)
                lease.completed_at = _now()
