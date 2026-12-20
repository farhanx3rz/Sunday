"""Bounded local idempotency/result cache with durable encrypted persistence.

This is deliberately NOT a canonical task database; Cloud Core remains the
sole authority. The disk cache guarantees bounded, encrypted, crash-safe
at-most-once side-effect protection and result reconciliation across restarts.
"""
from __future__ import annotations

from collections import OrderedDict
import json
import os
from pathlib import Path
import threading
import time
from typing import Any
from cryptography.fernet import Fernet

from sunday.device_protocol.contracts import DeviceTaskResult
from .security import get_or_create_cache_key


class CacheCapacityError(RuntimeError):
    """Raised when worker cache is full of unresolved or unacknowledged records."""


class BoundedResultCache:
    def __init__(self, maximum: int = 32) -> None:
        self.maximum, self._values = maximum, OrderedDict()

    def put(self, key: str, value: dict) -> None:
        self._values[key] = value
        self._values.move_to_end(key)
        while len(self._values) > self.maximum:
            self._values.popitem(last=False)

    def get(self, key: str):
        return self._values.get(key)


class EncryptedResultCache(BoundedResultCache):
    """Bounded opaque result cache; callers retain the encryption key in OS storage."""

    def __init__(self, key: bytes, maximum: int = 32) -> None:
        super().__init__(maximum)
        self._fernet = Fernet(key)

    def put(self, key: str, value: dict) -> None:
        super().put(key, {"ciphertext": self._fernet.encrypt(json.dumps(value).encode()).decode()})

    def get(self, key: str):
        stored = super().get(key)
        return json.loads(self._fernet.decrypt(stored["ciphertext"]).decode()) if stored else None


class DurableEncryptedResultCache:
    """Restart-safe, bounded, Fernet-encrypted worker invocation/result store.

    States:
      - pre_execution: written before executing any tool side effects
      - interrupted_safe_to_retry: pre_execution recovered on restart for idempotent=True
      - interrupted_unknown_outcome: pre_execution recovered on restart for idempotent=False (never auto-replayed)
      - completed_pending_upload: execution completed and result persisted before WebSocket upload
      - uploaded_unacked: result sent over WebSocket, awaiting durable Cloud Core device.result_ack
      - uploaded_acked: Cloud Core acknowledged durable commit (eligible for retention eviction)
    """

    _EVICTABLE_STATES = {"uploaded_acked", "acknowledged"}
    _PENDING_UPLOAD_STATES = {
        "completed_pending_upload",
        "uploaded_unacked",
        "interrupted_unknown_outcome",
        "failed_pending_upload",
    }

    def __init__(
        self,
        storage_path: Path | str,
        maximum: int = 64,
        *,
        fernet_key: bytes | None = None,
        credential_target: str = "Sunday/WorkerCacheKey",
    ) -> None:
        self.storage_path = Path(storage_path)
        self.maximum = max(1, int(maximum))
        self.credential_target = credential_target
        key = fernet_key if fernet_key is not None else get_or_create_cache_key(credential_target)
        self._fernet = Fernet(key)
        self._lock = threading.RLock()
        self._records: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self._wal_entries: int = 0
        self._compact_threshold: int = max(self.maximum * 4, 64)
        self._load_and_recover()

    def _atomic_persist(self) -> None:
        with self._lock:
            self.storage_path.parent.mkdir(parents=True, exist_ok=True)
            payload = json.dumps(
                {"records": list(self._records.items())},
                separators=(",", ":"),
                sort_keys=True,
            ).encode("utf-8")
            encrypted = self._fernet.encrypt(payload) + b"\n"
            tmp_path = self.storage_path.with_suffix(self.storage_path.suffix + ".tmp")
            try:
                with tmp_path.open("wb") as fh:
                    fh.write(encrypted)
                    fh.flush()
                    os.fsync(fh.fileno())
                os.replace(tmp_path, self.storage_path)
                self._wal_entries = 1
            except Exception:
                try:
                    if tmp_path.exists():
                        tmp_path.unlink()
                except OSError:
                    pass
                raise

    def _append_wal(self, entry: dict[str, Any], *, fsync: bool = True) -> None:
        with self._lock:
            if not self.storage_path.exists() or self._wal_entries >= self._compact_threshold:
                self._atomic_persist()
                return
            self.storage_path.parent.mkdir(parents=True, exist_ok=True)
            payload = json.dumps(entry, separators=(",", ":"), sort_keys=True).encode("utf-8")
            encrypted_line = self._fernet.encrypt(payload) + b"\n"
            with self.storage_path.open("ab") as fh:
                fh.write(encrypted_line)
                fh.flush()
                if fsync:
                    os.fsync(fh.fileno())
            self._wal_entries += 1

    def _ensure_capacity_for_new_key(self, key: str) -> None:
        with self._lock:
            if key in self._records:
                return
            while len(self._records) >= self.maximum:
                evict_key = None
                for k, rec in self._records.items():
                    if rec.get("state") in self._EVICTABLE_STATES and rec.get("acked", False):
                        evict_key = k
                        break
                if evict_key is None:
                    raise CacheCapacityError(
                        "Worker cache capacity exhausted; unresolved or unacknowledged records cannot be evicted"
                    )
                self._records.pop(evict_key, None)
                if self.storage_path.exists():
                    self._append_wal({"v": 2, "op": "delete", "key": evict_key}, fsync=False)

    def _load_and_recover(self) -> None:
        with self._lock:
            if not self.storage_path.exists():
                return
            raw = self.storage_path.read_bytes()
            if not raw:
                return
            lines = [ln for ln in raw.splitlines() if ln.strip()]
            if not lines:
                return
            loaded_wal_count = 0
            for ln in lines:
                decrypted = self._fernet.decrypt(ln)
                data = json.loads(decrypted.decode("utf-8"))
                loaded_wal_count += 1
                if isinstance(data, dict) and data.get("v") == 2:
                    op = data.get("op")
                    key = str(data.get("key", ""))
                    if op == "upsert" and key:
                        self._records[key] = data["record"]
                        self._records.move_to_end(key)
                    elif op == "delete" and key:
                        self._records.pop(key, None)
                elif isinstance(data, dict) and "records" in data:
                    for key, record in data.get("records", []):
                        self._records[key] = record

            self._wal_entries = loaded_wal_count
            changed = False
            for key, record in list(self._records.items()):
                state = record.get("state")
                if state == "pre_execution":
                    changed = True
                    if record.get("idempotent", True):
                        record["state"] = "interrupted_safe_to_retry"
                    else:
                        record["state"] = "interrupted_unknown_outcome"
                        failure = DeviceTaskResult(
                            correlation_id=record["correlation_id"],
                            device_id=record["device_id"],
                            dispatch_id=record["dispatch_id"],
                            lease_id=record["lease_id"],
                            invocation_id=record["invocation_id"],
                            success=False,
                            summary="crash recovery: outcome unknown for non-idempotent operation",
                            evidence={
                                "recovery_state": "interrupted_unknown_outcome",
                                "idempotent": False,
                                "replayed": False,
                                "reason": "crash_recovery_outcome_unknown_non_idempotent",
                            },
                        )
                        record["result_payload"] = failure.model_dump(mode="json")
                        record["uploaded"] = False
                        record["acked"] = False
                    record["updated_at"] = time.time()
                    self._records[key] = record
            if changed or loaded_wal_count >= self._compact_threshold:
                self._atomic_persist()

    def get_record(self, key: str) -> dict[str, Any] | None:
        with self._lock:
            rec = self._records.get(key)
            return dict(rec) if rec is not None else None

    def get(self, key: str) -> dict[str, Any] | None:
        with self._lock:
            rec = self._records.get(key)
            if not rec:
                return None
            return rec.get("result_payload")

    def put(self, key: str, value: dict[str, Any]) -> None:
        with self._lock:
            self._ensure_capacity_for_new_key(key)
            existing = self._records.get(key, {})
            existing.update({
                "state": existing.get("state", "completed_pending_upload"),
                "result_payload": value,
                "acked": existing.get("acked", False),
                "updated_at": time.time(),
            })
            self._records[key] = existing
            self._records.move_to_end(key)
            self._append_wal({"v": 2, "op": "upsert", "key": key, "record": existing}, fsync=True)

    def record_pre_execution(self, envelope, ack_payload: dict[str, Any]) -> None:
        with self._lock:
            key = str(envelope.idempotency_key)
            self._ensure_capacity_for_new_key(key)
            rec = {
                "idempotency_key": key,
                "correlation_id": str(envelope.correlation_id),
                "device_id": str(envelope.device_id),
                "dispatch_id": str(envelope.dispatch_id),
                "lease_id": str(envelope.lease_id),
                "invocation_id": str(envelope.invocation_id),
                "tool_id": str(envelope.tool_id),
                "idempotent": bool(getattr(envelope, "idempotent", True)),
                "state": "pre_execution",
                "ack_payload": ack_payload,
                "result_payload": None,
                "uploaded": False,
                "acked": False,
                "updated_at": time.time(),
            }
            self._records[key] = rec
            self._records.move_to_end(key)
            self._append_wal({"v": 2, "op": "upsert", "key": key, "record": rec}, fsync=True)

    def record_completed_before_upload(self, key: str, result_payload: dict[str, Any]) -> None:
        with self._lock:
            self._ensure_capacity_for_new_key(key)
            rec = self._records.get(key, {})
            rec["state"] = "completed_pending_upload"
            rec["result_payload"] = result_payload
            rec["uploaded"] = False
            rec["acked"] = False
            rec["updated_at"] = time.time()
            self._records[key] = rec
            self._records.move_to_end(key)
            self._append_wal({"v": 2, "op": "upsert", "key": key, "record": rec}, fsync=True)

    def record_unexpected_failure(self, envelope, summary: str) -> dict[str, Any]:
        """Transition pre_execution to a safe terminal/unknown-outcome state on unexpected exception."""
        with self._lock:
            key = str(envelope.idempotency_key)
            is_idemp = bool(getattr(envelope, "idempotent", True))
            failure = DeviceTaskResult(
                correlation_id=envelope.correlation_id,
                device_id=envelope.device_id,
                dispatch_id=envelope.dispatch_id,
                lease_id=envelope.lease_id,
                invocation_id=envelope.invocation_id,
                success=False,
                summary=summary[:1024],
                evidence={
                    "error_code": "execution_error" if is_idemp else "unknown_outcome",
                    "idempotent": is_idemp,
                    "replayed": False,
                },
            )
            serialized = failure.model_dump(mode="json")
            rec = self._records.get(key, {})
            rec["state"] = "failed_pending_upload" if is_idemp else "interrupted_unknown_outcome"
            rec["result_payload"] = serialized
            rec["uploaded"] = False
            rec["acked"] = False
            rec["updated_at"] = time.time()
            self._records[key] = rec
            self._records.move_to_end(key)
            self._append_wal({"v": 2, "op": "upsert", "key": key, "record": rec}, fsync=True)
            return serialized

    def mark_uploaded_pending_ack(self, key: str) -> None:
        with self._lock:
            rec = self._records.get(key)
            if rec is None:
                return
            if rec.get("state") in {"completed_pending_upload", "failed_pending_upload", "interrupted_unknown_outcome"}:
                rec["state"] = "uploaded_unacked"
            rec["uploaded"] = True
            rec["updated_at"] = time.time()
            self._append_wal({"v": 2, "op": "upsert", "key": key, "record": rec}, fsync=False)

    def mark_acknowledged(self, key: str, result_message_id: str | None = None) -> bool:
        with self._lock:
            rec = self._records.get(key)
            if rec is None:
                return False
            payload = rec.get("result_payload") or {}
            if result_message_id and payload.get("message_id") and str(payload.get("message_id")) != str(result_message_id):
                return False
            rec["state"] = "uploaded_acked"
            rec["uploaded"] = True
            rec["acked"] = True
            rec["updated_at"] = time.time()
            self._append_wal({"v": 2, "op": "upsert", "key": key, "record": rec}, fsync=False)
            return True

    def mark_acknowledged_by_invocation(
        self,
        invocation_id: str,
        result_message_id: str | None = None,
    ) -> bool:
        with self._lock:
            for key, rec in self._records.items():
                if str(rec.get("invocation_id")) == str(invocation_id):
                    return self.mark_acknowledged(key, result_message_id=result_message_id)
            return False

    def mark_uploaded(self, key: str) -> None:
        """Backward-compatible helper marking a record uploaded and acknowledged."""
        self.mark_acknowledged(key)

    def cleanup_acknowledged(self, max_age_seconds: float = 3600.0) -> int:
        with self._lock:
            now = time.time()
            to_remove = [
                k
                for k, rec in self._records.items()
                if rec.get("state") in self._EVICTABLE_STATES
                and rec.get("acked", False)
                and (now - float(rec.get("updated_at", now))) >= max_age_seconds
            ]
            for k in to_remove:
                self._records.pop(k, None)
            if to_remove:
                self._atomic_persist()
            return len(to_remove)

    def pending_uploads(self) -> list[tuple[str, dict[str, Any]]]:
        with self._lock:
            items: list[tuple[str, dict[str, Any]]] = []
            for key, rec in self._records.items():
                if (
                    not rec.get("acked", False)
                    and rec.get("result_payload")
                    and rec.get("state") in self._PENDING_UPLOAD_STATES
                ):
                    items.append((key, rec["result_payload"]))
            return items
