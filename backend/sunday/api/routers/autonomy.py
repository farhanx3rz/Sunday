"""REST API routes for Earned Autonomy, Verified Execution Chain, Competence Calibration, and Shadow Mode."""

from __future__ import annotations

import importlib
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from sunday.autonomy import (
    AutonomyLevel,
    VerifiedOutcomeRecord,
    get_autonomy_ledger,
    get_competence_model,
    get_execution_chain_ledger,
    get_shadow_runner,
    verify_chain_export,
)
from sunday.autonomy.scenarios import run_s14_cross_verified, run_s18_calibration
from sunday.core.security import require_auth, require_scope

router = APIRouter(tags=["autonomy"])


def _app_mod():
    return importlib.import_module("sunday.api.app")


class OutcomeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    category: str = Field(..., min_length=1, max_length=64)
    verification_passed: bool
    tool_id: str = Field(default="unknown", max_length=64)
    task_id: str = Field(default="", max_length=128)
    invocation_id: str = Field(default="", max_length=128)
    consequential: bool = True
    approval_outcome: str = Field(default="none", max_length=32)
    replan_triggered: bool = False
    duplicate_side_effect: bool = False
    evidence: Dict[str, Any] = Field(default_factory=dict)


class DemoteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target_level: Optional[int] = Field(default=None, ge=0, le=3)
    reason: str = Field(default="manual_demotion", max_length=128)


class KillSwitchAutonomyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: str = Field(default="emergency_kill_switch", max_length=128)


class CalibrationEvalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    task_class: str = Field(..., min_length=1, max_length=64)
    local_eligible: bool = True
    cloud_confidence: float = Field(default=0.99, ge=0.0, le=1.0)
    privacy_sensitive: bool = False
    local_threshold: float = Field(default=0.75, ge=0.0, le=1.0)


class CalibrationObservationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    task_class: str = Field(..., min_length=1, max_length=64)
    predicted_local_prob: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    actual_success: bool
    execution_mode: str = Field(default="local", max_length=32)
    task_id: str = Field(default="", max_length=128)
    event_id: str = Field(default="", max_length=128)


class ShadowRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    task_class: str = Field(..., min_length=1, max_length=64)
    steps: List[Dict[str, Any]] = Field(default_factory=list)
    base_dir: str = Field(..., min_length=1, max_length=512)
    shadow_id: Optional[str] = Field(default=None, max_length=64)


class ShadowActualRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    actual_created: Optional[List[str]] = None
    actual_modified: Optional[List[str]] = None
    actual_deleted: Optional[List[str]] = None
    verification_passed: bool = True


def _actor_name(auth: Any) -> str:
    if isinstance(auth, dict):
        return str(auth.get("sub") or auth.get("account_id") or auth.get("name") or auth.get("email") or "user")
    return str(getattr(auth, "sub", None) or getattr(auth, "name", None) or getattr(auth, "account_id", None) or getattr(auth, "id", None) or "user")


@router.get("/system/permissions")
async def get_preflight_permissions(
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    """Pre-flight permissions summary (effective roots, modes, and earned L0-L3 levels)."""
    import importlib

    app_mod = importlib.import_module("sunday.api.app")
    cfg = getattr(app_mod, "settings", None)
    net_pol = getattr(app_mod, "network_policy", None)
    off_lock = "unlocked"
    if net_pol is not None:
        try:
            off_lock = str(net_pol.state_store.load().offline_lock.value)
        except Exception:
            off_lock = str(getattr(cfg, "offline_lock", "unlocked"))
    elif cfg is not None:
        off_lock = str(getattr(cfg, "offline_lock", "unlocked"))

    autonomy_mode = str(getattr(cfg, "autonomy_mode", "restricted") if cfg else "restricted")
    operating_mode = str(getattr(cfg, "operating_mode", "local") if cfg else "local")
    roots = list(getattr(cfg, "restricted_roots", []) or []) if cfg else []
    ledger = get_autonomy_ledger()
    dash = ledger.get_dashboard(ledger_limit=10)
    return {
        "autonomy_mode": autonomy_mode,
        "operating_mode": operating_mode,
        "offline_lock": off_lock,
        "read_only_supported": True,
        "approved_roots": roots,
        "autonomy_levels": {c["category"]: c["level"] for c in dash.get("cards", [])},
    }


@router.get("/system/autonomy")
async def get_autonomy_dashboard(
    ledger_limit: int = Query(default=50, ge=1, le=500),
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    ledger = get_autonomy_ledger()
    verification = ledger.verify_chain()
    if not verification.get("valid", False):
        raise HTTPException(
            status_code=409,
            detail={
                "error": "LEDGER_TAMPER_DETECTED",
                "verification": verification,
            },
        )
    dashboard = ledger.get_dashboard(ledger_limit=ledger_limit)
    dashboard["verification"] = verification
    return dashboard


@router.get("/system/autonomy/ledger/verify")
async def verify_autonomy_ledger(
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    return get_autonomy_ledger().verify_chain()


@router.post("/system/autonomy/reset")
async def reset_autonomy_category(
    category: str = Query(default="all", max_length=64),
    level: int = Query(default=1, ge=0, le=3),
    auth: Any = Depends(require_scope("desktop", "admin")),
) -> Dict[str, Any]:
    if level > 1:
        raise HTTPException(status_code=403, detail="Direct reset above L1 is forbidden; autonomy must be earned via verified outcomes")
    app_mod = _app_mod()
    return get_autonomy_ledger().reset_category(category, level=level, account_id=str(app_mod._account_id(auth)))


@router.post("/system/autonomy/graduate")
async def graduate_autonomy_category(
    category: str = Query(..., min_length=1, max_length=64),
    auth: Any = Depends(require_scope("desktop", "admin")),
) -> Dict[str, Any]:
    return get_autonomy_ledger().graduate_category(category, actor=_actor_name(auth))


@router.post("/system/autonomy/outcomes")
async def record_autonomy_outcome(
    payload: OutcomeRequest,
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    import os

    if os.environ.get("SUNDAY_ALLOW_CLIENT_AUTONOMY_OUTCOMES", "0") != "1":
        raise HTTPException(
            status_code=403,
            detail="Client-submitted autonomy outcomes are untrusted; outcomes must be derived server-side",
        )
    app_mod = _app_mod()
    ledger = get_autonomy_ledger()
    rec = VerifiedOutcomeRecord(
        category=payload.category,
        verification_passed=payload.verification_passed,
        tool_id=payload.tool_id,
        task_id=payload.task_id,
        invocation_id=payload.invocation_id,
        consequential=payload.consequential,
        approval_outcome=payload.approval_outcome,
        replan_triggered=payload.replan_triggered,
        duplicate_side_effect=payload.duplicate_side_effect,
        evidence=payload.evidence,
    )
    return ledger.record_outcome(rec, account_id=str(app_mod._account_id(auth)))


@router.post("/system/autonomy/{category}/demote")
async def demote_autonomy_category(
    category: str,
    payload: DemoteRequest,
    auth: Any = Depends(require_scope("desktop", "admin")),
) -> Dict[str, Any]:
    ledger = get_autonomy_ledger()
    target = AutonomyLevel(payload.target_level) if payload.target_level is not None else None
    return ledger.demote_category(
        category,
        target_level=target,
        actor=_actor_name(auth),
        reason=payload.reason,
    )


@router.post("/system/autonomy/kill-switch")
async def trigger_autonomy_kill_switch(
    payload: KillSwitchAutonomyRequest,
    auth: Any = Depends(require_scope("desktop", "admin")),
) -> Dict[str, Any]:
    ledger = get_autonomy_ledger()
    return ledger.kill_switch(actor=_actor_name(auth), reason=payload.reason)


@router.get("/system/autonomy/export")
async def export_autonomy_qualification(
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    return get_autonomy_ledger().export_qualification()


@router.get("/system/chains/{task_id}/export")
async def export_verified_execution_chain(
    task_id: str,
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    app_mod = _app_mod()
    acct = str(app_mod._account_id(auth))
    chain_doc = get_execution_chain_ledger().export_chain(task_id, account_id=acct)
    if not chain_doc.get("events"):
        raise HTTPException(status_code=404, detail=f"Execution chain for task '{task_id}' not found")
    return {
        "export": chain_doc,
        "verification": verify_chain_export(chain_doc),
    }


@router.get("/audit/chain/{correlation_id}")
async def export_chain_by_correlation(
    correlation_id: str,
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    app_mod = _app_mod()
    acct = str(app_mod._account_id(auth))
    ledger = get_execution_chain_ledger()
    from contextlib import closing
    from sunday.autonomy._chain_utils import connect_wal
    with closing(connect_wal(ledger.db_path)) as conn:
        row = conn.execute(
            "SELECT task_id FROM execution_chain_events WHERE correlation_id = ? AND account_id = ? LIMIT 1",
            (correlation_id.strip(), acct),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail=f"Execution chain for correlation_id '{correlation_id}' not found")
    chain_doc = ledger.export_chain(str(row["task_id"]), account_id=acct)
    return {
        "export": chain_doc,
        "verification": verify_chain_export(chain_doc),
    }


@router.post("/system/chains/run-s14")
async def execute_s14_chain_scenario(
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    app_mod = _app_mod()
    return run_s14_cross_verified(account_id=str(app_mod._account_id(auth)))


@router.get("/system/calibration")
async def get_calibration_report(
    num_bins: int = Query(default=5, ge=2, le=20),
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    return get_competence_model().calibration_report(num_bins=num_bins)


@router.post("/system/calibration/evaluate")
async def evaluate_calibration_gate(
    payload: CalibrationEvalRequest,
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    return get_competence_model().evaluate_escalation(
        payload.task_class,
        local_eligible=payload.local_eligible,
        cloud_confidence=payload.cloud_confidence,
        privacy_sensitive=payload.privacy_sensitive,
        local_threshold=payload.local_threshold,
    )


@router.post("/system/calibration/observations")
async def record_calibration_observation(
    payload: CalibrationObservationRequest,
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    raise HTTPException(
        status_code=403,
        detail="Client-submitted calibration observations cannot train B1 competence; use server-verified execution events",
    )


@router.post("/system/calibration/run-s18")
async def execute_s18_calibration_scenario(
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    return run_s18_calibration()


@router.post("/system/shadow-run")
async def execute_shadow_run(
    payload: ShadowRunRequest,
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    app_mod = _app_mod()
    return get_shadow_runner().run_shadow(
        task_class=payload.task_class,
        steps=payload.steps,
        base_dir=payload.base_dir,
        account_id=str(app_mod._account_id(auth)),
        shadow_id=payload.shadow_id,
    )


@router.get("/system/shadow-runs")
async def list_shadow_runs(
    limit: int = Query(default=30, ge=1, le=200),
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    return get_shadow_runner().get_accuracy_report(limit=limit)


@router.get("/system/shadow-runs/{shadow_id}")
async def get_shadow_run(
    shadow_id: str,
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    app_mod = _app_mod()
    item = get_shadow_runner().get_run(shadow_id, account_id=str(app_mod._account_id(auth)))
    if item is None:
        raise HTTPException(status_code=404, detail=f"Shadow run '{shadow_id}' not found")
    return item


@router.post("/system/shadow-runs/{shadow_id}/actual")
async def record_shadow_actual_outcome(
    shadow_id: str,
    payload: ShadowActualRequest,
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    app_mod = _app_mod()
    try:
        res = get_shadow_runner().record_actual(
            shadow_id,
            account_id=str(app_mod._account_id(auth)),
            actual_created=payload.actual_created,
            actual_modified=payload.actual_modified,
            actual_deleted=payload.actual_deleted,
            verification_passed=payload.verification_passed,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if "error" in res:
        raise HTTPException(status_code=404, detail=res["error"])
    return res
