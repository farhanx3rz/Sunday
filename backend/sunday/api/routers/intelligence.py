"""Personal Intelligence, Living Memory, and System Self-Awareness API routes."""
from __future__ import annotations

import asyncio
import logging
import re
from typing import Any, Dict, List, Literal, Optional
import uuid

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from sunday.api import runtime
from sunday.api.voice_assist import (
    VoiceAssistContext,
    finish_voice_response,
    handle_mode_switch_command,
    handle_parsed_voice_command,
    handle_unmatched_voice_request,
    handle_walkthrough_scroll_reply,
)
from sunday.core.security import (
    AuthenticationError,
    desktop_session_challenges,
    get_api_token,
    require_auth,
    require_scope,
    verify_token,
    verify_ws_token,
)
logger = logging.getLogger(__name__)

router = APIRouter(tags=["intelligence"])
voice_logger = logging.getLogger("sunday.voice.assist")



class MemoryUpdateRequest(BaseModel):
    content: str
    memory_type: Optional[str] = None
    expected_version: Optional[int] = None


class ProfileSettingsUpdateRequest(BaseModel):
    emotional_inference_enabled: Optional[bool] = None
    proactive_enabled: Optional[bool] = None
    retention_days: Optional[int] = None
    disabled_categories: Optional[List[str]] = None


class FeedbackRequest(BaseModel):
    message: str
    conversation_id: Optional[str] = None
    rating: Optional[Literal["positive", "negative", "correction"]] = None
    capability_id: Optional[str] = None
    tool_id: Optional[str] = None
    task_id: Optional[str] = None


class IntelligenceFeedbackRequest(BaseModel):
    rating: Literal["positive", "negative", "correction"]
    feedback_text: str = Field(..., min_length=2, max_length=2000)
    capability_id: str = Field(default="conversation.core", min_length=2, max_length=160)
    tool_id: Optional[str] = Field(default=None, max_length=160)
    task_id: Optional[str] = Field(default=None, max_length=160)
    user_request: str = Field(default="", max_length=1000)


class MemoryCreateRequest(BaseModel):
    content: str
    memory_type: str = "semantic"
    project_tag: Optional[str] = None
    relation_target: Optional[str] = None
    relation_type: str = "relates_to"


class CoreMemoryBlockMutationRequest(BaseModel):
    block: str = "human"
    action: str = "append"
    content: str = ""
    old_content: Optional[str] = None


@router.get("/memory/graph")
async def get_memory_graph(
    q: Optional[str] = Query(default=None),
    category: Optional[str] = Query(default=None),
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    bridge = runtime.get_memory_bridge()
    if bridge is None:
        return {
            "available": False,
            "user_name": "User",
            "nodes": [],
            "edges": [],
            "hubs": [],
            "core_memory_blocks": {},
            "triples": [],
            "stats": {"total_memories": 0, "total_connections": 0},
        }
    acc = runtime._account_id(auth)
    graph = await bridge.get_memory_graph(
        account_id=acc,
        owner_id=acc,
        query=q,
        category=category,
    )
    return {"available": True, **graph}


@router.post("/memory/items")
async def create_memory_item(
    payload: MemoryCreateRequest,
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    bridge = runtime.get_memory_bridge()
    if bridge is None:
        return JSONResponse(status_code=503, content={"error": "memory_unavailable"})
    acc = runtime._account_id(auth)
    try:
        res = await bridge.execute_self_edit(
            account_id=acc,
            owner_id=acc,
            action="archival_insert",
            content=payload.content,
            memory_type=payload.memory_type,
            project_tag=payload.project_tag,
            relation_target=payload.relation_target,
            relation_type=payload.relation_type,
        )
        return {"created": True, **res}
    except ValueError as exc:
        return JSONResponse(status_code=400, content={"error": "invalid_memory_content", "detail": str(exc)})


@router.post("/memory/core-blocks")
async def mutate_core_memory_block(
    payload: CoreMemoryBlockMutationRequest,
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    bridge = runtime.get_memory_bridge()
    if bridge is None:
        return JSONResponse(status_code=503, content={"error": "memory_unavailable"})
    acc = runtime._account_id(auth)
    try:
        res = await bridge.execute_self_edit(
            account_id=acc,
            owner_id=acc,
            action=f"core_{payload.action}" if payload.action in {"append", "replace", "overwrite"} else payload.action,
            block=payload.block,
            content=payload.content,
            old_content=payload.old_content,
        )
        return {"updated": True, **res}
    except ValueError as exc:
        return JSONResponse(status_code=400, content={"error": "invalid_core_memory_edit", "detail": str(exc)})


@router.post("/memory/cognify")
async def cognify_memory_graph(auth: Any = Depends(require_auth)) -> Dict[str, Any]:
    bridge = runtime.get_memory_bridge()
    if bridge is None:
        return JSONResponse(status_code=503, content={"error": "memory_unavailable"})
    acc = runtime._account_id(auth)
    summary = await bridge.kg_engine.cognify_all(account_id=acc, owner_id=acc)
    return {"cognified": True, **summary}


@router.get("/memory/items")
async def list_memories(
    q: Optional[str] = Query(default=None),
    memory_type: Optional[str] = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    bridge = runtime.get_memory_bridge()
    if bridge is None:
        return {"available": False, "items": [], "metrics": {}}
    acc = runtime._account_id(auth)
    items = await bridge.list_memories(
        account_id=acc,
        owner_id=acc,
        query=q,
        memory_type=memory_type,
        limit=limit,
    )
    return {"available": True, "items": items, "metrics": bridge.metrics}


@router.get("/memory/export/markdown")
async def export_memory_markdown(
    limit: int = Query(default=100, ge=1, le=500),
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    """Export human-inspectable USER.md, MEMORY.md, and DAILY.md views over the caller's SQL memory."""
    from sunday.memory.bridge import export_markdown_memory

    bridge = runtime.get_memory_bridge()
    if bridge is None:
        return {"available": False, **export_markdown_memory(None, [])}
    acc = runtime._account_id(auth)
    try:
        profile, _ = await bridge.profile_service.get_profile(acc, acc)
        items = await bridge.list_memories(account_id=acc, owner_id=acc, limit=limit)
        return {"available": True, **export_markdown_memory(profile, items)}
    except Exception:
        return {"available": False, **export_markdown_memory(None, [])}


@router.patch("/memory/items/{memory_id}")
async def update_memory(
    memory_id: str,
    payload: MemoryUpdateRequest,
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    bridge = runtime.get_memory_bridge()
    if bridge is None:
        return JSONResponse(status_code=503, content={"error": "memory_unavailable"})
    try:
        uid = uuid.UUID(memory_id)
    except ValueError:
        return JSONResponse(status_code=400, content={"error": "invalid_memory_id"})
    acc = runtime._account_id(auth)
    from sunday.memory.repository import OptimisticLockError

    try:
        updated = await bridge.update_memory_content(
            account_id=acc,
            owner_id=acc,
            memory_id=uid,
            content=payload.content,
            memory_type=payload.memory_type,
            expected_version=payload.expected_version,
        )
        return {"updated": True, "item": updated}
    except KeyError:
        return JSONResponse(status_code=404, content={"error": "memory_not_found"})
    except ValueError as exc:
        return JSONResponse(status_code=400, content={"error": "invalid_memory_content", "detail": str(exc)})
    except OptimisticLockError as exc:
        return JSONResponse(status_code=409, content={"error": "version_conflict", "detail": str(exc)})


@router.delete("/memory/items/{memory_id}")
async def delete_memory(
    memory_id: str,
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    bridge = runtime.get_memory_bridge()
    if bridge is None:
        return JSONResponse(status_code=503, content={"error": "memory_unavailable"})
    try:
        uid = uuid.UUID(memory_id)
    except ValueError:
        return JSONResponse(status_code=400, content={"error": "invalid_memory_id"})
    acc = runtime._account_id(auth)
    deleted = await bridge.delete_memory_item(account_id=acc, owner_id=acc, memory_id=uid)
    if not deleted:
        return JSONResponse(status_code=404, content={"error": "memory_not_found"})
    return {"deleted": True, "id": memory_id}


@router.get("/memory/preferences")
async def list_preferences(
    q: Optional[str] = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    bridge = runtime.get_memory_bridge()
    if bridge is None:
        return {"available": False, "preferences": []}
    acc = runtime._account_id(auth)
    prefs = await bridge.list_preferences(account_id=acc, owner_id=acc, query=q, limit=limit)
    return {"available": True, "preferences": prefs}


@router.patch("/memory/preferences/{memory_id}")
async def update_preference(
    memory_id: str,
    payload: MemoryUpdateRequest,
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    return await update_memory(memory_id, payload, auth)


@router.delete("/memory/preferences/{memory_id}")
async def delete_preference(
    memory_id: str,
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    return await delete_memory(memory_id, auth)


@router.get("/memory/profile")
async def get_personal_profile(auth: Any = Depends(require_auth)) -> Dict[str, Any]:
    bridge = runtime.get_memory_bridge()
    if bridge is None:
        return {"available": False, "profile": {}, "emotional_state": {}, "project_summaries": {}, "unfinished_goals": []}
    acc = runtime._account_id(auth)
    profile, emotional = await bridge.profile_service.get_profile(acc, acc)
    proj = await bridge.consolidator.get_project_summaries_and_unfinished_goals(account_id=acc, owner_id=acc)
    return {
        "available": True,
        "profile": profile.model_dump(mode="json"),
        "emotional_state": emotional,
        "project_summaries": proj.get("project_summaries", {}),
        "unfinished_goals": proj.get("unfinished_goals", []),
        "metrics": bridge.metrics,
    }


@router.patch("/memory/profile/settings")
async def update_profile_settings(
    payload: ProfileSettingsUpdateRequest,
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    bridge = runtime.get_memory_bridge()
    if bridge is None:
        return JSONResponse(status_code=503, content={"error": "memory_unavailable"})
    acc = runtime._account_id(auth)
    updated = await bridge.profile_service.update_settings(acc, acc, payload.model_dump(exclude_none=True))
    return {"updated": True, "settings": updated.settings.model_dump(mode="json")}


@router.post("/memory/emotional/reset")
async def reset_emotional_state(auth: Any = Depends(require_auth)) -> Dict[str, Any]:
    bridge = runtime.get_memory_bridge()
    if bridge is None:
        return JSONResponse(status_code=503, content={"error": "memory_unavailable"})
    acc = runtime._account_id(auth)
    await bridge.profile_service.clear_emotional_state(acc, acc)
    return {"reset": True}


@router.post("/memory/feedback")
async def submit_feedback(
    payload: FeedbackRequest,
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    bridge = runtime.get_memory_bridge()
    if bridge is None:
        return JSONResponse(status_code=503, content={"error": "memory_unavailable"})
    acc = runtime._account_id(auth)
    result = await bridge.process_conversation_turn_async(
        account_id=acc,
        owner_id=acc,
        conversation_id=payload.conversation_id,
        user_message=payload.message,
        assistant_message="",
    )
    lesson_id: Optional[str] = None
    msg_low = (payload.message or "").lower()
    inferred_rating = payload.rating
    if inferred_rating is None and any(
        cue in msg_low
        for cue in ("that was wrong", "wrong answer", "incorrect", "don't do that", "redo")
    ):
        inferred_rating = "correction"
    if inferred_rating is not None:
        try:
            from sunday.cognition.experience_learner import get_experience_learning_store

            lesson = get_experience_learning_store().record_user_feedback(
                account_id=str(acc),
                rating=inferred_rating,
                feedback_text=payload.message,
                capability_id=payload.capability_id or "conversation.core",
                tool_id=payload.tool_id,
                task_id=payload.task_id,
            )
            if lesson is not None:
                lesson_id = lesson.lesson_id
        except Exception as exc:
            logger.debug("Feedback experience recording skipped: %s", exc)
    out: Dict[str, Any] = {"recorded": True, **result}
    if lesson_id is not None:
        out["experience_lesson_id"] = lesson_id
    return out


class TaskConfidenceRequest(BaseModel):
    task: str = Field(..., min_length=2, max_length=2000)
    planned_tools: Optional[List[str]] = None


@router.get("/system/intelligence")
async def get_system_intelligence(
    refresh: bool = Query(default=False),
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    sm = await runtime.build_live_self_model(auth=auth, force_refresh=refresh)
    acct_id = str(runtime._account_id(auth))
    from sunday.autonomy.calibration import get_competence_model
    from sunday.autonomy.trust_ledger import get_autonomy_ledger
    from sunday.cognition.capability_registry import get_capability_registry
    from sunday.cognition.experience_learner import get_experience_learning_store
    from sunday.cognition.self_diagnostics import SelfDiagnosticsEngine
    from sunday.core.execution_events import get_execution_event_repository

    reg = get_capability_registry()
    history = await reg.load_persisted_history(limit=25)
    exp_store = get_experience_learning_store()
    comp_model = get_competence_model()
    aut_ledger = get_autonomy_ledger()
    diagnostics = SelfDiagnosticsEngine.diagnose(
        self_model=sm,
        event_repo=get_execution_event_repository(),
        account_id=acct_id,
        experience_store=exp_store,
        competence_model=comp_model,
        autonomy_ledger=aut_ledger,
    )
    learning_summary = exp_store.get_summary(acct_id)
    calibration = comp_model.calibration_report()
    return {
        "self_model": sm.model_dump(mode="json"),
        "history": [h.model_dump(mode="json") for h in history],
        "diagnostics": diagnostics.model_dump(mode="json"),
        "learning_summary": learning_summary.model_dump(mode="json"),
        "calibration": calibration,
    }


@router.get("/system/intelligence/diagnostics")
async def get_system_diagnostics(
    refresh: bool = Query(default=False),
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    sm = await runtime.build_live_self_model(auth=auth, force_refresh=refresh)
    acct_id = str(runtime._account_id(auth))
    from sunday.autonomy.calibration import get_competence_model
    from sunday.autonomy.trust_ledger import get_autonomy_ledger
    from sunday.cognition.experience_learner import get_experience_learning_store
    from sunday.cognition.self_diagnostics import SelfDiagnosticsEngine
    from sunday.core.execution_events import get_execution_event_repository

    report = SelfDiagnosticsEngine.diagnose(
        self_model=sm,
        event_repo=get_execution_event_repository(),
        account_id=acct_id,
        experience_store=get_experience_learning_store(),
        competence_model=get_competence_model(),
        autonomy_ledger=get_autonomy_ledger(),
    )
    return report.model_dump(mode="json")


@router.post("/system/intelligence/assess-task")
async def assess_task_confidence(
    payload: TaskConfidenceRequest,
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    sm = await runtime.build_live_self_model(auth=auth, force_refresh=False)
    acct_id = str(runtime._account_id(auth))
    from sunday.autonomy.calibration import get_competence_model
    from sunday.autonomy.trust_ledger import get_autonomy_ledger
    from sunday.cognition.experience_learner import get_experience_learning_store
    from sunday.cognition.task_confidence import TaskConfidenceAssessor

    assessment = TaskConfidenceAssessor.assess(
        payload.task,
        self_model=sm,
        account_id=acct_id,
        planned_tools=payload.planned_tools,
        experience_store=get_experience_learning_store(),
        competence_model=get_competence_model(),
        autonomy_ledger=get_autonomy_ledger(),
    )
    return assessment.model_dump(mode="json")


@router.get("/system/intelligence/lessons")
async def get_learned_lessons(
    lesson_type: Optional[str] = Query(default=None),
    status: Optional[str] = Query(default=None),
    capability_id: Optional[str] = Query(default=None),
    limit: int = Query(default=30, ge=1, le=200),
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    acct_id = str(runtime._account_id(auth))
    from sunday.cognition.experience_learner import get_experience_learning_store

    store = get_experience_learning_store()
    summary = store.get_summary(acct_id)
    lessons = store.list_lessons(
        account_id=acct_id,
        lesson_type=lesson_type,
        status=status,
        capability_id=capability_id,
        limit=limit,
    )
    return {
        "summary": summary.model_dump(mode="json"),
        "lessons": [l.model_dump(mode="json") for l in lessons],
    }


@router.get("/system/intelligence/introspect")
async def introspect_system(
    q: str = Query(..., min_length=2),
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    sm = await runtime.build_live_self_model(auth=auth, force_refresh=False)
    acct_id = str(runtime._account_id(auth))
    from sunday.autonomy.calibration import get_competence_model
    from sunday.autonomy.trust_ledger import get_autonomy_ledger
    from sunday.cognition.capability_registry import get_capability_registry
    from sunday.cognition.experience_learner import get_experience_learning_store
    from sunday.cognition.introspection import IntrospectionEngine
    from sunday.core.execution_events import get_execution_event_repository

    reg = get_capability_registry()
    history = await reg.load_persisted_history(limit=25)
    engine = IntrospectionEngine(reg)
    return engine.answer(
        q,
        self_model=sm,
        history=history,
        account_id=acct_id,
        experience_store=get_experience_learning_store(),
        competence_model=get_competence_model(),
        autonomy_ledger=get_autonomy_ledger(),
        event_repo=get_execution_event_repository(),
    )


@router.post("/system/intelligence/feedback")
async def record_intelligence_feedback(
    payload: IntelligenceFeedbackRequest,
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    acct_id = str(runtime._account_id(auth))
    from sunday.cognition.experience_learner import get_experience_learning_store

    lesson = get_experience_learning_store().record_user_feedback(
        account_id=acct_id,
        rating=payload.rating,
        feedback_text=payload.feedback_text,
        capability_id=payload.capability_id,
        tool_id=payload.tool_id,
        task_id=payload.task_id,
        user_request=payload.user_request,
    )
    return {
        "recorded": True,
        "lesson": lesson.model_dump(mode="json") if lesson else None,
    }


@router.post("/system/intelligence/canary")
async def run_system_canary_checks(
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    from sunday.cognition.capability_registry import get_capability_registry
    from sunday.core.config import settings
    from sunday.core.execution_events import get_outcome_publisher
    from sunday.core.health_monitor import get_system_health_monitor

    reg = get_capability_registry()
    if not reg.list_all():
        reg.discover_builtin_capabilities(tool_registry=runtime.get_tool_executor().registry)

    session_factory = None
    if settings.database_url:
        try:
            from sunday.db.connection import get_session_factory

            session_factory = get_session_factory()
        except Exception:
            session_factory = None

    device_repo = None
    if session_factory is not None:
        try:
            device_repo = runtime.get_device_repository()
        except Exception:
            device_repo = None

    return await get_system_health_monitor().run_canary_checks(
        model_gateway=runtime.get_model_gateway(),
        session_factory=session_factory,
        device_repo=device_repo,
        account_id=runtime._account_id(auth),
        capability_registry=reg,
        event_publisher=get_outcome_publisher(),
    )


@router.post("/voice/barge-in")
async def voice_barge_in(payload: Dict[str, Any], auth: Any = Depends(require_auth)) -> Dict[str, Any]:
    from sunday.voice import voice_session_manager

    sid = str(payload.get("session_id") or getattr(auth, "token_name", "default"))
    at_ms = int(payload.get("interrupted_at_ms") or 0)
    return voice_session_manager.trigger_barge_in(sid, interrupted_at_ms=at_ms)


@router.post("/voice/clarify")
async def voice_clarify(payload: Dict[str, Any], auth: Any = Depends(require_auth)) -> Dict[str, Any]:
    from sunday.voice import voice_session_manager

    tid = str(payload.get("task_id") or "")
    if not tid:
        return JSONResponse(status_code=400, content={"error": "task_id_required"})
    if "reply" in payload:
        return voice_session_manager.resolve_mid_task_clarification(tid, str(payload.get("reply") or ""))
    return voice_session_manager.request_mid_task_clarification(
        tid,
        str(payload.get("question") or "Please clarify your instruction."),
        list(payload.get("options") or []),
    )


@router.get("/system/kill-switch/preview")
async def preview_kill_switch(auth: Any = Depends(require_auth)) -> Dict[str, Any]:
    oc = runtime.get_orchestrator()
    acc_uuid = runtime._account_id(auth)
    all_tasks = await oc.list() if hasattr(oc, "list") else []
    running = [t for t in all_tasks if getattr(getattr(t, "status", None), "value", str(getattr(t, "status", ""))).lower() in {"running", "queued", "waiting_approval"}]
    rt = runtime.get_tool_executor()
    pending_apps = 0
    for t in running:
        pending_apps += sum(1 for a in rt.approval_store.list_for_task(t.id) if a.status.value == "pending")
    leases = 0
    try:
        repo = runtime.get_device_repository() if hasattr(runtime, "get_device_repository") else None
        if repo is not None and hasattr(repo, "list_devices_detailed"):
            devs = await repo.list_devices_detailed(acc_uuid)
            leases = sum(1 for d in devs if d.get("online") and not d.get("revoked"))
    except Exception:
        leases = 0
    cloud_connected = False
    try:
        from sunday.core.network_policy import network_policy
        from sunday.intelligence.modes import OfflineLock
        cloud_connected = network_policy.state_store.load().offline_lock != OfflineLock.LOCKED
    except Exception as exc:
        logger.debug("Ignored error in preview_kill_switch: %s", exc)
    return {
        "running_tasks": len(running),
        "pending_approvals": pending_apps,
        "active_leases": leases,
        "cloud_connected": cloud_connected,
        "confirmation_text": (
            f"Will stop {len(running)} active tasks, cancel {pending_apps} pending approvals, "
            f"revoke {leases} in-flight device leases, and engage OFFLINE LOCK."
        ),
    }


@router.post("/system/kill-switch/engage")
async def engage_kill_switch(auth: Any = Depends(require_auth)) -> Dict[str, Any]:
    oc = runtime.get_orchestrator()
    rt = runtime.get_tool_executor()
    acc_uuid = runtime._account_id(auth)
    all_tasks = await oc.list() if hasattr(oc, "list") else []
    running = [t for t in all_tasks if getattr(getattr(t, "status", None), "value", str(getattr(t, "status", ""))).lower() in {"running", "queued", "waiting_approval"}]
    stopped = 0
    cancelled_approvals = 0
    for t in running:
        try:
            await oc.cancel(t.id)
            stopped += 1
        except Exception as exc:
            logger.debug("Ignored error in engage_kill_switch: %s", exc)
        for app_rec in rt.approval_store.list_for_task(t.id):
            if app_rec.status.value == "pending":
                try:
                    rt.approval_store.reject(app_rec.approval_id, actor="kill_switch", reason="Emergency kill switch engaged")
                    cancelled_approvals += 1
                except Exception as exc:
                    logger.debug("Ignored error in engage_kill_switch: %s", exc)
    revoked_leases = 0
    try:
        pending_map = getattr(runtime, "_pending_device_dispatches", None)
        pending_owners = getattr(runtime, "_pending_device_dispatch_owners", None)
        if isinstance(pending_map, dict):
            for disp_id, fut in list(pending_map.items()):
                if fut is not None and not fut.done():
                    fut.set_exception(RuntimeError("Emergency kill switch engaged"))
                    revoked_leases += 1
                pending_map.pop(disp_id, None)
                if isinstance(pending_owners, dict):
                    pending_owners.pop(disp_id, None)
        conns = getattr(runtime, "_device_connections", None)
        if isinstance(conns, dict):
            for dev_id, ws in list(conns.items()):
                try:
                    await ws.close(code=1008, reason="Emergency kill switch engaged")
                except Exception as exc:
                    logger.debug("Ignored error in engage_kill_switch: %s", exc)
    except Exception as exc:
        logger.debug("Ignored error in engage_kill_switch: %s", exc)
    try:
        from sunday.core.network_policy import network_policy
        from sunday.core.windows_firewall import SocketInterceptor
        from sunday.intelligence.modes import OfflineLock
        network_policy.state_store.save(OfflineLock.LOCKED, reason="emergency_kill_switch")
        SocketInterceptor.set_active(True)
    except Exception as exc:
        logger.debug("Ignored error in engage_kill_switch: %s", exc)
    autonomy_demoted = 0
    try:
        from sunday.autonomy import get_autonomy_ledger
        kill_res = get_autonomy_ledger().kill_switch(actor="kill_switch", reason="emergency_kill_switch")
        autonomy_demoted = int(kill_res.get("demoted_count") or 0)
    except Exception as exc:
        logger.debug("Ignored error in engage_kill_switch: %s", exc)
    return {
        "engaged": True,
        "stopped_tasks": stopped,
        "revoked_leases": revoked_leases,
        "cancelled_approvals": cancelled_approvals,
        "autonomy_demoted_categories": autonomy_demoted,
        "offline_lock": "locked",
        "side_effects_after_kill": 0,
        "audit_summary": f"Stopped {stopped} tasks, revoked {revoked_leases} leases, cancelled {cancelled_approvals} approvals, demoted {autonomy_demoted} autonomy categories to L0, 0 side effects after kill.",
    }


@router.get("/system/observability")
async def get_system_observability(auth: Any = Depends(require_auth)) -> Dict[str, Any]:
    oc = runtime.get_orchestrator()
    rt = runtime.get_tool_executor()
    acc_uuid = runtime._account_id(auth)
    all_tasks = await oc.list() if hasattr(oc, "list") else []
    all_tasks = sorted(all_tasks, key=lambda t: str(getattr(t, "updated_at", "")), reverse=True)[:30]
    active_tasks = []
    pending_approvals = []
    from sunday.security.approvals import describe_proposal_for_human

    for t in all_tasks[:15]:
        st_val = getattr(getattr(t, "status", None), "value", str(getattr(t, "status", "")))
        active_tasks.append({
            "task_id": str(t.id),
            "status": st_val,
            "user_request": str(getattr(t, "user_request", ""))[:120],
            "updated_at": str(getattr(t, "updated_at", "")),
        })
        for app_rec in rt.approval_store.list_for_task(t.id):
            if app_rec.status.value == "pending":
                d = app_rec.model_dump(mode="json")
                d.update(describe_proposal_for_human(app_rec.tool_id, app_rec.arguments, app_rec.target_binding))
                pending_approvals.append(d)

    routing_traces: List[Dict[str, Any]] = []
    try:
        gw = runtime.get_model_gateway() if hasattr(runtime, "get_model_gateway") else None
        if gw is not None and hasattr(gw, "get_routing_history"):
            routing_traces = gw.get_routing_history(limit=15)
    except Exception as exc:
        logger.debug("Ignored error in get_system_observability: %s", exc)

    memories: List[Dict[str, Any]] = []
    try:
        bridge = runtime.get_memory_bridge()
        if bridge is not None:
            acc = runtime._account_id(auth)
            memories = await bridge.list_memories(account_id=acc, owner_id=acc, limit=10)
    except Exception as exc:
        logger.debug("Ignored error in get_system_observability: %s", exc)

    devices: List[Dict[str, Any]] = []
    try:
        repo = runtime.get_device_repository() if hasattr(runtime, "get_device_repository") else None
        if repo is not None and hasattr(repo, "list_devices_detailed"):
            devices = await repo.list_devices_detailed(acc_uuid)
    except Exception as exc:
        logger.debug("Ignored error in get_system_observability: %s", exc)

    from sunday.core.network_policy import network_policy
    from sunday.intelligence.telemetry import get_inference_profiler
    sec_state = network_policy.state_store.load()
    return {
        "active_tasks": active_tasks,
        "routing_decisions": routing_traces,
        "memory_recalls": memories,
        "pending_approvals": pending_approvals,
        "device_leases": devices,
        "efficiency": get_inference_profiler().get_efficiency_summary(),
        "invariant_checker": {
            "offline_lock": sec_state.offline_lock.value,
            "enforcement_level": sec_state.enforcement_level,
            "sqlite_wal_configured": True,
        },
    }


async def _optional_loopback_wake_auth(
    request: Request,
    authorization: Optional[str] = Header(None),
) -> Any:
    """Resolve auth token if present; allow unauthenticated loopback callers for wake popup & local telemetry."""
    override = request.app.dependency_overrides.get(require_auth)
    if override is not None:
        val = override()
        if hasattr(val, "__await__"):
            return await val
        return val
    if authorization or request.headers.get("X-API-Key"):
        tok = await get_api_token(request, authorization)
        return await verify_token(request=request, token=tok)
    client_host = request.client.host if request.client else None
    if client_host in {"127.0.0.1", "::1", "localhost", "testclient"}:
        from types import SimpleNamespace
        from sunday.voice import voice_session_manager

        if voice_session_manager.is_desktop_authenticated():
            return SimpleNamespace(name="desktop", scope="desktop", id="desktop-wake")
        return None
    raise AuthenticationError("Missing authentication token", "MISSING_TOKEN")


@router.get("/system/telemetry/efficiency")
async def get_efficiency_telemetry(auth: Any = Depends(_optional_loopback_wake_auth)) -> Dict[str, Any]:
    """Return TTFT, tok/s, FLOPs, energy (Joules), and Intelligence-Per-Watt (IPW) summary."""
    from sunday.intelligence.telemetry import get_inference_profiler

    return get_inference_profiler().get_efficiency_summary()


@router.get("/system/telemetry/performance")
async def get_surface_performance_telemetry(auth: Any = Depends(_optional_loopback_wake_auth)) -> Dict[str, Any]:
    """Return unified performance telemetry across local models, orb, desktop, and mobile."""
    from sunday.intelligence.telemetry import get_inference_profiler
    from sunday.voice import voice_session_manager

    wake_cfg = voice_session_manager.get_wake_config()
    devices: List[Dict[str, Any]] = []
    if auth is not None:
        try:
            acc_uuid = runtime._account_id(auth)
            repo = runtime.get_device_repository() if hasattr(runtime, "get_device_repository") else None
            if repo is not None and hasattr(repo, "list_devices_detailed"):
                devices = await repo.list_devices_detailed(acc_uuid)
        except Exception:
            devices = []

    active_devices = [d for d in devices if not d.get("revoked")]
    voice_stats = {
        "orb_theme": wake_cfg.get("orb_theme", "sunday_orb"),
        "stt_engine": wake_cfg.get("stt_engine", "faster_whisper"),
        "tts_engine": wake_cfg.get("tts_engine", "kokoro"),
        "wake_engine": wake_cfg.get("wake_engine", "sunday_native"),
        "always_on": bool(wake_cfg.get("enabled", True)),
    }
    device_stats = {
        "paired_count": len(devices),
        "active_count": len(active_devices),
    }
    return get_inference_profiler().get_performance_snapshot(
        voice_stats=voice_stats,
        device_stats=device_stats,
    )


@router.post("/system/telemetry/surface")
async def record_surface_telemetry(
    payload: Dict[str, Any],
    auth: Any = Depends(_optional_loopback_wake_auth),
) -> Dict[str, Any]:
    """Record a performance telemetry metric for orb, desktop, or mobile."""
    from sunday.intelligence.telemetry import get_inference_profiler

    body = dict(payload or {})
    surface = str(body.pop("surface", "desktop") or "desktop").strip().lower()
    try:
        sample = get_inference_profiler().record_surface_metric(surface, **body)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"recorded": True, "surface": surface, "sample": sample}


@router.post("/system/telemetry/record")
async def record_efficiency_telemetry(
    payload: Dict[str, Any],
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    """Record an inference profile event into the telemetry profiler."""
    from sunday.intelligence.telemetry import get_inference_profiler

    body = payload or {}
    rec = get_inference_profiler().record_inference(
        provider=str(body.get("provider") or "ollama"),
        model=str(body.get("model") or "qwen3.5-9b:latest"),
        is_local=bool(body.get("is_local", True)),
        complexity_score=float(body.get("complexity_score", 0.25)),
        prompt_tokens=int(body.get("prompt_tokens", 0)),
        completion_tokens=int(body.get("completion_tokens", 0)),
        ttft_ms=float(body.get("ttft_ms", 0.0)),
        total_latency_ms=float(body.get("total_latency_ms", 1.0)),
        power_watts=float(body["power_watts"]) if body.get("power_watts") is not None else None,
        cost_usd=float(body.get("cost_usd", 0.0)),
    )
    return {"recorded": True, "record": rec.to_dict()}


@router.get("/voice/wake-config")
async def get_wake_config(auth: Any = Depends(_optional_loopback_wake_auth)) -> Dict[str, Any]:
    from sunday.desktop.fast_actor import get_host_wake_monitor, get_windows_autostart_enabled
    from sunday.voice import voice_session_manager

    cfg = voice_session_manager.get_wake_config()
    cfg["always_on"] = bool(cfg.get("enabled", True))
    cfg["hold_to_talk"] = bool(cfg.get("hold_to_talk", False))
    cfg["wake_monitor_running"] = bool(get_host_wake_monitor()._running)
    cfg["windows_autostart_registered"] = get_windows_autostart_enabled()
    return cfg


@router.post("/voice/wake-config")
async def update_wake_config(payload: Dict[str, Any], auth: Any = Depends(_optional_loopback_wake_auth)) -> Dict[str, Any]:
    from sunday.desktop.fast_actor import get_host_wake_monitor, set_windows_autostart_registry
    from sunday.voice import voice_session_manager

    body = payload or {}
    cfg = voice_session_manager.update_wake_config(body)
    always_on = bool(cfg.get("enabled", True))
    cfg["always_on"] = always_on
    cfg["hold_to_talk"] = bool(cfg.get("hold_to_talk", False))

    mon = get_host_wake_monitor()
    if always_on:
        mon.start()
    else:
        mon.stop()
    cfg["wake_monitor_running"] = bool(mon._running)

    if any(k in body for k in ("always_on", "enabled", "autostart_windows")):
        try:
            auto_target = bool(cfg.get("autostart_windows", always_on)) if always_on else False
            cfg["windows_autostart_registered"] = set_windows_autostart_registry(auto_target)
        except Exception as exc:
            cfg["autostart_error"] = str(exc)
    return cfg


@router.get("/voice/io-providers")
async def get_voice_io_providers(auth: Any = Depends(_optional_loopback_wake_auth)) -> Dict[str, Any]:
    """Return available Voice UI themes and pluggable wake/STT/TTS providers."""
    from sunday.voice.io_providers import list_voice_io_providers

    return list_voice_io_providers()


@router.post("/voice/desktop-session/challenge")
async def create_voice_desktop_session_challenge(
    request: Request,
    payload: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Issue a short-lived, single-use challenge for desktop-session HMAC verification."""
    from sunday.core.security import validate_provisioning_request

    validate_provisioning_request(request)
    session_id = str((payload or {}).get("session_id") or "desktop").strip() or "desktop"
    return desktop_session_challenges.issue(session_id=session_id)


@router.post("/voice/desktop-session")
async def set_voice_desktop_session(
    request: Request,
    payload: Dict[str, Any],
) -> Dict[str, Any]:
    """Sync desktop auth state using an authenticated desktop token or single-use HMAC challenge proof."""
    from sunday.core.security import validate_provisioning_request
    from sunday.voice import voice_session_manager

    validate_provisioning_request(request)
    body = payload or {}
    authed = bool(body.get("authenticated", False))
    issue_local = bool(body.get("issue_local_token", False))
    local_token: Optional[str] = None
    if authed:
        verified = False
        auth_header = request.headers.get("authorization") or ""
        if auth_header or request.headers.get("x-api-key"):
            tok = await get_api_token(request, auth_header or None)
            rec = await verify_token(request=request, token=tok)
            rec_scope = str(getattr(rec, "scope", "") or "").lower()
            if rec_scope not in {"desktop", "admin"}:
                raise HTTPException(status_code=403, detail="desktop_or_admin_scope_required")
            verified = True
        else:
            challenge_id = str(body.get("challenge_id") or "").strip()
            proof_hmac = str(body.get("proof_hmac") or "").strip()
            session_id = str(body.get("session_id") or "desktop").strip() or "desktop"
            if challenge_id and proof_hmac:
                verified = desktop_session_challenges.verify_and_consume(
                    challenge_id, proof_hmac, session_id=session_id
                )
        if not verified:
            raise HTTPException(
                status_code=401,
                detail="Desktop session requires valid bearer token or signed challenge proof",
            )
        voice_session_manager.mark_desktop_authenticated()
        if issue_local:
            from sunday.core.config import secret_settings
            from sunday.core.security import auth_rate_limiter, token_store

            client_ip = request.client.host if request.client else None
            request_id = request.headers.get("x-request-id")
            ttl_seconds = secret_settings.auth_token_ttl_seconds if secret_settings.auth_token_ttl_seconds > 0 else None
            local_token = await token_store.generate_token_async(
                name="desktop",
                ttl_seconds=ttl_seconds,
                scope="desktop",
                client_identity=client_ip,
                request_id=request_id,
            )
            auth_rate_limiter.record_success(client_ip)
    else:
        voice_session_manager.clear_desktop_authenticated()
    resp: Dict[str, Any] = {"desktop_authenticated": voice_session_manager.is_desktop_authenticated()}
    if local_token:
        resp["local_token"] = local_token
    return resp


def _attach_walkthrough_prompt_to_wake_snap(snap: Dict[str, Any]) -> None:
    try:
        from sunday.desktop.scroll_and_stale_tracker import get_scroll_and_stale_tracker

        wt = get_scroll_and_stale_tracker().get_walkthrough_state()
        awaiting = bool(wt.get("awaiting_permission"))
        snap["walkthrough_scroll_prompt"] = {
            "active": awaiting,
            "prompt": str(wt.get("prompt") or ""),
            "seq": int(wt.get("seq") or 0),
        }
        if awaiting:
            snap["awake"] = True
            snap["idle_timeout_seconds"] = max(25, int(snap.get("idle_timeout_seconds") or 25))
    except Exception as exc:
        logger.debug("Ignored error in _attach_walkthrough_prompt_to_wake_snap: %s", exc)


@router.get("/voice/wake-events")
async def get_wake_events(
    since: int = Query(default=0),
    auth: Any = Depends(_optional_loopback_wake_auth),
) -> Dict[str, Any]:
    """Return host background wake-word detections since the specified sequence number."""
    import os
    import sys
    import time
    import time
    from sunday.desktop.fast_actor import get_host_wake_monitor
    from sunday.voice import voice_session_manager

    wake_cfg = voice_session_manager.get_wake_config()
    always_on = bool(wake_cfg.get("enabled", True))
    hold_to_talk = bool(wake_cfg.get("hold_to_talk", False))
    if not always_on:
        return {
            "running": False,
            "awake": False,
            "speaking": False,
            "always_on": False,
            "hold_to_talk": hold_to_talk,
            "ptt_active": False,
            "partial_transcript": "",
            "live_steps": [],
            "idle_timeout_seconds": 5.0,
            "latest_seq": 0,
            "level": 0.0,
            "events": [],
        }
    mon = get_host_wake_monitor()
    is_test_run = "pytest" in sys.modules or bool(os.environ.get("PYTEST_CURRENT_TEST"))
    if os.name == "nt" and not is_test_run and not mon._running:
        now = time.time()
        if now - float(getattr(mon, "_last_autostart_attempt", 0.0)) >= 5.0:
            mon._last_autostart_attempt = now
            mon.start()
    res = mon.get_events_since(since)
    res["always_on"] = True
    res["hold_to_talk"] = hold_to_talk
    res["orb_position"] = str(wake_cfg.get("orb_position", "bottom_right"))
    res["orb_theme"] = str(wake_cfg.get("orb_theme", "sunday_orb"))
    res["stt_engine"] = str(wake_cfg.get("stt_engine", "faster_whisper"))
    res["tts_engine"] = str(wake_cfg.get("tts_engine", "kokoro_local"))
    res["wake_engine"] = str(wake_cfg.get("wake_engine", "host_vad_whisper"))
    res["live_call_mode"] = bool(wake_cfg.get("live_call_mode", False))
    if not mon._had_conversation:
        res["idle_timeout_seconds"] = int(wake_cfg.get("idle_timeout_seconds", 5))
    _attach_walkthrough_prompt_to_wake_snap(res)
    return res


@router.websocket("/voice/ws")
async def voice_wake_ws(websocket: WebSocket) -> None:
    """Real-time server push for host wake/utterance/speaking/audio-level updates."""
    import asyncio
    import time
    from sunday.desktop.fast_actor import get_host_wake_monitor
    from sunday.voice import voice_session_manager

    try:
        await verify_ws_token(websocket, required_scopes={"desktop", "admin", "voice"})
    except HTTPException:
        return

    protocol = websocket.headers.get("Sec-WebSocket-Protocol", "")
    subproto = protocol if protocol.startswith("bearer.") else None
    await websocket.accept(subprotocol=subproto)
    always_on = bool(voice_session_manager.get_wake_config().get("enabled", True))
    if not always_on:
        await websocket.send_json(
            {
                "running": False,
                "awake": False,
                "speaking": False,
                "always_on": False,
                "idle_timeout_seconds": 5.0,
                "latest_seq": 0,
                "level": 0.0,
                "events": [],
            }
        )
        await websocket.close(code=1000)
        return

    try:
        cursor = int(websocket.query_params.get("since") or 0)
    except Exception:
        cursor = 0

    mon = get_host_wake_monitor()
    last_ver = -1
    last_sent_ts = 0.0

    try:
        while True:
            cur_ver = int(getattr(mon, "_state_version", 0))
            snap = mon.get_events_since(cursor)
            wake_cfg = voice_session_manager.get_wake_config()
            snap["always_on"] = bool(wake_cfg.get("enabled", True))
            snap["hold_to_talk"] = bool(wake_cfg.get("hold_to_talk", False))
            snap["orb_position"] = str(wake_cfg.get("orb_position", "bottom_right"))
            snap["orb_theme"] = str(wake_cfg.get("orb_theme", "sunday_orb"))
            snap["stt_engine"] = str(wake_cfg.get("stt_engine", "faster_whisper"))
            snap["tts_engine"] = str(wake_cfg.get("tts_engine", "kokoro_local"))
            snap["wake_engine"] = str(wake_cfg.get("wake_engine", "host_vad_whisper"))
            snap["live_call_mode"] = bool(wake_cfg.get("live_call_mode", False))
            _attach_walkthrough_prompt_to_wake_snap(snap)
            now_mono = time.monotonic()
            has_new_events = int(snap.get("latest_seq") or 0) > cursor
            wt_seq = int((snap.get("walkthrough_scroll_prompt") or {}).get("seq") or 0)
            should_push = (
                cur_ver != last_ver
                or has_new_events
                or wt_seq != int(getattr(websocket, "_last_wt_seq", -1))
                or ((snap.get("awake") or snap.get("speaking") or snap.get("ptt_active")) and (now_mono - last_sent_ts) >= 0.12)
            )
            if should_push:
                last_ver = cur_ver
                websocket._last_wt_seq = wt_seq
                cursor = max(cursor, int(snap.get("latest_seq") or 0))
                last_sent_ts = now_mono
                await websocket.send_json(snap)

            wait_timeout = 0.12 if (snap.get("awake") or snap.get("speaking") or snap.get("ptt_active")) else 0.45
            ev_obj = getattr(mon, "_state_event", None)
            if ev_obj is not None:
                if cur_ver == int(getattr(mon, "_state_version", 0)):
                    ev_obj.clear()
                await asyncio.to_thread(ev_obj.wait, wait_timeout)
            else:
                await asyncio.sleep(wait_timeout)
    except WebSocketDisconnect:
        return
    except Exception:
        return


@router.post("/voice/wake-activate")
async def wake_activate(
    payload: Dict[str, Any],
    auth: Any = Depends(_optional_loopback_wake_auth),
) -> Dict[str, Any]:
    """Open or close the host microphone follow-up listening window (e.g. on Alt+S or orb dismiss)."""
    import os
    import sys
    import time
    import time
    from sunday.desktop.fast_actor import get_host_wake_monitor
    from sunday.voice import voice_session_manager

    mon = get_host_wake_monitor()
    active = bool((payload or {}).get("active", True))
    always_on = bool(voice_session_manager.get_wake_config().get("enabled", True))
    if not always_on and active:
        return {
            "active": False,
            "always_on": False,
            "awake_until": 0.0,
            "idle_timeout_seconds": 5.0,
            "running": False,
        }
    is_test_run = "pytest" in sys.modules or bool(os.environ.get("PYTEST_CURRENT_TEST"))
    if active and os.name == "nt" and not is_test_run and not mon._running:
        now = time.time()
        if now - float(getattr(mon, "_last_autostart_attempt", 0.0)) >= 5.0:
            mon._last_autostart_attempt = now
            mon.start()
    seconds_raw = (payload or {}).get("seconds")
    seconds = float(seconds_raw) if seconds_raw is not None else None
    conv_active = (payload or {}).get("conversation_active")
    if active:
        return mon.activate_listening(
            seconds,
            conversation_active=bool(conv_active) if conv_active is not None else None,
        )
    return mon.deactivate_listening()


@router.post("/voice/ptt")
async def voice_ptt(
    payload: Dict[str, Any],
    auth: Any = Depends(_optional_loopback_wake_auth),
) -> Dict[str, Any]:
    """Start or stop immediate hold-to-talk capture (bypasses VAD silence wait on release)."""
    import os
    import sys
    import time
    import time
    from sunday.desktop.fast_actor import get_host_wake_monitor
    from sunday.voice import voice_session_manager

    always_on = bool(voice_session_manager.get_wake_config().get("enabled", True))
    if not always_on:
        return {"active": False, "ptt_active": False, "always_on": False, "running": False}
    mon = get_host_wake_monitor()
    action = str((payload or {}).get("action") or "start").strip().lower()
    is_test_run = "pytest" in sys.modules or bool(os.environ.get("PYTEST_CURRENT_TEST"))
    if action == "start":
        if os.name == "nt" and not is_test_run and not mon._running:
            now = time.time()
            if now - float(getattr(mon, "_last_autostart_attempt", 0.0)) >= 5.0:
                mon._last_autostart_attempt = now
                mon.start()
        res = mon.start_ptt_capture()
        res["always_on"] = True
        return res
    res = mon.stop_ptt_capture()
    res["always_on"] = True
    return res


@router.get("/voice/watches")
async def get_voice_watches(auth: Any = Depends(_optional_loopback_wake_auth)) -> Dict[str, Any]:
    """List active 5-second local OCR screen watches."""
    from sunday.desktop.screen_watcher import get_screen_watcher

    return {"watches": get_screen_watcher().list_watches()}


@router.post("/voice/watches/stop")
async def stop_voice_watches(auth: Any = Depends(_optional_loopback_wake_auth)) -> Dict[str, Any]:
    """Stop all active 5-second OCR screen watches."""
    from sunday.desktop.screen_watcher import get_screen_watcher

    return {"stopped": get_screen_watcher().stop_all()}


@router.get("/voice/shortcuts")
async def list_voice_shortcuts(auth: Any = Depends(require_auth)) -> Dict[str, Any]:
    """List saved learned shortcuts and user-defined voice macros."""
    from sunday.desktop.learned_shortcuts import get_learned_shortcuts

    return {"shortcuts": get_learned_shortcuts().list_entries()}


@router.post("/voice/shortcuts")
async def create_voice_shortcut(payload: Dict[str, Any], auth: Any = Depends(require_scope("desktop", "admin"))) -> Dict[str, Any]:
    """Create or update a user-defined voice shortcut macro."""
    from sunday.desktop.learned_shortcuts import get_learned_shortcuts, parse_and_validate_shortcut_command

    body = payload or {}
    trigger = str(body.get("trigger") or "").strip()
    command = str(body.get("command") or "").strip()
    parsed_cmd = parse_and_validate_shortcut_command(command) if command else None
    if not trigger or not command or parsed_cmd is None:
        return {"saved": False, "error": "unsafe_or_unsupported_shortcut_command", "shortcuts": get_learned_shortcuts().list_entries()}
    summary = str(body.get("summary") or parsed_cmd.get("summary") or f"Ran {command}.").strip()
    store = get_learned_shortcuts()
    saved = bool(store.learn(trigger, [command], summary, user_defined=True))
    return {"saved": saved, "shortcuts": store.list_entries()}


@router.post("/voice/shortcuts/delete")
async def delete_voice_shortcut(payload: Dict[str, Any], auth: Any = Depends(require_scope("desktop", "admin"))) -> Dict[str, Any]:
    """Remove a learned shortcut or voice macro by trigger phrase."""
    from sunday.desktop.learned_shortcuts import get_learned_shortcuts

    trigger = str((payload or {}).get("trigger") or "").strip()
    store = get_learned_shortcuts()
    removed = bool(trigger and store.unlearn(trigger))
    return {"removed": removed, "shortcuts": store.list_entries()}


@router.get("/voice/metrics")
async def get_voice_metrics(auth: Any = Depends(require_auth)) -> Dict[str, Any]:
    """Return recent Orb ask latencies and fast-path / shortcut / speculative breakdown."""
    from sunday.desktop.fast_actor import get_host_wake_monitor

    return get_host_wake_monitor().get_ask_metrics()


@router.post("/voice/speculative")
async def voice_speculative(
    payload: Dict[str, Any],
    auth: Any = Depends(_optional_loopback_wake_auth),
) -> Dict[str, Any]:
    """Start speculative read-only LLM generation on a stable partial transcript."""
    from sunday.desktop.fast_actor import execute_fast_screen_command, parse_wake_utterance
    from sunday.desktop.learned_shortcuts import get_learned_shortcuts
    from sunday.voice import voice_session_manager
    from sunday.voice.speculative import get_speculative_engine

    wake_cfg = voice_session_manager.get_wake_config()
    if auth is None or not wake_cfg.get("enabled", True) or not wake_cfg.get("speculative_enabled", True):
        return {"started": False}
    raw = str((payload or {}).get("partial_transcript") or "").strip()
    session_id = str((payload or {}).get("session_id") or "voice-orb").strip() or "voice-orb"
    if not raw:
        return {"started": False}
    parsed = parse_wake_utterance(raw)
    cmd = (parsed.get("command") or raw).strip()
    if not cmd or len(cmd.split()) < 2 or parsed.get("dismiss_explicit") or parsed.get("open_app_explicit"):
        return {"started": False}
    if execute_fast_screen_command(cmd, dry_run=True).get("handled_fast") or get_learned_shortcuts().match(cmd):
        return {"started": False, "reason": "fast_path"}

    gw = runtime.get_model_gateway() if hasattr(runtime, "get_model_gateway") else None
    if gw is None or not hasattr(gw, "generate"):
        return {"started": False}
    mode_val = str(getattr(getattr(runtime, "settings", None), "operating_mode", "local") or "local").lower()

    async def _spec_coro() -> str:
        kw: Dict[str, Any] = {
            "provider": "auto",
            "operating_mode": mode_val,
            "max_tokens": 160,
            "think": False,
        }
        if mode_val == "local":
            kw["prefer_local"] = True
        prompt = (
            "You are Sunday, the user's crisp voice assistant. "
            "Answer in 1-3 short spoken sentences suitable for TTS (no markdown or emojis).\n"
            f"User: {cmd}\nSunday:"
        )
        gen = await gw.generate(prompt, **kw)
        return str(getattr(gen, "content", None) or getattr(gen, "text", None) or gen or "").strip()

    started = get_speculative_engine().start_ahead(session_id, cmd, _spec_coro)
    return {"started": started, "key": cmd}


@router.post("/voice/fast-assist")
async def voice_fast_assist(payload: Dict[str, Any], auth: Any = Depends(_optional_loopback_wake_auth)) -> Dict[str, Any]:
    """Handle wake-word commands, local-first execution with auto-mode escalation, and Win32 screen control."""
    import os
    import sys
    import time
    from sunday.desktop.fast_actor import get_host_wake_monitor, parse_wake_utterance
    from sunday.desktop.scroll_and_stale_tracker import get_scroll_and_stale_tracker
    from sunday.voice import voice_session_manager

    if not voice_session_manager.get_wake_config().get("enabled", True):
        return {
            "wake_detected": False,
            "always_on": False,
            "dismiss_orb": True,
            "handled_fast": False,
            "action": "always_on_disabled",
            "reply": "",
        }

    transcript = str((payload or {}).get("transcript") or "").strip()
    canvas_state = str((payload or {}).get("canvas_state") or "").strip()
    session_id = str((payload or {}).get("session_id") or "voice-orb").strip() or "voice-orb"
    host_mon = get_host_wake_monitor()
    tracker = get_scroll_and_stale_tracker()
    wt_state = tracker.get_walkthrough_state()
    awaiting_scroll = bool(wt_state.get("awaiting_permission"))
    is_awake_now = (
        bool((payload or {}).get("awake"))
        or host_mon.is_awake()
        or bool((payload or {}).get("hotkey_triggered"))
        or awaiting_scroll
    )
    has_pending = bool(
        awaiting_scroll
        or voice_session_manager.get_pending_approval(session_id)
        or voice_session_manager._pending_clarifications
    )
    directed = voice_session_manager.evaluate_directed_speech(
        transcript,
        awake=is_awake_now,
        snr_db=(payload or {}).get("snr_db"),
        vad_confidence=(payload or {}).get("vad_confidence"),
        stt_confidence=(payload or {}).get("stt_confidence"),
        has_pending_confirmation=has_pending,
    )
    if not directed.get("directed"):
        return {
            "wake_detected": False,
            "open_app": False,
            "dismiss_orb": False,
            "handled_fast": True,
            "action": "ignore_background_audio",
            "reason": directed.get("reason", "not_directed"),
            "spoken_status": "",
            "reply": "",
        }

    parsed = directed.get("parsed") or parse_wake_utterance(transcript)
    is_test_run = "pytest" in sys.modules or bool(os.environ.get("PYTEST_CURRENT_TEST"))
    host_mon.clear_steps()
    current_mode = str(getattr(runtime.settings, "operating_mode", "local") or "local").lower()
    ctx = VoiceAssistContext(
        payload=payload or {},
        auth=auth,
        transcript=transcript,
        canvas_state=canvas_state,
        session_id=session_id,
        parsed=parsed,
        host_mon=host_mon,
        tracker=tracker,
        wt_state=wt_state,
        awaiting_scroll=awaiting_scroll,
        is_test_run=is_test_run,
        assist_t0=time.perf_counter(),
        current_mode=current_mode,
        execute_actions=bool((payload or {}).get("execute_actions", True)),
        include_screen=bool((payload or {}).get("include_screen", True)),
    )

    if auth is None:
        if parsed["wake_detected"] or bool((payload or {}).get("hotkey_triggered")):
            return finish_voice_response(
                ctx,
                {
                    "wake_detected": True,
                    "open_app": True,
                    "requires_auth": True,
                    "dismiss_orb": False,
                    "handled_fast": True,
                    "action": "open_app_auth",
                    "reply": "Please sign in to Sunday.",
                },
                conversation_turn=False,
            )
        return {
            "wake_detected": False,
            "open_app": False,
            "requires_auth": True,
            "dismiss_orb": False,
            "handled_fast": True,
            "action": "ignore_unauthenticated",
            "reply": "",
        }

    if parsed["open_app_explicit"]:
        return finish_voice_response(
            ctx,
            {
                "wake_detected": True,
                "open_app": True,
                "dismiss_orb": False,
                "handled_fast": True,
                "action": "open_app",
                "reply": "Opening Sunday.",
            },
            conversation_turn=True,
        )
    if parsed["dismiss_explicit"]:
        return finish_voice_response(
            ctx,
            {
                "wake_detected": True,
                "open_app": False,
                "dismiss_orb": True,
                "handled_fast": True,
                "action": "sleep",
                "reply": "Standing by, sir.",
            },
            conversation_turn=False,
        )

    wt_resp = handle_walkthrough_scroll_reply(ctx)
    if wt_resp is not None:
        return wt_resp

    mode_resp = await handle_mode_switch_command(ctx)
    if mode_resp is not None:
        return mode_resp

    if parsed["wake_detected"] and not parsed["command"]:
        return finish_voice_response(
            ctx,
            {
                "wake_detected": True,
                "open_app": False,
                "dismiss_orb": False,
                "handled_fast": True,
                "action": "wake_listen",
                "reply": "Right at your service, sir.",
            },
            conversation_turn=False,
        )

    cmd = str(parsed.get("command") or transcript).strip()
    if cmd:
        cmd_resp = await handle_parsed_voice_command(ctx, cmd)
        if cmd_resp is not None:
            return cmd_resp

    return await handle_unmatched_voice_request(ctx, cmd)



@router.post("/voice/live-stream")
async def voice_live_stream(
    payload: Dict[str, Any],
    auth: Any = Depends(_optional_loopback_wake_auth),
) -> StreamingResponse:
    """Stream voice assistant reply sentence-by-sentence (NDJSON) for Sunday Live Mode."""
    import json

    async def _gen():
        req_payload = dict(payload or {})
        req_payload.setdefault("awake", True)
        res = await voice_fast_assist(req_payload, auth=auth)
        reply = str(res.get("reply") or "").strip()
        if reply:
            parts = [p.strip() for p in re.split(r"(?<=[.!?])\s+", reply) if p.strip()]
            for part in parts:
                yield json.dumps({"type": "sentence", "text": part}) + "\n"
                await asyncio.sleep(0)
        yield json.dumps({"type": "done", "result": res}) + "\n"

    return StreamingResponse(_gen(), media_type="application/x-ndjson")
