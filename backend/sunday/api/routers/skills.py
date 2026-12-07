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
from sunday.skills.learning_loop import get_skill_learning_loop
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
    try:
        dev_uuid = uuid.UUID(payload.device_id) if payload.device_id else None
        app_uuid = uuid.UUID(payload.approval_id) if payload.approval_id else None
    except ValueError as exc:
        return JSONResponse(status_code=400, content={"error": "invalid_uuid", "detail": str(exc)})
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


class SkillFeedbackRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    success: bool = True
    latency_ms: float = 0.0
    error_summary: Optional[str] = Field(default=None, max_length=500)
    user_feedback: Optional[str] = Field(default=None, max_length=500)
    refine: bool = False
    version: Optional[str] = Field(default=None, max_length=32)


class SkillImportMarkdownRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    markdown: str = Field(..., min_length=10, max_length=50000)
    skill_id: Optional[str] = Field(default=None, max_length=128)


@router.post("/skills/{skill_id}/feedback")
async def record_skill_feedback(
    skill_id: str,
    payload: SkillFeedbackRequest,
    auth: Any = Depends(require_auth),
) -> Any:
    app_mod = _app_mod()
    acc_uuid = app_mod._account_id(auth)
    svc = app_mod.get_skill_service()
    rec = await svc.inspect_skill(str(acc_uuid), skill_id, version=payload.version)
    if rec is None:
        return JSONResponse(status_code=404, content={"error": "skill_not_found"})
    loop = get_skill_learning_loop()
    fb = loop.record_user_feedback(
        skill_id,
        account_id=str(acc_uuid),
        skill_version=rec.version,
        helpful=payload.success,
        comment=payload.user_feedback or payload.error_summary or "",
    )
    stats = loop.get_stats(skill_id, account_id=str(acc_uuid), skill_version=rec.version)
    refined_rec = None
    if payload.refine or not payload.success:
        refined_def = loop.refine_skill_definition(
            rec.definition,
            failure_reason=payload.error_summary,
            user_feedback=payload.user_feedback,
        )
        from sunday.skills.learning_loop import _bump_patch_version

        candidate_ver = refined_def.version
        while await svc.inspect_skill(str(acc_uuid), skill_id, version=candidate_ver) is not None:
            candidate_ver = _bump_patch_version(candidate_ver)
        refined_def = refined_def.model_copy(update={"version": candidate_ver})
        registered = await svc.register_skill(
            account_id=str(acc_uuid),
            owner_id=str(acc_uuid),
            definition=refined_def,
        )
        refined_rec = registered.model_dump(mode="json")
    return {"stats": stats, "feedback": fb, "refined_skill": refined_rec}


@router.get("/skills/{skill_id}/export-md")
async def export_skill_markdown(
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
    md = get_skill_learning_loop().export_agentskills_md(rec.definition)
    return {"skill_id": rec.skill_id, "version": rec.version, "format": "agentskills.io", "markdown": md}


@router.post("/skills/import-md")
async def import_skill_markdown(
    payload: SkillImportMarkdownRequest,
    auth: Any = Depends(require_auth),
) -> Any:
    app_mod = _app_mod()
    acc_uuid = app_mod._account_id(auth)
    svc = app_mod.get_skill_service()
    definition = get_skill_learning_loop().import_agentskills_md(payload.markdown, skill_id=payload.skill_id)
    existing = await svc.get_skill(str(acc_uuid), definition.skill_id, version=definition.version)
    if existing is not None:
        return JSONResponse(
            status_code=409,
            content={"error": "skill_already_exists", "detail": f"Skill '{definition.skill_id}' v{definition.version} exists"},
        )
    rec = await svc.register_skill(
        account_id=str(acc_uuid),
        owner_id=str(acc_uuid),
        definition=definition,
    )
    return rec.model_dump(mode="json")
