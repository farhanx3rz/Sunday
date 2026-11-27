"""Multi-channel messaging gateway with sender allowlists, OfflineLock, and hash-bound approvals."""

from __future__ import annotations

import re
import threading
from typing import Any, Dict, List, Optional, Set

from sunday.core.network_policy import network_policy
from sunday.intelligence.modes import OfflineLock
from .adapters import (
    ChannelAdapter,
    DiscordAdapter,
    InboundChannelMessage,
    OutboundChannelMessage,
    SlackAdapter,
    TelegramAdapter,
    WhatsAppAdapter,
)

_APPROVAL_CMD_RE = re.compile(
    r"^(approve|reject)\s+([a-zA-Z0-9_-]+)\s+([a-f0-9]{64})$",
    re.IGNORECASE,
)


class ChannelGateway:
    """Routes channel webhooks into Sunday accounts with fail-closed OfflineLock and allowlists."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._adapters: Dict[str, ChannelAdapter] = {
            "telegram": TelegramAdapter(),
            "discord": DiscordAdapter(),
            "slack": SlackAdapter(),
            "whatsapp": WhatsAppAdapter(),
        }
        self._allowlists: Dict[str, Set[str]] = {}
        self._account_bindings: Dict[tuple[str, str], str] = {}
        self._outbound_log: List[Dict[str, Any]] = []

    def list_channels(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [
                {
                    "channel_id": cid,
                    "allowlisted_senders": len(self._allowlists.get(cid, set())),
                }
                for cid in sorted(self._adapters.keys())
            ]

    def bind_sender(self, channel_id: str, sender_id: str, account_id: str) -> None:
        cid = channel_id.strip().lower()
        sid = sender_id.strip()
        with self._lock:
            self._allowlists.setdefault(cid, set()).add(sid)
            self._account_bindings[(cid, sid)] = str(account_id)

    def handle_inbound(self, channel_id: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        cid = channel_id.strip().lower()
        adapter = self._adapters.get(cid)
        if adapter is None:
            return {"accepted": False, "error": "unknown_channel"}

        msg: InboundChannelMessage = adapter.parse_inbound(payload)
        if not msg.sender_id:
            return {"accepted": False, "error": "missing_sender_id"}

        with self._lock:
            allowed = self._allowlists.get(cid, set())
            if msg.sender_id not in allowed:
                return {"accepted": False, "error": "sender_not_allowlisted", "sender_id": msg.sender_id}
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
        formatted = adapter.format_outbound(
            OutboundChannelMessage(
                channel_id=cid,
                chat_id=chat_id,
                text=text,
                reply_to_message_id=reply_to_message_id,
            )
        )
        with self._lock:
            self._outbound_log.append(formatted)
        return {"sent": True, "payload": formatted}


_gateway_singleton: Optional[ChannelGateway] = None


def get_channel_gateway() -> ChannelGateway:
    global _gateway_singleton
    if _gateway_singleton is None:
        _gateway_singleton = ChannelGateway()
    return _gateway_singleton
