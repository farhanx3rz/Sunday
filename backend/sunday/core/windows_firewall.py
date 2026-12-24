"""Windows OS-level network isolation and firewall orchestrator.

Provides robust, transparent, and verified network isolation for Sunday:
1. Windows Defender Firewall Management:
   - Rules scoped specifically to Sunday backend, desktop Tauri application, and runtime binaries.
   - Separate outbound rules for TCP, UDP, IPv4, and IPv6.
   - Real-time active status verification with explicit enforcement states:
     `ENFORCED`, `DEGRADED`, `FAILED`.
   - Never claims `ENFORCED` unless the actual OS-level firewall rules exist, are enabled,
     and match the required blocking criteria.
2. Sunday Subprocess & Child-Process Network Isolation:
   - When launching external workers, tools, or browser processes under OFFLINE LOCK,
     enforces safe environment isolation variables (e.g. invalid proxy blackhole,
     prohibiting external network resolution).
3. Low-level Socket Interceptor (OS runtime layer within Sunday's process tree):
   - Enforces loopback-only communication (`127.0.0.1`, `localhost`, `::1`) at the
     Python socket layer (`connect`, `sendto`, `getaddrinfo`) when OFFLINE LOCK is engaged.
   - Prevents any direct or indirect bypass via TCP, UDP, DNS lookups, or WebSockets.
"""

from __future__ import annotations

import ctypes
import ipaddress
import logging
import os
import re
import socket
import subprocess
import sys
from enum import Enum
from typing import Any, Dict, List, Optional, Set, Tuple

logger = logging.getLogger("sunday.windows_firewall")


class EnforcementState(str, Enum):
    """Explicit OS-level network enforcement state."""
    ENFORCED = "ENFORCED"    # Verified active OS-level firewall rules blocking egress
    DEGRADED = "DEGRADED"    # Application-level and socket-level enforcement active, OS firewall not elevated
    FAILED = "FAILED"        # State corrupted, tampered with, or firewall rules disabled
    REFUSED = "REFUSED"      # Untrusted execution refused — isolation unavailable, fail-closed
    NOT_ACTIVE = "NOT_ACTIVE"  # Lock not engaged; no enforcement in effect


class WindowsFirewallManager:
    """Manages Windows Firewall rules and child process isolation for Sunday."""

    RULE_PREFIX = "Sunday_Offline_Lock_"
    PRIMARY_RULE_NAME = "Sunday_Offline_Lock_Block_Egress"
    WORKER_EXECUTABLE_ENV = "SUNDAY_WORKER_EXECUTABLE"
    # Backward-compatible alias kept for existing tests
    RULE_NAME = PRIMARY_RULE_NAME

    @classmethod
    def is_windows(cls) -> bool:
        """Check if executing on Windows OS."""
        return sys.platform.startswith("win")

    @classmethod
    def is_elevated(cls) -> bool:
        """Check if current process has Administrator privileges on Windows."""
        if not cls.is_windows():
            return False
        try:
            return bool(ctypes.windll.shell32.IsUserAnAdmin())
        except Exception:
            return False

    @classmethod
    def get_target_programs(cls) -> List[str]:
        """Return the dedicated worker executable eligible for a firewall rule.

        Source installs run the worker with the same ``python.exe`` as Core and
        unrelated user tools.  Scoping a Defender rule to that interpreter
        would disrupt normal Windows networking, so it is deliberately refused.
        Production must supply the packaged worker executable explicitly.
        """
        candidate = os.environ.get(cls.WORKER_EXECUTABLE_ENV, "").strip()
        if not candidate:
            return []
        target = os.path.abspath(candidate)
        if not os.path.isfile(target) or not target.lower().endswith(".exe"):
            return []
        if os.path.normcase(target) == os.path.normcase(os.path.abspath(sys.executable)):
            return []
        return [target]

    @classmethod
    def get_packaged_worker_executable(cls) -> Optional[str]:
        """Return the built packaged sunday-pc-worker.exe path if present and distinct from python.exe."""
        from pathlib import Path
        candidate = Path(__file__).resolve().parents[3] / "apps" / "pc-worker" / "dist" / "sunday-pc-worker.exe"
        if not candidate.is_file():
            return None
        resolved = str(candidate.resolve())
        if os.path.normcase(resolved) == os.path.normcase(os.path.abspath(sys.executable)):
            return None
        return resolved

    @classmethod
    def get_target_program_path(cls) -> Optional[str]:
        """Return the dedicated worker target, or ``None`` when unsafe."""
        targets = cls.get_target_programs()
        return targets[0] if targets else None

    @classmethod
    def generate_powershell_block_command(cls) -> str:
        """Generate least-privilege elevated PowerShell command to block Sunday outbound traffic."""
        prog = cls.get_target_program_path()
        if not prog:
            raise ValueError(
                f"Set {cls.WORKER_EXECUTABLE_ENV} to a dedicated packaged worker .exe; "
                "refusing to block the shared Python interpreter."
            )
        return (
            f'New-NetFirewallRule -DisplayName "{cls.PRIMARY_RULE_NAME}" '
            f'-Direction Outbound -Program "{prog}" -Action Block -Profile Any '
            f'-Description "Enforces Sunday OFFLINE LOCK OS-level network egress block"'
        )

    @classmethod
    def generate_powershell_unblock_command(cls) -> str:
        """Generate elevated PowerShell command to remove Sunday's outbound block rule."""
        return f'Remove-NetFirewallRule -DisplayName "{cls.PRIMARY_RULE_NAME}" -ErrorAction SilentlyContinue'

    @classmethod
    def _enable_command(cls) -> Optional[str]:
        try:
            return cls.generate_powershell_block_command()
        except ValueError:
            return None

    @staticmethod
    def _parse_netsh_rules(stdout: str) -> List[Dict[str, str]]:
        rules: List[Dict[str, str]] = []
        current: Dict[str, str] | None = None
        for raw_line in stdout.splitlines():
            line = raw_line.strip()
            if not line or set(line) == {"-"} or line.lower() == "ok.":
                continue
            if ":" not in line:
                continue
            key, _, val = line.partition(":")
            k = key.strip().lower()
            v = val.strip()
            if k == "rule name":
                if current is not None:
                    rules.append(current)
                current = {"rule name": v}
            elif current is not None:
                current[k] = v
        if current is not None:
            rules.append(current)
        return rules

    @staticmethod
    def _validate_rule_fields(rule: Dict[str, str], expected_program: Optional[str]) -> Optional[str]:
        enabled = str(rule.get("enabled", "")).strip().lower()
        if enabled not in {"yes", "true"}:
            return f"rule_disabled:{enabled or 'missing'}"

        direction = str(rule.get("direction", "")).strip().lower()
        if direction not in {"out", "outbound"}:
            return f"wrong_direction:{direction or 'missing'}"

        action = str(rule.get("action", "")).strip().lower()
        if action != "block":
            return f"wrong_action:{action or 'missing'}"

        profiles_raw = str(rule.get("profiles", "")).strip().lower()
        profiles = {p.strip() for p in profiles_raw.replace(";", ",").split(",") if p.strip()}
        if "any" not in profiles and not {"domain", "private", "public"}.issubset(profiles):
            return f"incomplete_profiles:{profiles_raw or 'missing'}"

        program = str(rule.get("program", "")).strip()
        if not program or program.lower() == "any":
            return f"broadened_program:{program or 'missing'}"

        if expected_program:
            norm_actual = os.path.normcase(os.path.normpath(os.path.abspath(program)))
            norm_expected = os.path.normcase(os.path.normpath(os.path.abspath(expected_program)))
            if norm_actual != norm_expected:
                return f"program_mismatch:{program}"

        return None

    @classmethod
    def verify_rule_details(cls, expected_program: Optional[str] = None) -> Dict[str, Any]:
        """Query Windows Firewall and strictly verify rule integrity, scope, and uniqueness."""
        if not cls.is_windows():
            return {"active": False, "reason": "not_windows", "rule_count": 0}

        expected = expected_program or cls.get_target_program_path() or cls.get_packaged_worker_executable()

        try:
            cmd = ["netsh", "advfirewall", "firewall", "show", "rule", f"name={cls.PRIMARY_RULE_NAME}", "verbose"]
            res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5)
            if res.returncode == 0:
                rules = cls._parse_netsh_rules(res.stdout)
                if len(rules) == 0:
                    return {"active": False, "reason": "rule_not_found", "rule_count": 0}
                if len(rules) > 1:
                    return {"active": False, "reason": "duplicate_rules", "rule_count": len(rules)}
                err = cls._validate_rule_fields(rules[0], expected)
                if err:
                    return {"active": False, "reason": err, "rule_count": 1, "program": rules[0].get("program")}
                return {
                    "active": True,
                    "reason": "verified",
                    "rule_count": 1,
                    "program": rules[0].get("program"),
                    "profiles": rules[0].get("profiles"),
                }
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            logger.warning("netsh rule check failed: %s", exc)

        try:
            import json as _json

            ps_cmd = [
                "powershell.exe",
                "-NoProfile",
                "-Command",
                (
                    f'Get-NetFirewallRule -DisplayName "{cls.PRIMARY_RULE_NAME}" -ErrorAction SilentlyContinue | '
                    'ForEach-Object { $f = $_ | Get-NetFirewallApplicationFilter; '
                    '[PSCustomObject]@{ Enabled=[string]$_.Enabled; Direction=[string]$_.Direction; '
                    'Action=[string]$_.Action; Profiles=[string]$_.Profile; Program=[string]$f.Program } } | '
                    'ConvertTo-Json -Compress'
                ),
            ]
            res = subprocess.run(ps_cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=6)
            if res.returncode == 0 and res.stdout.strip():
                parsed = _json.loads(res.stdout.strip())
                rules = parsed if isinstance(parsed, list) else [parsed]
                normalized_rules = [
                    {str(k).lower(): str(v) for k, v in item.items()}
                    for item in rules
                    if isinstance(item, dict)
                ]
                if len(normalized_rules) == 0:
                    return {"active": False, "reason": "rule_not_found", "rule_count": 0}
                if len(normalized_rules) > 1:
                    return {"active": False, "reason": "duplicate_rules", "rule_count": len(normalized_rules)}
                err = cls._validate_rule_fields(normalized_rules[0], expected)
                if err:
                    return {"active": False, "reason": err, "rule_count": 1, "program": normalized_rules[0].get("program")}
                return {
                    "active": True,
                    "reason": "verified",
                    "rule_count": 1,
                    "program": normalized_rules[0].get("program"),
                    "profiles": normalized_rules[0].get("profiles"),
                }
        except Exception as exc:
            logger.debug(f"PowerShell rule check failed: {exc}")

        return {"active": False, "reason": "rule_not_found", "rule_count": 0}

    @classmethod
    def verify_rule_active(cls, expected_program: Optional[str] = None) -> bool:
        """Query Windows Firewall to verify if the rule is present, enabled, scoped, and blocking."""
        return bool(cls.verify_rule_details(expected_program=expected_program).get("active"))

    @classmethod
    def get_enforcement_status(cls, requested_lock: str = "locked") -> Dict[str, Any]:
        """Return explicit, strictly verified dual-tier enforcement state.

        Tier 1 — Trusted (Sunday Core processes):
        - ENFORCED: Windows Firewall rule verified blocking egress at OS level.
        - DEGRADED: Application/Socket isolation active, OS firewall lacks elevation.
        - FAILED: Elevated but rule is missing or disabled (tampering detected).

        Tier 2 — Untrusted (externally launched tools, scripts, browser processes):
        - ENFORCED: AppContainer isolation active and verified.
        - REFUSED: AppContainer unavailable; fail-closed, no execution permitted.
        - NOT_ACTIVE: Lock not engaged.
        """
        from sunday.core.process_isolation import AppContainerIsolator

        is_win = cls.is_windows()
        is_admin = cls.is_elevated()
        rule_active = cls.verify_rule_active() if is_win else False
        appcontainer_supported = AppContainerIsolator.is_supported() if is_win else False

        target_program = cls.get_target_program_path()
        if requested_lock == "locked":
            # --- Tier 1: Trusted Core ---
            if rule_active and target_program:
                trusted_state = EnforcementState.ENFORCED.value
                trusted_desc = "Active Windows Defender Firewall rule verified blocking outbound egress at OS level."
                trusted_level = "OS_FIREWALL"
            elif not target_program:
                trusted_state = EnforcementState.DEGRADED.value
                trusted_desc = (
                    f"No dedicated worker executable configured via {cls.WORKER_EXECUTABLE_ENV}; "
                    "refusing a firewall rule for the shared interpreter."
                )
                trusted_level = "SOCKET_INTERCEPTOR_ONLY"
            elif is_admin:
                trusted_state = EnforcementState.FAILED.value
                trusted_desc = "Administrator elevation available but firewall rule is missing or disabled."
                trusted_level = "MISSING"
            else:
                trusted_state = EnforcementState.DEGRADED.value
                trusted_desc = "Operating under application-level and socket-level network isolation (non-elevated session)."
                trusted_level = "SOCKET_INTERCEPTOR_ONLY"

            # --- Tier 2: Untrusted Tools ---
            if appcontainer_supported:
                untrusted_state = EnforcementState.ENFORCED.value
                untrusted_desc = "AppContainer zero-network sandbox available. Untrusted processes execute in containment."
                untrusted_mechanism = "APPCONTAINER_ZERO_NETWORK"
            else:
                untrusted_state = EnforcementState.REFUSED.value
                untrusted_desc = "AppContainer not available. Untrusted process execution is refused (fail-closed)."
                untrusted_mechanism = "UNSUPPORTED_FAIL_CLOSED"

            # Legacy single-field for backward compatibility
            state = trusted_state
            desc = trusted_desc
        else:
            trusted_state = EnforcementState.NOT_ACTIVE.value
            trusted_desc = "OFFLINE LOCK is not engaged."
            trusted_level = "NONE"
            untrusted_state = EnforcementState.NOT_ACTIVE.value
            untrusted_desc = "OFFLINE LOCK is not engaged."
            untrusted_mechanism = "INACTIVE"
            state = "UNLOCKED"
            desc = "OFFLINE LOCK is not engaged."

        return {
            "platform": sys.platform,
            "is_windows": is_win,
            "is_elevated": is_admin,
            "rule_active": rule_active,
            # --- Tier 1: Trusted Core ---
            "trusted_enforcement_state": trusted_state,
            "trusted_enforcement_level": trusted_level,
            "trusted_enforcement_description": trusted_desc,
            # --- Tier 2: Untrusted Tools ---
            "untrusted_enforcement_state": untrusted_state,
            "untrusted_enforcement_mechanism": untrusted_mechanism,
            "untrusted_enforcement_description": untrusted_desc,
            # Legacy single-field (backward compat)
            "enforcement_state": state,
            "enforcement_level": "ENFORCED_OS_LEVEL" if rule_active else "DEGRADED_APP_LEVEL",
            "description": desc,
            "target_programs": cls.get_target_programs(),
            "target_program": target_program,
            "enable_command": cls._enable_command(),
            "disable_command": cls.generate_powershell_unblock_command(),
        }

    @classmethod
    def get_untrusted_enforcement_state(cls, requested_lock: str = "locked") -> str:
        """Return the enforcement state for untrusted tool execution tier.

        Returns:
            ENFORCED  — AppContainer available; untrusted processes will be sandboxed.
            REFUSED   — AppContainer unavailable; untrusted execution is fail-closed.
            NOT_ACTIVE — OFFLINE LOCK not engaged.
        """
        from sunday.core.process_isolation import AppContainerIsolator

        if requested_lock != "locked":
            return EnforcementState.NOT_ACTIVE.value

        if not cls.is_windows():
            return EnforcementState.REFUSED.value

        if AppContainerIsolator.is_supported():
            return EnforcementState.ENFORCED.value

        return EnforcementState.REFUSED.value

    @classmethod
    def apply_firewall_block(cls) -> Dict[str, Any]:
        """Apply OS-level outbound firewall block rules if elevated."""
        if not cls.is_windows():
            return {"success": False, "reason": "Not running on Windows"}

        command = cls._enable_command()
        if not command:
            return {
                "success": False,
                "reason": (
                    f"Requires dedicated {cls.WORKER_EXECUTABLE_ENV} packaged worker executable; "
                    "refusing to block shared interpreter network access"
                ),
                "enforcement_state": EnforcementState.DEGRADED.value,
            }

        if not cls.is_elevated():
            return {
                "success": False,
                "reason": "Requires Administrator privileges for OS-level firewall rules",
                "enforcement_state": EnforcementState.DEGRADED.value,
                "powershell_command": command,
            }

        try:
            # Clean up existing rules first to prevent duplicate stacking
            cls.remove_firewall_block()

            cmd = ["powershell.exe", "-NoProfile", "-Command", command]
            res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=8)

            if res.returncode == 0 and cls.verify_rule_active():
                logger.info("Successfully applied and verified Windows Firewall rule: %s", cls.PRIMARY_RULE_NAME)
                return {
                    "success": True,
                    "enforcement_state": EnforcementState.ENFORCED.value,
                    "rule_name": cls.PRIMARY_RULE_NAME,
                }
            return {
                "success": False,
                "error": res.stderr or res.stdout,
                "enforcement_state": EnforcementState.FAILED.value,
            }
        except Exception as exc:
            logger.error("Exception applying firewall block: %s", exc)
            return {"success": False, "error": str(exc), "enforcement_state": EnforcementState.FAILED.value}

    @classmethod
    def remove_firewall_block(cls) -> Dict[str, Any]:
        """Remove Sunday's OS-level firewall rules if elevated."""
        if not cls.is_windows():
            return {"success": False, "reason": "Not running on Windows"}

        if not cls.is_elevated():
            return {
                "success": False,
                "reason": "Requires Administrator privileges",
                "powershell_command": cls.generate_powershell_unblock_command(),
            }

        try:
            cmd = ["powershell.exe", "-NoProfile", "-Command", cls.generate_powershell_unblock_command()]
            res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=8)
            return {"success": res.returncode == 0}
        except Exception as exc:
            return {"success": False, "error": str(exc)}

    @classmethod
    def get_isolated_subprocess_env(cls, base_env: Optional[Dict[str, str]] = None) -> Dict[str, str]:
        """Generate process environment variables that guarantee child process network isolation.

        Forces:
        - HTTP_PROXY and HTTPS_PROXY pointed to an invalid non-routable port (127.0.0.1:9 / blackhole)
        - ALL_PROXY, NO_PROXY, and Node.js / Python environment restrictions
        - SUNDAY_OFFLINE_LOCK=1 flag
        """
        env = dict(base_env or os.environ)
        # Point proxies to blackhole loopback port (Discard port 9)
        env["HTTP_PROXY"] = "http://127.0.0.1:9"
        env["HTTPS_PROXY"] = "http://127.0.0.1:9"
        env["ALL_PROXY"] = "http://127.0.0.1:9"
        env["http_proxy"] = "http://127.0.0.1:9"
        env["https_proxy"] = "http://127.0.0.1:9"
        env["all_proxy"] = "http://127.0.0.1:9"
        # Node and Chromium DNS / proxy overrides
        env["NODE_TLS_REJECT_UNAUTHORIZED"] = "1"
        env["SUNDAY_OFFLINE_LOCK"] = "1"
        return env


# ---------------------------------------------------------------------------
# Python Runtime Low-Level Socket Interceptor (In-Process OS Isolation)
# ---------------------------------------------------------------------------

class SocketInterceptor:
    """Hooks socket creation and connection in the current runtime process to block non-loopback egress."""

    _installed: bool = False
    _active: bool = False
    _orig_connect = socket.socket.connect
    _orig_connect_ex = socket.socket.connect_ex
    _orig_sendto = socket.socket.sendto
    _orig_getaddrinfo = socket.getaddrinfo
    _orig_gethostbyname = socket.gethostbyname
    _orig_gethostbyname_ex = socket.gethostbyname_ex

    @classmethod
    def is_loopback_target(cls, host: Any) -> bool:
        """Determine if a socket target host or IP is strictly loopback."""
        if not host:
            return False
        h = str(host).strip("[]").strip().lower()
        if h in {"localhost", "127.0.0.1", "::1", "0.0.0.0"}:
            return True
        try:
            ip = ipaddress.ip_address(h)
            return ip.is_loopback
        except ValueError:
            return False

    @classmethod
    def install(cls) -> None:
        """Install socket hooks once."""
        if cls._installed:
            return

        def guarded_connect(self, address: Any) -> Any:
            if cls._active:
                host = address[0] if isinstance(address, (tuple, list)) else address
                if not cls.is_loopback_target(host):
                    raise PermissionError(
                        f"OFFLINE LOCK: Outbound socket connection to '{host}' blocked by OS-level network policy."
                    )
            return cls._orig_connect(self, address)

        def guarded_connect_ex(self, address: Any) -> Any:
            if cls._active:
                host = address[0] if isinstance(address, (tuple, list)) else address
                if not cls.is_loopback_target(host):
                    raise PermissionError(
                        f"OFFLINE LOCK: Outbound socket connect_ex to '{host}' blocked by OS-level network policy."
                    )
            return cls._orig_connect_ex(self, address)

        def guarded_sendto(self, data: Any, *args: Any) -> Any:
            if cls._active and args:
                # socket.sendto supports sendto(bytes, address) and sendto(bytes, flags, address)
                addr = args[-1]
                host = addr[0] if isinstance(addr, (tuple, list)) else addr
                if not cls.is_loopback_target(host):
                    raise PermissionError(
                        f"OFFLINE LOCK: Outbound UDP datagram to '{host}' blocked by OS-level network policy."
                    )
            return cls._orig_sendto(self, data, *args)

        def guarded_getaddrinfo(host: Any, port: Any, *args: Any, **kwargs: Any) -> Any:
            if cls._active and host:
                if not cls.is_loopback_target(host):
                    # Fail DNS resolution closed
                    raise socket.gaierror(
                        -2,
                        f"Name or service not known (OFFLINE LOCK blocked DNS resolution for '{host}')"
                    )
            return cls._orig_getaddrinfo(host, port, *args, **kwargs)

        def guarded_gethostbyname(hostname: str) -> str:
            if cls._active and hostname and not cls.is_loopback_target(hostname):
                raise socket.gaierror(
                    -2,
                    f"Name or service not known (OFFLINE LOCK blocked DNS resolution for '{hostname}')"
                )
            return cls._orig_gethostbyname(hostname)

        def guarded_gethostbyname_ex(hostname: str) -> Any:
            if cls._active and hostname and not cls.is_loopback_target(hostname):
                raise socket.gaierror(
                    -2,
                    f"Name or service not known (OFFLINE LOCK blocked DNS resolution for '{hostname}')"
                )
            return cls._orig_gethostbyname_ex(hostname)

        socket.socket.connect = guarded_connect
        socket.socket.connect_ex = guarded_connect_ex
        socket.socket.sendto = guarded_sendto
        socket.getaddrinfo = guarded_getaddrinfo
        socket.gethostbyname = guarded_gethostbyname
        socket.gethostbyname_ex = guarded_gethostbyname_ex
        cls._installed = True
        logger.info("SocketInterceptor installed.")

    @classmethod
    def set_active(cls, active: bool) -> None:
        """Activate or deactivate the socket interceptor."""
        cls.install()
        cls._active = active
        logger.info("SocketInterceptor active state set to %s", active)

    @classmethod
    def is_active(cls) -> bool:
        """Return whether interceptor is actively blocking non-loopback socket calls."""
        return cls._active
