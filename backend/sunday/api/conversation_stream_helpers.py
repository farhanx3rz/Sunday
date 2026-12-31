"""Autonomous task execution streaming, SSE formatting, and gateway failover streaming helpers."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import logging
import os
import re
import time
from typing import Any, AsyncIterator, Dict, List, Optional
import uuid

from fastapi import Request
from fastapi.responses import StreamingResponse

from sunday.api import runtime
from sunday.api.conversation_intent import _infer_chat_task_type, is_verifiable_pushback_followup
from sunday.api.conversation_prompt import (
    ConversationRequest,
    _is_personal_or_project_query,
    _resolve_chat_followup_query,
    _routing_classification_text,
    _sse,
)
from sunday.api.conversation_routing import (
    _build_stream_kwargs,
    _select_fallback_stream_target,
)

logger = logging.getLogger("sunday.api.conversation_stream_helpers")


_SYSTEM_AWARENESS_RE = re.compile(
    r"\b(?:gpu|cpu|ram|memory|vram|disk|storage|os|windows|specs?|hardware|"
    r"model|models|provider|providers|ollama|deepseek|grok|gemini|anthropic|openai|"
    r"feature|features|capabilit(?:y|ies)|can\s+you|what\s+can\s+you\s+do|"
    r"status|health|diagnostics?|autonomy|offline\s+lock|local\s+mode|online\s+mode)\b",
    re.IGNORECASE,
)


def _needs_system_awareness(message: str) -> bool:
    """Return True only when the user asks about hardware, runtime, models, or Sunday's capabilities."""
    return _is_personal_or_project_query(message) or bool(_SYSTEM_AWARENESS_RE.search(message or ""))


_TASK_STAGE_FALLBACK_MAP: Dict[str, str] = {
    "task.created": "CREATED",
    "task.planned": "PLAN",
    "task.queued": "QUEUED",
    "task.started": "STARTED",
    "task.verifying": "VERIFYING",
    "task.approval_requested": "WAITING_APPROVAL",
    "task.approved": "APPROVED",
    "task.rejected": "REJECTED",
    "task.completed": "COMPLETED",
    "task.failed": "FAILED",
    "task.cancelled": "CANCELLED",
    "task.paused": "PAUSED",
    "task.resumed": "RESUMED",
    "task.interrupted": "INTERRUPTED",
}


def _format_chat_task_execution_reply(task: Any, team_info: Optional[Dict[str, Any]] = None) -> str:
    """Format an executed orchestrator task into a clear Markdown Sunday Chat reply."""
    raw_status = getattr(task, "status", "unknown")
    status_val = str(getattr(raw_status, "value", raw_status))
    res_text = str(getattr(task, "result", None) or "").strip()
    err_text = str(getattr(task, "error", None) or "").strip()
    summary = res_text or err_text or "No output returned."
    parts: List[str] = []
    if team_info:
        local_model = team_info.get("local_model") or "local Ollama"
        if team_info.get("frontier_routed"):
            frontier_prov = team_info.get("frontier_provider") or "Frontier API"
            parts.append(f"*Team Mode: Local analysis — `{local_model}` → Frontier API — `{frontier_prov}`*")
        elif team_info.get("local_scout_report"):
            parts.append(f"*Team Mode: Local analysis — `{local_model}` completed*")
    parts.append(f"Task executed in Full Autonomy mode (status: {status_val}).")
    parts.append(summary)
    combined_err = f"{res_text}\n{err_text}".lower()
    if status_val == "failed" and "forbids external browser egress" in combined_err:
        parts.append(
            "> **Tip:** `LOCAL` operating mode blocks external website navigation (`https://...`). "
            "Switch **Operating Mode** to **`AUTO`** (with Offline Lock unlocked) to browse live external websites while keeping local models active."
        )
    elif status_val == "waiting_approval":
        parts.append(
            "> **Approval Required:** An action in this workflow needs your explicit confirmation. "
            "Review and approve it in the **Current Task & Command** approvals tray below."
        )
    return "\n\n".join(parts)


def _format_live_task_progress_event(event: Any, elapsed_seconds: float) -> Dict[str, Any]:
    """Convert an internal Sunday Core Event into a structured live chat progress SSE payload."""
    ev_type_raw = getattr(event, "type", "task.progress")
    ev_type = str(getattr(ev_type_raw, "value", ev_type_raw))
    ev_payload = getattr(event, "payload", None)
    payload_dict = ev_payload if isinstance(ev_payload, dict) else {}

    stage = str(payload_dict.get("stage") or _TASK_STAGE_FALLBACK_MAP.get(ev_type, "PROGRESS"))
    summary = str(
        payload_dict.get("action_summary")
        or payload_dict.get("message")
        or payload_dict.get("reason")
        or ""
    ).strip()
    if not summary:
        default_summaries = {
            "task.started": "Execution worker started task",
            "task.verifying": "Verifying execution outcome and persisting state",
            "task.approval_requested": "Waiting for explicit approval",
            "task.completed": "Task completed",
            "task.failed": "Task execution failed",
            "task.cancelled": "Task cancelled",
            "task.paused": "Task paused",
            "task.resumed": "Task resumed",
        }
        summary = default_summaries.get(ev_type, f"Stage {stage}")

    ts_raw = payload_dict.get("timestamp") or getattr(event, "timestamp", None)
    ts_str = ts_raw.isoformat() if hasattr(ts_raw, "isoformat") else str(ts_raw or datetime.now(timezone.utc).isoformat())

    item: Dict[str, Any] = {
        "type": "task_progress",
        "task_id": str(getattr(event, "task_id", "")),
        "event_type": ev_type,
        "stage": stage,
        "summary": summary,
        "elapsed_seconds": round(max(0.0, elapsed_seconds), 1),
        "timestamp": ts_str,
    }
    for opt_key in (
        "step_id",
        "tool_id",
        "tool_target",
        "tool_result_summary",
        "verification_outcome",
        "waiting_for_approval",
        "pause_or_stop_reason",
    ):
        val = payload_dict.get(opt_key)
        if val is not None and val != "":
            item[opt_key] = val
    return item


def _should_bypass_chat_action_classifier(payload: ConversationRequest) -> bool:
    """Return True for web-research/YouTube/inline-companion queries that belong in chat rather than OS execution."""
    msg_low = (payload.message or "").lower()
    has_youtube_url = bool(re.search(r"https?://(?:www\.|m\.)?(?:youtube\.com/watch|youtu\.be/)", msg_low))
    has_social_research_ref = bool(
        re.search(r"https?://(?:www\.|old\.|new\.|m\.)?(?:github\.com|reddit\.com)/|\br/[A-Za-z0-9_]{2,}", msg_low)
    )
    wants_browser_control = any(k in msg_low for k in ("open in browser", "click", "play video", "screenshot", "navigate to"))
    wants_live_web_chat = bool(re.search(r"\b(?:search\s+(?:the\s+)?web|web\s+search|look\s+up|google)\b", msg_low)) and not wants_browser_control
    is_inline_companion_query = bool(
        payload.include_screen_context
        and re.search(
            r"\b(?:summar|brief|explain|describe|draw|sketch|diagram|illustrate|circle|spotlight|underline|what(?:'s|\s+is)\s+on|focus)\b",
            msg_low,
        )
        and not re.search(
            r"\b(?:run\s+pytest|run\s+test|run\s+command|delete|remove|create\s+file|write\s+file|move\s+files|rename|navigate\s+to|go\s+to|open\s+https?://)\b",
            msg_low,
        )
    )
    return bool(((has_youtube_url or has_social_research_ref or wants_live_web_chat) and not wants_browser_control) or is_inline_companion_query)


def _stream_restricted_refusal(conversation_id: str) -> StreamingResponse:
    """Return SSE refusal when an actionable computer command is sent in Restricted mode."""
    restricted_msg = (
        "I do not have permission to execute tasks or run system tools from Sunday Chat while in Restricted mode. "
        "In Restricted mode, only the System Orchestrator ('Current Task & Command' panel) can execute tasks. "
        "Please issue this command in the System Orchestrator panel below, or switch Autonomy Mode to Full Autonomy."
    )

    async def restricted_events() -> AsyncIterator[bytes]:
        yield _sse({
            "type": "route",
            "provider": "sunday-policy",
            "model": "restricted-guard",
            "is_local": True,
            "autonomy_mode": "restricted",
            "reason": "Restricted mode: task execution only permitted via System Orchestrator",
            "conversation_id": conversation_id,
            "has_images": False,
        })
        yield _sse({"type": "delta", "text": restricted_msg})
        yield _sse({"type": "done"})

    return StreamingResponse(
        restricted_events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def _stream_autonomous_task(
    request: Request,
    payload: ConversationRequest,
    auth: Any,
    conversation_id: str,
) -> StreamingResponse:
    """Execute an actionable chat command via Orchestrator in Full Autonomy and stream live SSE progress."""
    from sunday.api.routers import system_modes

    async def autonomous_task_events() -> AsyncIterator[bytes]:
        from sunday.core.task_models import TaskCreate, TaskStatus
        from sunday.intelligence.modes import get_all_system_roots

        acc_uuid = runtime._account_id(auth)
        dev_uuid = await runtime._ensure_local_worker_bound_to_account(acc_uuid)
        device_env = runtime.get_device_environment(dev_uuid)
        approved_roots = get_all_system_roots(os.getcwd(), device_environment=device_env)
        async with runtime._device_connections_lock:
            paired_online = bool(dev_uuid and dev_uuid in runtime._device_connections)
        from sunday.api.conversation_history import compact_conversation_history, resolve_history_char_budget

        op_mode = str(getattr(runtime.settings, "operating_mode", "local") or "local").lower()
        gw = runtime.get_model_gateway()
        planner_budget = resolve_history_char_budget(gateway=gw, is_local=(op_mode == "local"), purpose="planner")
        raw_history = list(payload.history or [])
        mem_bridge_pre = runtime.get_memory_bridge()
        if not raw_history and mem_bridge_pre is not None and conversation_id:
            try:
                p_ctx = await mem_bridge_pre.prepare_conversation_context(
                    account_id=str(acc_uuid),
                    owner_id=str(acc_uuid),
                    message=payload.message,
                    history=None,
                    is_online_model=(op_mode != "local"),
                    conversation_id=conversation_id,
                )
                raw_history = p_ctx.get("persisted_history") or []
            except Exception as exc:
                logger.debug("Persisted history preload skipped: %s", exc)
        hist_summary, kept_history, _ = compact_conversation_history(raw_history, max_chars=planner_budget)
        saved_prefs: List[str] = []
        if mem_bridge_pre is not None and hasattr(mem_bridge_pre, "list_preferences"):
            try:
                pref_rows = await mem_bridge_pre.list_preferences(
                    account_id=str(acc_uuid), owner_id=str(acc_uuid), limit=20
                )
                saved_prefs = [str(r.get("content") or "").strip() for r in pref_rows if str(r.get("content") or "").strip()]
            except Exception as exc:
                logger.debug("Saved preference preload skipped: %s", exc)
        meta = {
            "account_id": str(acc_uuid),
            "owner_id": str(acc_uuid),
            "device_id": str(dev_uuid) if dev_uuid else None,
            "paired_device_online": paired_online,
            "device_environment": device_env,
            "approved_roots": approved_roots,
            "allowed_roots": approved_roots,
            "autonomy_mode": "full_autonomy",
            "protect_destructive": True,
            "conversation_id": conversation_id,
            "operating_mode": op_mode,
            "offline_lock": system_modes._get_effective_offline_lock(),
            "conversation_history": kept_history,
            "conversation_history_summary": hist_summary,
            "saved_preferences": saved_prefs,
        }
        oc = runtime.get_orchestrator()
        if mem_bridge_pre is not None and payload.message.strip():
            try:
                await mem_bridge_pre._apply_explicit_turn_memory_directives(
                    account_id=str(acc_uuid),
                    owner_id=str(acc_uuid),
                    message=payload.message,
                    history=meta["conversation_history"],
                    conversation_id=conversation_id,
                )
            except Exception as exc:
                logger.debug("Pre-task explicit memory directive skipped: %s", exc)
        inferred_task_type = _infer_chat_task_type(payload.message)
        try:
            from sunday.memory.standing_context import get_companion_context_bridge

            recent_companion_ctx = get_companion_context_bridge().format_recent_context(str(acc_uuid))
            if recent_companion_ctx:
                meta["recent_companion_context"] = recent_companion_ctx
        except Exception as exc:
            logger.debug("Companion context bridge skipped for task metadata: %s", exc)

        yield _sse({
            "type": "route",
            "provider": "sunday-orchestrator",
            "model": f"full_autonomy ({meta['operating_mode']})",
            "is_local": meta["operating_mode"] == "local",
            "autonomy_mode": "full_autonomy",
            "reason": "Full Autonomy chat task execution via Orchestrator",
            "conversation_id": conversation_id,
            "has_images": False,
        })

        if payload.background_handoff:
            resolved_task_msg = _resolve_chat_followup_query(payload.message, payload.history)
            if resolved_task_msg != payload.message.strip():
                resolved_task_msg = f"{payload.message.strip()} ({resolved_task_msg})"
            task = await oc.submit(
                TaskCreate(user_request=resolved_task_msg, task_type=inferred_task_type, metadata=meta)
            )
            t_uuid = uuid.UUID(str(task.id))
            asyncio.create_task(oc.execute(t_uuid))
            handoff_reply = "On it — running that in the background. You can watch progress in the Notch or Arc Dock."
            yield _sse({"type": "task_handoff", "task_id": str(t_uuid), "user_request": resolved_task_msg})
            runtime._emit_ws_raw(
                acc_uuid,
                "task.handoff",
                str(t_uuid),
                {"task_id": str(t_uuid), "user_request": resolved_task_msg, "conversation_id": conversation_id},
            )
            yield _sse({"type": "delta", "text": handoff_reply})
            yield _sse({"type": "done"})
            return

        subscriptions: List[tuple[Any, Any]] = []
        try:
            resolved_task_msg = _resolve_chat_followup_query(payload.message, payload.history)
            if is_verifiable_pushback_followup(payload.message, payload.history):
                prior_user = next(
                    (
                        h.content.strip()
                        for h in reversed(payload.history or [])
                        if h.role == "user" and h.content and h.content.strip() and h.content.strip() != payload.message.strip()
                    ),
                    resolved_task_msg,
                )
                resolved_task_msg = (
                    f"{payload.message.strip()} — User is challenging the previous verified answer to: '{prior_user}'. "
                    "Re-verify directly using real tools (including checking hidden files with include_hidden=True if counting files), "
                    "report the exact verified count/evidence, and politely hold your ground if the user's claim does not match reality."
                )
            elif resolved_task_msg != payload.message.strip():
                resolved_task_msg = f"{payload.message.strip()} ({resolved_task_msg})"
            task = await oc.submit(
                TaskCreate(user_request=resolved_task_msg, task_type=inferred_task_type, metadata=meta)
            )
            t_uuid = uuid.UUID(str(task.id))
            started_mono = time.monotonic()
            raw_init_status = getattr(task, "status", "queued")
            runtime._emit_ws_raw(
                acc_uuid,
                "conversation.turn",
                str(t_uuid),
                {
                    "phase": "started",
                    "conversation_id": conversation_id,
                    "user_message": payload.message.strip(),
                    "task_id": str(t_uuid),
                    "model": f"full_autonomy ({meta['operating_mode']})",
                    "provider": "sunday-orchestrator",
                },
            )
            yield _sse({
                "type": "task_started",
                "task_id": str(t_uuid),
                "task_type": inferred_task_type.value,
                "status": str(getattr(raw_init_status, "value", raw_init_status)),
                "request": payload.message.strip()[:240],
                "operating_mode": meta["operating_mode"],
                "autonomy_mode": "full_autonomy",
                "timestamp": datetime.now(timezone.utc).isoformat(),
            })

            loop = asyncio.get_running_loop()
            event_queue: asyncio.Queue[Dict[str, Any]] = asyncio.Queue()
            stream_closed = False

            def _enqueue_event(ev: Any) -> None:
                if stream_closed:
                    return
                ev_tid = getattr(ev, "task_id", None)
                if ev_tid is None or str(ev_tid) != str(t_uuid):
                    return
                ev_type_raw = getattr(ev, "type", "")
                ev_type = str(getattr(ev_type_raw, "value", ev_type_raw))
                if ev_type in {"task.created", "task.queued"}:
                    return
                item = _format_live_task_progress_event(ev, elapsed_seconds=time.monotonic() - started_mono)
                event_queue.put_nowait(item)

            def _on_pub_event(ev: Any) -> None:
                if stream_closed:
                    return
                try:
                    loop.call_soon_threadsafe(_enqueue_event, ev)
                except RuntimeError as exc:
                    logger.debug("Task event loop callback skipped: %s", exc)

            seen_pub_ids: Set[int] = set()
            for pub_cand in (
                getattr(oc, "publisher", None),
                getattr(getattr(oc, "task_manager", None), "publisher", None),
            ):
                if (
                    pub_cand is not None
                    and id(pub_cand) not in seen_pub_ids
                    and hasattr(pub_cand, "subscribe")
                    and hasattr(pub_cand, "unsubscribe")
                ):
                    seen_pub_ids.add(id(pub_cand))
                    pub_cand.subscribe(_on_pub_event)
                    subscriptions.append((pub_cand, _on_pub_event))

            try:
                await oc.execute(t_uuid)
                worker_obj = getattr(oc, "worker", None)
                worker_running = getattr(worker_obj, "_running", None) if worker_obj is not None else None
                worker_task = worker_running.get(t_uuid) if isinstance(worker_running, dict) else None
                last_emit_mono = started_mono

                if worker_task is not None:
                    while not worker_task.done():
                        if await request.is_disconnected():
                            if hasattr(oc, "cancel"):
                                try:
                                    await oc.cancel(t_uuid)
                                except Exception as exc:
                                    logger.debug("Task cancel on disconnect failed: %s", exc)
                            break
                        if time.monotonic() - started_mono > 1800.0:
                            if hasattr(oc, "cancel"):
                                try:
                                    await oc.cancel(t_uuid)
                                except Exception as exc:
                                    logger.debug("Task cancel on timeout failed: %s", exc)
                            raise asyncio.TimeoutError("Task execution exceeded 1800s budget")
                        try:
                            item = await asyncio.wait_for(event_queue.get(), timeout=0.35)
                            yield _sse(item)
                            last_emit_mono = time.monotonic()
                        except asyncio.TimeoutError:
                            now_mono = time.monotonic()
                            if now_mono - last_emit_mono >= 4.0:
                                last_emit_mono = now_mono
                                yield _sse({
                                    "type": "task_heartbeat",
                                    "task_id": str(t_uuid),
                                    "elapsed_seconds": round(now_mono - started_mono, 1),
                                    "timestamp": datetime.now(timezone.utc).isoformat(),
                                })
                else:
                    for _ in range(300):
                        while not event_queue.empty():
                            yield _sse(event_queue.get_nowait())
                            last_emit_mono = time.monotonic()
                        cur = await oc.get(t_uuid)
                        cur_raw = getattr(cur, "status", "") if cur is not None else ""
                        cur_status = str(getattr(cur_raw, "value", cur_raw)).lower()
                        if cur and cur_status in {
                            TaskStatus.COMPLETED.value,
                            TaskStatus.FAILED.value,
                            TaskStatus.CANCELLED.value,
                            TaskStatus.WAITING_APPROVAL.value,
                            TaskStatus.INTERRUPTED.value,
                        }:
                            break
                        await asyncio.sleep(0.05)

                await asyncio.sleep(0)
                while not event_queue.empty():
                    yield _sse(event_queue.get_nowait())
            finally:
                stream_closed = True
                for pub_cand, handler in subscriptions:
                    try:
                        pub_cand.unsubscribe(handler)
                    except Exception as exc:
                        logger.debug("Task publisher unsubscribe skipped: %s", exc)

            final_task = await oc.get(t_uuid) or task
            final_raw_status = getattr(final_task, "status", "unknown")
            final_status_val = str(getattr(final_raw_status, "value", final_raw_status))
            final_meta = getattr(final_task, "metadata", None) or {}
            approval_key = (str(acc_uuid), conversation_id)
            if final_status_val == "waiting_approval":
                runtime._pending_chat_approvals[approval_key] = {
                    "task_id": str(t_uuid),
                    "created_at": time.monotonic(),
                }
            else:
                cur_entry = runtime._pending_chat_approvals.get(approval_key)
                cur_tid = cur_entry.get("task_id") if isinstance(cur_entry, dict) else cur_entry
                if cur_tid == str(t_uuid):
                    runtime._pending_chat_approvals.pop(approval_key, None)
            yield _sse({
                "type": "task_completed",
                "task_id": str(t_uuid),
                "status": final_status_val,
                "elapsed_seconds": round(time.monotonic() - started_mono, 1),
                "steps_count": len(final_meta.get("plan_steps") or []),
                "error": getattr(final_task, "error", None),
                "timestamp": datetime.now(timezone.utc).isoformat(),
            })

            team_info = (final_meta.get("verification_evidence") or {}).get("team_collaboration")
            reply_text = _format_chat_task_execution_reply(final_task, team_info=team_info)
            yield _sse({"type": "delta", "text": reply_text})
            yield _sse({"type": "done"})
            runtime._emit_ws_raw(
                acc_uuid,
                "conversation.turn",
                str(t_uuid),
                {
                    "phase": "completed",
                    "conversation_id": conversation_id,
                    "user_message": payload.message.strip(),
                    "assistant_message": reply_text,
                    "task_id": str(t_uuid),
                    "status": final_status_val,
                    "model": f"full_autonomy ({meta['operating_mode']})",
                    "provider": "sunday-orchestrator",
                },
            )
            mem_bridge = runtime.get_memory_bridge()
            if mem_bridge is not None and payload.message.strip():
                asyncio.create_task(
                    mem_bridge.process_conversation_turn_async(
                        account_id=acc_uuid,
                        owner_id=acc_uuid,
                        conversation_id=conversation_id,
                        user_message=payload.message,
                        assistant_message=reply_text,
                    )
                )
        except Exception as exc:
            logger.warning("Autonomous chat task execution failed: %s", exc)
            yield _sse({"type": "delta", "text": f"Task execution failed: {exc}"})
            yield _sse({"type": "done"})

    return StreamingResponse(
        autonomous_task_events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


_APPROVAL_PAUSE_OR_REJECT_RE = re.compile(
    r"\b(?:wait|hold\s+on|hold|pause|hang\s+on|one\s+sec|stop|cancel|abort|never\s*mind|nope|nah|no|don'?t|do\s+not|reject|skip)\b",
    re.IGNORECASE,
)
_APPROVAL_MODIFY_RE = re.compile(
    r"\b(?:but|except|keep|leave|spare|save|only|just|instead|unless|however|minus|without|not|change|modify|exclude)\b",
    re.IGNORECASE,
)
_APPROVAL_STRICT_ACCEPT_RE = re.compile(
    r"^(?:"
    r"yes|yeah|yep|yup|approve|approved|confirm|confirmed|proceed|go\s+ahead|do\s+it"
    r"|(?:yes|yeah|yep|sure|ok|okay),?\s*(?:please\s+)?(?:proceed|go\s+ahead|confirm|do\s+it|delete\s+(?:them|those|all\s+of\s+them|the\s+listed(?:\s+(?:files|items))?|what\s+you\s+listed))"
    r"|(?:please\s+)?(?:proceed\s+with\s+deleting(?:\s+(?:them|those|what\s+you\s+listed|the\s+listed(?:\s+(?:files|items))?))?|delete\s+(?:what\s+you\s+listed|those\s+listed(?:\s+(?:files|items))?))"
    r")$",
    re.IGNORECASE,
)
_APPROVAL_PROMPT_MARKERS = (
    "waiting_approval",
    "approval required",
    "reply **yes**",
    "reply yes",
    "paused and asked for your input",
    "confirm",
)


def _classify_approval_reply(message: str) -> Optional[str]:
    raw = (message or "").strip()
    if not raw or len(raw) > 180 or "?" in raw:
        return None
    txt = re.sub(r"\s+", " ", raw.lower()).rstrip(".! ")
    if not txt:
        return None
    txt = re.sub(
        r"^(?:no\s+(?:problem|worries|issue|issues|trouble|sweat|doubt))(?:\s*,\s*|\s+)(?=\S)",
        "",
        txt,
        flags=re.IGNORECASE,
    ).strip()
    if _APPROVAL_PAUSE_OR_REJECT_RE.search(txt):
        return "reject"
    if _APPROVAL_MODIFY_RE.search(txt):
        return "modify"
    if _APPROVAL_STRICT_ACCEPT_RE.fullmatch(txt):
        return "approve"
    return None


async def _invalidate_pending_chat_approval(
    acc_uuid: uuid.UUID,
    conversation_id: str,
    pending_task: Optional[Any],
    oc: Any,
    reason: str,
) -> None:
    from sunday.core.task_models import TaskStatus

    runtime._pending_chat_approvals.pop((str(acc_uuid), conversation_id), None)
    if pending_task is None:
        return
    t_uuid = uuid.UUID(str(pending_task.id))
    if getattr(oc, "approval_store", None) is not None:
        try:
            for rec in oc.approval_store.list_for_task(t_uuid):
                if rec.status.value in {"pending", "approved"}:
                    oc.approval_store.reject(rec.approval_id, task_id=t_uuid, actor="user", reason=reason)
        except Exception as exc:
            logger.debug("Approval store invalidate skipped: %s", exc)
    try:
        await oc.task_manager.update(t_uuid, {"error": reason, "result": reason})
        await oc.task_manager.update_status(t_uuid, TaskStatus.CANCELLED)
    except Exception as exc:
        logger.debug("Waiting task invalidate skipped: %s", exc)


async def _resolve_pending_chat_approval_task(
    acc_uuid: uuid.UUID,
    conversation_id: str,
    oc: Any,
) -> Optional[Any]:
    from sunday.core.task_models import TaskStatus

    key = (str(acc_uuid), conversation_id)
    entry = runtime._pending_chat_approvals.get(key)
    tid_str = entry.get("task_id") if isinstance(entry, dict) else entry
    if tid_str:
        try:
            task = await oc.get(uuid.UUID(tid_str))
            if task is not None and task.status == TaskStatus.WAITING_APPROVAL:
                return task
        except Exception as exc:
            logger.debug("Pending chat approval lookup skipped for %s: %s", tid_str, exc)
        runtime._pending_chat_approvals.pop(key, None)

    try:
        all_tasks = await oc.list()
    except Exception as exc:
        logger.debug("Orchestrator task list failed during pending approval lookup: %s", exc)
        return None
    matching = [
        t
        for t in (all_tasks or [])
        if getattr(t, "status", None) == TaskStatus.WAITING_APPROVAL
        and isinstance(getattr(t, "metadata", None), dict)
        and t.metadata.get("conversation_id") == conversation_id
        and str(t.metadata.get("account_id") or "") == str(acc_uuid)
    ]
    if not matching:
        return None
    matching.sort(key=lambda t: getattr(t, "updated_at", None) or getattr(t, "created_at", None) or datetime.min, reverse=True)
    chosen = matching[0]
    runtime._pending_chat_approvals[key] = {"task_id": str(chosen.id), "created_at": time.monotonic()}
    return chosen


def _history_last_assistant_is_approval_prompt(history: Sequence[Any]) -> bool:
    for turn in reversed(list(history or [])):
        role = str(getattr(turn, "role", None) or (turn.get("role") if isinstance(turn, dict) else "")).lower()
        if role != "assistant":
            continue
        content = str(getattr(turn, "content", None) or (turn.get("content") if isinstance(turn, dict) else "")).lower()
        return any(marker in content for marker in _APPROVAL_PROMPT_MARKERS)
    return True


async def _maybe_handle_pending_chat_approval(
    request: Request,
    payload: ConversationRequest,
    auth: Any,
    conversation_id: str,
) -> Optional[StreamingResponse]:
    """Handle conversational yes/no responses to a pending WAITING_APPROVAL task in this conversation."""
    from sunday.core.task_models import TaskStatus
    from sunday.intelligence.modes import get_all_system_roots

    acc_uuid = runtime._account_id(auth)
    oc = runtime.get_orchestrator()
    pending_task = await _resolve_pending_chat_approval_task(acc_uuid, conversation_id, oc)
    if pending_task is None:
        return None

    # Expire stale pending approval immediately if an unrelated assistant turn occurred since the prompt
    if payload.history and not _history_last_assistant_is_approval_prompt(payload.history):
        await _invalidate_pending_chat_approval(
            acc_uuid, conversation_id, pending_task, oc, "Superseded by newer conversation turn"
        )
        return None

    decision = _classify_approval_reply(payload.message)
    if decision is None:
        await _invalidate_pending_chat_approval(
            acc_uuid, conversation_id, pending_task, oc, "Superseded by unrelated user message"
        )
        return None

    t_uuid = uuid.UUID(str(pending_task.id))
    approval_key = (str(acc_uuid), conversation_id)

    if decision == "modify":
        await _invalidate_pending_chat_approval(
            acc_uuid, conversation_id, pending_task, oc, "User requested modification instead of approving original batch"
        )
        modify_msg = (
            "Got it — I did **not** delete anything from the original list. "
            "Please tell me the exact updated file(s) or action you want, and I'll confirm before deleting."
        )

        async def _modify_events() -> AsyncIterator[bytes]:
            yield _sse({
                "type": "route",
                "provider": "sunday-policy",
                "model": "approval-modified",
                "is_local": True,
                "autonomy_mode": "full_autonomy",
                "reason": "User qualified approval; original batch cancelled without deletion",
                "conversation_id": conversation_id,
                "has_images": False,
            })
            yield _sse({"type": "delta", "text": modify_msg})
            yield _sse({"type": "done"})

        return StreamingResponse(
            _modify_events(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    if decision == "reject":
        await _invalidate_pending_chat_approval(
            acc_uuid, conversation_id, pending_task, oc, "Cancelled by user in chat"
        )
        cancel_msg = "Understood — cancelled. Nothing was deleted or modified."

        async def _cancel_events() -> AsyncIterator[bytes]:
            yield _sse({
                "type": "route",
                "provider": "sunday-policy",
                "model": "approval-cancelled",
                "is_local": True,
                "autonomy_mode": "full_autonomy",
                "reason": "User rejected pending destructive/approval-gated action in chat",
                "conversation_id": conversation_id,
                "has_images": False,
            })
            yield _sse({"type": "delta", "text": cancel_msg})
            yield _sse({"type": "done"})

        return StreamingResponse(
            _cancel_events(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    # decision == "approve"
    meta = dict(pending_task.metadata or {})
    ve = meta.get("verification_evidence") or {}
    pending_pa = ve.get("pending_approval") if isinstance(ve, dict) else None
    pending_q = ve.get("pending_question") if isinstance(ve, dict) else None

    if isinstance(pending_pa, dict) and getattr(oc, "approval_store", None) is not None:
        batch_items = list(pending_pa.get("batch_approvals") or [])
        if not batch_items and pending_pa.get("approval_id"):
            batch_items = [{"approval_id": pending_pa["approval_id"], "step_id": "1"}]

        step_approvals: Dict[str, Dict[str, str]] = {}
        approved_rec = None
        for b_item in batch_items:
            aid_raw = b_item.get("approval_id")
            sid_raw = str(b_item.get("step_id") or "")
            if not aid_raw:
                continue
            try:
                rec = oc.approval_store.approve(
                    uuid.UUID(str(aid_raw)),
                    task_id=t_uuid,
                    actor="user",
                    client_id="chat_stream",
                )
                approved_rec = rec
                step_approvals[sid_raw or str(rec.step_id)] = {
                    "approval_id": str(rec.approval_id),
                    "approval_receipt": str(rec.approval_receipt or ""),
                }
            except Exception as exc:
                logger.debug("Batch approval item %s skipped: %s", aid_raw, exc)

        dev_uuid = await runtime._ensure_local_worker_bound_to_account(acc_uuid)
        device_env = runtime.get_device_environment(dev_uuid)
        approved_roots = get_all_system_roots(os.getcwd(), device_environment=device_env)
        meta["device_id"] = str(dev_uuid) if dev_uuid else meta.get("device_id")
        meta["device_environment"] = device_env or meta.get("device_environment")
        meta["approved_roots"] = approved_roots
        meta["allowed_roots"] = approved_roots
        if step_approvals:
            meta["step_approvals"] = step_approvals
        if approved_rec is not None:
            meta["approval_id"] = str(approved_rec.approval_id)
            meta["approval_receipt"] = approved_rec.approval_receipt
        if pending_pa.get("listed_paths"):
            meta["approved_delete_paths"] = list(pending_pa["listed_paths"])
        await oc.task_manager.update(t_uuid, {"metadata": meta})
        await oc.approve(t_uuid)
        runtime._pending_chat_approvals.pop(approval_key, None)

        async def _resume_events() -> AsyncIterator[bytes]:
            yield _sse({
                "type": "route",
                "provider": "sunday-orchestrator",
                "model": f"full_autonomy ({meta.get('operating_mode', 'auto')})",
                "is_local": str(meta.get("operating_mode", "local")).lower() == "local",
                "autonomy_mode": "full_autonomy",
                "reason": "Resuming approved checkpoint in Full Autonomy",
                "conversation_id": conversation_id,
                "has_images": False,
            })
            started_mono = time.monotonic()
            yield _sse({
                "type": "task_started",
                "task_id": str(t_uuid),
                "task_type": str(getattr(getattr(pending_task, "task_type", None), "value", "system")),
                "status": "queued",
                "request": str(getattr(pending_task, "user_request", "") or payload.message)[:240],
                "operating_mode": str(meta.get("operating_mode", "auto")),
                "autonomy_mode": "full_autonomy",
                "timestamp": datetime.now(timezone.utc).isoformat(),
            })
            await oc.execute(t_uuid)
            for _ in range(300):
                cur = await oc.get(t_uuid)
                cur_raw = getattr(cur, "status", "") if cur is not None else ""
                cur_status = str(getattr(cur_raw, "value", cur_raw)).lower()
                if cur and cur_status in {
                    TaskStatus.COMPLETED.value,
                    TaskStatus.FAILED.value,
                    TaskStatus.CANCELLED.value,
                    TaskStatus.WAITING_APPROVAL.value,
                    TaskStatus.INTERRUPTED.value,
                }:
                    break
                await asyncio.sleep(0.05)

            final_task = await oc.get(t_uuid) or pending_task
            final_raw_status = getattr(final_task, "status", "unknown")
            final_status_val = str(getattr(final_raw_status, "value", final_raw_status))
            if final_status_val == "waiting_approval":
                runtime._pending_chat_approvals[approval_key] = {
                    "task_id": str(t_uuid),
                    "created_at": time.monotonic(),
                }
            yield _sse({
                "type": "task_completed",
                "task_id": str(t_uuid),
                "status": final_status_val,
                "elapsed_seconds": round(time.monotonic() - started_mono, 1),
                "steps_count": len((getattr(final_task, "metadata", None) or {}).get("plan_steps") or []),
                "error": getattr(final_task, "error", None),
                "timestamp": datetime.now(timezone.utc).isoformat(),
            })
            reply_text = _format_chat_task_execution_reply(final_task)
            yield _sse({"type": "delta", "text": reply_text})
            yield _sse({"type": "done"})

        return StreamingResponse(
            _resume_events(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    if isinstance(pending_q, dict):
        listed_items: List[str] = [str(x) for x in (pending_q.get("items") or []) if str(x).strip()]
        if listed_items:
            runtime._pending_chat_approvals.pop(approval_key, None)
            try:
                await oc.task_manager.update(t_uuid, {"result": "User approved listed items."})
                await oc.task_manager.update_status(t_uuid, TaskStatus.COMPLETED)
            except Exception as exc:
                logger.debug("Pending question task completion update skipped: %s", exc)
            scoped_prompt = (
                "Proceed with the approved action ONLY on these exact listed paths (do NOT re-glob or touch any other files): "
                + ", ".join(listed_items)
            )
            scoped_payload = payload.model_copy(update={"message": scoped_prompt})
            return _stream_autonomous_task(request, scoped_payload, auth, conversation_id)

    return None


async def _maybe_handle_pending_forget_confirmation(
    payload: ConversationRequest,
    auth: Any,
    conversation_id: str,
) -> Optional[StreamingResponse]:
    """Handle ask-first confirmation or preview for explicit memory forget requests."""
    mem_bridge = runtime.get_memory_bridge() if hasattr(runtime, "get_memory_bridge") else None
    if mem_bridge is None or not payload.message.strip():
        return None
    acc_str = str(runtime._account_id(auth))

    def _sse_text_response(model_tag: str, reason: str, text: str) -> StreamingResponse:
        async def _events() -> AsyncIterator[bytes]:
            yield _sse({
                "type": "route",
                "provider": "sunday-memory",
                "model": model_tag,
                "is_local": True,
                "autonomy_mode": str(getattr(runtime.settings, "autonomy_mode", "restricted") or "restricted").lower(),
                "reason": reason,
                "conversation_id": conversation_id,
                "has_images": False,
            })
            yield _sse({"type": "delta", "text": text})
            yield _sse({"type": "done"})

        return StreamingResponse(
            _events(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    get_pf = getattr(mem_bridge, "get_pending_forget", None)
    pending = get_pf(account_id=acc_str, conversation_id=conversation_id) if callable(get_pf) else None
    if pending is not None:
        if payload.history and not _history_last_assistant_is_approval_prompt(payload.history):
            mem_bridge.cancel_pending_forget(account_id=acc_str, conversation_id=conversation_id)
        else:
            decision = _classify_approval_reply(payload.message)
            if decision == "approve":
                res = await mem_bridge.confirm_pending_forget(
                    account_id=acc_str,
                    owner_id=acc_str,
                    conversation_id=conversation_id,
                )
                cnt = int(res.get("deleted_count", 0))
                return _sse_text_response(
                    "memory-forget-confirmed",
                    "User confirmed permanent memory deletion",
                    f"Done — permanently removed {cnt} saved memory item(s)." if cnt else "No matching memory items remained to remove.",
                )
            if decision in {"reject", "modify"}:
                mem_bridge.cancel_pending_forget(account_id=acc_str, conversation_id=conversation_id)
                return _sse_text_response(
                    "memory-forget-cancelled",
                    "User cancelled memory deletion",
                    "Understood — kept all of your saved memories unchanged.",
                )
            mem_bridge.cancel_pending_forget(account_id=acc_str, conversation_id=conversation_id)

    from sunday.api.conversation_history import compact_conversation_history, resolve_history_char_budget

    _, hist_dicts, _ = compact_conversation_history(
        payload.history or [],
        max_chars=resolve_history_char_budget(purpose="planner"),
    )
    apply_dir = getattr(mem_bridge, "_apply_explicit_turn_memory_directives", None)
    if not callable(apply_dir):
        return None
    directive = await apply_dir(
        account_id=acc_str,
        owner_id=acc_str,
        message=payload.message,
        history=hist_dicts,
        conversation_id=conversation_id,
    )
    if isinstance(directive, dict) and directive.get("action") in {"confirm_forget", "no_matching_memories"}:
        return _sse_text_response(
            "memory-forget-preview",
            "Previewing memories before deletion and asking user confirmation",
            str(directive.get("prompt") or "Please confirm before removing saved memories."),
        )
    return None


async def _maybe_dispatch_chat_autonomy(
    request: Request,
    payload: ConversationRequest,
    auth: Any,
    conversation_id: str,
    autonomy_mode: str,
) -> Optional[StreamingResponse]:
    """Handle pending approvals, memory forget confirmations, or actionable Full Autonomy tasks in Sunday Chat."""
    from sunday.api import conversation_intent

    if bool(getattr(runtime.settings, "tool_calling_loop_enabled", False)) and not payload.attachments:
        from sunday.cognition.tool_calling_loop import stream_tool_calling_loop_response

        return stream_tool_calling_loop_response(
            payload=payload,
            auth=auth,
            conversation_id=conversation_id,
            autonomy_mode=autonomy_mode,
        )

    if not payload.attachments:
        forget_resp = await _maybe_handle_pending_forget_confirmation(payload, auth, conversation_id)
        if forget_resp is not None:
            return forget_resp

    if autonomy_mode == "full_autonomy" and not payload.attachments:
        approval_resp = await _maybe_handle_pending_chat_approval(request, payload, auth, conversation_id)
        if approval_resp is not None:
            return approval_resp

    if _should_bypass_chat_action_classifier(payload):
        is_actionable = False
    elif not payload.attachments:
        import inspect

        _clf = conversation_intent._classify_actionable_task_request_in_chat
        _params = inspect.signature(_clf).parameters
        if "history" in _params or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in _params.values()):
            is_actionable = await _clf(payload.message, history=payload.history)
        else:
            is_actionable = await _clf(payload.message)
    else:
        is_actionable = False
    if not is_actionable:
        return None

    msg_l = (payload.message or "").strip().lower()
    is_soft_memory_plan = (
        msg_l.startswith(("remember that ", "please remember that ", "keep in mind that "))
        and not any(tok in msg_l for tok in ("delete ", "remove ", "run ", "open ", "browser", "terminal", "shutdown"))
    )
    if autonomy_mode != "full_autonomy":
        return None if is_soft_memory_plan else _stream_restricted_refusal(conversation_id)
    return _stream_autonomous_task(request, payload, auth, conversation_id)


class _SubtitleChunker:
    """Incrementally extract clean spoken subtitle sentences from streamed assistant text."""

    def __init__(self) -> None:
        self.buf = ""
        self.line = 0

    @staticmethod
    def clean(raw: str) -> str:
        s = re.sub(r"[`*_#>]+", "", raw or "")
        return re.sub(r"\s+", " ", s).strip()

    def pop_completed(self, *, force_all: bool = False) -> list[str]:
        emitted: list[str] = []
        while self.buf:
            m_sent = re.match(r"^\s*(.+?[.!?](?:[\"'’”\)\]]*)?)(?:\s+|\n+|$)", self.buf, re.DOTALL)
            if m_sent and len(m_sent.group(1).strip()) >= 8:
                cand = self.clean(m_sent.group(1))
                self.buf = self.buf[m_sent.end():]
                if cand:
                    emitted.append(cand)
                continue
            nl_idx = self.buf.find("\n")
            if nl_idx != -1 and nl_idx >= 20:
                cand = self.clean(self.buf[:nl_idx])
                self.buf = self.buf[nl_idx + 1:]
                if cand:
                    emitted.append(cand)
                continue
            if not force_all and self.line == 0 and not emitted:
                m_clause = re.match(r"^\s*(.{38,160}?[,;:—–])(?:\s+|$)", self.buf, re.DOTALL)
                if m_clause:
                    cand = self.clean(m_clause.group(1))
                    self.buf = self.buf[m_clause.end():]
                    if cand:
                        emitted.append(cand)
                    continue
            break
        if force_all and self.buf.strip():
            cand = self.clean(self.buf)
            self.buf = ""
            if cand:
                emitted.append(cand)
        return emitted


async def _stream_gateway_with_fallback(
    *,
    request: Request,
    payload: ConversationRequest,
    prompt: str,
    messages: Optional[List[Dict[str, str]]] = None,
    drawing_active: Optional[bool] = None,
    gateway: Any,
    account_uuid: uuid.UUID,
    conversation_id: str,
    mem_bridge: Any,
    personal_context: Optional[Dict[str, Any]],
    target_provider: str,
    target_model: str,
    is_local_model: bool,
    route_reason: str,
    collaboration_meta: Optional[Dict[str, Any]],
    extracted_image_text: str,
    images_b64: List[str],
    pass_images_to_model: bool,
    companion_screenshot_b64: Optional[str],
    active_screen_ctx: Optional[Dict[str, Any]],
    companion_window_title: str,
    harvest_ms: float,
) -> AsyncIterator[bytes]:
    """Stream LLM tokens with inline memory edits, draw DSL ops, subtitles, and pre-output failover."""
    from sunday.voice.draw_dsl import StreamingDirectiveFilter, snap_draw_op_to_screen_context

    assistant_chunks: list[str] = []
    active_provider = target_provider
    active_model = target_model
    active_is_local = is_local_model
    active_reason = route_reason
    is_drawing_active = bool(payload.enable_drawing) if drawing_active is None else bool(drawing_active)
    chat_temperature = 0.35 if (is_drawing_active or (payload.task_hint or "").strip().lower() == "coding") else 0.65
    chat_max_tokens = (6144 if is_drawing_active else 4096) if not active_is_local else 2048
    is_scroll_cont = bool(payload.scroll_continuation)
    can_auto_fallback = (
        payload.model.lower() == "auto"
        and not payload.provider
        and hasattr(gateway, "router")
        and hasattr(gateway, "_get_active_modes")
        and hasattr(gateway, "registry")
    )
    tried_models: set[tuple[str, str]] = set()
    try:
        runtime._emit_ws_raw(
            account_uuid,
            "conversation.turn",
            None,
            {
                "phase": "started",
                "conversation_id": conversation_id,
                "user_message": payload.message.strip(),
                "model": active_model,
                "provider": active_provider,
            },
        )
        for attempt in range(4):
            tried_models.add((active_provider, active_model))
            yield _sse({
                "type": "route",
                "provider": active_provider,
                "model": active_model,
                "is_local": active_is_local,
                "reason": active_reason,
                "conversation_id": conversation_id,
                "has_images": bool(images_b64),
                **({"collaboration": collaboration_meta} if collaboration_meta and attempt == 0 else {}),
                **({"extracted_image_text": extracted_image_text} if extracted_image_text else {}),
            })
            if active_provider == "my_gpu":
                yield _sse({
                    "type": "status",
                    "provider": "my_gpu",
                    "text": "Starting GPU\u2026",
                })
            call_kwargs = _build_stream_kwargs(
                gateway,
                active_provider,
                active_model,
                images_b64=images_b64,
                pass_images_to_model=pass_images_to_model,
                companion_screenshot_b64=companion_screenshot_b64,
            )
            tag_buffer = ""
            directive_filter = StreamingDirectiveFilter() if (is_drawing_active or payload.voice_mode) else None
            chunker = _SubtitleChunker()
            t_stream_start = time.perf_counter()
            first_token_ms: Optional[float] = None
            first_subtitle_ms: Optional[float] = None

            async def _emit_filtered_text(raw_piece: str, *, flush: bool = False):
                nonlocal first_token_ms, first_subtitle_ms
                if not raw_piece and not flush:
                    return
                if directive_filter is None:
                    if raw_piece:
                        if first_token_ms is None:
                            first_token_ms = round((time.perf_counter() - t_stream_start) * 1000.0, 1)
                        assistant_chunks.append(raw_piece)
                        yield _sse({"type": "delta", "text": raw_piece})
                    return
                parsed_dir = directive_filter.feed(raw_piece) if not flush else directive_filter.flush()
                if parsed_dir.clean_spoken_text:
                    if first_token_ms is None:
                        first_token_ms = round((time.perf_counter() - t_stream_start) * 1000.0, 1)
                    assistant_chunks.append(parsed_dir.clean_spoken_text)
                    yield _sse({"type": "delta", "text": parsed_dir.clean_spoken_text})
                    chunker.buf += parsed_dir.clean_spoken_text
                    for sub_txt in chunker.pop_completed(force_all=False):
                        if first_subtitle_ms is None:
                            first_subtitle_ms = round((time.perf_counter() - t_stream_start) * 1000.0, 1)
                        yield _sse({"type": "subtitle", "text": sub_txt, "line": chunker.line})
                        chunker.line += 1
                if parsed_dir.draw_ops:
                    summary = [
                        f"{op.get('op')}(id={op.get('id')},code={len(op.get('code') or '')},parts={len(op.get('parts') or [])})"
                        for op in parsed_dir.draw_ops
                    ]
                    logger.info("[draw_dsl] emitted %d op(s): %s", len(parsed_dir.draw_ops), ", ".join(summary))
                    for op in parsed_dir.draw_ops:
                        if op.get("op") == "figure3d" and isinstance(op.get("code"), str) and op["code"].strip():
                            preview = op["code"][:600].replace("\r", "").replace("\n", " | ")
                            logger.info("[draw_dsl] figure3d code preview (%s): %s", op.get("id"), preview)
                for d_op in parsed_dir.draw_ops:
                    if isinstance(d_op.get("line"), int) and not isinstance(d_op.get("line"), bool):
                        if d_op["line"] > chunker.line + 2:
                            d_op["line"] = chunker.line + 1
                    d_op = snap_draw_op_to_screen_context(d_op, active_screen_ctx)
                    yield _sse({"type": "draw_op", "op": d_op})
                    runtime._emit_ws_raw(account_uuid, "canvas.draw_op", None, {"op": d_op, "conversation_id": conversation_id})
                if flush:
                    for sub_txt in chunker.pop_completed(force_all=True):
                        if first_subtitle_ms is None:
                            first_subtitle_ms = round((time.perf_counter() - t_stream_start) * 1000.0, 1)
                        yield _sse({"type": "subtitle", "text": sub_txt, "line": chunker.line})
                        chunker.line += 1
                    if is_scroll_cont:
                        logger.info(
                            "[walkthrough.latency] model=%s/%s harvest_ms=%.1f ttft_ms=%.1f first_subtitle_ms=%.1f",
                            active_provider,
                            active_model,
                            harvest_ms,
                            first_token_ms or -1.0,
                            first_subtitle_ms or -1.0,
                        )
                for s_item in parsed_dir.seen_items:
                    try:
                        from sunday.memory.user_model import get_dialectic_user_model

                        get_dialectic_user_model().record_signal(
                            str(account_uuid), category="workflow_patterns", key=s_item[:80], value=s_item, note=s_item
                        )
                    except Exception as exc:
                        logger.debug("Seen-signal recording skipped: %s", exc)
                for n_item in parsed_dir.noted_items:
                    try:
                        from sunday.memory.user_model import get_dialectic_user_model

                        get_dialectic_user_model().record_signal(
                            str(account_uuid), category="preferences", key=n_item[:80], value=n_item, note=n_item
                        )
                    except Exception as exc:
                        logger.debug("Noted-signal recording skipped: %s", exc)

            try:
                stream_hints = {
                    **(call_kwargs.pop("hints", None) or {}),
                    "stream": True,
                    "classification_text": _routing_classification_text(payload.message, payload.attachments),
                }
                if messages:
                    call_kwargs["messages"] = messages
                async for chunk in gateway.stream(
                    prompt=prompt,
                    provider=active_provider,
                    model=active_model,
                    temperature=chat_temperature,
                    max_tokens=chat_max_tokens,
                    hints=stream_hints,
                    **call_kwargs,
                ):
                    if await request.is_disconnected():
                        break
                    if chunk.text:
                        tag_buffer += chunk.text
                        while True:
                            lower_buf = tag_buffer.lower()
                            tag_start = lower_buf.find("<memory_edit")
                            if tag_start == -1:
                                partial_idx = lower_buf.rfind("<")
                                if partial_idx != -1 and "<memory_edit".startswith(lower_buf[partial_idx:]):
                                    safe_prefix = tag_buffer[:partial_idx]
                                    tag_buffer = tag_buffer[partial_idx:]
                                else:
                                    safe_prefix = tag_buffer
                                    tag_buffer = ""
                                if safe_prefix:
                                    async for sse_b in _emit_filtered_text(safe_prefix):
                                        yield sse_b
                                break

                            if tag_start > 0:
                                safe_prefix = tag_buffer[:tag_start]
                                async for sse_b in _emit_filtered_text(safe_prefix):
                                    yield sse_b
                                tag_buffer = tag_buffer[tag_start:]

                            gt_idx = tag_buffer.find(">")
                            if gt_idx == -1:
                                if len(tag_buffer) > 1024:
                                    async for sse_b in _emit_filtered_text(tag_buffer):
                                        yield sse_b
                                    tag_buffer = ""
                                break

                            end_close = tag_buffer.lower().find("</memory_edit>", gt_idx)
                            tag_end = (end_close + len("</memory_edit>")) if end_close != -1 else (gt_idx + 1)
                            complete_tag = tag_buffer[:tag_end]
                            tag_buffer = tag_buffer[tag_end:]
                            if mem_bridge is not None and hasattr(mem_bridge, "apply_inline_memory_edits"):
                                cleaned_tag, applied_edits = await mem_bridge.apply_inline_memory_edits(
                                    account_id=account_uuid,
                                    owner_id=account_uuid,
                                    text=complete_tag,
                                )
                                if cleaned_tag:
                                    async for sse_b in _emit_filtered_text(cleaned_tag):
                                        yield sse_b
                                if applied_edits:
                                    yield _sse({"type": "memory_edit", "edits": applied_edits})
                    if chunk.done:
                        if tag_buffer:
                            if mem_bridge is not None and hasattr(mem_bridge, "apply_inline_memory_edits"):
                                cleaned_tail, applied_edits = await mem_bridge.apply_inline_memory_edits(
                                    account_id=account_uuid,
                                    owner_id=account_uuid,
                                    text=tag_buffer,
                                )
                                if cleaned_tail:
                                    async for sse_b in _emit_filtered_text(cleaned_tail):
                                        yield sse_b
                                if applied_edits:
                                    yield _sse({"type": "memory_edit", "edits": applied_edits})
                            else:
                                async for sse_b in _emit_filtered_text(tag_buffer):
                                    yield sse_b
                            tag_buffer = ""
                        async for sse_b in _emit_filtered_text("", flush=True):
                            yield sse_b
                        break
                if tag_buffer:
                    async for sse_b in _emit_filtered_text(tag_buffer):
                        yield sse_b
                    tag_buffer = ""
                async for sse_b in _emit_filtered_text("", flush=True):
                    yield sse_b
                break
            except Exception as stream_exc:
                from sunday.intelligence.modes import is_local_provider
                from sunday.intelligence.providers.base import (
                    AuthenticationError as ProvAuthError,
                    CapabilityNotSupportedError,
                    ProviderError,
                    ProviderUnavailableError,
                    RateLimitError,
                )
                from sunday.intelligence.router import OfflineLockBlockedError, PrivacyPolicyViolationError

                if not os.environ.get("PYTEST_CURRENT_TEST"):
                    if isinstance(stream_exc, RateLimitError):
                        runtime._UNREACHABLE_STREAM_TARGETS[(active_provider, active_model)] = time.monotonic() + 90.0
                    elif isinstance(stream_exc, ProviderUnavailableError):
                        runtime._UNREACHABLE_STREAM_TARGETS[(active_provider, active_model)] = time.monotonic() + 25.0
                    elif isinstance(stream_exc, ProviderError) and not assistant_chunks:
                        runtime._UNREACHABLE_STREAM_TARGETS[(active_provider, active_model)] = time.monotonic() + 45.0

                if isinstance(
                    stream_exc,
                    (
                        OfflineLockBlockedError,
                        PrivacyPolicyViolationError,
                        CapabilityNotSupportedError,
                    ),
                ):
                    raise
                if isinstance(stream_exc, ProvAuthError) and not can_auto_fallback:
                    raise
                if hasattr(gateway, "_mark_model_unhealthy_on_load_error"):
                    gateway._mark_model_unhealthy_on_load_error(active_provider, active_model, stream_exc)
                if attempt >= 3 or assistant_chunks or not can_auto_fallback:
                    raise

                alt_entry = _select_fallback_stream_target(
                    gateway,
                    payload,
                    tried_models=tried_models,
                    images_b64=images_b64,
                    pass_images_to_model=pass_images_to_model,
                )
                if alt_entry is None:
                    raise
                logger.warning(
                    "Primary conversation stream %s/%s failed before output (%s); falling back to %s/%s",
                    active_provider,
                    active_model,
                    type(stream_exc).__name__,
                    alt_entry.provider,
                    alt_entry.name,
                )
                prev_model = active_model
                active_provider = alt_entry.provider
                active_model = alt_entry.name
                active_is_local = bool(alt_entry.is_local or is_local_provider(alt_entry.provider))
                active_reason = f"Fallback after {prev_model} error"
        assistant_full = "".join(assistant_chunks).strip()
        if not assistant_full:
            logger.warning("Conversation stream produced empty output for %s/%s", active_provider, active_model)
            yield _sse({"type": "error", "detail": "The model returned no response. Please try again."})
            return

        yield _sse({"type": "done"})
        try:
            from sunday.memory.standing_context import get_companion_context_bridge

            get_companion_context_bridge().record_turn(
                str(account_uuid),
                payload.message,
                assistant_full,
                window_title=companion_window_title,
            )
        except Exception as exc:
            logger.debug("Companion context turn recording skipped: %s", exc)

        runtime._emit_ws_raw(
            account_uuid,
            "conversation.turn",
            None,
            {
                "phase": "completed",
                "conversation_id": conversation_id,
                "user_message": payload.message.strip(),
                "assistant_message": assistant_full,
                "model": active_model,
                "provider": active_provider,
                "status": "completed",
            },
        )

        if mem_bridge is not None and payload.message.strip():
            assessment = (personal_context or {}).get("emotional_assessment")
            asyncio.create_task(
                mem_bridge.process_conversation_turn_async(
                    account_id=account_uuid,
                    owner_id=account_uuid,
                    conversation_id=conversation_id,
                    user_message=payload.message,
                    assistant_message=assistant_full,
                    emotional_assessment=assessment,
                )
            )
    except Exception as exc:
        from sunday.core.audit import redact_secrets

        logger.warning("Conversation stream failed: %s", redact_secrets(str(exc)))
        detail = "Local conversation generation failed." if active_is_local else "Online conversation generation failed."
        yield _sse({"type": "error", "detail": detail})


async def _prepare_conversation_context(
    *,
    request: Request,
    payload: ConversationRequest,
    auth: Any,
    account_uuid: uuid.UUID,
    conversation_id: str,
    is_local_model: bool,
    op_mode: str,
    eff_lock: str,
) -> tuple[Any, Optional[Dict[str, Any]], Optional[str], Optional[str], List[Dict[str, str]], Any, str]:
    """Gather personal memory, introspection/self-model, URL documents, screen context, and learned how-tos."""
    from sunday.api.conversation_prompt import ConversationMessage, _extract_chat_url_documents
    from sunday.api.conversation_screen import _harvest_companion_screen_context

    mem_bridge = runtime.get_memory_bridge()
    personal_context: Optional[Dict[str, Any]] = None
    if mem_bridge is not None:
        try:
            personal_context = await mem_bridge.prepare_conversation_context(
                account_id=account_uuid,
                owner_id=account_uuid,
                message=payload.message,
                history=[{"role": h.role, "content": h.content} for h in payload.history],
                is_online_model=not is_local_model,
                voice_mode=payload.voice_mode,
                conversation_id=payload.conversation_id,
            )
        except Exception as exc:
            logger.warning("Personal context preparation degraded: %s", exc)

    introspection_answer: Optional[str] = None
    system_awareness_summary: Optional[str] = None
    try:
        from sunday.cognition.capability_registry import get_capability_registry
        from sunday.cognition.introspection import IntrospectionEngine

        is_introspection = IntrospectionEngine.is_introspection_query(payload.message)
        if is_introspection or _needs_system_awareness(payload.message):
            cap_reg = get_capability_registry()
            sm = await runtime.build_live_self_model(auth=auth, force_refresh=False)
            system_awareness_summary = sm.compact_awareness_block()
        else:
            cap_reg = None
            sm = None
        if is_introspection and cap_reg is not None and sm is not None:
            hist = await cap_reg.load_persisted_history(limit=15)
            exp_store = None
            try:
                from sunday.cognition.experience_learner import get_experience_learning_store

                exp_store = get_experience_learning_store()
            except Exception as exc:
                logger.debug("Introspection experience_store unavailable: %s", exc)

            comp_model = None
            try:
                from sunday.autonomy.calibration import get_competence_model

                comp_model = get_competence_model()
            except Exception as exc:
                logger.debug("Introspection competence_model unavailable: %s", exc)

            aut_ledger = None
            try:
                from sunday.autonomy.trust_ledger import get_autonomy_ledger

                aut_ledger = get_autonomy_ledger()
            except Exception as exc:
                logger.debug("Introspection autonomy_ledger unavailable: %s", exc)

            event_repo = None
            try:
                from sunday.core.execution_events import get_execution_event_repository

                event_repo = get_execution_event_repository()
            except Exception as exc:
                logger.debug("Introspection event_repo unavailable: %s", exc)

            introspection_answer = IntrospectionEngine(cap_reg).answer(
                payload.message,
                self_model=sm,
                history=hist,
                account_id=str(account_uuid),
                experience_store=exp_store,
                competence_model=comp_model,
                autonomy_ledger=aut_ledger,
                event_repo=event_repo,
            ).get("answer")
    except Exception as exc:
        logger.debug("Introspection grounding skipped: %s", exc)

    effective_chat_history = list(payload.history or [])
    if not effective_chat_history and personal_context and personal_context.get("persisted_history"):
        effective_chat_history = [
            ConversationMessage(role=str(t["role"]), content=str(t["content"]))
            for t in personal_context["persisted_history"]
        ]

    extracted_url_documents = await _extract_chat_url_documents(
        payload.message,
        operating_mode=op_mode,
        offline_lock=eff_lock,
        history=effective_chat_history,
    )

    client_host = getattr(getattr(request, "client", None), "host", "") or ""
    screen_ctx = await _harvest_companion_screen_context(
        payload,
        is_loopback_client=client_host in {"127.0.0.1", "::1", "localhost", ""},
    )

    learned_howtos_section = ""
    try:
        from sunday.memory.standing_context import get_learned_howtos, get_standing_context_ledger

        raw_howto = get_learned_howtos().format_prompt_section(payload.message)
        if raw_howto and get_standing_context_ledger().needs_carrying(conversation_id, "howtos", raw_howto):
            learned_howtos_section = raw_howto
    except Exception as exc:
        logger.debug("Learned how-tos lookup skipped: %s", exc)
        learned_howtos_section = ""

    return (
        mem_bridge,
        personal_context,
        introspection_answer,
        system_awareness_summary,
        extracted_url_documents,
        screen_ctx,
        learned_howtos_section,
    )

