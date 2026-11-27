"""Quarantined browser download handling on the PC Device Worker."""

from __future__ import annotations

import hashlib
import mimetypes
from pathlib import Path
import re
from typing import Any, Dict, List
from uuid import uuid4

from sunday.browser.contracts import BrowserLocator, QuarantinedDownloadInfo
from sunday.tools.contracts import ToolError

from .actions import resolve_playwright_locator
from .dom import inspect_dom_snapshot
from .sessions import BrowserSessionManager

DANGEROUS_DOWNLOAD_EXTENSIONS = {
    ".exe", ".msi", ".bat", ".cmd", ".ps1", ".vbs", ".js", ".jse", ".wsf", ".scr", ".dll", ".hta", ".com", ".pif"
}


def _safe_filename(name: str) -> str:
    base = Path(name or "download.bin").name
    clean = re.sub(r"[^A-Za-z0-9._-]+", "_", base).strip("._")
    return clean or "download.bin"


def download_to_quarantine(
    sessions: BrowserSessionManager,
    args: Dict[str, Any],
    *,
    staging_dir: Path,
) -> Dict[str, Any]:
    session = sessions.get_session(str(args.get("session_id") or "default"))
    tab_id, page = sessions.resolve_tab(session, args.get("tab_id"))
    loc_model = BrowserLocator.model_validate(args["locator"])
    pw_loc, strat_used = resolve_playwright_locator(page, loc_model)
    timeout_ms = int(args.get("timeout_ms") or 20000)
    max_bytes = int(args.get("max_bytes") or 25 * 1024 * 1024)
    allowed_exts = {e.lower() if e.startswith(".") else f".{e.lower()}" for e in (args.get("allowed_extensions") or [])}

    dl_dir = staging_dir / "browser_downloads"
    dl_dir.mkdir(parents=True, exist_ok=True)

    try:
        with page.expect_download(timeout=timeout_ms) as dl_info:
            if pw_loc is not None:
                pw_loc.click(timeout=timeout_ms)
            else:
                page.mouse.click(float(loc_model.x), float(loc_model.y))
        download = dl_info.value
        suggested = _safe_filename(download.suggested_filename)
        ext = Path(suggested).suffix.lower()
        target_path = dl_dir / f"{uuid4().hex[:8]}_{suggested}"
        download.save_as(str(target_path))
    except Exception as exc:
        raise ToolError("download_failed", f"Download via {strat_used} failed: {exc}", retryable=True) from exc

    size_bytes = target_path.stat().st_size
    warnings: List[str] = []
    if size_bytes > max_bytes:
        target_path.unlink(missing_ok=True)
        raise ToolError(
            "download_rejected",
            f"Downloaded file '{suggested}' ({size_bytes} bytes) exceeds max_bytes ({max_bytes})",
            details={"size_bytes": size_bytes, "max_bytes": max_bytes},
        )
    if ext in DANGEROUS_DOWNLOAD_EXTENSIONS:
        target_path.unlink(missing_ok=True)
        raise ToolError(
            "download_rejected",
            f"Executable/script download extension '{ext}' blocked in quarantine",
            details={"filename": suggested, "extension": ext},
        )
    if allowed_exts and ext not in allowed_exts:
        target_path.unlink(missing_ok=True)
        raise ToolError(
            "download_rejected",
            f"Download extension '{ext}' not in allowed_extensions {sorted(allowed_exts)}",
            details={"filename": suggested, "extension": ext},
        )

    sha256 = hashlib.sha256(target_path.read_bytes()).hexdigest()
    mime, _enc = mimetypes.guess_type(suggested)
    mime_type = mime or "application/octet-stream"
    safe_doc = ext in {".pdf", ".docx", ".xlsx", ".pptx", ".csv", ".txt", ".md", ".html", ".json"}
    if not safe_doc:
        warnings.append(f"non_document_extension: {ext or 'none'}")

    post_state, _vis, _hd, _els, _warn = inspect_dom_snapshot(page, session_id=session.session_id, tab_id=tab_id)
    session.last_states[tab_id] = post_state
    info = QuarantinedDownloadInfo(
        suggested_filename=suggested,
        staging_path=str(target_path.resolve()),
        size_bytes=size_bytes,
        mime_type=mime_type,
        sha256=sha256,
        safe_for_document_tools=safe_doc,
        warnings=warnings,
    )
    return {
        "downloaded": True,
        "download": info.model_dump(mode="json"),
        "state": post_state.model_dump(mode="json"),
        "verified": target_path.is_file() and size_bytes >= 0,
    }
