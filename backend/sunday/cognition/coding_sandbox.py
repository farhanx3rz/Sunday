"""Docker-isolated coding sandbox command builder for autonomous coding tasks."""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import shutil
import subprocess
from typing import Any, Dict, List, Optional, Tuple

from sunday.files.path_safety import DEFAULT_DENIED_SYSTEM_PATHS, PathSafetyError, PathSafetyGuard, check_raw_path_syntax


class SandboxUnavailableError(RuntimeError):
    """Raised when a required container/OS sandbox runtime is unavailable (fail closed)."""


@dataclass
class DockerCodingSandbox:
    """Builds hardened, network-disabled Docker commands scoped to an approved workspace root."""

    image: str = "python:3.12-slim"
    memory_limit: str = "1g"
    pids_limit: int = 128
    cpus: str = "2.0"
    user: str = "1000:1000"

    @staticmethod
    def check_available(timeout_s: float = 2.0) -> Tuple[bool, str]:
        """Probe whether Docker CLI and daemon are available without hanging."""
        exe = shutil.which("docker")
        if not exe:
            return False, "docker CLI not found in PATH"
        try:
            kwargs: Dict[str, Any] = {
                "capture_output": True,
                "text": True,
                "timeout": timeout_s,
                "check": False,
            }
            if os.name == "nt":
                kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            proc = subprocess.run([exe, "info", "--format", "{{.ServerVersion}}"], **kwargs)
            if proc.returncode == 0 and proc.stdout.strip():
                return True, f"Docker {proc.stdout.strip()}"
            return False, (proc.stderr or "Docker daemon unavailable").strip()[:160]
        except Exception as exc:
            return False, str(exc)[:160]

    def build_run_command(
        self,
        *,
        workspace_root: str,
        command: List[str],
        approved_roots: Optional[List[str]] = None,
        read_only_mount: bool = False,
        require_approved_roots: bool = False,
    ) -> Dict[str, Any]:
        check_raw_path_syntax(workspace_root)
        if require_approved_roots and not approved_roots:
            raise PathSafetyError("approved_roots is required for sandboxed execution")
        roots = approved_roots if approved_roots is not None else [workspace_root]
        guard = PathSafetyGuard(roots, denied_paths=DEFAULT_DENIED_SYSTEM_PATHS)
        resolved = guard.resolve_and_validate(workspace_root, must_exist=None)
        resolved_path = Path(resolved)
        # Never mount filesystem root (e.g. '/', 'C:\') or any ancestor of a denied system directory
        if str(resolved_path) == str(Path(resolved_path.anchor)) or resolved_path == resolved_path.parent:
            raise PathSafetyError("Mounting a filesystem root into Docker sandbox is forbidden")
        for denied in DEFAULT_DENIED_SYSTEM_PATHS:
            try:
                denied_res = denied.resolve(strict=False)
                if denied_res.is_relative_to(resolved_path):
                    raise PathSafetyError(f"Workspace root '{resolved_path}' encloses denied system path '{denied_res}'")
            except PathSafetyError:
                raise
            except Exception:
                continue
        mount_mode = "ro" if read_only_mount else "rw"
        argv = [
            "docker",
            "run",
            "--rm",
            f"--user={self.user}",
            "--read-only",
            "--tmpfs=/tmp:rw,noexec,nosuid,size=128m",
            "--ipc=none",
            "--network=none",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges:true",
            f"--pids-limit={self.pids_limit}",
            f"--memory={self.memory_limit}",
            f"--cpus={self.cpus}",
            "-v",
            f"{str(Path(resolved))}:/workspace:{mount_mode}",
            "-w",
            "/workspace",
            self.image,
            *command,
        ]
        return {
            "argv": argv,
            "workspace": str(resolved),
            "network_disabled": True,
            "read_only": read_only_mount,
            "non_root_user": self.user,
        }
