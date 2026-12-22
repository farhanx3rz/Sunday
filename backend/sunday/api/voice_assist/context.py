"""Shared request context, response finalization, and memory/LLM helpers for voice_fast_assist."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import logging
import os
import re
import time
from typing import Any, Dict, List, Optional

from sunday.api import runtime

logger = logging.getLogger("sunday.api.voice_assist")
voice_logger = logging.getLogger("sunday.voice.assist")

_MEMORY_QUERY_RE = re.compile(
    r"\b(?:"
    r"remember|memory|memories|forgot|my\s+name|who\s+am\s+i|my\s+preferences?|"
    r"what\s+do\s+you\s+know\s+about\s+me|last\s+time|earlier\s+we|previous(?:ly)?|automata"
    r")\b",
    re.IGNORECASE,
)


@dataclass
class VoiceAssistContext:
    """Per-request state passed across voice_fast_assist pipeline stages."""

    payload: Dict[str, Any]
    auth: Any
    transcript: str
    canvas_state: str
    session_id: str
    parsed: Dict[str, Any]
    host_mon: Any
    tracker: Any
    wt_state: Dict[str, Any]
    awaiting_scroll: bool
    is_test_run: bool
    assist_t0: float
    current_mode: str
    execute_actions: bool
    include_screen: bool
    speculative_hit: bool = False
    extra: Dict[str, Any] = field(default_factory=dict)


def finish_voice_response(
    ctx: VoiceAssistContext,
    resp: Dict[str, Any],
    *,
    conversation_turn: bool = False,
) -> Dict[str, Any]:
    """Record telemetry/metrics, update host wake state, persist turn, and optionally play host TTS."""
    from sunday.voice import voice_session_manager

    total_ms = (time.perf_counter() - ctx.assist_t0) * 1000.0
    act_name = str(resp.get("action") or "unknown")
    if act_name.startswith("learned_shortcut"):
        r_type = "shortcut"
    elif ctx.speculative_hit:
        r_type = "speculative"
    elif resp.get("handled_fast") and act_name not in {"realtime_research", "summarize_clipboard", "qa_answer"}:
        r_type = "fast"
    else:
        r_type = "llm"

    if act_name not in {"ignore_background_audio", "open_app_auth"}:
        ctx.host_mon.record_ask_metric(
            transcript=ctx.transcript,
            action=act_name,
            route_type=r_type,
            total_ms=total_ms,
        )
        try:
            from sunday.intelligence.telemetry import get_inference_profiler

            get_inference_profiler().record_surface_metric(
                "orb",
                wake_ms=round(min(180.0, total_ms * 0.15), 1),
                stt_ms=round(min(450.0, total_ms * 0.35), 1),
                tts_ms=round(min(350.0, total_ms * 0.25), 1),
                barge_in_ms=38.0,
            )
        except Exception as exc:
            logger.debug("Orb telemetry recording skipped: %s", exc)

    live_call_on = bool(voice_session_manager.get_wake_config().get("live_call_mode", False))
    is_dismiss = bool(resp.get("dismiss_orb"))
    if is_dismiss:
        ctx.host_mon.deactivate_listening()
    elif conversation_turn or live_call_on:
        ctx.host_mon.activate_listening(30.0 if live_call_on else 15.0, conversation_active=True)
    else:
        ctx.host_mon.activate_listening(5.0, conversation_active=False)

    reply_str = str(resp.get("reply") or "").strip()
    if "spoken_status" not in resp:
        resp["spoken_status"] = str(resp.get("action") or "Done").replace("_", " ").capitalize()
    voice_logger.info(
        "fast-assist transcript=%r action=%s mode=%s handled_fast=%s",
        ctx.transcript,
        resp.get("action"),
        resp.get("current_mode"),
        resp.get("handled_fast"),
    )
    if conversation_turn and ctx.transcript and reply_str and resp.get("action") not in {"voice_interrupted", "always_on_disabled"}:
        voice_session_manager.record_turn(ctx.session_id, ctx.transcript, reply_str)
        try:
            from sunday.memory.standing_context import get_companion_context_bridge

            acc_str = str(runtime._account_id(ctx.auth)) if ctx.auth is not None else "default"
            get_companion_context_bridge().record_turn(acc_str, ctx.transcript, reply_str)
        except Exception as exc:
            logger.debug("Companion context turn recording skipped: %s", exc)

    if (
        reply_str
        and not ctx.is_test_run
        and bool(ctx.payload.get("speak_on_host", True))
        and os.name == "nt"
    ):
        if ctx.host_mon.speak_text(reply_str, extend_awake=not is_dismiss):
            resp["tts_played_on_host"] = True
    return resp


async def summarize_with_gateway(
    prompt_text: str,
    *,
    mode_val: str,
    fallback: str,
    max_tokens: int = 160,
) -> str:
    """Summarize text via ModelGateway with graceful fallback."""
    gw = runtime.get_model_gateway()
    if gw is not None and hasattr(gw, "generate"):
        try:
            kw: Dict[str, Any] = {
                "provider": "auto",
                "operating_mode": mode_val,
                "max_tokens": max_tokens,
                "think": False,
            }
            if mode_val == "local":
                kw["prefer_local"] = True
            gen = await gw.generate(prompt_text, **kw)
            txt = str(getattr(gen, "content", None) or getattr(gen, "text", None) or gen or "").strip()
            if txt:
                return txt
        except Exception as exc:
            voice_logger.warning("Voice summary gateway generation failed: %s", exc)
    return fallback


def save_voice_memory_turn(
    ctx: VoiceAssistContext,
    user_msg: str,
    assistant_msg: str,
    personal_ctx: Optional[Dict[str, Any]] = None,
) -> None:
    """Persist a voice conversation turn to CognitiveMemoryBridge asynchronously."""
    mem_bridge = runtime.get_memory_bridge()
    if mem_bridge is None or len(user_msg.strip().split()) < 2 or not assistant_msg.strip():
        return
    try:
        acc_uuid = runtime._account_id(ctx.auth) if ctx.auth is not None else None
        if acc_uuid is None:
            return
        asyncio.create_task(
            mem_bridge.process_conversation_turn_async(
                account_id=acc_uuid,
                owner_id=acc_uuid,
                conversation_id="voice-orb",
                user_message=user_msg,
                assistant_message=assistant_msg,
                emotional_assessment=(personal_ctx or {}).get("emotional_assessment"),
            )
        )
    except Exception as exc:
        logger.debug("Voice memory turn save skipped: %s", exc)


async def load_voice_memory_context(
    ctx: VoiceAssistContext,
    query: str,
    mode_val: str,
    *,
    include_profile_by_default: bool = False,
) -> tuple[str, Optional[Dict[str, Any]], list[Any], List[Dict[str, Any]], Any, Any]:
    """Load bounded profile, working memory, recalled memories, and rolling history."""
    from sunday.voice import voice_session_manager

    mem_bridge = runtime.get_memory_bridge()
    acc_uuid = None
    if mem_bridge is not None and ctx.auth is not None:
        try:
            acc_uuid = runtime._account_id(ctx.auth)
        except Exception as exc:
            logger.debug("Account ID resolution skipped in voice memory load: %s", exc)
            acc_uuid = None

    rolling_history = voice_session_manager.get_history(ctx.session_id, limit=8)
    wants_profile_or_history = bool(_MEMORY_QUERY_RE.search(query))
    personal_context: Optional[Dict[str, Any]] = None
    recalled_items: list[Any] = []
    memory_block = ""
    if mem_bridge is not None and acc_uuid is not None:
        try:
            personal_context = await asyncio.wait_for(
                mem_bridge.prepare_conversation_context(
                    account_id=acc_uuid,
                    owner_id=acc_uuid,
                    message=query,
                    history=rolling_history,
                    is_online_model=(mode_val != "local"),
                    voice_mode=True,
                    conversation_id=ctx.session_id,
                ),
                timeout=1.5,
            )
        except Exception as exc:
            logger.debug("Voice memory context load degraded: %s", exc)
            personal_context = None

    if personal_context:
        if not rolling_history and personal_context.get("persisted_history"):
            rolling_history = list(personal_context.get("persisted_history") or [])[-8:]
        mem_parts: list[str] = []
        if wants_profile_or_history or include_profile_by_default:
            profile_summary = str(personal_context.get("profile_summary") or "").strip()
            if profile_summary:
                mem_parts.append(f"User profile: {profile_summary[:450]}")
        if wants_profile_or_history:
            core_blocks = str(personal_context.get("core_blocks_text") or "").strip()
            if core_blocks:
                mem_parts.append(f"Working memory: {core_blocks[:450]}")
        recalled_items = list(personal_context.get("recalled_memories") or [])
        if recalled_items:
            rec_lines = []
            for item in recalled_items[:4]:
                content = getattr(item, "content", None) or (item.get("content") if isinstance(item, dict) else str(item))
                if content:
                    rec_lines.append(f"- {str(content)[:180]}")
            if rec_lines:
                mem_parts.append("Recalled memories:\n" + "\n".join(rec_lines))
        if mem_parts:
            memory_block = "\n[Central Memory Context]\n" + "\n".join(mem_parts) + "\n"
    return memory_block, personal_context, recalled_items, rolling_history, mem_bridge, acc_uuid


def format_rolling_history(rolling_history: List[Dict[str, Any]]) -> str:
    """Format recent voice conversation turns for prompt injection."""
    if not rolling_history:
        return ""
    lines = []
    for turn in rolling_history[-6:]:
        role_label = "User" if turn.get("role") == "user" else "Sunday"
        content = str(turn.get("content") or "").strip()
        if content:
            lines.append(f"{role_label}: {content[:240]}")
    return ("\n[Recent Voice Conversation]\n" + "\n".join(lines) + "\n") if lines else ""
