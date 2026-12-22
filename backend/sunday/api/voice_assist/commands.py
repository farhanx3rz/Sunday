"""Mode switching and parsed fast-command handlers for voice_fast_assist."""
from __future__ import annotations

import logging
import re
from typing import Any, Dict, Optional

from sunday.api import runtime
from sunday.api.routers import system_modes
from sunday.api.voice_assist.context import VoiceAssistContext, finish_voice_response
from sunday.api.voice_assist.queries import (
    answer_conversational_query,
    answer_screen_query,
    is_screen_related_query,
)

logger = logging.getLogger("sunday.api.voice_assist.commands")

_GATED_FAST_ACTIONS = frozenset({
    "lock_screen",
    "close_app",
    "delete_path",
    "write_file",
    "append_file",
    "move_file",
    "rename_path",
    "copy_file",
    "create_dir",
    "zip_path",
    "unzip_path",
    "read_file",
    "list_dir",
    "find_files",
    "grep_code",
    "file_info",
    "run_command",
    "git_command",
    "chained_actions",
    "hotkey",
    "type_text",
    "click_ui",
    "visual_click",
})


async def handle_mode_switch_command(ctx: VoiceAssistContext) -> Optional[Dict[str, Any]]:
    """Handle 'switch to auto/local/online mode' and optionally execute any pending escalation."""
    from sunday.voice import voice_session_manager

    target_mode = ctx.parsed.get("switch_mode")
    if not target_mode:
        return None
    try:
        await system_modes.put_modes({"mode": target_mode}, auth=ctx.auth)
    except Exception as exc:
        logger.warning("Voice mode switch via put_modes failed, applying settings fallback: %s", exc)
        runtime.settings.operating_mode = target_mode

    pending_cmd = voice_session_manager.pop_pending_escalation()
    if pending_cmd and target_mode in {"auto", "online"}:
        if is_screen_related_query(pending_cmd):
            answer, sc_meta = await answer_screen_query(ctx, pending_cmd, target_mode)
        else:
            answer, sc_meta = await answer_conversational_query(ctx, pending_cmd, target_mode)
        return finish_voice_response(
            ctx,
            {
                "wake_detected": True,
                "open_app": False,
                "dismiss_orb": False,
                "switched_mode": target_mode,
                "executed_pending_command": pending_cmd,
                "action": "mode_switched_and_executed",
                "screen_context": sc_meta,
                "reply": f"Switched to {target_mode.capitalize()} mode. {answer}",
            },
            conversation_turn=True,
        )
    if pending_cmd and target_mode == "local":
        if is_screen_related_query(pending_cmd):
            answer, sc_meta = await answer_screen_query(ctx, pending_cmd, "local")
        else:
            answer, sc_meta = await answer_conversational_query(ctx, pending_cmd, "local")
        return finish_voice_response(
            ctx,
            {
                "wake_detected": True,
                "open_app": False,
                "dismiss_orb": False,
                "switched_mode": "local",
                "executed_pending_command": pending_cmd,
                "action": "mode_kept_local_and_executed",
                "screen_context": sc_meta,
                "reply": f"Staying in Local mode. {answer}",
            },
            conversation_turn=True,
        )
    msg = (
        f"Switched to {target_mode.capitalize()} mode. Frontier API and online tools are now enabled."
        if target_mode != "local"
        else "Switched to Local mode."
    )
    return finish_voice_response(
        ctx,
        {
            "wake_detected": True,
            "open_app": False,
            "dismiss_orb": False,
            "switched_mode": target_mode,
            "handled_fast": True,
            "action": "mode_switched",
            "reply": msg,
        },
        conversation_turn=True,
    )


def _handle_named_macro_cmd(ctx: VoiceAssistContext, cmd: str) -> Optional[Dict[str, Any]]:
    from sunday.desktop.fast_actor import execute_fast_screen_command
    from sunday.desktop.learned_shortcuts import (
        get_learned_shortcuts,
        parse_and_validate_shortcut_command,
        parse_named_shortcut,
    )

    named_macro = parse_named_shortcut(cmd)
    if not named_macro or bool(ctx.payload.get("read_only")):
        return None
    macro_name, macro_action = named_macro
    parsed_macro = parse_and_validate_shortcut_command(macro_action)
    if parsed_macro is None:
        return finish_voice_response(
            ctx,
            {
                "wake_detected": ctx.parsed["wake_detected"],
                "open_app": False,
                "dismiss_orb": False,
                "handled_fast": False,
                "current_mode": ctx.current_mode,
                "action": "macro_rejected",
                "reply": "That macro action is blocked for safety.",
            },
            conversation_turn=True,
        )
    ctx.host_mon.push_step(f"Learning '{macro_name}'…")
    learned = get_learned_shortcuts().learn(
        macro_name,
        [macro_action],
        str(parsed_macro.get("summary") or "Done."),
        user_defined=True,
    )
    if not learned:
        return finish_voice_response(
            ctx,
            {
                "wake_detected": ctx.parsed["wake_detected"],
                "open_app": False,
                "dismiss_orb": False,
                "handled_fast": False,
                "current_mode": ctx.current_mode,
                "action": "macro_rejected",
                "reply": "That macro action is blocked for safety.",
            },
            conversation_turn=True,
        )
    macro_exec = execute_fast_screen_command(macro_action, dry_run=not ctx.execute_actions)
    if macro_exec.get("handled_fast"):
        summary = str(macro_exec.get("summary") or "Done.")
        return finish_voice_response(
            ctx,
            {
                "wake_detected": ctx.parsed["wake_detected"],
                "open_app": False,
                "dismiss_orb": False,
                "handled_fast": True,
                "current_mode": ctx.current_mode,
                "action": "learned_shortcut_saved",
                "execution": macro_exec,
                "spoken_status": f"Learned '{macro_name}'",
                "reply": f"Learned: say '{macro_name}' any time. {summary}",
            },
            conversation_turn=True,
        )
    return None


def _handle_learned_shortcut_cmd(ctx: VoiceAssistContext, cmd: str) -> Optional[Dict[str, Any]]:
    from sunday.desktop.fast_actor import execute_fast_screen_command
    from sunday.desktop.learned_shortcuts import get_learned_shortcuts, parse_and_validate_shortcut_command
    from sunday.voice import voice_session_manager
    from sunday.voice.assistant_router import evaluate_voice_action_permission
    from sunday.voice.speculative import get_speculative_engine

    wake_cfg_now = voice_session_manager.get_wake_config()
    shortcut_hit = get_learned_shortcuts().match(cmd) if wake_cfg_now.get("learned_shortcuts_enabled", True) else None
    if not shortcut_hit or bool(ctx.payload.get("read_only")):
        return None
    ctx.host_mon.push_step("Replaying shortcut…")
    replayed_ok = True
    last_exec: Dict[str, Any] = {}
    for sc_cmd in shortcut_hit["commands"]:
        parsed_sc = parse_and_validate_shortcut_command(sc_cmd)
        if parsed_sc is None:
            replayed_ok = False
            break
        sc_action = str(parsed_sc.get("action") or "")
        gate = evaluate_voice_action_permission(
            runtime,
            ctx.auth,
            action_name=sc_action,
            arguments={"arg": str(parsed_sc.get("target") or sc_cmd), "command": sc_cmd},
            payload=ctx.payload,
            session_id=ctx.session_id,
            deferred_handler={"kind": "fast_screen_command", "arguments": {"command": sc_cmd, "dry_run": not ctx.execute_actions}},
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
        last_exec = execute_fast_screen_command(sc_cmd, dry_run=not ctx.execute_actions)
        if not last_exec.get("handled_fast"):
            replayed_ok = False
            break
    if replayed_ok:
        get_speculative_engine().cancel(ctx.session_id)
        return finish_voice_response(
            ctx,
            {
                "wake_detected": ctx.parsed["wake_detected"],
                "open_app": False,
                "dismiss_orb": False,
                "handled_fast": True,
                "current_mode": ctx.current_mode,
                "action": "learned_shortcut_replay",
                "execution": last_exec,
                "spoken_status": shortcut_hit["summary"],
                "reply": shortcut_hit["summary"],
            },
            conversation_turn=True,
        )
    get_learned_shortcuts().unlearn(cmd)
    return None


def _handle_watch_cmd(ctx: VoiceAssistContext, cmd: str) -> Optional[Dict[str, Any]]:
    from sunday.desktop.screen_watcher import get_screen_watcher, parse_watch_request

    watch_req = parse_watch_request(cmd)
    if watch_req is None:
        return None
    watcher = get_screen_watcher()
    w_action = watch_req["action"]
    if w_action == "stop":
        stopped_n = watcher.stop_all()
        msg = f"Stopped {stopped_n} screen watch{'es' if stopped_n != 1 else ''}." if stopped_n else "No active screen watches."
        return finish_voice_response(
            ctx,
            {
                "wake_detected": ctx.parsed["wake_detected"],
                "open_app": False,
                "dismiss_orb": False,
                "handled_fast": True,
                "current_mode": ctx.current_mode,
                "action": "watch_stopped",
                "stopped_count": stopped_n,
                "reply": msg,
            },
            conversation_turn=True,
        )
    if w_action == "list":
        active_w = watcher.list_watches()
        msg = "Watching for: " + ", ".join(w["target_phrase"] for w in active_w) + "." if active_w else "Not watching anything right now."
        return finish_voice_response(
            ctx,
            {
                "wake_detected": ctx.parsed["wake_detected"],
                "open_app": False,
                "dismiss_orb": False,
                "handled_fast": True,
                "current_mode": ctx.current_mode,
                "action": "watch_list",
                "watches": active_w,
                "reply": msg,
            },
            conversation_turn=True,
        )
    if w_action == "start":
        phrase = watch_req["target_phrase"]
        follow_up = watch_req.get("follow_up", "")
        job_info = watcher.start_watch(phrase, follow_up=follow_up)
        ctx.host_mon.push_step(f"Watching for '{phrase}'…")
        return finish_voice_response(
            ctx,
            {
                "wake_detected": ctx.parsed["wake_detected"],
                "open_app": False,
                "dismiss_orb": False,
                "handled_fast": True,
                "current_mode": ctx.current_mode,
                "action": "watch_started",
                "watch": job_info,
                "spoken_status": f"Watching for '{phrase}'",
                "reply": f"Watching every 5 seconds for '{phrase}'. Say 'stop watching' to cancel.",
            },
            conversation_turn=True,
        )
    return None


async def _handle_point_ring_cmd(ctx: VoiceAssistContext, cmd: str) -> Optional[Dict[str, Any]]:
    from sunday.desktop.fast_actor import visual_ground_and_click
    from sunday.voice import voice_session_manager

    m_point = re.match(
        r"^\s*(?:show\s+me\s+where(?:\s+the)?|where\s+is(?:\s+the)?|point\s+(?:to|at)(?:\s+the)?)\s+(.+?)(?:\s+(?:is|button|icon|tab|menu|on\s+(?:my\s+|the\s+)?screen))?[.!?]*$",
        cmd,
        re.IGNORECASE,
    )
    if not (m_point and voice_session_manager.get_wake_config().get("point_ring_enabled", True)):
        return None
    pt_target = m_point.group(1).strip()
    if not pt_target or re.search(r"\b(?:i\s+am|we\s+are|time|weather)\b", pt_target, re.IGNORECASE):
        return None
    ctx.host_mon.push_step(f"Locating '{pt_target}'…")
    pt_res = await visual_ground_and_click(
        pt_target,
        model_gateway=runtime.get_model_gateway(),
        mode_val=ctx.current_mode,
        dry_run=True,
    )
    coords = pt_res.get("coords")
    if pt_res.get("handled_fast") and isinstance(coords, (list, tuple)) and len(coords) >= 2:
        label_name = str(pt_res.get("target") or pt_target)
        return finish_voice_response(
            ctx,
            {
                "wake_detected": ctx.parsed["wake_detected"],
                "open_app": False,
                "dismiss_orb": False,
                "handled_fast": True,
                "current_mode": ctx.current_mode,
                "action": "point_ring",
                "point": {"x": int(coords[0]), "y": int(coords[1]), "label": label_name},
                "spoken_status": f"Pointing at {label_name}",
                "reply": f"There's {label_name}.",
            },
            conversation_turn=True,
        )
    return None


def _permission_denied_response(ctx: VoiceAssistContext, *, error_code: str, reason: str, reply: str) -> Dict[str, Any]:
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
            "error_code": error_code,
            "reason": reason,
            "spoken_status": "Access denied",
            "reply": reply,
        },
        conversation_turn=True,
    )


def _handle_fast_screen_cmd(ctx: VoiceAssistContext, resolved_cmd: str) -> Optional[Dict[str, Any]]:
    from sunday.desktop.fast_actor import execute_fast_screen_command
    from sunday.desktop.learned_shortcuts import get_learned_shortcuts
    from sunday.voice import voice_session_manager
    from sunday.voice.assistant_router import evaluate_voice_action_permission
    from sunday.voice.speculative import get_speculative_engine

    try:
        probe_res = execute_fast_screen_command(resolved_cmd, dry_run=True)
    except Exception as exc:
        return _permission_denied_response(
            ctx,
            error_code=getattr(getattr(exc, "detail", None), "code", "permission_denied"),
            reason=str(exc),
            reply=f"Access denied: {exc}",
        )
    if not probe_res.get("handled_fast"):
        return None
    if probe_res.get("denied"):
        return _permission_denied_response(
            ctx,
            error_code=str(probe_res.get("error_code") or "permission_denied"),
            reason=str(probe_res.get("summary") or "Access denied"),
            reply=str(probe_res.get("summary") or "Access denied."),
        )

    probe_action = str(probe_res.get("action") or "")
    if probe_action in _GATED_FAST_ACTIONS or bool(ctx.payload.get("read_only")):
        gate_action = (
            probe_action
            if probe_action not in {"lock_screen", "chained_actions"}
            else "run_command" if probe_action == "chained_actions" else "send_message"
        )
        probe_args = dict(probe_res.get("args") or {})
        probe_args.setdefault("arg", str(probe_res.get("target") or probe_action))
        probe_args.setdefault("path", str(probe_res.get("path") or probe_res.get("target") or ""))
        gate = evaluate_voice_action_permission(
            runtime,
            ctx.auth,
            action_name=gate_action,
            arguments=probe_args,
            payload=ctx.payload,
            session_id=ctx.session_id,
            deferred_handler={"kind": "fast_screen_command", "arguments": {"command": resolved_cmd, "dry_run": not ctx.execute_actions}},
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

    try:
        exec_res = execute_fast_screen_command(resolved_cmd, dry_run=not ctx.execute_actions)
    except Exception as exc:
        return _permission_denied_response(
            ctx,
            error_code=getattr(getattr(exc, "detail", None), "code", "permission_denied"),
            reason=str(exc),
            reply=f"Access denied: {exc}",
        )
    if exec_res.get("denied"):
        return _permission_denied_response(
            ctx,
            error_code=str(exec_res.get("error_code") or "permission_denied"),
            reason=str(exec_res.get("summary") or "Access denied"),
            reply=str(exec_res.get("summary") or "Access denied."),
        )
    if exec_res.get("handled_fast"):
        get_speculative_engine().cancel(ctx.session_id)
        ctx.host_mon.push_step(exec_res["summary"])
        if ctx.execute_actions and not bool(ctx.payload.get("read_only")) and voice_session_manager.get_wake_config().get("learned_shortcuts_enabled", True):
            get_learned_shortcuts().learn(resolved_cmd, [resolved_cmd], exec_res["summary"])
        return finish_voice_response(
            ctx,
            {
                "wake_detected": ctx.parsed["wake_detected"],
                "open_app": False,
                "dismiss_orb": False,
                "handled_fast": True,
                "current_mode": ctx.current_mode,
                "action": exec_res["action"],
                "execution": exec_res,
                "spoken_status": exec_res["summary"],
                "reply": exec_res["summary"],
            },
            conversation_turn=True,
        )
    return None


async def _handle_visual_grounding_fallback(ctx: VoiceAssistContext, resolved_cmd: str) -> Optional[Dict[str, Any]]:
    if not (ctx.execute_actions and not bool(ctx.payload.get("read_only"))):
        return None
    from sunday.desktop.fast_actor import (
        _VK_MEDIA_PLAY_PAUSE,
        _normalize_voice_command,
        _win32_hotkey,
        visual_ground_and_click,
    )

    norm_click = _normalize_voice_command(resolved_cmd)
    m_vis_click = re.match(
        r"^(?:(double|right)\s+)?(?:click|tap|press|hit|select)\s+(?:on\s+|the\s+)?(.+?)[.!?]*$",
        norm_click,
        re.IGNORECASE,
    )
    if not m_vis_click:
        return None
    vis_mod = (m_vis_click.group(1) or "").lower()
    vis_target = m_vis_click.group(2).strip()
    vis_res = await visual_ground_and_click(
        vis_target,
        model_gateway=runtime.get_model_gateway(),
        mode_val=ctx.current_mode,
        button="right" if vis_mod == "right" else "left",
        double=(vis_mod == "double"),
        dry_run=not ctx.execute_actions,
    )
    if vis_res.get("handled_fast"):
        return finish_voice_response(
            ctx,
            {
                "wake_detected": ctx.parsed["wake_detected"],
                "open_app": False,
                "dismiss_orb": False,
                "handled_fast": True,
                "current_mode": ctx.current_mode,
                "action": vis_res["action"],
                "execution": vis_res,
                "spoken_status": vis_res["summary"],
                "reply": vis_res["summary"],
            },
            conversation_turn=True,
        )
    if re.match(r"^(?:play|pause)(?:\s+button)?$", vis_target, re.IGNORECASE):
        _win32_hotkey(_VK_MEDIA_PLAY_PAUSE)
        return finish_voice_response(
            ctx,
            {
                "wake_detected": ctx.parsed["wake_detected"],
                "open_app": False,
                "dismiss_orb": False,
                "handled_fast": True,
                "current_mode": ctx.current_mode,
                "action": "media_play_pause",
                "spoken_status": "Toggled playback.",
                "reply": "Toggled playback.",
            },
            conversation_turn=True,
        )
    return None


async def handle_parsed_voice_command(ctx: VoiceAssistContext, cmd: str) -> Optional[Dict[str, Any]]:
    """Run fast-path voice macros, shortcuts, watches, point-rings, brokered assistant commands, and screen commands."""
    from sunday.voice import voice_session_manager
    from sunday.voice.assistant_router import route_full_assistant_voice_command
    from sunday.voice.speculative import get_speculative_engine

    live_done_reply = ctx.host_mon.consume_live_fast(cmd)
    if live_done_reply:
        get_speculative_engine().cancel(ctx.session_id)
        ctx.host_mon.push_step(live_done_reply)
        return finish_voice_response(
            ctx,
            {
                "wake_detected": ctx.parsed["wake_detected"],
                "open_app": False,
                "dismiss_orb": False,
                "handled_fast": True,
                "current_mode": ctx.current_mode,
                "action": "live_fast_executed",
                "spoken_status": live_done_reply,
                "reply": live_done_reply,
            },
            conversation_turn=True,
        )

    for sync_handler in (
        lambda: _handle_named_macro_cmd(ctx, cmd),
        lambda: _handle_learned_shortcut_cmd(ctx, cmd),
        lambda: _handle_watch_cmd(ctx, cmd),
    ):
        res = sync_handler()
        if res is not None:
            return res

    pt_res = await _handle_point_ring_cmd(ctx, cmd)
    if pt_res is not None:
        return pt_res

    routed = await route_full_assistant_voice_command(
        cmd=cmd,
        raw_transcript=ctx.transcript,
        parsed=ctx.parsed,
        payload=ctx.payload,
        app_mod=runtime,
        auth=ctx.auth,
        session_id=ctx.session_id,
    )
    if routed is not None:
        routed.setdefault("wake_detected", ctx.parsed["wake_detected"])
        routed.setdefault("open_app", False)
        routed.setdefault("dismiss_orb", False)
        routed.setdefault("handled_fast", True)
        routed.setdefault("current_mode", ctx.current_mode)
        return finish_voice_response(ctx, routed, conversation_turn=(routed.get("action") != "voice_interrupted"))

    resolved_cmd = voice_session_manager.resolve_multi_turn_pronouns(
        cmd, voice_session_manager.get_recent_entities(ctx.session_id)
    )
    fast_res = _handle_fast_screen_cmd(ctx, resolved_cmd)
    if fast_res is not None:
        return fast_res

    return await _handle_visual_grounding_fallback(ctx, resolved_cmd)
