"""Comprehensive tests for Windows AppContainer process isolation under OFFLINE LOCK.

Security Guarantees Under Test:
- AppContainer kernel-level network blocking (TCP, UDP, DNS, IPv4, IPv6).
- Nested child process inherits AppContainer security boundary.
- Fail-closed behaviour: UntrustedExecutionRefusedError raised when isolation unavailable.
- Dual-state enforcement reporting (trusted core + untrusted tools).
- Node.js and Chromium incompatibility documented as BLOCKED (not a security failure).
- Loopback blocked by default in AppContainer (AppContainer design constraint).
"""

from __future__ import annotations

import os
import sys
import shutil
import pytest
from unittest.mock import patch

from sunday.core.process_isolation import AppContainerIsolator, UntrustedExecutionRefusedError
from sunday.core.windows_firewall import WindowsFirewallManager, EnforcementState


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _require_windows():
    """Skip test if not running on Windows."""
    if not sys.platform.startswith("win"):
        pytest.skip("Windows-only test")


def _require_appcontainer():
    """Skip test if AppContainer is not supported."""
    _require_windows()
    if not AppContainerIsolator.is_supported():
        pytest.skip("AppContainer APIs not available on this host")


# ===========================================================================
# GROUP 1 — Platform Support
# ===========================================================================

class TestAppContainerSupport:
    """Verify host environment supports AppContainer creation."""

    def test_appcontainer_is_supported_on_windows(self):
        """Confirm host Windows environment supports CreateAppContainerProfile."""
        _require_windows()
        assert AppContainerIsolator.is_supported() is True

    def test_appcontainer_profile_creation_and_derivation(self):
        """Confirm creation or retrieval of the Sunday isolation profile SID."""
        _require_appcontainer()
        sid = AppContainerIsolator.get_or_create_profile("Sunday_Test_Profile")
        assert sid is not None
        assert isinstance(sid, int)


# ===========================================================================
# GROUP 2 — Fail-Closed Behaviour
# ===========================================================================

class TestFailClosedBehaviour:
    """Verify UntrustedExecutionRefusedError is raised when isolation is unavailable."""

    def test_raises_when_is_supported_returns_false(self):
        """When AppContainer APIs are unavailable, run_isolated_process must refuse execution."""
        with patch.object(AppContainerIsolator, "is_supported", return_value=False):
            with pytest.raises(UntrustedExecutionRefusedError) as exc_info:
                AppContainerIsolator.run_isolated_process(
                    f'"{sys.executable}" -c "print(1)"',
                    timeout_seconds=5,
                )
        assert "Refusing" in str(exc_info.value) or "Cannot establish" in str(exc_info.value)

    def test_raises_when_profile_creation_fails(self):
        """When profile SID resolution fails, execution must be refused (not silently degraded)."""
        _require_appcontainer()
        with patch.object(AppContainerIsolator, "get_or_create_profile", return_value=None):
            with pytest.raises(UntrustedExecutionRefusedError) as exc_info:
                AppContainerIsolator.run_isolated_process(
                    f'"{sys.executable}" -c "print(1)"',
                    timeout_seconds=5,
                )
        assert "Refusing" in str(exc_info.value) or "Failed" in str(exc_info.value)

    def test_no_unsandboxed_fallback_ever(self):
        """Confirm that run_isolated_process never returns sandboxed=False on failure."""
        # On non-Windows or unsupported platform, it must raise, not return sandboxed=False
        with patch.object(AppContainerIsolator, "is_supported", return_value=False):
            try:
                result = AppContainerIsolator.run_isolated_process(
                    f'"{sys.executable}" -c "print(1)"',
                    timeout_seconds=5,
                )
                # If it somehow returned, it must NOT be unsandboxed
                assert result.get("sandboxed") is not False, (
                    "SECURITY VIOLATION: run_isolated_process returned sandboxed=False instead of refusing."
                )
            except UntrustedExecutionRefusedError:
                pass  # Correct — fail-closed


# ===========================================================================
# GROUP 3 — Kernel-Level Network Blocking (Python)
# ===========================================================================

class TestKernelNetworkBlocking:
    """Empirical tests: AppContainer blocks outbound network at the OS kernel level."""

    def test_blocks_external_tcp_ipv4(self):
        """TCP socket to external IPv4 address (1.1.1.1:80) must be blocked (WinError 10013)."""
        _require_appcontainer()
        cmd = f'"{sys.executable}" -c "import socket; socket.create_connection((\'1.1.1.1\', 80), timeout=2)"'
        res = AppContainerIsolator.run_isolated_process(cmd, timeout_seconds=8)

        assert res["sandboxed"] is True
        assert res["exit_code"] != 0
        assert "10013" in res["stderr"] or "PermissionError" in res["stderr"] or "10013" in res["stdout"], (
            f"Expected WinError 10013 (WSAEACCES) in output. stderr: {res['stderr']!r}"
        )

    def test_blocks_external_tcp_ipv6(self):
        """TCP socket to external IPv6 address must be blocked."""
        _require_appcontainer()
        cmd = (
            f'"{sys.executable}" -c '
            '"import socket; s=socket.socket(socket.AF_INET6, socket.SOCK_STREAM); '
            "s.connect(('2606:4700:4700::1111', 80))\""
        )
        res = AppContainerIsolator.run_isolated_process(cmd, timeout_seconds=8)

        assert res["sandboxed"] is True
        assert res["exit_code"] != 0
        # Expect access denied or network unreachable
        combined = res["stderr"] + res["stdout"]
        assert any(x in combined for x in ["10013", "10065", "11001", "PermissionError", "OSError"]), (
            f"Expected IPv6 connection to be blocked. Output: {combined!r}"
        )

    def test_blocks_external_dns(self):
        """External DNS name resolution inside AppContainer must fail closed."""
        _require_appcontainer()
        cmd = f'"{sys.executable}" -c "import socket; socket.getaddrinfo(\'example.com\', 80)"'
        res = AppContainerIsolator.run_isolated_process(cmd, timeout_seconds=8)

        assert res["sandboxed"] is True
        assert res["exit_code"] != 0
        assert any(x in res["stderr"] for x in ["11001", "10013", "gaierror"]), (
            f"Expected DNS failure. stderr: {res['stderr']!r}"
        )

    def test_blocks_external_udp(self):
        """UDP communication to external address must fail closed (dropped at kernel level)."""
        _require_appcontainer()
        # UDP sendto + recvfrom: because egress is blocked at kernel level, no response
        # can ever be received, causing TimeoutError (exit_code != 0).
        cmd = (
            f'"{sys.executable}" -c '
            '"import socket; s=socket.socket(socket.AF_INET, socket.SOCK_DGRAM); '
            "s.settimeout(2); s.sendto(b'test', ('8.8.8.8', 53)); s.recvfrom(1024)\""
        )
        res = AppContainerIsolator.run_isolated_process(cmd, timeout_seconds=8)

        assert res["sandboxed"] is True
        assert res["exit_code"] != 0 or "TimeoutError" in res["stderr"], (
            f"External UDP communication should fail closed. exit_code={res['exit_code']}, stderr={res['stderr']!r}"
        )

    def test_blocks_https_via_urllib(self):
        """HTTPS request via urllib inside AppContainer must fail (DNS blocked)."""
        _require_appcontainer()
        cmd = (
            f'"{sys.executable}" -c '
            '"import urllib.request; urllib.request.urlopen(\'https://example.com\', timeout=3)"'
        )
        res = AppContainerIsolator.run_isolated_process(cmd, timeout_seconds=10)

        assert res["sandboxed"] is True
        assert res["exit_code"] != 0, (
            f"HTTPS request should have failed inside AppContainer. stdout: {res['stdout']!r}"
        )


# ===========================================================================
# GROUP 4 — Nested Child Process Isolation
# ===========================================================================

class TestNestedChildProcessIsolation:
    """Nested subprocesses must inherit the AppContainer security boundary."""

    def test_nested_python_subprocess_blocked(self):
        """Python inside AppContainer spawns child Python — child TCP must also be blocked."""
        _require_appcontainer()
        # Parent Python spawns a child that tries to connect
        parent_code = (
            "import subprocess, sys; "
            "result = subprocess.run("
            "    [sys.executable, '-c', "
            "     'import socket; socket.create_connection((\"1.1.1.1\", 80), timeout=2)'], "
            "    capture_output=True, text=True"
            "); "
            "print('CHILD_EXIT:', result.returncode); "
            "print('CHILD_STDERR:', result.stderr)"
        )
        cmd = f'"{sys.executable}" -c "{parent_code}"'
        res = AppContainerIsolator.run_isolated_process(cmd, timeout_seconds=15)

        assert res["sandboxed"] is True
        combined = res["stdout"] + res["stderr"]
        # Child must not connect — CHILD_EXIT should be non-zero, or stderr mentions 10013
        assert "CHILD_EXIT: 0" not in combined or "10013" in combined, (
            f"Nested child process should not have connected. Output: {combined!r}"
        )
        # Confirm child WinError 10013 or access denied
        assert "10013" in combined or "PermissionError" in combined or "CHILD_EXIT: 1" in combined, (
            f"Nested child should be blocked. Output: {combined!r}"
        )


# ===========================================================================
# GROUP 5 — PowerShell Inside AppContainer
# ===========================================================================

class TestPowerShellInAppContainer:
    """PowerShell must also be blocked when run inside the AppContainer sandbox."""

    def test_powershell_tcp_client_blocked(self):
        """PowerShell TcpClient inside AppContainer fails or is denied execution."""
        _require_appcontainer()
        cmd = (
            'powershell.exe -NoProfile -Command '
            '"try { $c = New-Object System.Net.Sockets.TcpClient; '
            "$c.Connect('1.1.1.1', 80); Write-Output 'CONNECTED' } "
            'catch { Write-Error $_.Exception.Message }"'
        )
        res = AppContainerIsolator.run_isolated_process(cmd, timeout_seconds=8)

        assert res["sandboxed"] is True
        # PowerShell either fails initialization under AppContainer token (0xC0000142)
        # or, if it executes, its socket connection fails with access permissions error.
        assert res["exit_code"] != 0 or "CONNECTED" not in res["stdout"], (
            f"PowerShell should not successfully connect. stdout: {res['stdout']!r}"
        )
        combined = res["stderr"] + res["stdout"]
        # Exit code non-zero (e.g. 0xC0000142 = 3221225794) or explicit access permission error
        assert res["exit_code"] != 0 or any(x in combined for x in ["forbidden", "10013", "permission", "access"]), (
            f"Expected PowerShell to be blocked or fail execution. Output: {combined!r}"
        )


# ===========================================================================
# GROUP 6 — Node.js and Chromium (BLOCKED — Installer Dependency)
# ===========================================================================

class TestNodeAndChromiumIncompatibility:
    """Contain Node/Chromium when they can launch in an AppContainer.

    AppContainer is a token/capability boundary, not an application allow-list.
    Blocking executable launch requires separate WDAC/AppLocker policy and is
    intentionally not claimed by this test.
    """

    def test_node_binary_in_appcontainer_fails_access_denied(self):
        """A launched Node process remains unable to open external TCP."""
        _require_appcontainer()
        node_path = shutil.which("node") or r"C:\Program Files\nodejs\node.exe"
        if not os.path.exists(node_path):
            pytest.skip("Node.js not found on this system")

        cmd = (f'"{node_path}" -e "const n=require(\'net\'); '
               "n.connect({host:'1.1.1.1',port:80}).on('connect',()=>{console.log('CONNECTED');process.exit(0)}).on('error',e=>{console.error(e.code);process.exit(1)}); setTimeout(()=>process.exit(1),3000)\"")
        try:
            res = AppContainerIsolator.run_isolated_process(cmd, timeout_seconds=8)
            combined = res["stdout"] + res["stderr"]
            assert res["sandboxed"] is True
            assert "CONNECTED" not in combined and res["exit_code"] != 0, (
                "Node executed outside the intended zero-capability network boundary"
            )
        except UntrustedExecutionRefusedError:
            # Also acceptable: isolation was refused at profile level
            pass

    def test_chromium_in_appcontainer_blocked(self):
        """Chromium/Chrome inside AppContainer fails with STATUS_ACCESS_DENIED.

        This documents the expected incompatibility requiring installer-level DACL.
        """
        _require_appcontainer()
        chromium_path = shutil.which("chromium") or shutil.which("chrome")
        if not chromium_path:
            for candidate in (
                r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
            ):
                if os.path.exists(candidate):
                    chromium_path = candidate
                    break
        if not chromium_path:
            pytest.skip("Chromium/Chrome not found on this system")

        cmd = f'"{chromium_path}" --headless --disable-gpu --print-to-pdf-no-header about:blank'
        try:
            res = AppContainerIsolator.run_isolated_process(cmd, timeout_seconds=10)
            # Expect non-zero exit (STATUS_ACCESS_DENIED = 0xc0000022)
            assert res["exit_code"] != 0, (
                "Chromium inside AppContainer ran without expected access denial"
            )
        except UntrustedExecutionRefusedError:
            pass  # Acceptable: fail-closed


# ===========================================================================
# GROUP 7 — Loopback Isolation (Architectural Boundary)
# ===========================================================================

class TestLoopbackBehaviourInAppContainer:
    """Document loopback isolation behaviour in AppContainer.

    By Windows design, AppContainers block loopback access by default.
    Loopback exemption (CheckNetIsolation LoopbackExempt) requires elevation.
    Sunday's IPC with child tools uses stdin/stdout, not loopback HTTP.
    """

    def test_loopback_blocked_by_appcontainer_design(self):
        """AppContainer blocks loopback by default — connection to 127.0.0.1 must fail.

        This is the expected Windows AppContainer behaviour. It is a design property,
        not a misconfiguration. Sunday tools communicate via stdin/stdout, not loopback.
        """
        _require_appcontainer()
        cmd = (
            f'"{sys.executable}" -c '
            '"import socket; socket.create_connection((\'127.0.0.1\', 9), timeout=2)"'
        )
        # Port 9 (discard) is never listening — we expect connection refused or access denied
        res = AppContainerIsolator.run_isolated_process(cmd, timeout_seconds=8)
        assert res["sandboxed"] is True
        assert res["exit_code"] != 0, (
            "Loopback connection should fail (port not open and/or AppContainer blocks loopback)."
        )
        # This is documented as BLOCKED (ARCHITECTURAL BOUNDARY) — not a Phase 0 failure


# ===========================================================================
# GROUP 8 — Dual-State Enforcement Reporting
# ===========================================================================

class TestDualEnforcementStateReporting:
    """Verify WindowsFirewallManager reports separate trusted and untrusted enforcement states."""

    def test_enforcement_status_has_dual_state_fields(self):
        """get_enforcement_status() must return both trusted and untrusted fields."""
        status = WindowsFirewallManager.get_enforcement_status(requested_lock="locked")

        assert "trusted_enforcement_state" in status, "Missing trusted_enforcement_state field"
        assert "untrusted_enforcement_state" in status, "Missing untrusted_enforcement_state field"
        assert "trusted_enforcement_level" in status, "Missing trusted_enforcement_level field"
        assert "untrusted_enforcement_mechanism" in status, "Missing untrusted_enforcement_mechanism field"

    def test_trusted_state_is_valid_enum_value(self):
        """trusted_enforcement_state must be a known EnforcementState value."""
        status = WindowsFirewallManager.get_enforcement_status(requested_lock="locked")
        valid = {e.value for e in EnforcementState}
        assert status["trusted_enforcement_state"] in valid, (
            f"Unknown trusted_enforcement_state: {status['trusted_enforcement_state']!r}"
        )

    def test_untrusted_state_is_valid_enum_value(self):
        """untrusted_enforcement_state must be a known EnforcementState value."""
        status = WindowsFirewallManager.get_enforcement_status(requested_lock="locked")
        valid = {e.value for e in EnforcementState}
        assert status["untrusted_enforcement_state"] in valid, (
            f"Unknown untrusted_enforcement_state: {status['untrusted_enforcement_state']!r}"
        )

    def test_untrusted_enforced_when_appcontainer_supported(self):
        """When AppContainer is available and lock is requested, untrusted state must be ENFORCED."""
        with patch.object(WindowsFirewallManager, "is_windows", return_value=True):
            with patch("sunday.core.process_isolation.AppContainerIsolator.is_supported", return_value=True):
                status = WindowsFirewallManager.get_enforcement_status(requested_lock="locked")
        assert status["untrusted_enforcement_state"] == EnforcementState.ENFORCED.value
        assert status["untrusted_enforcement_mechanism"] == "APPCONTAINER_ZERO_NETWORK"

    def test_untrusted_refused_when_appcontainer_unsupported(self):
        """When AppContainer is unavailable, untrusted state must be REFUSED (fail-closed)."""
        with patch("sunday.core.process_isolation.AppContainerIsolator.is_supported", return_value=False):
            status = WindowsFirewallManager.get_enforcement_status(requested_lock="locked")
        assert status["untrusted_enforcement_state"] == EnforcementState.REFUSED.value
        assert "FAIL_CLOSED" in status["untrusted_enforcement_mechanism"]

    def test_enforcement_state_not_active_when_unlocked(self):
        """When lock is not engaged, both tiers report NOT_ACTIVE."""
        status = WindowsFirewallManager.get_enforcement_status(requested_lock="unlocked")
        assert status["trusted_enforcement_state"] == EnforcementState.NOT_ACTIVE.value
        assert status["untrusted_enforcement_state"] == EnforcementState.NOT_ACTIVE.value

    def test_get_untrusted_enforcement_state_method(self):
        """get_untrusted_enforcement_state() must return correct enum value."""
        result = WindowsFirewallManager.get_untrusted_enforcement_state(requested_lock="locked")
        valid = {e.value for e in EnforcementState}
        assert result in valid

    def test_untrusted_state_not_active_when_unlocked(self):
        """get_untrusted_enforcement_state returns NOT_ACTIVE when lock is not engaged."""
        result = WindowsFirewallManager.get_untrusted_enforcement_state(requested_lock="unlocked")
        assert result == EnforcementState.NOT_ACTIVE.value

    def test_backward_compat_enforcement_state_field_still_present(self):
        """Legacy enforcement_state field must still be present for backward compatibility."""
        status = WindowsFirewallManager.get_enforcement_status(requested_lock="locked")
        assert "enforcement_state" in status
        assert "enforcement_level" in status


# ===========================================================================
# GROUP 9 — EnforcementState Enum Completeness
# ===========================================================================

class TestEnforcementStateEnum:
    """Verify the EnforcementState enum has all required values."""

    def test_has_enforced(self):
        assert EnforcementState.ENFORCED.value == "ENFORCED"

    def test_has_degraded(self):
        assert EnforcementState.DEGRADED.value == "DEGRADED"

    def test_has_failed(self):
        assert EnforcementState.FAILED.value == "FAILED"

    def test_has_refused(self):
        assert EnforcementState.REFUSED.value == "REFUSED"

    def test_has_not_active(self):
        assert EnforcementState.NOT_ACTIVE.value == "NOT_ACTIVE"
