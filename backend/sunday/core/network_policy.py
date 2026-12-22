"""Centralized outbound network policy and durable security state enforcement.

Provides fail-closed persistence for OFFLINE LOCK and centralized validation of
all outbound network connections across Sunday Core and intelligence components.
"""

from __future__ import annotations

import ipaddress
import json
import logging
import os
import re
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Set
from urllib.parse import urlparse

from sunday.core.audit import audit_logger, redact_secrets
from sunday.intelligence.modes import OfflineLock, OperatingMode

logger = logging.getLogger("sunday.network_policy")


class NetworkEgressBlockedError(Exception):
    """Raised when an outbound network call is prohibited by policy."""

    def __init__(self, message: str, host: str, reason: str) -> None:
        super().__init__(message)
        self.host = host
        self.reason = reason


@dataclass
class SecurityState:
    """Durable security state for Sunday."""

    offline_lock: OfflineLock = OfflineLock.UNLOCKED
    locked_at: Optional[str] = None
    reason: Optional[str] = None
    enforcement_level: str = "app_level"  # "os_level" or "app_level"
    last_updated: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    def to_dict(self) -> Dict[str, Any]:
        return {
            "offline_lock": self.offline_lock.value,
            "locked_at": self.locked_at,
            "reason": self.reason,
            "enforcement_level": self.enforcement_level,
            "last_updated": self.last_updated,
        }


class SecurityStateStore:
    """Manages persistent security state with strict fail-closed semantics."""

    def __init__(self, state_file_path: Optional[str] = None) -> None:
        self.state_file_path = state_file_path or os.path.join(os.getcwd(), "sunday_security_state.json")
        self._lock = threading.Lock()

    def _active_path(self) -> str:
        """Return the explicitly shared lock-state path when configured.

        The PC worker is a separate process and may have a different working
        directory from the API.  A launcher can therefore provide one durable
        state location before either process starts; no runtime environment
        mutation is needed to toggle the lock.
        """
        return os.environ.get("SUNDAY_SECURITY_STATE_FILE", self.state_file_path)

    def load(self) -> SecurityState:
        """Load security state from disk. Fails closed (LOCKED) if missing or corrupt."""
        with self._lock:
            state_file_path = self._active_path()
            if not os.path.exists(state_file_path):
                # If no state file exists yet, consult config.settings.offline_lock
                try:
                    from sunday.core.config import settings

                    cfg_lock = str(getattr(settings, "offline_lock", "unlocked") or "unlocked").strip().lower()
                except Exception:
                    cfg_lock = "unlocked"
                init_lock = OfflineLock.LOCKED if cfg_lock == "locked" else OfflineLock.UNLOCKED
                return SecurityState(offline_lock=init_lock, reason="Initial default state")

            for attempt in range(5):
                try:
                    with open(state_file_path, "r", encoding="utf-8") as f:
                        data = json.load(f)

                    raw_val = data.get("offline_lock", "locked")
                    raw_lock = str(raw_val).strip().lower() if isinstance(raw_val, str) else "locked"
                    # Fail closed on any unexpected/corrupt string value
                    lock = OfflineLock.UNLOCKED if raw_lock == "unlocked" else OfflineLock.LOCKED
                    return SecurityState(
                        offline_lock=lock,
                        locked_at=data.get("locked_at"),
                        reason=data.get("reason"),
                        enforcement_level=data.get("enforcement_level", "app_level"),
                        last_updated=data.get("last_updated", datetime.now(timezone.utc).isoformat()),
                    )
                except PermissionError as exc:
                    if attempt < 4:
                        time.sleep(0.015 * (attempt + 1))
                        continue
                    logger.error(f"Failed to load security state from {state_file_path}: {exc}. Failing closed to LOCKED.")
                    return SecurityState(
                        offline_lock=OfflineLock.LOCKED,
                        locked_at=datetime.now(timezone.utc).isoformat(),
                        reason=f"Fail-closed safe state: could not parse {self.state_file_path}",
                        enforcement_level="app_level",
                    )
                except Exception as exc:
                    # FAIL CLOSED: Any read error, permission error, or JSON corruption defaults to LOCKED
                    logger.error(f"Failed to load security state from {state_file_path}: {exc}. Failing closed to LOCKED.")
                    return SecurityState(
                        offline_lock=OfflineLock.LOCKED,
                        locked_at=datetime.now(timezone.utc).isoformat(),
                        reason=f"Fail-closed safe state: could not parse {self.state_file_path}",
                        enforcement_level="app_level",
                    )

    def save(self, lock: OfflineLock, reason: Optional[str] = None, enforcement_level: str = "app_level") -> SecurityState:
        """Durable atomic write of security state."""
        with self._lock:
            state_file_path = self._active_path()
            now_iso = datetime.now(timezone.utc).isoformat()
            state = SecurityState(
                offline_lock=lock,
                locked_at=now_iso if lock == OfflineLock.LOCKED else None,
                reason=reason,
                enforcement_level=enforcement_level,
                last_updated=now_iso,
            )

            tmp_path = f"{state_file_path}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
            try:
                with open(tmp_path, "w", encoding="utf-8") as f:
                    json.dump(state.to_dict(), f, indent=2)
                # Atomic replace with bounded Windows contention retries
                for attempt in range(8):
                    try:
                        os.replace(tmp_path, state_file_path)
                        break
                    except PermissionError:
                        if attempt >= 7:
                            raise
                        time.sleep(0.015 * (attempt + 1))
            except Exception as exc:
                logger.error(f"Failed to save security state to {self.state_file_path}: {exc}")
                if os.path.exists(tmp_path):
                    try:
                        os.remove(tmp_path)
                    except Exception as rm_exc:
                        logger.debug("Ignored error in save cleanup: %s", rm_exc)
                raise
            return state


class CentralizedNetworkPolicy:
    """Central gateway for verifying whether any outbound network call is permitted."""

    LOOPBACK_HOSTS: Set[str] = {
        "localhost",
        "127.0.0.1",
        "::1",
        "0.0.0.0",
        "host.docker.internal",
    }

    def __init__(self, state_store: Optional[SecurityStateStore] = None) -> None:
        self.state_store = state_store or SecurityStateStore()
        self._blocked_attempts: List[Dict[str, Any]] = []
        self._lock = threading.Lock()

    @classmethod
    def is_loopback(cls, host_or_url: str) -> bool:
        """Evaluate if the destination is strictly a local loopback address.

        Handles:
        - URLs: http://127.0.0.1:8000, http://[::1]:8000, https://localhost
        - IPv4: 127.0.0.1, 127.x.x.x
        - IPv6: ::1, [::1], 0:0:0:0:0:0:0:1
        - Hostnames: localhost
        """
        if not host_or_url:
            return False

        candidate = host_or_url.strip()

        # Extract hostname from URL if protocol present
        if "://" in candidate:
            try:
                parsed = urlparse(candidate)
                host = parsed.hostname or ""
            except Exception:
                host = candidate.split("://")[1].split("/")[0]
        else:
            # Check host:port format
            if ":" in candidate:
                # Could be IPv6 with brackets [::1]:port or bare ::1
                if candidate.startswith("[") and "]" in candidate:
                    host = candidate.split("]")[0].strip("[")
                elif candidate.count(":") == 1:
                    # IPv4 host:port
                    host = candidate.split(":")[0]
                else:
                    # Bare IPv6 address (e.g. ::1)
                    host = candidate
            else:
                host = candidate

        host = host.strip("[]").strip().lower()

        if host in cls.LOOPBACK_HOSTS:
            return True

        # Check loopback via ipaddress parser (IPv4 127.0.0.0/8 and IPv6 ::1)
        try:
            ip = ipaddress.ip_address(host)
            return ip.is_loopback
        except ValueError:
            pass

        # Regex fallback for 127.0.0.0/8 subnet
        if re.match(r"^127(?:\.[0-9]+){3}$", host):
            return True

        return False

    def validate_outbound_call(
        self,
        destination: str,
        operating_mode: Optional[OperatingMode] = None,
        offline_lock: Optional[OfflineLock] = None,
        component: str = "core",
    ) -> None:
        """Validate if an outbound network call is allowed under current security policy.

        Raises:
            NetworkEgressBlockedError: If connection is prohibited.
        """
        # Resolve active offline lock state (durable disk lock always supersedes caller overrides)
        active_state = self.state_store.load()
        if active_state.offline_lock == OfflineLock.LOCKED or offline_lock == OfflineLock.LOCKED:
            lock = OfflineLock.LOCKED
        else:
            lock = offline_lock or active_state.offline_lock
        from sunday.core.config import settings

        mode = operating_mode or OperatingMode(settings.operating_mode)

        # Loopback is always permitted for local communication
        if self.is_loopback(destination):
            return

        # 1. OFFLINE LOCK check (Supercedes all)
        if lock == OfflineLock.LOCKED:
            err_msg = f"OFFLINE LOCK is active: outbound request to '{destination}' blocked ({active_state.reason or 'User engaged'})"
            self._record_blocked(destination, component, "OFFLINE_LOCK")
            raise NetworkEgressBlockedError(err_msg, host=destination, reason="OFFLINE_LOCK")

        # 2. LOCAL mode check (cloud providers and non-browser egress blocked; browser egress allowed if allow_local_browser_egress is configured and Offline Lock unlocked)
        if mode == OperatingMode.LOCAL:
            allow_local_browser = getattr(settings, "allow_local_browser_egress", True) and lock != OfflineLock.LOCKED
            if component == "browser" and allow_local_browser:
                return
            err_msg = f"LOCAL mode forbids outbound external request to '{destination}'"
            self._record_blocked(destination, component, "LOCAL_MODE")
            raise NetworkEgressBlockedError(err_msg, host=destination, reason="LOCAL_MODE")

    def _record_blocked(self, destination: str, component: str, reason: str) -> None:
        """Record blocked egress attempts safely without payload leaks."""
        record = {
            "destination": redact_secrets(destination),
            "component": component,
            "reason": reason,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }
        with self._lock:
            self._blocked_attempts.append(record)
            if len(self._blocked_attempts) > 100:
                self._blocked_attempts.pop(0)

        logger.warning(f"Blocked outbound egress attempt: {record}")

    def get_blocked_attempts(self, limit: int = 50) -> List[Dict[str, Any]]:
        with self._lock:
            items = list(self._blocked_attempts)
        items.reverse()
        return items[:limit]


# Singleton instance
network_policy = CentralizedNetworkPolicy()
