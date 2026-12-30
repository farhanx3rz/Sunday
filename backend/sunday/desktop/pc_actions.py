"""Unified, verified PC, file, codebase, Git, browser, and multi-step execution engine for Sunday."""

from __future__ import annotations

from datetime import datetime, timezone
import fnmatch
import logging
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import time
from typing import Any, Dict, List, Optional, Sequence
import zipfile

from sunday.core.audit import redact_secrets
from sunday.files.path_safety import (
    DEFAULT_DENIED_SYSTEM_PATHS,
    PathSafetyError,
    PathSafetyGuard,
    _is_reparse_point,
    _is_sensitive_system_path,
    check_raw_path_syntax,
)
from sunday.files.untrusted import enforce_archive_bounds
from sunday.tools.contracts import ToolError

logger = logging.getLogger("sunday.desktop.pc_actions")

_MAX_READ_BYTES = 2 * 1024 * 1024
_MAX_SCAN_DEPTH = 12
_MAX_SCAN_FILES = 5000
_MAX_SCAN_SECONDS = 10.0
_MAX_ZIP_ENTRIES = 1024
_MAX_ZIP_BYTES = 50 * 1024 * 1024
_MAX_CMD_OUTPUT_BYTES = 65536

_ALLOWED_SUBPROCESS_ENV_KEYS = frozenset({
    "PATH",
    "PATHEXT",
    "SYSTEMROOT",
    "WINDIR",
    "COMSPEC",
    "TEMP",
    "TMP",
    "TMPDIR",
    "HOME",
    "USERPROFILE",
    "HOMEDRIVE",
    "HOMEPATH",
    "SYSTEMDRIVE",
    "COMPUTERNAME",
    "USERNAME",
    "OS",
    "PROCESSOR_ARCHITECTURE",
    "NUMBER_OF_PROCESSORS",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "TERM",
    "TZ",
    "PYTHONIOENCODING",
    "PYTHONUTF8",
    "VIRTUAL_ENV",
    "CONDA_PREFIX",
    "PYTHONPATH",
})


def _build_safe_subprocess_env() -> Dict[str, str]:
    """Build a strict allowlist environment for subprocesses (never inherit backend secrets)."""
    return {k: v for k, v in os.environ.items() if k.upper() in _ALLOWED_SUBPROCESS_ENV_KEYS}


def _resolve_pc_approved_roots(
    *,
    approved_roots: Optional[Sequence[str | Path]] = None,
    base_dir: Optional[str] = None,
) -> List[str]:
    if approved_roots is not None:
        roots = [str(r) for r in approved_roots if str(r).strip()]
        if not roots:
            raise PathSafetyError("At least one approved root must be configured", code="permission_denied")
        return roots

    roots: List[str] = []
    try:
        from sunday.core.config import settings

        roots.extend(str(r) for r in (getattr(settings, "restricted_roots", None) or []) if str(r).strip())
    except Exception as exc:
        logger.debug("Could not read settings.restricted_roots: %r", exc)

    raw_env = os.environ.get("SUNDAY_RESTRICTED_ROOTS", "").strip()
    if raw_env:
        roots.extend(p.strip() for p in raw_env.split(os.pathsep) if p.strip())

    explicit_restricted = bool(roots)
    if not roots:
        home = Path(os.path.expanduser("~")).resolve()
        roots.extend([
            str(_REPO_ROOT),
            str(home / "Desktop"),
            str(home / "Documents"),
            str(home / "Downloads"),
        ])

    if base_dir:
        base_p = Path(base_dir).resolve(strict=False)
        if not _is_protected_root(base_p) and not _is_sensitive_system_path(base_p, DEFAULT_DENIED_SYSTEM_PATHS):
            if not explicit_restricted or any(
                base_p == Path(r).resolve(strict=False) or base_p.is_relative_to(Path(r).resolve(strict=False))
                for r in roots
            ):
                base_s = str(base_p)
                if base_s not in roots:
                    roots.append(base_s)

    return roots


def _guard_pc_path(
    path_expr: str,
    *,
    base_dir: Optional[str] = None,
    approved_roots: Optional[Sequence[str | Path]] = None,
    must_exist: Optional[bool] = None,
) -> Path:
    raw = str(path_expr or "").strip().strip('"').strip("'")
    if not raw:
        raise PathSafetyError("Empty filesystem path rejected", code="validation_error")
    resolved_candidate = resolve_user_path(raw, base_dir=base_dir)
    roots = _resolve_pc_approved_roots(approved_roots=approved_roots, base_dir=base_dir)
    guard = PathSafetyGuard(roots)
    # Check raw syntax on original non-alias input if it looks like a raw path, then validate resolved candidate
    if raw.startswith(("\\\\", "//")) or ":" in raw[2:]:
        check_raw_path_syntax(raw)
    return guard.resolve_and_validate(str(resolved_candidate), must_exist=must_exist)


_REPO_ROOT = Path(__file__).resolve().parents[3]
_SKIP_SCAN_DIRS = frozenset({
    ".git",
    "node_modules",
    "target",
    "__pycache__",
    "dist",
    "build",
    ".venv",
    "venv",
    ".pytest_cache",
})
_SAFE_GIT_SUBCOMMANDS = frozenset({"status", "branch", "log", "diff", "rev-parse", "show"})
_DANGEROUS_SHELL_RE = re.compile(
    r"(?:"
    r"\brm\s+-[a-z]*[rf][a-z]*\s+(?:/|c:\\|c:/|~|\$home|%userprofile%)|"
    r"\bformat\s+[a-z]:|"
    r"\bshutdown\b|\brestart-computer\b|\bstop-computer\b|"
    r"\bmkfs\b|\bdiskpart\b|\bbcdedit\b|"
    r"\bdel\s+/[sqf]+\s+(?:c:\\|\*\.\*)|"
    r"\brd\s+/s\s+/q\s+c:\\"
    r")",
    re.IGNORECASE,
)


def _alias_roots(base_dir: Optional[str] = None) -> Dict[str, Path]:
    home = Path(os.path.expanduser("~")).resolve()
    base = Path(base_dir).resolve() if base_dir else _REPO_ROOT
    return {
        "home": home,
        "desktop": home / "Desktop",
        "downloads": home / "Downloads",
        "download": home / "Downloads",
        "documents": home / "Documents",
        "my documents": home / "Documents",
        "pictures": home / "Pictures",
        "videos": home / "Videos",
        "music": home / "Music",
        "sunday": _REPO_ROOT,
        "repo": _REPO_ROOT,
        "workspace": base,
        "codebase": _REPO_ROOT,
    }


def resolve_user_path(path_expr: str, base_dir: Optional[str] = None) -> Path:
    """Resolve natural folder aliases ('Desktop/foo', 'Downloads', '~', relative, or absolute) safely."""
    raw = str(path_expr or "").strip().strip('"').strip("'")
    aliases = _alias_roots(base_dir)
    if not raw or raw.lower() in {".", "here", "current"}:
        return Path(base_dir).resolve() if base_dir else _REPO_ROOT

    low = raw.lower()
    if low in aliases:
        return aliases[low]

    # Prefix alias like "Desktop/reports/out.txt" or "downloads\a.csv"
    m_pref = re.match(r"^([a-z ]+?)[/\\](.+)$", raw, re.IGNORECASE)
    if m_pref:
        head = m_pref.group(1).strip().lower()
        tail = m_pref.group(2).strip()
        if head in aliases:
            return (aliases[head] / tail).resolve()

    if raw.startswith("~"):
        return Path(os.path.expanduser(raw)).resolve()

    candidate = Path(raw)
    if candidate.is_absolute():
        return candidate.resolve()
    anchor = Path(base_dir).resolve() if base_dir else _REPO_ROOT
    return (anchor / candidate).resolve()


def _is_protected_root(target: Path) -> bool:
    res = target.resolve()
    home = Path(os.path.expanduser("~")).resolve()
    sys_dirs = [
        Path(r"C:\Windows").resolve(),
        Path(r"C:\Program Files").resolve(),
        Path(r"C:\Program Files (x86)").resolve(),
    ]
    protected = {
        res.anchor and Path(res.anchor).resolve(),
        home,
        Path(r"C:\Users").resolve(),
        *sys_dirs,
    }
    if res in protected:
        return True
    return any(res.is_relative_to(sd) for sd in sys_dirs)


def create_dir(
    path: str,
    base_dir: Optional[str] = None,
    *,
    approved_roots: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    target = _guard_pc_path(path, base_dir=base_dir, approved_roots=approved_roots, must_exist=None)
    target.mkdir(parents=True, exist_ok=True)
    ok = target.is_dir()
    return {"ok": ok, "verified": ok, "path": str(target), "summary": f"Created folder {target.name}."}


def write_file(
    path: str,
    content: str = "",
    *,
    append: bool = False,
    base_dir: Optional[str] = None,
    approved_roots: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    roots = _resolve_pc_approved_roots(approved_roots=approved_roots, base_dir=base_dir)
    guard = PathSafetyGuard(roots)
    target = _guard_pc_path(path, base_dir=base_dir, approved_roots=roots, must_exist=None)
    target.parent.mkdir(parents=True, exist_ok=True)
    if append and target.exists():
        existing_bytes = target.read_bytes()
        needs_sep = bool(existing_bytes) and not existing_bytes.endswith(b"\n") and bool(content)
        payload_bytes = existing_bytes + (b"\n" if needs_sep else b"") + content.encode("utf-8")
        guard.stage_and_atomic_write(target, payload_bytes, overwrite=True)
    else:
        guard.stage_and_atomic_write(target, content.encode("utf-8"), overwrite=True)
    verified = target.is_file()
    if verified and content and len(content) <= _MAX_READ_BYTES:
        if append:
            size = target.stat().st_size
            with target.open("rb") as fh:
                if size > _MAX_READ_BYTES:
                    fh.seek(size - _MAX_READ_BYTES)
                tail_text = fh.read(_MAX_READ_BYTES).decode("utf-8", errors="replace")
            verified = content in tail_text
        else:
            actual = target.read_bytes()[:_MAX_READ_BYTES].decode("utf-8", errors="replace")
            verified = content in actual
    return {
        "ok": verified,
        "verified": verified,
        "path": str(target),
        "bytes": target.stat().st_size if target.is_file() else 0,
        "summary": f"{'Updated' if append else 'Wrote'} {target.name}.",
    }


def read_file(
    path: str,
    *,
    max_chars: int = 4000,
    base_dir: Optional[str] = None,
    approved_roots: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    target = _guard_pc_path(path, base_dir=base_dir, approved_roots=approved_roots, must_exist=None)
    if not target.is_file():
        return {"ok": False, "verified": False, "path": str(target), "output": "", "summary": f"File not found: {target.name}."}
    max_bytes = min(_MAX_READ_BYTES, max(1024, int(max_chars) * 4))
    with target.open("rb") as fh:
        raw = fh.read(max_bytes + 1)
    truncated = len(raw) > max_bytes
    if truncated:
        raw = raw[:max_bytes]
    txt = raw.decode("utf-8", errors="replace")
    clipped = txt[:max_chars]
    return {
        "ok": True,
        "verified": True,
        "path": str(target),
        "output": clipped,
        "total_chars": len(txt),
        "truncated": truncated or len(txt) > max_chars,
        "line_count": txt.count("\n") + (1 if txt else 0),
        "summary": f"Read {target.name} ({len(clipped)} chars).",
    }


def list_dir(
    path: str = ".",
    *,
    pattern: str = "*",
    limit: int = 100,
    base_dir: Optional[str] = None,
    approved_roots: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    target = _guard_pc_path(path, base_dir=base_dir, approved_roots=approved_roots, must_exist=None)
    if not target.is_dir():
        return {"ok": False, "verified": False, "path": str(target), "items": [], "output": "", "summary": f"Directory not found: {target.name}."}
    items: List[Dict[str, Any]] = []
    for entry in sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())):
        if pattern and pattern != "*" and not fnmatch.fnmatch(entry.name.lower(), pattern.lower()):
            continue
        items.append({
            "name": entry.name,
            "is_dir": entry.is_dir(),
            "size": entry.stat().st_size if entry.is_file() else 0,
            "path": str(entry),
        })
        if len(items) >= limit:
            break
    summary_names = ", ".join(it["name"] for it in items[:6])
    return {
        "ok": True,
        "verified": True,
        "path": str(target),
        "items": items,
        "count": len(items),
        "output": "\n".join(it["name"] for it in items),
        "summary": f"Found {len(items)} items in {target.name}: {summary_names}" if items else f"{target.name} is empty.",
    }


def find_files(
    root: str = ".",
    query: str = "",
    *,
    ext: Optional[str] = None,
    max_results: int = 25,
    base_dir: Optional[str] = None,
    approved_roots: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    root_path = _guard_pc_path(root, base_dir=base_dir, approved_roots=approved_roots, must_exist=None)
    if not root_path.is_dir():
        return {"ok": False, "verified": False, "path": str(root_path), "matches": [], "output": "", "summary": f"Search root not found: {root_path}."}
    q_low = (query or "").strip().lower()
    ext_norm = (ext or "").strip().lower().lstrip(".")
    matches: List[str] = []
    scanned_files = 0
    deadline = time.monotonic() + _MAX_SCAN_SECONDS
    for cur_root, dirs, files in os.walk(root_path, followlinks=False):
        try:
            rel_depth = len(Path(cur_root).relative_to(root_path).parts)
        except ValueError:
            rel_depth = _MAX_SCAN_DEPTH
        if rel_depth >= _MAX_SCAN_DEPTH or time.monotonic() > deadline:
            dirs[:] = []
            continue
        dirs[:] = [
            d for d in dirs
            if d not in _SKIP_SCAN_DIRS and not _is_reparse_point(Path(cur_root) / d)
        ]
        for fname in files:
            scanned_files += 1
            if scanned_files > _MAX_SCAN_FILES or time.monotonic() > deadline:
                break
            if ext_norm and not fname.lower().endswith(f".{ext_norm}"):
                continue
            if q_low and q_low not in fname.lower() and not fnmatch.fnmatch(fname.lower(), q_low):
                continue
            matches.append(str(Path(cur_root) / fname))
            if len(matches) >= max_results:
                break
        if len(matches) >= max_results or scanned_files > _MAX_SCAN_FILES or time.monotonic() > deadline:
            break
    return {
        "ok": True,
        "verified": True,
        "path": matches[0] if matches else str(root_path),
        "matches": matches,
        "count": len(matches),
        "output": "\n".join(matches),
        "summary": f"Found {len(matches)} matching file(s).",
    }


def copy_file(
    src: str,
    dst: str,
    *,
    base_dir: Optional[str] = None,
    approved_roots: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    src_p = _guard_pc_path(src, base_dir=base_dir, approved_roots=approved_roots, must_exist=None)
    dst_p = _guard_pc_path(dst, base_dir=base_dir, approved_roots=approved_roots, must_exist=None)
    if not src_p.exists():
        return {"ok": False, "verified": False, "path": str(src_p), "summary": f"Source not found: {src_p.name}."}
    if src_p.is_dir():
        if dst_p.exists():
            dst_p = _guard_pc_path(str(dst_p / src_p.name), base_dir=base_dir, approved_roots=approved_roots, must_exist=None)
        shutil.copytree(src_p, dst_p, dirs_exist_ok=True)
        verified = dst_p.is_dir()
    else:
        if dst_p.is_dir():
            dst_p = _guard_pc_path(str(dst_p / src_p.name), base_dir=base_dir, approved_roots=approved_roots, must_exist=None)
        dst_p.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src_p, dst_p)
        verified = dst_p.is_file()
    return {"ok": verified, "verified": verified, "path": str(dst_p), "summary": f"Copied {src_p.name} to {dst_p}."}


def move_file(
    src: str,
    dst: str,
    *,
    base_dir: Optional[str] = None,
    approved_roots: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    src_p = _guard_pc_path(src, base_dir=base_dir, approved_roots=approved_roots, must_exist=None)
    dst_p = _guard_pc_path(dst, base_dir=base_dir, approved_roots=approved_roots, must_exist=None)
    if not src_p.exists():
        return {"ok": False, "verified": False, "path": str(src_p), "summary": f"Source not found: {src_p.name}."}
    if dst_p.is_dir():
        dst_p = _guard_pc_path(str(dst_p / src_p.name), base_dir=base_dir, approved_roots=approved_roots, must_exist=None)
    dst_p.parent.mkdir(parents=True, exist_ok=True)
    final_path = Path(shutil.move(str(src_p), str(dst_p)))
    verified = final_path.exists() and not src_p.exists()
    return {"ok": verified, "verified": verified, "path": str(final_path), "summary": f"Moved {src_p.name} to {final_path}."}


def rename_path(
    src: str,
    new_name: str,
    *,
    base_dir: Optional[str] = None,
    approved_roots: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    src_p = _guard_pc_path(src, base_dir=base_dir, approved_roots=approved_roots, must_exist=None)
    if not src_p.exists():
        return {"ok": False, "verified": False, "path": str(src_p), "summary": f"Not found: {src_p.name}."}
    clean_name = Path(str(new_name or "").strip()).name
    if not clean_name or any(ch in str(new_name or "") for ch in ("/", "\\", ":", "\x00")) or clean_name in {".", ".."}:
        return {"ok": False, "verified": False, "path": str(src_p), "summary": "Invalid new name."}
    dst_p = _guard_pc_path(str(src_p.parent / clean_name), base_dir=base_dir, approved_roots=approved_roots, must_exist=None)
    src_p.rename(dst_p)
    verified = dst_p.exists() and (src_p == dst_p or not src_p.exists())
    return {"ok": verified, "verified": verified, "path": str(dst_p), "summary": f"Renamed {src_p.name} to {clean_name}."}


def delete_path(
    path: str,
    *,
    base_dir: Optional[str] = None,
    approved_roots: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    target = _guard_pc_path(path, base_dir=base_dir, approved_roots=approved_roots, must_exist=None)
    if _is_protected_root(target):
        return {"ok": False, "verified": False, "path": str(target), "summary": f"Refused deleting protected path {target}."}
    if not target.exists():
        return {"ok": False, "verified": False, "path": str(target), "summary": f"Not found: {target.name}."}
    if target.is_dir():
        shutil.rmtree(target)
    else:
        target.unlink()
    verified = not target.exists()
    return {"ok": verified, "verified": verified, "path": str(target), "summary": f"Deleted {target.name}."}


def zip_path(
    src: str,
    dst_zip: Optional[str] = None,
    *,
    base_dir: Optional[str] = None,
    approved_roots: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    src_p = _guard_pc_path(src, base_dir=base_dir, approved_roots=approved_roots, must_exist=None)
    if not src_p.exists():
        return {"ok": False, "verified": False, "path": str(src_p), "summary": f"Not found: {src_p.name}."}
    zip_p = _guard_pc_path(dst_zip, base_dir=base_dir, approved_roots=approved_roots, must_exist=None) if dst_zip else _guard_pc_path(str(src_p.with_suffix(".zip")), base_dir=base_dir, approved_roots=approved_roots, must_exist=None)
    if zip_p.suffix.lower() != ".zip":
        zip_p = zip_p.with_suffix(".zip")
    zip_p.parent.mkdir(parents=True, exist_ok=True)
    entry_count = 0
    total_bytes = 0
    with zipfile.ZipFile(zip_p, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        if src_p.is_file():
            if src_p.stat().st_size > _MAX_ZIP_BYTES:
                return {"ok": False, "verified": False, "path": str(zip_p), "summary": "Source exceeds max archive size."}
            zf.write(src_p, arcname=src_p.name)
        else:
            for item in src_p.rglob("*"):
                if item.is_file() and not _is_reparse_point(item):
                    entry_count += 1
                    total_bytes += item.stat().st_size
                    if entry_count > _MAX_ZIP_ENTRIES or total_bytes > _MAX_ZIP_BYTES:
                        return {"ok": False, "verified": False, "path": str(zip_p), "summary": "Archive bounds exceeded."}
                    zf.write(item, arcname=str(item.relative_to(src_p.parent)))
    verified = zip_p.is_file() and zipfile.is_zipfile(zip_p)
    return {"ok": verified, "verified": verified, "path": str(zip_p), "summary": f"Created archive {zip_p.name}."}


def unzip_path(
    src_zip: str,
    dst_dir: Optional[str] = None,
    *,
    base_dir: Optional[str] = None,
    approved_roots: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    zip_p = _guard_pc_path(src_zip, base_dir=base_dir, approved_roots=approved_roots, must_exist=None)
    if not zip_p.is_file():
        return {"ok": False, "verified": False, "path": str(zip_p), "summary": f"Archive not found: {zip_p.name}."}
    out_dir = _guard_pc_path(dst_dir, base_dir=base_dir, approved_roots=approved_roots, must_exist=None) if dst_dir else _guard_pc_path(str(zip_p.parent / zip_p.stem), base_dir=base_dir, approved_roots=approved_roots, must_exist=None)
    out_dir.mkdir(parents=True, exist_ok=True)
    out_root = out_dir.resolve()
    total_uncompressed = 0
    with zipfile.ZipFile(zip_p, "r") as zf:
        infos = zf.infolist()
        if len(infos) > _MAX_ZIP_ENTRIES:
            return {"ok": False, "verified": False, "path": str(out_dir), "summary": "Archive exceeds max entry count."}
        for info in infos:
            mode = info.external_attr >> 16
            if stat.S_ISLNK(mode):
                return {"ok": False, "verified": False, "path": str(out_dir), "summary": f"Refused symlink entry in zip: {info.filename}"}
            dest = (out_root / info.filename).resolve()
            if not dest.is_relative_to(out_root):
                return {"ok": False, "verified": False, "path": str(out_dir), "summary": f"Refused unsafe zip entry path: {info.filename}"}
            total_uncompressed += max(0, int(info.file_size))
        enforce_archive_bounds(
            zf,
            max_entries=_MAX_ZIP_ENTRIES,
            max_uncompressed_bytes=_MAX_ZIP_BYTES,
        )
        for info in infos:
            dest = (out_root / info.filename).resolve()
            if info.is_dir():
                dest.mkdir(parents=True, exist_ok=True)
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            written = 0
            with zf.open(info, "r") as src_f, open(dest, "wb") as dst_f:
                while True:
                    chunk = src_f.read(65536)
                    if not chunk:
                        break
                    written += len(chunk)
                    if written > _MAX_ZIP_BYTES:
                        raise ValueError("Archive entry exceeds maximum uncompressed size")
                    dst_f.write(chunk)
    verified = out_dir.is_dir() and any(out_dir.iterdir())
    return {"ok": verified, "verified": verified, "path": str(out_dir), "summary": f"Extracted {zip_p.name} to {out_dir.name}."}


def file_info(
    path: str,
    *,
    base_dir: Optional[str] = None,
    approved_roots: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    target = _guard_pc_path(path, base_dir=base_dir, approved_roots=approved_roots, must_exist=None)
    if not target.exists():
        return {"ok": False, "verified": False, "path": str(target), "summary": f"Not found: {target.name}."}
    st = target.stat()
    lines = 0
    if target.is_file() and st.st_size <= 2_000_000:
        try:
            txt = target.read_text(encoding="utf-8", errors="replace")
            lines = txt.count("\n") + (1 if txt else 0)
        except Exception as exc:
            logger.debug("Ignored error in file_info: %s", exc)
    mtime = datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).isoformat()
    info_str = f"{target.name}: {st.st_size} bytes, {lines} lines, modified {mtime}"
    return {
        "ok": True,
        "verified": True,
        "path": str(target),
        "size_bytes": int(st.st_size),
        "lines": lines,
        "is_dir": target.is_dir(),
        "modified_iso": mtime,
        "output": info_str,
        "summary": info_str,
    }


def grep_code(
    query: str,
    root: Optional[str] = None,
    *,
    glob_pattern: Optional[str] = None,
    max_matches: int = 30,
    base_dir: Optional[str] = None,
    approved_roots: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    needle = str(query or "").strip()
    if not needle:
        return {"ok": False, "verified": False, "matches": [], "output": "", "summary": "Empty search query."}
    root_path = _guard_pc_path(root or ".", base_dir=base_dir, approved_roots=approved_roots, must_exist=None)
    if not root_path.exists():
        return {"ok": False, "verified": False, "matches": [], "output": "", "summary": f"Codebase path not found: {root_path}."}

    matches: List[Dict[str, Any]] = []
    needle_low = needle.lower()
    scanned_files = 0
    deadline = time.monotonic() + _MAX_SCAN_SECONDS

    def _scan_file(fpath: Path) -> None:
        if len(matches) >= max_matches or fpath.stat().st_size > 1_500_000:
            return
        if glob_pattern and not fnmatch.fnmatch(fpath.name.lower(), glob_pattern.lower()):
            return
        try:
            with fpath.open("r", encoding="utf-8", errors="ignore") as fh:
                for line_no, line in enumerate(fh, start=1):
                    if needle_low in line.lower():
                        matches.append({
                            "file": str(fpath),
                            "line": line_no,
                            "text": line.strip()[:180],
                        })
                        if len(matches) >= max_matches:
                            break
        except Exception as exc:
            logger.debug("Ignored error in _scan_file: %s", exc)

    if root_path.is_file():
        _scan_file(root_path)
    else:
        for cur_root, dirs, files in os.walk(root_path, followlinks=False):
            try:
                rel_depth = len(Path(cur_root).relative_to(root_path).parts)
            except ValueError:
                rel_depth = _MAX_SCAN_DEPTH
            if rel_depth >= _MAX_SCAN_DEPTH or time.monotonic() > deadline:
                dirs[:] = []
                continue
            dirs[:] = [
                d for d in dirs
                if d not in _SKIP_SCAN_DIRS and not _is_reparse_point(Path(cur_root) / d)
            ]
            for fname in files:
                scanned_files += 1
                if scanned_files > _MAX_SCAN_FILES or time.monotonic() > deadline:
                    break
                _scan_file(Path(cur_root) / fname)
                if len(matches) >= max_matches:
                    break
            if len(matches) >= max_matches or scanned_files > _MAX_SCAN_FILES or time.monotonic() > deadline:
                break

    formatted = "\n".join(f"{m['file']}:{m['line']}: {m['text']}" for m in matches)
    return {
        "ok": True,
        "verified": True,
        "path": matches[0]["file"] if matches else str(root_path),
        "matches": matches,
        "count": len(matches),
        "output": formatted,
        "summary": f"Found {len(matches)} code match(es) for {needle}.",
    }


def git_command(
    subcommand: str = "status",
    repo_path: Optional[str] = None,
    *,
    base_dir: Optional[str] = None,
    approved_roots: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    raw = str(subcommand or "status").strip()
    parts = [p for p in raw.split() if p]
    if not parts:
        parts = ["status"]
    verb = parts[0].lower()
    if verb not in _SAFE_GIT_SUBCOMMANDS:
        return {"ok": False, "verified": False, "output": "", "summary": f"Git subcommand '{verb}' is not allowed."}
    cwd = _guard_pc_path(repo_path or ".", base_dir=base_dir or str(_REPO_ROOT), approved_roots=approved_roots, must_exist=None)
    if verb == "status" and len(parts) == 1:
        parts.append("--short")
    elif verb == "log" and not any(p.startswith("-n") for p in parts):
        parts.extend(["-n", "5", "--oneline"])
    elif verb == "branch" and len(parts) == 1:
        parts.append("--show-current")
    creation = 0x08000000 if os.name == "nt" else 0
    proc = subprocess.run(
        ["git", *parts],
        cwd=str(cwd),
        env=_build_safe_subprocess_env(),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=10,
        creationflags=creation,
    )
    out = redact_secrets(((proc.stdout or proc.stderr or "").strip())[:_MAX_CMD_OUTPUT_BYTES])
    ok = proc.returncode == 0
    first_line = out.splitlines()[0] if out else "clean"
    return {
        "ok": ok,
        "verified": ok,
        "path": str(cwd),
        "returncode": int(proc.returncode),
        "output": out,
        "summary": f"git {verb}: {first_line[:120]}",
    }


def run_safe_command(
    command: str,
    cwd: Optional[str] = None,
    *,
    timeout: int = 15,
    base_dir: Optional[str] = None,
    approved_roots: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    cmd = str(command or "").strip()
    if not cmd:
        return {"ok": False, "verified": False, "output": "", "summary": "Empty command."}
    if _DANGEROUS_SHELL_RE.search(cmd):
        return {"ok": False, "verified": False, "output": "", "summary": "Blocked potentially destructive command."}
    from sunday.core.config import is_production_env

    if is_production_env() and os.environ.get("SUNDAY_ALLOW_LOCAL_PC_COMMANDS", "0") != "1":
        return {"ok": False, "verified": False, "output": "", "summary": "Blocked local command execution in production."}
    work_dir = _guard_pc_path(cwd or ".", base_dir=base_dir or str(_REPO_ROOT), approved_roots=approved_roots, must_exist=None)
    shell_exe = ["powershell", "-NoProfile", "-Command", cmd] if os.name == "nt" else ["sh", "-c", cmd]
    creation = 0x08000000 if os.name == "nt" else 0
    proc = subprocess.run(
        shell_exe,
        cwd=str(work_dir),
        env=_build_safe_subprocess_env(),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=max(1, min(30, int(timeout))),
        creationflags=creation,
    )
    combined = redact_secrets(((proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")).strip()[:_MAX_CMD_OUTPUT_BYTES])
    ok = proc.returncode == 0
    return {
        "ok": ok,
        "verified": ok,
        "path": str(work_dir),
        "returncode": int(proc.returncode),
        "output": combined[:4000],
        "summary": (combined.splitlines()[0][:120] if combined else f"Command exited with code {proc.returncode}."),
    }


def _subst_context(value: Any, ctx: Dict[str, Any]) -> Any:
    if not isinstance(value, str):
        return value
    out = value
    if "$last_path" in out:
        out = out.replace("$last_path", str(ctx.get("last_path") or ""))
    if "$last_output" in out:
        out = out.replace("$last_output", str(ctx.get("last_output") or ""))
    return out


def execute_pc_tool(
    tool: str,
    args: Optional[Dict[str, Any]] = None,
    *,
    dry_run: bool = False,
    context: Optional[Dict[str, Any]] = None,
    base_dir: Optional[str] = None,
    approved_roots: Optional[Sequence[str | Path]] = None,
) -> Dict[str, Any]:
    """Execute one structured PC/File/Codebase/Git/Browser/UIA tool call with verification."""
    t0 = time.perf_counter()
    ctx = context or {}
    t_name = re.sub(r"\s+", "_", (tool or "").strip().lower())
    raw_args = {k: _subst_context(v, ctx) for k, v in dict(args or {}).items()}
    base_dir = base_dir or raw_args.get("base_dir") or ctx.get("base_dir")
    eff_roots = approved_roots if approved_roots is not None else ctx.get("approved_roots")

    def _ret(payload: Dict[str, Any]) -> Dict[str, Any]:
        payload.setdefault("handled_fast", True)
        payload.setdefault("action", t_name)
        payload.setdefault("latency_ms", round((time.perf_counter() - t0) * 1000.0, 2))
        return payload

    if dry_run and t_name in {"read_file", "list_dir", "find_files", "grep_code", "file_info", "create_dir", "write_file", "append_file", "copy_file", "move_file", "rename_path", "delete_path", "zip_path", "unzip_path", "run_command", "git_command"}:
        validated: List[str] = ["arguments"]
        try:
            if t_name in {"read_file", "list_dir", "find_files", "grep_code", "file_info"}:
                p_arg = str(raw_args.get("path") or raw_args.get("root") or raw_args.get("arg") or ".").strip()
                target_p = _guard_pc_path(p_arg, base_dir=base_dir, approved_roots=eff_roots, must_exist=None)
                validated.append("path_safety")
                return _ret({"ok": True, "verified": False, "executed": False, "dry_run": True, "validated": validated, "path": str(target_p), "summary": f"Dry-run validated {t_name} (not executed)."})
            if t_name in {"create_dir", "write_file", "append_file", "delete_path"}:
                p_arg = str(raw_args.get("path") or raw_args.get("arg") or "").strip()
                target_p = _guard_pc_path(p_arg, base_dir=base_dir, approved_roots=eff_roots, must_exist=(True if t_name == "delete_path" else None))
                if t_name == "delete_path" and _is_protected_root(target_p):
                    return _ret({"ok": False, "verified": False, "executed": False, "dry_run": True, "path": str(target_p), "summary": f"Refused deleting protected path {target_p}."})
                validated.append("path_safety")
                return _ret({"ok": True, "verified": False, "executed": False, "dry_run": True, "validated": validated, "path": str(target_p), "summary": f"Dry-run validated {t_name} (not executed)."})
            if t_name in {"copy_file", "move_file"}:
                src_p = _guard_pc_path(str(raw_args.get("src") or raw_args.get("source_path") or raw_args.get("arg") or ""), base_dir=base_dir, approved_roots=eff_roots, must_exist=True)
                dst_p = _guard_pc_path(str(raw_args.get("dst") or raw_args.get("destination_path") or raw_args.get("extra") or ""), base_dir=base_dir, approved_roots=eff_roots, must_exist=None)
                validated.extend(["source_path_safety", "destination_path_safety"])
                return _ret({"ok": True, "verified": False, "executed": False, "dry_run": True, "validated": validated, "path": str(dst_p), "source_path": str(src_p), "summary": f"Dry-run validated {t_name} (not executed)."})
            if t_name == "rename_path":
                src_p = _guard_pc_path(str(raw_args.get("src") or raw_args.get("path") or raw_args.get("arg") or ""), base_dir=base_dir, approved_roots=eff_roots, must_exist=True)
                new_n = str(raw_args.get("new_name") or raw_args.get("extra") or "").strip()
                if not new_n or any(ch in new_n for ch in ("/", "\\", ":", "\x00")) or new_n in {".", ".."}:
                    return _ret({"ok": False, "verified": False, "executed": False, "dry_run": True, "path": str(src_p), "summary": "Invalid or unsafe new_name."})
                dst_p = _guard_pc_path(str(src_p.parent / new_n), base_dir=base_dir, approved_roots=eff_roots, must_exist=None)
                validated.extend(["source_path_safety", "destination_path_safety"])
                return _ret({"ok": True, "verified": False, "executed": False, "dry_run": True, "validated": validated, "path": str(dst_p), "summary": "Dry-run validated rename_path (not executed)."})
            if t_name == "zip_path":
                src_p = _guard_pc_path(str(raw_args.get("src") or raw_args.get("path") or raw_args.get("arg") or ""), base_dir=base_dir, approved_roots=eff_roots, must_exist=True)
                dst_raw = raw_args.get("dst_zip") or raw_args.get("extra")
                zip_p = _guard_pc_path(str(dst_raw), base_dir=base_dir, approved_roots=eff_roots, must_exist=None) if dst_raw else _guard_pc_path(str(src_p.with_suffix(".zip")), base_dir=base_dir, approved_roots=eff_roots, must_exist=None)
                validated.extend(["source_path_safety", "archive_path_safety"])
                return _ret({"ok": True, "verified": False, "executed": False, "dry_run": True, "validated": validated, "path": str(zip_p), "summary": "Dry-run validated zip_path (not executed)."})
            if t_name == "unzip_path":
                zip_p = _guard_pc_path(str(raw_args.get("src_zip") or raw_args.get("path") or raw_args.get("arg") or ""), base_dir=base_dir, approved_roots=eff_roots, must_exist=True)
                dst_raw = raw_args.get("dst_dir") or raw_args.get("extra")
                out_p = _guard_pc_path(str(dst_raw), base_dir=base_dir, approved_roots=eff_roots, must_exist=None) if dst_raw else _guard_pc_path(str(zip_p.parent / zip_p.stem), base_dir=base_dir, approved_roots=eff_roots, must_exist=None)
                with zipfile.ZipFile(zip_p, "r") as zf:
                    enforce_archive_bounds(zf, max_entries=_MAX_ZIP_ENTRIES, max_uncompressed_bytes=_MAX_ZIP_BYTES)
                    for info in zf.infolist():
                        if stat.S_ISLNK(info.external_attr >> 16):
                            return _ret({"ok": False, "verified": False, "executed": False, "dry_run": True, "path": str(out_p), "summary": f"Refused symlink entry in zip: {info.filename}"})
                validated.extend(["archive_path_safety", "destination_path_safety", "archive_bounds"])
                return _ret({"ok": True, "verified": False, "executed": False, "dry_run": True, "validated": validated, "path": str(out_p), "summary": "Dry-run validated unzip_path (not executed)."})
            if t_name == "run_command":
                cmd_s = str(raw_args.get("command") or raw_args.get("arg") or "").strip()
                if not cmd_s:
                    return _ret({"ok": False, "verified": False, "executed": False, "dry_run": True, "summary": "Empty command."})
                if _DANGEROUS_SHELL_RE.search(cmd_s):
                    return _ret({"ok": False, "verified": False, "executed": False, "dry_run": True, "summary": "Blocked potentially destructive command."})
                cwd_p = _guard_pc_path(str(raw_args.get("cwd") or "."), base_dir=base_dir or str(_REPO_ROOT), approved_roots=eff_roots, must_exist=True)
                validated.extend(["command_safety", "cwd_path_safety"])
                return _ret({"ok": True, "verified": False, "executed": False, "dry_run": True, "validated": validated, "path": str(cwd_p), "summary": "Dry-run validated run_command (not executed)."})
            if t_name == "git_command":
                sub_s = str(raw_args.get("subcommand") or raw_args.get("arg") or "status").strip()
                verb = (sub_s.split() or ["status"])[0].lower()
                if verb not in _SAFE_GIT_SUBCOMMANDS:
                    return _ret({"ok": False, "verified": False, "executed": False, "dry_run": True, "summary": f"Git subcommand '{verb}' is not allowed."})
                cwd_p = _guard_pc_path(str(raw_args.get("repo_path") or "."), base_dir=base_dir or str(_REPO_ROOT), approved_roots=eff_roots, must_exist=True)
                validated.extend(["git_subcommand", "repo_path_safety"])
                return _ret({"ok": True, "verified": False, "executed": False, "dry_run": True, "validated": validated, "path": str(cwd_p), "summary": "Dry-run validated git_command (not executed)."})
        except (PathSafetyError, ToolError) as exc:
            return _ret({"ok": False, "verified": False, "executed": False, "dry_run": True, "error_code": exc.detail.code, "summary": exc.detail.message})
        except zipfile.BadZipFile:
            return _ret({"ok": False, "verified": False, "executed": False, "dry_run": True, "error_code": "malformed_document", "summary": "Invalid or corrupted zip archive."})

    try:
        if t_name == "create_dir":
            return _ret(create_dir(str(raw_args.get("path") or raw_args.get("arg") or ""), base_dir=base_dir, approved_roots=eff_roots))
        if t_name in {"write_file", "append_file"}:
            return _ret(write_file(
                str(raw_args.get("path") or raw_args.get("arg") or ""),
                str(raw_args.get("content") if "content" in raw_args else raw_args.get("extra") or ""),
                append=(t_name == "append_file" or bool(raw_args.get("append", False))),
                base_dir=base_dir,
                approved_roots=eff_roots,
            ))
        if t_name == "read_file":
            return _ret(read_file(
                str(raw_args.get("path") or raw_args.get("arg") or ""),
                max_chars=int(raw_args.get("max_chars", 4000)),
                base_dir=base_dir,
                approved_roots=eff_roots,
            ))
        if t_name == "list_dir":
            return _ret(list_dir(
                str(raw_args.get("path") or raw_args.get("arg") or "."),
                pattern=str(raw_args.get("pattern") or "*"),
                limit=int(raw_args.get("limit", 100)),
                base_dir=base_dir,
                approved_roots=eff_roots,
            ))
        if t_name == "find_files":
            return _ret(find_files(
                str(raw_args.get("root") or raw_args.get("path") or "."),
                query=str(raw_args.get("query") or raw_args.get("arg") or ""),
                ext=raw_args.get("ext"),
                max_results=int(raw_args.get("max_results", 25)),
                base_dir=base_dir,
                approved_roots=eff_roots,
            ))
        if t_name == "copy_file":
            return _ret(copy_file(
                str(raw_args.get("src") or raw_args.get("source_path") or raw_args.get("arg") or ""),
                str(raw_args.get("dst") or raw_args.get("destination_path") or raw_args.get("extra") or ""),
                base_dir=base_dir,
                approved_roots=eff_roots,
            ))
        if t_name == "move_file":
            return _ret(move_file(
                str(raw_args.get("src") or raw_args.get("source_path") or raw_args.get("arg") or ""),
                str(raw_args.get("dst") or raw_args.get("destination_path") or raw_args.get("extra") or ""),
                base_dir=base_dir,
                approved_roots=eff_roots,
            ))
        if t_name == "rename_path":
            return _ret(rename_path(
                str(raw_args.get("src") or raw_args.get("path") or raw_args.get("arg") or ""),
                str(raw_args.get("new_name") or raw_args.get("extra") or ""),
                base_dir=base_dir,
                approved_roots=eff_roots,
            ))
        if t_name == "delete_path":
            return _ret(delete_path(str(raw_args.get("path") or raw_args.get("arg") or ""), base_dir=base_dir, approved_roots=eff_roots))
        if t_name == "zip_path":
            return _ret(zip_path(
                str(raw_args.get("src") or raw_args.get("path") or raw_args.get("arg") or ""),
                raw_args.get("dst_zip") or raw_args.get("extra") or None,
                base_dir=base_dir,
                approved_roots=eff_roots,
            ))
        if t_name == "unzip_path":
            return _ret(unzip_path(
                str(raw_args.get("src_zip") or raw_args.get("path") or raw_args.get("arg") or ""),
                raw_args.get("dst_dir") or raw_args.get("extra") or None,
                base_dir=base_dir,
                approved_roots=eff_roots,
            ))
        if t_name == "file_info":
            return _ret(file_info(str(raw_args.get("path") or raw_args.get("arg") or ""), base_dir=base_dir, approved_roots=eff_roots))
        if t_name == "grep_code":
            return _ret(grep_code(
                str(raw_args.get("query") or raw_args.get("arg") or ""),
                raw_args.get("root") or None,
                glob_pattern=raw_args.get("glob") or raw_args.get("extra") or None,
                max_matches=int(raw_args.get("max_matches", 30)),
                base_dir=base_dir,
                approved_roots=eff_roots,
            ))
        if t_name == "git_command":
            return _ret(git_command(
                str(raw_args.get("subcommand") or raw_args.get("arg") or "status"),
                raw_args.get("repo_path") or None,
                base_dir=base_dir,
                approved_roots=eff_roots,
            ))
        if t_name == "run_command":
            return _ret(run_safe_command(
                str(raw_args.get("command") or raw_args.get("arg") or ""),
                cwd=raw_args.get("cwd") or None,
                timeout=int(raw_args.get("timeout", 15)),
                base_dir=base_dir,
                approved_roots=eff_roots,
            ))
    except (PathSafetyError, ToolError) as exc:
        return _ret({
            "ok": False,
            "verified": False,
            "denied": True,
            "error_code": exc.detail.code,
            "summary": f"Denied: {exc.detail.message}",
        })

    # Delegate GUI / Browser / Clipboard / OS commands back through fast_actor
    from sunday.desktop import fast_actor

    val = str(raw_args.get("arg") or raw_args.get("target") or raw_args.get("text") or "").strip()
    ext = str(raw_args.get("extra") or "").strip().lower()
    if t_name == "set_clipboard":
        text_val = str(raw_args.get("text") or raw_args.get("content") or val)
        if not dry_run:
            fast_actor.set_clipboard_text(text_val)
        return _ret({"ok": True, "verified": True, "output": text_val, "summary": f"Copied text to clipboard."})
    if t_name == "get_clipboard":
        clip = fast_actor.get_clipboard_text() if not dry_run else ""
        return _ret({"ok": True, "verified": True, "output": clip, "summary": clip or "Clipboard is empty."})
    if t_name == "wait":
        try:
            secs = float(raw_args.get("seconds") or val or 0.5)
        except ValueError:
            secs = 0.5
        secs = min(3.0, max(0.05, secs))
        if not dry_run:
            time.sleep(secs)
        return _ret({"ok": True, "verified": True, "summary": f"Waited {secs:.2f}s."})
    if t_name == "scroll":
        dir_low = val.lower()
        if "top" in dir_low:
            scroll_cmd = "scroll to top"
        elif "bottom" in dir_low:
            scroll_cmd = "scroll to bottom"
        elif "up" in dir_low:
            scroll_cmd = "scroll up"
        else:
            scroll_cmd = "scroll down"
        res = fast_actor.execute_fast_screen_command(scroll_cmd, dry_run=dry_run)
        res["ok"] = bool(res.get("handled_fast")) and bool(res.get("ok", True))
        res["verified"] = res["ok"]
        return res

    cmd_map = {
        "open_app": f"open {val}",
        "close_app": f"close {val or 'this window'}",
        "minimize_app": f"minimize {val or 'this window'}",
        "maximize_app": f"maximize {val or 'this window'}",
        "open_website": f"navigate to {val}",
        "switch_tab": f"switch to {val} tab" if val else "switch tab",
        "close_tab": f"close {val} tab" if val else "close tab",
        "open_folder": f"open {val} folder" if val else "open Downloads",
        "click_ui": f"click {val}",
        "type_text": f"type {val}",
        "take_screenshot": "take a screenshot",
        "system_status": "system status",
        "time_now": "what time is it",
        "date_now": "what is today's date",
        "scroll_to_section": f"scroll to {val or 'comments'}",
        "page_nav": "next page" if "next" in (val or "next").lower() else "previous page",
        "go_to_page": f"go to page {val}" if val else "next page",
        "find_on_page": f"find on page {val}" if val else "",
        "zoom": "zoom in" if "in" in val.lower() else ("zoom out" if "out" in val.lower() else "reset zoom"),
        "browser_action": val,
        "open_settings": f"open {val} settings" if val else "open settings",
        "media_control": val or "play pause",
    }
    if t_name == "browser_action" and val:
        b_map = {
            "downloads": "open browser downloads",
            "history": "open browser history",
            "bookmarks": "open browser bookmarks",
            "extensions": "open browser extensions",
            "devtools": "open devtools",
            "source": "view page source",
            "hard_refresh": "hard refresh",
            "incognito": "open incognito window",
        }
        val = b_map.get(val.lower(), val)
        cmd_map["browser_action"] = val
    if t_name == "web_search" and val:
        if "youtube" in ext:
            res = fast_actor.execute_fast_screen_command(f"open YouTube and search for {val}", dry_run=dry_run)
        elif "google" in ext:
            res = fast_actor.execute_fast_screen_command(f"search Google for {val}", dry_run=dry_run)
        else:
            res = fast_actor.execute_fast_screen_command(f"search for {val}", dry_run=dry_run)
        res["ok"] = bool(res.get("handled_fast")) and bool(res.get("ok", True))
        res["verified"] = res["ok"]
        return res
    if t_name == "hotkey" and val:
        res = fast_actor.execute_fast_screen_command(val, dry_run=dry_run)
        res["ok"] = bool(res.get("handled_fast")) and bool(res.get("ok", True))
        res["verified"] = res["ok"]
        return res

    synthesized = cmd_map.get(t_name)
    if synthesized and (val or t_name in {"close_app", "minimize_app", "maximize_app", "switch_tab", "close_tab", "open_folder", "take_screenshot", "system_status", "time_now", "date_now"}):
        res = fast_actor.execute_fast_screen_command(synthesized, dry_run=dry_run)
        res["ok"] = bool(res.get("handled_fast")) and bool(res.get("ok", True))
        res["verified"] = res["ok"]
        return res

    return {"handled_fast": False, "ok": False, "verified": False, "action": "none", "target": val, "summary": ""}


def execute_multi_step_plan(
    steps: List[Dict[str, Any]],
    *,
    dry_run: bool = False,
    base_dir: Optional[str] = None,
) -> Dict[str, Any]:
    """Execute a sequential multi-step PC plan with cross-step variable passing & verification."""
    t0 = time.perf_counter()
    if not steps:
        return {"handled_fast": False, "ok": False, "verified": False, "action": "multi_step_plan", "steps": [], "summary": ""}

    ctx: Dict[str, Any] = {"base_dir": base_dir, "last_path": "", "last_output": ""}
    results: List[Dict[str, Any]] = []
    all_ok = True
    _SETTLE_TOOLS = frozenset({"open_app", "open_website", "web_search", "switch_tab", "open_folder"})
    step_list = steps[:12]
    for idx, step in enumerate(step_list):
        if not isinstance(step, dict):
            continue
        t_name = str(step.get("tool") or "").strip()
        raw_args = step.get("args") if isinstance(step.get("args"), dict) else {
            k: v for k, v in step.items() if k != "tool"
        }
        res = execute_pc_tool(t_name, raw_args, dry_run=dry_run, context=ctx)
        results.append(res)
        if res.get("path"):
            ctx["last_path"] = str(res["path"])
        if res.get("output") is not None and str(res.get("output")) != "":
            ctx["last_output"] = str(res["output"])
        if not res.get("ok") or not res.get("handled_fast"):
            all_ok = False
            break
        if not dry_run and idx + 1 < len(step_list) and t_name.lower() in _SETTLE_TOOLS:
            time.sleep(0.35)

    summaries = [str(r.get("summary") or "").rstrip(".") for r in results if r.get("summary")]
    return {
        "handled_fast": bool(results) and all_ok,
        "ok": bool(results) and all_ok,
        "verified": bool(results) and all_ok,
        "action": "multi_step_plan",
        "steps": results,
        "step_actions": [r.get("action") for r in results],
        "last_path": ctx["last_path"],
        "last_output": ctx["last_output"],
        "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        "summary": (", then ".join(summaries) + ".") if summaries else "Done.",
    }
