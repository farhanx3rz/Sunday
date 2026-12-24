"""Mobile companion Web Push / FCM subscription & proactive alert queue (OpenClaw-inspired)."""

from __future__ import annotations

from datetime import datetime, timezone
import threading
from typing import Any, Dict, List, Optional
import uuid

from sunday.core.network_policy import network_policy
from sunday.intelligence.modes import OfflineLock


class PushNotificationService:
    """Manages mobile push subscriptions and bounded proactive alert queues."""

    def __init__(self, max_queue_per_device: int = 100) -> None:
        self._lock = threading.Lock()
        self._max_queue = max(10, int(max_queue_per_device))
        self._subscriptions: Dict[str, Dict[str, Any]] = {}
        self._queues: Dict[str, List[Dict[str, Any]]] = {}

    def register_subscription(
        self,
        *,
        device_id: str,
        account_id: str,
        platform: str,
        endpoint_or_token: str,
    ) -> Dict[str, Any]:
        sub = {
            "device_id": str(device_id),
            "account_id": str(account_id),
            "platform": str(platform).strip().lower(),
            "endpoint_or_token": str(endpoint_or_token).strip(),
            "registered_at": datetime.now(timezone.utc).isoformat(),
        }
        with self._lock:
            self._subscriptions[str(device_id)] = sub
        return sub

    def get_subscription(self, device_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            sub = self._subscriptions.get(str(device_id))
            return dict(sub) if sub is not None else None

    def enqueue_alert(
        self,
        *,
        device_id: str,
        category: str,
        title: str,
        body: str,
        metadata: Optional[Dict[str, Any]] = None,
        offline_lock: Optional[OfflineLock] = None,
    ) -> Dict[str, Any]:
        eff_lock = offline_lock
        if eff_lock is None:
            try:
                eff_lock = network_policy.state_store.load().offline_lock
            except Exception:
                eff_lock = OfflineLock.UNLOCKED
        if eff_lock == OfflineLock.LOCKED:
            return {"queued": False, "error": "offline_lock_blocked"}

        did = str(device_id)
        with self._lock:
            if did not in self._subscriptions:
                return {"queued": False, "error": "device_not_subscribed"}
            alert = {
                "notification_id": str(uuid.uuid4()),
                "device_id": did,
                "category": str(category),
                "title": str(title),
                "body": str(body),
                "metadata": dict(metadata or {}),
                "created_at": datetime.now(timezone.utc).isoformat(),
            }
            q = self._queues.setdefault(did, [])
            q.append(alert)
            if len(q) > self._max_queue:
                del q[: len(q) - self._max_queue]
        return {"queued": True, "notification": alert}

    def list_notifications(self, device_id: str) -> List[Dict[str, Any]]:
        with self._lock:
            return list(self._queues.get(str(device_id), []))


_push_singleton: Optional[PushNotificationService] = None


def get_push_service() -> PushNotificationService:
    global _push_singleton
    if _push_singleton is None:
        _push_singleton = PushNotificationService()
    return _push_singleton
