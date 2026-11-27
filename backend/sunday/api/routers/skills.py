"""Account-scoped REST API routes for Phase 9 Declarative Skills & Reusable Workflows."""

from __future__ import annotations

import importlib
from typing import Any, Dict, Optional
import uuid

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from sunday.core.security import require_auth
from sunday.skills.executor import SkillSecurityError
from sunday.skills.models import SkillDefinition

router = APIRouter(tags=["skills"])


def _app_mod():
    return importlib.import_module("sunday.api.app")


class SkillExecuteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    inputs: Dict[str, Any] = Field(default_factory=dict)
    version: Optional[str] = Field(default=None, max_length=32)
    device_id: Optional[str] = Field(default=None, max_length=64)
    approval_id: Optional[str] = Field(default=None, max_length=64)
    approval_receipt: Optional[str] = Field(default=None, max_length=255)


@router.post("/skills")
async def register_skill(
    payload: SkillDefinition,
    auth: Any = Depends(require_auth),
) -> Any:
    app_mod = _app_mod()
    acc_uuid = app_mod._account_id(auth)
    svc = app_mod.get_skill_service()
    existing = await svc.get_skill(str(acc_uuid), payload.skill_id, version=payload.version)
    if existing is not None:
        return JSONResponse(
            status_code=409,
            content={"error": "skill_already_exists", "detail": f"Skill '{payload.skill_id}' v{payload.version} exists"},
        )
    rec = await svc.register_skill(
        account_id=str(acc_uuid),
        owner_id=str(acc_uuid),
        definition=payload,
    )
    return rec.model_dump(mode="json")


@router.get("/skills")
async def list_skills(
    enabled_only: bool = Query(default=False),
    lifecycle_state: Optional[str] = Query(default=None),
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    app_mod = _app_mod()
    acc_uuid = app_mod._account_id(auth)
    svc = app_mod.get_skill_service()
    items = await svc.list_summaries(
        str(acc_uuid),
        enabled_only=enabled_only,
        lifecycle_state=lifecycle_state,
    )
    return {"skills": [s.model_dump(mode="json") for s in items]}


@router.get("/skills/{skill_id}")
async def inspect_skill(
    skill_id: str,
    version: Optional[str] = Query(default=None),
    auth: Any = Depends(require_auth),
) -> Any:
    app_mod = _app_mod()
    acc_uuid = app_mod._account_id(auth)
    svc = app_mod.get_skill_service()
    rec = await svc.inspect_skill(str(acc_uuid), skill_id, version=version)
    if rec is None:
        return JSONResponse(status_code=404, content={"error": "skill_not_found"})
    return rec.model_dump(mode="json")


@router.post("/skills/{skill_id}/validate")
async def validate_skill(
    skill_id: str,
    version: Optional[str] = Query(default=None),
    auth: Any = Depends(require_auth),
) -> Any:
    app_mod = _app_mod()
    acc_uuid = app_mod._account_id(auth)
    svc = app_mod.get_skill_service()
    rec, val = await svc.validate_skill(str(acc_uuid), skill_id, version=version)
    if rec is None:
        return JSONResponse(status_code=404, content={"error": "skill_not_found"})
    if not val.valid:
        return JSONResponse(
            status_code=400,
            content={"error": "skill_validation_failed", "errors": val.errors, "skill": rec.model_dump(mode="json")},
        )
    return {"valid": True, "warnings": val.warnings, "skill": rec.model_dump(mode="json")}


@router.post("/skills/{skill_id}/approve")
async def approve_skill(
    skill_id: str,
    version: Optional[str] = Query(default=None),
    auth: Any = Depends(require_auth),
) -> Any:
    app_mod = _app_mod()
    acc_uuid = app_mod._account_id(auth)
    svc = app_mod.get_skill_service()
    try:
        rec = await svc.approve_skill(str(acc_uuid), skill_id, version=version)
    except SkillSecurityError as exc:
        return JSONResponse(status_code=400, content={"error": "skill_validation_failed", "detail": str(exc)})
    if rec is None:
        return JSONResponse(status_code=404, content={"error": "skill_not_found"})
    return rec.model_dump(mode="json")


@router.post("/skills/{skill_id}/enable")
async def enable_skill(
    skill_id: str,
    version: Optional[str] = Query(default=None),
    auth: Any = Depends(require_auth),
) -> Any:
    app_mod = _app_mod()
    acc_uuid = app_mod._account_id(auth)
    svc = app_mod.get_skill_service()
    try:
        rec = await svc.enable_skill(str(acc_uuid), skill_id, version=version)
    except SkillSecurityError as exc:
        return JSONResponse(status_code=400, content={"error": "skill_not_approved", "detail": str(exc)})
    if rec is None:
        return JSONResponse(status_code=404, content={"error": "skill_not_found"})
    return rec.model_dump(mode="json")


@router.post("/skills/{skill_id}/disable")
async def disable_skill(
    skill_id: str,
    version: Optional[str] = Query(default=None),
    auth: Any = Depends(require_auth),
) -> Any:
    app_mod = _app_mod()
    acc_uuid = app_mod._account_id(auth)
    svc = app_mod.get_skill_service()
    rec = await svc.disable_skill(str(acc_uuid), skill_id, version=version)
    if rec is None:
        return JSONResponse(status_code=404, content={"error": "skill_not_found"})
    return rec.model_dump(mode="json")


@router.post("/skills/{skill_id}/revoke")
async def revoke_skill(
    skill_id: str,
    version: Optional[str] = Query(default=None),
    auth: Any = Depends(require_auth),
) -> Any:
    app_mod = _app_mod()
    acc_uuid = app_mod._account_id(auth)
    svc = app_mod.get_skill_service()
    rec = await svc.revoke_skill(str(acc_uuid), skill_id, version=version)
    if rec is None:
        return JSONResponse(status_code=404, content={"error": "skill_not_found"})
    return rec.model_dump(mode="json")


@router.post("/skills/{skill_id}/execute")
async def execute_skill(
    skill_id: str,
    payload: SkillExecuteRequest,
    auth: Any = Depends(require_auth),
) -> Any:
    app_mod = _app_mod()
    acc_uuid = app_mod._account_id(auth)
    svc = app_mod.get_skill_service()
    dev_uuid = uuid.UUID(payload.device_id) if payload.device_id else None
    app_uuid = uuid.UUID(payload.approval_id) if payload.approval_id else None
    try:
        res = await svc.execute_skill(
            account_id=str(acc_uuid),
            owner_id=str(acc_uuid),
            skill_id=skill_id,
            inputs=payload.inputs,
            version=payload.version,
            operating_mode=str(getattr(app_mod.settings, "operating_mode", "local") or "local").lower(),
            offline_lock=app_mod._get_effective_offline_lock(),
            autonomy_mode=str(getattr(app_mod.settings, "autonomy_mode", "restricted") or "restricted").lower(),
            device_id=dev_uuid,
            approval_id=app_uuid,
            approval_receipt=payload.approval_receipt,
        )
    except KeyError:
        return JSONResponse(status_code=404, content={"error": "skill_not_found"})
    except SkillSecurityError as exc:
        return JSONResponse(status_code=403, content={"error": "skill_forbidden", "detail": str(exc)})
    except ValueError as exc:
        return JSONResponse(status_code=400, content={"error": "invalid_skill_inputs", "detail": str(exc)})
    return res.model_dump(mode="json")


@router.delete("/skills/{skill_id}")
async def delete_skill(
    skill_id: str,
    version: Optional[str] = Query(default=None),
    auth: Any = Depends(require_auth),
) -> Any:
    app_mod = _app_mod()
    acc_uuid = app_mod._account_id(auth)
    svc = app_mod.get_skill_service()
    deleted = await svc.remove_skill(str(acc_uuid), skill_id, version=version)
    if not deleted:
        return JSONResponse(status_code=404, content={"error": "skill_not_found"})
    return {"deleted": True, "skill_id": skill_id}
