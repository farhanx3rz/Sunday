"""Verification tests for the packaged Windows PC worker PE executable."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from sunday.core.windows_firewall import WindowsFirewallManager


@pytest.mark.skipif(sys.platform != "win32", reason="Windows PE worker packaging test")
def test_packaged_worker_exe_exists_and_executes():
    repo_root = Path(__file__).resolve().parents[2]
    exe_path = repo_root / "apps" / "pc-worker" / "dist" / "sunday-pc-worker.exe"
    if not exe_path.exists():
        from scripts.build_pc_worker_exe import build  # type: ignore
        build()

    assert exe_path.is_file()
    header = exe_path.read_bytes()[:2]
    assert header == b"MZ", "Packaged worker must be a genuine Windows PE binary"
    assert os.path.normcase(str(exe_path.resolve())) != os.path.normcase(os.path.abspath(sys.executable))

    v_proc = subprocess.run([str(exe_path), "--version"], capture_output=True, text=True, timeout=10)
    assert v_proc.returncode == 0
    v_data = json.loads(v_proc.stdout.strip())
    assert v_data["worker"] == "sunday-pc-worker"
    assert v_data["capabilities"] == ["worker.diagnostics"]

    h_proc = subprocess.run([str(exe_path), "--health-check"], capture_output=True, text=True, timeout=10)
    assert h_proc.returncode == 0
    h_data = json.loads(h_proc.stdout.strip())
    assert h_data["interactive_session"] is True

    # WindowsFirewallManager accepts packaged exe cleanly when configured
    old_val = os.environ.get(WindowsFirewallManager.WORKER_EXECUTABLE_ENV)
    try:
        os.environ[WindowsFirewallManager.WORKER_EXECUTABLE_ENV] = str(exe_path)
        assert WindowsFirewallManager.get_target_program_path() == str(exe_path.resolve())
        cmd = WindowsFirewallManager.generate_powershell_block_command()
        assert str(exe_path.resolve()) in cmd
    finally:
        if old_val is None:
            os.environ.pop(WindowsFirewallManager.WORKER_EXECUTABLE_ENV, None)
        else:
            os.environ[WindowsFirewallManager.WORKER_EXECUTABLE_ENV] = old_val
