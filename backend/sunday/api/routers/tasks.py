"""Task lifecycle, plan, step, and approval API routes."""
from __future__ import annotations

import asyncio
import os
from typing import Any, Dict, Optional
import uuid

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse

from sunday.core.security import require_auth
import logging
from sunday.api import conversation_stream_helpers
from sunday.api import runtime
logger = logging.getLogger(__name__)

router = APIRouter(tags=["tasks"])


def _task_belongs_to_account(task: Any, account_id: uuid.UUID) -> bool:
    meta = getattr(task, "metadata", None) or {}
    task_acc = meta.get("account_id") or meta.get("owner_id")
    if task_acc is None:
        return False
    return str(task_acc) == str(account_id)


@router.post("/tasks")
async def create_task(payload: Dict[str, Any], auth: Any = Depends(require_auth)) -> Dict[str, Any]:
    from sunday.core.task_models import TaskCreate, TaskType

    user_request = payload.get("user_request")
    if not user_request or not isinstance(user_request, str):
        return JSONResponse(status_code=400, content={"error": "user_request is required"})
    blocked = runtime._strict_local_profile_rejection(user_request, payload.get("provider"))
    if blocked:
        return blocked
    task_type = payload.get("task_type", "unknown")
    oc = runtime.get_orchestrator()
    try:
        tt = TaskType(task_type)
    except ValueError:
        tt = TaskType.UNKNOWN

    acc_uuid = runtime._account_id(auth)
    dev_uuid = await runtime._ensure_local_worker_bound_to_account(acc_uuid)
    device_env = runtime.get_device_environment(dev_uuid)
    from sunday.intelligence.modes import get_all_system_roots

    autonomy_mode = str(getattr(runtime.settings, "autonomy_mode", "restricted") or "restricted").lower()
    if autonomy_mode == "full_autonomy":
        approved_roots = get_all_system_roots(os.getcwd(), device_environment=device_env)
    else:
        raw_roots = os.environ.get("SUNDAY_RESTRICTED_ROOTS", "")
        approved_roots = [p.strip() for p in raw_roots.split(os.pathsep) if p.strip()] if raw_roots.strip() else [os.getcwd()]
    task_metadata = {
        "account_id": str(acc_uuid),
        "owner_id": str(acc_uuid),
        "device_id": str(dev_uuid) if dev_uuid else None,
        "device_environment": device_env,
        "approved_roots": approved_roots,
        "allowed_roots": approved_roots,
        "autonomy_mode": autonomy_mode,
        "protect_destructive": True,
        "operating_mode": str(getattr(runtime.settings, "operating_mode", "local") or "local").lower(),
    }

    task = await oc.submit(TaskCreate(user_request=user_request, task_type=tt, metadata=task_metadata))
    chain_corr_id = str(payload.get("correlation_id") or task.id)
    runtime._record_live_chain_surface(
        task_id=str(task.id),
        correlation_id=chain_corr_id,
        surface="mobile_submit",
        payload={"source": str(payload.get("source", "desktop") or "desktop"), "task_type": str(tt.value)},
        account_id=str(acc_uuid),
    )

    # Only launch background execution when explicitly requested (e.g., interactive Desktop/Tauri clients)
    if bool(payload.get("auto_execute", False)):
        t_uuid = uuid.UUID(str(task.id))
        if str(payload.get("source", "")).lower() == "mobile":
            turn_model = f"{autonomy_mode} ({task_metadata['operating_mode']})"

            async def _run_mobile_task(task_uuid: uuid.UUID) -> None:
                runtime._emit_ws_raw(
                    acc_uuid,
                    "conversation.turn",
                    str(task_uuid),
                    {
                        "phase": "started",
                        "conversation_id": str(task_uuid),
                        "user_message": user_request.strip(),
                        "task_id": str(task_uuid),
                        "model": turn_model,
                        "provider": "sunday-orchestrator",
                    },
                )
                try:
                    await oc.execute(task_uuid)
                    worker_running = getattr(getattr(oc, "worker", None), "_running", None)
                    worker_task = worker_running.get(task_uuid) if isinstance(worker_running, dict) else None
                    if worker_task is not None:
                        await worker_task
                except Exception as exc:
                    logger.debug("Ignored error in _run_mobile_task: %s", exc)
                final_task = await oc.get(task_uuid) or task
                raw_status = getattr(final_task, "status", "unknown")
                status_val = str(getattr(raw_status, "value", raw_status))
                reply_text = conversation_stream_helpers._format_chat_task_execution_reply(final_task)
                verified_ok = status_val.lower() in {"completed", "succeeded", "done"}
                runtime._record_live_chain_surface(
                    task_id=str(task_uuid),
                    correlation_id=chain_corr_id,
                    surface="external_verify",
                    payload={"passed": verified_ok, "status": status_val},
                    account_id=str(acc_uuid),
                )
                runtime._record_live_chain_surface(
                    task_id=str(task_uuid),
                    correlation_id=chain_corr_id,
                    surface="memory_write",
                    payload={"conversation_id": str(task_uuid), "status": status_val},
                    account_id=str(acc_uuid),
                )
                runtime._emit_ws_raw(
                    acc_uuid,
                    "conversation.turn",
                    str(task_uuid),
                    {
                        "phase": "completed",
                        "conversation_id": str(task_uuid),
                        "user_message": user_request.strip(),
                        "assistant_message": reply_text,
                        "task_id": str(task_uuid),
                        "status": status_val,
                        "model": turn_model,
                        "provider": "sunday-orchestrator",
                    },
                )
                mem_bridge = runtime.get_memory_bridge() if hasattr(runtime, "get_memory_bridge") else None
                if mem_bridge is not None and user_request.strip():
                    asyncio.create_task(
                        mem_bridge.process_conversation_turn_async(
                            account_id=acc_uuid,
                            owner_id=acc_uuid,
                            conversation_id=str(task_uuid),
                            user_message=user_request.strip(),
                            assistant_message=reply_text,
                        )
                    )

            asyncio.create_task(_run_mobile_task(t_uuid))
        else:
            asyncio.create_task(oc.execute(t_uuid))

    return runtime._task_to_dict(task)


@router.get("/tasks")
async def list_tasks(auth: Any = Depends(require_auth)) -> Dict[str, Any]:

    acc_uuid = runtime._account_id(auth)
    oc = runtime.get_orchestrator()
    if hasattr(oc, "reconcile_orphaned_tasks"):
        await oc.reconcile_orphaned_tasks()
    tasks = [t for t in await oc.list() if _task_belongs_to_account(t, acc_uuid)]
    return {"tasks": [runtime._task_to_dict(t) for t in tasks]}


@router.delete("/tasks/past-logs")
async def delete_past_task_logs(
    include_approvals: bool = False,
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:

    acc_uuid = runtime._account_id(auth)
    oc = runtime.get_orchestrator()
    tasks = [t for t in await oc.list() if _task_belongs_to_account(t, acc_uuid)]
    active_keep = {"running", "verifying", "queued", "planning"}
    if not include_approvals:
        active_keep.add("waiting_approval")

    ids_to_delete: list[uuid.UUID] = []
    for t in tasks:
        raw_st = getattr(t, "status", "")
        st = str(getattr(raw_st, "value", raw_st)).lower()
        if st in {"running", "verifying"}:
            continue
        is_prior = bool((getattr(t, "metadata", None) or {}).get("prior_session", False))
        if not is_prior and st in active_keep:
            continue
        ids_to_delete.append(t.id)

    deleted_id_strs = [str(tid) for tid in ids_to_delete]
    deleted = 0
    if ids_to_delete:
        if hasattr(oc, "delete_many"):
            deleted = int(await oc.delete_many(ids_to_delete))
        else:
            for tid in ids_to_delete:
                if await oc.delete(tid):
                    deleted += 1
    if deleted > 0 and hasattr(runtime, "_emit_ws_raw"):
        runtime._emit_ws_raw(
            acc_uuid,
            "task.past_logs_cleared",
            None,
            {"deleted": deleted, "deleted_ids": deleted_id_strs},
        )
    return {"deleted": deleted, "deleted_ids": deleted_id_strs}


@router.get("/tasks/{task_id}")
async def get_task(task_id: str, auth: Any = Depends(require_auth)) -> Dict[str, Any]:

    acc_uuid = runtime._account_id(auth)
    oc = runtime.get_orchestrator()
    try:
        uid = uuid.UUID(task_id)
    except ValueError:
        return JSONResponse(status_code=400, content={"error": "invalid task_id"})
    task = await oc.get(uid)
    if task is None or not _task_belongs_to_account(task, acc_uuid):
        return JSONResponse(status_code=404, content={"error": "task not found"})
    raw_st = getattr(task, "status", "")
    st_val = str(getattr(raw_st, "value", raw_st)).lower()
    if st_val in {"completed", "failed", "succeeded", "done"}:
        runtime._record_live_chain_surface(
            task_id=str(uid),
            correlation_id=str(uid),
            surface="mobile_read",
            payload={"status": st_val},
            account_id=str(acc_uuid),
        )
    return runtime._task_to_dict(task)


@router.delete("/tasks/{task_id}")
async def delete_task(task_id: str, auth: Any = Depends(require_auth)) -> Dict[str, Any]:

    acc_uuid = runtime._account_id(auth)
    oc = runtime.get_orchestrator()
    try:
        uid = uuid.UUID(task_id)
    except ValueError:
        return JSONResponse(status_code=400, content={"error": "invalid task_id"})
    existing = await oc.get(uid)
    if existing is None or not _task_belongs_to_account(existing, acc_uuid):
        return JSONResponse(status_code=404, content={"error": "task not found"})
    raw_st = getattr(existing, "status", "")
    st = str(getattr(raw_st, "value", raw_st)).lower()
    if st in {"running", "verifying"}:
        return JSONResponse(status_code=409, content={"error": "cannot delete active running task; cancel it first"})
    deleted = await oc.delete(uid)
    if deleted and hasattr(runtime, "_emit_ws_raw"):
        runtime._emit_ws_raw(acc_uuid, "task.deleted", str(uid), {"task_id": str(uid)})
    return {"deleted": bool(deleted), "task_id": str(uid)}


@router.post("/tasks/{task_id}/cancel")
async def cancel_task(task_id: str, auth: Any = Depends(require_auth)) -> Dict[str, Any]:
    from sunday.core.persistence import ConcurrencyError

    acc_uuid = runtime._account_id(auth)
    try:
        uid = uuid.UUID(task_id)
    except ValueError:
        return JSONResponse(status_code=400, content={"error": "invalid task_id"})
    oc = runtime.get_orchestrator()
    existing = await oc.get(uid)
    if existing is None or not _task_belongs_to_account(existing, acc_uuid):
        return JSONResponse(status_code=404, content={"error": "task not found"})
    try:
        task = await oc.cancel(uid)
    except KeyError:
        return JSONResponse(status_code=404, content={"error": "task not found"})
    except ConcurrencyError as exc:
        if hasattr(oc.task_manager, "sync_from_store"):
            synced = await oc.task_manager.sync_from_store(uid)
            if synced is not None:
                return runtime._task_to_dict(synced)
        return JSONResponse(status_code=409, content={"error": str(exc)})
    except ValueError as exc:
        return JSONResponse(status_code=400, content={"error": str(exc)})
    return runtime._task_to_dict(task)


@router.post("/tasks/{task_id}/pause")
async def pause_task(task_id: str, auth: Any = Depends(require_auth)) -> Dict[str, Any]:
    from sunday.core.persistence import ConcurrencyError

    acc_uuid = runtime._account_id(auth)
    try:
        uid = uuid.UUID(task_id)
    except ValueError:
        return JSONResponse(status_code=400, content={"error": "invalid task_id"})
    oc = runtime.get_orchestrator()
    existing = await oc.get(uid)
    if existing is None or not _task_belongs_to_account(existing, acc_uuid):
        return JSONResponse(status_code=404, content={"error": "task not found"})
    try:
        task = await oc.pause(uid)
    except KeyError:
        return JSONResponse(status_code=404, content={"error": "task not found"})
    except ConcurrencyError as exc:
        return JSONResponse(status_code=409, content={"error": str(exc)})
    except ValueError as exc:
        return JSONResponse(status_code=400, content={"error": str(exc)})
    return runtime._task_to_dict(task)


@router.post("/tasks/{task_id}/resume")
async def resume_task(task_id: str, auth: Any = Depends(require_auth)) -> Dict[str, Any]:

    acc_uuid = runtime._account_id(auth)
    try:
        uid = uuid.UUID(task_id)
    except ValueError:
        return JSONResponse(status_code=400, content={"error": "invalid task_id"})
    oc = runtime.get_orchestrator()
    existing = await oc.get(uid)
    if existing is None or not _task_belongs_to_account(existing, acc_uuid):
        return JSONResponse(status_code=404, content={"error": "task not found"})
    try:
        task = await oc.resume(uid)
    except KeyError:
        return JSONResponse(status_code=404, content={"error": "task not found"})
    except ValueError as exc:
        return JSONResponse(status_code=400, content={"error": str(exc)})
    return runtime._task_to_dict(task)


@router.get("/tasks/{task_id}/plan")
async def get_task_plan(task_id: str, auth: Any = Depends(require_auth)) -> Dict[str, Any]:

    acc_uuid = runtime._account_id(auth)
    try:
        uid = uuid.UUID(task_id)
    except ValueError:
        return JSONResponse(status_code=400, content={"error": "invalid task_id"})
    oc = runtime.get_orchestrator()
    task = await oc.get(uid)
    if task is None or not _task_belongs_to_account(task, acc_uuid):
        return JSONResponse(status_code=404, content={"error": "task not found"})
    plan = oc.get_plan(uid)
    meta = task.metadata or {}
    return {
        "task_id": str(task.id),
        "status": task.status.value,
        "plan": plan.to_dict() if plan is not None else meta.get("plan"),
        "steps": meta.get("plan_steps", []),
    }


@router.get("/tasks/{task_id}/steps")
async def get_task_steps(task_id: str, auth: Any = Depends(require_auth)) -> Dict[str, Any]:

    acc_uuid = runtime._account_id(auth)
    try:
        uid = uuid.UUID(task_id)
    except ValueError:
        return JSONResponse(status_code=400, content={"error": "invalid task_id"})
    oc = runtime.get_orchestrator()
    task = await oc.get(uid)
    if task is None or not _task_belongs_to_account(task, acc_uuid):
        return JSONResponse(status_code=404, content={"error": "task not found"})
    rt = runtime.get_tool_executor()
    invocations = [inv.model_dump(mode="json") for inv in await rt.list_invocations_async(uid)]
    return {
        "task_id": str(task.id),
        "status": task.status.value,
        "steps": (task.metadata or {}).get("plan_steps", []),
        "invocations": invocations,
    }


@router.get("/tasks/{task_id}/approvals")
async def list_task_approvals(task_id: str, auth: Any = Depends(require_auth)) -> Dict[str, Any]:

    acc_uuid = runtime._account_id(auth)
    try:
        uid = uuid.UUID(task_id)
    except ValueError:
        return JSONResponse(status_code=400, content={"error": "invalid task_id"})
    oc = runtime.get_orchestrator()
    task = await oc.get(uid)
    if task is None or not _task_belongs_to_account(task, acc_uuid):
        return JSONResponse(status_code=404, content={"error": "task not found"})
    rt = runtime.get_tool_executor()
    from sunday.security.approvals import describe_proposal_for_human

    records = []
    for r in rt.approval_store.list_for_task(uid):
        d = r.model_dump(mode="json")
        if not d.get("human_summary"):
            d.update(describe_proposal_for_human(r.tool_id, r.arguments, r.target_binding))
        records.append(d)
    return {"task_id": str(task.id), "approvals": records}


@router.post("/tasks/{task_id}/approvals/batch")
async def batch_decide_task_approvals(
    task_id: str,
    payload: Dict[str, Any],
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    acc_uuid = runtime._account_id(auth)
    try:
        t_uid = uuid.UUID(task_id)
    except ValueError:
        return JSONResponse(status_code=400, content={"error": "invalid task_id"})
    oc = runtime.get_orchestrator()
    existing = await oc.get(t_uid)
    if existing is None or not _task_belongs_to_account(existing, acc_uuid):
        return JSONResponse(status_code=404, content={"error": "task not found"})

    from sunday.security.approvals import compute_bound_proposal_hash, compute_canonical_proposal_hash

    rt = runtime.get_tool_executor()
    approval_store = getattr(rt, "approval_store", None) or getattr(oc, "approval_store", None)

    actor = str(payload.get("actor") or getattr(auth, "token_name", None) or getattr(auth, "name", "operator"))
    decisions = payload.get("decisions") or []
    if not isinstance(decisions, list):
        return JSONResponse(status_code=400, content={"error": "decisions must be a list"})
    results = []
    latest_task = existing
    for item in decisions:
        if not isinstance(item, dict):
            results.append({"approval_id": None, "ok": False, "error": "invalid_decision_item"})
            continue
        raw_id = item.get("approval_id")
        action = str(item.get("action") or "").strip().lower()
        if action not in {"approve", "reject"}:
            results.append({"approval_id": str(raw_id), "ok": False, "error": f"invalid_action:{action or 'missing'}"})
            continue
        try:
            a_uid = uuid.UUID(str(raw_id))
            if action == "reject":
                latest_task, rec = await oc.reject_proposal(
                    t_uid,
                    a_uid,
                    actor=actor,
                    reason=str(item.get("reason") or "Rejected in batch override"),
                    replan=bool(item.get("replan", False)),
                )
                results.append({"approval_id": str(a_uid), "status": rec.status.value, "ok": True})
            elif action == "approve":
                if approval_store is None:
                    results.append({"approval_id": str(a_uid), "ok": False, "error": "approval store unavailable"})
                    continue
                pending_rec = next((r for r in approval_store.list_for_task(t_uid) if r.approval_id == a_uid), None)
                if pending_rec is None:
                    results.append({"approval_id": str(a_uid), "ok": False, "error": "approval not found for task"})
                    continue
                effective_args = item["arguments"] if "arguments" in item else pending_rec.arguments
                effective_target = item["target_binding"] if "target_binding" in item else pending_rec.target_binding
                recomputed_proposal_hash = compute_canonical_proposal_hash(
                    tool_id=pending_rec.tool_id,
                    arguments=effective_args,
                    target_binding=effective_target,
                )
                exp_prop = item.get("expected_proposal_hash")
                exp_bound = item.get("expected_bound_hash")
                exec_loc = item.get("execution_location") or getattr(pending_rec, "execution_location", None)
                bound_mismatch = exp_bound is not None and str(exp_bound) != pending_rec.bound_hash
                if exec_loc is not None:
                    recomputed_bound_hash = compute_bound_proposal_hash(
                        tool_id=pending_rec.tool_id,
                        tool_version=pending_rec.tool_version,
                        arguments=effective_args,
                        target_binding=effective_target,
                        account_id=pending_rec.account_id,
                        execution_location=str(exec_loc),
                    )
                    if recomputed_bound_hash != pending_rec.bound_hash or (
                        exp_bound is not None and str(exp_bound) != recomputed_bound_hash
                    ):
                        bound_mismatch = True
                if (
                    recomputed_proposal_hash != pending_rec.proposal_hash
                    or bound_mismatch
                    or (exp_prop is not None and str(exp_prop) != recomputed_proposal_hash)
                ):
                    results.append(
                        {
                            "approval_id": str(a_uid),
                            "ok": False,
                            "error": "proposal_hash_mismatch: proposal arguments or target drifted from bound canonical hash",
                        }
                    )
                    continue
                latest_task, rec = await oc.approve_proposal(t_uid, a_uid, actor=actor, client_id="batch_api")
                results.append(
                    {
                        "approval_id": str(a_uid),
                        "status": rec.status.value,
                        "ok": True,
                        "proposal_hash": recomputed_proposal_hash,
                    }
                )
        except Exception as exc:
            results.append({"approval_id": str(raw_id), "ok": False, "error": str(exc)})
    return {"task": runtime._task_to_dict(latest_task), "results": results}


@router.post("/tasks/{task_id}/approvals/{approval_id}/approve")
async def approve_task_proposal(
    task_id: str,
    approval_id: str,
    payload: Optional[Dict[str, Any]] = None,
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:

    acc_uuid = runtime._account_id(auth)
    try:
        t_uid = uuid.UUID(task_id)
        a_uid = uuid.UUID(approval_id)
    except ValueError:
        return JSONResponse(status_code=400, content={"error": "invalid task_id or approval_id"})
    oc = runtime.get_orchestrator()
    existing = await oc.get(t_uid)
    if existing is None or not _task_belongs_to_account(existing, acc_uuid):
        return JSONResponse(status_code=404, content={"error": "task or approval not found"})
    actor = str((payload or {}).get("actor") or getattr(auth, "token_name", None) or getattr(auth, "name", "operator"))
    client_id = str((payload or {}).get("client_id") or "api")
    try:
        task, rec = await oc.approve_proposal(t_uid, a_uid, actor=actor, client_id=client_id)
    except KeyError:
        return JSONResponse(status_code=404, content={"error": "task or approval not found"})
    except Exception as exc:
        return JSONResponse(status_code=400, content={"error": str(exc)})
    return {
        "task": runtime._task_to_dict(task),
        "approval": rec.model_dump(mode="json"),
    }


@router.post("/tasks/{task_id}/approvals/{approval_id}/reject")
async def reject_task_proposal(
    task_id: str,
    approval_id: str,
    payload: Optional[Dict[str, Any]] = None,
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:

    acc_uuid = runtime._account_id(auth)
    try:
        t_uid = uuid.UUID(task_id)
        a_uid = uuid.UUID(approval_id)
    except ValueError:
        return JSONResponse(status_code=400, content={"error": "invalid task_id or approval_id"})
    oc = runtime.get_orchestrator()
    existing = await oc.get(t_uid)
    if existing is None or not _task_belongs_to_account(existing, acc_uuid):
        return JSONResponse(status_code=404, content={"error": "task or approval not found"})
    body = payload or {}
    actor = str(body.get("actor") or getattr(auth, "token_name", None) or getattr(auth, "name", "operator"))
    reason = str(body.get("reason") or "Rejected by operator")
    replan = bool(body.get("replan", False))
    try:
        task, rec = await oc.reject_proposal(t_uid, a_uid, actor=actor, reason=reason, replan=replan)
    except KeyError:
        return JSONResponse(status_code=404, content={"error": "task or approval not found"})
    except Exception as exc:
        return JSONResponse(status_code=400, content={"error": str(exc)})
    return {
        "task": runtime._task_to_dict(task),
        "approval": rec.model_dump(mode="json"),
    }
