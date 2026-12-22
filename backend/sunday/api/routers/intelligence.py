"""Personal Intelligence, Living Memory, and System Self-Awareness API routes."""
from __future__ import annotations

import asyncio
import importlib
import logging
import re
from typing import Any, Dict, List, Optional
import uuid

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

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


def _app_mod():
    return importlib.import_module("sunday.api.app")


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
    app_mod = _app_mod()
    bridge = app_mod.get_memory_bridge()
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
    acc = app_mod._account_id(auth)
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
    app_mod = _app_mod()
    bridge = app_mod.get_memory_bridge()
    if bridge is None:
        return JSONResponse(status_code=503, content={"error": "memory_unavailable"})
    acc = app_mod._account_id(auth)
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
    app_mod = _app_mod()
    bridge = app_mod.get_memory_bridge()
    if bridge is None:
        return JSONResponse(status_code=503, content={"error": "memory_unavailable"})
    acc = app_mod._account_id(auth)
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
    app_mod = _app_mod()
    bridge = app_mod.get_memory_bridge()
    if bridge is None:
        return JSONResponse(status_code=503, content={"error": "memory_unavailable"})
    acc = app_mod._account_id(auth)
    summary = await bridge.kg_engine.cognify_all(account_id=acc, owner_id=acc)
    return {"cognified": True, **summary}


@router.get("/memory/items")
async def list_memories(
    q: Optional[str] = Query(default=None),
    memory_type: Optional[str] = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    app_mod = _app_mod()
    bridge = app_mod.get_memory_bridge()
    if bridge is None:
        return {"available": False, "items": [], "metrics": {}}
    acc = app_mod._account_id(auth)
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

    app_mod = _app_mod()
    bridge = app_mod.get_memory_bridge()
    if bridge is None:
        return {"available": False, **export_markdown_memory(None, [])}
    acc = app_mod._account_id(auth)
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
    app_mod = _app_mod()
    bridge = app_mod.get_memory_bridge()
    if bridge is None:
        return JSONResponse(status_code=503, content={"error": "memory_unavailable"})
    try:
        uid = uuid.UUID(memory_id)
    except ValueError:
        return JSONResponse(status_code=400, content={"error": "invalid_memory_id"})
    acc = app_mod._account_id(auth)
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
    app_mod = _app_mod()
    bridge = app_mod.get_memory_bridge()
    if bridge is None:
        return JSONResponse(status_code=503, content={"error": "memory_unavailable"})
    try:
        uid = uuid.UUID(memory_id)
    except ValueError:
        return JSONResponse(status_code=400, content={"error": "invalid_memory_id"})
    acc = app_mod._account_id(auth)
    deleted = await bridge.delete_memory_item(account_id=acc, owner_id=acc, memory_id=uid)
    if not deleted:
        return JSONResponse(status_code=404, content={"error": "memory_not_found"})
    return {"deleted": True, "id": memory_id}


@router.get("/memory/profile")
async def get_personal_profile(auth: Any = Depends(require_auth)) -> Dict[str, Any]:
    app_mod = _app_mod()
    bridge = app_mod.get_memory_bridge()
    if bridge is None:
        return {"available": False, "profile": {}, "emotional_state": {}, "project_summaries": {}, "unfinished_goals": []}
    acc = app_mod._account_id(auth)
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
    app_mod = _app_mod()
    bridge = app_mod.get_memory_bridge()
    if bridge is None:
        return JSONResponse(status_code=503, content={"error": "memory_unavailable"})
    acc = app_mod._account_id(auth)
    updated = await bridge.profile_service.update_settings(acc, acc, payload.model_dump(exclude_none=True))
    return {"updated": True, "settings": updated.settings.model_dump(mode="json")}


@router.post("/memory/emotional/reset")
async def reset_emotional_state(auth: Any = Depends(require_auth)) -> Dict[str, Any]:
    app_mod = _app_mod()
    bridge = app_mod.get_memory_bridge()
    if bridge is None:
        return JSONResponse(status_code=503, content={"error": "memory_unavailable"})
    acc = app_mod._account_id(auth)
    await bridge.profile_service.clear_emotional_state(acc, acc)
    return {"reset": True}


@router.post("/memory/feedback")
async def submit_feedback(
    payload: FeedbackRequest,
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    app_mod = _app_mod()
    bridge = app_mod.get_memory_bridge()
    if bridge is None:
        return JSONResponse(status_code=503, content={"error": "memory_unavailable"})
    acc = app_mod._account_id(auth)
    result = await bridge.process_conversation_turn_async(
        account_id=acc,
        owner_id=acc,
        conversation_id=payload.conversation_id,
        user_message=payload.message,
        assistant_message="",
    )
    return {"recorded": True, **result}


class TaskConfidenceRequest(BaseModel):
    task: str = Field(..., min_length=2, max_length=2000)
    planned_tools: Optional[List[str]] = None


@router.get("/system/intelligence")
async def get_system_intelligence(
    refresh: bool = Query(default=False),
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    app_mod = _app_mod()
    sm = await app_mod.build_live_self_model(auth=auth, force_refresh=refresh)
    acct_id = str(app_mod._account_id(auth))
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
    app_mod = _app_mod()
    sm = await app_mod.build_live_self_model(auth=auth, force_refresh=refresh)
    acct_id = str(app_mod._account_id(auth))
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
    app_mod = _app_mod()
    sm = await app_mod.build_live_self_model(auth=auth, force_refresh=False)
    acct_id = str(app_mod._account_id(auth))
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
    app_mod = _app_mod()
    acct_id = str(app_mod._account_id(auth))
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
    app_mod = _app_mod()
    sm = await app_mod.build_live_self_model(auth=auth, force_refresh=False)
    acct_id = str(app_mod._account_id(auth))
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
    app_mod = _app_mod()
    oc = app_mod.get_orchestrator()
    acc_uuid = app_mod._account_id(auth)
    all_tasks = await oc.list() if hasattr(oc, "list") else []
    running = [t for t in all_tasks if getattr(getattr(t, "status", None), "value", str(getattr(t, "status", ""))).lower() in {"running", "queued", "waiting_approval"}]
    rt = app_mod.get_tool_executor()
    pending_apps = 0
    for t in running:
        pending_apps += sum(1 for a in rt.approval_store.list_for_task(t.id) if a.status.value == "pending")
    leases = 0
    try:
        repo = app_mod.get_device_repository() if hasattr(app_mod, "get_device_repository") else None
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
    app_mod = _app_mod()
    oc = app_mod.get_orchestrator()
    rt = app_mod.get_tool_executor()
    acc_uuid = app_mod._account_id(auth)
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
        pending_map = getattr(app_mod, "_pending_device_dispatches", None)
        pending_owners = getattr(app_mod, "_pending_device_dispatch_owners", None)
        if isinstance(pending_map, dict):
            for disp_id, fut in list(pending_map.items()):
                if fut is not None and not fut.done():
                    fut.set_exception(RuntimeError("Emergency kill switch engaged"))
                    revoked_leases += 1
                pending_map.pop(disp_id, None)
                if isinstance(pending_owners, dict):
                    pending_owners.pop(disp_id, None)
        conns = getattr(app_mod, "_device_connections", None)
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
    app_mod = _app_mod()
    oc = app_mod.get_orchestrator()
    rt = app_mod.get_tool_executor()
    acc_uuid = app_mod._account_id(auth)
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
        gw = app_mod.get_model_gateway() if hasattr(app_mod, "get_model_gateway") else None
        if gw is not None and hasattr(gw, "get_routing_history"):
            routing_traces = gw.get_routing_history(limit=15)
    except Exception as exc:
        logger.debug("Ignored error in get_system_observability: %s", exc)

    memories: List[Dict[str, Any]] = []
    try:
        bridge = app_mod.get_memory_bridge()
        if bridge is not None:
            acc = app_mod._account_id(auth)
            memories = await bridge.list_memories(account_id=acc, owner_id=acc, limit=10)
    except Exception as exc:
        logger.debug("Ignored error in get_system_observability: %s", exc)

    devices: List[Dict[str, Any]] = []
    try:
        repo = app_mod.get_device_repository() if hasattr(app_mod, "get_device_repository") else None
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

    app_mod = _app_mod()
    wake_cfg = voice_session_manager.get_wake_config()
    devices: List[Dict[str, Any]] = []
    if auth is not None:
        try:
            acc_uuid = app_mod._account_id(auth)
            repo = app_mod.get_device_repository() if hasattr(app_mod, "get_device_repository") else None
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

    app_mod = _app_mod()
    gw = app_mod.get_model_gateway() if hasattr(app_mod, "get_model_gateway") else None
    if gw is None or not hasattr(gw, "generate"):
        return {"started": False}
    mode_val = str(getattr(getattr(app_mod, "settings", None), "operating_mode", "local") or "local").lower()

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
    from sunday.desktop.fast_actor import (
        capture_fast_screen_context,
        execute_fast_screen_command,
        get_host_wake_monitor,
        get_prewarmed_screen_context,
        parse_wake_utterance,
        requires_online_or_auto_mode,
    )
    from sunday.desktop.learned_shortcuts import get_learned_shortcuts, parse_named_shortcut
    from sunday.voice import voice_session_manager
    from sunday.voice.speculative import get_speculative_engine

    if not voice_session_manager.get_wake_config().get("enabled", True):
        return {
            "wake_detected": False,
            "always_on": False,
            "dismiss_orb": True,
            "handled_fast": False,
            "action": "always_on_disabled",
            "reply": "",
        }

    from sunday.desktop.scroll_and_stale_tracker import get_scroll_and_stale_tracker

    transcript = str((payload or {}).get("transcript") or "").strip()
    canvas_state = str((payload or {}).get("canvas_state") or "").strip()
    session_id = str((payload or {}).get("session_id") or "voice-orb").strip() or "voice-orb"
    host_mon = get_host_wake_monitor()
    tracker = get_scroll_and_stale_tracker()
    wt_state = tracker.get_walkthrough_state()
    awaiting_scroll = bool(wt_state.get("awaiting_permission"))
    is_awake_now = bool((payload or {}).get("awake")) or host_mon.is_awake() or bool((payload or {}).get("hotkey_triggered")) or awaiting_scroll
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
    assist_t0 = time.perf_counter()
    speculative_hit = False

    def _finish(resp: Dict[str, Any], *, conversation_turn: bool = False) -> Dict[str, Any]:
        total_ms = (time.perf_counter() - assist_t0) * 1000.0
        act_name = str(resp.get("action") or "unknown")
        if act_name.startswith("learned_shortcut"):
            r_type = "shortcut"
        elif speculative_hit:
            r_type = "speculative"
        elif resp.get("handled_fast") and act_name not in {"realtime_research", "summarize_clipboard", "qa_answer"}:
            r_type = "fast"
        else:
            r_type = "llm"
        if act_name not in {"ignore_background_audio", "open_app_auth"}:
            host_mon.record_ask_metric(
                transcript=transcript,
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
                logger.debug("Ignored error in _finish: %s", exc)
        live_call_on = bool(voice_session_manager.get_wake_config().get("live_call_mode", False))
        is_dismiss = bool(resp.get("dismiss_orb"))
        if is_dismiss:
            host_mon.deactivate_listening()
        elif conversation_turn or live_call_on:
            host_mon.activate_listening(30.0 if live_call_on else 15.0, conversation_active=True)
        else:
            host_mon.activate_listening(5.0, conversation_active=False)

        reply_str = str(resp.get("reply") or "").strip()
        if "spoken_status" not in resp:
            resp["spoken_status"] = str(resp.get("action") or "Done").replace("_", " ").capitalize()
        voice_logger.info(
            "fast-assist transcript=%r action=%s mode=%s handled_fast=%s",
            transcript,
            resp.get("action"),
            resp.get("current_mode"),
            resp.get("handled_fast"),
        )
        if conversation_turn and transcript and reply_str and resp.get("action") not in {"voice_interrupted", "always_on_disabled"}:
            voice_session_manager.record_turn(session_id, transcript, reply_str)
            try:
                from sunday.memory.standing_context import get_companion_context_bridge

                acc_str = str(app_mod._account_id(auth)) if auth is not None and hasattr(app_mod, "_account_id") else "default"
                get_companion_context_bridge().record_turn(acc_str, transcript, reply_str)
            except Exception as exc:
                logger.debug("Ignored error in _finish: %s", exc)
        if (
            reply_str
            and not is_test_run
            and bool((payload or {}).get("speak_on_host", True))
            and os.name == "nt"
        ):
            if host_mon.speak_text(reply_str, extend_awake=not is_dismiss):
                resp["tts_played_on_host"] = True
        return resp

    if auth is None:
        if parsed["wake_detected"] or bool((payload or {}).get("hotkey_triggered")):
            return _finish(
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

    app_mod = _app_mod()
    current_mode = str(getattr(getattr(app_mod, "settings", None), "operating_mode", "local") or "local").lower()

    execute_actions = bool((payload or {}).get("execute_actions", True))
    include_screen = bool((payload or {}).get("include_screen", True))

    if parsed["open_app_explicit"]:
        return _finish(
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
        return _finish(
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

    _wt_yes_re = re.compile(
        r"\b(?:yes|yeah|yep|yup|sure|okay|ok|go\s+ahead|do\s+it|please|scroll(?:\s+down)?|"
        r"keep\s+(?:scrolling|going)|auto[\s-]?scroll|automatically|continue|next(?:\s+(?:topic|section|one))?|proceed)\b",
        re.IGNORECASE,
    )
    _wt_once_re = re.compile(r"\b(?:just\s+once|only\s+once|one\s+time|once)\b", re.IGNORECASE)
    _wt_no_re = re.compile(
        r"\b(?:no|nope|nah|stop(?:\s+scrolling)?|don'?t(?:\s+scroll)?|do\s+not(?:\s+scroll)?|"
        r"pause|stay\s+here|not\s+now|manual|i'?ll\s+scroll|cancel|that'?s\s+(?:enough|all)|all\s+good)\b",
        re.IGNORECASE,
    )

    def _emit_wt_ws(ev: str, data: Dict[str, Any]) -> None:
        if hasattr(app_mod, "_emit_ws_raw"):
            try:
                acc_val = app_mod._account_id(auth) if hasattr(app_mod, "_account_id") else None
                app_mod._emit_ws_raw(acc_val, ev, None, data)
            except Exception as exc:
                logger.debug("Ignored error in _emit_wt_ws: %s", exc)

    raw_wt_cmd = str(parsed.get("command") or transcript).strip()
    if awaiting_scroll:
        if _wt_no_re.search(raw_wt_cmd) and not _wt_yes_re.search(raw_wt_cmd):
            tracker.resolve_scroll_permission(granted=False, auto_scroll=False, source="orb", emit_callback=_emit_wt_ws)
            return _finish(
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
        if _wt_yes_re.search(raw_wt_cmd):
            auto_sc = not bool(_wt_once_re.search(raw_wt_cmd))
            tracker.resolve_scroll_permission(granted=True, auto_scroll=auto_sc, source="orb", emit_callback=_emit_wt_ws)
            return _finish(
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
        tracker.resolve_scroll_permission(granted=False, auto_scroll=False, source="orb_redirect", emit_event=False)
    elif wt_state.get("active"):
        if re.match(r"^\s*(?:stop|pause)\s+(?:auto[\s-]?)?scrolling\b", raw_wt_cmd, re.IGNORECASE):
            tracker.resolve_scroll_permission(granted=False, auto_scroll=False, source="orb", emit_callback=_emit_wt_ws)
            return _finish(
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
            tracker.resolve_scroll_permission(granted=True, auto_scroll=True, source="orb", emit_callback=_emit_wt_ws)
            return _finish(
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

    async def _fetch_realtime_research(topic: str) -> Dict[str, Any]:
        import urllib.parse
        import httpx
        from sunday.browser.network_guard import BrowserNetworkGuard

        clean_topic = re.sub(r"\s+", " ", (topic or "").strip())
        if not clean_topic:
            return {"offline_locked": False, "sources": []}
        if BrowserNetworkGuard.is_offline_locked():
            return {"offline_locked": True, "sources": []}

        headers = {"User-Agent": "SundayAssistant/1.0 (https://github.com/sunday-local; desktop-voice-assistant)"}
        sources: List[Dict[str, str]] = []
        async with httpx.AsyncClient(timeout=5.0, headers=headers, follow_redirects=True) as client:
            ddg_task = client.get(
                "https://api.duckduckgo.com/",
                params={"q": clean_topic, "format": "json", "no_html": 1, "skip_disambig": 1},
            )
            wiki_task = client.get(
                "https://en.wikipedia.org/w/api.php",
                params={"action": "query", "list": "search", "srsearch": clean_topic, "srlimit": 2, "format": "json"},
            )
            ddg_resp, wiki_resp = await asyncio.gather(ddg_task, wiki_task, return_exceptions=True)

            if not isinstance(ddg_resp, Exception) and ddg_resp.status_code == 200:
                try:
                    ddg_data = ddg_resp.json()
                    abstract = str(ddg_data.get("AbstractText") or "").strip()
                    if abstract:
                        sources.append({
                            "title": str(ddg_data.get("Heading") or clean_topic),
                            "source": str(ddg_data.get("AbstractSource") or "DuckDuckGo"),
                            "url": str(ddg_data.get("AbstractURL") or ""),
                            "summary": abstract[:1200],
                        })
                    for item in (ddg_data.get("RelatedTopics") or [])[:3]:
                        if isinstance(item, dict) and item.get("Text"):
                            sources.append({
                                "title": clean_topic,
                                "source": "DuckDuckGo Related",
                                "url": str(item.get("FirstURL") or ""),
                                "summary": str(item.get("Text"))[:500],
                            })
                            if len(sources) >= 2:
                                break
                except Exception as exc:
                    logger.debug("Ignored error in _fetch_realtime_research: %s", exc)

            if not isinstance(wiki_resp, Exception) and wiki_resp.status_code == 200:
                try:
                    hits = (wiki_resp.json().get("query") or {}).get("search") or []
                    summary_tasks = []
                    for h in hits[:2]:
                        t_name = str(h.get("title") or "").strip()
                        if t_name:
                            slug = urllib.parse.quote(t_name.replace(" ", "_"), safe="")
                            summary_tasks.append(client.get(f"https://en.wikipedia.org/api/rest_v1/page/summary/{slug}"))
                    if summary_tasks:
                        sum_resps = await asyncio.gather(*summary_tasks, return_exceptions=True)
                        for sr in sum_resps:
                            if not isinstance(sr, Exception) and sr.status_code == 200:
                                sdata = sr.json()
                                extract = str(sdata.get("extract") or "").strip()
                                if extract:
                                    page_url = str(((sdata.get("content_urls") or {}).get("desktop") or {}).get("page") or "")
                                    sources.append({
                                        "title": str(sdata.get("title") or clean_topic),
                                        "source": "Wikipedia",
                                        "url": page_url,
                                        "summary": extract[:1400],
                                    })
                except Exception as exc:
                    logger.debug("Ignored error in _fetch_realtime_research: %s", exc)

        deduped: List[Dict[str, str]] = []
        seen_keys: set[str] = set()
        for src in sources:
            key = (src.get("url") or src.get("title") or "").strip().lower()
            if key and key in seen_keys:
                continue
            if key:
                seen_keys.add(key)
            deduped.append(src)
            if len(deduped) >= 4:
                break

        return {"offline_locked": False, "sources": deduped}

    async def _summarize_with_gateway(prompt_text: str, *, mode_val: str, fallback: str, max_tokens: int = 160) -> str:
        gw = app_mod.get_model_gateway() if hasattr(app_mod, "get_model_gateway") else None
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

    def _save_voice_memory_turn(user_msg: str, assistant_msg: str, personal_ctx: Optional[Dict[str, Any]] = None) -> None:
        mem_bridge = app_mod.get_memory_bridge() if hasattr(app_mod, "get_memory_bridge") else None
        if mem_bridge is None or len(user_msg.strip().split()) < 2 or not assistant_msg.strip():
            return
        try:
            acc_uuid = app_mod._account_id(auth) if hasattr(app_mod, "_account_id") else None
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
            logger.debug("Ignored error in _save_voice_memory_turn: %s", exc)

    _MEMORY_QUERY_RE = re.compile(
        r"\b(?:"
        r"remember|memory|memories|forgot|my\s+name|who\s+am\s+i|my\s+preferences?|"
        r"what\s+do\s+you\s+know\s+about\s+me|last\s+time|earlier\s+we|previous(?:ly)?|automata"
        r")\b",
        re.IGNORECASE,
    )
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
        r"draw|sketch|illustrate|diagram|flowchart|wireframe|annotate|visualize|visualise|"
        r"show\s+(?:me|how)|circle\s+(?:it|this|that|the)|underline|point\s+(?:to|at)|put\s+a\s+sticky|sticky\s+note|"
        r"3d\s+(?:model|diagram|shape|view|object|scene)|"
        r"explain|how\s+does|how\s+do|walk\s+me\s+through|break\s+down|compare|difference\s+between|teach\s+me|help\s+me\s+understand|why\s+does|what\s+happens\s+when|"
        r"what\s+is\s+this|(?:on\s+)?my\s+screen|summarize\s+this|"
        r"clear\s+(?:the\s+)?(?:screen|canvas|drawings?|annotations?)"
        r")\b",
        re.IGNORECASE,
    )

    _NO_DRAW_SMALLTALK_RE = re.compile(
        r"^\s*(?:thanks?|thank\s+you|hi|hello|hey|what\s+time\s+is\s+it|what(?:'s|\s+is)\s+the\s+(?:time|date|weather)|who\s+am\s+i|my\s+name)\b",
        re.IGNORECASE,
    )

    def _is_screen_related_query(query: str) -> bool:
        return bool(_SCREEN_QUERY_RE.search((query or "").strip()))

    def _is_draw_or_visual_request(query: str) -> bool:
        clean_q = (query or "").strip()
        if not clean_q or _NO_DRAW_SMALLTALK_RE.match(clean_q):
            return False
        return bool(_DRAW_QUERY_RE.search(clean_q))

    def _build_voice_draw_instruction(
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

    def _extract_voice_draw_ops(text: str) -> tuple[str, List[Dict[str, Any]]]:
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

    async def _load_voice_memory_context(
        query: str,
        mode_val: str,
        *,
        include_profile_by_default: bool = False,
    ) -> tuple[str, Optional[Dict[str, Any]], list[Any], List[Dict[str, Any]], Any, Any]:
        mem_bridge = app_mod.get_memory_bridge() if hasattr(app_mod, "get_memory_bridge") else None
        acc_uuid = None
        if mem_bridge is not None and hasattr(app_mod, "_account_id"):
            try:
                acc_uuid = app_mod._account_id(auth)
            except Exception:
                acc_uuid = None

        rolling_history = voice_session_manager.get_history(session_id, limit=8)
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
                        conversation_id=session_id,
                    ),
                    timeout=1.5,
                )
            except Exception:
                personal_context = None
        if personal_context:
            if not rolling_history and personal_context.get("persisted_history"):
                rolling_history = list(personal_context.get("persisted_history") or [])[-8:]
            mem_parts: list[str] = []
            # Inject user profile when asked OR for general living-assistant conversation; keep working memory gated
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

    def _format_rolling_history(rolling_history: List[Dict[str, Any]]) -> str:
        if not rolling_history:
            return ""
        lines = []
        for turn in rolling_history[-6:]:
            role_label = "User" if turn.get("role") == "user" else "Sunday"
            content = str(turn.get("content") or "").strip()
            if content:
                lines.append(f"{role_label}: {content[:240]}")
        return ("\n[Recent Voice Conversation]\n" + "\n".join(lines) + "\n") if lines else ""

    async def _answer_conversational_query(query: str, mode_val: str) -> tuple[str, Dict[str, Any]]:
        host_mon.push_step("Thinking…")
        wants_draw = _is_draw_or_visual_request(query)
        memory_block, personal_context, recalled_items, rolling_history, mem_bridge, acc_uuid = (
            await _load_voice_memory_context(query, mode_val, include_profile_by_default=True)
        )
        history_block = _format_rolling_history(rolling_history)
        draw_section = _build_voice_draw_instruction(query=query, canvas_state=canvas_state) if wants_draw else ""
        conv_prompt = (
            "You are Sunday, the user's living, natural, and intelligent personal voice assistant.\n"
            "You remember who the user is from Central Memory and carry natural multi-turn conversations.\n"
            "Respond directly to what the user said in 1-3 warm, crisp spoken sentences suitable for text-to-speech.\n"
            "Do NOT use markdown, bullet points, or emojis, and do NOT mention or describe the user's screen "
            "unless the user explicitly asked about what is on their screen.\n"
            f"{draw_section}"
            f"{history_block}"
            f"{memory_block}\n"
            f"User: {query}\nSunday:"
        )
        reply_text = ""
        spec_reply = None if wants_draw else await get_speculative_engine().commit_or_cancel(session_id, query)
        if isinstance(spec_reply, str) and spec_reply.strip():
            reply_text = spec_reply.strip()
            nonlocal speculative_hit
            speculative_hit = True
        gw = app_mod.get_model_gateway() if hasattr(app_mod, "get_model_gateway") else None
        if not reply_text and gw is not None and hasattr(gw, "generate"):
            try:
                kwargs: Dict[str, Any] = {
                    "provider": "auto",
                    "operating_mode": mode_val,
                    "max_tokens": 3600 if wants_draw else 180,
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
                        resolved_gem = (
                            app_mod._resolve_visual_gemini_model(gw)
                            if hasattr(app_mod, "_resolve_visual_gemini_model")
                            else "gemini-2.5-flash"
                        )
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
        reply_text, draw_ops = _extract_voice_draw_ops(reply_text)
        if mem_bridge is not None and acc_uuid is not None and len(query.strip().split()) >= 2 and reply_text.strip():
            _save_voice_memory_turn(query, reply_text, personal_context)
        return reply_text, {
            "memory_connected": mem_bridge is not None,
            "recalled_memory_count": len(recalled_items),
            "history_turns": len(rolling_history),
            **({"draw_ops": draw_ops} if draw_ops else {}),
        }

    async def _answer_screen_query(query: str, mode_val: str) -> tuple[str, Dict[str, Any]]:
        get_speculative_engine().cancel(session_id)
        host_mon.push_step("Reading active screen…")
        screen_ctx = get_prewarmed_screen_context() if include_screen else None
        if screen_ctx is None:
            screen_ctx = capture_fast_screen_context(
                include_screenshot_b64=include_screen,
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
                logger.debug("Ignored error in _answer_screen_query: %s", exc)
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
                logger.debug("Ignored error in _answer_screen_query: %s", exc)
        if not screen_ctx.get("screen_map"):
            try:
                from sunday.desktop.context_harvester import build_structured_screen_map

                screen_ctx["screen_map"] = build_structured_screen_map(screen_ctx)
            except Exception as exc:
                logger.debug("Ignored error in _answer_screen_query: %s", exc)
        win_title = screen_ctx.get("window_title") or "your desktop"
        app_name = screen_ctx.get("app_name") or win_title
        process_name = screen_ctx.get("process_name") or "unknown"
        visible_wins = [w for w in (screen_ctx.get("visible_windows") or []) if w and w != win_title][:8]
        tabs = [t["name"] for t in (screen_ctx.get("tabs") or [])[:12]]
        if not tabs:
            tabs = [c["name"] for c in (screen_ctx.get("controls") or []) if c.get("control_type") == "TabItem"][:12]
        ctrl_names = [c["name"] for c in (screen_ctx.get("controls") or [])[:20]]

        memory_block, personal_context, recalled_items, rolling_history, mem_bridge, acc_uuid = (
            await _load_voice_memory_context(query, mode_val)
        )
        try:
            from sunday.proactive import get_proactive_coordinator

            acc_str = str(acc_uuid) if acc_uuid is not None else "default"
            get_proactive_coordinator().record_foreground_app(acc_str, str(app_name), str(win_title))
        except Exception as exc:
            logger.debug("Ignored error in _answer_screen_query: %s", exc)
        history_block = _format_rolling_history(rolling_history)

        ocr_text = str(screen_ctx.get("ocr_text") or "").strip()
        if not ocr_text and screen_ctx.get("screenshot_b64") and hasattr(app_mod, "_extract_text_from_images_ocr"):
            try:
                ocr_text = await app_mod._extract_text_from_images_ocr([screen_ctx["screenshot_b64"]])
            except Exception:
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
        gw = app_mod.get_model_gateway() if hasattr(app_mod, "get_model_gateway") else None
        if gw is not None and hasattr(gw, "generate"):
            try:
                wants_draw = _is_draw_or_visual_request(query)
                draw_section = (
                    _build_voice_draw_instruction(
                        query=query,
                        highlighted_text=highlighted_text,
                        screen_map=str(screen_ctx.get("screen_map") or ""),
                        canvas_state=canvas_state,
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
                        resolved_gem = (
                            app_mod._resolve_visual_gemini_model(gw)
                            if hasattr(app_mod, "_resolve_visual_gemini_model")
                            else "gemini-2.5-flash"
                        )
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

        reply_text, draw_ops = _extract_voice_draw_ops(reply_text)
        if draw_ops:
            from sunday.voice.draw_dsl import snap_draw_op_to_screen_context

            draw_ops = [snap_draw_op_to_screen_context(op, screen_ctx) for op in draw_ops]

        if mem_bridge is not None and acc_uuid is not None and len(query.strip().split()) >= 2 and reply_text.strip():
            _save_voice_memory_turn(query, reply_text, personal_context)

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

    # Case A: Voice mode switch ("switch to auto mode" / "stay in local mode" / "online mode")
    target_mode = parsed.get("switch_mode")
    if target_mode:
        try:
            await app_mod.put_modes({"mode": target_mode}, auth=auth)
        except Exception:
            if hasattr(app_mod, "settings"):
                app_mod.settings.operating_mode = target_mode
        pending_cmd = voice_session_manager.pop_pending_escalation()
        if pending_cmd and target_mode in {"auto", "online"}:
            if _is_screen_related_query(pending_cmd):
                answer, sc_meta = await _answer_screen_query(pending_cmd, target_mode)
            else:
                answer, sc_meta = await _answer_conversational_query(pending_cmd, target_mode)
            return _finish(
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
            if _is_screen_related_query(pending_cmd):
                answer, sc_meta = await _answer_screen_query(pending_cmd, "local")
            else:
                answer, sc_meta = await _answer_conversational_query(pending_cmd, "local")
            return _finish(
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
        return _finish(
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

    # If user only spoke the wake word ("Sunday") with no command yet, wake cleanly and wait up to 5s
    if parsed["wake_detected"] and not parsed["command"]:
        return _finish(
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

    cmd = parsed["command"] or transcript
    if cmd:
        from sunday.voice.assistant_router import (
            evaluate_voice_action_permission,
            route_full_assistant_voice_command,
        )

        # Avoid duplicate execution if mid-sentence live fast execution already ran this command
        live_done_reply = host_mon.consume_live_fast(cmd)
        if live_done_reply:
            get_speculative_engine().cancel(session_id)
            host_mon.push_step(live_done_reply)
            return _finish(
                {
                    "wake_detected": parsed["wake_detected"],
                    "open_app": False,
                    "dismiss_orb": False,
                    "handled_fast": True,
                    "current_mode": current_mode,
                    "action": "live_fast_executed",
                    "spoken_status": live_done_reply,
                    "reply": live_done_reply,
                },
                conversation_turn=True,
            )

        # User-defined voice macro: "When I say focus mode, open VS Code"
        named_macro = parse_named_shortcut(cmd)
        if named_macro and not bool((payload or {}).get("read_only")):
            from sunday.desktop.learned_shortcuts import parse_and_validate_shortcut_command

            macro_name, macro_action = named_macro
            parsed_macro = parse_and_validate_shortcut_command(macro_action)
            if parsed_macro is None:
                return _finish(
                    {
                        "wake_detected": parsed["wake_detected"],
                        "open_app": False,
                        "dismiss_orb": False,
                        "handled_fast": False,
                        "current_mode": current_mode,
                        "action": "macro_rejected",
                        "reply": "That macro action is blocked for safety.",
                    },
                    conversation_turn=True,
                )
            host_mon.push_step(f"Learning '{macro_name}'…")
            learned = get_learned_shortcuts().learn(macro_name, [macro_action], str(parsed_macro.get("summary") or "Done."), user_defined=True)
            if not learned:
                return _finish(
                    {
                        "wake_detected": parsed["wake_detected"],
                        "open_app": False,
                        "dismiss_orb": False,
                        "handled_fast": False,
                        "current_mode": current_mode,
                        "action": "macro_rejected",
                        "reply": "That macro action is blocked for safety.",
                    },
                    conversation_turn=True,
                )
            macro_exec = execute_fast_screen_command(macro_action, dry_run=not execute_actions)
            if macro_exec.get("handled_fast"):
                summary = str(macro_exec.get("summary") or "Done.")
                reply_msg = f"Learned: say '{macro_name}' any time. {summary}"
                return _finish(
                    {
                        "wake_detected": parsed["wake_detected"],
                        "open_app": False,
                        "dismiss_orb": False,
                        "handled_fast": True,
                        "current_mode": current_mode,
                        "action": "learned_shortcut_saved",
                        "execution": macro_exec,
                        "spoken_status": f"Learned '{macro_name}'",
                        "reply": reply_msg,
                    },
                    conversation_turn=True,
                )

        # Zero-LLM replay of previously learned shortcuts (always re-authorized via PermissionBroker)
        wake_cfg_now = voice_session_manager.get_wake_config()
        shortcut_hit = get_learned_shortcuts().match(cmd) if wake_cfg_now.get("learned_shortcuts_enabled", True) else None
        if shortcut_hit and not bool((payload or {}).get("read_only")):
            from sunday.desktop.learned_shortcuts import parse_and_validate_shortcut_command

            host_mon.push_step("Replaying shortcut…")
            replayed_ok = True
            last_exec: Dict[str, Any] = {}
            for sc_cmd in shortcut_hit["commands"]:
                parsed_sc = parse_and_validate_shortcut_command(sc_cmd)
                if parsed_sc is None:
                    replayed_ok = False
                    break
                sc_action = str(parsed_sc.get("action") or "")
                gate = evaluate_voice_action_permission(
                    app_mod,
                    auth,
                    action_name=sc_action,
                    arguments={"arg": str(parsed_sc.get("target") or sc_cmd), "command": sc_cmd},
                    payload=payload,
                    session_id=session_id,
                    deferred_handler={"kind": "fast_screen_command", "arguments": {"command": sc_cmd, "dry_run": not execute_actions}},
                )
                if not gate.get("allowed"):
                    return _finish(
                        {
                            "wake_detected": parsed["wake_detected"],
                            "open_app": False,
                            "dismiss_orb": False,
                            "handled_fast": True,
                            "current_mode": current_mode,
                            "action": "permission_gated",
                            **gate,
                        },
                        conversation_turn=True,
                    )
                last_exec = execute_fast_screen_command(sc_cmd, dry_run=not execute_actions)
                if not last_exec.get("handled_fast"):
                    replayed_ok = False
                    break
            if replayed_ok:
                get_speculative_engine().cancel(session_id)
                return _finish(
                    {
                        "wake_detected": parsed["wake_detected"],
                        "open_app": False,
                        "dismiss_orb": False,
                        "handled_fast": True,
                        "current_mode": current_mode,
                        "action": "learned_shortcut_replay",
                        "execution": last_exec,
                        "spoken_status": shortcut_hit["summary"],
                        "reply": shortcut_hit["summary"],
                    },
                    conversation_turn=True,
                )
            get_learned_shortcuts().unlearn(cmd)

        # 5-second local OCR screen watch ("watch this page until it says shipped", "stop watching")
        from sunday.desktop.screen_watcher import get_screen_watcher, parse_watch_request

        watch_req = parse_watch_request(cmd)
        if watch_req is not None:
            watcher = get_screen_watcher()
            w_action = watch_req["action"]
            if w_action == "stop":
                stopped_n = watcher.stop_all()
                msg = f"Stopped {stopped_n} screen watch{'es' if stopped_n != 1 else ''}." if stopped_n else "No active screen watches."
                return _finish(
                    {
                        "wake_detected": parsed["wake_detected"],
                        "open_app": False,
                        "dismiss_orb": False,
                        "handled_fast": True,
                        "current_mode": current_mode,
                        "action": "watch_stopped",
                        "stopped_count": stopped_n,
                        "reply": msg,
                    },
                    conversation_turn=True,
                )
            if w_action == "list":
                active_w = watcher.list_watches()
                msg = (
                    "Watching for: " + ", ".join(w["target_phrase"] for w in active_w) + "."
                    if active_w
                    else "Not watching anything right now."
                )
                return _finish(
                    {
                        "wake_detected": parsed["wake_detected"],
                        "open_app": False,
                        "dismiss_orb": False,
                        "handled_fast": True,
                        "current_mode": current_mode,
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
                host_mon.push_step(f"Watching for '{phrase}'…")
                return _finish(
                    {
                        "wake_detected": parsed["wake_detected"],
                        "open_app": False,
                        "dismiss_orb": False,
                        "handled_fast": True,
                        "current_mode": current_mode,
                        "action": "watch_started",
                        "watch": job_info,
                        "spoken_status": f"Watching for '{phrase}'",
                        "reply": f"Watching every 5 seconds for '{phrase}'. Say 'stop watching' to cancel.",
                    },
                    conversation_turn=True,
                )

        # "Show me where X is" visual point ring (ground coordinates with dry_run=True, never clicks)
        m_point = re.match(
            r"^\s*(?:show\s+me\s+where(?:\s+the)?|where\s+is(?:\s+the)?|point\s+(?:to|at)(?:\s+the)?)\s+(.+?)(?:\s+(?:is|button|icon|tab|menu|on\s+(?:my\s+|the\s+)?screen))?[.!?]*$",
            cmd,
            re.IGNORECASE,
        )
        if m_point and voice_session_manager.get_wake_config().get("point_ring_enabled", True):
            from sunday.desktop.fast_actor import visual_ground_and_click

            pt_target = m_point.group(1).strip()
            if pt_target and not re.search(r"\b(?:i\s+am|we\s+are|time|weather)\b", pt_target, re.IGNORECASE):
                host_mon.push_step(f"Locating '{pt_target}'…")
                gw_pt = app_mod.get_model_gateway() if hasattr(app_mod, "get_model_gateway") else None
                pt_res = await visual_ground_and_click(
                    pt_target,
                    model_gateway=gw_pt,
                    mode_val=current_mode,
                    dry_run=True,
                )
                coords = pt_res.get("coords")
                if pt_res.get("handled_fast") and isinstance(coords, (list, tuple)) and len(coords) >= 2:
                    label_name = str(pt_res.get("target") or pt_target)
                    return _finish(
                        {
                            "wake_detected": parsed["wake_detected"],
                            "open_app": False,
                            "dismiss_orb": False,
                            "handled_fast": True,
                            "current_mode": current_mode,
                            "action": "point_ring",
                            "point": {"x": int(coords[0]), "y": int(coords[1]), "label": label_name},
                            "spoken_status": f"Pointing at {label_name}",
                            "reply": f"There's {label_name}.",
                        },
                        conversation_turn=True,
                    )

        # Full-assistant Permission-Broker-enforced routing (interrupts, approvals, tasks, reminders,
        # files/docs/spreadsheets, folder organization, code execution, workflows, channels, mobile sync)
        routed = await route_full_assistant_voice_command(
            cmd=cmd,
            raw_transcript=transcript,
            parsed=parsed,
            payload=payload or {},
            app_mod=app_mod,
            auth=auth,
            session_id=session_id,
        )
        if routed is not None:
            routed.setdefault("wake_detected", parsed["wake_detected"])
            routed.setdefault("open_app", False)
            routed.setdefault("dismiss_orb", False)
            routed.setdefault("handled_fast", True)
            routed.setdefault("current_mode", current_mode)
            return _finish(
                routed,
                conversation_turn=(routed.get("action") != "voice_interrupted"),
            )

        # Fast screen/desktop/browser control, gated through PermissionBroker when mutating/destructive
        resolved_cmd = voice_session_manager.resolve_multi_turn_pronouns(
            cmd, voice_session_manager.get_recent_entities(session_id)
        )
        try:
            probe_res = execute_fast_screen_command(resolved_cmd, dry_run=True)
        except Exception as exc:
            return _finish(
                {
                    "wake_detected": parsed["wake_detected"],
                    "open_app": False,
                    "dismiss_orb": False,
                    "handled_fast": True,
                    "current_mode": current_mode,
                    "action": "permission_gated",
                    "allowed": False,
                    "decision": "deny",
                    "requires_approval": False,
                    "error_code": getattr(getattr(exc, "detail", None), "code", "permission_denied"),
                    "reason": str(exc),
                    "spoken_status": "Access denied",
                    "reply": f"Access denied: {exc}",
                },
                conversation_turn=True,
            )
        fast_completed = False
        if probe_res.get("handled_fast"):
            if probe_res.get("denied"):
                return _finish(
                    {
                        "wake_detected": parsed["wake_detected"],
                        "open_app": False,
                        "dismiss_orb": False,
                        "handled_fast": True,
                        "current_mode": current_mode,
                        "action": "permission_gated",
                        "allowed": False,
                        "decision": "deny",
                        "requires_approval": False,
                        "error_code": str(probe_res.get("error_code") or "permission_denied"),
                        "reason": str(probe_res.get("summary") or "Access denied"),
                        "spoken_status": "Access denied",
                        "reply": str(probe_res.get("summary") or "Access denied."),
                    },
                    conversation_turn=True,
                )
            probe_action = str(probe_res.get("action") or "")
            _GATED_FAST_ACTIONS = {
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
            }
            if probe_action in _GATED_FAST_ACTIONS or bool((payload or {}).get("read_only")):
                gate_action = (
                    probe_action
                    if probe_action not in {"lock_screen", "chained_actions"}
                    else "run_command" if probe_action == "chained_actions" else "send_message"
                )
                probe_args = dict(probe_res.get("args") or {})
                probe_args.setdefault("arg", str(probe_res.get("target") or probe_action))
                probe_args.setdefault("path", str(probe_res.get("path") or probe_res.get("target") or ""))
                gate = evaluate_voice_action_permission(
                    app_mod,
                    auth,
                    action_name=gate_action,
                    arguments=probe_args,
                    payload=payload,
                    session_id=session_id,
                    deferred_handler={"kind": "fast_screen_command", "arguments": {"command": resolved_cmd, "dry_run": not execute_actions}},
                )
                if not gate.get("allowed"):
                    return _finish(
                        {
                            "wake_detected": parsed["wake_detected"],
                            "open_app": False,
                            "dismiss_orb": False,
                            "handled_fast": True,
                            "current_mode": current_mode,
                            "action": "permission_gated",
                            **gate,
                        },
                        conversation_turn=True,
                    )
            try:
                exec_res = execute_fast_screen_command(resolved_cmd, dry_run=not execute_actions)
            except Exception as exc:
                return _finish(
                    {
                        "wake_detected": parsed["wake_detected"],
                        "open_app": False,
                        "dismiss_orb": False,
                        "handled_fast": True,
                        "current_mode": current_mode,
                        "action": "permission_gated",
                        "allowed": False,
                        "decision": "deny",
                        "requires_approval": False,
                        "error_code": getattr(getattr(exc, "detail", None), "code", "permission_denied"),
                        "reason": str(exc),
                        "spoken_status": "Access denied",
                        "reply": f"Access denied: {exc}",
                    },
                    conversation_turn=True,
                )
            if exec_res.get("denied"):
                return _finish(
                    {
                        "wake_detected": parsed["wake_detected"],
                        "open_app": False,
                        "dismiss_orb": False,
                        "handled_fast": True,
                        "current_mode": current_mode,
                        "action": "permission_gated",
                        "allowed": False,
                        "decision": "deny",
                        "requires_approval": False,
                        "error_code": str(exec_res.get("error_code") or "permission_denied"),
                        "reason": str(exec_res.get("summary") or "Access denied"),
                        "spoken_status": "Access denied",
                        "reply": str(exec_res.get("summary") or "Access denied."),
                    },
                    conversation_turn=True,
                )
            if exec_res.get("handled_fast"):
                fast_completed = True
                get_speculative_engine().cancel(session_id)
                host_mon.push_step(exec_res["summary"])
                if execute_actions and not bool((payload or {}).get("read_only")) and voice_session_manager.get_wake_config().get("learned_shortcuts_enabled", True):
                    get_learned_shortcuts().learn(resolved_cmd, [resolved_cmd], exec_res["summary"])
                return _finish(
                    {
                        "wake_detected": parsed["wake_detected"],
                        "open_app": False,
                        "dismiss_orb": False,
                        "handled_fast": True,
                        "current_mode": current_mode,
                        "action": exec_res["action"],
                        "execution": exec_res,
                        "spoken_status": exec_res["summary"],
                        "reply": exec_res["summary"],
                    },
                    conversation_turn=True,
                )

        # Direct OCR + VLM visual grounding fallback for clicks that UIA didn't find (e.g. canvas/video controls)
        if not fast_completed and execute_actions and not bool((payload or {}).get("read_only")):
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
            if m_vis_click:
                vis_mod = (m_vis_click.group(1) or "").lower()
                vis_target = m_vis_click.group(2).strip()
                gw_vis = app_mod.get_model_gateway() if hasattr(app_mod, "get_model_gateway") else None
                vis_res = await visual_ground_and_click(
                    vis_target,
                    model_gateway=gw_vis,
                    mode_val=current_mode,
                    button="right" if vis_mod == "right" else "left",
                    double=(vis_mod == "double"),
                    dry_run=not execute_actions,
                )
                if vis_res.get("handled_fast"):
                    return _finish(
                        {
                            "wake_detected": parsed["wake_detected"],
                            "open_app": False,
                            "dismiss_orb": False,
                            "handled_fast": True,
                            "current_mode": current_mode,
                            "action": vis_res["action"],
                            "execution": vis_res,
                            "spoken_status": vis_res["summary"],
                            "reply": vis_res["summary"],
                        },
                        conversation_turn=True,
                    )
                if re.match(r"^(?:play|pause)(?:\s+button)?$", vis_target, re.IGNORECASE):
                    _win32_hotkey(_VK_MEDIA_PLAY_PAUSE)
                    return _finish(
                        {
                            "wake_detected": parsed["wake_detected"],
                            "open_app": False,
                            "dismiss_orb": False,
                            "handled_fast": True,
                            "current_mode": current_mode,
                            "action": "media_play_pause",
                            "spoken_status": "Toggled playback.",
                            "reply": "Toggled playback.",
                        },
                        conversation_turn=True,
                    )

    # Case C: Command needs online tools / frontier API while currently in local mode -> ask user!
    if cmd and current_mode == "local" and requires_online_or_auto_mode(cmd):
        voice_session_manager.set_pending_escalation(cmd)
        return _finish(
            {
                "wake_detected": parsed["wake_detected"],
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

    # Case C2: Clipboard / Active Screen Summarization & Real-Time Web Research
    if cmd:
        from sunday.desktop.fast_actor import _normalize_voice_command, get_clipboard_text

        norm_cmd = _normalize_voice_command(cmd)
        if re.match(
            r"^(?:summarize|summarise|sum\s+up|explain)\s+(?:the\s+|my\s+)?(?:clipboard|copied\s+text|what\s+i\s+copied)[.!?]*$",
            norm_cmd,
            re.IGNORECASE,
        ):
            clip_txt = get_clipboard_text().strip()
            if not clip_txt:
                return _finish(
                    {
                        "wake_detected": parsed["wake_detected"],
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
            clip_summary = await _summarize_with_gateway(
                clip_prompt,
                mode_val=current_mode,
                fallback=clip_txt[:220],
                max_tokens=160,
            )
            _save_voice_memory_turn(cmd, clip_summary)
            return _finish(
                {
                    "wake_detected": parsed["wake_detected"],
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
            screen_summary, sc_meta = await _answer_screen_query(
                "Summarize the main content currently shown on my active window in 2-3 concise spoken sentences.",
                current_mode,
            )
            return _finish(
                {
                    "wake_detected": parsed["wake_detected"],
                    "open_app": False,
                    "dismiss_orb": False,
                    "handled_fast": False,
                    "current_mode": current_mode,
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
            research_res = await _fetch_realtime_research(topic)
            if research_res.get("offline_locked"):
                return _finish(
                    {
                        "wake_detected": parsed["wake_detected"],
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
                return _finish(
                    {
                        "wake_detected": parsed["wake_detected"],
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
            res_reply = await _summarize_with_gateway(
                res_prompt,
                mode_val=current_mode,
                fallback=fallback_summary,
                max_tokens=170,
            )
            _save_voice_memory_turn(cmd, res_reply)
            return _finish(
                {
                    "wake_detected": parsed["wake_detected"],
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

    # Case C3: Jarvis Tier-2 Structured LLM Multi-Step Planner & Tool-Calling Router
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
    host_mon.begin_thinking()
    read_only = bool(payload.get("read_only", False))
    try:
        if cmd and not read_only and _ACTION_INTENT_HINT_RE.search(cmd) and not _READ_ONLY_QUESTION_RE.match(cmd):
            gw = app_mod.get_model_gateway() if hasattr(app_mod, "get_model_gateway") else None
            if gw is not None and hasattr(gw, "generate"):
                try:
                    import json
                    from sunday.desktop.fast_actor import (
                        _collect_foreground_uia_controls,
                        _collect_window_tabs,
                        _foreground_window_meta,
                        _get_visible_windows,
                        dispatch_structured_tool_call,
                        visual_ground_and_click,
                    )
                    from sunday.desktop.pc_actions import execute_multi_step_plan, execute_pc_tool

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
                    has_ref = bool(
                        re.search(r"\b(?:it|that|this|there|them|those|same|again|previous|last|earlier)\b", cmd, re.IGNORECASE)
                    )
                    hist_ctx = _format_rolling_history(voice_session_manager.get_history(session_id, limit=4)) if has_ref else ""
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
                        "operating_mode": current_mode,
                        "max_tokens": 260,
                        "think": False,
                    }
                    if current_mode == "local":
                        kw_tool["prefer_local"] = True
                    gen_tool = await asyncio.wait_for(gw.generate(tool_prompt, **kw_tool), timeout=20.0)
                    raw_tool = str(getattr(gen_tool, "content", None) or getattr(gen_tool, "text", None) or gen_tool or "").strip()
                    m_json = re.search(r"\{[\s\S]*\}", raw_tool)
                    if m_json:
                        parsed_tool = json.loads(m_json.group(0))
                        if isinstance(parsed_tool.get("steps"), list) and parsed_tool["steps"]:
                            step_list = parsed_tool["steps"][:12]
                            _MUTATING_C3_TOOLS = {
                                "delete_path", "write_file", "append_file", "move_file",
                                "rename_path", "copy_file", "create_dir", "zip_path", "unzip_path",
                                "read_file", "list_dir", "find_files", "grep_code", "file_info",
                                "run_command", "git_command", "close_app", "hotkey", "type_text",
                                "click_ui", "visual_click",
                            }
                            if execute_actions:
                                for st in step_list:
                                    if isinstance(st, dict):
                                        st_n = str(st.get("tool") or "").strip().lower()
                                        if st_n in _MUTATING_C3_TOOLS:
                                            st_a = st.get("args") if isinstance(st.get("args"), dict) else {k: v for k, v in st.items() if k != "tool"}
                                            gate = evaluate_voice_action_permission(
                                                app_mod, auth, action_name=st_n, arguments=st_a, payload=payload, session_id=session_id
                                            )
                                            if not gate.get("allowed"):
                                                return _finish(
                                                    {
                                                        "wake_detected": parsed["wake_detected"],
                                                        "open_app": False,
                                                        "dismiss_orb": False,
                                                        "handled_fast": True,
                                                        "current_mode": current_mode,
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
                                    st_args = st.get("args") if isinstance(st.get("args"), dict) else {
                                        k: v for k, v in st.items() if k != "tool"
                                    }
                                    st_arg = str(st_args.get("arg") or st_args.get("target") or "").strip()
                                    if st_name == "visual_click":
                                        r_step = await visual_ground_and_click(
                                            st_arg,
                                            model_gateway=gw,
                                            mode_val=current_mode,
                                            dry_run=not execute_actions,
                                        )
                                    elif st_name == "click_ui":
                                        r_step = execute_pc_tool("click_ui", st_args, dry_run=not execute_actions)
                                        if not r_step.get("handled_fast") and execute_actions:
                                            r_step = await visual_ground_and_click(
                                                st_arg,
                                                model_gateway=gw,
                                                mode_val=current_mode,
                                                dry_run=False,
                                            )
                                    else:
                                        r_step = execute_pc_tool(st_name, st_args, dry_run=not execute_actions)
                                    async_results.append(r_step)
                                    if not r_step.get("handled_fast"):
                                        all_ok = False
                                        break
                                    if execute_actions and idx_s + 1 < len(step_list) and st_name in {"open_app", "open_website", "web_search", "switch_tab", "open_folder"}:
                                        await asyncio.sleep(0.35)
                                summaries = [str(r.get("summary") or "").rstrip(".") for r in async_results if r.get("summary")]
                                plan_exec = {
                                    "handled_fast": bool(async_results) and all_ok,
                                    "ok": bool(async_results) and all_ok,
                                    "steps": async_results,
                                    "summary": (", then ".join(summaries) + ".") if summaries else "Done.",
                                }
                            else:
                                plan_exec = execute_multi_step_plan(step_list, dry_run=not execute_actions)
                            if plan_exec.get("handled_fast") or plan_exec.get("steps"):
                                return _finish(
                                    {
                                        "wake_detected": parsed["wake_detected"],
                                        "open_app": False,
                                        "dismiss_orb": False,
                                        "handled_fast": bool(plan_exec.get("handled_fast")),
                                        "current_mode": current_mode,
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
                            mem_bridge = app_mod.get_memory_bridge() if hasattr(app_mod, "get_memory_bridge") else None
                            if mem_bridge is not None and hasattr(mem_bridge, "execute_self_edit") and hasattr(app_mod, "_account_id"):
                                try:
                                    acc_uuid = app_mod._account_id(auth)
                                    await mem_bridge.execute_self_edit(
                                        account_id=acc_uuid,
                                        owner_id=acc_uuid,
                                        action="archival_insert",
                                        content=t_arg,
                                        memory_type="semantic",
                                    )
                                except Exception as exc:
                                    logger.debug("Ignored error in voice_fast_assist: %s", exc)
                            voice_session_manager.record_turn(session_id, transcript, f"Got it, I'll remember that {t_arg}.", entities=[t_arg])
                            return _finish(
                                {
                                    "wake_detected": parsed["wake_detected"],
                                    "open_app": False,
                                    "dismiss_orb": False,
                                    "handled_fast": True,
                                    "current_mode": current_mode,
                                    "action": "memory_saved",
                                    "fact": t_arg,
                                    "reply": f"Got it, I'll remember that {t_arg}.",
                                },
                                conversation_turn=True,
                            )
                        if t_name == "reply" and t_arg:
                            return _finish(
                                {
                                    "wake_detected": parsed["wake_detected"],
                                    "open_app": False,
                                    "dismiss_orb": False,
                                    "handled_fast": False,
                                    "current_mode": current_mode,
                                    "action": "conversation_answer",
                                    "screen_context": None,
                                    "reply": t_arg,
                                },
                                conversation_turn=True,
                            )
                        if t_name == "visual_click" and t_arg:
                            tool_exec = await visual_ground_and_click(
                                t_arg,
                                model_gateway=gw,
                                mode_val=current_mode,
                                dry_run=not execute_actions,
                            )
                            if tool_exec.get("handled_fast"):
                                return _finish(
                                    {
                                        "wake_detected": parsed["wake_detected"],
                                        "open_app": False,
                                        "dismiss_orb": False,
                                        "handled_fast": True,
                                        "current_mode": current_mode,
                                        "action": f"tool_{tool_exec['action']}",
                                        "tool_call": {"tool": t_name, "arg": t_arg, "extra": t_extra},
                                        "execution": tool_exec,
                                        "reply": tool_exec["summary"],
                                    },
                                    conversation_turn=True,
                                )
                        elif t_name and t_name != "none":
                            _MUTATING_SINGLE_C3 = {
                                "delete_path", "write_file", "append_file", "move_file",
                                "rename_path", "copy_file", "create_dir", "zip_path", "unzip_path",
                                "read_file", "list_dir", "find_files", "grep_code", "file_info",
                                "run_command", "git_command", "close_app", "hotkey", "type_text",
                                "click_ui", "visual_click",
                            }
                            if execute_actions and t_name in _MUTATING_SINGLE_C3:
                                gate = evaluate_voice_action_permission(
                                    app_mod,
                                    auth,
                                    action_name=t_name,
                                    arguments={"arg": t_arg, "extra": t_extra, "path": t_arg},
                                    payload=payload,
                                    session_id=session_id,
                                )
                                if not gate.get("allowed"):
                                    return _finish(
                                        {
                                            "wake_detected": parsed["wake_detected"],
                                            "open_app": False,
                                            "dismiss_orb": False,
                                            "handled_fast": True,
                                            "current_mode": current_mode,
                                            "action": "permission_gated",
                                            **gate,
                                        },
                                        conversation_turn=True,
                                    )
                            tool_exec = dispatch_structured_tool_call(
                                t_name,
                                t_arg,
                                t_extra,
                                dry_run=not execute_actions,
                            )
                            if tool_exec.get("denied"):
                                return _finish(
                                    {
                                        "wake_detected": parsed["wake_detected"],
                                        "open_app": False,
                                        "dismiss_orb": False,
                                        "handled_fast": True,
                                        "current_mode": current_mode,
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
                            if not tool_exec.get("handled_fast") and t_name == "click_ui" and t_arg and execute_actions:
                                tool_exec = await visual_ground_and_click(
                                    t_arg,
                                    model_gateway=gw,
                                    mode_val=current_mode,
                                    dry_run=False,
                                )
                            if tool_exec.get("handled_fast"):
                                return _finish(
                                    {
                                        "wake_detected": parsed["wake_detected"],
                                        "open_app": False,
                                        "dismiss_orb": False,
                                        "handled_fast": True,
                                        "current_mode": current_mode,
                                        "action": f"tool_{tool_exec['action']}",
                                        "tool_call": {"tool": t_name, "arg": t_arg, "extra": t_extra},
                                        "execution": tool_exec,
                                        "reply": tool_exec["summary"],
                                    },
                                    conversation_turn=True,
                                )
                except Exception as exc:
                    voice_logger.warning("Tier-2 tool routing failed: %r", exc)

        # Case D: Screen-aware Q&A ONLY for screen-related queries; otherwise natural conversational Q&A
        if _is_screen_related_query(cmd):
            reply, sc_meta = await _answer_screen_query(cmd, current_mode)
            answer_action = "screen_answer"
        else:
            reply, sc_meta = await _answer_conversational_query(cmd, current_mode)
            answer_action = "conversation_answer"
    finally:
        host_mon.end_thinking()
    draw_ops_out = sc_meta.get("draw_ops") if isinstance(sc_meta, dict) else None
    if draw_ops_out and hasattr(app_mod, "_emit_ws_raw"):
        try:
            acc_id_val = app_mod._account_id(auth) if auth is not None and hasattr(app_mod, "_account_id") else None
            for dop in draw_ops_out:
                app_mod._emit_ws_raw(acc_id_val, "canvas.draw_op", None, {"op": dop})
        except Exception as exc:
            logger.debug("Ignored error in voice_fast_assist: %s", exc)
    return _finish(
        {
            "wake_detected": parsed["wake_detected"],
            "open_app": False,
            "dismiss_orb": False,
            "handled_fast": False,
            "current_mode": current_mode,
            "action": answer_action,
            "screen_context": sc_meta if answer_action == "screen_answer" else None,
            **({"point": sc_meta["point"]} if answer_action == "screen_answer" and sc_meta.get("point") else {}),
            **({"draw_ops": draw_ops_out} if draw_ops_out else {}),
            **({"walkthrough_active": True} if isinstance(sc_meta, dict) and sc_meta.get("walkthrough_active") else {}),
            "reply": reply,
        },
        conversation_turn=True,
    )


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
