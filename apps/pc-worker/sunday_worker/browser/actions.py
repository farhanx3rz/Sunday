"""Semantic-first Playwright browser actions with observe-act-verify state validation."""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from sunday.browser.contracts import (
    BrowserElementMatch,
    BrowserLocator,
    ExpectedBrowserState,
    LocatorStrategy,
    ObservedPageState,
    ScrollDirection,
)
from sunday.browser.site_adapters import detect_auth_or_challenge_gate, resolve_site_adapter
from sunday.tools.contracts import ToolError

from .dom import inspect_dom_snapshot, wait_for_page_settle
from .sessions import BrowserSessionManager, BrowserSessionRecord


def resolve_playwright_locator(page: Any, loc: BrowserLocator) -> Tuple[Any, str]:
    """Resolve BrowserLocator using semantic strategies before CSS or coordinates."""
    strat = loc.strategy
    if strat == LocatorStrategy.ROLE:
        if not loc.role:
            raise ToolError("validation_error", "ROLE locator strategy requires 'role'")
        pw_loc = page.get_by_role(loc.role, name=loc.name, exact=loc.exact)
    elif strat == LocatorStrategy.LABEL:
        val = loc.name or loc.value
        if not val:
            raise ToolError("validation_error", "LABEL locator strategy requires 'name' or 'value'")
        pw_loc = page.get_by_label(val, exact=loc.exact)
    elif strat == LocatorStrategy.PLACEHOLDER:
        val = loc.name or loc.value
        if not val:
            raise ToolError("validation_error", "PLACEHOLDER locator strategy requires 'name' or 'value'")
        pw_loc = page.get_by_placeholder(val, exact=loc.exact)
    elif strat == LocatorStrategy.TEXT:
        val = loc.name or loc.value
        if not val:
            raise ToolError("validation_error", "TEXT locator strategy requires 'name' or 'value'")
        pw_loc = page.get_by_text(val, exact=loc.exact)
    elif strat == LocatorStrategy.TEST_ID:
        val = loc.value or loc.name
        if not val:
            raise ToolError("validation_error", "TEST_ID locator strategy requires 'value'")
        pw_loc = page.get_by_test_id(val)
    elif strat == LocatorStrategy.ARIA_REF:
        val = loc.value or loc.name
        if not val:
            raise ToolError("validation_error", "ARIA_REF locator strategy requires 'value'")
        pw_loc = page.locator(f'[data-sunday-ref="{val}"]')
    elif strat == LocatorStrategy.CSS:
        val = loc.value or loc.name
        if not val:
            raise ToolError("validation_error", "CSS locator strategy requires 'value'")
        pw_loc = page.locator(val)
    elif strat == LocatorStrategy.COORDINATES:
        if loc.x is None or loc.y is None:
            raise ToolError("validation_error", "COORDINATES locator strategy requires 'x' and 'y'")
        return None, strat.value
    else:
        raise ToolError("validation_error", f"Unsupported locator strategy: {strat}")

    return pw_loc.nth(loc.nth), strat.value


def _assert_fresh_page_state(
    page: Any,
    session: BrowserSessionRecord,
    tab_id: str,
    expected_state_hash: Optional[str],
) -> ObservedPageState:
    if not expected_state_hash:
        cached = session.last_states.get(tab_id)
        current_url = str(getattr(page, "url", "") or "about:blank")
        if cached is not None and cached.url == current_url:
            return cached
    state, _vis, _hd, _els, _warn = inspect_dom_snapshot(page, session_id=session.session_id, tab_id=tab_id)
    if expected_state_hash and state.dom_revision_hash != expected_state_hash:
        raise ToolError(
            "stale_target",
            f"Page state changed before action (expected hash {expected_state_hash}, observed {state.dom_revision_hash}); re-observe before acting",
            retryable=True,
            details={"expected_hash": expected_state_hash, "observed_hash": state.dom_revision_hash},
        )
    return state


def _verify_expected_browser_state(
    page: Any,
    post_state: ObservedPageState,
    visible_text: str,
    expected: Optional[ExpectedBrowserState],
) -> tuple[bool, str]:
    if expected is None:
        return True, "Post-action page state observed"
    failures: List[str] = []
    if expected.url_contains and expected.url_contains not in post_state.url:
        failures.append(f"url '{post_state.url}' does not contain '{expected.url_contains}'")
    if expected.title_contains and expected.title_contains.lower() not in post_state.title.lower():
        failures.append(f"title '{post_state.title}' does not contain '{expected.title_contains}'")
    if expected.text_visible and expected.text_visible not in visible_text:
        failures.append(f"expected visible text '{expected.text_visible}' not found")
    if failures:
        return False, "; ".join(failures)
    return True, "Expected browser transition verified"


def find_element(sessions: BrowserSessionManager, args: Dict[str, Any]) -> Dict[str, Any]:
    session = sessions.get_session(str(args.get("session_id") or "default"))
    tab_id, page = sessions.resolve_tab(session, args.get("tab_id"))
    loc_model = BrowserLocator.model_validate(args["locator"])
    state, _vis, _hd, elements, _warn = inspect_dom_snapshot(page, session_id=session.session_id, tab_id=tab_id)
    session.last_states[tab_id] = state

    if loc_model.strategy == LocatorStrategy.COORDINATES:
        return {
            "state": state.model_dump(mode="json"),
            "found": True,
            "match_count": 1,
            "matches": [
                BrowserElementMatch(
                    element_index=-1,
                    aria_ref="coords",
                    role="coordinates",
                    name=f"({loc_model.x},{loc_model.y})",
                    bbox={"x": float(loc_model.x or 0), "y": float(loc_model.y or 0), "width": 1.0, "height": 1.0},
                ).model_dump(mode="json")
            ],
        }

    # Resolve base locator without .nth() to count matches accurately
    strat = loc_model.strategy
    if strat == LocatorStrategy.ROLE:
        raw_loc = page.get_by_role(loc_model.role, name=loc_model.name, exact=loc_model.exact)
    elif strat == LocatorStrategy.LABEL:
        raw_loc = page.get_by_label(loc_model.name or loc_model.value, exact=loc_model.exact)
    elif strat == LocatorStrategy.PLACEHOLDER:
        raw_loc = page.get_by_placeholder(loc_model.name or loc_model.value, exact=loc_model.exact)
    elif strat == LocatorStrategy.TEXT:
        raw_loc = page.get_by_text(loc_model.name or loc_model.value, exact=loc_model.exact)
    elif strat == LocatorStrategy.TEST_ID:
        raw_loc = page.get_by_test_id(loc_model.value or loc_model.name)
    elif strat == LocatorStrategy.ARIA_REF:
        raw_loc = page.locator(f'[data-sunday-ref="{loc_model.value or loc_model.name}"]')
    else:
        raw_loc = page.locator(loc_model.value or loc_model.name)

    count = raw_loc.count()
    max_matches = min(int(args.get("max_matches") or 10), count)
    matches: List[Dict[str, Any]] = []
    for idx in range(max_matches):
        item = raw_loc.nth(idx)
        try:
            visible = item.is_visible()
            enabled = item.is_enabled()
            box = item.bounding_box()
            ref = item.get_attribute("data-sunday-ref") or f"match_{idx}"
            tag = (item.evaluate("el => (el.tagName || '').toLowerCase()") or "")
            role_attr = item.get_attribute("role") or loc_model.role or tag
            itype = (item.get_attribute("type") or "").lower()
            text_val = (item.get_attribute("aria-label") or item.inner_text() or "").strip()[:180]
            matches.append(
                BrowserElementMatch(
                    element_index=idx,
                    aria_ref=ref,
                    role=role_attr,
                    name=text_val,
                    tag=tag,
                    input_type=itype,
                    bbox=box,
                    is_visible=visible,
                    is_enabled=enabled,
                    is_sensitive_input=(itype == "password"),
                ).model_dump(mode="json")
            )
        except Exception:
            continue

    return {
        "state": state.model_dump(mode="json"),
        "found": count > 0,
        "match_count": count,
        "matches": matches,
    }


def click_element(sessions: BrowserSessionManager, args: Dict[str, Any]) -> Dict[str, Any]:
    session = sessions.get_session(str(args.get("session_id") or "default"))
    tab_id, page = sessions.resolve_tab(session, args.get("tab_id"))
    pre_state = _assert_fresh_page_state(page, session, tab_id, args.get("expected_state_hash"))

    loc_model = BrowserLocator.model_validate(args["locator"])
    timeout_ms = int(args.get("timeout_ms") or 10000)
    recovered_via: Optional[str] = None

    def _perform_click(pw_locator: Any, click_timeout: int) -> tuple[str, Any]:
        is_popup_trigger = False
        try:
            tgt = pw_locator.get_attribute("target", timeout=min(click_timeout, 250))
            is_popup_trigger = (tgt or "").strip().lower() == "_blank"
        except Exception:
            is_popup_trigger = False
        if is_popup_trigger:
            with session.context.expect_page(timeout=min(click_timeout, 4000)) as page_info:
                pw_locator.click(timeout=click_timeout)
            popup_page = page_info.value
            try:
                popup_page.wait_for_load_state("domcontentloaded", timeout=min(click_timeout, 3000))
            except Exception:
                pass
            new_tab_id = sessions._register_page(session, popup_page, make_active=True)
            return new_tab_id, popup_page
        pw_locator.click(timeout=click_timeout)
        return tab_id, page

    def _try_dismiss_cookie_banner(target_page: Any) -> bool:
        """Click one safe dismissal button inside visible cookie/consent/modal overlays."""
        container_sel = (
            '[id*="cookie" i], [class*="cookie" i], [id*="consent" i], [class*="consent" i], '
            '[role="dialog"], [aria-modal="true"]'
        )
        dismiss_phrases = ("reject all", "accept all", "accept cookies", "got it", "dismiss", "close")
        try:
            containers = target_page.locator(container_sel)
            c_count = min(int(containers.count()), 6)
            for idx in range(c_count):
                box = containers.nth(idx)
                try:
                    if not box.is_visible():
                        continue
                except Exception:
                    continue
                btns = box.locator('button, [role="button"], a')
                b_count = min(int(btns.count()), 12)
                for b_idx in range(b_count):
                    btn = btns.nth(b_idx)
                    try:
                        if not btn.is_visible():
                            continue
                        label = (btn.inner_text() or btn.get_attribute("aria-label") or "").strip().lower()
                        if any(phrase in label for phrase in dismiss_phrases):
                            btn.click(timeout=1200)
                            return True
                    except Exception:
                        continue
        except Exception:
            return False
        return False

    if loc_model.strategy == LocatorStrategy.COORDINATES:
        page.mouse.click(float(loc_model.x), float(loc_model.y))
        strat_used = "coordinates"
    else:
        pw_loc, strat_used = resolve_playwright_locator(page, loc_model)
        try:
            tab_id, page = _perform_click(pw_loc, timeout_ms)
        except Exception as exc:
            err_low = str(exc).lower()
            is_intercepted = (
                "intercepts pointer events" in err_low
                or "obscured" in err_low
                or "timeout" in err_low
            )
            recovered = False
            if is_intercepted and _try_dismiss_cookie_banner(page):
                try:
                    wait_for_page_settle(page, timeout_ms=min(timeout_ms, 500), quiet_ms=120)
                    tab_id, page = _perform_click(pw_loc, min(timeout_ms, 3000))
                    recovered_via = "dismiss_banner_and_retry"
                    recovered = True
                except Exception:
                    recovered = False
            if not recovered:
                try:
                    if loc_model.strategy != LocatorStrategy.ARIA_REF:
                        wait_for_page_settle(page, timeout_ms=min(timeout_ms, 800), quiet_ms=150)
                        pw_loc.scroll_into_view_if_needed(timeout=min(timeout_ms, 1500))
                        tab_id, page = _perform_click(pw_loc, min(timeout_ms, 3000))
                        recovered_via = "settle_and_scroll_retry"
                        recovered = True
                    else:
                        pw_loc.scroll_into_view_if_needed(timeout=min(timeout_ms, 1500))
                        tab_id, page = _perform_click(pw_loc, min(timeout_ms, 2500))
                        recovered_via = "scroll_into_view_retry"
                        recovered = True
                except Exception:
                    recovered = False
            if not recovered:
                if loc_model.x is not None and loc_model.y is not None:
                    page.mouse.click(float(loc_model.x), float(loc_model.y))
                    recovered_via = "visual_coordinate_fallback"
                else:
                    raise ToolError(
                        "element_action_failed",
                        f"Click via {strat_used} failed: {exc}",
                        retryable=True,
                        details={"strategy": strat_used},
                    ) from exc

    sessions.sync_pages(session)
    wait_for_page_settle(page, timeout_ms=min(timeout_ms, 1200))

    guard = sessions.build_network_guard(session)
    if page.url and page.url != "about:blank":
        guard.validate_url(page.url, resolve_dns=True, require_network_policy=True)

    post_state, vis_text, _hd, _els, _warn = inspect_dom_snapshot(page, session_id=session.session_id, tab_id=tab_id)
    session.last_states[tab_id] = post_state
    expected = ExpectedBrowserState.model_validate(args["expected_state"]) if args.get("expected_state") else None
    verified, details = _verify_expected_browser_state(page, post_state, vis_text, expected)
    tabs = [t.model_dump(mode="json") for t in sessions.list_tabs(session)]
    adapter = resolve_site_adapter(str(post_state.url or ""))
    handoff = detect_auth_or_challenge_gate(str(post_state.url or ""), str(post_state.title or ""), str(vis_text or ""))
    return {
        "clicked": True,
        "strategy_used": strat_used,
        "pre_state_hash": pre_state.dom_revision_hash,
        "state": post_state.model_dump(mode="json"),
        "verified": verified,
        "verification_details": details,
        "tabs": tabs,
        "recovered_via": recovered_via,
        "site_adapter": adapter.to_dict(),
        "handoff": handoff,
    }


def fill_element(sessions: BrowserSessionManager, args: Dict[str, Any]) -> Dict[str, Any]:
    session = sessions.get_session(str(args.get("session_id") or "default"))
    tab_id, page = sessions.resolve_tab(session, args.get("tab_id"))
    _assert_fresh_page_state(page, session, tab_id, args.get("expected_state_hash"))

    loc_model = BrowserLocator.model_validate(args["locator"])
    if loc_model.strategy == LocatorStrategy.COORDINATES:
        raise ToolError("validation_error", "browser.fill requires a semantic or CSS locator, not raw coordinates")
    pw_loc, strat_used = resolve_playwright_locator(page, loc_model)
    timeout_ms = int(args.get("timeout_ms") or 10000)
    value = str(args["value"])

    try:
        itype = (pw_loc.get_attribute("type", timeout=timeout_ms) or "").lower()
        ac = (pw_loc.get_attribute("autocomplete", timeout=timeout_ms) or "").lower()
        is_sensitive = bool(args.get("is_sensitive_field", False)) or itype == "password" or "password" in ac
        if args.get("clear_first", True):
            pw_loc.fill(value, timeout=timeout_ms)
        else:
            pw_loc.type(value, timeout=timeout_ms)
        actual = pw_loc.input_value(timeout=timeout_ms)
        if args.get("submit", False):
            pw_loc.press("Enter", timeout=timeout_ms)
            wait_for_page_settle(page, timeout_ms=min(timeout_ms, 1200))
    except Exception as exc:
        raise ToolError("element_action_failed", f"Fill via {strat_used} failed: {exc}", retryable=True) from exc

    post_state, _vis, _hd, _els, _warn = inspect_dom_snapshot(page, session_id=session.session_id, tab_id=tab_id)
    session.last_states[tab_id] = post_state
    matches = actual == value
    handoff = detect_auth_or_challenge_gate(str(post_state.url or ""), str(post_state.title or ""), str(_vis or ""))
    return {
        "filled": True,
        "strategy_used": strat_used,
        "verified_value_length": len(actual),
        "value_matches": matches,
        "masked": is_sensitive,
        "redacted_value": "***" if is_sensitive else actual[:256],
        "state": post_state.model_dump(mode="json"),
        "verified": matches,
        "handoff": handoff,
    }


def select_option(sessions: BrowserSessionManager, args: Dict[str, Any]) -> Dict[str, Any]:
    session = sessions.get_session(str(args.get("session_id") or "default"))
    tab_id, page = sessions.resolve_tab(session, args.get("tab_id"))
    _assert_fresh_page_state(page, session, tab_id, args.get("expected_state_hash"))

    loc_model = BrowserLocator.model_validate(args["locator"])
    if loc_model.strategy == LocatorStrategy.COORDINATES:
        raise ToolError("validation_error", "browser.select_option requires a semantic or CSS locator")
    pw_loc, _strat = resolve_playwright_locator(page, loc_model)
    timeout_ms = int(args.get("timeout_ms") or 10000)

    try:
        if args.get("value") is not None:
            selected = pw_loc.select_option(value=str(args["value"]), timeout=timeout_ms)
        elif args.get("label") is not None:
            selected = pw_loc.select_option(label=str(args["label"]), timeout=timeout_ms)
        elif args.get("index") is not None:
            selected = pw_loc.select_option(index=int(args["index"]), timeout=timeout_ms)
        else:
            raise ToolError("validation_error", "select_option requires 'value', 'label', or 'index'")
    except ToolError:
        raise
    except Exception as exc:
        raise ToolError("element_action_failed", f"select_option failed: {exc}", retryable=True) from exc

    post_state, _vis, _hd, _els, _warn = inspect_dom_snapshot(page, session_id=session.session_id, tab_id=tab_id)
    session.last_states[tab_id] = post_state
    return {
        "selected": len(selected) > 0,
        "selected_values": [str(s) for s in selected],
        "state": post_state.model_dump(mode="json"),
        "verified": len(selected) > 0,
    }


def scroll_page(sessions: BrowserSessionManager, args: Dict[str, Any]) -> Dict[str, Any]:
    session = sessions.get_session(str(args.get("session_id") or "default"))
    tab_id, page = sessions.resolve_tab(session, args.get("tab_id"))
    direction = ScrollDirection(str(args.get("direction") or "down"))
    amount = int(args.get("amount_px") or 600)

    if args.get("locator"):
        loc_model = BrowserLocator.model_validate(args["locator"])
        pw_loc, _ = resolve_playwright_locator(page, loc_model)
        if pw_loc is not None:
            pw_loc.scroll_into_view_if_needed()

    if direction == ScrollDirection.TOP:
        page.evaluate("() => window.scrollTo(0, 0)")
    elif direction == ScrollDirection.BOTTOM:
        page.evaluate("() => window.scrollTo(0, document.body ? document.body.scrollHeight : 0)")
    else:
        dx = amount if direction == ScrollDirection.RIGHT else (-amount if direction == ScrollDirection.LEFT else 0)
        dy = amount if direction == ScrollDirection.DOWN else (-amount if direction == ScrollDirection.UP else 0)
        page.evaluate("(d) => window.scrollBy(d.dx, d.dy)", {"dx": dx, "dy": dy})

    pos = page.evaluate("() => ({x: Math.round(window.scrollX || 0), y: Math.round(window.scrollY || 0)})")
    post_state, _vis, _hd, _els, _warn = inspect_dom_snapshot(page, session_id=session.session_id, tab_id=tab_id)
    session.last_states[tab_id] = post_state
    return {
        "scrolled": True,
        "scroll_x": int(pos.get("x", 0)),
        "scroll_y": int(pos.get("y", 0)),
        "state": post_state.model_dump(mode="json"),
    }
