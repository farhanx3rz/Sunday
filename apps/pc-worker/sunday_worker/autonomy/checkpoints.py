"""Worker-local transactional file checkpoint and rollback manager."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import threading
from typing import Any, Dict, Iterable, List, Optional, Sequence
from uuid import uuid4

from sunday.autonomy.contracts import (
    CheckpointCreateInput,
    CheckpointCreateOutput,
    CheckpointEntry,
    CheckpointRollbackInput,
    CheckpointRollbackOutput,
)
from sunday.files.path_safety import PathSafetyError, PathSafetyGuard, compute_file_sha256
from sunday.tools.contracts import ToolError
from sunday_worker.files.adapter import _resolve_approved_roots


def _default_checkpoint_staging_dir() -> Path:
    explicit = os.environ.get("SUNDAY_WORKER_STAGING_DIR", "").strip()
    if explicit:
        return Path(explicit)
    return Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "Sunday" / ".sunday_staging"


class WorkerCheckpointManager:
    """Snapshots file contents inside staging and performs verified atomic rollbacks."""

    def __init__(
        self,
        *,
        approved_roots: Optional[Sequence[str | Path]] = None,
        staging_dir: Optional[str | Path] = None,
        autonomy_mode: str = "restricted",
    ) -> None:
        self.approved_roots = [str(r) for r in _resolve_approved_roots(approved_roots, autonomy_mode=autonomy_mode)]
        self.staging_dir = Path(staging_dir).resolve(strict=False) if staging_dir else _default_checkpoint_staging_dir().resolve(strict=False)
        self.checkpoints_root = self.staging_dir / "checkpoints"
        self.checkpoints_root.mkdir(parents=True, exist_ok=True)
        self._guard = PathSafetyGuard(self.approved_roots)
        self._lock = threading.RLock()

    def update_scope(
        self,
        *,
        approved_roots: Optional[Iterable[str | Path]] = None,
        staging_dir: Optional[str | Path] = None,
        autonomy_mode: str = "restricted",
    ) -> None:
        with self._lock:
            self.approved_roots = [str(r) for r in _resolve_approved_roots(approved_roots, autonomy_mode=autonomy_mode)]
            self._guard = PathSafetyGuard(self.approved_roots)
            if staging_dir is not None:
                self.staging_dir = Path(staging_dir).resolve(strict=False)
                self.checkpoints_root = self.staging_dir / "checkpoints"
                self.checkpoints_root.mkdir(parents=True, exist_ok=True)

    def create_checkpoint(self, paths: Sequence[str], *, label: Optional[str] = None) -> Dict[str, Any]:
        with self._lock:
            ckpt_id = f"ckpt_{uuid4().hex[:12]}"
            ckpt_dir = self.checkpoints_root / ckpt_id
            blobs_dir = ckpt_dir / "blobs"
            blobs_dir.mkdir(parents=True, exist_ok=True)

            entries: List[CheckpointEntry] = []
            manifest_items: List[Dict[str, Any]] = []
            seen: set[str] = set()

            for idx, raw_path in enumerate(paths):
                target = self._guard.revalidate_before_operation(raw_path, must_exist=None)
                norm = str(target)
                if norm in seen:
                    continue
                seen.add(norm)
                if target.exists():
                    if not target.is_file():
                        raise ToolError("validation_error", f"Checkpoint supports regular files only: {target}")
                    data = target.read_bytes()
                    sha = hashlib.sha256(data).hexdigest()
                    blob_name = f"{idx}_{sha[:12]}.bin"
                    (blobs_dir / blob_name).write_bytes(data)
                    entries.append(
                        CheckpointEntry(path=norm, existed=True, sha256=sha, size_bytes=len(data))
                    )
                    manifest_items.append(
                        {
                            "path": norm,
                            "existed": True,
                            "sha256": sha,
                            "size_bytes": len(data),
                            "blob_name": blob_name,
                        }
                    )
                else:
                    entries.append(CheckpointEntry(path=norm, existed=False, sha256=None, size_bytes=0))
                    manifest_items.append(
                        {
                            "path": norm,
                            "existed": False,
                            "sha256": None,
                            "size_bytes": 0,
                            "blob_name": None,
                        }
                    )

            created_at = datetime.now(timezone.utc).isoformat()
            manifest = {
                "checkpoint_id": ckpt_id,
                "label": label,
                "created_at": created_at,
                "items": manifest_items,
            }
            (ckpt_dir / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
            return CheckpointCreateOutput(
                checkpoint_id=ckpt_id,
                entries=entries,
                created_at=created_at,
            ).model_dump(mode="json")

    def rollback_checkpoint(self, checkpoint_id: str, *, remove_untracked: bool = False) -> Dict[str, Any]:
        with self._lock:
            safe_id = "".join(c for c in checkpoint_id if c.isalnum() or c in {"_", "-"})
            manifest_path = self.checkpoints_root / safe_id / "manifest.json"
            if not manifest_path.is_file():
                raise ToolError("not_found", f"Checkpoint '{checkpoint_id}' not found")
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            blobs_dir = manifest_path.parent / "blobs"

            restored_paths: List[str] = []
            removed_paths: List[str] = []

            for item in manifest.get("items", []):
                target = self._guard.revalidate_before_operation(item["path"], must_exist=None)
                if item.get("existed"):
                    blob_file = blobs_dir / str(item["blob_name"])
                    if not blob_file.is_file():
                        raise ToolError("checkpoint_corrupt", f"Missing backup blob for {target}")
                    data = blob_file.read_bytes()
                    expected_sha = item.get("sha256")
                    if expected_sha and hashlib.sha256(data).hexdigest() != expected_sha:
                        raise ToolError("checkpoint_corrupt", f"Backup blob checksum mismatch for {target}")
                    self._guard.stage_and_atomic_write(
                        target,
                        data,
                        overwrite=True,
                        create_parents=True,
                        preserve_backup=False,
                        operation="checkpoint_rollback",
                    )
                    if expected_sha and compute_file_sha256(target) != expected_sha:
                        raise ToolError("verification_failed", f"Rollback verification failed for {target}")
                    restored_paths.append(str(target))
                else:
                    if remove_untracked and target.exists():
                        if not target.is_file():
                            raise ToolError("validation_error", f"Cannot remove non-file path during rollback: {target}")
                        target.unlink()
                        if target.exists():
                            raise ToolError("verification_failed", f"Failed to remove untracked file {target}")
                        removed_paths.append(str(target))

            return CheckpointRollbackOutput(
                checkpoint_id=safe_id,
                restored_paths=restored_paths,
                removed_paths=removed_paths,
                verified=True,
            ).model_dump(mode="json")

    def execute(self, tool_id: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
        if tool_id == "worker.checkpoint_create":
            req = CheckpointCreateInput.model_validate(arguments)
            return self.create_checkpoint(req.paths, label=req.label)
        if tool_id == "worker.checkpoint_rollback":
            req = CheckpointRollbackInput.model_validate(arguments)
            return self.rollback_checkpoint(req.checkpoint_id, remove_untracked=req.remove_untracked)
        raise ValueError("unregistered tool")
