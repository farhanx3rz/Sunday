"""Multi-channel messaging gateway with 24 adapters, DM pairing approvals, OfflineLock, and hash-bound approvals."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import string
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

import httpx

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

    def __init__(self, *, pairing_ttl_seconds: float = 600.0, db_path: Optional[str] = None) -> None:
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
        self._seen_webhook_nonces: Dict[str, float] = {}
        self._db_conn = self._init_db(db_path)
        self._load_state_locked()

    @staticmethod
    def _resolve_db_path(db_path: Optional[str]) -> str:
        if db_path:
            return db_path
        env_path = os.environ.get("SUNDAY_CHANNELS_DB")
        if env_path:
            return env_path
        if os.environ.get("PYTEST_CURRENT_TEST"):
            return ":memory:"
        target = Path.home() / ".sunday" / "channels_state.db"
        target.parent.mkdir(parents=True, exist_ok=True)
        return str(target)

    def _init_db(self, db_path: Optional[str]) -> sqlite3.Connection:
        resolved = self._resolve_db_path(db_path)
        conn = sqlite3.connect(resolved, check_same_thread=False)
        if resolved != ":memory:":
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS channel_configs (
                channel_id TEXT PRIMARY KEY,
                enabled INTEGER NOT NULL,
                webhook_secret TEXT,
                outbound_url TEXT
            );
            CREATE TABLE IF NOT EXISTS channel_allowlist (
                channel_id TEXT NOT NULL,
                sender_id TEXT NOT NULL,
                account_id TEXT NOT NULL,
                PRIMARY KEY (channel_id, sender_id)
            );
            CREATE TABLE IF NOT EXISTS pending_pairings (
                channel_id TEXT NOT NULL,
                code TEXT NOT NULL,
                sender_id TEXT NOT NULL,
                chat_id TEXT NOT NULL,
                created_at REAL NOT NULL,
                expires_at REAL NOT NULL,
                PRIMARY KEY (channel_id, code)
            );
            """
        )
        conn.commit()
        return conn

    def _load_state_locked(self) -> None:
        cur = self._db_conn.cursor()
        for cid, enabled, secret, outbound_url in cur.execute(
            "SELECT channel_id, enabled, webhook_secret, outbound_url FROM channel_configs"
        ):
            if cid in self._adapters:
                self._channel_configs[cid] = {
                    "enabled": bool(enabled),
                    "webhook_secret_configured": bool(secret),
                    "outbound_url": outbound_url,
                }
                if secret:
                    self._webhook_secrets[cid] = secret
        for cid, sid, acct in cur.execute(
            "SELECT channel_id, sender_id, account_id FROM channel_allowlist"
        ):
            self._allowlists.setdefault(cid, set()).add(sid)
            self._account_bindings[(cid, sid)] = acct
        now = time.time()
        for cid, code, sid, chat_id, created_at, expires_at in cur.execute(
            "SELECT channel_id, code, sender_id, chat_id, created_at, expires_at FROM pending_pairings"
        ):
            if float(expires_at) > now:
                self._pending_pairings[(cid, code)] = {
                    "channel_id": cid,
                    "code": code,
                    "sender_id": sid,
                    "chat_id": chat_id,
                    "created_at": created_at,
                    "expires_at": expires_at,
                }

    def _persist_channel_config_locked(self, cid: str) -> None:
        cfg = self._channel_configs[cid]
        secret = self._webhook_secrets.get(cid)
        self._db_conn.execute(
            """
            INSERT INTO channel_configs (channel_id, enabled, webhook_secret, outbound_url)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(channel_id) DO UPDATE SET
                enabled = excluded.enabled,
                webhook_secret = excluded.webhook_secret,
                outbound_url = excluded.outbound_url
            """,
            (cid, 1 if cfg.get("enabled", True) else 0, secret, cfg.get("outbound_url")),
        )
        self._db_conn.commit()

    def _persist_allowlist_locked(self, cid: str, sender_id: str, account_id: str) -> None:
        self._db_conn.execute(
            """
            INSERT INTO channel_allowlist (channel_id, sender_id, account_id)
            VALUES (?, ?, ?)
            ON CONFLICT(channel_id, sender_id) DO UPDATE SET account_id = excluded.account_id
            """,
            (cid, sender_id, account_id),
        )
        self._db_conn.commit()

    def _persist_pairing_locked(self, rec: Dict[str, Any]) -> None:
        self._db_conn.execute(
            """
            INSERT INTO pending_pairings (channel_id, code, sender_id, chat_id, created_at, expires_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(channel_id, code) DO UPDATE SET
                sender_id = excluded.sender_id,
                chat_id = excluded.chat_id,
                created_at = excluded.created_at,
                expires_at = excluded.expires_at
            """,
            (
                rec["channel_id"],
                rec["code"],
                rec["sender_id"],
                rec["chat_id"],
                rec["created_at"],
                rec["expires_at"],
            ),
        )
        self._db_conn.commit()

    def _delete_pairing_locked(self, cid: str, code: str) -> None:
        self._db_conn.execute(
            "DELETE FROM pending_pairings WHERE channel_id = ? AND code = ?",
            (cid, code),
        )
        self._db_conn.commit()

    def _prune_expired_pairings_locked(self, now: float) -> None:
        expired = [k for k, rec in self._pending_pairings.items() if float(rec.get("expires_at", 0.0)) <= now]
        for k in expired:
            self._pending_pairings.pop(k, None)
        if expired:
            self._db_conn.execute("DELETE FROM pending_pairings WHERE expires_at <= ?", (now,))
            self._db_conn.commit()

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
        self._persist_pairing_locked(rec)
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
            self._persist_channel_config_locked(cid)
            return {"configured": True, "channel_id": cid, **cfg}

    def bind_sender(self, channel_id: str, sender_id: str, account_id: str) -> None:
        cid = channel_id.strip().lower()
        sid = sender_id.strip()
        with self._lock:
            self._allowlists.setdefault(cid, set()).add(sid)
            self._account_bindings[(cid, sid)] = str(account_id)
            self._persist_allowlist_locked(cid, sid, str(account_id))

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
            self._delete_pairing_locked(cid, code)
            self._persist_allowlist_locked(cid, sid, str(account_id))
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
            self._delete_pairing_locked(cid, code)
            return {"rejected": True, "channel_id": cid, "sender_id": rec["sender_id"], "code": code}

    def _verify_webhook_auth(
        self,
        cid: str,
        expected_secret: str,
        *,
        secret_token: Optional[str],
        raw_body: Optional[bytes],
        headers: Optional[Dict[str, str]],
        payload: Dict[str, Any],
    ) -> bool:
        norm_headers = {str(k).lower(): str(v) for k, v in (headers or {}).items()}
        body_bytes = raw_body if raw_body is not None else b""

        # Slack: v0=<hex> over v0:<timestamp>:<raw_body> with 5-minute replay window
        slack_sig = norm_headers.get("x-slack-signature", "").strip()
        slack_ts = norm_headers.get("x-slack-request-timestamp", "").strip()
        if cid == "slack" or slack_sig:
            if not slack_sig or not slack_ts or raw_body is None:
                return False
            try:
                ts_val = float(slack_ts)
            except ValueError:
                return False
            if abs(time.time() - ts_val) > 300.0:
                return False
            basestring = f"v0:{slack_ts}:".encode("utf-8") + body_bytes
            expected_sig = "v0=" + hmac.new(
                expected_secret.encode("utf-8"), basestring, hashlib.sha256
            ).hexdigest()
            return hmac.compare_digest(slack_sig, expected_sig)

        # GitHub / Meta (WhatsApp, Messenger, Instagram): sha256=<hex> over raw_body
        hub_sig = (
            norm_headers.get("x-hub-signature-256")
            or norm_headers.get("x-webhook-signature-256")
            or ""
        ).strip()
        if hub_sig:
            if raw_body is None:
                return False
            expected_sig = "sha256=" + hmac.new(
                expected_secret.encode("utf-8"), body_bytes, hashlib.sha256
            ).hexdigest()
            return hmac.compare_digest(hub_sig.lower(), expected_sig.lower())

        # Telegram secret header or generic X-Webhook-Secret header
        header_secret = (
            norm_headers.get("x-telegram-bot-api-secret-token")
            or norm_headers.get("x-webhook-secret")
            or secret_token
            or ""
        ).strip()
        if header_secret:
            return hmac.compare_digest(header_secret, expected_secret)

        # Direct unit-test call without HTTP raw_body may pass webhook_secret in payload
        if raw_body is None and isinstance(payload.get("webhook_secret"), str):
            return hmac.compare_digest(payload["webhook_secret"].strip(), expected_secret)
        return False

    def handle_inbound(
        self,
        channel_id: str,
        payload: Dict[str, Any],
        *,
        secret_token: Optional[str] = None,
        raw_body: Optional[bytes] = None,
        headers: Optional[Dict[str, str]] = None,
        require_webhook_secret: bool = False,
    ) -> Dict[str, Any]:
        cid = channel_id.strip().lower()
        adapter = self._adapters.get(cid)
        if adapter is None:
            return {"accepted": False, "error": "unknown_channel"}

        with self._lock:
            if not self._channel_configs.get(cid, {}).get("enabled", True):
                return {"accepted": False, "error": "channel_disabled", "channel_id": cid}
            expected_secret = self._webhook_secrets.get(cid)

        if require_webhook_secret and not expected_secret:
            return {"accepted": False, "error": "webhook_secret_not_configured", "channel_id": cid}

        if expected_secret:
            if not self._verify_webhook_auth(
                cid,
                expected_secret,
                secret_token=secret_token,
                raw_body=raw_body,
                headers=headers,
                payload=payload,
            ):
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
        require_delivery_target: bool = False,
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
            cfg = self._channel_configs.get(cid, {})
            if not cfg.get("enabled", True):
                return {"sent": False, "error": "channel_disabled"}
            outbound_url = cfg.get("outbound_url")

        formatted = adapter.format_outbound(
            OutboundChannelMessage(
                channel_id=cid,
                chat_id=chat_id,
                text=text,
                reply_to_message_id=reply_to_message_id,
            )
        )
        formatted["timestamp"] = time.time()

        if outbound_url:
            try:
                resp = httpx.post(outbound_url, json=formatted, timeout=10.0)
                if resp.status_code >= 400:
                    return {
                        "sent": False,
                        "error": "delivery_failed",
                        "status_code": resp.status_code,
                    }
            except Exception as exc:
                return {"sent": False, "error": f"delivery_failed: {exc}"}
        elif require_delivery_target:
            return {"sent": False, "error": "delivery_not_configured"}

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
