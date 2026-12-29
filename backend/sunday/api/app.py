"""FastAPI application for Sunday.

Entrypoint, lifespan, middleware, health/readiness probes, WebSocket /events bus,
and router registration. Shared runtime singletons live in ``sunday.api.runtime``.
"""

import asyncio
from contextlib import asynccontextmanager
import json
import logging
import os
import subprocess  # noqa: F401 - re-exported for test compatibility
import sys
import types
from typing import Any, Dict, Optional

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from sunday.api import runtime
from sunday.api.runtime import (  # noqa: F401
    _UNREACHABLE_STREAM_TARGETS,
    _account_id,
    _broadcast,
    _device_connections,
    _device_connections_lock,
    _device_environments,
    _emit_ws_raw,
    _ensure_local_worker_bound_to_account,
    _host_live_mic_lock,
    _iso_utc,
    _record_live_chain_surface,
    _save_runtime_routing_state,
    _strict_local_profile_rejection,
    _task_to_dict,
    _ws_client_accounts,
    _ws_clients,
    build_live_self_model,
    device_service,
    get_device_environment,
    get_device_repository,
    get_kokoro_service,
    get_memory_bridge,
    get_model_gateway,
    get_orchestrator,
    get_scheduler_service,
    get_skill_service,
    get_tool_executor,
    get_whistle_service,
    settings,
    token_store,
)
from sunday.core.config import validate_production_config
from sunday.core.security import (
    AuthenticationError,
    SecurityConfig,
    generate_initial_token_async,
    is_allowed_ws_origin,
    verify_ws_token,
)

logger = logging.getLogger("sunday.api")


class _QuietPollAccessFilter(logging.Filter):
    """Suppress repetitive 200 OK access-log entries from 250ms–450ms wake-orb polling."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
        except (TypeError, ValueError):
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
        except RuntimeError as exc:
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
    env_locked = str(os.environ.get("SUNDAY_OFFLINE_LOCK", runtime.settings.offline_lock)).lower() == "locked"
    runtime.settings.offline_lock = "locked" if (durable_locked or env_locked) else "unlocked"
    os.environ["SUNDAY_OFFLINE_LOCK"] = runtime.settings.offline_lock
    SocketInterceptor.set_active(runtime.settings.offline_lock == "locked")

    saved_routing = runtime_routing_store.load()
    if saved_routing is not None:
        runtime.settings.operating_mode = saved_routing.operating_mode
        runtime.settings.autonomy_mode = saved_routing.autonomy_mode
        os.environ["SUNDAY_AUTONOMY_MODE"] = saved_routing.autonomy_mode

    oc = runtime.get_orchestrator()
    from sunday.core.persistence import SqlTaskStore

    if isinstance(oc.task_manager.store, SqlTaskStore):
        from sunday.db.connection import health_check

        try:
            await health_check()
        except Exception as exc:
            logger.error("Database health check failed during startup: %s", exc)
            raise RuntimeError(f"Database connection failure during startup: {exc}") from exc
        if "sqlite" in str(runtime.settings.database_url or "").lower():
            from sunday.db import connection as _db_conn, models as _db_models

            if _db_conn._engine is not None:
                async with _db_conn._engine.begin() as _conn:
                    await _conn.run_sync(_db_models.Base.metadata.create_all)
    await oc.initialize()

    try:
        await runtime.token_store.init_db()
        await generate_initial_token_async(request_id="startup")
        logger.info("Desktop authentication token generated (check logs for token on first run)")
    except Exception as exc:
        logger.error("Failed to generate initial auth token: %s", exc)

    try:
        gw = runtime.get_model_gateway()
        discovered_ollama = await gw.discover_models_async("ollama")
        if discovered_ollama:
            gw.catalog.remove("ollama:default")
        if not os.environ.get("PYTEST_CURRENT_TEST"):
            try:
                await gw.discover_models_async("sensenova")
            except (OSError, RuntimeError, ValueError) as sn_exc:
                logger.debug("Local SenseNova discovery skipped: %s", sn_exc)
            try:
                await gw.discover_models_async("bonsai_local")
            except (OSError, RuntimeError, ValueError) as bonsai_exc:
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
            if getattr(saved_routing, "my_gpu_selected_model", None) and hasattr(gw, "_provider_selected_models"):
                gw._provider_selected_models["my_gpu"] = saved_routing.my_gpu_selected_model
                if gw.credential_resolver.has_api_key("my_gpu") and gw.credential_resolver.get_base_url("my_gpu"):
                    gw.sync_my_gpu_models(selected_model=saved_routing.my_gpu_selected_model)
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
            runtime.get_kokoro_service().synthesize_wav("Hello")
            logger.info("Kokoro TTS engine pre-warmed.")
        except (ImportError, OSError, RuntimeError, ValueError) as exc:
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
        except (ImportError, OSError, RuntimeError) as exc:
            logger.debug("Host wake monitor startup skipped: %s", exc)

    try:
        from sunday.cognition.capability_registry import get_capability_registry

        cap_reg = get_capability_registry()
        if runtime.settings.database_url:
            from sunday.db.connection import get_session_factory

            cap_reg.set_session_factory(get_session_factory())
        cap_reg.discover_builtin_capabilities(tool_registry=runtime.get_tool_executor().registry)
        logger.info("Capability registry initialized (%d capabilities).", len(cap_reg.list_all()))
        from sunday.cognition.experience_learner import wire_self_awareness_consumers

        wired = wire_self_awareness_consumers()
        logger.info("Self-awareness outcome consumers wired: %s", wired)
    except Exception as exc:
        logger.warning("Capability discovery initialization warning: %s", exc)

    try:
        sched = runtime.get_scheduler_service()
        await sched.start()
        logger.info("CloudSchedulerService initialized and recovered.")
    except Exception as exc:
        logger.warning("CloudSchedulerService startup skipped: %s", exc)

    logger.info("Sunday API started (store=%s)", type(oc.task_manager.store).__name__)
    yield
    try:
        if runtime._scheduler_service is not None:
            await runtime._scheduler_service.stop()
    except (RuntimeError, OSError) as exc:
        logger.warning("Scheduler shutdown error: %s", exc)
    try:
        await oc.worker.stop()
    except (RuntimeError, OSError) as exc:
        logger.warning("Worker shutdown error: %s", exc)
    runtime.orchestrator = None
    runtime._orchestrator_config = None
    for pending_id in list(runtime._pending_device_dispatches.keys()):
        runtime._pending_device_dispatch_owners.pop(pending_id, None)
        pfut = runtime._pending_device_dispatches.pop(pending_id, None)
        if pfut is not None and not pfut.done():
            pfut.set_exception(RuntimeError("Sunday API shutting down"))
    for req_id in list(runtime._pending_stream_signals.keys()):
        runtime._pending_stream_signal_owners.pop(req_id, None)
        sfut = runtime._pending_stream_signals.pop(req_id, None)
        if sfut is not None and not sfut.done():
            sfut.set_exception(RuntimeError("Sunday API shutting down"))
    logger.info("Sunday API shutting down")


app = FastAPI(title="Sunday API", version="0.1.0", lifespan=lifespan)
app.add_exception_handler(AuthenticationError, _auth_error_handler)

_explicit_cors_origins = [
    origin.strip()
    for origin in runtime.settings.cors_allowed_origins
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
    if issues and os.environ.get("SUNDAY_ENV", runtime.settings.environment).lower() in {"prod", "production"}:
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
    except (AuthenticationError, ValueError, RuntimeError, WebSocketDisconnect) as exc:
        logger.warning("WebSocket /events auth rejected: %s", exc)
        return

    subproto_header = ws.headers.get("sec-websocket-protocol", "")
    accepted_subproto: Optional[str] = None
    for part in subproto_header.split(","):
        candidate = part.strip()
        if candidate.startswith("bearer."):
            accepted_subproto = candidate
            break

    await ws.accept(subprotocol=accepted_subproto)
    try:
        runtime._MAIN_EVENT_LOOP = asyncio.get_running_loop()
    except RuntimeError:
        pass
    ws_account_id = runtime._account_id(ws_auth)
    async with runtime._ws_lock:
        runtime._ws_clients.add(ws)
        runtime._ws_client_accounts[ws] = ws_account_id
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
        async with runtime._ws_lock:
            runtime._ws_clients.discard(ws)
            runtime._ws_client_accounts.pop(ws, None)


# Re-exports preserving backward-compatible imports & monkeypatch targets on sunday.api.app
from sunday.core.security import require_auth, require_scope  # noqa: E402
from sunday.api import conversation_intent as _conv_intent_mod  # noqa: E402
from sunday.api import conversation_prompt as _conv_prompt_mod  # noqa: E402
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
from sunday.api.routers import (  # noqa: E402
    auth as _auth_mod,
    devices as _devices_mod,
    system_modes as _system_modes_mod,
    voice as _voice_mod,
)
from sunday.api.routers.auth import _detect_local_lan_urls, router as _auth_router  # noqa: E402
from sunday.api.routers.autonomy import router as _autonomy_router  # noqa: E402
from sunday.api.routers.channels import router as _channels_router  # noqa: E402
from sunday.api.routers.companion import router as _companion_router  # noqa: E402
from sunday.api.routers.conversation_stream import router as _conversation_stream_router, stream_conversation  # noqa: E402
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
from sunday.api.routers.stream import router as _stream_router  # noqa: E402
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
app.include_router(_stream_router)
app.include_router(_system_modes_router)
app.include_router(_models_routing_router)
app.include_router(_ota_router)


_COMPAT_FORWARD_TARGETS = {
    **{
        k: (lambda: runtime)
        for k in (
            "settings", "secret_settings", "token_store", "orchestrator", "_model_gateway",
            "device_service", "_device_repository", "_kokoro_service", "_tool_executor",
            "_tool_executor_config", "_orchestrator_config", "_scheduler_service",
            "_scheduler_session_factory", "_skill_service", "_skill_session_factory",
            "_ws_clients", "_ws_client_accounts", "_ws_lock", "_device_connections",
            "_device_environments", "_device_connections_lock", "_pending_device_dispatches",
            "_pending_device_dispatch_owners", "_pending_stream_signals",
            "_pending_stream_signal_owners", "_dispatch_task_map", "_MAIN_EVENT_LOOP",
            "_host_live_mic_lock", "_host_live_mic", "_UNREACHABLE_STREAM_TARGETS",
            "get_device_repository", "_account_id", "_strict_local_profile_rejection",
            "get_model_gateway", "get_whistle_service", "get_kokoro_service",
            "get_device_environment", "_ensure_local_worker_bound_to_account",
            "_record_live_chain_surface", "_dispatch_tool_to_connected_device",
            "get_tool_executor", "get_orchestrator", "get_memory_bridge",
            "get_scheduler_service", "get_skill_service", "build_live_self_model",
            "_emit_ws_raw", "_broadcast", "_save_runtime_routing_state", "_task_to_dict",
        )
    },
    "_classify_actionable_task_request_in_chat": (lambda: _conv_intent_mod),
    "_resolve_visual_gemini_model": (lambda: _conv_intent_mod),
    "_extract_text_from_images_ocr": (lambda: _conv_prompt_mod),
    "_HostLiveMicSession": (lambda: _voice_mod),
    "_is_local_voice_client": (lambda: _voice_mod),
    "_read_local_os_worker_credential": (lambda: _devices_mod),
    "_authenticate_or_heal_local_worker": (lambda: _devices_mod),
    "put_modes": (lambda: _system_modes_mod),
    "_resolve_mode_routing_status": (lambda: _system_modes_mod),
    "_build_providers_config_status": (lambda: _system_modes_mod),
    "_get_effective_offline_lock": (lambda: _system_modes_mod),
}


class _AppCompatibilityModule(types.ModuleType):
    """Forward test monkeypatches on sunday.api.app to sunday.api.runtime and owning modules."""

    def __getattr__(self, name: str) -> Any:
        target = _COMPAT_FORWARD_TARGETS.get(name)
        if target is not None:
            return getattr(target(), name)
        raise AttributeError(f"module {self.__name__!r} has no attribute {name!r}")

    def __setattr__(self, name: str, value: Any) -> None:
        super().__setattr__(name, value)
        target = _COMPAT_FORWARD_TARGETS.get(name)
        if target is not None:
            setattr(target(), name, value)


sys.modules[__name__].__class__ = _AppCompatibilityModule
