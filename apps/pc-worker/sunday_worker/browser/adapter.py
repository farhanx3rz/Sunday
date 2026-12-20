"""Local PC Worker adapter executing all 14 Phase 4 browser.* tools behind Playwright."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Any, Dict, Iterable, Optional, Sequence
from uuid import uuid4

from sunday.autonomy.contracts import (
    BrowserHandleDialogInput,
    BrowserHandleDialogOutput,
    BrowserNetworkLogInput,
    BrowserNetworkLogOutput,
    BrowserPdfExportInput,
    BrowserPdfExportOutput,
    BrowserWaitForInput,
    BrowserWaitForOutput,
)
from sunday.browser.contracts import BrowserLocator
from sunday.autonomy.registry import PHASE7_BROWSER_TOOL_IDS
from sunday.browser.network_guard import BrowserNetworkError, BrowserNetworkGuard
from sunday.browser.registry import PHASE4_BROWSER_TOOL_IDS
from sunday.browser.verification import sanitize_browser_evidence
from sunday.files.path_safety import PathSafetyGuard, compute_file_sha256
from sunday.tools.contracts import ToolError
from sunday_worker.files.adapter import _resolve_approved_roots

from .accessibility import read_accessibility_tree
from .actions import click_element, fill_element, find_element, resolve_playwright_locator, scroll_page, select_option
from .dom import inspect_dom_snapshot
from .downloads import download_to_quarantine
from .extraction import capture_screenshot, extract_structured_data, get_page_summary
from .manager import PlaywrightBrowserManager
from .navigation import navigate, open_url, switch_tab
from .sessions import BrowserSessionManager
from .uploads import upload_approved_file


def _default_staging_dir() -> Path:
    explicit = os.environ.get("SUNDAY_BROWSER_STAGING_DIR", "").strip()
    if explicit:
        return Path(explicit)
    return Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "Sunday" / ".sunday_staging"


class LocalBrowserWorkerAdapter:
    """Thread-safe PC worker adapter executing allowlisted browser.* tool leases."""

    SUPPORTED_TOOLS = set(PHASE4_BROWSER_TOOL_IDS) | set(PHASE7_BROWSER_TOOL_IDS)

    def __init__(
        self,
        *,
        approved_roots: Optional[Sequence[str | Path]] = None,
        staging_dir: Optional[str | Path] = None,
        autonomy_mode: str = "restricted",
        headless: Optional[bool] = None,
        dns_resolver: Optional[Any] = None,
    ) -> None:
        resolved_roots = _resolve_approved_roots(approved_roots, autonomy_mode=autonomy_mode)
        self.approved_roots = [str(r) for r in resolved_roots]
        self.staging_dir = Path(staging_dir) if staging_dir else _default_staging_dir()
        self.staging_dir.mkdir(parents=True, exist_ok=True)
        self.manager = PlaywrightBrowserManager(headless=headless)
        self.sessions = BrowserSessionManager(
            self.manager,
            approved_roots=self.approved_roots,
            dns_resolver=dns_resolver,
        )

    def update_scope(
        self,
        *,
        approved_roots: Optional[Iterable[str | Path]] = None,
        staging_dir: Optional[str | Path] = None,
        autonomy_mode: str = "restricted",
    ) -> None:
        resolved = _resolve_approved_roots(approved_roots, autonomy_mode=autonomy_mode)
        self.approved_roots = [str(r) for r in resolved]
        self.sessions.update_approved_roots(self.approved_roots)
        if staging_dir is not None:
            self.staging_dir = Path(staging_dir)
            self.staging_dir.mkdir(parents=True, exist_ok=True)

    def _enforce_offline_lock(self, arguments: Dict[str, Any], *, on_affine_thread: bool = False) -> None:
        if not BrowserNetworkGuard.is_offline_locked():
            return
        sid = str(arguments.get("session_id") or "default")
        existing = self.sessions._sessions.get(sid)
        allowed_domains = list(arguments.get("allowed_domains") or (existing.allowed_domains if existing else []))
        allowed_internal = list(arguments.get("allowed_internal_hosts") or (existing.allowed_internal_hosts if existing else []))
        allow_local = bool(arguments.get("allow_local_files") or (existing.allow_local_files if existing else False))
        guard = BrowserNetworkGuard(
            allowed_domains=allowed_domains,
            allowed_internal_hosts=allowed_internal,
            allow_local_files=allow_local,
            approved_roots=self.approved_roots,
            dns_resolver=self.sessions.dns_resolver,
        )
        raw_url = str(arguments.get("url") or "").strip()
        if raw_url:
            guard.validate_url(raw_url, resolve_dns=False, require_network_policy=True)
            return
        if existing is not None:
            active_url = ""
            if on_affine_thread and existing.tabs:
                tab_id = existing.active_tab_id or next(iter(existing.tabs.keys()))
                page = existing.tabs.get(tab_id)
                if page is not None:
                    try:
                        active_url = str(getattr(page, "url", "") or "").strip()
                    except Exception:
                        active_url = ""
            if not active_url and existing.last_states:
                tid = existing.active_tab_id or next(iter(existing.last_states.keys()))
                st = existing.last_states.get(tid)
                if st is not None:
                    active_url = str(st.url or "").strip()
            if active_url and active_url != "about:blank":
                guard.validate_url(active_url, resolve_dns=False, require_network_policy=True)
                return
            raise ToolError(
                "offline_lock_blocked",
                "OFFLINE LOCK blocks external browser operations",
            )

    def execute(self, tool_id: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
        if tool_id not in self.SUPPORTED_TOOLS:
            raise ValueError("unregistered tool")

        try:
            self._enforce_offline_lock(arguments, on_affine_thread=False)
        except BrowserNetworkError as exc:
            raise ToolError("offline_lock_blocked", exc.detail.message) from exc

        def _dispatch() -> Dict[str, Any]:
            try:
                self._enforce_offline_lock(arguments, on_affine_thread=True)
            except BrowserNetworkError as exc:
                raise ToolError("offline_lock_blocked", exc.detail.message) from exc
            if tool_id == "browser.open_url":
                return open_url(self.sessions, arguments)
            if tool_id == "browser.navigate":
                return navigate(self.sessions, arguments)
            if tool_id == "browser.get_page_summary":
                return get_page_summary(self.sessions, arguments)
            if tool_id == "browser.read_accessibility_tree":
                session = self.sessions.get_session(str(arguments.get("session_id") or "default"))
                tab_id, page = self.sessions.resolve_tab(session, arguments.get("tab_id"))
                state, snap, nodes, truncated = read_accessibility_tree(
                    page,
                    session_id=session.session_id,
                    tab_id=tab_id,
                    max_nodes=int(arguments.get("max_nodes") or 200),
                )
                session.last_states[tab_id] = state
                return {
                    "state": state.model_dump(mode="json"),
                    "aria_snapshot": snap,
                    "nodes": nodes,
                    "truncated": truncated,
                    "trust_level": "untrusted_web_content",
                    "is_authority": False,
                }
            if tool_id == "browser.find_element":
                return find_element(self.sessions, arguments)
            if tool_id == "browser.click":
                return click_element(self.sessions, arguments)
            if tool_id == "browser.fill":
                return fill_element(self.sessions, arguments)
            if tool_id == "browser.select_option":
                return select_option(self.sessions, arguments)
            if tool_id == "browser.scroll":
                return scroll_page(self.sessions, arguments)
            if tool_id == "browser.switch_tab":
                return switch_tab(self.sessions, arguments)
            if tool_id == "browser.download":
                return download_to_quarantine(self.sessions, arguments, staging_dir=self.staging_dir)
            if tool_id == "browser.upload":
                return upload_approved_file(self.sessions, arguments, approved_roots=self.approved_roots)
            if tool_id == "browser.capture_screenshot":
                return capture_screenshot(self.sessions, arguments, staging_dir=self.staging_dir)
            if tool_id == "browser.extract_structured_data":
                return extract_structured_data(self.sessions, arguments)
            if tool_id == "browser.wait_for":
                return self._wait_for(arguments)
            if tool_id == "browser.handle_dialog":
                return self._handle_dialog(arguments)
            if tool_id == "browser.network_log":
                return self._network_log(arguments)
            if tool_id == "browser.pdf_export":
                return self._pdf_export(arguments)
            raise ValueError("unregistered tool")

        raw_result = self.manager.run(_dispatch)
        cleaned, _ = sanitize_browser_evidence(raw_result)
        return cleaned

    def _wait_for(self, arguments: Dict[str, Any]) -> Dict[str, Any]:
        req = BrowserWaitForInput.model_validate(arguments)
        session = self.sessions.get_session(req.session_id)
        tab_id, page = self.sessions.resolve_tab(session, req.tab_id)
        condition = "load_state"
        if req.locator is not None:
            pw_loc, strat = resolve_playwright_locator(page, BrowserLocator.model_validate(req.locator))
            if pw_loc is not None:
                pw_loc.wait_for(state="visible", timeout=req.timeout_ms)
            condition = f"locator:{strat}"
        elif req.text:
            page.get_by_text(req.text, exact=False).first.wait_for(state="visible", timeout=req.timeout_ms)
            condition = f"text:{req.text}"
        elif req.url_contains:
            page.wait_for_url(f"**/*{req.url_contains}*", timeout=req.timeout_ms)
            condition = f"url_contains:{req.url_contains}"
        else:
            page.wait_for_load_state(req.load_state or "load", timeout=req.timeout_ms)
            condition = f"load_state:{req.load_state or 'load'}"
        state, _v, _h, _e, _w = inspect_dom_snapshot(page, session_id=session.session_id, tab_id=tab_id)
        session.last_states[tab_id] = state
        return BrowserWaitForOutput(matched=True, condition=condition, state=state).model_dump(mode="json")

    def _handle_dialog(self, arguments: Dict[str, Any]) -> Dict[str, Any]:
        req = BrowserHandleDialogInput.model_validate(arguments)
        session = self.sessions.get_session(req.session_id)
        if req.action in {"accept", "dismiss"}:
            session.dialog_policy = {"action": req.action, "prompt_text": req.prompt_text}
        return BrowserHandleDialogOutput(
            action=req.action,
            configured=(req.action in {"accept", "dismiss"}),
            dialogs=list(session.dialog_events[-25:]),
        ).model_dump(mode="json")

    def _network_log(self, arguments: Dict[str, Any]) -> Dict[str, Any]:
        req = BrowserNetworkLogInput.model_validate(arguments)
        session = self.sessions.get_session(req.session_id)
        events = list(session.network_events)
        if req.failed_only:
            events = [e for e in events if e.get("blocked") or int(e.get("status") or 0) >= 400 or int(e.get("status") or 0) == 0]
        return BrowserNetworkLogOutput(
            session_id=session.session_id,
            requests=events[-req.limit :],
            blocked_requests=list(session.blocked_requests[-req.limit :]),
            total_captured=len(session.network_events),
        ).model_dump(mode="json")

    def _pdf_export(self, arguments: Dict[str, Any]) -> Dict[str, Any]:
        req = BrowserPdfExportInput.model_validate(arguments)
        session = self.sessions.get_session(req.session_id)
        tab_id, page = self.sessions.resolve_tab(session, req.tab_id)
        if req.output_path:
            guard = PathSafetyGuard(self.approved_roots)
            target = guard.revalidate_before_operation(req.output_path, must_exist=None)
            target.parent.mkdir(parents=True, exist_ok=True)
        else:
            pdf_dir = self.staging_dir / "browser_pdfs"
            pdf_dir.mkdir(parents=True, exist_ok=True)
            target = (pdf_dir / f"page_{uuid4().hex[:12]}.pdf").resolve()

        pdf_bytes = page.pdf(landscape=req.landscape, print_background=req.print_background)
        if pdf_bytes is not None:
            target.write_bytes(pdf_bytes)
        elif not target.is_file():
            raise ToolError("execution_failed", "Playwright page.pdf did not produce PDF output")
        sha = compute_file_sha256(target)
        state, _v, _h, _e, _w = inspect_dom_snapshot(page, session_id=session.session_id, tab_id=tab_id)
        session.last_states[tab_id] = state
        return BrowserPdfExportOutput(
            output_path=str(target),
            sha256=sha,
            size_bytes=target.stat().st_size,
            verified=True,
            state=state,
        ).model_dump(mode="json")

    def close_session(self, session_id: str) -> bool:
        return self.manager.run(lambda: self.sessions.close_session(session_id))

    def close(self) -> None:
        try:
            self.manager.run(self.sessions.close_all)
        except Exception:
            pass
        self.manager.close()
