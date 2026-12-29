"""System status, operating/autonomy modes, and Offline Lock router."""
from __future__ import annotations

import logging
import os
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse

from sunday.core.security import require_auth, require_scope
from sunday.api import runtime

logger = logging.getLogger("sunday.api.routers.system_modes")

router = APIRouter(tags=["system"])


def _get_effective_offline_lock() -> str:
    from sunday.core.network_policy import network_policy

    durable_state = network_policy.state_store.load()
    if durable_state.offline_lock and durable_state.offline_lock.value == "locked":
        return "locked"
    return runtime.settings.offline_lock


def _emit_mode_changed_event(
    mode: str,
    provider: Optional[str] = None,
    model: Optional[str] = None,
    reason: Optional[str] = None,
    autonomy_mode: Optional[str] = None,
) -> None:
    try:
        from sunday.core.events import Event, EventType

        oc = runtime.get_orchestrator()
        oc.task_manager.publisher.publish(
            Event(
                type=EventType.MODE_CHANGED,
                payload={
                    "mode": mode,
                    "autonomy_mode": autonomy_mode or runtime.settings.autonomy_mode,
                    "provider": provider,
                    "model": model,
                    "reason": reason,
                },
            )
        )
    except Exception as exc:
        logger.debug("Mode changed event publish skipped: %s", exc)


def _build_providers_config_status(sync_online: bool = True) -> Dict[str, Any]:
    from sunday.intelligence.credentials import CredentialResolver
    from sunday.intelligence.model_catalog import HealthStatus
    from sunday.intelligence.providers.openai_compatible import GeminiProvider, NvidiaProvider

    gw = runtime.get_model_gateway()
    effective_lock = _get_effective_offline_lock()
    if sync_online and hasattr(gw, "sync_all_configured_online_providers"):
        gw.sync_all_configured_online_providers()

    def _provider_health_meta(pid: str, configured: bool) -> tuple[bool, str, str]:
        rec = gw.health_monitor.get_record(pid)
        auth_failed = bool(rec and rec.status == HealthStatus.AUTHENTICATION_FAILURE)
        unavailable = bool(rec and rec.status == HealthStatus.UNAVAILABLE)
        cd_state = gw.cooldown_manager.get_state(pid) if hasattr(gw, "cooldown_manager") else None
        ready = bool(
            configured
            and effective_lock != "locked"
            and not auth_failed
            and not unavailable
            and not (cd_state and cd_state.failure_kind == "quota_exhausted")
        )
        if not configured:
            return ready, "unconfigured", "API key not configured"
        if effective_lock == "locked":
            return ready, "local_policy_blocked", "Blocked by Offline Lock"
        if cd_state is not None:
            return ready, "degraded", f"{cd_state.failure_kind.replace('_', ' ').title()} cooldown ({int(cd_state.remaining_seconds())}s) — auto-falling back"
        if rec and rec.status != HealthStatus.LOCAL_POLICY_BLOCKED:
            return ready, rec.status.value, rec.message or "Connected"
        return ready, "available", "API key configured (encrypted)"

    def _resolve_provider_active_model(
        pid: str,
        models: List[str],
        default_model: Optional[str] = None,
    ) -> Optional[str]:
        if not models:
            return None
        online_pref_prov = getattr(gw.preferences, "online_preferred_provider", None)
        online_pref_mod = getattr(gw.preferences, "online_preferred_model", None)
        if online_pref_prov == pid and online_pref_mod in models:
            return online_pref_mod
        if gw.preferences.preferred_provider == pid and gw.preferences.preferred_model in models:
            return gw.preferences.preferred_model
        selected_map = getattr(gw, "_provider_selected_models", None)
        if isinstance(selected_map, dict) and selected_map.get(pid) in models:
            return selected_map[pid]
        if default_model and default_model in models:
            return default_model
        return models[0]

    grok_configured = CredentialResolver.has_api_key("grok")
    grok_masked = CredentialResolver.get_masked_key("grok") if grok_configured else None
    grok_models = [m.name for m in gw.catalog.list_by_provider("grok")]
    grok_ready, grok_health_status, grok_detail = _provider_health_meta("grok", grok_configured)
    grok_active_model: Optional[str] = (
        _resolve_provider_active_model("grok", grok_models, "grok-3-mini") if grok_configured else None
    )

    deepseek_configured = CredentialResolver.has_api_key("deepseek")
    deepseek_masked = CredentialResolver.get_masked_key("deepseek") if deepseek_configured else None
    deepseek_catalog_models = [m.name for m in gw.catalog.list_by_provider("deepseek")]
    deepseek_ready, deepseek_health_status, deepseek_detail = _provider_health_meta("deepseek", deepseek_configured)
    deepseek_active_model: Optional[str] = (
        _resolve_provider_active_model(
            "deepseek",
            ["deepseek-chat", "deepseek-reasoner"],
            deepseek_catalog_models[0] if deepseek_catalog_models else "deepseek-chat",
        )
        if deepseek_configured
        else None
    )

    gemini_configured = CredentialResolver.has_api_key("gemini")
    gemini_masked = CredentialResolver.get_masked_key("gemini") if gemini_configured else None
    gemini_models = [m.name for m in gw.catalog.list_by_provider("gemini")] or list(GeminiProvider.DEFAULT_MODELS)
    gemini_ready, gemini_health_status, gemini_detail = _provider_health_meta("gemini", gemini_configured)
    gemini_active_model: Optional[str] = (
        _resolve_provider_active_model("gemini", gemini_models, "gemini-2.5-flash") if gemini_configured else None
    )

    nvidia_configured = CredentialResolver.has_api_key("nvidia")
    nvidia_masked = CredentialResolver.get_masked_key("nvidia") if nvidia_configured else None
    nvidia_models = [m.name for m in gw.catalog.list_by_provider("nvidia")] or list(NvidiaProvider.DEFAULT_MODELS)
    nvidia_ready, nvidia_health_status, nvidia_detail = _provider_health_meta("nvidia", nvidia_configured)
    nvidia_active_model: Optional[str] = (
        _resolve_provider_active_model("nvidia", nvidia_models) if nvidia_configured else None
    )

    grok_keys = CredentialResolver.get_stacked_keys_metadata("grok") if grok_configured else []
    deepseek_keys = CredentialResolver.get_stacked_keys_metadata("deepseek") if deepseek_configured else []
    gemini_keys = CredentialResolver.get_stacked_keys_metadata("gemini") if gemini_configured else []
    nvidia_keys = CredentialResolver.get_stacked_keys_metadata("nvidia") if nvidia_configured else []

    my_gpu_url = CredentialResolver.get_base_url("my_gpu")
    my_gpu_configured = bool(CredentialResolver.has_api_key("my_gpu") and my_gpu_url)
    my_gpu_masked = CredentialResolver.get_masked_key("my_gpu") if my_gpu_configured else None
    my_gpu_models = (
        [m.name for m in gw.catalog.list_by_provider("my_gpu")]
        or CredentialResolver.get_cached_models("my_gpu")
        or (list(MyGpuProvider.DEFAULT_MODELS) if my_gpu_configured else [])
    )
    my_gpu_ready, my_gpu_health_status, my_gpu_detail = _provider_health_meta("my_gpu", my_gpu_configured)
    my_gpu_active_model: Optional[str] = (
        _resolve_provider_active_model("my_gpu", my_gpu_models) if my_gpu_configured else None
    )
    my_gpu_keys = CredentialResolver.get_stacked_keys_metadata("my_gpu") if my_gpu_configured else []

    providers_list = [
        {
            "id": "grok",
            "name": "Grok (xAI)",
            "description": "xAI frontier reasoning and real-time online intelligence.",
            "implemented": True,
            "configured": grok_configured,
            "masked_key": grok_masked,
            "stacked_keys": grok_keys,
            "key_count": len(grok_keys),
            "healthy": grok_ready,
            "health_status": grok_health_status,
            "status_detail": grok_detail,
            "models": grok_models,
            "active_model": grok_active_model,
        },
        {
            "id": "deepseek",
            "name": "DeepSeek",
            "description": "DeepSeek cloud intelligence (Flash: deepseek-chat, Pro: deepseek-reasoner).",
            "implemented": True,
            "configured": deepseek_configured,
            "masked_key": deepseek_masked,
            "stacked_keys": deepseek_keys,
            "key_count": len(deepseek_keys),
            "healthy": deepseek_ready,
            "health_status": deepseek_health_status,
            "status_detail": deepseek_detail,
            "models": ["deepseek-chat", "deepseek-reasoner"],
            "active_model": deepseek_active_model,
        },
        {
            "id": "gemini",
            "name": "Google Gemini",
            "description": "Google Gemini multimodal & long-context cloud models (Flash & Pro).",
            "implemented": True,
            "configured": gemini_configured,
            "masked_key": gemini_masked,
            "stacked_keys": gemini_keys,
            "key_count": len(gemini_keys),
            "healthy": gemini_ready,
            "health_status": gemini_health_status,
            "status_detail": gemini_detail,
            "models": gemini_models,
            "active_model": gemini_active_model,
        },
        {
            "id": "nvidia",
            "name": "NVIDIA NIM",
            "description": "NVIDIA Nemotron 3.5 & MiniMax cloud endpoints.",
            "implemented": True,
            "configured": nvidia_configured,
            "masked_key": nvidia_masked,
            "stacked_keys": nvidia_keys,
            "key_count": len(nvidia_keys),
            "healthy": nvidia_ready,
            "health_status": nvidia_health_status,
            "status_detail": nvidia_detail,
            "models": nvidia_models,
            "active_model": nvidia_active_model,
        },
        {
            "id": "my_gpu",
            "name": "My GPU",
            "description": "Private serverless GPU endpoint (Modal / OpenAI-compatible HTTPS).",
            "implemented": True,
            "requires_base_url": True,
            "base_url": my_gpu_url if my_gpu_configured else None,
            "configured": my_gpu_configured,
            "masked_key": my_gpu_masked,
            "stacked_keys": my_gpu_keys,
            "key_count": len(my_gpu_keys),
            "healthy": my_gpu_ready,
            "health_status": my_gpu_health_status,
            "status_detail": my_gpu_detail if my_gpu_configured else "URL and API key not configured",
            "models": my_gpu_models,
            "active_model": my_gpu_active_model,
        },
    ]

    ready_map = {p["id"]: p for p in providers_list if p["healthy"]}
    ready_providers = list(ready_map.keys())

    active_provider: Optional[str] = None
    online_pref_prov = getattr(gw.preferences, "online_preferred_provider", None)
    if online_pref_prov and online_pref_prov in ready_map:
        active_provider = online_pref_prov
    elif gw.preferences.preferred_provider and gw.preferences.preferred_provider in ready_map:
        active_provider = gw.preferences.preferred_provider
    else:
        for pri in getattr(gw.preferences, "provider_priority", []) or []:
            if pri in ready_map:
                active_provider = pri
                break
        if active_provider is None and ready_providers:
            active_provider = ready_providers[0]

    active_model: Optional[str] = ready_map[active_provider]["active_model"] if active_provider else None

    return {
        "online_ready": bool(ready_providers),
        "active_provider": active_provider,
        "active_model": active_model,
        "active_providers": ready_providers,
        "provider_priority": list(getattr(gw.preferences, "provider_priority", []) or []),
        "cooldowns": gw.cooldown_manager.to_dict() if hasattr(gw, "cooldown_manager") else {},
        "collaborative_stacking_enabled": bool(getattr(gw.preferences, "enable_collaborative_stacking", True)),
        "adaptive_complexity_routing": bool(getattr(gw.preferences, "adaptive_complexity_routing", True)),
        "providers": providers_list,
    }


def _resolve_mode_routing_status(cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Resolve effective active provider/model for the current operating mode and per-mode routing."""
    cfg = cfg or _build_providers_config_status()
    gw = runtime.get_model_gateway()
    prefs = gw.preferences

    local_catalog = [
        m for m in gw.catalog.list_local()
        if getattr(m, "enabled", True) and m.id != "ollama:default"
    ]
    if not local_catalog:
        local_catalog = [m for m in gw.catalog.list_local() if getattr(m, "enabled", True)]

    chat_local_catalog = [
        m for m in local_catalog
        if "embed" not in (getattr(m, "name", "") or "").lower()
    ]
    general_local_catalog = [
        m for m in chat_local_catalog
        if not any(tok in (getattr(m, "name", "") or "").lower() for tok in ("ui-tars", "uitars"))
    ]
    general_local_catalog.sort(
        key=lambda m: 0 if "qwen" in (getattr(m, "name", "") or "").lower() else 1
    )
    preferred_local_pool = general_local_catalog or chat_local_catalog or local_catalog

    local_prov = getattr(prefs, "local_preferred_provider", None) or "ollama"
    local_mod = getattr(prefs, "local_preferred_model", None)
    enabled_local_names = {m.name for m in local_catalog}
    if (
        not local_mod
        or (enabled_local_names and local_mod not in enabled_local_names)
        or (chat_local_catalog and "embed" in local_mod.lower())
    ):
        matching = [m for m in preferred_local_pool if m.provider == local_prov]
        if matching:
            local_mod = matching[0].name
        elif preferred_local_pool:
            local_prov = preferred_local_pool[0].provider
            local_mod = preferred_local_pool[0].name
        else:
            local_mod = "qwen3.5-9b:latest"

    ready_map = {p["id"]: p for p in cfg.get("providers", []) if p.get("healthy")}
    saved_online_prov = getattr(prefs, "online_preferred_provider", None)
    if saved_online_prov and saved_online_prov in ready_map:
        online_prov = saved_online_prov
        online_mod = getattr(prefs, "online_preferred_model", None) or ready_map[online_prov].get("active_model")
    else:
        online_prov = cfg.get("active_provider")
        online_mod = cfg.get("active_model")

    auto_prov = getattr(prefs, "auto_preferred_provider", None)
    auto_mod = getattr(prefs, "auto_preferred_model", None)
    if not auto_prov:
        if bool(getattr(prefs, "prefer_local", True)) or _get_effective_offline_lock() == "locked" or not online_prov:
            auto_prov, auto_mod = local_prov, local_mod
        else:
            auto_prov, auto_mod = online_prov, online_mod
    elif not auto_mod:
        if auto_prov == local_prov or auto_prov == "ollama":
            auto_mod = local_mod
        elif auto_prov in ready_map:
            auto_mod = ready_map[auto_prov].get("active_model")

    op_mode = str(getattr(runtime.settings, "operating_mode", "local") or "local").lower()
    if op_mode == "local":
        eff_provider, eff_model = local_prov, local_mod
    elif op_mode == "online":
        eff_provider, eff_model = online_prov, online_mod
    else:
        eff_provider, eff_model = auto_prov, auto_mod

    return {
        "active_provider": eff_provider,
        "active_model": eff_model,
        "online_active_provider": cfg.get("active_provider"),
        "online_active_model": cfg.get("active_model"),
        "mode_routing": {
            "local": {"provider": local_prov, "model": local_mod},
            "online": {"provider": online_prov, "model": online_mod},
            "auto": {
                "provider": auto_prov,
                "model": auto_mod,
                "prefer_local": bool(getattr(prefs, "prefer_local", True)),
                "allow_cloud_fallback": bool(getattr(prefs, "allow_cloud_fallback", True)),
                "enable_collaborative_stacking": bool(getattr(prefs, "enable_collaborative_stacking", True)),
            },
        },
    }


def _count_by_status(tasks) -> Dict[str, int]:
    counts: Dict[str, int] = {}
    for t in tasks:
        counts[t.status] = counts.get(t.status, 0) + 1
    return counts


@router.get("/system/status")
async def system_status(auth: Any = Depends(require_auth)) -> Dict[str, Any]:
    oc = runtime.get_orchestrator()
    if hasattr(oc, "reconcile_orphaned_tasks"):
        await oc.reconcile_orphaned_tasks()
    acc_str = str(runtime._account_id(auth))
    tasks = [
        t
        for t in await oc.list()
        if str((getattr(t, "metadata", None) or {}).get("account_id") or (getattr(t, "metadata", None) or {}).get("owner_id") or "") == acc_str
    ]
    running_count = sum(
        1 for t in tasks if str(getattr(t.status, "value", t.status)).lower() in {"running", "verifying"}
    )
    current_session_active = sum(
        1
        for t in tasks
        if not bool((getattr(t, "metadata", None) or {}).get("prior_session", False))
        and str(getattr(t.status, "value", t.status)).lower()
        in {"created", "planning", "queued", "running", "verifying", "waiting_approval"}
    )
    cfg = _build_providers_config_status()
    routing_info = _resolve_mode_routing_status(cfg)
    return {
        "mode": runtime.settings.operating_mode,
        "autonomy_mode": runtime.settings.autonomy_mode,
        "offline_lock": _get_effective_offline_lock(),
        "online_ready": cfg["online_ready"],
        "active_provider": routing_info["active_provider"],
        "active_model": routing_info["active_model"],
        "mode_routing": routing_info["mode_routing"],
        "tasks": {
            "total": len(tasks),
            "running": running_count,
            "current_session_active": current_session_active,
            "by_status": _count_by_status(tasks),
        },
    }


@router.get("/system/modes")
async def get_modes(auth: Any = Depends(require_auth)) -> Dict[str, Any]:
    cfg = _build_providers_config_status()
    routing_info = _resolve_mode_routing_status(cfg)
    return {
        "mode": runtime.settings.operating_mode,
        "autonomy_mode": runtime.settings.autonomy_mode,
        "offline_lock": _get_effective_offline_lock(),
        "available_modes": ["local", "online", "auto"],
        "available_autonomy_modes": ["restricted", "full_autonomy"],
        "available_locks": ["unlocked", "locked"],
        "online_ready": cfg["online_ready"],
        "active_provider": routing_info["active_provider"],
        "active_model": routing_info["active_model"],
        "mode_routing": routing_info["mode_routing"],
        "allow_local_browser_egress": getattr(runtime.settings, "allow_local_browser_egress", False),
    }


@router.put("/system/modes")
async def put_modes(payload: Dict[str, Any], auth: Any = Depends(require_scope("desktop", "mobile", "admin"))) -> Dict[str, Any]:
    mode = payload.get("mode")
    autonomy_mode = payload.get("autonomy_mode")
    offline_lock = payload.get("offline_lock")
    if mode is not None and mode not in {"local", "online", "auto"}:
        return JSONResponse(status_code=400, content={"error": "invalid mode"})
    if autonomy_mode is not None and autonomy_mode not in {"restricted", "full_autonomy"}:
        return JSONResponse(status_code=400, content={"error": "invalid autonomy_mode"})
    if offline_lock is not None and offline_lock not in {"unlocked", "locked"}:
        return JSONResponse(status_code=400, content={"error": "invalid offline_lock"})
    if autonomy_mode is not None:
        runtime.settings.autonomy_mode = autonomy_mode
        os.environ["SUNDAY_AUTONOMY_MODE"] = autonomy_mode
        gw = runtime.get_model_gateway()
        gw_prefs = getattr(gw, "preferences", None)
        _emit_mode_changed_event(
            mode=runtime.settings.operating_mode,
            provider=getattr(gw_prefs, "preferred_provider", None),
            model=getattr(gw_prefs, "preferred_model", None),
            autonomy_mode=autonomy_mode,
        )
    if offline_lock is not None:
        from sunday.core.network_policy import network_policy
        from sunday.core.windows_firewall import SocketInterceptor, WindowsFirewallManager
        from sunday.intelligence.modes import OfflineLock

        lock_enum = OfflineLock(offline_lock)
        runtime.settings.offline_lock = offline_lock
        SocketInterceptor.set_active(lock_enum == OfflineLock.LOCKED)
        if lock_enum == OfflineLock.LOCKED:
            gw = runtime.get_model_gateway()
            gw.preferences.allow_cloud_fallback = False

        if lock_enum == OfflineLock.LOCKED and WindowsFirewallManager.is_elevated():
            WindowsFirewallManager.apply_firewall_block()
        elif lock_enum == OfflineLock.UNLOCKED and WindowsFirewallManager.is_elevated():
            WindowsFirewallManager.remove_firewall_block()

        fw_status = WindowsFirewallManager.get_enforcement_status(requested_lock=offline_lock)
        level = "os_level" if fw_status.get("rule_active") else "app_level"
        network_policy.state_store.save(
            lock_enum,
            reason=payload.get("reason", "API toggle"),
            enforcement_level=level,
        )

    if mode is not None:
        effective_lock = _get_effective_offline_lock()
        if mode in {"online", "auto"} and effective_lock == "locked":
            return JSONResponse(
                status_code=409,
                content={
                    "error": "offline_lock_active",
                    "detail": "Cannot switch to online or auto mode while Offline Lock is active.",
                    "mode": runtime.settings.operating_mode,
                    "offline_lock": "locked",
                },
            )
        runtime.settings.operating_mode = mode
        gw = runtime.get_model_gateway()
        if mode == "online":
            gw.preferences.prefer_local = False
            gw.preferences.allow_cloud_fallback = True
            from sunday.intelligence.model_catalog import HealthStatus

            for prov_name in ("grok", "deepseek", "gemini", "nvidia", "my_gpu", "openai", "anthropic"):
                rec = gw.health_monitor.get_record(prov_name)
                if rec and rec.status == HealthStatus.LOCAL_POLICY_BLOCKED:
                    gw.health_monitor._cache.pop(prov_name, None)
            if hasattr(gw, "sync_all_configured_online_providers"):
                gw.sync_all_configured_online_providers()
            saved_on_prov = getattr(gw.preferences, "online_preferred_provider", None)
            if saved_on_prov and gw.credential_resolver.has_api_key(saved_on_prov):
                gw.preferences.preferred_provider = saved_on_prov
                gw.preferences.preferred_model = getattr(gw.preferences, "online_preferred_model", None) or gw.preferences.preferred_model
            if not gw.preferences.preferred_provider or not gw.credential_resolver.has_api_key(gw.preferences.preferred_provider):
                for cand in list(gw.preferences.provider_priority or []) + ["grok", "deepseek", "gemini", "nvidia", "my_gpu"]:
                    if gw.credential_resolver.has_api_key(cand) and (cand != "my_gpu" or gw.credential_resolver.get_base_url("my_gpu")):
                        gw.preferences.preferred_provider = cand
                        entries = gw.catalog.list_by_provider(cand)
                        names = [e.name for e in entries]
                        if cand == "grok":
                            gw.preferences.preferred_model = "grok-3-mini" if "grok-3-mini" in names else (names[0] if names else None)
                        elif cand == "gemini":
                            gw.preferences.preferred_model = "gemini-2.5-flash" if "gemini-2.5-flash" in names else (names[0] if names else None)
                        elif cand == "deepseek":
                            gw.preferences.preferred_model = names[0] if names else "deepseek-chat"
                        elif cand in {"nvidia", "my_gpu"}:
                            gw.preferences.preferred_model = names[0] if names else None
                        break
        elif mode == "auto":
            from sunday.intelligence.model_catalog import HealthStatus

            for prov_name in ("grok", "deepseek", "gemini", "nvidia", "my_gpu", "openai", "anthropic"):
                rec = gw.health_monitor.get_record(prov_name)
                if rec and rec.status == HealthStatus.LOCAL_POLICY_BLOCKED:
                    gw.health_monitor._cache.pop(prov_name, None)
            if hasattr(gw, "sync_all_configured_online_providers"):
                gw.sync_all_configured_online_providers()
            auto_prov = getattr(gw.preferences, "auto_preferred_provider", None)
            auto_mod = getattr(gw.preferences, "auto_preferred_model", None)
            if not auto_prov:
                has_deepseek = False
                try:
                    has_deepseek = bool(
                        (hasattr(gw, "credential_resolver") and gw.credential_resolver.has_api_key("deepseek"))
                        or (hasattr(gw, "catalog") and gw.catalog.list_by_provider("deepseek"))
                    )
                except Exception as exc:
                    logger.debug("DeepSeek auto-default check skipped: %s", exc)
                    has_deepseek = False
                if has_deepseek:
                    auto_prov = "deepseek"
                    sel_map = getattr(gw, "_provider_selected_models", {}) or {}
                    auto_mod = (
                        auto_mod
                        or sel_map.get("deepseek")
                        or getattr(gw.preferences, "deepseek_selected_model", None)
                        or "deepseek-chat"
                    )
            gw.preferences.allow_cloud_fallback = True
            gw.preferences.preferred_provider = auto_prov
            gw.preferences.preferred_model = auto_mod
            gw.preferences.prefer_local = (auto_prov == "ollama")
        elif mode == "local":
            gw.preferences.prefer_local = True
            gw.preferences.allow_cloud_fallback = False
            gw.preferences.preferred_provider = getattr(gw.preferences, "local_preferred_provider", None) or "ollama"
            gw.preferences.preferred_model = getattr(gw.preferences, "local_preferred_model", None)
        _emit_mode_changed_event(
            mode=mode,
            provider=gw.preferences.preferred_provider,
            model=gw.preferences.preferred_model,
            autonomy_mode=runtime.settings.autonomy_mode,
        )

    allow_local_browser_egress = payload.get("allow_local_browser_egress")
    if allow_local_browser_egress is not None:
        runtime.settings.allow_local_browser_egress = bool(allow_local_browser_egress)
        os.environ["SUNDAY_ALLOW_LOCAL_BROWSER_EGRESS"] = "1" if allow_local_browser_egress else "0"

    runtime._save_runtime_routing_state()

    cfg = _build_providers_config_status(sync_online=False)
    routing_info = _resolve_mode_routing_status(cfg)
    return {
        "mode": runtime.settings.operating_mode,
        "autonomy_mode": runtime.settings.autonomy_mode,
        "offline_lock": _get_effective_offline_lock(),
        "available_autonomy_modes": ["restricted", "full_autonomy"],
        "online_ready": cfg["online_ready"],
        "active_provider": routing_info["active_provider"],
        "active_model": routing_info["active_model"],
        "mode_routing": routing_info["mode_routing"],
        "allow_local_browser_egress": getattr(runtime.settings, "allow_local_browser_egress", False),
    }


@router.get("/security/offline-lock")
async def get_offline_lock_status(auth: Any = Depends(require_auth)) -> Dict[str, Any]:
    """Retrieve detailed OFFLINE LOCK security status, OS-level firewall state, and blocked logs."""
    from sunday.core.network_policy import network_policy
    from sunday.core.windows_firewall import WindowsFirewallManager

    state = network_policy.state_store.load()
    fw = WindowsFirewallManager.get_enforcement_status(requested_lock=state.offline_lock.value)
    blocked = network_policy.get_blocked_attempts(limit=20)
    return {
        "offline_lock": state.offline_lock.value,
        "locked_at": state.locked_at,
        "reason": state.reason,
        "enforcement_state": fw["enforcement_state"] if state.offline_lock.value == "locked" else "UNLOCKED",
        "enforcement_level": fw["enforcement_level"] if state.offline_lock.value == "locked" else "unlocked",
        "firewall": fw,
        "blocked_attempts": blocked,
    }


@router.post("/security/offline-lock")
async def set_offline_lock(payload: Dict[str, Any], auth: Any = Depends(require_scope("desktop", "mobile", "admin"))) -> Dict[str, Any]:
    """Toggle OFFLINE LOCK with reason and attempt Windows Firewall orchestration."""
    lock_str = payload.get("offline_lock")
    reason = payload.get("reason", "Operator explicit action")
    if lock_str not in {"locked", "unlocked"}:
        return JSONResponse(status_code=400, content={"error": "offline_lock must be 'locked' or 'unlocked'"})

    from sunday.core.network_policy import network_policy
    from sunday.core.windows_firewall import SocketInterceptor, WindowsFirewallManager
    from sunday.intelligence.modes import OfflineLock

    lock_enum = OfflineLock(lock_str)
    runtime.settings.offline_lock = lock_str
    SocketInterceptor.set_active(lock_enum == OfflineLock.LOCKED)

    fw_result = None
    if lock_enum == OfflineLock.LOCKED:
        if WindowsFirewallManager.is_elevated():
            fw_result = WindowsFirewallManager.apply_firewall_block()
    else:
        if WindowsFirewallManager.is_elevated():
            fw_result = WindowsFirewallManager.remove_firewall_block()

    fw = WindowsFirewallManager.get_enforcement_status(requested_lock=lock_str)
    level = "os_level" if fw.get("rule_active") else "app_level"
    state = network_policy.state_store.save(lock_enum, reason=reason, enforcement_level=level)

    return {
        "offline_lock": state.offline_lock.value,
        "locked_at": state.locked_at,
        "reason": state.reason,
        "enforcement_state": fw["enforcement_state"] if lock_enum == OfflineLock.LOCKED else "UNLOCKED",
        "enforcement_level": fw["enforcement_level"] if lock_enum == OfflineLock.LOCKED else "unlocked",
        "firewall": fw,
        "firewall_action_result": fw_result,
    }
