"""Mode escalation, clipboard/screen/research summarization, Tier-2 tool planner, and Q&A fallback."""
from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any, Dict, List, Optional

from sunday.api import runtime
from sunday.api.voice_assist.context import (
    VoiceAssistContext,
    finish_voice_response,
    format_rolling_history,
    save_voice_memory_turn,
    summarize_with_gateway,
)
from sunday.api.voice_assist.queries import (
    answer_conversational_query,
    answer_screen_query,
    is_screen_related_query,
)
from sunday.api.voice_assist.research import fetch_realtime_research

logger = logging.getLogger("sunday.api.voice_assist.fallback")
voice_logger = logging.getLogger("sunday.voice.assist")

_ACTION_INTENT_HINT_RE = re.compile(
    r"\b(?:"
    r"open|close|quit|exit|switch|go\s+to|click|tap|press|search|look\s+up|"
    r"pull\s+up|bring\s+up|launch|jump|navigate|minimize|maximise|maximize|"
    r"snap|screenshot|copy|paste|cut|type|write|append|create|make|read|"
    r"list|find|move|rename|delete|remove|zip|unzip|extract|grep|codebase|"
    r"git|run|execute|test|file|info|lock|mute|unmute|"
    r"scroll|comments?|pdf|page|zoom|bookmark|history|extensions?|settings|downloads?|"
    r"devtools|developer|inspect|source|refresh|reload|print|save|"
    r"fullscreen|captions?|subtitles?|theater|rewind|forward|incognito|url|"
    r"volume|play|pause|skip|sound|audio|tab|folder|directory|window|"
    r"toggle|activate|icon|button|menu|checkbox|slider|subscribe|remember"
    r")\b",
    re.IGNORECASE,
)

_READ_ONLY_QUESTION_RE = re.compile(
    r"^\s*(?:what|why|how|who|when|where|which|is\s+there|are\s+there|is\s+it|are\s+you|"
    r"do\s+you|did\s+you|have\s+you|can\s+you\s+(?:see|read|check|find|tell|explain|summarize|summarise)|"
    r"could\s+you\s+(?:see|read|check|find|tell|explain|summarize|summarise)|"
    r"tell\s+me\s+(?:about|a|how|why|what)|explain|thanks?(?:\s+you)?|thank\s+you|hello|hi|hey)\b",
    re.IGNORECASE,
)

_MUTATING_C3_TOOLS = frozenset({
    "delete_path", "write_file", "append_file", "move_file",
    "rename_path", "copy_file", "create_dir", "zip_path", "unzip_path",
    "read_file", "list_dir", "find_files", "grep_code", "file_info",
    "run_command", "git_command", "close_app", "hotkey", "type_text",
    "click_ui", "visual_click",
})


async def _handle_clipboard_screen_research(ctx: VoiceAssistContext, cmd: str) -> Optional[Dict[str, Any]]:
    from sunday.desktop.fast_actor import _normalize_voice_command, get_clipboard_text

    norm_cmd = _normalize_voice_command(cmd)
    if re.match(
        r"^(?:summarize|summarise|sum\s+up|explain)\s+(?:the\s+|my\s+)?(?:clipboard|copied\s+text|what\s+i\s+copied)[.!?]*$",
        norm_cmd,
        re.IGNORECASE,
    ):
        clip_txt = get_clipboard_text().strip()
        if not clip_txt:
            return finish_voice_response(
                ctx,
                {
                    "wake_detected": ctx.parsed["wake_detected"],
                    "open_app": False,
                    "dismiss_orb": False,
                    "handled_fast": True,
                    "action": "summarize_clipboard",
                    "reply": "Your clipboard is currently empty.",
                },
                conversation_turn=True,
            )
        clip_prompt = (
            "You are Sunday, the user's desktop voice assistant. "
            "Summarize the copied clipboard text below clearly in 2 short spoken sentences:\n\n"
            f"{clip_txt[:3000]}"
        )
        clip_summary = await summarize_with_gateway(
            clip_prompt,
            mode_val=ctx.current_mode,
            fallback=clip_txt[:220],
            max_tokens=160,
        )
        save_voice_memory_turn(ctx, cmd, clip_summary)
        return finish_voice_response(
            ctx,
            {
                "wake_detected": ctx.parsed["wake_detected"],
                "open_app": False,
                "dismiss_orb": False,
                "handled_fast": True,
                "action": "summarize_clipboard",
                "reply": clip_summary,
            },
            conversation_turn=True,
        )

    if re.match(
        r"^(?:summarize|summarise|sum\s+up|give\s+me\s+a\s+summary\s+of|describe|read|explain)\s+"
        r"(?:this|this\s+(?:page|article|screen|window|document|pdf|tab|app)|what(?:'s|\s+is)\s+on\s+(?:my\s+|the\s+)?screen|the\s+(?:screen|page|active\s+window|current\s+(?:page|window|tab|screen))|my\s+screen)[.!?]*$",
        norm_cmd,
        re.IGNORECASE,
    ):
        screen_summary, sc_meta = await answer_screen_query(
            ctx,
            "Summarize the main content currently shown on my active window in 2-3 concise spoken sentences.",
            ctx.current_mode,
        )
        return finish_voice_response(
            ctx,
            {
                "wake_detected": ctx.parsed["wake_detected"],
                "open_app": False,
                "dismiss_orb": False,
                "handled_fast": False,
                "current_mode": ctx.current_mode,
                "action": "summarize_screen",
                "screen_context": sc_meta,
                "reply": screen_summary,
            },
            conversation_turn=True,
        )

    m_res = re.match(
        r"^(?:research|do\s+(?:some\s+)?research\s+(?:on|about)|investigate|summarize|summarise|give\s+me\s+a\s+summary\s+of)"
        r"\s+(?:about\s+|on\s+)?(.+?)[.!?]*$",
        norm_cmd,
        re.IGNORECASE,
    )
    if m_res:
        topic = m_res.group(1).strip()
        research_res = await fetch_realtime_research(topic)
        if research_res.get("offline_locked"):
            return finish_voice_response(
                ctx,
                {
                    "wake_detected": ctx.parsed["wake_detected"],
                    "open_app": False,
                    "dismiss_orb": False,
                    "handled_fast": True,
                    "action": "realtime_research",
                    "sources": [],
                    "reply": "Offline Lock is enabled, so I cannot run live web research right now.",
                },
                conversation_turn=True,
            )
        sources = list(research_res.get("sources") or [])
        if not sources:
            return finish_voice_response(
                ctx,
                {
                    "wake_detected": ctx.parsed["wake_detected"],
                    "open_app": False,
                    "dismiss_orb": False,
                    "handled_fast": True,
                    "action": "realtime_research",
                    "sources": [],
                    "reply": f"I couldn't reach live research sources for {topic} right now. Say 'search for {topic}' to open it in Brave.",
                },
                conversation_turn=True,
            )
        src_block = "\n".join(
            f"[{idx}] {s['title']} ({s['source']}): {s['summary']}"
            for idx, s in enumerate(sources, start=1)
        )
        res_prompt = (
            "You are Sunday, the user's desktop voice assistant. "
            "Using ONLY the real-time web extracts below, give a direct, factual 2-3 sentence spoken summary "
            "for TTS. Do NOT invent any fact not present in the extracts.\n\n"
            f"Topic: {topic}\n\nSources:\n{src_block[:3200]}"
        )
        fallback_summary = f"According to {sources[0]['source']}, {sources[0]['summary'][:220]}"
        res_reply = await summarize_with_gateway(
            res_prompt,
            mode_val=ctx.current_mode,
            fallback=fallback_summary,
            max_tokens=170,
        )
        save_voice_memory_turn(ctx, cmd, res_reply)
        return finish_voice_response(
            ctx,
            {
                "wake_detected": ctx.parsed["wake_detected"],
                "open_app": False,
                "dismiss_orb": False,
                "handled_fast": True,
                "action": "realtime_research",
                "topic": topic,
                "sources": [{"title": s["title"], "source": s["source"], "url": s["url"]} for s in sources],
                "reply": res_reply,
            },
            conversation_turn=True,
        )
    return None


async def _run_tier2_tool_planner(ctx: VoiceAssistContext, cmd: str) -> Optional[Dict[str, Any]]:
    from sunday.desktop.fast_actor import (
        _collect_foreground_uia_controls,
        _collect_window_tabs,
        _foreground_window_meta,
        _get_visible_windows,
        dispatch_structured_tool_call,
        visual_ground_and_click,
    )
    from sunday.desktop.pc_actions import execute_multi_step_plan, execute_pc_tool
    from sunday.voice import voice_session_manager
    from sunday.voice.assistant_router import evaluate_voice_action_permission

    gw = runtime.get_model_gateway()
    if gw is None or not hasattr(gw, "generate"):
        return None

    fg = _foreground_window_meta()
    fg_hwnd = int(fg.get("hwnd") or 0)
    fg_tabs = [t["name"] for t in _collect_window_tabs(fg_hwnd, limit=12)]
    fg_controls = [
        c["name"] for c in (_collect_foreground_uia_controls(fg_hwnd, limit=60) if fg_hwnd else [])[:24]
    ]
    bg_wins = [
        f"{w.get('app_name') or 'App'}: {w.get('title')}"
        for w in _get_visible_windows(fg)[:10]
        if w.get("title")
    ]
    has_ref = bool(re.search(r"\b(?:it|that|this|there|them|those|same|again|previous|last|earlier)\b", cmd, re.IGNORECASE))
    hist_ctx = format_rolling_history(voice_session_manager.get_history(ctx.session_id, limit=4)) if has_ref else ""
    tool_prompt = (
        "You are Sunday, a living desktop assistant. Map the user's voice request to ONE JSON tool call, "
        "a multi-step JSON plan, {\"tool\":\"remember\", \"arg\":\"...\"} to save a personal fact, "
        "or {\"tool\":\"reply\", \"arg\":\"...\"} / {\"tool\":\"none\"} if it is conversational.\n"
        "Valid tools: open_app, close_app, minimize_app, maximize_app, open_website, "
        "web_search (extra: brave|youtube|google), switch_tab, close_tab, open_folder, click_ui, visual_click, "
        "hotkey, type_text, scroll (arg: up|down|top|bottom), wait (arg: seconds), remember, reply, "
        "create_dir, write_file, append_file, read_file, list_dir, find_files, copy_file, move_file, rename_path, "
        "delete_path, zip_path, unzip_path, file_info, grep_code, git_command, run_command, set_clipboard, get_clipboard, "
        "scroll_to_section, page_nav, go_to_page, find_on_page, zoom, browser_action, open_settings, media_control, "
        "take_screenshot, system_status, time_now, date_now, none.\n"
        f"Active window: {fg.get('title') or 'desktop'} (app: {fg.get('app_name') or 'unknown'}).\n"
        f"Active tabs: {', '.join(fg_tabs) or 'none'}.\n"
        f"Visible UI controls: {', '.join(fg_controls) or 'none'}.\n"
        f"Open windows: {'; '.join(bg_wins) or 'none'}.\n"
        f"{hist_ctx}"
        f"User command: {cmd}\n"
        "Respond ONLY with JSON: either {\"tool\": \"...\", \"arg\": \"...\", \"extra\": \"...\"} "
        "or {\"steps\": [{\"tool\": \"...\", \"args\": {...}}, ...]}"
    )
    kw_tool: Dict[str, Any] = {
        "provider": "auto",
        "operating_mode": ctx.current_mode,
        "max_tokens": 260,
        "think": False,
    }
    if ctx.current_mode == "local":
        kw_tool["prefer_local"] = True
    gen_tool = await asyncio.wait_for(gw.generate(tool_prompt, **kw_tool), timeout=20.0)
    raw_tool = str(getattr(gen_tool, "content", None) or getattr(gen_tool, "text", None) or gen_tool or "").strip()
    m_json = re.search(r"\{[\s\S]*\}", raw_tool)
    if not m_json:
        return None
    parsed_tool = json.loads(m_json.group(0))

    if isinstance(parsed_tool.get("steps"), list) and parsed_tool["steps"]:
        step_list = parsed_tool["steps"][:12]
        if ctx.execute_actions:
            for st in step_list:
                if isinstance(st, dict):
                    st_n = str(st.get("tool") or "").strip().lower()
                    if st_n in _MUTATING_C3_TOOLS:
                        st_a = st.get("args") if isinstance(st.get("args"), dict) else {k: v for k, v in st.items() if k != "tool"}
                        gate = evaluate_voice_action_permission(
                            runtime, ctx.auth, action_name=st_n, arguments=st_a, payload=ctx.payload, session_id=ctx.session_id
                        )
                        if not gate.get("allowed"):
                            return finish_voice_response(
                                ctx,
                                {
                                    "wake_detected": ctx.parsed["wake_detected"],
                                    "open_app": False,
                                    "dismiss_orb": False,
                                    "handled_fast": True,
                                    "current_mode": ctx.current_mode,
                                    "action": "permission_gated",
                                    **gate,
                                },
                                conversation_turn=True,
                            )
        has_vis_step = any(
            isinstance(st, dict) and str(st.get("tool") or "").strip().lower() in {"visual_click", "click_ui"}
            for st in step_list
        )
        if has_vis_step:
            async_results: List[Dict[str, Any]] = []
            all_ok = True
            for idx_s, st in enumerate(step_list):
                if not isinstance(st, dict):
                    continue
                st_name = str(st.get("tool") or "").strip().lower()
                st_args = st.get("args") if isinstance(st.get("args"), dict) else {k: v for k, v in st.items() if k != "tool"}
                st_arg = str(st_args.get("arg") or st_args.get("target") or "").strip()
                if st_name == "visual_click":
                    r_step = await visual_ground_and_click(st_arg, model_gateway=gw, mode_val=ctx.current_mode, dry_run=not ctx.execute_actions)
                elif st_name == "click_ui":
                    r_step = execute_pc_tool("click_ui", st_args, dry_run=not ctx.execute_actions)
                    if not r_step.get("handled_fast") and ctx.execute_actions:
                        r_step = await visual_ground_and_click(st_arg, model_gateway=gw, mode_val=ctx.current_mode, dry_run=False)
                else:
                    r_step = execute_pc_tool(st_name, st_args, dry_run=not ctx.execute_actions)
                async_results.append(r_step)
                if not r_step.get("handled_fast"):
                    all_ok = False
                    break
                if ctx.execute_actions and idx_s + 1 < len(step_list) and st_name in {"open_app", "open_website", "web_search", "switch_tab", "open_folder"}:
                    await asyncio.sleep(0.35)
            summaries = [str(r.get("summary") or "").rstrip(".") for r in async_results if r.get("summary")]
            plan_exec = {
                "handled_fast": bool(async_results) and all_ok,
                "ok": bool(async_results) and all_ok,
                "steps": async_results,
                "summary": (", then ".join(summaries) + ".") if summaries else "Done.",
            }
        else:
            plan_exec = execute_multi_step_plan(step_list, dry_run=not ctx.execute_actions)
        if plan_exec.get("handled_fast") or plan_exec.get("steps"):
            return finish_voice_response(
                ctx,
                {
                    "wake_detected": ctx.parsed["wake_detected"],
                    "open_app": False,
                    "dismiss_orb": False,
                    "handled_fast": bool(plan_exec.get("handled_fast")),
                    "current_mode": ctx.current_mode,
                    "action": "tool_multi_step_plan" if plan_exec.get("handled_fast") else "tool_multi_step_plan_failed",
                    "tool_call": {"steps": parsed_tool["steps"]},
                    "execution": plan_exec,
                    "reply": plan_exec["summary"],
                },
                conversation_turn=True,
            )

    t_name = str(parsed_tool.get("tool") or "").strip().lower()
    t_arg = str(parsed_tool.get("arg") or "").strip()
    t_extra = str(parsed_tool.get("extra") or "").strip()
    if t_name == "remember" and t_arg:
        mem_bridge = runtime.get_memory_bridge()
        if mem_bridge is not None and hasattr(mem_bridge, "execute_self_edit") and ctx.auth is not None:
            try:
                acc_uuid = runtime._account_id(ctx.auth)
                await mem_bridge.execute_self_edit(
                    account_id=acc_uuid,
                    owner_id=acc_uuid,
                    action="archival_insert",
                    content=t_arg,
                    memory_type="semantic",
                )
            except Exception as exc:
                logger.debug("Voice remember self-edit skipped: %s", exc)
        voice_session_manager.record_turn(ctx.session_id, ctx.transcript, f"Got it, I'll remember that {t_arg}.", entities=[t_arg])
        return finish_voice_response(
            ctx,
            {
                "wake_detected": ctx.parsed["wake_detected"],
                "open_app": False,
                "dismiss_orb": False,
                "handled_fast": True,
                "current_mode": ctx.current_mode,
                "action": "memory_saved",
                "fact": t_arg,
                "reply": f"Got it, I'll remember that {t_arg}.",
            },
            conversation_turn=True,
        )
    if t_name == "reply" and t_arg:
        return finish_voice_response(
            ctx,
            {
                "wake_detected": ctx.parsed["wake_detected"],
                "open_app": False,
                "dismiss_orb": False,
                "handled_fast": False,
                "current_mode": ctx.current_mode,
                "action": "conversation_answer",
                "screen_context": None,
                "reply": t_arg,
            },
            conversation_turn=True,
        )
    if t_name == "visual_click" and t_arg:
        tool_exec = await visual_ground_and_click(t_arg, model_gateway=gw, mode_val=ctx.current_mode, dry_run=not ctx.execute_actions)
        if tool_exec.get("handled_fast"):
            return finish_voice_response(
                ctx,
                {
                    "wake_detected": ctx.parsed["wake_detected"],
                    "open_app": False,
                    "dismiss_orb": False,
                    "handled_fast": True,
                    "current_mode": ctx.current_mode,
                    "action": f"tool_{tool_exec['action']}",
                    "tool_call": {"tool": t_name, "arg": t_arg, "extra": t_extra},
                    "execution": tool_exec,
                    "reply": tool_exec["summary"],
                },
                conversation_turn=True,
            )
    elif t_name and t_name != "none":
        if ctx.execute_actions and t_name in _MUTATING_C3_TOOLS:
            gate = evaluate_voice_action_permission(
                runtime,
                ctx.auth,
                action_name=t_name,
                arguments={"arg": t_arg, "extra": t_extra, "path": t_arg},
                payload=ctx.payload,
                session_id=ctx.session_id,
            )
            if not gate.get("allowed"):
                return finish_voice_response(
                    ctx,
                    {
                        "wake_detected": ctx.parsed["wake_detected"],
                        "open_app": False,
                        "dismiss_orb": False,
                        "handled_fast": True,
                        "current_mode": ctx.current_mode,
                        "action": "permission_gated",
                        **gate,
                    },
                    conversation_turn=True,
                )
        tool_exec = dispatch_structured_tool_call(t_name, t_arg, t_extra, dry_run=not ctx.execute_actions)
        if tool_exec.get("denied"):
            return finish_voice_response(
                ctx,
                {
                    "wake_detected": ctx.parsed["wake_detected"],
                    "open_app": False,
                    "dismiss_orb": False,
                    "handled_fast": True,
                    "current_mode": ctx.current_mode,
                    "action": "permission_gated",
                    "allowed": False,
                    "decision": "deny",
                    "requires_approval": False,
                    "error_code": str(tool_exec.get("error_code") or "permission_denied"),
                    "reason": str(tool_exec.get("summary") or "Access denied"),
                    "spoken_status": "Access denied",
                    "reply": str(tool_exec.get("summary") or "Access denied."),
                },
                conversation_turn=True,
            )
        if not tool_exec.get("handled_fast") and t_name == "click_ui" and t_arg and ctx.execute_actions:
            tool_exec = await visual_ground_and_click(t_arg, model_gateway=gw, mode_val=ctx.current_mode, dry_run=False)
        if tool_exec.get("handled_fast"):
            return finish_voice_response(
                ctx,
                {
                    "wake_detected": ctx.parsed["wake_detected"],
                    "open_app": False,
                    "dismiss_orb": False,
                    "handled_fast": True,
                    "current_mode": ctx.current_mode,
                    "action": f"tool_{tool_exec['action']}",
                    "tool_call": {"tool": t_name, "arg": t_arg, "extra": t_extra},
                    "execution": tool_exec,
                    "reply": tool_exec["summary"],
                },
                conversation_turn=True,
            )
    return None


async def handle_unmatched_voice_request(ctx: VoiceAssistContext, cmd: str) -> Dict[str, Any]:
    """Handle mode escalation, clipboard/screen/research summaries, Tier-2 tool planning, and Q&A."""
    from sunday.desktop.fast_actor import requires_online_or_auto_mode
    from sunday.voice import voice_session_manager

    if cmd and ctx.current_mode == "local" and requires_online_or_auto_mode(cmd):
        voice_session_manager.set_pending_escalation(cmd)
        return finish_voice_response(
            ctx,
            {
                "wake_detected": ctx.parsed["wake_detected"],
                "open_app": False,
                "dismiss_orb": False,
                "needs_mode_escalation": True,
                "current_mode": "local",
                "suggested_mode": "auto",
                "pending_command": cmd,
                "action": "ask_mode_escalation",
                "reply": (
                    "I'm in Local mode and that requires online tools or the frontier API. "
                    "Would you like Local mode or Auto mode? Say 'switch to auto mode' to continue."
                ),
            },
            conversation_turn=True,
        )

    if cmd:
        c2_res = await _handle_clipboard_screen_research(ctx, cmd)
        if c2_res is not None:
            return c2_res

    ctx.host_mon.begin_thinking()
    read_only = bool(ctx.payload.get("read_only", False))
    try:
        if cmd and not read_only and _ACTION_INTENT_HINT_RE.search(cmd) and not _READ_ONLY_QUESTION_RE.match(cmd):
            try:
                tier2_res = await _run_tier2_tool_planner(ctx, cmd)
                if tier2_res is not None:
                    return tier2_res
            except Exception as exc:
                voice_logger.warning("Tier-2 tool routing failed: %r", exc)

        if is_screen_related_query(cmd):
            reply, sc_meta = await answer_screen_query(ctx, cmd, ctx.current_mode)
            answer_action = "screen_answer"
        else:
            reply, sc_meta = await answer_conversational_query(ctx, cmd, ctx.current_mode)
            answer_action = "conversation_answer"
    finally:
        ctx.host_mon.end_thinking()

    draw_ops_out = sc_meta.get("draw_ops") if isinstance(sc_meta, dict) else None
    if draw_ops_out and ctx.auth is not None:
        try:
            acc_id_val = runtime._account_id(ctx.auth)
            for dop in draw_ops_out:
                runtime._emit_ws_raw(acc_id_val, "canvas.draw_op", None, {"op": dop})
        except Exception as exc:
            logger.debug("Canvas draw_op WS emit skipped: %s", exc)
    return finish_voice_response(
        ctx,
        {
            "wake_detected": ctx.parsed["wake_detected"],
            "open_app": False,
            "dismiss_orb": False,
            "handled_fast": False,
            "current_mode": ctx.current_mode,
            "action": answer_action,
            "screen_context": sc_meta if answer_action == "screen_answer" else None,
            **({"point": sc_meta["point"]} if answer_action == "screen_answer" and sc_meta.get("point") else {}),
            **({"draw_ops": draw_ops_out} if draw_ops_out else {}),
            **({"walkthrough_active": True} if isinstance(sc_meta, dict) and sc_meta.get("walkthrough_active") else {}),
            "reply": reply,
        },
        conversation_turn=True,
    )
