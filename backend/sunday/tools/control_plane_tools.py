"""Unified natural-language control-plane tools for PC Worker, Modes, Models, Tasks, Scheduler, Skills, Channels, Coding & Voice."""

from __future__ import annotations

import importlib
import logging
from types import SimpleNamespace
from typing import Any, Dict, List, Literal, Optional
from uuid import NAMESPACE_URL, UUID, uuid5

from pydantic import BaseModel, ConfigDict, Field

from sunday.tools.contracts import (
    ExecutionLocation,
    IdempotencyBehavior,
    OfflineBehavior,
    SideEffectClass,
    ToolContext,
    ToolContract,
    ToolError,
)
from sunday.tools.registry import ToolRegistry
from sunday.api import runtime

logger = logging.getLogger(__name__)


def _account_uuid(ctx: ToolContext) -> UUID:
    raw = (ctx.account_id or "").strip()
    try:
        return UUID(raw)
    except ValueError:
        return uuid5(NAMESPACE_URL, f"sunday-account:{raw or 'default'}")


def _owner_auth_stub(ctx: ToolContext) -> Any:
    return SimpleNamespace(id=ctx.owner_id or ctx.account_id, name="chat-owner", scope="desktop")


# ---------------------------------------------------------------------------
# PC Worker Tools (pc_worker.*)
# ---------------------------------------------------------------------------


class _EmptyInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _PcWorkerListOutput(BaseModel):
    devices: List[Dict[str, Any]]
    total: int
    online_count: int


class _PcWorkerRefreshOutput(BaseModel):
    refreshed_connections: int


class _PcWorkerPairingOutput(BaseModel):
    challenge_id: str
    challenge: str
    expires_at: str


class _PcWorkerDeviceInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    device: str = Field(..., min_length=1, max_length=255)


class _PcWorkerRotateOutput(BaseModel):
    device_id: str
    credential: str
    credential_epoch: int


class _PcWorkerRevokeOutput(BaseModel):
    revoked: bool
    device_id: str


async def _resolve_pc_worker_device(account_id: UUID, hint: str) -> Dict[str, Any]:
    repo = runtime.get_device_repository()
    devices = await repo.list_devices_detailed(account_id)
    q = hint.strip().lower()
    for d in devices:
        if str(d["id"]).lower() == q or str(d.get("name", "")).lower() == q:
            return d
    names = ", ".join(d["name"] for d in devices) or "none"
    raise ToolError("not_found", f"PC Worker device '{hint}' not found. Registered: {names}", retryable=False)


async def _handle_pc_worker_list(_data: _EmptyInput, ctx: ToolContext) -> Dict[str, Any]:
    acct = _account_uuid(ctx)
    devices = await runtime.get_device_repository().list_devices_detailed(acct)
    async with runtime._device_connections_lock:
        online_ids = {str(k) for k in runtime._device_connections.keys()}
    for d in devices:
        if not d.get("revoked") and str(d["id"]) in online_ids:
            d["online"] = True
    return {
        "devices": devices,
        "total": len(devices),
        "online_count": sum(1 for d in devices if not d.get("revoked") and d.get("online")),
    }


async def _handle_pc_worker_refresh(_data: _EmptyInput, ctx: ToolContext) -> Dict[str, Any]:
    acct = _account_uuid(ctx)
    devices = await runtime.get_device_repository().list_devices(acct)
    dev_ids = {UUID(str(d.id)) for d in devices}
    async with runtime._device_connections_lock:
        sockets = [ws for uid, ws in runtime._device_connections.items() if uid in dev_ids]
    sent = 0
    for ws in sockets:
        try:
            await ws.send_json({"message_type": "device.refresh_capabilities"})
            sent += 1
        except (RuntimeError, OSError, ConnectionError) as exc:
            logger.debug("Worker capability refresh send skipped: %s", exc)
    return {"refreshed_connections": sent}


async def _handle_pc_worker_pairing(_data: _EmptyInput, ctx: ToolContext) -> Dict[str, Any]:
    cid, secret, exp = await runtime.get_device_repository().create_challenge(_account_uuid(ctx))
    return {"challenge_id": str(cid), "challenge": secret, "expires_at": exp.isoformat()}


async def _handle_pc_worker_rotate(data: _PcWorkerDeviceInput, ctx: ToolContext) -> Dict[str, Any]:
    acct = _account_uuid(ctx)
    dev = await _resolve_pc_worker_device(acct, data.device)
    uid = UUID(dev["id"])
    updated, cred = await runtime.get_device_repository().rotate_credential(acct, uid)
    async with runtime._device_connections_lock:
        ws = runtime._device_connections.pop(uid, None)
    if ws is not None:
        try:
            await ws.close(code=1008, reason="Credential rotated via chat")
        except (RuntimeError, OSError, ConnectionError) as exc:
            logger.debug("Worker socket close on credential rotate skipped: %s", exc)
    return {"device_id": str(updated.id), "credential": cred, "credential_epoch": int(updated.credential_epoch)}


async def _handle_pc_worker_revoke(data: _PcWorkerDeviceInput, ctx: ToolContext) -> Dict[str, Any]:
    acct = _account_uuid(ctx)
    dev = await _resolve_pc_worker_device(acct, data.device)
    uid = UUID(dev["id"])
    await runtime.get_device_repository().revoke(acct, uid)
    async with runtime._device_connections_lock:
        ws = runtime._device_connections.pop(uid, None)
    if ws is not None:
        try:
            await ws.close(code=1008, reason="Device revoked via chat")
        except (RuntimeError, OSError, ConnectionError) as exc:
            logger.debug("Worker socket close on revoke skipped: %s", exc)
    return {"revoked": True, "device_id": str(uid)}


# ---------------------------------------------------------------------------
# System Modes, Autonomy, Offline Lock, Models, Tasks & Approvals (control.*)
# ---------------------------------------------------------------------------


class _SystemStatusOutput(BaseModel):
    operating_mode: str
    autonomy_mode: str
    offline_lock: str
    active_provider: Optional[str] = None
    active_model: Optional[str] = None
    tasks: Dict[str, Any] = Field(default_factory=dict)


class _SetModeInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["local", "online", "auto"]


class _SetAutonomyInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    autonomy_mode: Literal["restricted", "full_autonomy"]


class _SetOfflineLockInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    offline_lock: Literal["locked", "unlocked"]
    reason: str = Field(default="Operator chat command", max_length=255)


class _ModeChangeOutput(BaseModel):
    mode: str
    autonomy_mode: str
    offline_lock: str


class _ListModelsOutput(BaseModel):
    active_provider: Optional[str] = None
    active_model: Optional[str] = None
    models: List[Dict[str, Any]]


class _SetModelInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    provider: str = Field(..., min_length=1, max_length=64)
    model: Optional[str] = Field(default=None, max_length=128)


class _SetModelOutput(BaseModel):
    provider: str
    model: Optional[str] = None


class _ListTasksInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    status: Optional[str] = Field(default=None, max_length=32)
    limit: int = Field(default=20, ge=1, le=100)


class _ListTasksOutput(BaseModel):
    tasks: List[Dict[str, Any]]
    total: int


class _ManageTaskInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    task_id: str = Field(..., min_length=1, max_length=64)
    action: Literal["cancel", "pause", "resume"]


class _ManageTaskOutput(BaseModel):
    task_id: str
    action: str
    ok: bool


class _ListApprovalsOutput(BaseModel):
    approvals: List[Dict[str, Any]]
    total: int


async def _handle_get_system_status(_data: _EmptyInput, _ctx: ToolContext) -> Dict[str, Any]:
    gw = runtime.get_model_gateway()
    prefs = getattr(gw, "preferences", None)
    oc = runtime.get_orchestrator()
    summary = {"total": 0, "running": 0}
    try:
        tasks = (
            await oc.task_manager.list_tasks(limit=200)
            if hasattr(oc.task_manager, "list_tasks")
            else (await oc.task_manager.list())[:200]
        )
        summary = {
            "total": len(tasks),
            "running": sum(1 for t in tasks if str(getattr(t, "status", "")).lower() in {"running", "queued", "planning"}),
        }
    except (RuntimeError, OSError, ValueError) as exc:
        logger.warning("Failed to list tasks for system status: %s", exc)
    return {
        "operating_mode": str(getattr(runtime.settings, "operating_mode", "local")),
        "autonomy_mode": str(getattr(runtime.settings, "autonomy_mode", "restricted")),
        "offline_lock": str(getattr(runtime.settings, "offline_lock", "unlocked")),
        "active_provider": getattr(prefs, "preferred_provider", None),
        "active_model": getattr(prefs, "preferred_model", None),
        "tasks": summary,
    }


async def _handle_set_mode(data: _SetModeInput, ctx: ToolContext) -> Dict[str, Any]:
    sys_modes = importlib.import_module("sunday.api.routers.system_modes")
    res = await sys_modes.put_modes({"mode": data.mode}, _owner_auth_stub(ctx))
    return {
        "mode": str(res.get("mode", data.mode)),
        "autonomy_mode": str(res.get("autonomy_mode", "restricted")),
        "offline_lock": str(res.get("offline_lock", "unlocked")),
    }


async def _handle_set_autonomy(data: _SetAutonomyInput, ctx: ToolContext) -> Dict[str, Any]:
    sys_modes = importlib.import_module("sunday.api.routers.system_modes")
    res = await sys_modes.put_modes({"autonomy_mode": data.autonomy_mode}, _owner_auth_stub(ctx))
    return {
        "mode": str(res.get("mode", "local")),
        "autonomy_mode": str(res.get("autonomy_mode", data.autonomy_mode)),
        "offline_lock": str(res.get("offline_lock", "unlocked")),
    }


async def _handle_set_offline_lock(data: _SetOfflineLockInput, ctx: ToolContext) -> Dict[str, Any]:
    sys_modes = importlib.import_module("sunday.api.routers.system_modes")
    res = await sys_modes.set_offline_lock(
        {"offline_lock": data.offline_lock, "reason": data.reason},
        _owner_auth_stub(ctx),
    )
    return {
        "mode": str(getattr(runtime.settings, "operating_mode", "local")),
        "autonomy_mode": str(getattr(runtime.settings, "autonomy_mode", "restricted")),
        "offline_lock": str(res.get("offline_lock", data.offline_lock)),
    }


async def _handle_list_models(_data: _EmptyInput, _ctx: ToolContext) -> Dict[str, Any]:
    gw = runtime.get_model_gateway()
    prefs = getattr(gw, "preferences", None)
    entries = gw.catalog.list_all() if hasattr(gw, "catalog") else []
    models = [
        {
            "id": e.id,
            "name": e.name,
            "provider": e.provider,
            "is_local": bool(getattr(e, "is_local", False)),
            "enabled": bool(getattr(e, "enabled", True)),
        }
        for e in entries
    ]
    return {
        "active_provider": getattr(prefs, "preferred_provider", None),
        "active_model": getattr(prefs, "preferred_model", None),
        "models": models,
    }


async def _handle_set_model(data: _SetModelInput, _ctx: ToolContext) -> Dict[str, Any]:
    gw = runtime.get_model_gateway()
    gw.preferences.preferred_provider = data.provider
    if data.model:
        gw.preferences.preferred_model = data.model
    return {"provider": data.provider, "model": gw.preferences.preferred_model}


async def _handle_list_tasks(data: _ListTasksInput, ctx: ToolContext) -> Dict[str, Any]:
    oc = runtime.get_orchestrator()
    tasks = (
        await oc.task_manager.list_tasks(limit=data.limit)
        if hasattr(oc.task_manager, "list_tasks")
        else (await oc.task_manager.list())[: data.limit]
    )
    out = []
    for t in tasks:
        st = str(getattr(t, "status", ""))
        if data.status and st.lower() != data.status.lower():
            continue
        out.append(
            {
                "id": str(getattr(t, "id", "")),
                "user_request": str(getattr(t, "user_request", ""))[:200],
                "status": st,
                "task_type": str(getattr(t, "task_type", "")),
            }
        )
    return {"tasks": out, "total": len(out)}


async def _handle_manage_task(data: _ManageTaskInput, _ctx: ToolContext) -> Dict[str, Any]:
    tm = runtime.get_orchestrator().task_manager
    tid = UUID(data.task_id)
    if data.action == "cancel":
        await tm.cancel_task(tid)
    elif data.action == "pause":
        await tm.pause_task(tid)
    elif data.action == "resume":
        await tm.resume_task(tid)
    return {"task_id": str(tid), "action": data.action, "ok": True}


async def _handle_list_approvals(_data: _EmptyInput, ctx: ToolContext) -> Dict[str, Any]:
    store = runtime.get_tool_executor().approval_store
    pending = store.list_pending(owner_id=ctx.owner_id)
    return {
        "approvals": [
            {
                "approval_id": str(a.approval_id),
                "task_id": str(a.task_id),
                "tool_id": a.tool_id,
                "reason": a.reason,
                "status": a.status.value,
            }
            for a in pending
        ],
        "total": len(pending),
    }


# ---------------------------------------------------------------------------
# Scheduler, Skills, Channels, Coding & Voice Tools
# ---------------------------------------------------------------------------


class _CreateScheduleInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(..., min_length=1, max_length=120)
    user_request: str = Field(..., min_length=1, max_length=2000)
    trigger_type: Literal["cron", "interval", "one_shot"] = "interval"
    cron_expression: Optional[str] = Field(default=None, max_length=128)
    interval_seconds: Optional[int] = Field(default=3600, ge=60)
    run_at: Optional[str] = Field(default=None, max_length=64)


class _ManageScheduleInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    schedule: str = Field(..., min_length=1, max_length=128)
    action: Literal["pause", "resume", "delete"]


class _ManageSkillInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    skill_id: str = Field(..., min_length=1, max_length=128)
    action: Literal["enable", "disable", "approve"]


class _SendChannelMessageInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    channel_id: str = Field(..., min_length=1, max_length=64)
    chat_id: str = Field(..., min_length=1, max_length=256)
    text: str = Field(..., min_length=1, max_length=8000)


class _CreateWorkspaceInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(..., min_length=1, max_length=120)
    repo_path: str = Field(..., min_length=1, max_length=512)
    use_worktrees: bool = True


class _GenericDictOutput(BaseModel):
    model_config = ConfigDict(extra="allow")


async def _handle_create_schedule(data: _CreateScheduleInput, ctx: ToolContext) -> Dict[str, Any]:
    from sunday.automation.models import ScheduleCreate

    acct = str(_account_uuid(ctx))
    svc = runtime.get_scheduler_service()
    payload = ScheduleCreate(
        name=data.name,
        user_request=data.user_request,
        trigger_type=data.trigger_type,
        cron_expression=data.cron_expression,
        interval_seconds=data.interval_seconds if data.trigger_type == "interval" else None,
        run_at=data.run_at,
    )
    rec = await svc.create_schedule(account_id=acct, owner_id=acct, payload=payload)
    return rec.model_dump(mode="json")


async def _handle_manage_schedule(data: _ManageScheduleInput, ctx: ToolContext) -> Dict[str, Any]:
    acct = str(_account_uuid(ctx))
    svc = runtime.get_scheduler_service()
    rows = await svc.repo.list_schedules(acct)
    q = data.schedule.strip().lower()
    match = next((r for r in rows if str(r.id).lower() == q or str(r.name).lower() == q), None)
    if match is None:
        raise ToolError("not_found", f"Schedule '{data.schedule}' not found.", retryable=False)
    sid = str(match.id)
    if data.action == "pause":
        rec = await svc.pause_schedule(acct, sid)
    elif data.action == "resume":
        rec = await svc.resume_schedule(acct, sid)
    else:
        rec = await svc.cancel_schedule(acct, sid)
    return rec.model_dump(mode="json") if rec is not None else {"schedule_id": sid, "action": data.action}


async def _handle_manage_skill(data: _ManageSkillInput, ctx: ToolContext) -> Dict[str, Any]:
    acct = str(_account_uuid(ctx))
    svc = runtime.get_skill_service()
    if data.action == "approve":
        rec = await svc.approve_skill(acct, data.skill_id)
    elif data.action == "enable":
        rec = await svc.enable_skill(acct, data.skill_id)
    else:
        rec = await svc.disable_skill(acct, data.skill_id)
    if rec is None:
        raise ToolError("not_found", f"Skill '{data.skill_id}' not found.", retryable=False)
    return rec.model_dump(mode="json")


async def _handle_list_channels(_data: _EmptyInput, _ctx: ToolContext) -> Dict[str, Any]:
    from sunday.channels import get_channel_gateway

    channels = get_channel_gateway().list_channels()
    return {"channels": channels, "total": len(channels)}


async def _handle_send_channel_message(data: _SendChannelMessageInput, _ctx: ToolContext) -> Dict[str, Any]:
    from sunday.channels import get_channel_gateway

    return get_channel_gateway().send_outbound(
        data.channel_id,
        data.chat_id,
        data.text,
        require_delivery_target=True,
    )


async def _handle_list_workspaces(_data: _EmptyInput, ctx: ToolContext) -> Dict[str, Any]:
    from sunday.coding_orchestrator import get_coding_orchestrator

    orch = get_coding_orchestrator()
    return {
        "workspaces": orch.list_workspaces(account_id=ctx.account_id),
        "clis": [c.to_dict() for c in orch.detect_installed_clis()],
    }


async def _handle_create_workspace(data: _CreateWorkspaceInput, ctx: ToolContext) -> Dict[str, Any]:
    from sunday.coding_orchestrator import get_coding_orchestrator

    ws = get_coding_orchestrator().create_workspace(
        name=data.name,
        repo_path=data.repo_path,
        account_id=ctx.account_id,
        use_worktrees=data.use_worktrees,
    )
    return {"workspace": ws.to_dict()}


async def _handle_voice_status(_data: _EmptyInput, _ctx: ToolContext) -> Dict[str, Any]:
    voice_router = importlib.import_module("sunday.api.routers.voice")
    return await voice_router.voice_status()


class _StreamDeviceInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    device: Optional[str] = Field(
        default=None,
        max_length=255,
        description="Optional PC worker device name or ID; defaults to the online paired PC.",
    )


async def _resolve_stream_target_device(account_id: UUID, device_hint: Optional[str]) -> Dict[str, Any]:
    if device_hint:
        dev = await _resolve_pc_worker_device(account_id, device_hint)
        if dev.get("revoked"):
            raise ToolError("not_found", f"PC Worker device '{device_hint}' is revoked.", retryable=False)
        return dev

    devices = await runtime.get_device_repository().list_devices_detailed(account_id)
    async with runtime._device_connections_lock:
        online_ids = {str(k) for k in runtime._device_connections.keys()}
    for d in devices:
        if not d.get("revoked") and (str(d["id"]) in online_ids or d.get("online")):
            return d
    raise ToolError(
        "not_found",
        "No online paired PC worker is connected for live streaming.",
        retryable=False,
    )


async def _handle_stream_status(data: _StreamDeviceInput, ctx: ToolContext) -> Dict[str, Any]:
    from fastapi import HTTPException
    from sunday.api.routers.stream import _build_ice_config, proxy_stream_signal_for_account

    acct = _account_uuid(ctx)
    dev = await _resolve_stream_target_device(acct, data.device)
    dev_id = str(dev["id"])
    try:
        st = await proxy_stream_signal_for_account(acct, dev_id, "status", {}, allow_when_locked=False)
    except HTTPException as exc:
        raise ToolError("stream_error", str(exc.detail), retryable=exc.status_code >= 500) from exc
    ice_cfg = _build_ice_config(dev_id)
    return {
        "device_id": dev_id,
        "device_name": dev.get("name", "PC"),
        "running": True,
        "viewing": bool(st.get("viewing", False)),
        "connections": int(st.get("connections", 0) or 0),
        "hevc_supported": bool(st.get("hevcSupported", False)),
        "codecs": list(st.get("codecs") or []),
        "displays": list(st.get("displays") or []),
        "sessions": list(st.get("sessions") or []),
        "turn_enabled": bool(ice_cfg["turnEnabled"]),
    }


async def _handle_stream_start(data: _StreamDeviceInput, ctx: ToolContext) -> Dict[str, Any]:
    from fastapi import HTTPException
    from sunday.api.routers.stream import _build_ice_config, proxy_stream_signal_for_account

    acct = _account_uuid(ctx)
    dev = await _resolve_stream_target_device(acct, data.device)
    dev_id = str(dev["id"])
    try:
        st = await proxy_stream_signal_for_account(acct, dev_id, "status", {}, allow_when_locked=False)
    except HTTPException as exc:
        raise ToolError("stream_error", str(exc.detail), retryable=exc.status_code >= 500) from exc
    ice_cfg = _build_ice_config(dev_id)
    return {
        "started": True,
        "device_id": dev_id,
        "device_name": dev.get("name", "PC"),
        "viewing": bool(st.get("viewing", False)),
        "connections": int(st.get("connections", 0) or 0),
        "hevc_supported": bool(st.get("hevcSupported", False)),
        "codecs": list(st.get("codecs") or []),
        "displays": list(st.get("displays") or []),
        "turn_enabled": bool(ice_cfg["turnEnabled"]),
        "instructions": "SundayStream host is ready. Open Live View in Sunday Mobile or Desktop to watch.",
    }


async def _handle_stream_stop(data: _StreamDeviceInput, ctx: ToolContext) -> Dict[str, Any]:
    from fastapi import HTTPException
    from sunday.api.routers.stream import proxy_stream_signal_for_account

    acct = _account_uuid(ctx)
    dev = await _resolve_stream_target_device(acct, data.device)
    dev_id = str(dev["id"])
    try:
        await proxy_stream_signal_for_account(acct, dev_id, "stop", {}, allow_when_locked=False)
    except HTTPException as exc:
        raise ToolError("stream_error", str(exc.detail), retryable=exc.status_code >= 500) from exc
    return {
        "stopped": True,
        "device_id": dev_id,
        "device_name": dev.get("name", "PC"),
    }


def register_control_plane_tools(registry: ToolRegistry) -> None:
    """Register unified natural-language control tools for all Sunday subsystems."""
    # PC Worker
    registry.register(
        ToolContract(
            tool_id="pc_worker.list_devices",
            version="1",
            name="List Paired PC Worker Devices",
            description="List paired PC Worker devices, online status, and capabilities.",
            input_model=_EmptyInput,
            output_model=_PcWorkerListOutput,
            side_effect_class=SideEffectClass.NONE,
            execution_location=ExecutionLocation.CLOUD,
            handler=_handle_pc_worker_list,
        )
    )
    registry.register(
        ToolContract(
            tool_id="pc_worker.refresh",
            version="1",
            name="Refresh PC Worker Capabilities",
            description="Request live capability refresh from connected PC Worker devices.",
            input_model=_EmptyInput,
            output_model=_PcWorkerRefreshOutput,
            side_effect_class=SideEffectClass.NONE,
            execution_location=ExecutionLocation.CLOUD,
            handler=_handle_pc_worker_refresh,
        )
    )
    registry.register(
        ToolContract(
            tool_id="pc_worker.generate_pairing_code",
            version="1",
            name="Generate PC Worker Pairing Code",
            description="Generate a 5-minute pairing challenge for a new PC Worker device.",
            input_model=_EmptyInput,
            output_model=_PcWorkerPairingOutput,
            side_effect_class=SideEffectClass.REVERSIBLE,
            execution_location=ExecutionLocation.CLOUD,
            handler=_handle_pc_worker_pairing,
        )
    )
    registry.register(
        ToolContract(
            tool_id="pc_worker.rotate_credential",
            version="1",
            name="Rotate PC Worker Credential",
            description="Rotate the device credential for a paired PC Worker.",
            input_model=_PcWorkerDeviceInput,
            output_model=_PcWorkerRotateOutput,
            side_effect_class=SideEffectClass.REVERSIBLE,
            execution_location=ExecutionLocation.CLOUD,
            handler=_handle_pc_worker_rotate,
        )
    )
    registry.register(
        ToolContract(
            tool_id="pc_worker.revoke_device",
            version="1",
            name="Revoke PC Worker Device",
            description="Permanently revoke a paired PC Worker device.",
            input_model=_PcWorkerDeviceInput,
            output_model=_PcWorkerRevokeOutput,
            side_effect_class=SideEffectClass.DESTRUCTIVE,
            execution_location=ExecutionLocation.CLOUD,
            requires_explicit_approval=True,
            handler=_handle_pc_worker_revoke,
        )
    )

    # Control: Modes, Autonomy, Offline Lock, Models, Tasks, Approvals
    registry.register(
        ToolContract(
            tool_id="control.get_system_status",
            version="1",
            name="Get Sunday System Status",
            description="Get current operating mode, autonomy mode, offline lock, active model, and task counts.",
            input_model=_EmptyInput,
            output_model=_SystemStatusOutput,
            side_effect_class=SideEffectClass.NONE,
            execution_location=ExecutionLocation.CLOUD,
            handler=_handle_get_system_status,
        )
    )
    registry.register(
        ToolContract(
            tool_id="control.set_mode",
            version="1",
            name="Set Operating Mode",
            description="Switch Sunday operating mode between local, online, and auto.",
            input_model=_SetModeInput,
            output_model=_ModeChangeOutput,
            side_effect_class=SideEffectClass.REVERSIBLE,
            execution_location=ExecutionLocation.CLOUD,
            handler=_handle_set_mode,
        )
    )
    registry.register(
        ToolContract(
            tool_id="control.set_autonomy_mode",
            version="1",
            name="Set Autonomy Mode",
            description="Switch Sunday autonomy mode between restricted and full_autonomy.",
            input_model=_SetAutonomyInput,
            output_model=_ModeChangeOutput,
            side_effect_class=SideEffectClass.EXTERNAL_MUTATING,
            execution_location=ExecutionLocation.CLOUD,
            handler=_handle_set_autonomy,
        )
    )
    registry.register(
        ToolContract(
            tool_id="control.set_offline_lock",
            version="1",
            name="Set Offline Lock",
            description="Lock or unlock Offline Lock (blocks cloud egress when locked).",
            input_model=_SetOfflineLockInput,
            output_model=_ModeChangeOutput,
            side_effect_class=SideEffectClass.EXTERNAL_MUTATING,
            execution_location=ExecutionLocation.CLOUD,
            handler=_handle_set_offline_lock,
        )
    )
    registry.register(
        ToolContract(
            tool_id="control.list_models",
            version="1",
            name="List Configured Models",
            description="List configured LLM providers, models, and current active model.",
            input_model=_EmptyInput,
            output_model=_ListModelsOutput,
            side_effect_class=SideEffectClass.NONE,
            execution_location=ExecutionLocation.CLOUD,
            handler=_handle_list_models,
        )
    )
    registry.register(
        ToolContract(
            tool_id="control.set_model",
            version="1",
            name="Select Active LLM Provider/Model",
            description="Switch the active LLM provider and optional model in ModelGateway.",
            input_model=_SetModelInput,
            output_model=_SetModelOutput,
            side_effect_class=SideEffectClass.REVERSIBLE,
            execution_location=ExecutionLocation.CLOUD,
            handler=_handle_set_model,
        )
    )
    registry.register(
        ToolContract(
            tool_id="control.list_tasks",
            version="1",
            name="List Sunday Tasks",
            description="List recent and active Sunday tasks.",
            input_model=_ListTasksInput,
            output_model=_ListTasksOutput,
            side_effect_class=SideEffectClass.NONE,
            execution_location=ExecutionLocation.CLOUD,
            handler=_handle_list_tasks,
        )
    )
    registry.register(
        ToolContract(
            tool_id="control.manage_task",
            version="1",
            name="Manage Sunday Task",
            description="Cancel, pause, or resume a Sunday task by task_id.",
            input_model=_ManageTaskInput,
            output_model=_ManageTaskOutput,
            side_effect_class=SideEffectClass.REVERSIBLE,
            execution_location=ExecutionLocation.CLOUD,
            handler=_handle_manage_task,
        )
    )
    registry.register(
        ToolContract(
            tool_id="control.list_approvals",
            version="1",
            name="List Pending Approvals",
            description="List pending hash-bound human approvals waiting for decision.",
            input_model=_EmptyInput,
            output_model=_ListApprovalsOutput,
            side_effect_class=SideEffectClass.NONE,
            execution_location=ExecutionLocation.CLOUD,
            handler=_handle_list_approvals,
        )
    )

    # Scheduler, Skills, Channels, Coding, Voice
    registry.register(
        ToolContract(
            tool_id="scheduler.create_schedule",
            version="1",
            name="Create Scheduled Task",
            description="Create a recurring cron/interval or one-shot scheduled Sunday task.",
            input_model=_CreateScheduleInput,
            output_model=_GenericDictOutput,
            side_effect_class=SideEffectClass.REVERSIBLE,
            execution_location=ExecutionLocation.CLOUD,
            handler=_handle_create_schedule,
        )
    )
    registry.register(
        ToolContract(
            tool_id="scheduler.manage_schedule",
            version="1",
            name="Manage Scheduled Task",
            description="Pause, resume, or delete a scheduled task by name or ID.",
            input_model=_ManageScheduleInput,
            output_model=_GenericDictOutput,
            side_effect_class=SideEffectClass.REVERSIBLE,
            execution_location=ExecutionLocation.CLOUD,
            handler=_handle_manage_schedule,
        )
    )
    registry.register(
        ToolContract(
            tool_id="skills.manage_skill",
            version="1",
            name="Manage Sunday Skill",
            description="Enable, disable, or approve a registered Sunday skill.",
            input_model=_ManageSkillInput,
            output_model=_GenericDictOutput,
            side_effect_class=SideEffectClass.REVERSIBLE,
            execution_location=ExecutionLocation.CLOUD,
            handler=_handle_manage_skill,
        )
    )
    registry.register(
        ToolContract(
            tool_id="channels.list_channels",
            version="1",
            name="List Messaging Channels",
            description="List Telegram, Discord, Slack, WhatsApp, and webhook channel status.",
            input_model=_EmptyInput,
            output_model=_GenericDictOutput,
            side_effect_class=SideEffectClass.NONE,
            execution_location=ExecutionLocation.CLOUD,
            handler=_handle_list_channels,
        )
    )
    registry.register(
        ToolContract(
            tool_id="channels.send_message",
            version="1",
            name="Send Messaging Channel Message",
            description="Send an outbound message via Telegram, Discord, Slack, or WhatsApp.",
            input_model=_SendChannelMessageInput,
            output_model=_GenericDictOutput,
            side_effect_class=SideEffectClass.EXTERNAL_MUTATING,
            execution_location=ExecutionLocation.CLOUD,
            handler=_handle_send_channel_message,
        )
    )
    registry.register(
        ToolContract(
            tool_id="coding.list_workspaces",
            version="1",
            name="List Coding Workspaces",
            description="List coding orchestrator workspaces and installed coding CLIs.",
            input_model=_EmptyInput,
            output_model=_GenericDictOutput,
            side_effect_class=SideEffectClass.NONE,
            execution_location=ExecutionLocation.CLOUD,
            handler=_handle_list_workspaces,
        )
    )
    registry.register(
        ToolContract(
            tool_id="coding.create_workspace",
            version="1",
            name="Create Coding Workspace",
            description="Create a new Git worktree coding orchestrator workspace.",
            input_model=_CreateWorkspaceInput,
            output_model=_GenericDictOutput,
            side_effect_class=SideEffectClass.REVERSIBLE,
            execution_location=ExecutionLocation.CLOUD,
            handler=_handle_create_workspace,
        )
    )
    registry.register(
        ToolContract(
            tool_id="voice.get_status",
            version="1",
            name="Get Voice STT/TTS Status",
            description="Check Faster-Whisper STT and Kokoro TTS readiness.",
            input_model=_EmptyInput,
            output_model=_GenericDictOutput,
            side_effect_class=SideEffectClass.NONE,
            execution_location=ExecutionLocation.CLOUD,
            handler=_handle_voice_status,
        )
    )
    registry.register(
        ToolContract(
            tool_id="stream.status",
            version="1",
            name="Get SundayStream Live Status",
            description="Check SundayStream 120fps WebRTC host status, displays, codecs, active sessions, and TURN readiness for a paired PC.",
            input_model=_StreamDeviceInput,
            output_model=_GenericDictOutput,
            side_effect_class=SideEffectClass.NONE,
            idempotency=IdempotencyBehavior.IDEMPOTENT,
            execution_location=ExecutionLocation.CLOUD,
            handler=_handle_stream_status,
        )
    )
    registry.register(
        ToolContract(
            tool_id="stream.start",
            version="1",
            name="Start SundayStream Host",
            description="Start or warm up SundayStream 120fps WebRTC streaming on the paired Windows PC so Mobile or Desktop Live View can connect.",
            input_model=_StreamDeviceInput,
            output_model=_GenericDictOutput,
            side_effect_class=SideEffectClass.REVERSIBLE,
            idempotency=IdempotencyBehavior.IDEMPOTENT,
            execution_location=ExecutionLocation.CLOUD,
            handler=_handle_stream_start,
        )
    )
    registry.register(
        ToolContract(
            tool_id="stream.stop",
            version="1",
            name="Stop SundayStream Host",
            description="Stop the active SundayStream 120fps WebRTC sidecar and close live viewing sessions on the paired Windows PC.",
            input_model=_StreamDeviceInput,
            output_model=_GenericDictOutput,
            side_effect_class=SideEffectClass.REVERSIBLE,
            idempotency=IdempotencyBehavior.IDEMPOTENT,
            execution_location=ExecutionLocation.CLOUD,
            handler=_handle_stream_stop,
        )
    )
