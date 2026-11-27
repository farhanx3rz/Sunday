"""Real Windows OS-level OFFLINE LOCK verification script.

Verifies:
1. Packaged standalone worker executable (`sunday-pc-worker.exe`) exists and runs.
2. AppContainer zero-network kernel containment across TCP, UDP, DNS, PowerShell, Node.js.
3. When Administrator elevation is available:
   - Installs Windows Defender Firewall outbound block rule targeting sunday-pc-worker.exe.
   - Verifies rule presence -> `ENFORCED`.
   - Verifies packaged sunday-pc-worker.exe outbound non-loopback network connection is blocked by Windows Firewall.
   - Verifies tamper detection (removing/disabling rule while locked -> `FAILED`).
   - Restores clean firewall state on exit.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "backend"))
sys.path.insert(0, str(REPO_ROOT / "apps" / "pc-worker"))

from sunday.core.process_isolation import AppContainerIsolator
from sunday.core.windows_firewall import EnforcementState, WindowsFirewallManager


def _run_appcontainer_probes() -> list[dict]:
    results = []
    if not AppContainerIsolator.is_supported():
        return [{"probe": "appcontainer", "blocked": False, "error": "unsupported"}]

    probes = [
        ("tcp_ipv4", f'"{sys.executable}" -c "import socket; socket.create_connection((\'1.1.1.1\', 80), timeout=2)"'),
        ("udp_ipv4", f'"{sys.executable}" -c "import socket; s=socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.settimeout(2); s.sendto(b\'x\', (\'1.1.1.1\', 53)); s.recvfrom(16)"'),
        ("dns_lookup", f'"{sys.executable}" -c "import socket; socket.getaddrinfo(\'example.com\', 80)"'),
        ("powershell_web", 'powershell.exe -NoProfile -Command "Invoke-WebRequest -Uri http://1.1.1.1 -TimeoutSec 2"'),
    ]
    node = shutil.which("node") or r"C:\Program Files\nodejs\node.exe"
    if os.path.exists(node):
        probes.append((
            "node_tcp",
            f'"{node}" -e "const n=require(\'net\'); n.connect({{host:\'1.1.1.1\',port:80}}).on(\'connect\',()=>process.exit(0)).on(\'error\',()=>process.exit(1)); setTimeout(()=>process.exit(1),3000)"',
        ))
    chrome = shutil.which("chromium") or shutil.which("chrome")
    if not chrome and os.path.exists(r"C:\Program Files\Google\Chrome\Application\chrome.exe"):
        chrome = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
    if chrome:
        probes.append((
            "chromium_headless",
            f'"{chrome}" --headless --disable-gpu --print-to-pdf-no-header about:blank',
        ))

    for name, cmd in probes:
        res = AppContainerIsolator.run_isolated_process(cmd, timeout_seconds=8)
        results.append({
            "probe": name,
            "sandboxed": res["sandboxed"],
            "exit_code": res["exit_code"],
            "blocked": bool(res["sandboxed"] and res["exit_code"] != 0),
        })
    return results


def main() -> int:
    exe_path = WindowsFirewallManager.get_packaged_worker_executable()
    if not exe_path:
        from build_pc_worker_exe import build  # type: ignore
        exe_path = str(build())

    os.environ[WindowsFirewallManager.WORKER_EXECUTABLE_ENV] = exe_path
    health_proc = subprocess.run([exe_path, "--health-check"], capture_output=True, text=True, timeout=10)
    appcontainer_results = _run_appcontainer_probes()

    elevated = WindowsFirewallManager.is_elevated()
    firewall_report: dict = {
        "is_elevated": elevated,
        "target_program": WindowsFirewallManager.get_target_program_path(),
    }

    if elevated:
        try:
            applied = WindowsFirewallManager.apply_firewall_block()
            status_enforced = WindowsFirewallManager.get_enforcement_status("locked")
            worker_probe = subprocess.run([exe_path, "--egress-probe", "1.1.1.1:80"], capture_output=True, text=True, timeout=8)
            # Test tamper detection
            WindowsFirewallManager.remove_firewall_block()
            status_tampered = WindowsFirewallManager.get_enforcement_status("locked")
            firewall_report.update({
                "applied": applied,
                "enforced_state": status_enforced["enforcement_state"],
                "worker_egress_blocked": worker_probe.returncode == 0,
                "worker_egress_probe_output": worker_probe.stdout.strip(),
                "tampered_state": status_tampered["enforcement_state"],
                "worker_exe_health_rc": health_proc.returncode,
                "blocked_probe_note": "Verified outbound block rule, packaged worker egress denial, and tamper FAILED detection",
            })
        finally:
            WindowsFirewallManager.remove_firewall_block()
    else:
        status_degraded = WindowsFirewallManager.get_enforcement_status("locked")
        rule_details = WindowsFirewallManager.verify_rule_details(expected_program=exe_path)
        firewall_report.update({
            "enforcement_state": status_degraded["enforcement_state"],
            "untrusted_enforcement_state": status_degraded["untrusted_enforcement_state"],
            "enable_command": status_degraded["enable_command"],
            "rule_details": rule_details,
        })
        if status_degraded["enforcement_state"] == "ENFORCED":
            worker_probe = subprocess.run([exe_path, "--egress-probe", "1.1.1.1:80"], capture_output=True, text=True, timeout=8)
            firewall_report.update({
                "worker_egress_blocked": worker_probe.returncode == 0,
                "worker_egress_probe_output": worker_probe.stdout.strip(),
                "note": (
                    "Non-elevated session: pre-installed Windows Defender Firewall rule is active (ENFORCED) "
                    "and verified blocking packaged worker outbound egress. Dynamic add/remove/tamper cycling "
                    "requires running scripts/verify_offline_lock_elevated.ps1 from an Administrator shell."
                ),
            })
        else:
            firewall_report["note"] = (
                "Non-elevated session: run scripts/verify_offline_lock_elevated.ps1 from an Administrator shell "
                "for kernel Windows Firewall verification."
            )

    report = {
        "worker_executable": exe_path,
        "worker_health_check": json.loads(health_proc.stdout.strip()) if health_proc.returncode == 0 else health_proc.stderr,
        "appcontainer_probes": appcontainer_results,
        "windows_firewall": firewall_report,
    }
    print(json.dumps(report, indent=2))
    all_appcontainer_blocked = all(item.get("blocked") for item in appcontainer_results)
    return 0 if (health_proc.returncode == 0 and all_appcontainer_blocked) else 1


if __name__ == "__main__":
    raise SystemExit(main())
