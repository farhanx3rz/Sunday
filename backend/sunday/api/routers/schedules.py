"""Account-scoped REST API routes for Phase 10 Scheduler & Proactive Tasks."""

from __future__ import annotations

import importlib
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse

from sunday.automation.models import ScheduleCreate, ScheduleUpdate
from sunday.core.security import require_auth

router = APIRouter(tags=["schedules"])


def _app_mod():
    return importlib.import_module("sunday.api.app")


@router.post("/schedules")
async def create_schedule(
    payload: ScheduleCreate,
    auth: Any = Depends(require_auth),
) -> Any:
    app_mod = _app_mod()
    acc_uuid = app_mod._account_id(auth)
    svc = app_mod.get_scheduler_service()
    try:
        rec = await svc.create_schedule(
            account_id=str(acc_uuid),
            owner_id=str(acc_uuid),
            payload=payload,
        )
    except ValueError as exc:
        return JSONResponse(status_code=400, content={"error": "invalid_schedule", "detail": str(exc)})
    return rec.model_dump(mode="json")


@router.get("/schedules")
async def list_schedules(
    status: Optional[str] = Query(default=None),
    enabled: Optional[bool] = Query(default=None),
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    app_mod = _app_mod()
    acc_uuid = app_mod._account_id(auth)
    svc = app_mod.get_scheduler_service()
    rows = await svc.repo.list_schedules(str(acc_uuid), status=status, enabled=enabled)
    return {"schedules": [r.model_dump(mode="json") for r in rows]}


@router.get("/schedules/{schedule_id}")
async def get_schedule(
    schedule_id: str,
    auth: Any = Depends(require_auth),
) -> Any:
    app_mod = _app_mod()
    acc_uuid = app_mod._account_id(auth)
    svc = app_mod.get_scheduler_service()
    rec = await svc.repo.get_schedule(str(acc_uuid), schedule_id)
    if rec is None:
        return JSONResponse(status_code=404, content={"error": "schedule_not_found"})
    return rec.model_dump(mode="json")


@router.patch("/schedules/{schedule_id}")
async def update_schedule(
    schedule_id: str,
    payload: ScheduleUpdate,
    auth: Any = Depends(require_auth),
) -> Any:
    app_mod = _app_mod()
    acc_uuid = app_mod._account_id(auth)
    svc = app_mod.get_scheduler_service()
    try:
        rec = await svc.update_schedule(str(acc_uuid), schedule_id, payload)
    except ValueError as exc:
        return JSONResponse(status_code=400, content={"error": "invalid_schedule", "detail": str(exc)})
    if rec is None:
        return JSONResponse(status_code=404, content={"error": "schedule_not_found"})
    return rec.model_dump(mode="json")


@router.delete("/schedules/{schedule_id}")
async def delete_schedule(
    schedule_id: str,
    auth: Any = Depends(require_auth),
) -> Any:
    app_mod = _app_mod()
    acc_uuid = app_mod._account_id(auth)
    svc = app_mod.get_scheduler_service()
    rec = await svc.cancel_schedule(str(acc_uuid), schedule_id)
    if rec is None:
        return JSONResponse(status_code=404, content={"error": "schedule_not_found"})
    return rec.model_dump(mode="json")


@router.post("/schedules/{schedule_id}/pause")
async def pause_schedule(
    schedule_id: str,
    auth: Any = Depends(require_auth),
) -> Any:
    app_mod = _app_mod()
    acc_uuid = app_mod._account_id(auth)
    svc = app_mod.get_scheduler_service()
    rec = await svc.pause_schedule(str(acc_uuid), schedule_id)
    if rec is None:
        return JSONResponse(status_code=404, content={"error": "schedule_not_found"})
    return rec.model_dump(mode="json")


@router.post("/schedules/{schedule_id}/resume")
async def resume_schedule(
    schedule_id: str,
    auth: Any = Depends(require_auth),
) -> Any:
    app_mod = _app_mod()
    acc_uuid = app_mod._account_id(auth)
    svc = app_mod.get_scheduler_service()
    rec = await svc.resume_schedule(str(acc_uuid), schedule_id)
    if rec is None:
        return JSONResponse(status_code=404, content={"error": "schedule_not_found"})
    return rec.model_dump(mode="json")


@router.get("/schedules/{schedule_id}/runs")
async def list_schedule_runs(
    schedule_id: str,
    limit: int = Query(default=50, ge=1, le=200),
    auth: Any = Depends(require_auth),
) -> Any:
    app_mod = _app_mod()
    acc_uuid = app_mod._account_id(auth)
    svc = app_mod.get_scheduler_service()
    rec = await svc.repo.get_schedule(str(acc_uuid), schedule_id)
    if rec is None:
        return JSONResponse(status_code=404, content={"error": "schedule_not_found"})
    runs = await svc.repo.list_runs(str(acc_uuid), schedule_id, limit=limit)
    return {"runs": [r.model_dump(mode="json") for r in runs]}
