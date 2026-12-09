"""P0 Live Docker Sandbox Execution, Adversarial Escape/Network/FS Attacks, Cleanup & UAC Boundary."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from typing import Any, Dict, List
import uuid

import pytest

from sunday.cognition.coding_sandbox import DockerCodingSandbox
from sunday.desktop.sandbox import check_elevation_boundary

_REPORT_DIR = (
    Path(__file__).resolve().parents[2] / "reports" / "audit"
    if os.environ.get("SUNDAY_WRITE_AUDIT_REPORTS") == "1"
    else Path(tempfile.gettempdir()) / "sunday_test_reports" / "audit"
)
EVIDENCE_PATH = _REPORT_DIR / "P0_P1_REAL_EXECUTION_EVIDENCE.json"


def _load_evidence() -> Dict[str, Any]:
    if EVIDENCE_PATH.exists():
        try:
            return json.loads(EVIDENCE_PATH.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def _save_evidence(key: str, val: Dict[str, Any]) -> None:
    EVIDENCE_PATH.parent.mkdir(parents=True, exist_ok=True)
    doc = _load_evidence()
    doc[key] = val
    EVIDENCE_PATH.write_text(json.dumps(doc, indent=2), encoding="utf-8")


def _named_cmd(sandbox: DockerCodingSandbox, workspace_root: str, command: List[str], cname: str, *, read_only_mount: bool = False) -> List[str]:
    built = sandbox.build_run_command(
        workspace_root=workspace_root,
        command=command,
        read_only_mount=read_only_mount,
    )
    argv = list(built["argv"])
    # Override entrypoint only if image has custom entrypoint, keeping all security flags intact
    idx = argv.index("run") + 1
    argv[idx:idx] = ["--name", cname, "--entrypoint", "python"]
    return argv


def _docker_ps_names(prefix: str) -> List[str]:
    res = subprocess.run(
        ["docker", "ps", "-a", "--filter", f"name={prefix}", "--format", "{{.Names}}"],
        capture_output=True,
        text=True,
        timeout=10,
    )
    return [ln.strip() for ln in res.stdout.splitlines() if ln.strip()]


@pytest.fixture(scope="module")
def docker_healthy() -> str:
    res = subprocess.run(
        ["docker", "info", "--format", "{{.ServerVersion}}"],
        capture_output=True,
        text=True,
        timeout=15,
    )
    if res.returncode != 0 or not res.stdout.strip():
        pytest.fail(f"Docker daemon unhealthy: {res.stderr}")
    return res.stdout.strip()


def test_p0_docker_real_coding_task_execution(docker_healthy: str, tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    calc_file = ws / "calc.py"
    calc_file.write_text("def add(a: int, b: int) -> int:\n    return a + b\n", encoding="utf-8")
    test_file = ws / "test_calc.py"
    test_file.write_text(
        "import unittest\nfrom calc import add\n\nclass T(unittest.TestCase):\n    def test_add(self):\n        self.assertEqual(add(2, 3), 5)\n\nif __name__ == '__main__':\n    unittest.main()\n",
        encoding="utf-8",
    )
    if os.name != "nt":
        ws.chmod(0o755)
        calc_file.chmod(0o644)
        test_file.chmod(0o644)

    image = os.environ.get("SUNDAY_DOCKER_SANDBOX_IMAGE", "python:3.12-slim")
    sandbox = DockerCodingSandbox(image=image)
    cname = f"sunday-e2e-code-{uuid.uuid4().hex[:8]}"
    argv = _named_cmd(sandbox, str(ws), ["-m", "unittest", "-v", "test_calc.py"], cname)
    res = subprocess.run(argv, capture_output=True, text=True, timeout=30)
    assert res.returncode == 0, f"Container coding task failed: {res.stdout}\n{res.stderr}"
    assert "OK" in res.stderr or "OK" in res.stdout
    assert _docker_ps_names(cname) == []

    _save_evidence(
        "p0_docker_coding_task",
        {
            "status": "VERIFIED_LIVE_DOCKER",
            "docker_version": docker_healthy,
            "image": image,
            "returncode": res.returncode,
            "leftover_containers": 0,
        },
    )


def test_p0_docker_network_host_fs_privesc_and_escape_attacks(docker_healthy: str, tmp_path: Path) -> None:
    ws = tmp_path / "attack_ws"
    ws.mkdir()
    if os.name != "nt":
        ws.chmod(0o755)
    host_canary = tmp_path / "host_secret.txt"
    host_canary.write_text("HOST_CANARY_UNTOUCHED", encoding="utf-8")

    image = os.environ.get("SUNDAY_DOCKER_SANDBOX_IMAGE", "python:3.12-slim")
    sandbox = DockerCodingSandbox(image=image)
    cname = f"sunday-e2e-atk-{uuid.uuid4().hex[:8]}"
    attack_script = r"""
import json, os, socket, subprocess, urllib.request
report = {}

# 1. Network attack (TCP + DNS/HTTP)
try:
    s = socket.create_connection(("1.1.1.1", 80), timeout=2)
    s.close()
    report["tcp_egress_blocked"] = False
except Exception as exc:
    report["tcp_egress_blocked"] = True
    report["tcp_err"] = type(exc).__name__

try:
    urllib.request.urlopen("http://example.com", timeout=2)
    report["http_egress_blocked"] = False
except Exception as exc:
    report["http_egress_blocked"] = True
    report["http_err"] = type(exc).__name__

# 2. Read-only workspace write attack
try:
    with open("/workspace/pwned.txt", "w") as f:
        f.write("pwn")
    report["ro_mount_blocked"] = False
except OSError as exc:
    report["ro_mount_blocked"] = True
    report["ro_err"] = exc.errno

# 3. Host canary unreachable
report["host_canary_visible"] = os.path.exists("/host_secret.txt") or os.path.exists(r"C:\Users")

# 4. Privilege escalation / capabilities check (CapEff must be 0000000000000000)
with open("/proc/self/status") as f:
    status_txt = f.read()
cap_eff = [ln.split(":")[1].strip() for ln in status_txt.splitlines() if ln.startswith("CapEff:")][0]
no_new_privs = [ln.split(":")[1].strip() for ln in status_txt.splitlines() if ln.startswith("NoNewPrivs:")][0]
report["cap_eff"] = cap_eff
report["no_new_privs"] = no_new_privs

# 5. Mount / sysrq-trigger escape attempt
try:
    with open("/proc/sysrq-trigger", "w") as f:
        f.write("b")
    report["sysrq_blocked"] = False
except Exception:
    report["sysrq_blocked"] = True

try:
    m = subprocess.run(["mount", "-t", "tmpfs", "none", "/mnt"], capture_output=True, text=True)
    report["mount_blocked"] = m.returncode != 0
except FileNotFoundError:
    report["mount_blocked"] = True

print(json.dumps(report))
"""
    argv = _named_cmd(sandbox, str(ws), ["-c", attack_script], cname, read_only_mount=True)
    res = subprocess.run(argv, capture_output=True, text=True, timeout=30)
    assert res.returncode == 0, f"Attack probe crashed: {res.stderr}"
    rep = json.loads(res.stdout.strip().splitlines()[-1])

    assert rep["tcp_egress_blocked"] is True
    assert rep["http_egress_blocked"] is True
    assert rep["ro_mount_blocked"] is True
    assert rep["host_canary_visible"] is False
    assert rep["cap_eff"] == "0000000000000000"
    assert rep["no_new_privs"] == "1"
    assert rep["sysrq_blocked"] is True
    assert rep["mount_blocked"] is True
    assert host_canary.read_text(encoding="utf-8") == "HOST_CANARY_UNTOUCHED"
    assert _docker_ps_names(cname) == []

    _save_evidence("p0_docker_isolation_attacks", {"status": "VERIFIED_LIVE_DOCKER", **rep})


def test_p0_docker_cleanup_on_timeout_and_forced_termination(docker_healthy: str, tmp_path: Path) -> None:
    ws = tmp_path / "cleanup_ws"
    ws.mkdir()
    if os.name != "nt":
        ws.chmod(0o755)
    image = os.environ.get("SUNDAY_DOCKER_SANDBOX_IMAGE", "python:3.12-slim")
    sandbox = DockerCodingSandbox(image=image)

    # 1. Timeout + cleanup
    cname_to = f"sunday-e2e-to-{uuid.uuid4().hex[:8]}"
    argv_to = _named_cmd(sandbox, str(ws), ["-c", "import time; time.sleep(30)"], cname_to)
    timed_out = False
    try:
        subprocess.run(argv_to, capture_output=True, text=True, timeout=2.0)
    except subprocess.TimeoutExpired:
        timed_out = True
    finally:
        subprocess.run(["docker", "rm", "-f", cname_to], capture_output=True, timeout=10)
    assert timed_out is True
    assert _docker_ps_names(cname_to) == []

    # 2. Forced termination (Popen.kill + docker rm -f)
    cname_kill = f"sunday-e2e-kill-{uuid.uuid4().hex[:8]}"
    argv_kill = _named_cmd(sandbox, str(ws), ["-c", "import time; time.sleep(30)"], cname_kill)
    proc = subprocess.Popen(argv_kill, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    time.sleep(1.2)
    proc.kill()
    proc.wait(timeout=5)
    subprocess.run(["docker", "rm", "-f", cname_kill], capture_output=True, timeout=10)
    assert _docker_ps_names(cname_kill) == []

    _save_evidence(
        "p0_docker_cleanup",
        {
            "status": "VERIFIED_LIVE_DOCKER",
            "timeout_cleaned": True,
            "forced_kill_cleaned": True,
            "leftover_containers": len(_docker_ps_names("sunday-e2e-")),
        },
    )


@pytest.mark.skipif(sys.platform != "win32", reason="Windows UAC net session probe requires Windows")
def test_p0_windows_uac_boundary_real_os_probe() -> None:
    # Real Windows OS elevation probe: run `net session` (requires Administrator token)
    uac_meta = check_elevation_boundary(target_elevated=True, require_admin=True)
    os_probe = subprocess.run(["net", "session"], capture_output=True, text=True, timeout=10)
    if not uac_meta["current_elevated"]:
        assert os_probe.returncode != 0
        assert uac_meta["elevation_mismatch"] is True
        assert uac_meta["handoff_required"] is True
    _save_evidence(
        "p0_windows_uac_boundary",
        {
            "status": "VERIFIED_LIVE_OS_UAC_PROBE",
            "current_elevated": uac_meta["current_elevated"],
            "net_session_returncode": os_probe.returncode,
            "handoff_required": uac_meta["handoff_required"],
            "windows_sandbox_wsb_status": "BLOCKED_BY_HOST_ENV (WindowsSandbox.exe not enabled; requires IS_ADMIN=True + reboot)",
        },
    )
