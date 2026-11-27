"""Docker-isolated coding sandbox command builder for autonomous coding tasks."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

from sunday.files.path_safety import DEFAULT_DENIED_SYSTEM_PATHS, PathSafetyGuard, check_raw_path_syntax


@dataclass
class DockerCodingSandbox:
    """Builds hardened, network-disabled Docker commands scoped to an approved workspace root."""

    image: str = "python:3.12-slim"
    memory_limit: str = "1g"
    pids_limit: int = 128
    cpus: str = "2.0"

    def build_run_command(
        self,
        *,
        workspace_root: str,
        command: List[str],
        approved_roots: Optional[List[str]] = None,
        read_only_mount: bool = False,
    ) -> Dict[str, Any]:
        check_raw_path_syntax(workspace_root)
        roots = approved_roots if approved_roots is not None else [workspace_root]
        guard = PathSafetyGuard(roots, denied_paths=DEFAULT_DENIED_SYSTEM_PATHS)
        resolved = guard.resolve_and_validate(workspace_root, must_exist=None)
        mount_mode = "ro" if read_only_mount else "rw"
        argv = [
            "docker",
            "run",
            "--rm",
            "--network=none",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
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
        }
