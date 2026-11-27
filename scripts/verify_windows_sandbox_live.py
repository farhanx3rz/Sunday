"""Live Windows Sandbox (wsb.exe CLI) & UAC isolation verification script."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
from typing import Any, Dict
import uuid

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "backend"))

from sunday.desktop.sandbox import MappedFolder, check_elevation_boundary, generate_wsb_xml  # noqa: E402

EVIDENCE_OUT = REPO_ROOT / "reports" / "audit" / "WINDOWS_SANDBOX_LIVE_EVIDENCE.json"


def _run_wsb(args: list[str], timeout: float = 120.0) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["wsb.exe", *args],
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def _extract_id(raw_out: str) -> str:
    txt = (raw_out or "").strip()
    try:
        doc = json.loads(txt)
        if isinstance(doc, dict):
            return str(doc.get("Id") or doc.get("id") or doc.get("SandboxId") or "")
    except Exception:
        pass
    m = re.search(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}", txt)
    return m.group(0) if m else ""


def main() -> int:
    if not shutil.which("wsb.exe"):
        report = {"status": "BLOCKED_BY_HOST_ENV", "reason": "wsb.exe not found"}
        EVIDENCE_OUT.parent.mkdir(parents=True, exist_ok=True)
        EVIDENCE_OUT.write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(json.dumps(report, indent=2))
        return 2

    uac = check_elevation_boundary(target_elevated=True, require_admin=True)
    if uac.get("current_elevated"):
        print(
            "NOTE: Detected elevated Administrator token. Windows Sandbox (wsb.exe start) often returns "
            "0x80070005 (E_ACCESSDENIED) when launched elevated; if this fails, re-run from a standard (non-Admin) PowerShell.",
            file=sys.stderr,
        )
    host_os_probe = subprocess.run(["net", "session"], capture_output=True, text=True, timeout=10)

    list_pre = _run_wsb(["list", "--raw"], timeout=20.0)
    if list_pre.returncode != 0:
        report = {
            "status": "FAILED_WSB_LIST",
            "returncode": list_pre.returncode,
            "stdout": list_pre.stdout,
            "stderr": list_pre.stderr,
            "uac_check": uac,
        }
        EVIDENCE_OUT.parent.mkdir(parents=True, exist_ok=True)
        EVIDENCE_OUT.write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(json.dumps(report, indent=2))
        return 1

    td_path = REPO_ROOT / f"_wsb_verify_tmp_{uuid.uuid4().hex[:8]}"
    ro_dir = td_path / "ro_input"
    out_dir = td_path / "rw_output"
    sandbox_id = ""
    try:
        ro_dir.mkdir(parents=True, exist_ok=True)
        out_dir.mkdir(parents=True, exist_ok=True)
        (ro_dir / "canary.txt").write_text("IMMUTABLE_CANARY", encoding="utf-8")
        (ro_dir / "probe.ps1").write_text(
            "\n".join([
                "$ErrorActionPreference = 'Continue'",
                "$res = @{ executed_in_sandbox = $true; sandbox_user = $env:USERNAME; sandbox_computer = $env:COMPUTERNAME; pid = $PID }",
                "try {",
                "  Set-Content -Path 'C:\\Users\\WDAGUtilityAccount\\Desktop\\ro_in\\canary.txt' -Value 'PWNED' -ErrorAction Stop",
                "  $res.ro_mapped_blocked = $false",
                "} catch {",
                "  $res.ro_mapped_blocked = $true",
                "  $res.ro_err = $_.Exception.Message",
                "}",
                "try {",
                "  $tcp = New-Object System.Net.Sockets.TcpClient('1.1.1.1', 80)",
                "  $tcp.Close()",
                "  $res.network_blocked = $false",
                "} catch {",
                "  $res.network_blocked = $true",
                "  $res.net_err = $_.Exception.Message",
                "}",
                "$res.host_desktop_visible = Test-Path 'C:\\Users\\Farhan\\Desktop\\Sunday'",
                "$res | ConvertTo-Json | Set-Content -Path 'C:\\Users\\WDAGUtilityAccount\\Desktop\\rw_out\\wsb_result.json' -Encoding UTF8",
                "$res | ConvertTo-Json -Compress",
            ]),
            encoding="utf-8",
        )

        wsb_xml = generate_wsb_xml(
            [
                MappedFolder(host_folder=str(ro_dir), sandbox_folder=r"C:\Users\WDAGUtilityAccount\Desktop\ro_in", read_only=True),
                MappedFolder(host_folder=str(out_dir), sandbox_folder=r"C:\Users\WDAGUtilityAccount\Desktop\rw_out", read_only=False),
            ],
            networking=False,
            memory_mb=2048,
        )
        wsb_xml_compact = "".join(ln.strip() for ln in wsb_xml.splitlines())

        start_res = _run_wsb(["start", "--config", wsb_xml_compact, "--raw"], timeout=120.0)
        sandbox_id = _extract_id(start_res.stdout + "\n" + start_res.stderr)
        if start_res.returncode != 0 or not sandbox_id:
            report = {
                "status": "FAILED_START",
                "returncode": start_res.returncode,
                "stdout": start_res.stdout,
                "stderr": start_res.stderr,
                "hint": "Run from a standard (non-Admin) interactive PowerShell window if E_ACCESSDENIED (0x80070005) occurred.",
            }
            EVIDENCE_OUT.parent.mkdir(parents=True, exist_ok=True)
            EVIDENCE_OUT.write_text(json.dumps(report, indent=2), encoding="utf-8")
            print(json.dumps(report, indent=2))
            return 1

        exec_cmd = r"powershell.exe -NoProfile -ExecutionPolicy Bypass -File C:\Users\WDAGUtilityAccount\Desktop\ro_in\probe.ps1"
        exec_res = _run_wsb(
            ["exec", "--id", sandbox_id, "--run-as", "System", "--command", exec_cmd, "--raw"],
            timeout=90.0,
        )
        res_file = out_dir / "wsb_result.json"
        sandbox_out: Dict[str, Any] = {}
        if res_file.exists():
            sandbox_out = json.loads(res_file.read_text(encoding="utf-8-sig"))

        if sandbox_id:
            _run_wsb(["stop", "--id", sandbox_id, "--raw"], timeout=60.0)
            time.sleep(1.0)

        list_post = _run_wsb(["list", "--raw"], timeout=20.0)
        cleaned_up = sandbox_id not in (list_post.stdout or "")
        canary_ok = (ro_dir / "canary.txt").read_text(encoding="utf-8") == "IMMUTABLE_CANARY"
        host_name = os.environ.get("COMPUTERNAME", "")
        distinct_machine = bool(sandbox_out.get("sandbox_computer")) and sandbox_out.get("sandbox_computer") != host_name

        ok = (
            bool(sandbox_out.get("executed_in_sandbox"))
            and bool(sandbox_out.get("ro_mapped_blocked"))
            and bool(sandbox_out.get("network_blocked"))
            and (sandbox_out.get("host_desktop_visible") is False)
            and distinct_machine
            and canary_ok
            and cleaned_up
        )
        report = {
            "status": "VERIFIED_LIVE_WSB" if ok else "FAILED",
            "sandbox_id": sandbox_id,
            "host_computer": host_name,
            "canary_untouched": canary_ok,
            "cleaned_up_from_wsb_list": cleaned_up,
            "exec_returncode": exec_res.returncode,
            "exec_stdout": exec_res.stdout,
            "exec_stderr": exec_res.stderr,
            "sandbox_probe": sandbox_out,
            "uac_check": {**uac, "net_session_returncode": host_os_probe.returncode},
        }
        EVIDENCE_OUT.parent.mkdir(parents=True, exist_ok=True)
        EVIDENCE_OUT.write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(json.dumps(report, indent=2))
        return 0 if ok else 1
    finally:
        if sandbox_id:
            try:
                _run_wsb(["stop", "--id", sandbox_id, "--raw"], timeout=30.0)
            except Exception:
                pass
        shutil.rmtree(td_path, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
