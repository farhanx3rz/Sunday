"""Small cloud-owned device registry and fixture-only dispatch service.

The in-memory implementation is a safe API/test adapter. SQL schema is added
in migration 0005; production integration must use that canonical store.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import secrets
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Literal
from uuid import UUID, uuid4

from sunday.device_protocol.contracts import (
    ALLOWED_PROTOCOL_TOOLS,
    DeviceCancel,
    DeviceTaskEnvelope,
    DeviceTaskResult,
)


def _now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class DeviceRecord:
    id: UUID
    account_id: UUID
    name: str
    credential_hash: str
    credential_epoch: int = 1
    revoked: bool = False
    last_seen_at: datetime | None = None
    capabilities: set[str] = field(default_factory=set)


@dataclass
class PairingChallenge:
    id: UUID
    account_id: UUID
    secret_hash: str
    expires_at: datetime
    consumed: bool = False


@dataclass
class Dispatch:
    id: UUID
    account_id: UUID
    device_id: UUID
    task_id: UUID
    invocation_id: UUID
    lease_id: UUID
    expires_at: datetime
    proposal_hash: str
    idempotency_key: UUID
    cancellation_version: int = 1
    state: str = "queued"
    result: dict[str, Any] | None = None
    payload_hash: str | None = None


class DeviceService:
    """Authoritative state service; workers receive no write authority."""
    CHALLENGE_TTL = timedelta(minutes=5)
    LEASE_TTL = timedelta(minutes=2)
    FIXTURE_TOOL = "worker.diagnostics"

    def __init__(self) -> None:
        self.devices: dict[UUID, DeviceRecord] = {}
        self.challenges: dict[UUID, PairingChallenge] = {}
        self.dispatches: dict[UUID, Dispatch] = {}
        self._idempotency: dict[tuple[UUID, UUID], UUID] = {}

    @staticmethod
    def _hash(secret: str) -> str:
        return hashlib.sha256(secret.encode()).hexdigest()

    def create_challenge(self, account_id: UUID) -> tuple[PairingChallenge, str]:
        secret = secrets.token_urlsafe(32)
        challenge = PairingChallenge(uuid4(), account_id, self._hash(secret), _now() + self.CHALLENGE_TTL)
        self.challenges[challenge.id] = challenge
        return challenge, secret

    def enroll(self, account_id: UUID, challenge_id: UUID, challenge_secret: str, name: str) -> tuple[DeviceRecord, str]:
        challenge = self.challenges.get(challenge_id)
        if not challenge or challenge.consumed or challenge.account_id != account_id or challenge.expires_at <= _now():
            raise ValueError("invalid or expired pairing challenge")
        if not hmac.compare_digest(challenge.secret_hash, self._hash(challenge_secret)):
            raise ValueError("invalid pairing challenge")
        challenge.consumed = True
        credential = secrets.token_urlsafe(48)
        device = DeviceRecord(uuid4(), account_id, name[:255], self._hash(credential))
        self.devices[device.id] = device
        return device, credential

    def authenticate(self, device_id: UUID, credential: str, epoch: int) -> DeviceRecord:
        device = self.devices.get(device_id)
        if not device or device.revoked or device.credential_epoch != epoch:
            raise ValueError("device credential rejected")
        if not hmac.compare_digest(device.credential_hash, self._hash(credential)):
            raise ValueError("device credential rejected")
        return device

    def heartbeat(self, device: DeviceRecord, capabilities: list[str]) -> DeviceRecord:
        device.last_seen_at = _now()
        device.capabilities = {c for c in capabilities if c in ALLOWED_PROTOCOL_TOOLS}
        return device

    def rotate_credential(self, account_id: UUID, device_id: UUID) -> tuple[DeviceRecord, str]:
        device = self.devices.get(device_id)
        if not device or device.account_id != account_id:
            raise KeyError("device not found")
        if device.revoked:
            raise ValueError("device revoked")
        credential = secrets.token_urlsafe(48)
        device.credential_epoch += 1
        device.credential_hash = self._hash(credential)
        return device, credential

    def revoke(self, account_id: UUID, device_id: UUID) -> None:
        device = self.devices.get(device_id)
        if not device or device.account_id != account_id:
            raise KeyError("device not found")
        device.revoked = True
        device.credential_epoch += 1
        for dispatch in self.dispatches.values():
            if dispatch.device_id == device_id and dispatch.state in {"queued", "leased", "acknowledged"}:
                dispatch.state = "cancelled"
                dispatch.cancellation_version += 1

    def cancel_dispatch(self, account_id: UUID, device_id: UUID, dispatch_id: UUID, reason: str = "user_cancelled") -> tuple[Dispatch, DeviceCancel]:
        dispatch = self.dispatches.get(dispatch_id)
        if not dispatch or dispatch.account_id != account_id or dispatch.device_id != device_id:
            raise KeyError("dispatch not found")
        dispatch.cancellation_version += 1
        if dispatch.state not in {"returned", "failed"}:
            dispatch.state = "cancelled"
        cancel = DeviceCancel(
            correlation_id=dispatch.id,
            device_id=device_id,
            dispatch_id=dispatch.id,
            lease_id=dispatch.lease_id,
            invocation_id=dispatch.invocation_id,
            cancellation_version=dispatch.cancellation_version,
            reason=reason[:256],
        )
        return dispatch, cancel

    def create_fixture_dispatch(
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
    ) -> DeviceTaskEnvelope:
        device = self.devices.get(device_id)
        if not device or device.account_id != account_id or device.revoked:
            raise ValueError("device unavailable")
        prior = self._idempotency.get((device_id, idempotency_key))
        if prior:
            dispatch = self.dispatches[prior]
        else:
            dispatch = Dispatch(uuid4(), account_id, device_id, task_id, uuid4(), uuid4(), _now() + self.LEASE_TTL, proposal_hash, idempotency_key)
            self.dispatches[dispatch.id] = dispatch
            self._idempotency[(device_id, idempotency_key)] = dispatch.id
        dispatch.state = "leased"
        return DeviceTaskEnvelope(
            correlation_id=dispatch.id, account_id=account_id, device_id=device_id, dispatch_id=dispatch.id,
            lease_id=dispatch.lease_id, task_id=task_id, invocation_id=dispatch.invocation_id,
            proposal_hash=proposal_hash, idempotency_key=idempotency_key,
            credential_epoch=device.credential_epoch, expires_at=dispatch.expires_at,
            cancellation_version=dispatch.cancellation_version,
            target_binding=target_binding,
            approval_receipt=approval_receipt,
            data_classification=data_classification,
            idempotent=idempotent,
        )

    def create_tool_dispatch(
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
        autonomy_mode: Literal["restricted", "full_autonomy"] = "restricted",
    ) -> DeviceTaskEnvelope:
        """Create a lease-bound envelope for any allowlisted paired_device tool."""
        device = self.devices.get(device_id)
        if not device or device.account_id != account_id or device.revoked:
            raise ValueError("device unavailable")
        req_cap = required_capability or tool_id
        if req_cap not in device.capabilities:
            raise ValueError(f"device missing required capability '{req_cap}'")
        payload_hash = hashlib.sha256(
            json.dumps(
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
            ).encode("utf-8")
        ).hexdigest()
        prior = self._idempotency.get((device_id, idempotency_key))
        if prior:
            dispatch = self.dispatches[prior]
            if (dispatch.payload_hash and dispatch.payload_hash != payload_hash) or (
                dispatch.proposal_hash != proposal_hash
            ):
                raise ValueError("idempotency_key_payload_mismatch")
        else:
            inv_id = invocation_id or uuid4()
            dispatch = Dispatch(
                uuid4(),
                account_id,
                device_id,
                task_id,
                inv_id,
                uuid4(),
                _now() + self.LEASE_TTL,
                proposal_hash,
                idempotency_key,
                payload_hash=payload_hash,
            )
            self.dispatches[dispatch.id] = dispatch
            self._idempotency[(device_id, idempotency_key)] = dispatch.id
        dispatch.state = "leased"
        return DeviceTaskEnvelope(
            correlation_id=dispatch.id,
            account_id=account_id,
            device_id=device_id,
            dispatch_id=dispatch.id,
            lease_id=dispatch.lease_id,
            task_id=task_id,
            invocation_id=dispatch.invocation_id,
            tool_id=tool_id,
            tool_version=tool_version,
            arguments=arguments,
            proposal_hash=proposal_hash,
            idempotency_key=idempotency_key,
            credential_epoch=device.credential_epoch,
            expires_at=dispatch.expires_at,
            cancellation_version=dispatch.cancellation_version,
            target_binding=target_binding,
            approval_receipt=approval_receipt,
            required_capability=req_cap,
            data_classification=data_classification,
            idempotent=idempotent,
            autonomy_mode=autonomy_mode,
        )

    def accept_result(self, device: DeviceRecord, result: DeviceTaskResult) -> Dispatch:
        dispatch = self.dispatches.get(result.dispatch_id)
        if not dispatch or dispatch.account_id != device.account_id or dispatch.device_id != device.id:
            raise ValueError("result binding rejected")
        if dispatch.lease_id != result.lease_id or dispatch.invocation_id != result.invocation_id:
            raise ValueError("result lease rejected")
        if dispatch.state == "returned":
            return dispatch
        if device.revoked or dispatch.expires_at <= _now() or dispatch.state == "cancelled":
            raise ValueError("late or revoked result rejected")
        dispatch.state = "returned"
        dispatch.result = result.model_dump(mode="json")
        return dispatch

    def accept_ack(self, device: DeviceRecord, dispatch_id: UUID, lease_id: UUID, invocation_id: UUID) -> Dispatch:
        dispatch = self.dispatches.get(dispatch_id)
        if not dispatch or dispatch.device_id != device.id or dispatch.account_id != device.account_id:
            raise ValueError("ack binding rejected")
        if dispatch.lease_id != lease_id or dispatch.invocation_id != invocation_id:
            raise ValueError("ack lease rejected")
        if dispatch.expires_at <= _now() or dispatch.state == "cancelled" or device.revoked:
            raise ValueError("late or revoked acknowledgement rejected")
        if dispatch.state == "leased":
            dispatch.state = "acknowledged"
        return dispatch
