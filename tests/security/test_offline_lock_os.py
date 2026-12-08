"""OS-Level OFFLINE LOCK enforcement tests.

Covers:
- SocketInterceptor: TCP, UDP, DNS blocking and loopback allowance
- WindowsFirewallManager: enforcement states without elevation
- NetworkPolicy: IPv6 loopback fix
- Subprocess isolation via proxy env vars
- API endpoint shape for enforcement_state

Tests are designed to be runnable without Administrator elevation.
Real socket-level integration tests are gated by marks.
"""

from __future__ import annotations

import ipaddress
import os
import socket
import subprocess
import sys
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

# ---------------------------------------------------------------------------
# Imports under test
# ---------------------------------------------------------------------------

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "backend"))

from sunday.core.windows_firewall import (
    EnforcementState,
    SocketInterceptor,
    WindowsFirewallManager,
)
from sunday.core.network_policy import CentralizedNetworkPolicy, NetworkEgressBlockedError


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def reset_socket_interceptor():
    """Guarantee SocketInterceptor and security state file are reset between tests."""
    from sunday.core.network_policy import network_policy
    from sunday.intelligence.modes import OfflineLock

    # Save original socket methods before each test
    orig_connect = socket.socket.connect
    orig_sendto = socket.socket.sendto
    orig_getaddrinfo = socket.getaddrinfo

    # Deactivate before test runs
    SocketInterceptor._active = False
    yield

    # Restore regardless of test outcome
    SocketInterceptor._active = False
    SocketInterceptor._installed = False
    socket.socket.connect = orig_connect
    socket.socket.sendto = orig_sendto
    socket.getaddrinfo = orig_getaddrinfo
    # Reset security state back to unlocked so subsequent tests are not poisoned
    try:
        network_policy.state_store.save(OfflineLock.UNLOCKED, reason="Test teardown reset")
    except Exception:
        pass


# ===========================================================================
# 1. SocketInterceptor Unit Tests
# ===========================================================================


class TestSocketInterceptorIsLoopbackTarget:
    """is_loopback_target() must correctly classify all address forms."""

    @pytest.mark.parametrize("host,expected", [
        ("127.0.0.1", True),
        ("127.1.2.3", True),       # any 127.x.x.x is loopback
        ("localhost", True),
        ("::1", True),             # bare IPv6 loopback
        ("[::1]", True),           # bracketed IPv6 loopback
        ("0.0.0.0", True),         # wildcard treated as loopback-safe
        ("1.1.1.1", False),
        ("8.8.8.8", False),
        ("192.168.1.1", False),    # private but not loopback
        ("10.0.0.1", False),       # private but not loopback
        ("2001:db8::1", False),    # public IPv6
        ("example.com", False),
        ("", False),
        (None, False),
    ])
    def test_is_loopback_target(self, host, expected):
        assert SocketInterceptor.is_loopback_target(host) is expected

    def test_ipv6_bare_was_broken_before(self):
        """Regression: ::1 was returning False due to split(':')[0] = '' not in LOOPBACK_HOSTS."""
        assert SocketInterceptor.is_loopback_target("::1") is True

    def test_ipv6_bracketed(self):
        assert SocketInterceptor.is_loopback_target("[::1]") is True

    def test_ipv4_loopback_full_range(self):
        """127.0.0.0/8 is the full loopback range."""
        for suffix in [0, 1, 100, 255]:
            assert SocketInterceptor.is_loopback_target(f"127.0.0.{suffix}") is True


class TestSocketInterceptorInstall:
    """Installation and idempotency guarantees."""

    def test_install_idempotent(self):
        """Calling install() twice must not double-wrap socket methods."""
        orig_connect = socket.socket.connect
        SocketInterceptor.install()
        after_first = socket.socket.connect
        SocketInterceptor.install()
        after_second = socket.socket.connect
        assert after_first is after_second, "Second install() should not re-wrap the method"

    def test_install_sets_flag(self):
        SocketInterceptor.install()
        assert SocketInterceptor._installed is True

    def test_install_inactive_by_default(self):
        SocketInterceptor.install()
        assert SocketInterceptor._active is False

    def test_set_active_installs_implicitly(self):
        """set_active() must call install() if not yet installed."""
        assert not SocketInterceptor._installed
        SocketInterceptor.set_active(True)
        assert SocketInterceptor._installed
        assert SocketInterceptor._active is True
        SocketInterceptor.set_active(False)
        assert SocketInterceptor._active is False


class TestSocketInterceptorBlocking:
    """Socket-level blocking behaviour with interceptor active vs. inactive."""

    def test_blocked_external_tcp_connect(self):
        """With interceptor active, connecting to external host raises PermissionError."""
        SocketInterceptor.install()
        SocketInterceptor.set_active(True)
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        with pytest.raises(PermissionError, match="OFFLINE LOCK"):
            s.connect(("1.1.1.1", 80))
        s.close()

    def test_loopback_tcp_raises_connection_refused_not_permission(self):
        """Connecting to loopback should NOT raise PermissionError (even if port closed)."""
        SocketInterceptor.install()
        SocketInterceptor.set_active(True)
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        with pytest.raises((ConnectionRefusedError, OSError)) as exc_info:
            # Port 1 is almost certainly closed; connection refused, not permission denied
            s.connect(("127.0.0.1", 1))
        assert not isinstance(exc_info.value, PermissionError), (
            "Loopback should never raise PermissionError from the interceptor"
        )
        s.close()

    def test_blocked_udp_sendto_external(self):
        """With interceptor active, sendto() to external IP raises PermissionError."""
        SocketInterceptor.install()
        SocketInterceptor.set_active(True)
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        with pytest.raises(PermissionError, match="OFFLINE LOCK"):
            s.sendto(b"test", ("8.8.8.8", 53))
        s.close()

    def test_loopback_udp_sendto_not_blocked(self):
        """sendto() to loopback must pass through the interceptor without PermissionError."""
        SocketInterceptor.install()
        SocketInterceptor.set_active(True)
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        # Sending to closed loopback port: may raise OSError/BlockingIOError, NOT PermissionError
        try:
            s.sendto(b"test", ("127.0.0.1", 1))
        except PermissionError:
            pytest.fail("PermissionError raised for loopback sendto — interceptor over-blocking")
        except OSError:
            pass  # Expected: port closed, but interceptor allowed it through
        finally:
            s.close()

    def test_blocked_dns_resolution_external(self):
        """With interceptor active, getaddrinfo() for external hostname raises socket.gaierror."""
        SocketInterceptor.install()
        SocketInterceptor.set_active(True)
        with pytest.raises(socket.gaierror, match="OFFLINE LOCK"):
            socket.getaddrinfo("example.com", 80)

    def test_allowed_dns_localhost(self):
        """getaddrinfo('localhost', ...) must succeed through the interceptor."""
        SocketInterceptor.install()
        SocketInterceptor.set_active(True)
        result = socket.getaddrinfo("localhost", 80)
        assert len(result) > 0

    def test_allowed_dns_loopback_ip(self):
        """getaddrinfo('127.0.0.1', ...) must succeed through the interceptor."""
        SocketInterceptor.install()
        SocketInterceptor.set_active(True)
        result = socket.getaddrinfo("127.0.0.1", 80)
        assert len(result) > 0

    def test_allowed_dns_ipv6_loopback(self):
        """getaddrinfo('::1', ...) must succeed through the interceptor."""
        SocketInterceptor.install()
        SocketInterceptor.set_active(True)
        result = socket.getaddrinfo("::1", 80)
        assert len(result) > 0

    def test_deactivate_restores_access(self):
        """After set_active(False), external socket.connect should not be blocked by interceptor."""
        SocketInterceptor.install()
        SocketInterceptor.set_active(True)
        # Confirm blocking is active
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        with pytest.raises(PermissionError):
            s.connect(("1.1.1.1", 80))
        s.close()

        # Deactivate
        SocketInterceptor.set_active(False)
        # Now the interceptor won't block; actual network error expected (not PermissionError)
        s2 = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s2.settimeout(0.5)
        try:
            s2.connect(("1.1.1.1", 80))
            s2.close()
        except PermissionError:
            pytest.fail("After deactivating interceptor, PermissionError still raised — interceptor not deactivated")
        except (socket.timeout, ConnectionRefusedError, OSError):
            pass  # Actual network failure, not interceptor block
        finally:
            try:
                s2.close()
            except Exception:
                pass

    def test_is_active_reflects_state(self):
        SocketInterceptor.install()
        assert not SocketInterceptor.is_active()
        SocketInterceptor.set_active(True)
        assert SocketInterceptor.is_active()
        SocketInterceptor.set_active(False)
        assert not SocketInterceptor.is_active()


# ===========================================================================
# 2. Subprocess Isolation Tests
# ===========================================================================


class TestSubprocessIsolation:
    """get_isolated_subprocess_env() must inject proxy blackhole for child process isolation."""

    def test_isolated_env_has_all_proxy_vars(self):
        """All required proxy environment variables must be set to blackhole."""
        env = WindowsFirewallManager.get_isolated_subprocess_env({})
        required = ["HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"]
        for var in required:
            assert var in env, f"Missing isolation env var: {var}"
            assert "127.0.0.1:9" in env[var], f"{var} not pointing to blackhole: {env[var]}"

    def test_isolated_env_sets_offline_lock_flag(self):
        env = WindowsFirewallManager.get_isolated_subprocess_env({})
        assert env.get("SUNDAY_OFFLINE_LOCK") == "1"

    def test_isolated_env_inherits_base(self):
        """Existing env vars from base_env should be preserved."""
        env = WindowsFirewallManager.get_isolated_subprocess_env({"MY_VAR": "hello"})
        assert env["MY_VAR"] == "hello"

    def test_isolated_env_does_not_modify_os_environ(self):
        """get_isolated_subprocess_env() must not mutate the actual os.environ."""
        original = os.environ.get("HTTP_PROXY")
        WindowsFirewallManager.get_isolated_subprocess_env()
        assert os.environ.get("HTTP_PROXY") == original

    def test_child_process_http_blocked_via_proxy_env(self):
        """A subprocess with the blackhole proxy env should fail to reach external HTTP.

        Uses port 9 (Discard service) as the proxy — connections go nowhere.
        The child process Python script attempts urllib; it should raise a connection error.
        """
        isolated = WindowsFirewallManager.get_isolated_subprocess_env({})
        # Use a small inline Python script to test proxy-blocked HTTP
        script = (
            "import urllib.request; "
            "try: urllib.request.urlopen('http://example.com', timeout=2); print('REACHED')\n"
            "except Exception as e: print('BLOCKED:', type(e).__name__)"
        )
        result = subprocess.run(
            [sys.executable, "-c", script],
            capture_output=True,
            text=True,
            env=isolated,
            timeout=10,
        )
        output = result.stdout.strip()
        assert "REACHED" not in output, (
            f"Child process reached external HTTP despite proxy blackhole: {output}"
        )
        assert "BLOCKED" in output or result.returncode != 0, (
            f"Expected blocking, got: {output!r}"
        )


# ===========================================================================
# 3. WindowsFirewallManager: enforcement state without elevation
# ===========================================================================


class TestWindowsFirewallEnforcementState:
    """Enforcement state reporting — must accurately reflect non-elevated reality."""

    def test_enforcement_status_has_required_keys(self):
        status = WindowsFirewallManager.get_enforcement_status()
        required_keys = [
            "platform", "is_windows", "is_elevated", "rule_active",
            "enforcement_state", "enforcement_level", "description",
            "target_programs", "target_program", "enable_command", "disable_command",
        ]
        for key in required_keys:
            assert key in status, f"Missing key in enforcement status: {key}"

    def test_enforcement_state_degraded_when_non_elevated(self):
        """Non-elevated session must return DEGRADED (never ENFORCED or FAILED)."""
        status = WindowsFirewallManager.get_enforcement_status(requested_lock="locked")
        if not status["is_elevated"]:
            assert status["enforcement_state"] == EnforcementState.DEGRADED.value, (
                f"Expected DEGRADED for non-elevated session, got: {status['enforcement_state']}"
            )

    def test_enforcement_state_unlocked_when_not_locked(self):
        status = WindowsFirewallManager.get_enforcement_status(requested_lock="unlocked")
        assert status["enforcement_state"] == "UNLOCKED"

    def test_enforcement_level_values(self):
        """enforcement_level must be one of the recognised values (backward compat)."""
        status = WindowsFirewallManager.get_enforcement_status()
        assert status["enforcement_level"] in {
            "ENFORCED_OS_LEVEL",
            "DEGRADED_APP_LEVEL",
        }

    def test_rule_active_false_without_elevation(self):
        """When no firewall rule is installed in a non-elevated session, rule_active is False."""
        with patch.object(WindowsFirewallManager, "verify_rule_active", return_value=False):
            status = WindowsFirewallManager.get_enforcement_status()
        if not status["is_elevated"]:
            assert status["rule_active"] is False

    def test_apply_firewall_block_requires_elevation(self):
        """apply_firewall_block() must refuse gracefully in non-elevated session."""
        with patch.object(WindowsFirewallManager, "is_windows", return_value=True):
            with patch.object(WindowsFirewallManager, "is_elevated", return_value=False):
                result = WindowsFirewallManager.apply_firewall_block()
                assert result["success"] is False
                reason = result.get("reason", "")
                assert "Administrator" in reason or "elevation" in reason.lower() or "dedicated" in reason

    def test_verify_rule_active_false_no_rule_installed(self):
        """With no rule installed, verify_rule_active() returns False."""
        mock_proc = MagicMock(returncode=1, stdout="", stderr="")
        with patch("subprocess.run", return_value=mock_proc):
            assert WindowsFirewallManager.verify_rule_active() is False

    def test_rule_name_attribute_present(self):
        """RULE_NAME class attribute must exist (backward compat for existing tests)."""
        assert hasattr(WindowsFirewallManager, "RULE_NAME")
        assert WindowsFirewallManager.RULE_NAME == WindowsFirewallManager.PRIMARY_RULE_NAME

    def test_failed_state_mocked_elevated_no_rule(self):
        """When elevated AND rule is missing, state must be FAILED (not DEGRADED)."""
        with patch.object(WindowsFirewallManager, "is_elevated", return_value=True):
            with patch.object(WindowsFirewallManager, "get_target_program_path", return_value=r"C:\\Sunday\\SundayPcWorker.exe"):
                with patch.object(WindowsFirewallManager, "verify_rule_active", return_value=False):
                    status = WindowsFirewallManager.get_enforcement_status(requested_lock="locked")
                    assert status["enforcement_state"] == EnforcementState.FAILED.value

    def test_enforced_state_mocked_elevated_with_rule(self):
        """When elevated AND rule is active, state must be ENFORCED."""
        with patch.object(WindowsFirewallManager, "is_windows", return_value=True):
            with patch.object(WindowsFirewallManager, "is_elevated", return_value=True):
                with patch.object(WindowsFirewallManager, "get_target_program_path", return_value=r"C:\\Sunday\\SundayPcWorker.exe"):
                    with patch.object(WindowsFirewallManager, "verify_rule_active", return_value=True):
                        status = WindowsFirewallManager.get_enforcement_status(requested_lock="locked")
                        assert status["enforcement_state"] == EnforcementState.ENFORCED.value


# ===========================================================================
# 4. NetworkPolicy IPv6 loopback regression
# ===========================================================================


class TestNetworkPolicyLoopbackIPv6:
    """Verify the is_loopback() fix for IPv6 addresses (was silently returning False)."""

    @pytest.fixture
    def policy(self):
        return CentralizedNetworkPolicy()

    @pytest.mark.parametrize("host,should_be_loopback", [
        ("::1", True),
        ("[::1]", True),
        ("http://[::1]:8000", True),
        ("http://[::1]:8000/api", True),
        ("127.0.0.1", True),
        ("127.100.200.3", True),
        ("localhost", True),
        ("1.1.1.1", False),
        ("192.168.1.1", False),
        ("10.0.0.1", False),
        ("2001:4860:4860::8888", False),  # Google DNS IPv6
    ])
    def test_is_loopback_targets(self, policy, host, should_be_loopback):
        result = policy.is_loopback(host)
        assert result is should_be_loopback, (
            f"is_loopback({host!r}) returned {result}, expected {should_be_loopback}"
        )

    def test_bare_ipv6_loopback_was_broken_before(self, policy):
        """Regression: ::1 was returning False because split(':')[0] = '' not in LOOPBACK_HOSTS."""
        assert policy.is_loopback("::1") is True

    def test_validate_loopback_allowed_offline(self, policy):
        """Loopback calls are allowed even under OFFLINE LOCK."""
        from sunday.intelligence.modes import OfflineLock
        with patch.object(policy.state_store, "load") as mock_load:
            mock_load.return_value = MagicMock(offline_lock=OfflineLock.LOCKED, reason="Test lock")
            # Loopback must not raise
            try:
                policy.validate_outbound_call("http://127.0.0.1:8000/api")
            except NetworkEgressBlockedError:
                pytest.fail("validate_outbound_call raised NetworkEgressBlockedError for loopback")

    def test_validate_external_blocked_offline(self, policy):
        """External calls are blocked under OFFLINE LOCK."""
        from sunday.intelligence.modes import OfflineLock
        with patch.object(policy.state_store, "load") as mock_load:
            mock_load.return_value = MagicMock(offline_lock=OfflineLock.LOCKED, reason="Test lock")
            with pytest.raises(NetworkEgressBlockedError):
                policy.validate_outbound_call("https://api.openai.com/v1/chat")


# ===========================================================================
# 5. API endpoint shape (using FastAPI TestClient)
# ===========================================================================


class TestOfflineLockAPIEndpoints:
    """Verify /security/offline-lock responses include enforcement_state."""

    @pytest.fixture
    def client(self):
        from fastapi.testclient import TestClient
        from sunday.api.app import app as fastapi_app
        import sunday.core.security as sec
        token = sec.token_store.generate_token()
        return TestClient(fastapi_app, headers={"Authorization": f"Bearer {token}"})

    def test_get_offline_lock_has_enforcement_state(self, client):
        resp = client.get("/security/offline-lock")
        assert resp.status_code == 200
        data = resp.json()
        assert "enforcement_state" in data, f"Response missing enforcement_state: {data}"

    def test_post_offline_lock_has_enforcement_state(self, client):
        resp = client.post("/security/offline-lock", json={"offline_lock": "unlocked"})
        assert resp.status_code == 200
        data = resp.json()
        assert "enforcement_state" in data, f"Response missing enforcement_state: {data}"

    def test_post_lock_degraded_not_enforced_non_elevated(self, client):
        """In a non-elevated test environment, locking must return DEGRADED."""
        resp = client.post("/security/offline-lock", json={"offline_lock": "locked"})
        assert resp.status_code == 200
        data = resp.json()
        if not WindowsFirewallManager.is_elevated():
            assert data["enforcement_state"] in {
                EnforcementState.DEGRADED.value, "DEGRADED"
            }, f"Expected DEGRADED in non-elevated env, got: {data['enforcement_state']}"

    def test_enforcement_level_in_response(self, client):
        """enforcement_level must remain present for backward compatibility."""
        resp = client.get("/security/offline-lock")
        assert resp.status_code == 200
        assert "enforcement_level" in resp.json()

    def test_firewall_in_response(self, client):
        """firewall key must be present (existing tests depend on it)."""
        resp = client.get("/security/offline-lock")
        assert resp.status_code == 200
        assert "firewall" in resp.json()


# ===========================================================================
# 6. EnforcementState enum
# ===========================================================================


class TestEnforcementStateEnum:
    def test_enum_values(self):
        assert EnforcementState.ENFORCED == "ENFORCED"
        assert EnforcementState.DEGRADED == "DEGRADED"
        assert EnforcementState.FAILED == "FAILED"

    def test_enum_is_str(self):
        """EnforcementState members are str subclass for direct JSON serialization."""
        assert isinstance(EnforcementState.ENFORCED, str)
        assert isinstance(EnforcementState.DEGRADED, str)
        assert isinstance(EnforcementState.FAILED, str)


class TestFirewallRuleVerification:
    """Strict firewall rule verification tests (mocked subprocess, never touches real host rule)."""

    _VALID_NETSH = (
        "\r\nRule Name:                            Sunday_Offline_Lock_Block_Egress\r\n"
        "----------------------------------------------------------------------\r\n"
        "Description:                          Enforces Sunday OFFLINE LOCK\r\n"
        "Enabled:                              Yes\r\n"
        "Direction:                            Out\r\n"
        "Profiles:                             Domain,Private,Public\r\n"
        "Program:                              C:\\Sunday\\sunday-pc-worker.exe\r\n"
        "Action:                               Block\r\n"
        "Ok.\r\n"
    )

    def test_valid_netsh_rule_verified(self):
        proc = MagicMock(returncode=0, stdout=self._VALID_NETSH, stderr="")
        with patch.object(WindowsFirewallManager, "is_windows", return_value=True):
            with patch("sunday.core.windows_firewall.subprocess.run", return_value=proc):
                details = WindowsFirewallManager.verify_rule_details(
                    expected_program=r"C:\Sunday\sunday-pc-worker.exe"
                )
        assert details["active"] is True
        assert details["reason"] == "verified"

    @pytest.mark.parametrize(
        "replacement,expected_prefix",
        [
            ("Enabled:                              Yes\r\n", "Enabled:                              No\r\n"),
            ("Direction:                            Out\r\n", "Direction:                            In\r\n"),
            ("Action:                               Block\r\n", "Action:                               Allow\r\n"),
            ("Profiles:                             Domain,Private,Public\r\n", "Profiles:                             Private\r\n"),
            ("Program:                              C:\\Sunday\\sunday-pc-worker.exe\r\n", "Program:                              Any\r\n"),
            ("Program:                              C:\\Sunday\\sunday-pc-worker.exe\r\n", "Program:                              C:\\Other\\evil.exe\r\n"),
        ],
    )
    def test_rejects_weakened_or_mismatched_rule(self, replacement, expected_prefix):
        tampered = self._VALID_NETSH.replace(replacement, expected_prefix)
        proc = MagicMock(returncode=0, stdout=tampered, stderr="")
        with patch.object(WindowsFirewallManager, "is_windows", return_value=True):
            with patch("sunday.core.windows_firewall.subprocess.run", return_value=proc):
                assert WindowsFirewallManager.verify_rule_active(
                    expected_program=r"C:\Sunday\sunday-pc-worker.exe"
                ) is False

    def test_rejects_duplicate_rules(self):
        duplicated = self._VALID_NETSH + self._VALID_NETSH
        proc = MagicMock(returncode=0, stdout=duplicated, stderr="")
        with patch.object(WindowsFirewallManager, "is_windows", return_value=True):
            with patch("sunday.core.windows_firewall.subprocess.run", return_value=proc):
                details = WindowsFirewallManager.verify_rule_details(
                    expected_program=r"C:\Sunday\sunday-pc-worker.exe"
                )
        assert details["active"] is False
        assert details["reason"] == "duplicate_rules"
        assert details["rule_count"] == 2

    def test_powershell_fallback_verifies_program_and_profile(self):
        netsh_fail = MagicMock(returncode=1, stdout="", stderr="not found")
        ps_ok = MagicMock(
            returncode=0,
            stdout='{"Enabled":"True","Direction":"Outbound","Action":"Block","Profiles":"Any","Program":"C:\\\\Sunday\\\\sunday-pc-worker.exe"}',
            stderr="",
        )
        with patch.object(WindowsFirewallManager, "is_windows", return_value=True):
            with patch("sunday.core.windows_firewall.subprocess.run", side_effect=[netsh_fail, ps_ok]):
                details = WindowsFirewallManager.verify_rule_details(
                    expected_program=r"C:\Sunday\sunday-pc-worker.exe"
                )
        assert details["active"] is True
        assert details["reason"] == "verified"


# ===========================================================================
# 7. Real integration probes (require actual network stack)
# ===========================================================================

# These tests make real socket calls guarded by the interceptor.
# They are separated with a mark so CI environments can skip/run as needed.

INTEGRATION_MARK = pytest.mark.integration


@INTEGRATION_MARK
class TestSocketInterceptorRealNetwork:
    """Real socket-level integration probes. Require an active network stack.

    Run with: pytest -m integration tests/security/test_offline_lock_os.py
    """

    def test_real_external_tcp_blocked_when_active(self):
        """Real TCP connect to 1.1.1.1:80 must raise PermissionError when interceptor active."""
        SocketInterceptor.set_active(True)
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(1.0)
        try:
            with pytest.raises(PermissionError, match="OFFLINE LOCK"):
                s.connect(("1.1.1.1", 80))
        finally:
            s.close()

    def test_real_dns_blocked_when_active(self):
        """Real DNS resolution for 'example.com' must raise socket.gaierror when interceptor active."""
        SocketInterceptor.set_active(True)
        with pytest.raises(socket.gaierror, match="OFFLINE LOCK"):
            socket.getaddrinfo("example.com", 80)

    def test_real_loopback_dns_allowed_when_active(self):
        """'localhost' DNS resolution must succeed when interceptor active."""
        SocketInterceptor.set_active(True)
        result = socket.getaddrinfo("localhost", 80)
        assert len(result) > 0

    def test_real_loopback_connect_not_permission_error(self):
        """Real connect to loopback port must not raise PermissionError from interceptor."""
        SocketInterceptor.set_active(True)
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(0.5)
        try:
            s.connect(("127.0.0.1", 1))  # Port 1 almost certainly closed
        except PermissionError:
            pytest.fail("Interceptor raised PermissionError for loopback connection")
        except (ConnectionRefusedError, socket.timeout, OSError):
            pass  # Expected: rejected by OS, not by interceptor
        finally:
            s.close()

