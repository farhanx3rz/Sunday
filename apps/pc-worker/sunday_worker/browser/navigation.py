"""Browser navigation and tab switching with SSRF and redirect chain verification."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from sunday.browser.contracts import (
    BrowserPersistenceMode,
    NavigationAction,
)
from sunday.browser.network_guard import BrowserNetworkError
from sunday.browser.site_adapters import detect_auth_or_challenge_gate, resolve_site_adapter
from sunday.tools.contracts import ToolError

from .dom import inspect_dom_snapshot, wait_for_page_settle
from .sessions import BrowserSessionManager, BrowserSessionRecord


def _collect_redirect_chain(response: Any) -> List[str]:
    if response is None:
        return []
    urls: List[str] = []
    req = getattr(response, "request", None)
    chain: List[str] = []
    while req is not None:
        u = getattr(req, "url", None)
        if u:
            chain.append(str(u))
        req = getattr(req, "redirected_from", None)
    chain.reverse()
    for u in chain:
        if u not in urls:
            urls.append(u)
    resp_url = getattr(response, "url", None)
    if resp_url and str(resp_url) not in urls:
        urls.append(str(resp_url))
    return urls


def _goto_validated(page: Any, session: BrowserSessionRecord, sessions: BrowserSessionManager, url: str, timeout_ms: int) -> tuple[Optional[int], List[str]]:
    guard = sessions.build_network_guard(session)
    norm_url, _ = guard.validate_url(url, resolve_dns=True, require_network_policy=True)
    session.blocked_requests.clear()

    try:
        response = page.goto(norm_url, wait_until="domcontentloaded", timeout=timeout_ms)
    except Exception as exc:
        if session.blocked_requests:
            last = session.blocked_requests[-1]
            raise BrowserNetworkError(last["code"], last["reason"], details={"url": last["url"]}) from exc
        raise ToolError("navigation_failed", f"Navigation to '{norm_url}' failed: {exc}", retryable=True) from exc

    if session.blocked_requests:
        # Check if main navigation itself was blocked by route guard
        for item in session.blocked_requests:
            if item["url"].rstrip("/") == norm_url.rstrip("/"):
                raise BrowserNetworkError(item["code"], item["reason"], details={"url": item["url"]})

    chain = _collect_redirect_chain(response)
    if chain:
        guard.validate_redirect_chain(chain, resolve_dns=True)
    # Re-validate final landed URL against redirect & DNS rebinding
    final_url = str(page.url or norm_url)
    if final_url != "about:blank":
        guard.validate_url(final_url, resolve_dns=True, require_network_policy=True)
    status_code = response.status if response is not None else None
    return status_code, chain


def open_url(sessions: BrowserSessionManager, args: Dict[str, Any]) -> Dict[str, Any]:
    session_id = str(args.get("session_id") or "default")
    mode = BrowserPersistenceMode(str(args.get("persistence_mode") or "ephemeral"))
    session = sessions.get_or_create_session(
        session_id,
        persistence_mode=mode,
        profile_name=args.get("profile_name"),
        allowed_domains=args.get("allowed_domains"),
        allowed_internal_hosts=args.get("allowed_internal_hosts"),
        allow_local_files=bool(args.get("allow_local_files", False)),
    )

    if args.get("new_tab") or not session.tabs:
        page = session.context.new_page()
        tab_id = sessions._register_page(session, page, make_active=True)
    else:
        tab_id, page = sessions.resolve_tab(session, create_if_empty=True)

    timeout_ms = int(args.get("timeout_ms") or 15000)
    status_code, chain = _goto_validated(page, session, sessions, str(args["url"]), timeout_ms)
    wait_for_page_settle(page, timeout_ms=min(timeout_ms, 1500))
    state, _vis, _hd, _els, _warn = inspect_dom_snapshot(page, session_id=session.session_id, tab_id=tab_id)
    session.last_states[tab_id] = state
    tabs = [t.model_dump(mode="json") for t in sessions.list_tabs(session)]
    adapter = resolve_site_adapter(str(state.url or args["url"]))
    handoff = detect_auth_or_challenge_gate(str(state.url or args["url"]), str(state.title or ""), str(_vis or ""))
    return {
        "state": state.model_dump(mode="json"),
        "status_code": status_code,
        "redirect_chain": chain,
        "tabs": tabs,
        "site_adapter": adapter.to_dict(),
        "handoff": handoff,
        "trust_level": "untrusted_web_content",
        "is_authority": False,
    }


def navigate(sessions: BrowserSessionManager, args: Dict[str, Any]) -> Dict[str, Any]:
    session = sessions.get_session(str(args.get("session_id") or "default"))
    if args.get("allowed_domains"):
        session.allowed_domains = list(args["allowed_domains"])
    if args.get("allowed_internal_hosts"):
        session.allowed_internal_hosts = list(args["allowed_internal_hosts"])
    if args.get("allow_local_files"):
        session.allow_local_files = True

    tab_id, page = sessions.resolve_tab(session, args.get("tab_id"))
    action = NavigationAction(str(args.get("action") or "goto"))
    timeout_ms = int(args.get("timeout_ms") or 15000)
    status_code: Optional[int] = None
    chain: List[str] = []

    if action == NavigationAction.GOTO:
        if not args.get("url"):
            raise ToolError("validation_error", "browser.navigate(action='goto') requires 'url'")
        status_code, chain = _goto_validated(page, session, sessions, str(args["url"]), timeout_ms)
    elif action == NavigationAction.BACK:
        resp = page.go_back(wait_until="domcontentloaded", timeout=timeout_ms)
        status_code = resp.status if resp is not None else None
    elif action == NavigationAction.FORWARD:
        resp = page.go_forward(wait_until="domcontentloaded", timeout=timeout_ms)
        status_code = resp.status if resp is not None else None
    elif action == NavigationAction.RELOAD:
        resp = page.reload(wait_until="domcontentloaded", timeout=timeout_ms)
        status_code = resp.status if resp is not None else None

    guard = sessions.build_network_guard(session)
    if page.url and page.url != "about:blank":
        guard.validate_url(page.url, resolve_dns=True, require_network_policy=True)

    wait_for_page_settle(page, timeout_ms=min(timeout_ms, 1500))
    state, _vis, _hd, _els, _warn = inspect_dom_snapshot(page, session_id=session.session_id, tab_id=tab_id)
    session.last_states[tab_id] = state
    adapter = resolve_site_adapter(str(state.url or ""))
    handoff = detect_auth_or_challenge_gate(str(state.url or ""), str(state.title or ""), str(_vis or ""))
    return {
        "action": action.value,
        "state": state.model_dump(mode="json"),
        "status_code": status_code,
        "redirect_chain": chain,
        "site_adapter": adapter.to_dict(),
        "handoff": handoff,
        "trust_level": "untrusted_web_content",
        "is_authority": False,
    }


def switch_tab(sessions: BrowserSessionManager, args: Dict[str, Any]) -> Dict[str, Any]:
    session = sessions.get_session(str(args.get("session_id") or "default"))
    if args.get("close_current") and session.active_tab_id in session.tabs:
        closing_id = session.active_tab_id
        closing_page = session.tabs.pop(closing_id)
        session.last_states.pop(closing_id, None)
        try:
            closing_page.close()
        except Exception:
            pass
        session.active_tab_id = next(iter(session.tabs.keys()), None)

    tabs = sessions.list_tabs(session)
    if not tabs:
        raise ToolError("tab_not_found", "No open browser tabs remain in session")

    target_tid: Optional[str] = args.get("tab_id")
    if target_tid is None and args.get("tab_index") is not None:
        idx = int(args["tab_index"])
        if 0 <= idx < len(tabs):
            target_tid = tabs[idx].tab_id
        else:
            raise ToolError("tab_not_found", f"tab_index {idx} out of range (0..{len(tabs)-1})")
    elif target_tid is None and args.get("title_contains"):
        needle = str(args["title_contains"]).lower()
        target_tid = next((t.tab_id for t in tabs if needle in t.title.lower()), None)
    elif target_tid is None and args.get("url_contains"):
        needle = str(args["url_contains"]).lower()
        target_tid = next((t.tab_id for t in tabs if needle in t.url.lower()), None)

    tab_id, page = sessions.resolve_tab(session, target_tid)
    try:
        page.bring_to_front()
    except Exception:
        pass
    state, _vis, _hd, _els, _warn = inspect_dom_snapshot(page, session_id=session.session_id, tab_id=tab_id)
    session.last_states[tab_id] = state
    return {
        "switched": True,
        "active_tab_id": tab_id,
        "tabs": [t.model_dump(mode="json") for t in sessions.list_tabs(session)],
        "state": state.model_dump(mode="json"),
    }
