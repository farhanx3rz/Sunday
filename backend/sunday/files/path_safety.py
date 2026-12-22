"""Canonical path resolution, traversal/ADS/symlink escape defense, staging, atomic write, and rollback."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path, PurePath, PureWindowsPath
import re
import shutil
import stat
from typing import Iterable, List, Optional, Sequence
from uuid import uuid4

from sunday.tools.contracts import ToolError

from .contracts import RollbackRecord
import logging
logger = logging.getLogger(__name__)

WINDOWS_RESERVED_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}

DEFAULT_SENSITIVE_DIR_NAMES = {
    ".ssh",
    ".gnupg",
    ".aws",
    ".azure",
    ".kube",
    ".sunday",
    ".config",
    ".docker",
    ".gcloud",
    ".terraform.d",
    ".npm",
}

DEFAULT_SENSITIVE_FILE_NAMES = {
    "sunday_provider_credentials.enc",
    "provider_credentials.enc",
    "sunday_tokens.db",
    "sunday.db",
    "autonomy_trust.db",
    "sunday_skill_learning.db",
    "sunday_channels.db",
    "sunday_security_state.json",
    "sunday_routing_state.json",
    "secret_key",
    "auth_password.json",
    "desktop_auth.json",
    ".env",
    ".env.local",
    ".env.production",
    ".env.development",
    ".env.staging",
    ".git-credentials",
    ".netrc",
    "_netrc",
    ".npmrc",
    ".pypirc",
    "id_rsa",
    "id_ed25519",
    "id_ecdsa",
    "id_dsa",
    "authorized_keys",
    "login data",
    "local state",
    "key4.db",
    "logins.json",
    "cookies",
    "cookies.sqlite",
    "web data",
    "cert9.db",
    "credentials",
    "credentials.json",
}

DEFAULT_SENSITIVE_EXTENSIONS = {
    ".pem",
    ".key",
    ".p12",
    ".pfx",
    ".jks",
    ".kdbx",
}

DEFAULT_SENSITIVE_PATH_SEQUENCES = (
    ("google", "chrome", "user data"),
    ("microsoft", "edge", "user data"),
    ("bravesoftware", "brave-browser", "user data"),
    ("mozilla", "firefox", "profiles"),
    ("appdata", "roaming", "mozilla"),
    ("appdata", "local", "google", "chrome"),
    ("appdata", "local", "microsoft", "edge"),
    ("appdata", "local", "bravesoftware", "brave-browser"),
    ("microsoft", "credentials"),
    ("microsoft", "vault"),
    ("microsoft", "protect"),
    ("library", "keychains"),
    ("library", "application support", "google", "chrome"),
    ("library", "application support", "firefox"),
)

_WINDOWS_SYSTEM_PATH_RE = re.compile(
    r"^[A-Za-z]:[\\/]+(?:windows|program files|program files \(x86\))(?:[\\/]|$)",
    re.IGNORECASE,
)

DEFAULT_DENIED_SYSTEM_PATHS = (
    Path("C:/Windows"),
    Path("C:/Program Files"),
    Path("C:/Program Files (x86)"),
    Path("/etc"),
    Path("/proc"),
    Path("/sys"),
    Path("/dev"),
    Path("/boot"),
)

_WINDOWS_DRIVE_PREFIX = re.compile(r"^[A-Za-z]:([\\/]|$)")


class PathSafetyError(ToolError):
    """Raised when a filesystem path violates canonical scope or safety rules."""

    def __init__(self, message: str, *, code: str = "permission_denied", details: Optional[dict] = None) -> None:
        super().__init__(code, message, retryable=False, details=details or {})


def compute_file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _is_reparse_point(path: Path) -> bool:
    try:
        if path.is_symlink():
            return True
        st = os.lstat(path)
        attrs = getattr(st, "st_file_attributes", 0)
        reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
        return bool(attrs & reparse_flag)
    except OSError:
        return False


def check_raw_path_syntax(raw_path: str) -> None:
    """Reject raw traversal, NUL bytes, UNC paths, ADS colons, and Windows reserved device names."""
    if not raw_path or not isinstance(raw_path, str):
        raise PathSafetyError("Empty or invalid filesystem path", code="validation_error")
    if "\x00" in raw_path:
        raise PathSafetyError("NUL byte in path rejected")
    if raw_path.startswith("\\\\") or raw_path.startswith("//"):
        raise PathSafetyError("UNC/network share paths are rejected")

    # Reject raw '..' segments before resolution
    normalized_slashes = raw_path.replace("\\", "/")
    segments = [seg for seg in normalized_slashes.split("/") if seg != ""]
    if any(seg == ".." for seg in segments):
        raise PathSafetyError("Path traversal '..' segment rejected")

    # Reject NTFS Alternate Data Streams (e.g. file.txt:stream, file::$DATA) and drive-relative colons
    has_drive = bool(_WINDOWS_DRIVE_PREFIX.match(raw_path))
    if re.match(r"^[A-Za-z]:[^\\/]", raw_path):
        raise PathSafetyError("Drive-relative path syntax rejected")
    check_str = raw_path[2:] if has_drive else raw_path
    if ":" in check_str:
        raise PathSafetyError("Colon / NTFS Alternate Data Stream syntax rejected")

    # Reject Windows reserved device names (e.g., CON, NUL, COM1.txt, CON .txt)
    for seg in segments:
        if has_drive and seg.endswith(":") and len(seg) == 2:
            continue
        stem = seg.split(".")[0].strip().upper()
        if stem in WINDOWS_RESERVED_NAMES:
            raise PathSafetyError(f"Windows reserved device name '{seg}' rejected")


def _is_sensitive_system_path(resolved_path: Path, denied_paths: Sequence[Path]) -> bool:
    raw_posix = str(resolved_path).replace("\\", "/")
    if _WINDOWS_SYSTEM_PATH_RE.match(raw_posix):
        return True

    for denied in denied_paths:
        try:
            denied_resolved = denied.resolve(strict=False)
            if resolved_path == denied_resolved or resolved_path.is_relative_to(denied_resolved):
                return True
        except Exception:
            continue

    parts_lower = [p.lower() for p in resolved_path.parts]
    for dname in DEFAULT_SENSITIVE_DIR_NAMES:
        if dname in parts_lower:
            return True
    for seq in DEFAULT_SENSITIVE_PATH_SEQUENCES:
        seq_len = len(seq)
        for i in range(len(parts_lower) - seq_len + 1):
            if tuple(parts_lower[i : i + seq_len]) == seq:
                return True
    leaf_lower = resolved_path.name.lower()
    base_leaf = leaf_lower
    for sidecar_suffix in ("-wal", "-shm", "-journal"):
        if base_leaf.endswith(sidecar_suffix):
            base_leaf = base_leaf[: -len(sidecar_suffix)]
            break
    if leaf_lower in DEFAULT_SENSITIVE_FILE_NAMES or base_leaf in DEFAULT_SENSITIVE_FILE_NAMES:
        return True
    if leaf_lower.endswith((".db-wal", ".db-shm", ".db-journal", ".sqlite-wal", ".sqlite-shm", ".sqlite-journal")):
        return True
    if leaf_lower.startswith((
        "sunday_tokens.db",
        "sunday.db",
        "autonomy_trust.db",
        "sunday_skill_learning.db",
        "sunday_channels.db",
        "sunday_provider_credentials.enc",
        "provider_credentials.enc",
    )):
        return True
    if leaf_lower.startswith(".env.") and leaf_lower not in {".env.example", ".env.sample", ".env.template"}:
        return True
    if resolved_path.suffix.lower() in DEFAULT_SENSITIVE_EXTENSIONS:
        return True
    return False


class PathSafetyGuard:
    """Enforces canonical root bounds, reparse/symlink escape blocking, staging, and rollback."""

    def __init__(
        self,
        approved_roots: Iterable[str | Path],
        *,
        staging_dir: Optional[str | Path] = None,
        allow_symlinks: bool = False,
        denied_paths: Optional[Sequence[str | Path]] = None,
    ) -> None:
        roots = [Path(r) for r in approved_roots]
        if not roots:
            raise PathSafetyError("At least one approved root must be configured", code="permission_denied")
        self._raw_roots: List[Path] = roots
        self.approved_roots: List[Path] = [r.resolve(strict=False) for r in roots]
        self.allow_symlinks = allow_symlinks
        self.denied_paths: List[Path] = [Path(p) for p in (denied_paths or DEFAULT_DENIED_SYSTEM_PATHS)]
        if staging_dir is not None:
            self.staging_dir = Path(staging_dir).resolve(strict=False)
        else:
            self.staging_dir = (self.approved_roots[0] / ".sunday_staging").resolve(strict=False)

    def _matching_root(self, resolved_path: Path) -> Optional[Path]:
        for root in self.approved_roots:
            if resolved_path == root or resolved_path.is_relative_to(root):
                return root
        return None

    def _check_reparse_chain(self, raw_candidate: Path, matching_raw_root: Optional[Path]) -> None:
        if self.allow_symlinks:
            return
        # Check from matching root down to raw_candidate (or full chain if absolute)
        if matching_raw_root is not None:
            try:
                rel = raw_candidate.relative_to(matching_raw_root)
                cur = matching_raw_root
                for part in rel.parts:
                    cur = cur / part
                    if cur.exists() or _is_reparse_point(cur):
                        if _is_reparse_point(cur):
                            raise PathSafetyError(f"Symlink or reparse point rejected: {cur.name}")
                return
            except ValueError:
                pass

        # Fallback: check leaf and existing ancestors that are inside an approved root
        cur = raw_candidate
        while True:
            if _is_reparse_point(cur):
                # Allow OS-managed ancestors outside approved roots only if resolved path stays inside approved root;
                # block any reparse point at or inside approved roots.
                try:
                    cur_res = cur.resolve(strict=False)
                    parent_res = cur.parent.resolve(strict=False)
                    if self._matching_root(cur_res) is not None or self._matching_root(parent_res) is not None:
                        raise PathSafetyError(f"Symlink or reparse point rejected: {cur.name}")
                except PathSafetyError:
                    raise
                except Exception as exc:
                    logger.debug("Ignored error in _check_reparse_chain: %s", exc)
            parent = cur.parent
            if parent == cur:
                break
            cur = parent

    @staticmethod
    def _is_windows_host() -> bool:
        return os.name == "nt"

    def resolve_and_validate(self, raw_path: str | Path, *, must_exist: Optional[bool] = None) -> Path:
        raw_str = str(raw_path)
        check_raw_path_syntax(raw_str)
        raw_posix = raw_str.replace("\\", "/")
        if _WINDOWS_SYSTEM_PATH_RE.match(raw_posix):
            raise PathSafetyError(f"Access to sensitive/system path '{raw_str}' denied")
        if not self._is_windows_host() and _WINDOWS_DRIVE_PREFIX.match(raw_str):
            win_roots = [PureWindowsPath(str(r)) for r in self._raw_roots if _WINDOWS_DRIVE_PREFIX.match(str(r))]
            if not win_roots:
                raise PathSafetyError(f"Path '{raw_str}' is outside approved roots")
            win_cand = PureWindowsPath(raw_str)
            if _is_sensitive_system_path(Path(*win_cand.parts), self.denied_paths):
                raise PathSafetyError(f"Access to sensitive/system path '{raw_str}' denied")
            win_cand_lower = PureWindowsPath(*(p.lower() for p in win_cand.parts))
            matched_win = any(
                win_cand_lower == PureWindowsPath(*(p.lower() for p in wr.parts))
                or win_cand_lower.is_relative_to(PureWindowsPath(*(p.lower() for p in wr.parts)))
                for wr in win_roots
            )
            if not matched_win:
                raise PathSafetyError(
                    f"Path '{raw_str}' is outside approved roots",
                    details={"approved_roots": [str(r) for r in self.approved_roots]},
                )
            return Path(raw_posix)

        candidate = Path(raw_str)
        if not candidate.is_absolute():
            candidate = self._raw_roots[0] / candidate

        # Find matching raw root to inspect unresolved components for symlink/junction traps
        matching_raw_root: Optional[Path] = None
        for r in self._raw_roots:
            try:
                candidate.relative_to(r)
                matching_raw_root = r
                break
            except ValueError:
                continue

        self._check_reparse_chain(candidate, matching_raw_root)
        # Also verify the literal leaf itself is not a dangling symlink/reparse point
        if not self.allow_symlinks and _is_reparse_point(candidate):
            raise PathSafetyError(f"Symlink or reparse point target rejected: {candidate.name}")

        resolved = candidate.resolve(strict=False)
        if _is_sensitive_system_path(resolved, self.denied_paths):
            raise PathSafetyError(f"Access to sensitive/system path '{resolved}' denied")

        if self._matching_root(resolved) is None:
            raise PathSafetyError(
                f"Path '{resolved}' is outside approved roots",
                details={"approved_roots": [str(r) for r in self.approved_roots]},
            )

        if must_exist is True and not resolved.exists():
            raise PathSafetyError(f"Target path does not exist: {resolved}", code="not_found")
        if must_exist is False and resolved.exists():
            raise PathSafetyError(f"Target path already exists: {resolved}", code="already_exists")

        return resolved

    def revalidate_before_operation(
        self,
        raw_path: str | Path,
        *,
        must_exist: Optional[bool] = None,
        expected_sha256: Optional[str] = None,
    ) -> Path:
        """Re-validate canonical path bounds and optional content hash right before side effects."""
        resolved = self.resolve_and_validate(raw_path, must_exist=must_exist)
        if expected_sha256 is not None:
            if not resolved.is_file():
                raise PathSafetyError(f"Expected file for hash verification not found: {resolved}", code="not_found")
            actual = compute_file_sha256(resolved)
            if actual.lower() != expected_sha256.lower():
                raise PathSafetyError(
                    "Target file changed since prior observation (SHA-256 mismatch)",
                    code="stale_target",
                    details={"expected_sha256": expected_sha256, "actual_sha256": actual},
                )
        return resolved

    def ensure_staging_dir(self) -> Path:
        root_match = self._matching_root(self.staging_dir)
        if root_match is None:
            raise PathSafetyError("Staging directory must reside inside an approved root")
        self.staging_dir.mkdir(parents=True, exist_ok=True)
        return self.staging_dir

    def create_staged_temp_path(self, suffix: str = ".tmp") -> Path:
        staging = self.ensure_staging_dir()
        safe_suffix = suffix if suffix.startswith(".") else f".{suffix}"
        return staging / f"stage_{uuid4().hex}{safe_suffix}"

    def create_rollback_backup(self, target_path: Path, *, operation: str) -> Optional[RollbackRecord]:
        if not target_path.exists() or not target_path.is_file():
            return None
        staging = self.ensure_staging_dir()
        rb_dir = staging / "rollback"
        rb_dir.mkdir(parents=True, exist_ok=True)
        orig_sha = compute_file_sha256(target_path)
        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        backup_path = rb_dir / f"{ts}_{uuid4().hex[:8]}_{target_path.name}"
        shutil.copy2(target_path, backup_path)
        return RollbackRecord(
            original_path=str(target_path),
            backup_path=str(backup_path),
            original_sha256=orig_sha,
            operation=operation,
            created_at=datetime.now(timezone.utc).isoformat(),
        )

    def stage_and_atomic_write(
        self,
        target_path: Path,
        data: bytes,
        *,
        overwrite: bool = False,
        create_parents: bool = False,
        preserve_backup: bool = True,
        operation: str = "write",
    ) -> Optional[RollbackRecord]:
        """Write bytes into staging first, optionally back up existing file, and commit atomically."""
        if target_path.exists():
            if not overwrite:
                raise PathSafetyError(f"Refusing to overwrite existing file without overwrite=True: {target_path}", code="already_exists")
        if create_parents:
            # Ensure parents inside approved root can be created safely
            self.resolve_and_validate(target_path.parent, must_exist=None)
            target_path.parent.mkdir(parents=True, exist_ok=True)
        elif not target_path.parent.exists():
            raise PathSafetyError(f"Parent directory does not exist: {target_path.parent}", code="not_found")

        rollback: Optional[RollbackRecord] = None
        if target_path.exists() and preserve_backup:
            rollback = self.create_rollback_backup(target_path, operation=operation)

        staged = self.create_staged_temp_path(suffix=target_path.suffix or ".tmp")
        try:
            with staged.open("wb") as fh:
                fh.write(data)
                fh.flush()
                os.fsync(fh.fileno())
            # Revalidate right before atomic commit
            self.resolve_and_validate(target_path, must_exist=None)
            os.replace(staged, target_path)
        except Exception:
            if staged.exists():
                try:
                    staged.unlink()
                except OSError:
                    pass
            raise
        return rollback

    def commit_staged_file(
        self,
        staged_path: Path,
        target_path: Path,
        *,
        overwrite: bool = False,
        preserve_backup: bool = True,
        operation: str = "generate",
    ) -> Optional[RollbackRecord]:
        """Atomically move a validated staged file to target_path inside approved roots."""
        self.resolve_and_validate(staged_path, must_exist=True)
        self.resolve_and_validate(target_path, must_exist=None)
        if target_path.exists() and not overwrite:
            raise PathSafetyError(f"Refusing to overwrite existing file without overwrite=True: {target_path}", code="already_exists")
        target_path.parent.mkdir(parents=True, exist_ok=True)
        rollback: Optional[RollbackRecord] = None
        if target_path.exists() and preserve_backup:
            rollback = self.create_rollback_backup(target_path, operation=operation)
        os.replace(staged_path, target_path)
        return rollback
