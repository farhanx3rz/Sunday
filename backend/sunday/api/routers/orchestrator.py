"""REST API routes for multi-agent coding CLI workspaces & Git worktree orchestration."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from sunday.coding_orchestrator import get_coding_orchestrator
from sunday.core.security import AuthenticationError, get_api_token, require_auth, validate_provisioning_request, verify_token

router = APIRouter(tags=["orchestrator"])


async def _orchestrator_auth(
    request: Request,
    authorization: Optional[str] = Header(None),
) -> Any:
    """Require authenticated token (supports dependency_overrides in tests)."""
    override = request.app.dependency_overrides.get(require_auth)
    if override is not None:
        val = override()
        if hasattr(val, "__await__"):
            return await val
        return val
    tok = await get_api_token(request, authorization)
    return await verify_token(request=request, token=tok)


class PaneSpecInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pane_id: Optional[str] = Field(default=None, max_length=64)
    title: str = Field(..., min_length=1, max_length=120)
    cli_id: str = Field(default="sunday_native", min_length=1, max_length=64)
    branch_name: Optional[str] = Field(default=None, max_length=80)
    custom_command: Optional[List[str]] = None


class CreateWorkspaceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(..., min_length=1, max_length=120)
    repo_path: str = Field(..., min_length=1, max_length=512)
    use_worktrees: bool = True
    panes: Optional[List[PaneSpecInput]] = None


class DispatchWorkspaceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: str = Field(..., min_length=1, max_length=128)
    prompt: str = Field(..., min_length=1, max_length=8000)
    target_pane_ids: Optional[List[str]] = None
    cli_override: Optional[str] = Field(default=None, max_length=64)
    wait: bool = False


def _account_name(auth: Any) -> str:
    if isinstance(auth, dict):
        return str(auth.get("account_id") or auth.get("sub") or auth.get("name") or "default")
    return str(
        getattr(auth, "account_id", None)
        or getattr(auth, "sub", None)
        or getattr(auth, "name", None)
        or getattr(auth, "id", None)
        or "default"
    )


def _require_workspace_owner(workspace_id: str, auth: Any) -> None:
    acct = _account_name(auth)
    orch = get_coding_orchestrator()
    if not orch.check_workspace_owner(workspace_id, acct):
        raise HTTPException(status_code=404, detail=f"Unknown workspace_id: {workspace_id}")


@router.get("/orchestrator/clis")
async def list_installed_clis(auth: Any = Depends(_orchestrator_auth)) -> Dict[str, Any]:
    from pathlib import Path

    cwd = Path.cwd().resolve()
    default_repo = cwd.parent if cwd.name.lower() == "backend" and cwd.parent.is_dir() else cwd
    return {
        "clis": [c.to_dict() for c in get_coding_orchestrator().detect_installed_clis()],
        "default_repo_path": str(default_repo),
    }


@router.get("/orchestrator/workspaces")
async def list_workspaces(auth: Any = Depends(_orchestrator_auth)) -> Dict[str, Any]:
    return {"workspaces": get_coding_orchestrator().list_workspaces(account_id=_account_name(auth))}


@router.post("/orchestrator/workspaces")
async def create_workspace(
    payload: CreateWorkspaceRequest,
    auth: Any = Depends(_orchestrator_auth),
) -> Dict[str, Any]:
    try:
        if payload.panes:
            for p in payload.panes:
                if p.custom_command:
                    raise HTTPException(status_code=403, detail="custom_command is disabled via REST API")
        ws = get_coding_orchestrator().create_workspace(
            name=payload.name,
            repo_path=payload.repo_path,
            account_id=_account_name(auth),
            panes_spec=[p.model_dump() for p in payload.panes] if payload.panes else None,
            use_worktrees=payload.use_worktrees,
        )
        return {"workspace": ws.to_dict()}
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/orchestrator/workspaces/{workspace_id}/dispatch")
async def dispatch_workspace(
    workspace_id: str,
    payload: DispatchWorkspaceRequest,
    auth: Any = Depends(_orchestrator_auth),
) -> Dict[str, Any]:
    _require_workspace_owner(workspace_id, auth)
    try:
        res = get_coding_orchestrator().dispatch(
            workspace_id=workspace_id,
            request_id=payload.request_id,
            prompt=payload.prompt,
            account_id=_account_name(auth),
            target_pane_ids=payload.target_pane_ids,
            cli_override=payload.cli_override,
            wait=payload.wait,
        )
        return res.to_dict()
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except Exception as exc:
        if "sandbox_unavailable" in str(exc):
            raise HTTPException(status_code=503, detail=str(exc))
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/orchestrator/workspaces/{workspace_id}/panes/{pane_id}/output")
async def get_pane_output(
    workspace_id: str,
    pane_id: str,
    auth: Any = Depends(_orchestrator_auth),
) -> Dict[str, Any]:
    _require_workspace_owner(workspace_id, auth)
    try:
        return get_coding_orchestrator().get_pane_output(workspace_id, pane_id, account_id=_account_name(auth))
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.post("/orchestrator/workspaces/{workspace_id}/panes/{pane_id}/stop")
async def stop_pane(
    workspace_id: str,
    pane_id: str,
    auth: Any = Depends(_orchestrator_auth),
) -> Dict[str, Any]:
    _require_workspace_owner(workspace_id, auth)
    try:
        return get_coding_orchestrator().stop_pane(workspace_id, pane_id, account_id=_account_name(auth))
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.delete("/orchestrator/workspaces/{workspace_id}")
async def delete_workspace(
    workspace_id: str,
    cleanup_worktrees: bool = True,
    force_dirty: bool = False,
    auth: Any = Depends(_orchestrator_auth),
) -> Dict[str, Any]:
    _require_workspace_owner(workspace_id, auth)
    removed = get_coding_orchestrator().delete_workspace(
        workspace_id,
        cleanup_worktrees=cleanup_worktrees,
        account_id=_account_name(auth),
        force_dirty=force_dirty,
    )
    if not removed:
        raise HTTPException(status_code=404, detail="Workspace not found")
    return {"deleted": True, "workspace_id": workspace_id}
