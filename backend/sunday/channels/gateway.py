"""Multi-channel messaging gateway with 24 adapters, DM pairing approvals, OfflineLock, and hash-bound approvals."""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import string
import threading
import time
from typing import Any, Dict, List, Optional, Set, Tuple

from sunday.core.network_policy import network_policy
from sunday.intelligence.modes import OfflineLock
from .adapters import (
    ChannelAdapter,
    InboundChannelMessage,
    OutboundChannelMessage,
    build_default_adapters,
)

_APPROVAL_CMD_RE = re.compile(
    r"^(approve|reject)\s+([a-zA-Z0-9_-]+)\s+([a-f0-9]{64})$",
    re.IGNORECASE,
)
_PAIRING_ALPHABET = string.ascii_uppercase + string.digits


class ChannelGateway:
    """Routes channel webhooks into Sunday accounts with fail-closed DM pairing, OfflineLock, and allowlists."""

    def __init__(self, *, pairing_ttl_seconds: float = 600.0) -> None:
        self._lock = threading.Lock()
        self._adapters: Dict[str, ChannelAdapter] = build_default_adapters()
        self._allowlists: Dict[str, Set[str]] = {}
        self._account_bindings: Dict[Tuple[str, str], str] = {}
        self._channel_configs: Dict[str, Dict[str, Any]] = {
            cid: {"enabled": True, "webhook_secret_configured": False, "outbound_url": None}
            for cid in self._adapters
        }
        self._webhook_secrets: Dict[str, str] = {}
        self._pending_pairings: Dict[Tuple[str, str], Dict[str, Any]] = {}
        self._pairing_ttl_seconds = float(pairing_ttl_seconds)
        self._outbound_log: List[Dict[str, Any]] = []

    def _prune_expired_pairings_locked(self, now: float) -> None:
        expired = [k for k, rec in self._pending_pairings.items() if float(rec.get("expires_at", 0.0)) <= now]
        for k in expired:
            self._pending_pairings.pop(k, None)

    def _issue_pairing_code_locked(self, channel_id: str, sender_id: str, chat_id: str) -> Dict[str, Any]:
        now = time.time()
        self._prune_expired_pairings_locked(now)
        for (cid, code), rec in self._pending_pairings.items():
            if cid == channel_id and rec.get("sender_id") == sender_id:
                return dict(rec)
        code = "".join(secrets.choice(_PAIRING_ALPHABET) for _ in range(6))
        while (channel_id, code) in self._pending_pairings:
            code = "".join(secrets.choice(_PAIRING_ALPHABET) for _ in range(6))
        rec = {
            "channel_id": channel_id,
            "code": code,
            "sender_id": sender_id,
            "chat_id": chat_id,
            "created_at": now,
            "expires_at": now + self._pairing_ttl_seconds,
        }
        self._pending_pairings[(channel_id, code)] = rec
        return dict(rec)

    def list_channels(self) -> List[Dict[str, Any]]:
        with self._lock:
            now = time.time()
            self._prune_expired_pairings_locked(now)
            out: List[Dict[str, Any]] = []
            for cid in sorted(self._adapters.keys()):
                adapter = self._adapters[cid]
                cfg = self._channel_configs.get(cid, {})
                pending_count = sum(1 for (pcid, _), _ in self._pending_pairings.items() if pcid == cid)
                out.append(
                    {
                        "channel_id": cid,
                        "display_name": getattr(adapter, "display_name", cid.title()) or cid.title(),
                        "category": adapter.capabilities.category,
                        "capabilities": adapter.capabilities.to_dict(),
                        "enabled": bool(cfg.get("enabled", True)),
                        "webhook_secret_configured": bool(cfg.get("webhook_secret_configured", False)),
                        "allowlisted_senders": len(self._allowlists.get(cid, set())),
                        "pending_pairings": pending_count,
                    }
                )
            return out

    def configure_channel(
        self,
        channel_id: str,
        *,
        enabled: Optional[bool] = None,
        webhook_secret: Optional[str] = None,
        outbound_url: Optional[str] = None,
    ) -> Dict[str, Any]:
        cid = channel_id.strip().lower()
        with self._lock:
            if cid not in self._adapters:
                return {"configured": False, "error": "unknown_channel"}
            cfg = self._channel_configs.setdefault(
                cid, {"enabled": True, "webhook_secret_configured": False, "outbound_url": None}
            )
            if enabled is not None:
                cfg["enabled"] = bool(enabled)
            if webhook_secret is not None:
                clean_secret = webhook_secret.strip()
                cfg["webhook_secret_configured"] = bool(clean_secret)
                if clean_secret:
                    self._webhook_secrets[cid] = clean_secret
                else:
                    self._webhook_secrets.pop(cid, None)
            if outbound_url is not None:
                cfg["outbound_url"] = outbound_url.strip() or None
            return {"configured": True, "channel_id": cid, **cfg}

    def bind_sender(self, channel_id: str, sender_id: str, account_id: str) -> None:
        cid = channel_id.strip().lower()
        sid = sender_id.strip()
        with self._lock:
            self._allowlists.setdefault(cid, set()).add(sid)
            self._account_bindings[(cid, sid)] = str(account_id)

    def list_pending_pairings(self, channel_id: Optional[str] = None) -> List[Dict[str, Any]]:
        with self._lock:
            self._prune_expired_pairings_locked(time.time())
            items = [
                dict(rec)
                for (cid, _), rec in self._pending_pairings.items()
                if channel_id is None or cid == channel_id.strip().lower()
            ]
            items.sort(key=lambda r: float(r.get("created_at", 0.0)), reverse=True)
            return items

    def approve_pairing(self, channel_id: str, pairing_code: str, account_id: str) -> Dict[str, Any]:
        cid = channel_id.strip().lower()
        code = pairing_code.strip().upper()
        with self._lock:
            self._prune_expired_pairings_locked(time.time())
            rec = self._pending_pairings.pop((cid, code), None)
            if rec is None:
                return {"approved": False, "error": "pairing_not_found_or_expired"}
            sid = str(rec["sender_id"])
            self._allowlists.setdefault(cid, set()).add(sid)
            self._account_bindings[(cid, sid)] = str(account_id)
            return {
                "approved": True,
                "channel_id": cid,
                "sender_id": sid,
                "account_id": str(account_id),
                "code": code,
            }

    def reject_pairing(self, channel_id: str, pairing_code: str) -> Dict[str, Any]:
        cid = channel_id.strip().lower()
        code = pairing_code.strip().upper()
        with self._lock:
            self._prune_expired_pairings_locked(time.time())
            rec = self._pending_pairings.pop((cid, code), None)
            if rec is None:
                return {"rejected": False, "error": "pairing_not_found_or_expired"}
            return {"rejected": True, "channel_id": cid, "sender_id": rec["sender_id"], "code": code}

    def handle_inbound(
        self,
        channel_id: str,
        payload: Dict[str, Any],
        *,
        secret_token: Optional[str] = None,
    ) -> Dict[str, Any]:
        cid = channel_id.strip().lower()
        adapter = self._adapters.get(cid)
        if adapter is None:
            return {"accepted": False, "error": "unknown_channel"}

        with self._lock:
            if not self._channel_configs.get(cid, {}).get("enabled", True):
                return {"accepted": False, "error": "channel_disabled", "channel_id": cid}
            expected_secret = self._webhook_secrets.get(cid)

        if expected_secret:
            candidate = (secret_token or payload.get("webhook_secret") or "").strip()
            if not candidate or not hmac.compare_digest(candidate, expected_secret):
                return {"accepted": False, "error": "invalid_webhook_secret", "channel_id": cid}

        msg: InboundChannelMessage = adapter.parse_inbound(payload)
        if not msg.sender_id:
            return {"accepted": False, "error": "missing_sender_id"}

        with self._lock:
            allowed = self._allowlists.get(cid, set())
            if msg.sender_id not in allowed:
                pairing = self._issue_pairing_code_locked(cid, msg.sender_id, msg.chat_id)
                return {
                    "accepted": False,
                    "error": "sender_not_allowlisted",
                    "sender_id": msg.sender_id,
                    "pairing_code": pairing["code"],
                    "expires_at": pairing["expires_at"],
                }
            account_id = self._account_bindings.get((cid, msg.sender_id), "default")

        approval_cmd = self.parse_approval_command(msg.text)
        return {
            "accepted": True,
            "channel_id": cid,
            "account_id": account_id,
            "sender_id": msg.sender_id,
            "chat_id": msg.chat_id,
            "text": msg.text,
            "approval_command": approval_cmd,
        }

    @staticmethod
    def parse_approval_command(text: str) -> Optional[Dict[str, str]]:
        m = _APPROVAL_CMD_RE.match((text or "").strip())
        if not m:
            return None
        return {
            "decision": m.group(1).lower(),
            "approval_id": m.group(2),
            "proposal_hash": m.group(3).lower(),
        }

    def verify_and_decide_approval(
        self,
        *,
        channel_id: str,
        sender_id: str,
        approval_id: str,
        proposal_hash: str,
        expected_proposal_hash: str,
        decision: str,
    ) -> Dict[str, Any]:
        cid = channel_id.strip().lower()
        with self._lock:
            if sender_id not in self._allowlists.get(cid, set()):
                return {"ok": False, "error": "sender_not_allowlisted"}
        if proposal_hash.strip().lower() != expected_proposal_hash.strip().lower():
            return {"ok": False, "error": "proposal_hash_mismatch"}
        act = decision.strip().lower()
        if act not in {"approve", "reject"}:
            return {"ok": False, "error": "invalid_decision"}
        return {
            "ok": True,
            "channel_id": cid,
            "sender_id": sender_id,
            "approval_id": approval_id,
            "proposal_hash": proposal_hash.lower(),
            "status": "approved" if act == "approve" else "rejected",
        }

    def send_outbound(
        self,
        channel_id: str,
        chat_id: str,
        text: str,
        *,
        reply_to_message_id: Optional[str] = None,
        offline_lock: Optional[OfflineLock] = None,
    ) -> Dict[str, Any]:
        eff_lock = offline_lock
        if eff_lock is None:
            try:
                eff_lock = network_policy.state_store.load().offline_lock
            except Exception:
                eff_lock = OfflineLock.UNLOCKED
        if eff_lock == OfflineLock.LOCKED:
            return {"sent": False, "error": "offline_lock_blocked"}

        cid = channel_id.strip().lower()
        adapter = self._adapters.get(cid)
        if adapter is None:
            return {"sent": False, "error": "unknown_channel"}
        with self._lock:
            if not self._channel_configs.get(cid, {}).get("enabled", True):
                return {"sent": False, "error": "channel_disabled"}
        formatted = adapter.format_outbound(
            OutboundChannelMessage(
                channel_id=cid,
                chat_id=chat_id,
                text=text,
                reply_to_message_id=reply_to_message_id,
            )
        )
        formatted["timestamp"] = time.time()
        with self._lock:
            self._outbound_log.append(formatted)
        return {"sent": True, "payload": formatted}

    def list_outbound(self, limit: int = 50) -> List[Dict[str, Any]]:
        with self._lock:
            return list(reversed(self._outbound_log[-max(1, limit) :]))


_gateway_singleton: Optional[ChannelGateway] = None


def get_channel_gateway() -> ChannelGateway:
    global _gateway_singleton
    if _gateway_singleton is None:
        _gateway_singleton = ChannelGateway()
    return _gateway_singleton
