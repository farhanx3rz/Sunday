"""Isolated browser context, profile, and tab-state management on the PC Device Worker."""

from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path
import re
from typing import Any, Dict, List, Optional
from uuid import uuid4

from sunday.browser.contracts import BrowserPersistenceMode, BrowserTabInfo, ObservedPageState
from sunday.browser.network_guard import BrowserNetworkGuard
from sunday.tools.contracts import ToolError

from .manager import PlaywrightBrowserManager, discover_chromium_executable
from .network import attach_network_guard


def _safe_profile_dir_name(name: str) -> str:
    clean = re.sub(r"[^A-Za-z0-9._-]+", "_", (name or "default").strip())
    return clean[:64] or "default"


def default_browser_profiles_root() -> Path:
    explicit = os.environ.get("SUNDAY_BROWSER_PROFILES_DIR", "").strip()
    if explicit:
        return Path(explicit)
    return Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "Sunday" / "browser_profiles"


@dataclass
class BrowserSessionRecord:
    session_id: str
    persistence_mode: BrowserPersistenceMode
    context: Any
    profile_dir: Optional[Path] = None
    tabs: Dict[str, Any] = field(default_factory=dict)
    active_tab_id: Optional[str] = None
    last_states: Dict[str, ObservedPageState] = field(default_factory=dict)
    allowed_domains: List[str] = field(default_factory=list)
    allowed_internal_hosts: List[str] = field(default_factory=list)
    allow_local_files: bool = False
    approved_roots: List[str] = field(default_factory=list)
    blocked_requests: List[dict[str, str]] = field(default_factory=list)
    network_events: List[dict[str, Any]] = field(default_factory=list)
    dialog_events: List[dict[str, Any]] = field(default_factory=list)
    dialog_policy: Dict[str, Any] = field(default_factory=lambda: {"action": "dismiss", "prompt_text": None})
    policy_version: int = 0
    account_id: Optional[str] = None
    task_id: Optional[str] = None


class BrowserSessionManager:
    """Manages isolated ephemeral, task-scoped, and persistent PC browser contexts."""

    def __init__(
        self,
        manager: PlaywrightBrowserManager,
        *,
        approved_roots: Optional[List[str]] = None,
        profiles_root: Optional[Path] = None,
        dns_resolver: Optional[Any] = None,
    ) -> None:
        self.manager = manager
        self.approved_roots: List[str] = [str(r) for r in (approved_roots or []) if str(r).strip()]
        self.profiles_root = profiles_root or default_browser_profiles_root()
        self.dns_resolver = dns_resolver
        self._sessions: Dict[str, BrowserSessionRecord] = {}

    def build_network_guard(self, session: BrowserSessionRecord) -> BrowserNetworkGuard:
        roots = session.approved_roots if session.approved_roots is not None else self.approved_roots
        return BrowserNetworkGuard(
            allowed_domains=session.allowed_domains,
            allowed_internal_hosts=session.allowed_internal_hosts,
            allow_local_files=session.allow_local_files,
            approved_roots=roots,
            dns_resolver=self.dns_resolver,
        )

    def update_approved_roots(self, roots: List[str]) -> None:
        cleaned = [str(r) for r in roots if str(r).strip()]
        self.approved_roots = cleaned
        for rec in self._sessions.values():
            rec.approved_roots = list(cleaned)

    def _register_page(self, session: BrowserSessionRecord, page: Any, *, make_active: bool = True) -> str:
        for tid, existing in session.tabs.items():
            if existing is page:
                if make_active:
                    session.active_tab_id = tid
                return tid
        tab_id = f"tab_{len(session.tabs) + 1}_{uuid4().hex[:6]}"
        session.tabs[tab_id] = page
        if hasattr(page, "on"):
            def _on_dialog(dialog: Any) -> None:
                entry = {
                    "tab_id": tab_id,
                    "type": str(getattr(dialog, "type", "") or ""),
                    "message": str(getattr(dialog, "message", "") or "")[:512],
                    "action": session.dialog_policy.get("action", "dismiss"),
                }
                session.dialog_events.append(entry)
                if len(session.dialog_events) > 50:
                    del session.dialog_events[:-50]
                try:
                    if session.dialog_policy.get("action") == "accept":
                        pt = session.dialog_policy.get("prompt_text")
                        dialog.accept(pt) if pt is not None else dialog.accept()
                    else:
                        dialog.dismiss()
                except Exception:
                    pass

            try:
                page.on("dialog", _on_dialog)
            except Exception:
                pass
        if make_active or session.active_tab_id is None:
            session.active_tab_id = tab_id
        return tab_id

    def get_or_create_session(
        self,
        session_id: str,
        *,
        persistence_mode: BrowserPersistenceMode = BrowserPersistenceMode.EPHEMERAL,
        profile_name: Optional[str] = None,
        allowed_domains: Optional[List[str]] = None,
        allowed_internal_hosts: Optional[List[str]] = None,
        allow_local_files: bool = False,
        approved_roots: Optional[List[str]] = None,
        policy_version: int = 0,
        account_id: Optional[str] = None,
        task_id: Optional[str] = None,
    ) -> BrowserSessionRecord:
        existing = self._sessions.get(session_id)
        if existing is not None:
            if existing.account_id and account_id and existing.account_id != account_id:
                raise ToolError(
                    "session_owner_mismatch",
                    f"Browser session '{session_id}' belongs to a different account",
                )
            if existing.task_id and task_id and existing.task_id != task_id:
                raise ToolError(
                    "session_task_mismatch",
                    f"Browser session '{session_id}' belongs to a different task",
                )
            if account_id and not existing.account_id:
                existing.account_id = account_id
            if task_id and not existing.task_id:
                existing.task_id = task_id
            if allowed_domains is not None:
                existing.allowed_domains = list(allowed_domains)
            if allowed_internal_hosts is not None:
                existing.allowed_internal_hosts = list(allowed_internal_hosts)
            existing.allow_local_files = bool(allow_local_files)
            if approved_roots is not None:
                existing.approved_roots = [str(r) for r in approved_roots if str(r).strip()]
            existing.policy_version = int(policy_version)
            return existing

        profile_dir: Optional[Path] = None
        if persistence_mode == BrowserPersistenceMode.PERSISTENT_USER:
            if BrowserNetworkGuard.is_offline_locked():
                raise ToolError(
                    "offline_lock_blocked",
                    "OFFLINE LOCK prevents launching persistent browser context",
                )
            pw = self.manager.ensure_playwright()
            profile_dir = self.profiles_root / _safe_profile_dir_name(profile_name or session_id)
            profile_dir.mkdir(parents=True, exist_ok=True)
            default_exe = pw.chromium.executable_path
            exe_path = default_exe if default_exe and Path(default_exe).is_file() else discover_chromium_executable(headless=self.manager.headless)
            kwargs: dict[str, Any] = {
                "headless": self.manager.headless,
                "accept_downloads": True,
                "args": [
                    "--disable-background-networking",
                    "--disable-sync",
                    "--no-first-run",
                    "--disable-default-apps",
                    "--disable-component-update",
                    "--disable-domain-reliability",
                    "--disable-client-side-phishing-detection",
                    "--no-pings",
                    "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
                    "--metrics-recording-only",
                ],
            }
            if exe_path:
                kwargs["executable_path"] = exe_path
            context = pw.chromium.launch_persistent_context(str(profile_dir), **kwargs)
        else:
            browser = self.manager.ensure_browser()
            # Ephemeral & task_scoped contexts store nothing to disk (no userDataDir).
            context = browser.new_context(
                accept_downloads=True,
                viewport={"width": 1280, "height": 800},
                ignore_https_errors=False,
            )

        rec = BrowserSessionRecord(
            session_id=session_id,
            persistence_mode=persistence_mode,
            context=context,
            profile_dir=profile_dir,
            allowed_domains=list(allowed_domains or []),
            allowed_internal_hosts=list(allowed_internal_hosts or []),
            allow_local_files=bool(allow_local_files),
            approved_roots=(
                [str(r) for r in approved_roots if str(r).strip()]
                if approved_roots is not None
                else list(self.approved_roots)
            ),
            policy_version=int(policy_version),
            account_id=account_id,
            task_id=task_id,
        )
        attach_network_guard(
            context,
            lambda: self.build_network_guard(rec),
            blocked_log=rec.blocked_requests,
            network_log=rec.network_events,
        )

        def _on_new_page(page: Any) -> None:
            self._register_page(rec, page, make_active=True)

        context.on("page", _on_new_page)
        for p in getattr(context, "pages", []):
            self._register_page(rec, p, make_active=True)

        self._sessions[session_id] = rec
        return rec

    def get_session(self, session_id: str) -> BrowserSessionRecord:
        rec = self._sessions.get(session_id)
        if rec is None:
            raise ToolError(
                "session_not_found",
                f"Browser session '{session_id}' is not open; call browser.open_url first",
            )
        return rec

    def resolve_tab(self, session: BrowserSessionRecord, tab_id: Optional[str] = None, *, create_if_empty: bool = False) -> tuple[str, Any]:
        # Prune closed pages cleanly
        for tid in list(session.tabs.keys()):
            page = session.tabs[tid]
            try:
                if page.is_closed():
                    session.tabs.pop(tid, None)
                    session.last_states.pop(tid, None)
                    if session.active_tab_id == tid:
                        session.active_tab_id = None
            except Exception:
                pass

        if tab_id:
            if tab_id not in session.tabs:
                raise ToolError("tab_not_found", f"Browser tab '{tab_id}' does not exist in session '{session.session_id}'")
            session.active_tab_id = tab_id
            return tab_id, session.tabs[tab_id]

        if session.active_tab_id and session.active_tab_id in session.tabs:
            return session.active_tab_id, session.tabs[session.active_tab_id]

        if session.tabs:
            first_tid = next(iter(session.tabs.keys()))
            session.active_tab_id = first_tid
            return first_tid, session.tabs[first_tid]

        if create_if_empty:
            page = session.context.new_page()
            tid = self._register_page(session, page, make_active=True)
            return tid, page

        raise ToolError("tab_not_found", f"No open tabs in browser session '{session.session_id}'")

    def sync_pages(self, session: BrowserSessionRecord, *, make_new_active: bool = True) -> None:
        known = {id(p) for p in session.tabs.values()}
        for page in list(getattr(session.context, "pages", [])):
            try:
                if page.is_closed():
                    continue
            except Exception:
                continue
            if id(page) not in known:
                self._register_page(session, page, make_active=make_new_active)

    def list_tabs(self, session: BrowserSessionRecord) -> List[BrowserTabInfo]:
        self.sync_pages(session, make_new_active=False)
        out: List[BrowserTabInfo] = []
        for tid, page in list(session.tabs.items()):
            try:
                if page.is_closed():
                    continue
                out.append(
                    BrowserTabInfo(
                        tab_id=tid,
                        url=page.url or "about:blank",
                        title=page.title() or "",
                        active=(tid == session.active_tab_id),
                    )
                )
            except Exception:
                continue
        return out

    def close_session(self, session_id: str) -> bool:
        rec = self._sessions.pop(session_id, None)
        if rec is None:
            return False
        try:
            rec.context.close()
        except Exception:
            pass
        rec.tabs.clear()
        rec.last_states.clear()
        return True

    def close_all(self) -> None:
        for sid in list(self._sessions.keys()):
            self.close_session(sid)
