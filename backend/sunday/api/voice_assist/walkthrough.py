"""Walkthrough scroll-permission voice reply handling for voice_fast_assist."""
from __future__ import annotations

import logging
import re
from typing import Any, Dict, Optional

from sunday.api import runtime
from sunday.api.voice_assist.context import VoiceAssistContext, finish_voice_response

logger = logging.getLogger("sunday.api.voice_assist.walkthrough")

_WT_YES_RE = re.compile(
    r"\b(?:yes|yeah|yep|yup|sure|okay|ok|go\s+ahead|do\s+it|please|scroll(?:\s+down)?|"
    r"keep\s+(?:scrolling|going)|auto[\s-]?scroll|automatically|continue|next(?:\s+(?:topic|section|one))?|proceed)\b",
    re.IGNORECASE,
)
_WT_ONCE_RE = re.compile(r"\b(?:just\s+once|only\s+once|one\s+time|once)\b", re.IGNORECASE)
_WT_NO_RE = re.compile(
    r"\b(?:no|nope|nah|stop(?:\s+scrolling)?|don'?t(?:\s+scroll)?|do\s+not(?:\s+scroll)?|"
    r"pause|stay\s+here|not\s+now|manual|i'?ll\s+scroll|cancel|that'?s\s+(?:enough|all)|all\s+good)\b",
    re.IGNORECASE,
)


def handle_walkthrough_scroll_reply(ctx: VoiceAssistContext) -> Optional[Dict[str, Any]]:
    """Handle yes/no/stop auto-scroll replies when a guided walkthrough is awaiting or active."""
    def _emit_wt_ws(ev: str, data: Dict[str, Any]) -> None:
        try:
            acc_val = runtime._account_id(ctx.auth) if ctx.auth is not None else None
            runtime._emit_ws_raw(acc_val, ev, None, data)
        except Exception as exc:
            logger.debug("Walkthrough WS emit skipped: %s", exc)

    raw_wt_cmd = str(ctx.parsed.get("command") or ctx.transcript).strip()
    if ctx.awaiting_scroll:
        if _WT_NO_RE.search(raw_wt_cmd) and not _WT_YES_RE.search(raw_wt_cmd):
            ctx.tracker.resolve_scroll_permission(granted=False, auto_scroll=False, source="orb", emit_callback=_emit_wt_ws)
            return finish_voice_response(
                ctx,
                {
                    "wake_detected": True,
                    "open_app": False,
                    "dismiss_orb": True,
                    "handled_fast": True,
                    "action": "walkthrough_scroll_denied",
                    "walkthrough_scroll_granted": False,
                    "auto_scroll": False,
                    "reply": "Okay, I'll stay here. Scroll whenever you're ready.",
                },
                conversation_turn=False,
            )
        if _WT_YES_RE.search(raw_wt_cmd):
            auto_sc = not bool(_WT_ONCE_RE.search(raw_wt_cmd))
            ctx.tracker.resolve_scroll_permission(granted=True, auto_scroll=auto_sc, source="orb", emit_callback=_emit_wt_ws)
            return finish_voice_response(
                ctx,
                {
                    "wake_detected": True,
                    "open_app": False,
                    "dismiss_orb": True,
                    "handled_fast": True,
                    "action": "walkthrough_scroll_granted",
                    "walkthrough_scroll_granted": True,
                    "auto_scroll": auto_sc,
                    "reply": "Scrolling down and continuing automatically." if auto_sc else "Scrolling down to the next section.",
                },
                conversation_turn=False,
            )
        ctx.tracker.resolve_scroll_permission(granted=False, auto_scroll=False, source="orb_redirect", emit_event=False)
    elif ctx.wt_state.get("active"):
        if re.match(r"^\s*(?:stop|pause)\s+(?:auto[\s-]?)?scrolling\b", raw_wt_cmd, re.IGNORECASE):
            ctx.tracker.resolve_scroll_permission(granted=False, auto_scroll=False, source="orb", emit_callback=_emit_wt_ws)
            return finish_voice_response(
                ctx,
                {
                    "wake_detected": True,
                    "open_app": False,
                    "dismiss_orb": True,
                    "handled_fast": True,
                    "action": "walkthrough_scroll_denied",
                    "walkthrough_scroll_granted": False,
                    "auto_scroll": False,
                    "reply": "Stopped auto-scrolling.",
                },
                conversation_turn=False,
            )
        if re.search(r"\b(?:keep\s+scrolling\s+automatically|auto[\s-]?scroll)\b", raw_wt_cmd, re.IGNORECASE):
            ctx.tracker.resolve_scroll_permission(granted=True, auto_scroll=True, source="orb", emit_callback=_emit_wt_ws)
            return finish_voice_response(
                ctx,
                {
                    "wake_detected": True,
                    "open_app": False,
                    "dismiss_orb": True,
                    "handled_fast": True,
                    "action": "walkthrough_scroll_granted",
                    "walkthrough_scroll_granted": True,
                    "auto_scroll": True,
                    "reply": "Auto-scrolling enabled.",
                },
                conversation_turn=False,
            )
    return None
