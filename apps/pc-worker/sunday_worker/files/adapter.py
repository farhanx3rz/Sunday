"""Local PC Worker adapter executing Phase 3 files.* tools inside approved roots."""

from __future__ import annotations

import difflib
from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path
import shutil
import sys
import tarfile
import threading
from typing import Any, Dict, Iterable, List, Optional
from uuid import uuid4
import zipfile

from sunday.autonomy.contracts import (
    ApplyPatchInput,
    ApplyPatchOutput,
    ArchiveInput,
    ArchiveOutput,
    DeleteDirectoryInput,
    DeleteDirectoryOutput,
    MkdirInput,
    MkdirOutput,
    WatchPollInput,
    WatchPollOutput,
)
from sunday.autonomy.registry import PHASE7_FILES_TOOL_IDS

from sunday.files.contracts import (
    CompareFilesInput,
    CompareFilesOutput,
    CopyFileInput,
    CopyFileOutput,
    CreateFileInput,
    CreateFileOutput,
    DeleteFileInput,
    DeleteFileOutput,
    EditFileInput,
    EditFileOutput,
    FileEntryInfo,
    FileSearchInput,
    FileSearchOutput,
    GenerateDocumentInput,
    GenerateDocumentOutput,
    HashFileInput,
    HashFileOutput,
    ListDirectoryInput,
    ListDirectoryOutput,
    MoveFileInput,
    MoveFileOutput,
    ParseDocumentInput,
    ReadMetadataInput,
    ReadMetadataOutput,
    ReadTextInput,
    ReadTextOutput,
    RenameFileInput,
    RenameFileOutput,
    TrashFileInput,
    TrashFileOutput,
    TrustLevel,
    WriteFileInput,
    WriteFileOutput,
)
from sunday.files.markitdown_adapter import DocumentConversionPolicy
from sunday.files.parsers import (
    detect_document_format,
    generate_document_to_staging,
    parse_document_file,
    parse_document_url,
)
from sunday.files.path_safety import (
    PathSafetyError,
    PathSafetyGuard,
    _is_reparse_point,
    compute_file_sha256,
)
from sunday.files.registry import PHASE3_FILESYSTEM_TOOL_IDS
from sunday.files.untrusted import scan_untrusted_document_text
from sunday.tools.contracts import ToolError


def _iso_ts(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()


def _resolve_approved_roots(
    approved_roots: Optional[Iterable[str | Path]],
    autonomy_mode: str = "restricted",
) -> List[str]:
    roots: List[str] = []
    if approved_roots is not None:
        roots = [str(r) for r in approved_roots if str(r).strip()]
    if not roots:
        env_roots = os.environ.get("SUNDAY_WORKER_APPROVED_ROOTS", "")
        if env_roots.strip():
            roots = [p.strip() for p in env_roots.split(os.pathsep) if p.strip()]
    if (
        str(autonomy_mode or "").lower() == "full_autonomy"
        or os.environ.get("SUNDAY_AUTONOMY_MODE", "").lower() == "full_autonomy"
    ):
        from sunday.intelligence.modes import get_all_system_roots

        for r in get_all_system_roots(roots[0] if roots else None):
            if r not in roots:
                roots.append(r)
    if roots:
        return roots
    raise PathSafetyError("No approved_roots configured on PC worker", code="permission_denied")


class LocalFilesystemWorkerAdapter:
    """Executes allowlisted files.* tools locally on the paired PC worker within PathSafetyGuard bounds."""

    SUPPORTED_TOOLS = set(PHASE3_FILESYSTEM_TOOL_IDS) | set(PHASE7_FILES_TOOL_IDS)

    def __init__(
        self,
        approved_roots: Optional[Iterable[str | Path]] = None,
        *,
        staging_dir: Optional[str | Path] = None,
        autonomy_mode: str = "restricted",
    ) -> None:
        self._watches: Dict[str, Dict[str, Any]] = {}
        self._watch_lock = threading.Lock()
        self.approved_roots: List[str] = []
        self.staging_dir_arg = staging_dir
        self.update_scope(
            approved_roots=approved_roots,
            staging_dir=staging_dir,
            autonomy_mode=autonomy_mode,
        )

    def update_scope(
        self,
        *,
        approved_roots: Optional[Iterable[str | Path]] = None,
        staging_dir: Optional[str | Path] = None,
        autonomy_mode: str = "restricted",
    ) -> None:
        if staging_dir is not None:
            self.staging_dir_arg = staging_dir
        resolved_roots = _resolve_approved_roots(approved_roots, autonomy_mode=autonomy_mode)
        self.approved_roots = [str(r) for r in resolved_roots]
        probe_guard = PathSafetyGuard(resolved_roots)
        file_staging_dir: Optional[str | Path] = None
        if self.staging_dir_arg is not None:
            cand_staging = Path(self.staging_dir_arg).resolve(strict=False)
            if probe_guard._matching_root(cand_staging) is not None:
                file_staging_dir = cand_staging
        self._guard = PathSafetyGuard(
            resolved_roots,
            staging_dir=file_staging_dir,
        )
        # Read-only inspection tools may also read quarantined browser downloads without exposing writable escapes.
        read_roots = [*resolved_roots, str(self._guard.staging_dir / "browser_downloads")]
        if self.staging_dir_arg is not None:
            ext_dl_staging = str(Path(self.staging_dir_arg).resolve(strict=False) / "browser_downloads")
            if ext_dl_staging not in read_roots:
                read_roots.append(ext_dl_staging)
        else:
            default_dl_staging = Path(
                os.environ.get("SUNDAY_BROWSER_STAGING_DIR", "").strip()
                or str(Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "Sunday" / ".sunday_staging")
            ) / "browser_downloads"
            if str(default_dl_staging) not in read_roots:
                read_roots.append(str(default_dl_staging))
        self._read_guard = PathSafetyGuard(
            read_roots,
            staging_dir=file_staging_dir,
        )

    def execute(
        self,
        tool_id: str,
        arguments: Dict[str, Any],
        *,
        approval_receipt: Optional[Any] = None,
        protect_destructive: bool = True,
    ) -> Dict[str, Any]:
        handlers = {
            "files.search": self._search,
            "files.list_directory": self._list_directory,
            "files.read_text": self._read_text,
            "files.read_metadata": self._read_metadata,
            "files.create": self._create,
            "files.hash": self._hash,
            "files.compare": self._compare,
            "files.parse_document": self._parse_document,
            "files.mkdir": self._mkdir,
            "files.delete_directory": self._delete_directory,
            "files.apply_patch": self._apply_patch,
            "files.archive": self._archive,
            "files.watch_poll": self._watch_poll,
            "files.delete": self._delete,
            "files.trash": self._trash,
        }
        guarded_replace_handlers = {
            "files.write": self._write,
            "files.edit": self._edit,
            "files.copy": self._copy,
            "files.move": self._move,
            "files.rename": self._rename,
            "files.generate_document": self._generate_document,
        }
        if tool_id in guarded_replace_handlers:
            return guarded_replace_handlers[tool_id](
                arguments,
                approval_receipt=approval_receipt,
                protect_destructive=protect_destructive,
            )
        fn = handlers.get(tool_id)
        if fn is None:
            raise ValueError("unregistered tool")
        return fn(arguments)

    def _require_overwrite_approval(
        self,
        tool_id: str,
        target: Path,
        raw_args: Dict[str, Any],
        approval_receipt: Optional[Any],
        *,
        protect_destructive: bool = True,
    ) -> None:
        is_staging = (
            self._guard.staging_dir in target.parents
            or target == self._guard.staging_dir
        )
        if is_staging or not protect_destructive:
            return
        from sunday.security.receipt_binding import worker_receipt_guard

        worker_receipt_guard.verify_and_consume(
            approval_receipt,
            tool_id=tool_id,
            arguments={**dict(raw_args or {}), "_resolved_target": str(target)},
            missing_code="overwrite_approval_required",
            missing_message=f"Refused to replace existing file '{target}' without explicit user approval",
        )

    def _entry_info(self, p: Path) -> FileEntryInfo:
        st = p.stat()
        return FileEntryInfo(
            path=str(p),
            name=p.name,
            is_dir=p.is_dir(),
            size_bytes=0 if p.is_dir() else st.st_size,
            extension="" if p.is_dir() else p.suffix.lower(),
            modified_at=_iso_ts(st.st_mtime),
        )

    def _search(self, raw_args: Dict[str, Any]) -> Dict[str, Any]:
        req = FileSearchInput.model_validate(raw_args)
        root = self._guard.revalidate_before_operation(req.root_path, must_exist=True)
        if not root.is_dir():
            raise ToolError("validation_error", f"Search root is not a directory: {root}")

        iterator = root.rglob(req.pattern) if req.recursive else root.glob(req.pattern)
        matches: List[FileEntryInfo] = []
        truncated = False
        q_lower = req.query.lower() if req.query else None

        allow_desktop_ini = any(
            tok in (req.pattern or "").lower() or tok in (q_lower or "")
            for tok in ("desktop.ini", ".ini")
        )
        for item in iterator:
            try:
                if self._guard.staging_dir in item.parents or item == self._guard.staging_dir:
                    continue
                validated = self._guard.resolve_and_validate(item, must_exist=True)
                if not allow_desktop_ini and validated.name.lower() == "desktop.ini":
                    continue
            except PathSafetyError:
                continue

            if q_lower:
                name_hit = q_lower in validated.name.lower()
                text_hit = False
                if not name_hit and validated.is_file() and validated.stat().st_size <= 512 * 1024:
                    try:
                        text_hit = q_lower in validated.read_text(encoding="utf-8", errors="ignore").lower()
                    except OSError:
                        text_hit = False
                if not (name_hit or text_hit):
                    continue

            matches.append(self._entry_info(validated))
            if len(matches) >= req.max_results:
                truncated = True
                break

        return FileSearchOutput(
            root_path=str(root),
            matches=matches,
            total_matches=len(matches),
            truncated=truncated,
        ).model_dump(mode="json")

    def _list_directory(self, raw_args: Dict[str, Any]) -> Dict[str, Any]:
        req = ListDirectoryInput.model_validate(raw_args)
        target = self._guard.revalidate_before_operation(req.path, must_exist=True)
        if not target.is_dir():
            raise ToolError("validation_error", f"Path is not a directory: {target}")

        entries: List[FileEntryInfo] = []
        truncated = False
        for item in sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())):
            if item.name == ".sunday_staging":
                continue
            if not req.include_hidden and item.name.startswith("."):
                continue
            if _is_reparse_point(item):
                try:
                    lst = os.lstat(item)
                    is_sym = item.is_symlink()
                    entries.append(
                        FileEntryInfo(
                            path=str(item),
                            name=item.name,
                            is_dir=item.is_dir(),
                            size_bytes=0,
                            extension="",
                            modified_at=_iso_ts(lst.st_mtime),
                            is_symlink=is_sym,
                            is_junction=(not is_sym),
                        )
                    )
                except OSError:
                    pass
                if len(entries) >= req.max_entries:
                    truncated = True
                    break
                continue
            try:
                validated = self._guard.resolve_and_validate(item, must_exist=True)
            except PathSafetyError:
                continue
            entries.append(self._entry_info(validated))
            if len(entries) >= req.max_entries:
                truncated = True
                break

        return ListDirectoryOutput(
            path=str(target),
            entries=entries,
            total_entries=len(entries),
            truncated=truncated,
        ).model_dump(mode="json")

    def _read_text(self, raw_args: Dict[str, Any]) -> Dict[str, Any]:
        req = ReadTextInput.model_validate(raw_args)
        target = self._read_guard.revalidate_before_operation(req.path, must_exist=True)
        if not target.is_file():
            raise ToolError("validation_error", f"Target is not a file: {target}")

        size = target.stat().st_size
        if size > req.max_bytes:
            with target.open("rb") as fh:
                raw_bytes = fh.read(req.max_bytes)
            sha = compute_file_sha256(target) if size <= 10 * 1024 * 1024 else hashlib.sha256(raw_bytes).hexdigest()
            full_text = raw_bytes.decode(req.encoding, errors="replace")
            sliced = full_text[req.offset_chars : req.offset_chars + req.max_chars]
            truncated = True
        else:
            raw_bytes = target.read_bytes()
            sha = hashlib.sha256(raw_bytes).hexdigest()
            full_text = raw_bytes.decode(req.encoding, errors="replace")
            sliced = full_text[req.offset_chars : req.offset_chars + req.max_chars]
            truncated = (req.offset_chars + len(sliced)) < len(full_text)
        warnings = scan_untrusted_document_text(sliced)
        return ReadTextOutput(
            path=str(target),
            content=sliced,
            sha256=sha,
            size_bytes=size,
            encoding=req.encoding,
            truncated=truncated,
            trust_level=TrustLevel.UNTRUSTED_DOCUMENT,
            is_authority=False,
            warnings=warnings,
        ).model_dump(mode="json")

    def _read_metadata(self, raw_args: Dict[str, Any]) -> Dict[str, Any]:
        req = ReadMetadataInput.model_validate(raw_args)
        target = self._read_guard.revalidate_before_operation(req.path, must_exist=None)
        exists = target.exists()
        is_file = target.is_file() if exists else False
        is_dir = target.is_dir() if exists else False
        st = target.stat() if exists else None
        sha = compute_file_sha256(target) if (exists and is_file and req.compute_hash) else None
        return ReadMetadataOutput(
            path=str(target),
            name=target.name,
            exists=exists,
            is_file=is_file,
            is_dir=is_dir,
            is_symlink=target.is_symlink(),
            size_bytes=st.st_size if (st and is_file) else 0,
            extension=target.suffix.lower() if is_file else "",
            format=detect_document_format(target),
            sha256=sha,
            created_at=_iso_ts(st.st_ctime) if st else None,
            modified_at=_iso_ts(st.st_mtime) if st else None,
        ).model_dump(mode="json")

    def _create(self, raw_args: Dict[str, Any]) -> Dict[str, Any]:
        req = CreateFileInput.model_validate(raw_args)
        target = self._guard.revalidate_before_operation(req.path, must_exist=False)
        data = req.content.encode(req.encoding)
        expected_sha = hashlib.sha256(data).hexdigest()
        self._guard.stage_and_atomic_write(
            target,
            data,
            overwrite=False,
            create_parents=req.create_parents,
            preserve_backup=False,
            operation="create",
        )
        actual_sha = compute_file_sha256(target)
        verified = target.is_file() and actual_sha == expected_sha
        if not verified:
            raise ToolError("verification_failed", f"Created file verification failed for {target}")
        return CreateFileOutput(
            path=str(target),
            sha256=actual_sha,
            size_bytes=target.stat().st_size,
            verified=True,
            changed_resources=[str(target)],
        ).model_dump(mode="json")

    def _write(
        self,
        raw_args: Dict[str, Any],
        *,
        approval_receipt: Optional[Any] = None,
        protect_destructive: bool = True,
    ) -> Dict[str, Any]:
        req = WriteFileInput.model_validate(raw_args)
        target = self._guard.revalidate_before_operation(
            req.path,
            must_exist=None,
            expected_sha256=req.expected_sha256,
        )
        existed = target.exists()
        if existed:
            self._require_overwrite_approval(
                "files.write", target, raw_args, approval_receipt, protect_destructive=protect_destructive
            )
        data = req.content.encode(req.encoding)
        expected_sha = hashlib.sha256(data).hexdigest()
        rollback = self._guard.stage_and_atomic_write(
            target,
            data,
            overwrite=req.overwrite,
            create_parents=True,
            preserve_backup=req.preserve_backup,
            operation="write",
        )
        actual_sha = compute_file_sha256(target)
        if not target.is_file() or actual_sha != expected_sha:
            raise ToolError("verification_failed", f"Written file verification failed for {target}")
        return WriteFileOutput(
            path=str(target),
            sha256=actual_sha,
            size_bytes=target.stat().st_size,
            verified=True,
            overwrote_existing=existed,
            rollback=rollback,
            changed_resources=[str(target)],
        ).model_dump(mode="json")

    def _edit(
        self,
        raw_args: Dict[str, Any],
        *,
        approval_receipt: Optional[Any] = None,
        protect_destructive: bool = True,
    ) -> Dict[str, Any]:
        req = EditFileInput.model_validate(raw_args)
        target = self._guard.revalidate_before_operation(
            req.path,
            must_exist=True,
            expected_sha256=req.expected_sha256,
        )
        if not target.is_file():
            raise ToolError("validation_error", f"Edit target is not a file: {target}")
        self._require_overwrite_approval(
            "files.edit", target, raw_args, approval_receipt, protect_destructive=protect_destructive
        )

        try:
            original = target.read_bytes().decode(req.encoding)
        except (UnicodeDecodeError, LookupError) as exc:
            raise ToolError("validation_error", f"Unable to decode {target} as {req.encoding}: {exc}") from exc

        match_old = req.old_text
        match_new = req.new_text
        occurrences = original.count(match_old)
        if occurrences == 0 and "\r\n" in original and "\r\n" not in match_old:
            crlf_old = match_old.replace("\n", "\r\n")
            crlf_count = original.count(crlf_old)
            if crlf_count > 0:
                match_old = crlf_old
                match_new = match_new.replace("\n", "\r\n")
                occurrences = crlf_count
        if occurrences == 0:
            raise ToolError("validation_error", f"old_text not found in {target}")
        if occurrences > 1 and not req.replace_all:
            raise ToolError(
                "validation_error",
                f"old_text matched {occurrences} locations in {target}; provide more context or set replace_all=true",
            )

        updated = (
            original.replace(match_old, match_new)
            if req.replace_all
            else original.replace(match_old, match_new, 1)
        )
        replacements = occurrences if req.replace_all else 1
        data = updated.encode(req.encoding)
        expected_sha = hashlib.sha256(data).hexdigest()
        rollback = self._guard.stage_and_atomic_write(
            target,
            data,
            overwrite=True,
            create_parents=False,
            preserve_backup=req.preserve_backup,
            operation="edit",
        )
        actual_sha = compute_file_sha256(target)
        if not target.is_file() or actual_sha != expected_sha:
            raise ToolError("verification_failed", f"Edited file verification failed for {target}")
        return EditFileOutput(
            path=str(target),
            replacements=replacements,
            sha256=actual_sha,
            size_bytes=target.stat().st_size,
            verified=True,
            rollback=rollback,
            changed_resources=[str(target)],
        ).model_dump(mode="json")

    def _copy(
        self,
        raw_args: Dict[str, Any],
        *,
        approval_receipt: Optional[Any] = None,
        protect_destructive: bool = True,
    ) -> Dict[str, Any]:
        req = CopyFileInput.model_validate(raw_args)
        src = self._guard.revalidate_before_operation(
            req.source_path,
            must_exist=True,
            expected_sha256=req.expected_source_sha256,
        )
        if not src.is_file():
            raise ToolError("validation_error", f"Copy source is not a file: {src}")
        dst = self._guard.revalidate_before_operation(req.destination_path, must_exist=None)
        if src == dst:
            raise ToolError("validation_error", "Source and destination paths must differ")
        if dst.exists():
            self._require_overwrite_approval(
                "files.copy", dst, raw_args, approval_receipt, protect_destructive=protect_destructive
            )
        data = src.read_bytes()
        src_sha = hashlib.sha256(data).hexdigest()
        rollback = self._guard.stage_and_atomic_write(
            dst,
            data,
            overwrite=req.overwrite,
            create_parents=True,
            preserve_backup=True,
            operation="copy",
        )
        dst_sha = compute_file_sha256(dst)
        if not dst.is_file() or dst_sha != src_sha:
            raise ToolError("verification_failed", f"Copied file verification failed for {dst}")
        return CopyFileOutput(
            source_path=str(src),
            destination_path=str(dst),
            sha256=dst_sha,
            size_bytes=dst.stat().st_size,
            verified=True,
            rollback=rollback,
            changed_resources=[str(dst)],
        ).model_dump(mode="json")

    def _move(
        self,
        raw_args: Dict[str, Any],
        *,
        approval_receipt: Optional[Any] = None,
        protect_destructive: bool = True,
    ) -> Dict[str, Any]:
        req = MoveFileInput.model_validate(raw_args)
        src = self._guard.revalidate_before_operation(
            req.source_path,
            must_exist=True,
            expected_sha256=req.expected_source_sha256,
        )
        if not src.is_file():
            raise ToolError("validation_error", f"Move source is not a file: {src}")
        dst = self._guard.revalidate_before_operation(req.destination_path, must_exist=None)
        if src == dst:
            raise ToolError("validation_error", "Source and destination paths must differ")
        if dst.exists():
            self._require_overwrite_approval(
                "files.move", dst, raw_args, approval_receipt, protect_destructive=protect_destructive
            )
            if not req.overwrite:
                raise PathSafetyError(f"Refusing to overwrite destination without overwrite=True: {dst}", code="already_exists")

        src_sha = compute_file_sha256(src)
        rollback = self._guard.create_rollback_backup(dst if dst.exists() else src, operation="move")
        dst.parent.mkdir(parents=True, exist_ok=True)
        # Revalidate immediately before commit
        self._guard.revalidate_before_operation(src, must_exist=True, expected_sha256=src_sha)
        self._guard.resolve_and_validate(dst, must_exist=None)
        os.replace(src, dst)

        dst_sha = compute_file_sha256(dst)
        if src.exists() or not dst.is_file() or dst_sha != src_sha:
            raise ToolError("verification_failed", f"Moved file verification failed for {dst}")
        return MoveFileOutput(
            source_path=str(src),
            destination_path=str(dst),
            sha256=dst_sha,
            size_bytes=dst.stat().st_size,
            verified=True,
            rollback=rollback,
            changed_resources=[str(src), str(dst)],
        ).model_dump(mode="json")

    def _rename(
        self,
        raw_args: Dict[str, Any],
        *,
        approval_receipt: Optional[Any] = None,
        protect_destructive: bool = True,
    ) -> Dict[str, Any]:
        req = RenameFileInput.model_validate(raw_args)
        if any(ch in req.new_name for ch in ("/", "\\", ":", "\x00")) or req.new_name in {".", ".."}:
            raise PathSafetyError("Invalid target filename for rename")
        src = self._guard.revalidate_before_operation(
            req.path,
            must_exist=True,
            expected_sha256=req.expected_sha256,
        )
        if not src.is_file():
            raise ToolError("validation_error", f"Rename target is not a file: {src}")
        dst = self._guard.revalidate_before_operation(src.parent / req.new_name, must_exist=None)
        if dst.exists():
            self._require_overwrite_approval(
                "files.rename", dst, raw_args, approval_receipt, protect_destructive=protect_destructive
            )
            if not req.overwrite:
                raise PathSafetyError(f"Refusing to overwrite destination without overwrite=True: {dst}", code="already_exists")
        src_sha = compute_file_sha256(src)
        rollback = self._guard.create_rollback_backup(dst if dst.exists() else src, operation="rename")
        os.replace(src, dst)
        dst_sha = compute_file_sha256(dst)
        if src.exists() or not dst.is_file() or dst_sha != src_sha:
            raise ToolError("verification_failed", f"Renamed file verification failed for {dst}")
        return RenameFileOutput(
            old_path=str(src),
            new_path=str(dst),
            sha256=dst_sha,
            verified=True,
            rollback=rollback,
            changed_resources=[str(src), str(dst)],
        ).model_dump(mode="json")

    def _move_to_recycle_bin(self, target: Path) -> bool:
        """Move file or directory to Windows Recycle Bin via SHFileOperationW (or reversible staging trash)."""
        if sys.platform == "win32":
            import ctypes
            from ctypes import wintypes

            class SHFILEOPSTRUCTW(ctypes.Structure):
                _fields_ = [
                    ("hwnd", wintypes.HWND),
                    ("wFunc", wintypes.UINT),
                    ("pFrom", wintypes.LPCWSTR),
                    ("pTo", wintypes.LPCWSTR),
                    ("fFlags", ctypes.c_uint16),
                    ("fAnyOperationsAborted", wintypes.BOOL),
                    ("hNameMappings", ctypes.c_void_p),
                    ("lpszProgressTitle", wintypes.LPCWSTR),
                ]

            FO_DELETE = 0x0003
            FOF_SILENT = 0x0004
            FOF_NOCONFIRMATION = 0x0010
            FOF_ALLOWUNDO = 0x0040
            FOF_NOERRORUI = 0x0400

            op = SHFILEOPSTRUCTW()
            op.hwnd = None
            op.wFunc = FO_DELETE
            op.pFrom = str(target) + "\0\0"
            op.pTo = None
            op.fFlags = FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_NOERRORUI | FOF_SILENT
            rc = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
            if rc != 0 or op.fAnyOperationsAborted:
                raise ToolError("execution_failed", f"Recycle Bin operation failed (code={rc}) for {target}")
            return True

        trash_dir = self._guard.staging_dir / "trash"
        trash_dir.mkdir(parents=True, exist_ok=True)
        dest = trash_dir / f"{uuid4().hex[:8]}_{target.name}"
        shutil.move(str(target), str(dest))
        return True

    def _delete(self, raw_args: Dict[str, Any]) -> Dict[str, Any]:
        req = DeleteFileInput.model_validate(raw_args)
        if _is_reparse_point(Path(req.path)):
            raise ToolError(
                "permission_denied",
                f"Refusing to delete symlink or junction via files.delete: {req.path}",
                retryable=False,
            )
        target = self._guard.revalidate_before_operation(
            req.path,
            must_exist=True,
            expected_sha256=req.expected_sha256,
        )
        if not target.is_file():
            raise ToolError("validation_error", f"Delete currently supports regular files only: {target}")
        if req.use_recycle_bin:
            self._move_to_recycle_bin(target)
            if target.exists():
                raise ToolError("verification_failed", f"Recycle Bin delete verification failed; path still exists: {target}")
            return DeleteFileOutput(
                path=str(target),
                deleted=True,
                verified=True,
                moved_to_recycle_bin=True,
                rollback=None,
                changed_resources=[str(target)],
            ).model_dump(mode="json")

        rollback = self._guard.create_rollback_backup(target, operation="delete") if req.preserve_backup else None
        target.unlink()
        if target.exists():
            raise ToolError("verification_failed", f"Delete verification failed; path still exists: {target}")
        return DeleteFileOutput(
            path=str(target),
            deleted=True,
            verified=True,
            moved_to_recycle_bin=False,
            rollback=rollback,
            changed_resources=[str(target)],
        ).model_dump(mode="json")

    def _trash(self, raw_args: Dict[str, Any]) -> Dict[str, Any]:
        req = TrashFileInput.model_validate(raw_args)
        target = self._guard.revalidate_before_operation(
            req.path,
            must_exist=True,
            expected_sha256=req.expected_sha256 if Path(req.path).is_file() else None,
        )
        self._move_to_recycle_bin(target)
        if target.exists():
            raise ToolError("verification_failed", f"Recycle Bin verification failed; path still exists: {target}")
        return TrashFileOutput(
            path=str(target),
            trashed=True,
            moved_to_recycle_bin=True,
            verified=True,
            changed_resources=[str(target)],
        ).model_dump(mode="json")

    def _hash(self, raw_args: Dict[str, Any]) -> Dict[str, Any]:
        req = HashFileInput.model_validate(raw_args)
        target = self._read_guard.revalidate_before_operation(req.path, must_exist=True)
        if not target.is_file():
            raise ToolError("validation_error", f"Hash target is not a file: {target}")
        h = hashlib.new(req.algorithm)
        with target.open("rb") as fh:
            for chunk in iter(lambda: fh.read(65536), b""):
                h.update(chunk)
        return HashFileOutput(
            path=str(target),
            algorithm=req.algorithm,
            digest=h.hexdigest(),
            size_bytes=target.stat().st_size,
        ).model_dump(mode="json")

    def _compare(self, raw_args: Dict[str, Any]) -> Dict[str, Any]:
        req = CompareFilesInput.model_validate(raw_args)
        pa = self._read_guard.revalidate_before_operation(req.file_a, must_exist=True)
        pb = self._read_guard.revalidate_before_operation(req.file_b, must_exist=True)
        if not pa.is_file() or not pb.is_file():
            raise ToolError("validation_error", "Both compare targets must be regular files")
        sha_a = compute_file_sha256(pa)
        sha_b = compute_file_sha256(pb)
        identical = sha_a == sha_b
        diff_lines: List[str] = []
        if req.include_diff and not identical and pa.stat().st_size <= 1024 * 1024 and pb.stat().st_size <= 1024 * 1024:
            lines_a = pa.read_text(encoding="utf-8", errors="replace").splitlines()
            lines_b = pb.read_text(encoding="utf-8", errors="replace").splitlines()
            diff_lines = list(
                difflib.unified_diff(lines_a, lines_b, fromfile=pa.name, tofile=pb.name, lineterm="")
            )[: req.max_diff_lines]
        return CompareFilesOutput(
            file_a=str(pa),
            file_b=str(pb),
            identical=identical,
            sha256_a=sha_a,
            sha256_b=sha_b,
            size_a=pa.stat().st_size,
            size_b=pb.stat().st_size,
            diff_lines=diff_lines,
        ).model_dump(mode="json")

    def _parse_document(self, raw_args: Dict[str, Any]) -> Dict[str, Any]:
        req = ParseDocumentInput.model_validate(raw_args)
        policy = DocumentConversionPolicy(
            allow_network=req.allow_network,
            allow_ocr=req.allow_ocr,
            allow_audio_transcription=req.allow_audio_transcription,
            enable_plugins=False,
            operating_mode="online" if req.allow_network else "local",
            offline_lock="unlocked",
        )
        if req.url and not req.path:
            parsed = parse_document_url(
                req.url,
                max_chunks=req.max_chunks,
                policy=policy,
            )
            return parsed.model_dump(mode="json")

        target = self._read_guard.revalidate_before_operation(req.path, must_exist=True)
        if not target.is_file():
            raise ToolError("validation_error", f"Parse target is not a file: {target}")
        parsed = parse_document_file(
            target,
            format_hint=req.format_hint,
            max_chunks=req.max_chunks,
            use_docling=req.use_docling,
            prefer_markitdown=req.prefer_markitdown,
            policy=policy,
        )
        return parsed.model_dump(mode="json")

    def _generate_document(
        self,
        raw_args: Dict[str, Any],
        *,
        approval_receipt: Optional[Any] = None,
        protect_destructive: bool = True,
    ) -> Dict[str, Any]:
        req = GenerateDocumentInput.model_validate(raw_args)
        target = self._guard.revalidate_before_operation(req.output_path, must_exist=None)
        if target.exists():
            self._require_overwrite_approval(
                "files.generate_document", target, raw_args, approval_receipt, protect_destructive=protect_destructive
            )
            if not req.overwrite:
                raise PathSafetyError(
                    f"Refusing to overwrite existing document without overwrite=True: {target}",
                    code="already_exists",
                )
        ext_map = {
            "pdf": ".pdf",
            "docx": ".docx",
            "xlsx": ".xlsx",
            "pptx": ".pptx",
            "csv": ".csv",
            "html": ".html",
            "markdown": ".md",
            "text": ".txt",
        }
        suffix = target.suffix or ext_map.get(req.format.value, ".tmp")
        staged = self._guard.create_staged_temp_path(suffix=suffix)
        try:
            reopened_staged = generate_document_to_staging(req, staged)
            rollback = self._guard.commit_staged_file(
                staged,
                target,
                overwrite=req.overwrite,
                preserve_backup=True,
                operation="generate_document",
            )
            # Final post-commit verification by reopening committed target
            reopened_final = parse_document_file(target, format_hint=req.format)
            sha = compute_file_sha256(target)
            return GenerateDocumentOutput(
                output_path=str(target),
                format=req.format,
                sha256=sha,
                size_bytes=target.stat().st_size,
                verified=True,
                verification_summary=(
                    f"Generated {req.format.value} into staging, reopened {len(reopened_staged.chunks)} staged chunks "
                    f"and {len(reopened_final.chunks)} committed chunks"
                ),
                reopened_chunk_count=len(reopened_final.chunks),
                rollback=rollback,
                changed_resources=[str(target)],
            ).model_dump(mode="json")
        finally:
            if staged.exists():
                try:
                    staged.unlink()
                except OSError:
                    pass

    def _mkdir(self, raw_args: Dict[str, Any]) -> Dict[str, Any]:
        req = MkdirInput.model_validate(raw_args)
        target = self._guard.revalidate_before_operation(req.path, must_exist=None)
        existed = target.exists()
        if existed:
            if not target.is_dir():
                raise ToolError("validation_error", f"Path exists and is not a directory: {target}")
            if not req.exist_ok:
                raise PathSafetyError(f"Directory already exists: {target}", code="already_exists")
            return MkdirOutput(path=str(target), created=False, verified=True).model_dump(mode="json")
        target.mkdir(parents=req.parents, exist_ok=req.exist_ok)
        if not target.is_dir():
            raise ToolError("verification_failed", f"Directory creation verification failed: {target}")
        return MkdirOutput(path=str(target), created=True, verified=True).model_dump(mode="json")

    def _safe_rmtree(self, target: Path) -> int:
        """Recursively delete directory contents without following symlinks or Windows junctions."""
        removed = 0
        with os.scandir(target) as it:
            for entry in it:
                ep = Path(entry.path)
                if entry.is_symlink() or _is_reparse_point(ep):
                    # Remove ONLY the link/junction pointer itself, never recurse into its target.
                    if entry.is_dir(follow_symlinks=False):
                        os.rmdir(ep)
                    else:
                        os.unlink(ep)
                    removed += 1
                elif entry.is_dir(follow_symlinks=False):
                    removed += self._safe_rmtree(ep)
                else:
                    os.unlink(ep)
                    removed += 1
        os.rmdir(target)
        return removed + 1

    def _delete_directory(self, raw_args: Dict[str, Any]) -> Dict[str, Any]:
        req = DeleteDirectoryInput.model_validate(raw_args)
        target = self._guard.revalidate_before_operation(req.path, must_exist=True)
        if not target.is_dir():
            raise ToolError("validation_error", f"Target is not a directory: {target}")
        for root_str in self.approved_roots:
            if target == Path(root_str).resolve(strict=False):
                raise PathSafetyError("Refusing to delete an approved root directory", code="permission_denied")
        if not req.recursive:
            if any(target.iterdir()):
                raise ToolError("validation_error", f"Directory is not empty (set recursive=true): {target}")
            target.rmdir()
            removed_count = 1
        else:
            removed_count = self._safe_rmtree(target)
        if target.exists():
            raise ToolError("verification_failed", f"Directory deletion failed: {target}")
        return DeleteDirectoryOutput(
            path=str(target),
            deleted=True,
            removed_count=removed_count,
            verified=True,
        ).model_dump(mode="json")

    def _apply_patch(self, raw_args: Dict[str, Any]) -> Dict[str, Any]:
        req = ApplyPatchInput.model_validate(raw_args)
        staged_updates: List[tuple[Path, bytes, str, int]] = []
        target_paths: List[str] = []

        # Validate all edits in memory before touching disk (all-or-nothing)
        pending_texts: Dict[Path, str] = {}
        pending_counts: Dict[Path, int] = {}
        for edit in req.edits:
            target = self._guard.revalidate_before_operation(edit.path, must_exist=True)
            if not target.is_file():
                raise ToolError("validation_error", f"Patch target is not a file: {target}")
            if target not in pending_texts:
                try:
                    pending_texts[target] = target.read_bytes().decode(req.encoding)
                except (UnicodeDecodeError, LookupError) as exc:
                    raise ToolError("validation_error", f"Unable to decode {target}: {exc}") from exc
                pending_counts[target] = 0
                target_paths.append(str(target))
            cur = pending_texts[target]
            match_old = edit.old_text
            match_new = edit.new_text
            occ = cur.count(match_old)
            if occ == 0 and "\r\n" in cur and "\r\n" not in match_old:
                crlf_old = match_old.replace("\n", "\r\n")
                crlf_occ = cur.count(crlf_old)
                if crlf_occ > 0:
                    match_old = crlf_old
                    match_new = match_new.replace("\n", "\r\n")
                    occ = crlf_occ
            if occ == 0:
                raise ToolError("validation_error", f"old_text not found in {target}")
            if occ > 1 and not edit.replace_all:
                raise ToolError("validation_error", f"old_text matched {occ} locations in {target}; set replace_all=true")
            pending_texts[target] = cur.replace(match_old, match_new) if edit.replace_all else cur.replace(match_old, match_new, 1)
            pending_counts[target] += occ if edit.replace_all else 1

        checkpoint_id: Optional[str] = None
        if req.preserve_backup and target_paths:
            from sunday_worker.autonomy.checkpoints import WorkerCheckpointManager

            ckpt_mgr = WorkerCheckpointManager(approved_roots=self.approved_roots, staging_dir=self.staging_dir_arg)
            ckpt = ckpt_mgr.create_checkpoint(target_paths, label="files.apply_patch")
            checkpoint_id = ckpt["checkpoint_id"]

        total_replacements = 0
        for target, new_text in pending_texts.items():
            data = new_text.encode(req.encoding)
            expected_sha = hashlib.sha256(data).hexdigest()
            staged_updates.append((target, data, expected_sha, pending_counts[target]))
            total_replacements += pending_counts[target]

        for target, data, expected_sha, _cnt in staged_updates:
            self._guard.stage_and_atomic_write(
                target,
                data,
                overwrite=True,
                create_parents=False,
                preserve_backup=False,
                operation="apply_patch",
            )
            if compute_file_sha256(target) != expected_sha:
                raise ToolError("verification_failed", f"Patch verification failed for {target}")

        return ApplyPatchOutput(
            checkpoint_id=checkpoint_id,
            modified_files=[str(t) for t, _, _, _ in staged_updates],
            total_replacements=total_replacements,
            verified=True,
        ).model_dump(mode="json")

    def _archive(self, raw_args: Dict[str, Any]) -> Dict[str, Any]:
        req = ArchiveInput.model_validate(raw_args)
        archive_path = self._guard.revalidate_before_operation(req.archive_path, must_exist=(req.action == "extract"))
        members: List[str] = []

        if req.action == "create":
            if not req.source_paths:
                raise ToolError("validation_error", "files.archive create requires source_paths")
            if archive_path.exists() and not req.overwrite:
                raise PathSafetyError(f"Archive already exists without overwrite=true: {archive_path}", code="already_exists")
            archive_path.parent.mkdir(parents=True, exist_ok=True)
            resolved_sources = [self._guard.revalidate_before_operation(s, must_exist=True) for s in req.source_paths]
            staged = self._guard.create_staged_temp_path(suffix=".zip" if req.format == "zip" else ".tar.gz")
            try:
                if req.format == "zip":
                    with zipfile.ZipFile(staged, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                        for src in resolved_sources:
                            if src.is_dir():
                                for child in src.rglob("*"):
                                    if child.is_file():
                                        arcname = str(child.relative_to(src.parent)).replace("\\", "/")
                                        zf.write(child, arcname=arcname)
                                        members.append(arcname)
                            else:
                                zf.write(src, arcname=src.name)
                                members.append(src.name)
                else:
                    with tarfile.open(staged, "w:gz") as tf:
                        for src in resolved_sources:
                            tf.add(src, arcname=src.name)
                            members.append(src.name)
                self._guard.commit_staged_file(staged, archive_path, overwrite=req.overwrite, preserve_backup=False, operation="archive_create")
            finally:
                if staged.exists():
                    staged.unlink(missing_ok=True)
            sha = compute_file_sha256(archive_path)
            return ArchiveOutput(
                action="create",
                archive_path=str(archive_path),
                format=req.format,
                member_count=len(members),
                members=members[:200],
                sha256=sha,
                verified=archive_path.is_file(),
            ).model_dump(mode="json")

        # extract
        if not req.output_dir:
            raise ToolError("validation_error", "files.archive extract requires output_dir")
        out_dir = self._guard.revalidate_before_operation(req.output_dir, must_exist=None)
        out_dir.mkdir(parents=True, exist_ok=True)
        out_resolved = out_dir.resolve(strict=True)

        if req.format == "zip":
            with zipfile.ZipFile(archive_path, "r") as zf:
                for info in zf.infolist():
                    dest = (out_resolved / info.filename).resolve(strict=False)
                    if not dest.is_relative_to(out_resolved):
                        raise PathSafetyError(f"Zip-slip traversal blocked: {info.filename}", code="permission_denied")
                    self._guard.resolve_and_validate(dest, must_exist=None)
                for info in zf.infolist():
                    dest = (out_resolved / info.filename).resolve(strict=False)
                    if info.is_dir():
                        dest.mkdir(parents=True, exist_ok=True)
                    else:
                        if dest.exists() and not req.overwrite:
                            raise PathSafetyError(f"Refusing to overwrite existing extracted file: {dest}", code="already_exists")
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        with zf.open(info, "r") as src_f, dest.open("wb") as dst_f:
                            shutil.copyfileobj(src_f, dst_f)
                        members.append(info.filename)
        else:
            with tarfile.open(archive_path, "r:gz") as tf:
                safe_members = []
                for m in tf.getmembers():
                    if m.issym() or m.islnk():
                        raise PathSafetyError(f"Symlink/hardlink member blocked in archive: {m.name}", code="permission_denied")
                    dest = (out_resolved / m.name).resolve(strict=False)
                    if not dest.is_relative_to(out_resolved):
                        raise PathSafetyError(f"Tar-slip traversal blocked: {m.name}", code="permission_denied")
                    self._guard.resolve_and_validate(dest, must_exist=None)
                    safe_members.append(m)
                for m in safe_members:
                    dest = (out_resolved / m.name).resolve(strict=False)
                    if m.isdir():
                        dest.mkdir(parents=True, exist_ok=True)
                    elif m.isfile():
                        if dest.exists() and not req.overwrite:
                            raise PathSafetyError(f"Refusing to overwrite existing extracted file: {dest}", code="already_exists")
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        extracted_f = tf.extractfile(m)
                        if extracted_f is not None:
                            with extracted_f, dest.open("wb") as dst_f:
                                shutil.copyfileobj(extracted_f, dst_f)
                            members.append(m.name)
        return ArchiveOutput(
            action="extract",
            archive_path=str(archive_path),
            format=req.format,
            member_count=len(members),
            members=members[:200],
            verified=True,
        ).model_dump(mode="json")

    def _snapshot_dir(self, root: Path, pattern: str, recursive: bool) -> Dict[str, tuple[int, int]]:
        snap: Dict[str, tuple[int, int]] = {}
        it = root.rglob(pattern) if recursive else root.glob(pattern)
        for p in it:
            try:
                if self._guard.staging_dir in p.parents or p == self._guard.staging_dir:
                    continue
                if p.is_file():
                    st = p.stat()
                    snap[str(p)] = (int(st.st_mtime_ns), int(st.st_size))
            except OSError:
                continue
        return snap

    def _watch_poll(self, raw_args: Dict[str, Any]) -> Dict[str, Any]:
        req = WatchPollInput.model_validate(raw_args)
        with self._watch_lock:
            if req.action == "start":
                if not req.root_path:
                    raise ToolError("validation_error", "files.watch_poll start requires root_path")
                root = self._guard.revalidate_before_operation(req.root_path, must_exist=True)
                if not root.is_dir():
                    raise ToolError("validation_error", f"Watch root is not a directory: {root}")
                if len(self._watches) >= 32:
                    oldest = next(iter(self._watches))
                    self._watches.pop(oldest, None)
                wid = f"watch_{uuid4().hex[:10]}"
                snap = self._snapshot_dir(root, req.pattern, req.recursive)
                self._watches[wid] = {
                    "root": root,
                    "pattern": req.pattern,
                    "recursive": req.recursive,
                    "snapshot": snap,
                }
                return WatchPollOutput(
                    watch_id=wid,
                    root_path=str(root),
                    tracked_count=len(snap),
                    active=True,
                ).model_dump(mode="json")

            if not req.watch_id or req.watch_id not in self._watches:
                raise ToolError("not_found", f"Watch '{req.watch_id}' not found")

            if req.action == "stop":
                entry = self._watches.pop(req.watch_id)
                return WatchPollOutput(
                    watch_id=req.watch_id,
                    root_path=str(entry["root"]),
                    tracked_count=len(entry["snapshot"]),
                    active=False,
                ).model_dump(mode="json")

            entry = self._watches[req.watch_id]
            prev = entry["snapshot"]
            cur = self._snapshot_dir(entry["root"], entry["pattern"], entry["recursive"])
            added = sorted(k for k in cur.keys() if k not in prev)
            removed = sorted(k for k in prev.keys() if k not in cur)
            modified = sorted(k for k in cur.keys() if k in prev and cur[k] != prev[k])
            entry["snapshot"] = cur
            return WatchPollOutput(
                watch_id=req.watch_id,
                root_path=str(entry["root"]),
                added=added[:200],
                modified=modified[:200],
                removed=removed[:200],
                tracked_count=len(cur),
                active=True,
            ).model_dump(mode="json")
