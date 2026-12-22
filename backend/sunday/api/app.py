"""FastAPI application for Sunday.

Core entrypoint, lifespan, middleware, WebSocket event bus, singleton factories,
and router registration. Domain endpoints live under ``sunday.api.routers``.

Authentication:
  All endpoints except /health require valid Bearer token authentication.
  WebSocket /events requires authentication via Authorization header or Sec-WebSocket-Protocol.
"""

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone
import json
import logging
import os
import subprocess
import sys
import threading
from typing import Any, Dict, List, Optional, Set
import uuid

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from sunday.core.config import secret_settings, settings, validate_production_config
from sunday.core.orchestrator import Orchestrator
from sunday.core.persistence import AsyncTaskManager, InMemoryTaskStore
from sunday.core.security import (
    AuthenticationError,
    SecurityConfig,
    generate_initial_token_async,
    is_allowed_ws_origin,
    pairing_manager,
    password_auth_manager,
    pin_rate_limiter,
    require_auth,
    require_scope,
    token_store,
    validate_provisioning_request,
    verify_ws_token,
)
from sunday.device_protocol.contracts import DeviceTaskEnvelope, DeviceTaskResult
from sunday.devices import DeviceService
from sunday.devices.repository import SqlDeviceRepository

logger = logging.getLogger("sunday.api")


class _QuietPollAccessFilter(logging.Filter):
    """Suppress repetitive 200 OK access-log entries from 250ms–450ms wake-orb polling."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
        except Exception:
            return True
        if "GET /voice/wake-events" in msg and (" 200" in msg or '" 200' in msg):
            return False
        return True


def _install_access_log_filter() -> None:
    access_logger = logging.getLogger("uvicorn.access")
    if not any(isinstance(f, _QuietPollAccessFilter) for f in access_logger.filters):
        access_logger.addFilter(_QuietPollAccessFilter())
    sunday_logger = logging.getLogger("sunday")
    sunday_logger.setLevel(logging.INFO)
    if not sunday_logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(levelname)s [%(name)s] %(message)s"))
        sunday_logger.addHandler(handler)
        sunday_logger.propagate = False


_install_access_log_filter()


def _auth_error_handler(request, exc: AuthenticationError):
    """Handle authentication errors by returning 401."""
    return JSONResponse(
        status_code=status.HTTP_401_UNAUTHORIZED,
        content={"detail": "Invalid or expired token"},
        headers={"WWW-Authenticate": "Bearer"},
    )


# Runtime singletons & shared connection registries
orchestrator: Orchestrator | None = None
_model_gateway = None
device_service = DeviceService()  # Retained only for legacy unit tests; API uses SQL authority.
_device_repository: SqlDeviceRepository | None = None
_kokoro_service = None
_tool_executor: Optional[Any] = None
_tool_executor_config: Optional[tuple[bool, str]] = None
_orchestrator_config: Optional[tuple[bool, str]] = None
_scheduler_service = None
_scheduler_session_factory = None
_skill_service = None
_skill_session_factory = None

_ws_clients: Set[WebSocket] = set()
_ws_client_accounts: dict[WebSocket, uuid.UUID] = {}
_ws_lock = asyncio.Lock()
_device_connections: dict[uuid.UUID, WebSocket] = {}
_device_environments: dict[uuid.UUID, Dict[str, Any]] = {}
_device_connections_lock = asyncio.Lock()
_pending_device_dispatches: dict[uuid.UUID, asyncio.Future[DeviceTaskResult]] = {}
_pending_device_dispatch_owners: dict[uuid.UUID, uuid.UUID] = {}
_dispatch_task_map: dict[str, str] = {}
_MAIN_EVENT_LOOP: Optional[asyncio.AbstractEventLoop] = None
_host_live_mic_lock = threading.Lock()
_host_live_mic: Optional[Any] = None
_UNREACHABLE_STREAM_TARGETS: Dict[tuple[str, str], float] = {}


def get_device_repository() -> SqlDeviceRepository:
    global _device_repository
    from sunday.db.connection import get_session_factory

    factory = get_session_factory()
    if _device_repository is None or _device_repository.sessions is not factory:
        _device_repository = SqlDeviceRepository(factory)
    return _device_repository


def _account_id(auth: Any) -> uuid.UUID:
    """Derive account scope from an authenticated server-side token record."""
    default_shared = "false" if os.environ.get("SUNDAY_PROFILE", "").lower() == "cloud" else "true"
    if (
        not os.environ.get("PYTEST_CURRENT_TEST")
        and os.environ.get("SUNDAY_SHARED_PERSONAL_ACCOUNT", default_shared).lower() in {"1", "true", "yes"}
    ):
        return uuid.uuid5(uuid.NAMESPACE_URL, "sunday-account:desktop")
    key = (
        getattr(auth, "id", None)
        or getattr(auth, "name", None)
        or getattr(auth, "token_name", None)
        or getattr(auth, "account_id", None)
        or "default"
    )
    return uuid.uuid5(uuid.NAMESPACE_URL, f"sunday-account:{key}")


def _strict_local_profile_rejection(prompt: str, requested_provider: str | None = None) -> JSONResponse | None:
    """Fail closed before gateway/provider dispatch in device-only LOCAL profile."""
    if os.environ.get("SUNDAY_PROFILE", "").lower() != "local":
        return None
    from sunday.intelligence.modes import is_local_provider
    from sunday.intelligence.task_classifier import PrivacyLevel, TaskClassifier

    requirement = TaskClassifier.classify(prompt)
    requires_cloud = bool(requested_provider and not is_local_provider(requested_provider)) or requirement.privacy_level in {
        PrivacyLevel.SENSITIVE,
        PrivacyLevel.PRIVATE,
    }
    if requires_cloud:
        return JSONResponse(
            status_code=403,
            content={"error": "strict_local_profile", "detail": "Request requires cloud routing; refused in local-only profile."},
        )
    return None


def get_model_gateway():
    global _model_gateway
    if _model_gateway is None:
        from sunday.intelligence.model_gateway import ModelGateway

        _model_gateway = ModelGateway()
    return _model_gateway


def get_whistle_service():
    """Create the constrained local-only STT adapter on demand."""
    from sunday.voice import WhistleService

    return WhistleService()


def get_kokoro_service():
    """Lazily retain one CPU-only local TTS engine per API process."""
    global _kokoro_service
    if _kokoro_service is None:
        from sunday.voice import KokoroService

        _kokoro_service = KokoroService()
    return _kokoro_service


def get_device_environment(device_id: Optional[uuid.UUID]) -> Optional[Dict[str, Any]]:
    """Return the last reported DeviceEnvironment manifest for a connected paired device."""
    if device_id is None:
        return None
    return _device_environments.get(device_id)


async def _ensure_local_worker_bound_to_account(account_id: uuid.UUID) -> Optional[uuid.UUID]:
    """Return an active non-revoked worker device owned by the given account without cross-tenant reassignment."""
    if not settings.database_url:
        return None
    try:
        from sqlalchemy import select
        from sunday.db.connection import get_session_factory
        from sunday.db.models import Device

        async with _device_connections_lock:
            online_ids = set(_device_connections.keys())

        factory = get_session_factory()
        now_naive = datetime.now(timezone.utc).replace(tzinfo=None)
        async with factory() as session:
            account_devices = (
                await session.scalars(
                    select(Device)
                    .where(Device.account_id == str(account_id), Device.revoked == False)
                    .order_by(Device.last_seen_at.desc())
                )
            ).all()

            for d in account_devices:
                uid = uuid.UUID(str(d.id))
                if uid in online_ids:
                    return uid
            for d in account_devices:
                if d.last_seen_at:
                    last_seen = d.last_seen_at.replace(tzinfo=None)
                    if (now_naive - last_seen).total_seconds() < 120:
                        return uuid.UUID(str(d.id))
    except Exception as exc:
        logger.debug("Local worker lookup skipped: %s", exc)
        return None
    return None


def _record_live_chain_surface(
    *,
    task_id: str,
    correlation_id: str,
    surface: str,
    invocation_id: str = "",
    payload: Optional[Dict[str, Any]] = None,
    account_id: str = "",
) -> None:
    """Best-effort A2 ExecutionChainLedger recorder for live device dispatches & worker results."""
    try:
        from contextlib import closing
        from sunday.autonomy import get_execution_chain_ledger
        from sunday.autonomy._chain_utils import connect_wal

        ledger = get_execution_chain_ledger()
        tid = str(task_id or "").strip()
        cid = str(correlation_id or "").strip()
        surf = str(surface or "").strip().lower()
        acct = str(account_id or "").strip()

        with closing(connect_wal(ledger.db_path)) as conn:
            if tid:
                row_cid = conn.execute(
                    "SELECT correlation_id, account_id FROM execution_chain_events WHERE task_id = ? ORDER BY task_seq ASC LIMIT 1",
                    (tid,),
                ).fetchone()
                if row_cid is not None:
                    if str(row_cid["correlation_id"] or "").strip():
                        cid = str(row_cid["correlation_id"]).strip()
                    if not acct and str(row_cid["account_id"] or "").strip():
                        acct = str(row_cid["account_id"]).strip()
            if not tid and cid:
                row_tid = conn.execute(
                    "SELECT task_id, account_id FROM execution_chain_events WHERE correlation_id = ? ORDER BY task_seq ASC LIMIT 1",
                    (cid,),
                ).fetchone()
                if row_tid is not None:
                    tid = str(row_tid["task_id"]).strip()
                    if not acct and str(row_tid["account_id"] or "").strip():
                        acct = str(row_tid["account_id"]).strip()
            if surf == "pc_worker_execute" and invocation_id:
                dup = conn.execute(
                    "SELECT 1 FROM execution_chain_events WHERE task_id = ? AND surface = 'pc_worker_execute' AND payload_json LIKE ? LIMIT 1",
                    (tid or cid, f'%"invocation_id":"{str(invocation_id)}"%'),
                ).fetchone()
                if dup is not None:
                    surf = "upload_retry"
            if surf == "mobile_read" and tid:
                dup_read = conn.execute(
                    "SELECT 1 FROM execution_chain_events WHERE task_id = ? AND surface = 'mobile_read' LIMIT 1",
                    (tid,),
                ).fetchone()
                if dup_read is not None:
                    return

        if not tid:
            tid = cid or "unknown-task"
        body = dict(payload or {})
        if invocation_id:
            body.setdefault("invocation_id", str(invocation_id))
        ledger.record_surface_event(
            task_id=tid,
            correlation_id=cid or tid,
            surface=surf,
            payload=body,
            account_id=acct or "default",
        )
    except Exception as exc:
        logger.debug("Live chain surface recording skipped: %s", exc)


async def _dispatch_tool_to_connected_device(envelope: DeviceTaskEnvelope, contract: Any) -> DeviceTaskResult:
    """Persist a device dispatch lease and deliver it strictly to the bound connected worker WebSocket."""
    async with _device_connections_lock:
        target_uuid: uuid.UUID = envelope.device_id
        ws = _device_connections.get(target_uuid)

    if ws is None:
        raise RuntimeError(f"Target paired device '{target_uuid}' is offline or not connected")

    from sqlalchemy import select
    from sqlalchemy.exc import IntegrityError
    from sunday.db.connection import get_session_factory
    from sunday.db.models import Device, Task

    factory = get_session_factory()
    async with factory() as session, session.begin():
        dev = await session.get(Device, str(target_uuid))
        if not dev or dev.revoked:
            raise RuntimeError("Target device is unavailable or revoked")
        if str(dev.account_id) != str(envelope.account_id):
            raise RuntimeError("Target device does not belong to requesting account")
        device_account_uuid = uuid.UUID(str(dev.account_id))
        existing_task = await session.scalar(select(Task).where(Task.id == str(envelope.task_id)))
        if existing_task is None:
            try:
                async with session.begin_nested():
                    session.add(
                        Task(
                            id=str(envelope.task_id),
                            user_request=f"Tool dispatch {envelope.tool_id}",
                            task_type="system",
                            status="running",
                            task_metadata="{}",
                            version=1,
                            cancelled=False,
                        )
                    )
            except IntegrityError:
                pass

    db_envelope = await get_device_repository().create_tool_dispatch(
        account_id=device_account_uuid,
        device_id=target_uuid,
        task_id=envelope.task_id,
        tool_id=envelope.tool_id,
        tool_version=envelope.tool_version,
        arguments=envelope.arguments,
        proposal_hash=envelope.proposal_hash,
        idempotency_key=envelope.idempotency_key,
        invocation_id=envelope.invocation_id,
        idempotent=envelope.idempotent,
        target_binding=envelope.target_binding,
        approval_receipt=envelope.approval_receipt,
        required_capability=envelope.required_capability,
        data_classification=envelope.data_classification,
        deadline=envelope.deadline,
        autonomy_mode=envelope.autonomy_mode,
    )

    contract_to = float(getattr(contract, "timeout_seconds", 60.0) or 60.0)
    dispatch_timeout = min(1860.0, max(15.0, contract_to + 15.0))
    if envelope.deadline is not None:
        dl = envelope.deadline if envelope.deadline.tzinfo is not None else envelope.deadline.replace(tzinfo=timezone.utc)
        remaining = (dl - datetime.now(timezone.utc)).total_seconds()
        dispatch_timeout = min(1860.0, max(15.0, remaining + 10.0))

    loop = asyncio.get_running_loop()
    fut: asyncio.Future[DeviceTaskResult] = loop.create_future()
    _pending_device_dispatches[db_envelope.dispatch_id] = fut
    _pending_device_dispatch_owners[db_envelope.dispatch_id] = target_uuid
    try:
        _dispatch_task_map[str(db_envelope.dispatch_id)] = str(db_envelope.task_id)
        await ws.send_text(db_envelope.model_dump_json())
        _record_live_chain_surface(
            task_id=str(db_envelope.task_id),
            correlation_id=str(db_envelope.correlation_id),
            surface="cloud_dispatch",
            invocation_id=str(db_envelope.invocation_id),
            payload={"tool_id": db_envelope.tool_id, "dispatch_id": str(db_envelope.dispatch_id)},
            account_id=str(db_envelope.account_id),
        )
        return await asyncio.wait_for(fut, timeout=dispatch_timeout)
    finally:
        _pending_device_dispatches.pop(db_envelope.dispatch_id, None)
        _pending_device_dispatch_owners.pop(db_envelope.dispatch_id, None)
        _dispatch_task_map.pop(str(db_envelope.dispatch_id), None)


def _is_sql_store_enabled() -> bool:
    from sunday.core.config import settings as active_settings

    env = os.environ.get("SUNDAY_ENV", os.environ.get("ENVIRONMENT", active_settings.environment)).lower()
    is_production = env in {"prod", "production"}
    store_type = os.environ.get("SUNDAY_TASK_STORE")
    if store_type is None:
        store_type = "sql" if is_production else "memory"
    else:
        store_type = store_type.lower()
    return store_type == "sql"


def get_tool_executor():
    global _tool_executor, _tool_executor_config
    from sunday.core.config import settings as active_settings

    use_sql = _is_sql_store_enabled() and bool(active_settings.database_url)
    sig = (use_sql, str(active_settings.database_url or ""))
    if _tool_executor is None or _tool_executor_config != sig:
        from sunday.security import ApprovalStore, PermissionBroker
        from sunday.tools import ToolExecutor, create_default_tool_registry

        session_factory = None
        sync_db_url = None
        if use_sql:
            from sunday.db.connection import get_session_factory

            session_factory = get_session_factory()
            sync_db_url = active_settings.database_url

        reg = create_default_tool_registry(model_gateway=get_model_gateway())
        store = ApprovalStore(sync_db_url=sync_db_url)
        broker = PermissionBroker(reg, store)
        _tool_executor = ToolExecutor(
            registry=reg,
            broker=broker,
            approval_store=store,
            device_dispatcher=_dispatch_tool_to_connected_device,
            session_factory=session_factory,
        )
        _tool_executor_config = sig
    return _tool_executor


def get_orchestrator() -> Orchestrator:
    global orchestrator, _orchestrator_config
    from sunday.core.config import settings as active_settings

    use_sql = _is_sql_store_enabled()
    sig = (use_sql, str(active_settings.database_url or ""))
    if orchestrator is None or _orchestrator_config != sig:
        env = os.environ.get("SUNDAY_ENV", os.environ.get("ENVIRONMENT", active_settings.environment)).lower()
        is_production = env in {"prod", "production"}

        store_type = os.environ.get("SUNDAY_TASK_STORE")
        if store_type is None:
            store_type = "sql" if is_production else "memory"
        else:
            store_type = store_type.lower()

        session_factory = None
        if store_type == "memory":
            if is_production:
                raise RuntimeError(
                    "Production configuration forbids InMemoryTaskStore. "
                    "Configure a database and set SUNDAY_TASK_STORE=sql."
                )
            store = InMemoryTaskStore()
        elif store_type == "sql":
            from sunday.core.persistence import SqlTaskStore
            from sunday.db.connection import get_session_factory

            if not active_settings.database_url:
                raise RuntimeError(
                    "Database URL is not configured. Set SUNDAY_DATABASE_URL or DATABASE_URL."
                )
            session_factory = get_session_factory()
            store = SqlTaskStore(session_factory)
        else:
            raise ValueError(
                f"Invalid SUNDAY_TASK_STORE: '{store_type}'. Valid options are 'sql' or 'memory'."
            )

        task_manager = AsyncTaskManager(store=store)
        exec_rt = get_tool_executor()
        gw = get_model_gateway()
        if session_factory is None and active_settings.database_url:
            try:
                from sunday.db.connection import get_session_factory

                session_factory = get_session_factory()
            except Exception as exc:
                logger.warning("Optional SQL session_factory unavailable for memory bridge: %s", exc)
        mem_bridge = None
        if session_factory is not None:
            from sunday.memory.bridge import CognitiveMemoryBridge

            mem_bridge = CognitiveMemoryBridge(session_factory=session_factory, model_gateway=gw)

        from sunday.cognition.brain import DefaultCognitiveBrain

        brain = DefaultCognitiveBrain(
            model_gateway=gw,
            execution_policy=exec_rt.broker,
            memory_service=mem_bridge,
            tool_executor=exec_rt,
        )
        orchestrator = Orchestrator(
            task_manager=task_manager,
            policy=exec_rt.broker,
            approval_store=exec_rt.approval_store,
            tool_executor=exec_rt,
            brain=brain,
            require_cognitive_brain=True,
        )
        _subscribe_events(orchestrator)
        _orchestrator_config = sig

    return orchestrator


def get_memory_bridge():
    """Return the active CognitiveMemoryBridge when SQL storage is available."""
    oc = get_orchestrator()
    bridge = getattr(getattr(oc, "brain", None), "memory_service", None)
    if bridge is not None:
        return bridge
    if settings.database_url:
        try:
            from sunday.db.connection import get_session_factory
            from sunday.memory.bridge import CognitiveMemoryBridge

            bridge = CognitiveMemoryBridge(
                session_factory=get_session_factory(),
                model_gateway=get_model_gateway(),
            )
            if getattr(oc, "brain", None) is not None:
                oc.brain.memory_service = bridge
            return bridge
        except Exception as exc:
            logger.debug("Memory bridge lazy init skipped: %s", exc)
            return None
    return None


def get_scheduler_service():
    """Return the canonical CloudSchedulerService backed by SQL persistence."""
    global _scheduler_service, _scheduler_session_factory
    from sunday.automation.repository import SqlScheduleRepository
    from sunday.automation.scheduler import CloudSchedulerService
    from sunday.db.connection import get_session_factory

    factory = get_session_factory()
    if _scheduler_service is None or _scheduler_session_factory is not factory:
        _scheduler_session_factory = factory
        repo = SqlScheduleRepository(factory)

        async def _device_available(acc_id: str, dev_id: str) -> bool:
            try:
                dev_uuid = uuid.UUID(str(dev_id))
                acc_uuid = uuid.UUID(str(acc_id))
            except ValueError:
                return False
            try:
                details = await get_device_repository().list_devices_detailed(acc_uuid)
            except Exception as exc:
                logger.debug("Scheduler device availability lookup failed: %s", exc)
                return False
            for d in details:
                if str(d.get("id")) == str(dev_uuid):
                    if bool(d.get("revoked")):
                        return False
                    async with _device_connections_lock:
                        if dev_uuid in _device_connections:
                            return True
                    return bool(d.get("online"))
            return False

        _scheduler_service = CloudSchedulerService(
            repository=repo,
            orchestrator_getter=get_orchestrator,
            device_availability_checker=_device_available,
            notification_emitter=lambda acc, ev, tid, body: _emit_ws_raw(acc, ev, tid, body),
            autonomy_mode_getter=lambda: str(getattr(settings, "autonomy_mode", "restricted") or "restricted").lower(),
            operating_mode_getter=lambda: str(getattr(settings, "operating_mode", "local") or "local").lower(),
        )
        _scheduler_service.attach_orchestrator(get_orchestrator())
    return _scheduler_service


def get_skill_service():
    """Return the canonical Phase 9 SkillService backed by SQL persistence and ToolExecutor."""
    global _skill_service, _skill_session_factory
    from sunday.db.connection import get_session_factory
    from sunday.skills.executor import SkillService
    from sunday.skills.repository import SqlSkillRepository

    factory = get_session_factory()
    if _skill_service is None or _skill_session_factory is not factory:
        _skill_session_factory = factory
        repo = SqlSkillRepository(factory)
        oc = get_orchestrator()
        _skill_service = SkillService(
            repository=repo,
            tool_executor=get_tool_executor(),
            event_publisher=getattr(oc, "publisher", None),
            notification_emitter=lambda acc, ev, tid, body: _emit_ws_raw(acc, ev, tid, body),
        )
    return _skill_service


async def build_live_self_model(*, auth: Any = None, force_refresh: bool = False):
    """Build the authoritative SelfModel from CapabilityRegistry and SystemHealthMonitor."""
    from sunday.cognition.capability_registry import get_capability_registry
    from sunday.cognition.self_model import SelfModelGenerator
    from sunday.core.health_monitor import get_system_health_monitor
    from sunday.intelligence.modes import OfflineLock, OperatingMode

    reg = get_capability_registry()
    if not reg.list_all():
        reg.discover_builtin_capabilities(tool_registry=get_tool_executor().registry)

    hm = get_system_health_monitor()
    gw = get_model_gateway()
    mode, lock = (OperatingMode.LOCAL, OfflineLock.UNLOCKED)
    if hasattr(gw, "_get_active_modes"):
        mode, lock = gw._get_active_modes()

    session_factory = None
    if settings.database_url:
        try:
            from sunday.db.connection import get_session_factory

            session_factory = get_session_factory()
        except Exception as exc:
            logger.debug("Self-model session_factory skipped: %s", exc)
            session_factory = None

    device_repo = None
    acc_id = _account_id(auth) if auth is not None else None
    if session_factory is not None:
        try:
            device_repo = get_device_repository()
        except Exception as exc:
            logger.debug("Self-model device_repo skipped: %s", exc)
            device_repo = None

    if acc_id is not None and device_repo is not None:
        await _ensure_local_worker_bound_to_account(acc_id)

    await hm.check_all(
        force=force_refresh,
        model_gateway=gw,
        session_factory=session_factory,
        device_repo=device_repo,
        account_id=acc_id,
        whistle_service=get_whistle_service(),
        kokoro_service=get_kokoro_service(),
        capability_registry=reg,
    )
    return SelfModelGenerator(reg, hm).generate(
        model_gateway=gw,
        operating_mode=mode.value,
        offline_lock=lock.value,
        autonomy_mode=str(getattr(settings, "autonomy_mode", "restricted") or "restricted").lower(),
        device_environments={str(k): v for k, v in _device_environments.items()},
        account_id=str(acc_id) if acc_id is not None else None,
    )


def _subscribe_events(orchestrator: Orchestrator) -> None:
    def handler(event) -> None:
        asyncio.create_task(_broadcast(event))

    orchestrator.task_manager.publisher.subscribe(handler)


async def _broadcast_raw(
    target_account_id: Optional[str],
    event_type: str,
    task_id: Optional[str],
    payload_data: Dict[str, Any],
) -> None:
    payload = {
        "type": event_type,
        "task_id": task_id,
        "payload": payload_data,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    message = json.dumps(payload)
    async with _ws_lock:
        dead = []
        for ws in list(_ws_clients):
            if target_account_id is not None:
                ws_acc = _ws_client_accounts.get(ws)
                if ws_acc is None or str(ws_acc) != str(target_account_id):
                    continue
            try:
                await ws.send_text(message)
            except Exception:
                dead.append(ws)
        for ws in dead:
            _ws_clients.discard(ws)
            _ws_client_accounts.pop(ws, None)


def _emit_ws_raw(
    target_account_id: Optional[uuid.UUID | str],
    event_type: str,
    task_id: Optional[str],
    payload_data: Dict[str, Any],
) -> None:
    coro = _broadcast_raw(
        str(target_account_id) if target_account_id else None,
        event_type,
        task_id,
        payload_data,
    )
    try:
        asyncio.get_running_loop().create_task(coro)
    except RuntimeError:
        loop = _MAIN_EVENT_LOOP
        if loop is not None and not loop.is_closed():
            loop.call_soon_threadsafe(lambda c=coro: asyncio.create_task(c))
        else:
            coro.close()


async def _broadcast(event) -> None:
    target_account_id = (event.payload or {}).get("account_id") if isinstance(event.payload, dict) else None
    if target_account_id is None and event.task_id is not None:
        try:
            task = await get_orchestrator().get(event.task_id)
            if task is not None:
                meta = getattr(task, "metadata", None) or {}
                target_account_id = meta.get("account_id") or meta.get("owner_id")
        except Exception as exc:
            logger.debug("Broadcast task lookup skipped: %s", exc)
            target_account_id = None

    payload = {
        "type": event.type,
        "task_id": str(event.task_id) if event.task_id else None,
        "payload": event.payload,
        "timestamp": event.timestamp.isoformat(),
    }
    message = json.dumps(payload)
    async with _ws_lock:
        dead = []
        for ws in list(_ws_clients):
            if target_account_id is not None:
                ws_acc = _ws_client_accounts.get(ws)
                if ws_acc is None or str(ws_acc) != str(target_account_id):
                    continue
            try:
                await ws.send_text(message)
            except Exception:
                dead.append(ws)
        for ws in dead:
            _ws_clients.discard(ws)
            _ws_client_accounts.pop(ws, None)


def _save_runtime_routing_state(gw: Any = None) -> None:
    """Persist runtime operating mode, autonomy mode, router preferences, and disabled models."""
    from sunday.intelligence.routing_state import RuntimeRoutingState, runtime_routing_store

    gateway = gw or get_model_gateway()
    prefs = getattr(gateway, "preferences", None)
    disabled: List[str] = []
    if hasattr(gateway, "catalog"):
        disabled = sorted({m.id for m in gateway.catalog.list() if not getattr(m, "enabled", True)})
        raw_disabled = getattr(gateway.catalog, "_disabled_models", set()) or set()
        for item in raw_disabled:
            if ":" in str(item):
                disabled.append(str(item))
        disabled = sorted(set(disabled))
    ds_selected = None
    if hasattr(gateway, "_provider_selected_models"):
        ds_selected = gateway._provider_selected_models.get("deepseek")
    runtime_routing_store.save(
        RuntimeRoutingState(
            operating_mode=str(getattr(settings, "operating_mode", "local") or "local").lower(),
            autonomy_mode=str(getattr(settings, "autonomy_mode", "restricted") or "restricted").lower(),
            preferred_provider=getattr(prefs, "preferred_provider", None),
            preferred_model=getattr(prefs, "preferred_model", None),
            prefer_local=bool(getattr(prefs, "prefer_local", True)),
            allow_cloud_fallback=bool(getattr(prefs, "allow_cloud_fallback", False)),
            disabled_models=disabled,
            provider_priority=list(getattr(prefs, "provider_priority", []) or []),
            deepseek_selected_model=ds_selected,
            local_preferred_provider=getattr(prefs, "local_preferred_provider", None) or "ollama",
            local_preferred_model=getattr(prefs, "local_preferred_model", None),
            online_preferred_provider=getattr(prefs, "online_preferred_provider", None),
            online_preferred_model=getattr(prefs, "online_preferred_model", None),
            auto_preferred_provider=getattr(prefs, "auto_preferred_provider", None),
            auto_preferred_model=getattr(prefs, "auto_preferred_model", None),
        )
    )


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Modern lifespan handler replacing deprecated @app.on_event."""
    _install_access_log_filter()
    if sys.platform == "win32":
        try:
            loop = asyncio.get_running_loop()
            prev_handler = loop.get_exception_handler()

            def _win_proactor_exception_handler(cur_loop: asyncio.AbstractEventLoop, context: Dict[str, Any]) -> None:
                exc = context.get("exception")
                if isinstance(exc, ConnectionResetError) and getattr(exc, "winerror", None) == 10054:
                    return
                if prev_handler is not None:
                    prev_handler(cur_loop, context)
                else:
                    cur_loop.default_exception_handler(context)

            loop.set_exception_handler(_win_proactor_exception_handler)
        except Exception as exc:
            logger.debug("Windows proactor exception handler setup skipped: %s", exc)
    from sunday.core.network_policy import network_policy
    from sunday.core.windows_firewall import SocketInterceptor
    from sunday.intelligence.modes import OfflineLock
    from sunday.intelligence.routing_state import runtime_routing_store

    sec_path = network_policy.state_store._active_path()
    durable_locked = False
    if sec_path and os.path.exists(sec_path):
        durable_sec = network_policy.state_store.load()
        durable_locked = durable_sec.offline_lock == OfflineLock.LOCKED
    env_locked = str(os.environ.get("SUNDAY_OFFLINE_LOCK", settings.offline_lock)).lower() == "locked"
    settings.offline_lock = "locked" if (durable_locked or env_locked) else "unlocked"
    os.environ["SUNDAY_OFFLINE_LOCK"] = settings.offline_lock
    SocketInterceptor.set_active(settings.offline_lock == "locked")

    saved_routing = runtime_routing_store.load()
    if saved_routing is not None:
        settings.operating_mode = saved_routing.operating_mode
        settings.autonomy_mode = saved_routing.autonomy_mode
        os.environ["SUNDAY_AUTONOMY_MODE"] = saved_routing.autonomy_mode

    oc = get_orchestrator()
    from sunday.core.persistence import SqlTaskStore

    if isinstance(oc.task_manager.store, SqlTaskStore):
        from sunday.db.connection import health_check

        try:
            await health_check()
        except Exception as exc:
            logger.error("Database health check failed during startup: %s", exc)
            raise RuntimeError(f"Database connection failure during startup: {exc}") from exc
        if "sqlite" in str(settings.database_url or "").lower():
            from sunday.db import connection as _db_conn, models as _db_models

            if _db_conn._engine is not None:
                async with _db_conn._engine.begin() as _conn:
                    await _conn.run_sync(_db_models.Base.metadata.create_all)
    await oc.initialize()

    try:
        await token_store.init_db()
        await generate_initial_token_async(request_id="startup")
        logger.info("Desktop authentication token generated (check logs for token on first run)")
    except Exception as exc:
        logger.error("Failed to generate initial auth token: %s", exc)

    try:
        gw = get_model_gateway()
        discovered_ollama = await gw.discover_models_async("ollama")
        if discovered_ollama:
            gw.catalog.remove("ollama:default")
        if not os.environ.get("PYTEST_CURRENT_TEST"):
            try:
                await gw.discover_models_async("sensenova")
            except Exception as sn_exc:
                logger.debug("Local SenseNova discovery skipped: %s", sn_exc)
            try:
                await gw.discover_models_async("bonsai_local")
            except Exception as bonsai_exc:
                logger.debug("Local Bonsai discovery skipped: %s", bonsai_exc)
        if gw.credential_resolver.has_api_key("grok") and not gw.catalog.list_by_provider("grok"):
            gw.sync_grok_models()
        if saved_routing is not None:
            gw.preferences.prefer_local = saved_routing.prefer_local
            gw.preferences.allow_cloud_fallback = saved_routing.allow_cloud_fallback
            gw.preferences.preferred_provider = saved_routing.preferred_provider
            gw.preferences.preferred_model = saved_routing.preferred_model
            gw.preferences.provider_priority = list(getattr(saved_routing, "provider_priority", []) or [])
            gw.preferences.local_preferred_provider = getattr(saved_routing, "local_preferred_provider", None) or "ollama"
            gw.preferences.local_preferred_model = getattr(saved_routing, "local_preferred_model", None)
            gw.preferences.online_preferred_provider = getattr(saved_routing, "online_preferred_provider", None)
            gw.preferences.online_preferred_model = getattr(saved_routing, "online_preferred_model", None)
            gw.preferences.auto_preferred_provider = getattr(saved_routing, "auto_preferred_provider", None)
            gw.preferences.auto_preferred_model = getattr(saved_routing, "auto_preferred_model", None)
            if getattr(saved_routing, "deepseek_selected_model", None) and hasattr(gw, "_provider_selected_models"):
                gw._provider_selected_models["deepseek"] = saved_routing.deepseek_selected_model
                if gw.credential_resolver.has_api_key("deepseek"):
                    gw.sync_deepseek_models(selected_model=saved_routing.deepseek_selected_model)
            for mid in saved_routing.disabled_models:
                gw.catalog._disabled_models.add(mid)
                gw.catalog.set_enabled(mid, False)
        if hasattr(gw, "sync_all_configured_online_providers"):
            gw.sync_all_configured_online_providers()
        logger.info("Local models discovered: %s", [m.id for m in gw.catalog.list()])
    except Exception as exc:
        logger.warning("Could not discover local models on startup: %s", exc)

    def _warmup_kokoro():
        try:
            get_kokoro_service().synthesize_wav("Hello")
            logger.info("Kokoro TTS engine pre-warmed.")
        except Exception as exc:
            logger.debug("Kokoro TTS pre-warm skipped: %s", exc)

    asyncio.create_task(asyncio.to_thread(_warmup_kokoro))

    if os.name == "nt" and not ("pytest" in sys.modules or os.environ.get("PYTEST_CURRENT_TEST")):
        try:
            from sunday.desktop.fast_actor import get_host_wake_monitor
            from sunday.voice import voice_session_manager

            if voice_session_manager.get_wake_config().get("enabled", True):
                get_host_wake_monitor().start()
            else:
                logger.info("Host wake monitor startup skipped (Always-On disabled).")
        except Exception as exc:
            logger.debug("Host wake monitor startup skipped: %s", exc)

    try:
        from sunday.cognition.capability_registry import get_capability_registry

        cap_reg = get_capability_registry()
        if settings.database_url:
            from sunday.db.connection import get_session_factory

            cap_reg.set_session_factory(get_session_factory())
        cap_reg.discover_builtin_capabilities(tool_registry=get_tool_executor().registry)
        logger.info("Capability registry initialized (%d capabilities).", len(cap_reg.list_all()))
        from sunday.cognition.experience_learner import wire_self_awareness_consumers

        wired = wire_self_awareness_consumers()
        logger.info("Self-awareness outcome consumers wired: %s", wired)
    except Exception as exc:
        logger.warning("Capability discovery initialization warning: %s", exc)

    try:
        sched = get_scheduler_service()
        await sched.start()
        logger.info("CloudSchedulerService initialized and recovered.")
    except Exception as exc:
        logger.warning("CloudSchedulerService startup skipped: %s", exc)

    logger.info("Sunday API started (store=%s)", type(oc.task_manager.store).__name__)
    yield
    try:
        if _scheduler_service is not None:
            await _scheduler_service.stop()
    except Exception as exc:
        logger.debug("Scheduler shutdown error: %s", exc)
    try:
        await oc.worker.stop()
    except Exception as exc:
        logger.debug("Worker shutdown error: %s", exc)
    for pending_id in list(_pending_device_dispatches.keys()):
        _pending_device_dispatch_owners.pop(pending_id, None)
        pfut = _pending_device_dispatches.pop(pending_id, None)
        if pfut is not None and not pfut.done():
            pfut.set_exception(RuntimeError("Sunday API shutting down"))
    logger.info("Sunday API shutting down")


app = FastAPI(title="Sunday API", version="0.1.0", lifespan=lifespan)
app.add_exception_handler(AuthenticationError, _auth_error_handler)

_explicit_cors_origins = [
    origin.strip()
    for origin in settings.cors_allowed_origins
    if origin and origin.strip() and origin.strip() != "*"
]
app.add_middleware(
    CORSMiddleware,
    allow_origins=_explicit_cors_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "X-API-Key", "X-Sunday-Wake-Probe", "X-Sunday-Provisioning-Secret"],
    expose_headers=[],
    max_age=3600,
)


@app.middleware("http")
async def add_security_headers(request: Request, call_next):
    if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
        origin = request.headers.get("origin", "").strip()
        path = request.url.path or ""
        if origin and not (path.startswith("/channels/") and path.endswith("/webhook")):
            if not is_allowed_ws_origin(origin):
                return JSONResponse(status_code=403, content={"detail": "Untrusted Origin"})
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("Cache-Control", "no-store")
    enforce_https = os.environ.get("SUNDAY_ENFORCE_HTTPS", "").lower() in {"1", "true", "yes"}
    if enforce_https or request.url.scheme == "https":
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    return response


@app.get("/health")
async def health() -> Dict[str, Any]:
    """Health check endpoint - deliberately limited, no authentication required."""
    return {"status": "ok", "service": "sunday"}


@app.get("/health/ready")
async def readiness() -> JSONResponse:
    """Readiness probe checking database connectivity and production config."""
    profile = os.environ.get("SUNDAY_PROFILE", "desktop").lower()
    db_status = "not_configured"
    if os.environ.get("SUNDAY_DATABASE_URL") or os.environ.get("SUNDAY_TASK_STORE", "").lower() == "sql":
        try:
            from sunday.db.connection import health_check

            await health_check()
            db_status = "ok"
        except Exception as exc:
            logger.warning("Readiness DB check failed: %s", exc)
            return JSONResponse(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                content={"status": "not_ready", "profile": profile, "database": "unavailable"},
            )
    issues = validate_production_config(strict=False)
    if issues and os.environ.get("SUNDAY_ENV", settings.environment).lower() in {"prod", "production"}:
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={"status": "not_ready", "profile": profile, "database": db_status, "config_issues": len(issues)},
        )
    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content={"status": "ready", "profile": profile, "database": db_status},
    )


@app.websocket("/events")
async def events(ws: WebSocket) -> None:
    try:
        ws_auth = await verify_ws_token(ws)
    except Exception as exc:
        logger.debug("WebSocket /events auth rejected: %s", exc)
        return

    subproto_header = ws.headers.get("sec-websocket-protocol", "")
    accepted_subproto: Optional[str] = None
    for part in subproto_header.split(","):
        candidate = part.strip()
        if candidate.startswith("bearer."):
            accepted_subproto = candidate
            break

    await ws.accept(subprotocol=accepted_subproto)
    global _MAIN_EVENT_LOOP
    try:
        _MAIN_EVENT_LOOP = asyncio.get_running_loop()
    except RuntimeError:
        pass
    ws_account_id = _account_id(ws_auth)
    async with _ws_lock:
        _ws_clients.add(ws)
        _ws_client_accounts[ws] = ws_account_id
    try:
        while True:
            message = await ws.receive_text()
            if len(message) > SecurityConfig.MAX_WS_MESSAGE_SIZE:
                await ws.close(code=status.WS_1009_MESSAGE_TOO_BIG, reason="Message too large")
                break
            try:
                data = json.loads(message)
            except json.JSONDecodeError:
                continue
            request_id = ws.headers.get("x-request-id")
            if not SecurityConfig.validate_ws_message(data, request_id=request_id):
                continue
            if data.get("type") == "ping":
                await ws.send_text(json.dumps({"type": "pong"}))
    except WebSocketDisconnect:
        pass
    finally:
        async with _ws_lock:
            _ws_clients.discard(ws)
            _ws_client_accounts.pop(ws, None)


def _iso_utc(dt: Optional[datetime]) -> Optional[str]:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        dt = dt.astimezone(timezone.utc)
    return dt.isoformat().replace("+00:00", "Z")


def _task_to_dict(task) -> Dict[str, Any]:
    meta = getattr(task, "metadata", None) or {}
    return {
        "id": str(task.id),
        "user_request": task.user_request,
        "task_type": task.task_type,
        "status": task.status,
        "parent_task_id": str(task.parent_task_id) if task.parent_task_id else None,
        "created_at": _iso_utc(task.created_at),
        "updated_at": _iso_utc(task.updated_at),
        "result": task.result,
        "error": task.error,
        "cancelled": task.cancelled,
        "metadata": meta,
        "is_past_session": bool(meta.get("prior_session", False)),
    }


# Re-exports preserving backward-compatible imports & monkeypatch targets on sunday.api.app
from sunday.api.conversation_intent import (  # noqa: E402
    _chat_team_analysis_eligible,
    _classify_actionable_task_request_in_chat,
    _infer_chat_task_type,
    _is_actionable_task_request_in_chat,
    _is_visual_generation_request,
    _message_needs_screen_context,
    _resolve_visual_gemini_model,
    classify_chat_intent_deterministic,
)
from sunday.api.conversation_prompt import (  # noqa: E402
    _CONVERSATION_MODELS,
    _LIVE_WEB_GROUNDING_RE,
    _PRONOUN_REF_RE,
    _STALE_VISION_REFUSAL_PHRASES,
    ConversationAttachmentPayload,
    ConversationMessage,
    ConversationRequest,
    _clean_live_search_query,
    _conversation_prompt,
    _extract_chat_url_documents,
    _extract_text_from_images_ocr,
    _extract_windows_ocr_text_sync,
    _format_parsed_document_for_chat,
    _is_personal_or_project_query,
    _is_stale_vision_refusal,
    _normalize_conversation_attachments_sync,
    _resolve_chat_followup_query,
    _routing_classification_text,
    _sse,
)
from sunday.api.conversation_routing import _resolve_conversation_route  # noqa: E402
from sunday.api.conversation_stream_helpers import (  # noqa: E402
    _TASK_STAGE_FALLBACK_MAP,
    _format_chat_task_execution_reply,
    _format_live_task_progress_event,
)
from sunday.api.routers.auth import (  # noqa: E402
    _detect_local_lan_urls,
    router as _auth_router,
)
from sunday.api.routers.autonomy import router as _autonomy_router  # noqa: E402
from sunday.api.routers.channels import router as _channels_router  # noqa: E402
from sunday.api.routers.companion import router as _companion_router  # noqa: E402
from sunday.api.routers.conversation_stream import (  # noqa: E402
    router as _conversation_stream_router,
    stream_conversation,
)
from sunday.api.routers.conversations import router as _conversations_router  # noqa: E402
from sunday.api.routers.devices import (  # noqa: E402
    _account_id_for_plaintext_token,
    _annotate_device_for_mode,
    _authenticate_or_heal_local_worker,
    _bind_verified_local_worker_to_account,
    _evaluate_all_capabilities_for_current_mode,
    _migrate_account_devices,
    _read_local_os_worker_credential,
    _resolve_desktop_account_id,
    _sync_worker_health_on_event,
    router as _devices_router,
)
from sunday.api.routers.intelligence import router as _intelligence_router  # noqa: E402
from sunday.api.routers.models_routing import (  # noqa: E402
    CatalogModelToggleRequest,
    ProviderConfigConnectRequest,
    RoutingPreviewRequest,
    _discover_local_ollama_if_needed,
    router as _models_routing_router,
)
from sunday.api.routers.orchestrator import router as _orchestrator_router  # noqa: E402
from sunday.api.routers.ota import (  # noqa: E402
    _OTA_BUNDLE_RE,
    _OTA_CHECKSUM_CACHE,
    _get_ota_release_dir,
    _latest_ota_bundle,
    router as _ota_router,
)
from sunday.api.routers.schedules import router as _schedules_router  # noqa: E402
from sunday.api.routers.skills import router as _skills_router  # noqa: E402
from sunday.api.routers.system_modes import (  # noqa: E402
    _build_providers_config_status,
    _count_by_status,
    _emit_mode_changed_event,
    _get_effective_offline_lock,
    _resolve_mode_routing_status,
    put_modes,
    router as _system_modes_router,
)
from sunday.api.routers.tasks import router as _tasks_router  # noqa: E402
from sunday.api.routers.tools import router as _tools_router  # noqa: E402
from sunday.api.routers.voice import (  # noqa: E402
    _HostLiveMicSession,
    _is_local_voice_client,
    _pcm_to_wav,
    _require_auth_or_loopback_wake_probe,
    router as _voice_router,
)

app.include_router(_tools_router)
app.include_router(_tasks_router)
app.include_router(_intelligence_router)
app.include_router(_conversations_router)
app.include_router(_conversation_stream_router)
app.include_router(_schedules_router)
app.include_router(_skills_router)
app.include_router(_autonomy_router)
app.include_router(_channels_router)
app.include_router(_orchestrator_router)
app.include_router(_companion_router)
app.include_router(_voice_router)
app.include_router(_auth_router)
app.include_router(_devices_router)
app.include_router(_system_modes_router)
app.include_router(_models_routing_router)
app.include_router(_ota_router)
