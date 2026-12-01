"""Docker-isolated coding sandbox command builder for autonomous coding tasks."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

from sunday.files.path_safety import DEFAULT_DENIED_SYSTEM_PATHS, PathSafetyError, PathSafetyGuard, check_raw_path_syntax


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
