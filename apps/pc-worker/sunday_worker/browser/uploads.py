"""PathSafetyGuard-bound file upload handler for Phase 4 Browser."""

from __future__ import annotations

from typing import Any, Dict, Sequence
from pathlib import Path

from sunday.browser.contracts import BrowserLocator
from sunday.files.path_safety import PathSafetyError, PathSafetyGuard
from sunday.tools.contracts import ToolError

from .actions import _assert_fresh_page_state, resolve_playwright_locator
from .dom import inspect_dom_snapshot
from .sessions import BrowserSessionManager


def upload_approved_file(
    sessions: BrowserSessionManager,
    args: Dict[str, Any],
    *,
    approved_roots: Sequence[str | Path],
) -> Dict[str, Any]:
    session = sessions.get_session(str(args.get("session_id") or "default"))
    tab_id, page = sessions.resolve_tab(session, args.get("tab_id"))
    _assert_fresh_page_state(page, session, tab_id, args.get("expected_state_hash"))

    guard = PathSafetyGuard(approved_roots)
    try:
        resolved_file = guard.resolve_and_validate(str(args["file_path"]), must_exist=True)
    except PathSafetyError as exc:
        raise ToolError(exc.detail.code, exc.detail.message) from exc
    if not resolved_file.is_file():
        raise ToolError("validation_error", f"Upload target is not a regular file: {resolved_file}")

    loc_model = BrowserLocator.model_validate(args["locator"])
    pw_loc, strat_used = resolve_playwright_locator(page, loc_model)
    if pw_loc is None:
        raise ToolError("validation_error", "browser.upload requires a semantic or CSS file input locator")
    timeout_ms = int(args.get("timeout_ms") or 10000)

    try:
        pw_loc.set_input_files(str(resolved_file), timeout=timeout_ms)
        attached = pw_loc.evaluate(
            "el => (el.files && el.files.length > 0) ? el.files[0].name : ''"
        )
    except Exception as exc:
        raise ToolError("element_action_failed", f"Upload via {strat_used} failed: {exc}", retryable=True) from exc

    verified = bool(attached) and str(attached) == resolved_file.name
    post_state, _vis, _hd, _els, _warn = inspect_dom_snapshot(page, session_id=session.session_id, tab_id=tab_id)
    session.last_states[tab_id] = post_state
    return {
        "uploaded": verified,
        "bound_file_path": str(resolved_file),
        "uploaded_filename": str(attached or ""),
        "state": post_state.model_dump(mode="json"),
        "verified": verified,
    }
