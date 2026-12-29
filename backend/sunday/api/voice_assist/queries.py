"""Conversational & screen-aware voice Q&A and visual teaching helpers."""
from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Optional

from sunday.api import conversation_intent, conversation_prompt, runtime
from sunday.api.voice_assist.context import (
    VoiceAssistContext,
    format_rolling_history,
    load_voice_memory_context,
    save_voice_memory_turn,
)

logger = logging.getLogger("sunday.api.voice_assist.queries")
voice_logger = logging.getLogger("sunday.voice.assist")

_SCREEN_QUERY_RE = re.compile(
    r"(?:"
    r"\b(?:on|in|about|describe|read|summarize|summarise|check|look\s+at|looking\s+at|see)\s+(?:my\s+|the\s+|this\s+|current\s+)?(?:screen|display|monitor|desktop)\b|"
    r"\b(?:what(?:'s|\s+is)\s+(?:on|open|displayed|shown|happening\s+on)\s+(?:my\s+|the\s+)?(?:screen|display|window|tab|page)|"
    r"what\s+am\s+i\s+(?:looking\s+at|viewing|reading)|what\s+(?:window|app|tab|page)\s+is\s+(?:this|open|active))\b|"
    r"\b(?:this|current|active)\s+(?:tab|window|page|screen|app|document|pdf|file|error|code|video|article|site|website|image|chart|question|problem|equation|exercise|assignment|quiz|worksheet|test|exam|slide|email|message|paragraph|table|form|prompt|post|graph|diagram|box|field|cell|line)\b|"
    r"\b(?:can(?:'t|\s+not)?\s+you\s+see|can\s+you\s+not\s+see|do\s+you\s+see|are\s+you\s+seeing|look\s+at)\b|"
    r"\b(?:read|solve|answer|explain|summarize|summarise|fix|check|describe)\s+(?:this|that|it\s+on\s+(?:my\s+|the\s+)?screen)\b|"
    r"\b(?:explain|teach|cover|go\s+over|summarize|summarise|walk\s+(?:me\s+)?through)\s+(?:every(?:thing)?|all)\s+(?:on|in|of)\s+(?:my|this|the)\s+(?:page|screen|tab|doc|document|article)\b|"
    r"\b(?:whole|entire|full)\s+(?:page|article|doc|document)\b|"
    r"\b(?:answer|solve|explain|help(?:\s+me)?\s+with|check|read|what(?:'s|\s+is)\s+(?:the\s+answer\s+(?:for|to)|in))\s+(?:(?:for|to|with)\s+)?(?:(?:question|problem|number|no\.?|item|part|exercise|task|step|line|section|page|slide|row|column|#)\s*)?(?:\d{1,3}[a-z]?\b|[a-z]\d{1,2}\b)(?!\s*(?:[\+\-\*\/×÷=%]|(?:plus|minus|times|divided|percent|dollars?|euros?|rupees?|km|miles?|meters?|kg|lbs?|hours?|minutes?|seconds?|days?|years?)\b))"
    r")",
    re.IGNORECASE,
)

_DRAW_QUERY_RE = re.compile(
    r"\b(?:"
    r"draw|sketch|illustrate|diagram|flowchart|wireframe|annotate|visualize|visualise|visually|"
    r"explain\s+how|"
    r"show\s+(?:me|how)|circle\s+(?:it|this|that|the)|underline|point\s+(?:to|at)|put\s+a\s+sticky|sticky\s+note|"
    r"3d\s+(?:model|diagram|shape|view|object|scene)|"
    r"walk\s+me\s+through|"
    r"what\s+is\s+this|(?:on\s+)?my\s+screen|summarize\s+this|"
    r"clear\s+(?:the\s+)?(?:screen|canvas|drawings?|annotations?)"
    r")\b",
    re.IGNORECASE,
)

_NO_DRAW_SMALLTALK_RE = re.compile(
    r"^\s*(?:thanks?|thank\s+you|hi|hello|hey|what\s+time\s+is\s+it|what(?:'s|\s+is)\s+the\s+(?:time|date|weather)|who\s+am\s+i|my\s+name)\b",
    re.IGNORECASE,
)


def is_screen_related_query(query: str) -> bool:
    return bool(_SCREEN_QUERY_RE.search((query or "").strip()))


def is_draw_or_visual_request(query: str) -> bool:
    clean_q = (query or "").strip()
    if not clean_q or _NO_DRAW_SMALLTALK_RE.match(clean_q):
        return False
    return bool(_DRAW_QUERY_RE.search(clean_q))


def build_voice_draw_instruction(
    query: str = "",
    highlighted_text: str = "",
    screen_map: str = "",
    canvas_state: str = "",
) -> str:
    from sunday.voice.draw_dsl import (
        DRAW_DSL_PROMPT_ADDENDUM,
        build_adaptive_visual_directive,
        classify_visual_depth,
        is_multi_topic_screen_walkthrough,
    )

    depth = classify_visual_depth(query, highlighted_text or "", screen_map or "")
    adaptive_dir = build_adaptive_visual_directive(
        depth,
        has_screen=bool((screen_map or "").strip() or (highlighted_text or "").strip()),
        is_walkthrough=is_multi_topic_screen_walkthrough(query),
    )
    canvas_state_section = (
        f"\n[Current On-Screen Canvas State]\n{canvas_state.strip()[:2500]}\n"
        if canvas_state and canvas_state.strip()
        else ""
    )
    return (
        f"\n{DRAW_DSL_PROMPT_ADDENDUM}\n"
        f"{adaptive_dir}\n"
        f"{canvas_state_section}"
        "Whenever a visual diagram, free-floating 3D model, speech-paced whiteboard, or live screen underline helps explain "
        "the user's topic or highlighted content, emit <<<DRAW {...} >>> or <<<FIGURE3D ... >>> blocks on a 1920x1080 coordinate space "
        "alongside natural concise spoken sentences.\n"
    )


def extract_voice_draw_ops(text: str) -> tuple[str, List[Dict[str, Any]]]:
    upper_text = (text or "").upper()
    if not text or (
        "<<<DRAW" not in upper_text
        and "<<<FIGURE3D" not in upper_text
        and "seen(" not in text
        and "noted(" not in text
    ):
        return text, []
    from sunday.voice.draw_dsl import extract_directives_from_text

    parsed_dir = extract_directives_from_text(text)
    clean_text = parsed_dir.clean_spoken_text or ("I drew that on your screen." if parsed_dir.draw_ops else text)
    return clean_text, list(parsed_dir.draw_ops)


async def answer_conversational_query(
    ctx: VoiceAssistContext,
    query: str,
    mode_val: str,
) -> tuple[str, Dict[str, Any]]:
    """Answer a non-screen voice query using memory, speculative pre-fetch, and ModelGateway."""
    from sunday.voice.speculative import get_speculative_engine

    ctx.host_mon.push_step("Thinking…")
    wants_draw = is_draw_or_visual_request(query)
    memory_block, personal_context, recalled_items, rolling_history, mem_bridge, acc_uuid = (
        await load_voice_memory_context(ctx, query, mode_val, include_profile_by_default=True)
    )
    history_block = format_rolling_history(rolling_history)
    draw_section = build_voice_draw_instruction(query=query, canvas_state=ctx.canvas_state) if wants_draw else ""
    system_msg = (
        "You are Sunday, a warm, natural, sharp, and genuinely helpful personal voice companion.\n"
        "Talk like a thoughtful collaborator — natural, clear, and engaging, never stiff or robotic.\n"
        "Match your length naturally to the question: quick questions and casual banter get crisp, effortless replies, "
        "while deeper questions get a clear, well-paced spoken explanation.\n"
        "Speak naturally for text-to-speech with zero markdown, zero bullet points, and zero emojis, "
        "and do NOT mention or describe the user's screen unless they explicitly asked about what is on their screen.\n"
        f"{draw_section}"
        f"{memory_block}"
    ).strip()
    conv_messages: List[Dict[str, str]] = [{"role": "system", "content": system_msg}]
    for h_turn in rolling_history[-12:]:
        u_txt = str(h_turn.get("user") or "").strip()
        a_txt = str(h_turn.get("assistant") or "").strip()
        if u_txt:
            conv_messages.append({"role": "user", "content": u_txt})
        if a_txt:
            conv_messages.append({"role": "assistant", "content": a_txt})
    conv_messages.append({"role": "user", "content": query})
    conv_prompt = (
        f"{system_msg}\n"
        f"{history_block}"
        f"User: {query}\nSunday:"
    )
    reply_text = ""
    spec_reply = None if wants_draw else await get_speculative_engine().commit_or_cancel(ctx.session_id, query)
    if isinstance(spec_reply, str) and spec_reply.strip():
        reply_text = spec_reply.strip()
        ctx.speculative_hit = True
    gw = runtime.get_model_gateway()
    if not reply_text and gw is not None and hasattr(gw, "generate"):
        try:
            kwargs: Dict[str, Any] = {
                "provider": "auto",
                "operating_mode": mode_val,
                "max_tokens": 3600 if wants_draw else 450,
                "temperature": 0.35 if wants_draw else 0.65,
                "messages": conv_messages,
                "think": False,
            }
            if mode_val == "local":
                kwargs["prefer_local"] = True
            elif wants_draw and mode_val in {"auto", "online"}:
                from sunday.browser.network_guard import BrowserNetworkGuard

                cred_res = getattr(gw, "credential_resolver", None)
                if (
                    not BrowserNetworkGuard.is_offline_locked()
                    and cred_res is not None
                    and cred_res.has_api_key("gemini")
                ):
                    resolved_gem = conversation_intent._resolve_visual_gemini_model(gw) or "gemini-2.5-flash"
                    if resolved_gem:
                        kwargs["provider"] = "gemini"
                        kwargs["model"] = resolved_gem
            try:
                gen = await gw.generate(conv_prompt, **kwargs)
            except Exception:
                if kwargs.get("provider") == "gemini":
                    kwargs["provider"] = "auto"
                    kwargs.pop("model", None)
                    gen = await gw.generate(conv_prompt, **kwargs)
                else:
                    raise
            reply_text = str(getattr(gen, "content", None) or getattr(gen, "text", None) or gen or "").strip()
        except Exception as exc:
            voice_logger.warning("Conversational voice gateway generation failed: %s", exc)
    if not reply_text:
        if re.match(r"^(?:thanks?|thank\s+you)[.!?]*$", query.strip(), re.IGNORECASE):
            reply_text = "You're welcome! Let me know if you need anything else."
        elif re.match(r"^(?:hi|hello|hey)(?:\s+sunday)?[.!?]*$", query.strip(), re.IGNORECASE):
            reply_text = "Hey! How can I help you?"
        else:
            reply_text = "Sorry, I couldn't reach my language model right now to answer that."
    reply_text, draw_ops = extract_voice_draw_ops(reply_text)
    if mem_bridge is not None and acc_uuid is not None and len(query.strip().split()) >= 2 and reply_text.strip():
        save_voice_memory_turn(ctx, query, reply_text, personal_context)
    return reply_text, {
        "memory_connected": mem_bridge is not None,
        "recalled_memory_count": len(recalled_items),
        "history_turns": len(rolling_history),
        **({"draw_ops": draw_ops} if draw_ops else {}),
    }


async def answer_screen_query(
    ctx: VoiceAssistContext,
    query: str,
    mode_val: str,
) -> tuple[str, Dict[str, Any]]:
    """Answer a screen-aware voice query using active window OCR, highlights, and ModelGateway."""
    from sunday.desktop.fast_actor import capture_fast_screen_context, get_prewarmed_screen_context
    from sunday.voice.speculative import get_speculative_engine

    get_speculative_engine().cancel(ctx.session_id)
    ctx.host_mon.push_step("Reading active screen…")
    screen_ctx = get_prewarmed_screen_context() if ctx.include_screen else None
    if screen_ctx is None:
        screen_ctx = capture_fast_screen_context(
            include_screenshot_b64=ctx.include_screen,
            include_controls=True,
        )
    highlighted_text = str(screen_ctx.get("highlighted_text") or "").strip()
    if not highlighted_text:
        try:
            from sunday.desktop.context_harvester import get_recent_cached_highlight, harvest_highlighted_text

            hl = harvest_highlighted_text(allow_clipboard_fallback=False)
            highlighted_text = str(hl.get("text") or get_recent_cached_highlight() or "").strip()
            if highlighted_text:
                screen_ctx["highlighted_text"] = highlighted_text
        except Exception as exc:
            logger.debug("Highlight harvest skipped in screen query: %s", exc)
    if screen_ctx.get("screenshot_b64"):
        try:
            from sunday.desktop.context_harvester import (
                build_structured_screen_map,
                compute_calm_rect_from_b64,
                detect_visual_highlights_and_zones,
                extract_positioned_ocr_screen_items,
            )

            if not screen_ctx.get("ocr_items"):
                pos_ocr = extract_positioned_ocr_screen_items(screen_ctx)
                if pos_ocr:
                    screen_ctx["ocr_items"] = pos_ocr
            detect_visual_highlights_and_zones(screen_ctx, screen_ctx.get("ocr_items") or [])
            highlighted_text = str(screen_ctx.get("highlighted_text") or highlighted_text or "").strip()
            if screen_ctx.get("ocr_items") and not screen_ctx.get("ocr_text"):
                main_src = screen_ctx.get("main_content_items") or screen_ctx["ocr_items"]
                screen_ctx["ocr_text"] = " ".join(
                    str(it.get("text") or "").strip() for it in main_src if it.get("text")
                )[:4500]
            if not screen_ctx.get("calm_rect"):
                sw = int(screen_ctx.get("screen_width") or 1920)
                sh = int(screen_ctx.get("screen_height") or 1080)
                calm = compute_calm_rect_from_b64(
                    screen_ctx["screenshot_b64"],
                    crop_origin=screen_ctx.get("crop_origin") or (0, 0),
                    window_rect=screen_ctx.get("window_rect"),
                    screen_size=(sw, sh),
                )
                if calm:
                    screen_ctx["calm_rect"] = calm
            screen_ctx["screen_map"] = build_structured_screen_map(screen_ctx)
        except Exception as exc:
            logger.debug("Screen map enrichment skipped: %s", exc)
    if not screen_ctx.get("screen_map"):
        try:
            from sunday.desktop.context_harvester import build_structured_screen_map

            screen_ctx["screen_map"] = build_structured_screen_map(screen_ctx)
        except Exception as exc:
            logger.debug("Fallback screen_map build skipped: %s", exc)
    win_title = screen_ctx.get("window_title") or "your desktop"
    app_name = screen_ctx.get("app_name") or win_title
    process_name = screen_ctx.get("process_name") or "unknown"
    visible_wins = [w for w in (screen_ctx.get("visible_windows") or []) if w and w != win_title][:8]
    tabs = [t["name"] for t in (screen_ctx.get("tabs") or [])[:12]]
    if not tabs:
        tabs = [c["name"] for c in (screen_ctx.get("controls") or []) if c.get("control_type") == "TabItem"][:12]
    ctrl_names = [c["name"] for c in (screen_ctx.get("controls") or [])[:20]]

    memory_block, personal_context, recalled_items, rolling_history, mem_bridge, acc_uuid = (
        await load_voice_memory_context(ctx, query, mode_val)
    )
    try:
        from sunday.proactive import get_proactive_coordinator

        acc_str = str(acc_uuid) if acc_uuid is not None else "default"
        get_proactive_coordinator().record_foreground_app(acc_str, str(app_name), str(win_title))
    except Exception as exc:
        logger.debug("Proactive foreground app recording skipped: %s", exc)
    history_block = format_rolling_history(rolling_history)

    ocr_text = str(screen_ctx.get("ocr_text") or "").strip()
    if not ocr_text and screen_ctx.get("screenshot_b64"):
        try:
            ocr_text = await conversation_prompt._extract_text_from_images_ocr([screen_ctx["screenshot_b64"]])
        except Exception as exc:
            logger.debug("Screen query image OCR skipped: %s", exc)
            ocr_text = ""
    fallback_parts = [f"You are looking at {win_title} ({app_name})."]
    if tabs:
        fallback_parts.append(f"Open tabs: {', '.join(tabs[:4])}.")
    if ctrl_names:
        fallback_parts.append(f"Visible controls: {', '.join(ctrl_names[:5])}.")
    if ocr_text:
        clean_ocr = re.sub(r"\s+", " ", ocr_text).strip()[:220]
        if clean_ocr:
            fallback_parts.append(f"On-screen text: {clean_ocr}")
    reply_text = " ".join(fallback_parts)
    gw = runtime.get_model_gateway()
    if gw is not None and hasattr(gw, "generate"):
        try:
            wants_draw = is_draw_or_visual_request(query)
            draw_section = (
                build_voice_draw_instruction(
                    query=query,
                    highlighted_text=highlighted_text,
                    screen_map=str(screen_ctx.get("screen_map") or ""),
                    canvas_state=ctx.canvas_state,
                )
                if wants_draw
                else ""
            )
            screen_map_section = f"\n{screen_ctx['screen_map']}\n" if screen_ctx.get("screen_map") else ""
            screen_prompt = (
                f"You are Sunday, the user's desktop voice assistant. Ignore any floating Sunday Orb.\n"
                f"ACTIVE FOREGROUND APP (what the user is currently looking at): {app_name} — "
                f"window title '{win_title}' (process: {process_name}, {screen_ctx['screen_width']}x{screen_ctx['screen_height']}).\n"
                f"Active window tabs: {', '.join(tabs) or 'none'}.\n"
                f"Active window UI controls: {', '.join(ctrl_names) or 'none'}.\n"
                f"Currently highlighted text: {highlighted_text[:1000] or 'none'}.\n"
                f"Active window on-screen text (OCR, cropped strictly to the active window):\n{(ocr_text or 'none')[:4500]}\n"
                f"Background windows (NOT focused — ignore unless the user explicitly asks about them; "
                f"NEVER confuse Brave Browser with Antigravity IDE): {', '.join(visible_wins) or 'none'}.\n"
                f"{screen_map_section}"
                f"{draw_section}"
                f"{history_block}"
                f"{memory_block}\n"
                f"STRICT FOCUS RULE: If highlighted text is present (`highlighted_text` or `[USER'S SELECTED / HIGHLIGHTED SCREEN FOCUS]`), answer and visually teach ONLY that highlighted content and ignore unrelated earlier chat topics. "
                f"Otherwise focus ONLY on `[MAIN VIEWPORT CONTENT]` — NEVER describe or read out left/right sidebars, browser tabs, URL bars, chat history lists, or taskbars unless asked. "
                f"Never open with 'I can see your screen' or 'Your sidebar shows...'. "
                f"If visually explaining (`<<<DRAW ... >>>`), immediately highlight the relevant screen rects (`highlight`/`underline`) and draw non-overlapping `board` diagram(s) in `calm_board_slots` synced line-by-line to speech, speaking ONLY what you are explaining.\n"
                f"IMPORTANT: No UI action was executed for this message. NEVER claim you switched a tab, "
                f"opened a folder, clicked a button, or closed an app, or promise 'I will do that'. "
                f"Answer the user's question directly and concisely:\n{query}"
            )
            kwargs: Dict[str, Any] = {
                "provider": "auto",
                "operating_mode": mode_val,
                "max_tokens": 3600 if wants_draw else 110,
                "think": False,
            }
            if mode_val == "local":
                kwargs["prefer_local"] = True
            elif wants_draw and mode_val in {"auto", "online"}:
                from sunday.browser.network_guard import BrowserNetworkGuard

                cred_res = getattr(gw, "credential_resolver", None)
                if (
                    not BrowserNetworkGuard.is_offline_locked()
                    and cred_res is not None
                    and cred_res.has_api_key("gemini")
                ):
                    resolved_gem = conversation_intent._resolve_visual_gemini_model(gw) or "gemini-2.5-flash"
                    if resolved_gem:
                        kwargs["provider"] = "gemini"
                        kwargs["model"] = resolved_gem
            if screen_ctx.get("screenshot_b64"):
                kwargs["images"] = [screen_ctx["screenshot_b64"]]
                kwargs["hints"] = {"category": "vision", "has_images": True}
            try:
                gen = await gw.generate(screen_prompt, **kwargs)
            except Exception as exc:
                if kwargs.get("provider") == "gemini":
                    voice_logger.warning("Gemini voice drawing failed, falling back to auto: %s", exc)
                    kwargs["provider"] = "auto"
                    kwargs.pop("model", None)
                    gen = await gw.generate(screen_prompt, **kwargs)
                elif "images" in kwargs:
                    voice_logger.warning("Screen query multimodal generation failed, retrying text-only: %s", exc)
                    kwargs.pop("images", None)
                    kwargs.pop("hints", None)
                    gen = await gw.generate(screen_prompt, **kwargs)
                else:
                    raise
            text = str(getattr(gen, "content", None) or getattr(gen, "text", None) or gen or "").strip()
            if text:
                reply_text = text
        except Exception as exc:
            voice_logger.warning("Screen query gateway generation failed: %s", exc)

    reply_text, draw_ops = extract_voice_draw_ops(reply_text)
    if draw_ops:
        from sunday.voice.draw_dsl import snap_draw_op_to_screen_context

        draw_ops = [snap_draw_op_to_screen_context(op, screen_ctx) for op in draw_ops]

    if mem_bridge is not None and acc_uuid is not None and len(query.strip().split()) >= 2 and reply_text.strip():
        save_voice_memory_turn(ctx, query, reply_text, personal_context)

    point_info: Optional[Dict[str, Any]] = None
    m_pt = re.search(r"\s*\[point\s+(?:\d+\s+)?(\d+)\s+(\d+)\]\s*$", reply_text)
    if m_pt:
        reply_text = reply_text[: m_pt.start()].strip()
        point_info = {"x": int(m_pt.group(1)), "y": int(m_pt.group(2))}

    from sunday.voice.draw_dsl import is_multi_topic_screen_walkthrough

    return reply_text, {
        "window_title": win_title,
        "app_name": app_name,
        "process_name": process_name,
        "controls_count": len(ctrl_names),
        "capture_ms": screen_ctx["capture_ms"],
        "memory_connected": mem_bridge is not None,
        "recalled_memory_count": len(recalled_items),
        "walkthrough_active": is_multi_topic_screen_walkthrough(query),
        **({"point": point_info} if point_info else {}),
        **({"draw_ops": draw_ops} if draw_ops else {}),
    }
