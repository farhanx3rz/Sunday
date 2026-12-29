"""Model catalog, provider credentials, routing preview, preferences, and history router."""
from __future__ import annotations

from datetime import datetime, timezone
import logging
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel

from sunday.api.routers.system_modes import (
    _build_providers_config_status,
    _emit_mode_changed_event,
    _get_effective_offline_lock,
    _resolve_mode_routing_status,
)
from sunday.core.security import require_auth, require_scope
from sunday.api import runtime

logger = logging.getLogger("sunday.api.routers.models_routing")

router = APIRouter(tags=["models"])


class ProviderConfigConnectRequest(BaseModel):
    provider: str = "grok"
    api_key: str
    base_url: Optional[str] = None
    activate_online: bool = True
    preferred_model: Optional[str] = None
    append_key: bool = False


class CatalogModelToggleRequest(BaseModel):
    model_id: str
    enabled: bool


class RoutingPreviewRequest(BaseModel):
    prompt: str
    operating_mode: Optional[str] = None
    offline_lock: Optional[str] = None
    category: Optional[str] = None
    privacy_level: Optional[str] = None
    provider: Optional[str] = None
    model: Optional[str] = None
    hints: Optional[Dict[str, Any]] = None


async def _discover_local_ollama_if_needed(gw: Any) -> None:
    """Populate local Ollama models into catalog when only ollama:default exists."""
    if not (hasattr(gw, "catalog") and hasattr(gw, "discover_models_async")):
        return
    if [m for m in gw.catalog.list_local() if m.id != "ollama:default"]:
        return
    try:
        discovered = await gw.discover_models_async("ollama")
        if discovered:
            gw.catalog.remove("ollama:default")
    except Exception as exc:
        logger.debug("Ollama discovery skipped: %s", exc)


@router.get("/models")
async def list_models(auth: Any = Depends(require_auth)) -> Dict[str, Any]:
    gw = runtime.get_model_gateway()
    await _discover_local_ollama_if_needed(gw)
    providers = [p.name for p in gw.registry.list_providers()]
    provider_details = [
        {
            "name": p.name,
            "display_name": p.display_name,
            "is_local": p.is_local,
            "capabilities": [c.value for c in p.supported_capabilities],
            "base_url": getattr(p, "base_url", None),
        }
        for p in gw.registry.list_providers()
    ]
    from sunday.intelligence.credentials import CredentialResolver
    from sunday.intelligence.model_catalog import HealthStatus, ModelHealth

    effective_lock = _get_effective_offline_lock()
    models = []
    for m in gw.catalog.list():
        if m.id == "ollama:default":
            continue
        if not m.is_local and not getattr(m, "enabled", True):
            continue
        if m.health == ModelHealth.UNHEALTHY or m.health_status in {
            HealthStatus.UNAVAILABLE,
            HealthStatus.AUTHENTICATION_FAILURE,
        }:
            continue
        if not m.is_local:
            if effective_lock == "locked" or not CredentialResolver.has_api_key(m.provider):
                continue
        else:
            rec = gw.health_monitor.get_record(m.provider)
            if rec is not None and rec.status == HealthStatus.UNAVAILABLE:
                continue
        models.append(m.to_dict())
    return {
        "providers": providers,
        "provider_details": provider_details,
        "models": models,
        "default_provider": "ollama",
        "note": "Model discovery queries active providers and registers models in the catalog.",
    }


@router.put("/models/catalog/toggle")
@router.post("/models/catalog/toggle")
async def toggle_catalog_model(
    payload: CatalogModelToggleRequest,
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    """Enable or disable a model entry in the ModelCatalog (excluded from routing when disabled)."""
    gw = runtime.get_model_gateway()
    await _discover_local_ollama_if_needed(gw)

    entry = gw.catalog.set_enabled(payload.model_id, payload.enabled)
    if entry is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Model '{payload.model_id}' not found in catalog",
        )
    runtime._save_runtime_routing_state(gw)
    return {
        "model": entry.to_dict(),
        "models": [m.to_dict() for m in gw.catalog.list()],
    }


@router.get("/models/health")
async def models_health(
    provider: Optional[str] = Query(default=None),
    model: Optional[str] = Query(default=None),
    force_refresh: bool = Query(default=False),
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    gw = runtime.get_model_gateway()
    target_provider = provider or "ollama"
    record = await gw.check_health(
        provider=target_provider,
        model=model,
        force_refresh=force_refresh,
        operating_mode=runtime.settings.operating_mode,
        offline_lock=runtime.settings.offline_lock,
    )
    all_records = await gw.check_all_health(
        force_refresh=force_refresh,
        operating_mode=runtime.settings.operating_mode,
        offline_lock=runtime.settings.offline_lock,
    )
    ollama_rec = all_records.get("ollama") or (record if target_provider == "ollama" else None)
    if force_refresh and ollama_rec is not None and ollama_rec.healthy:
        try:
            await gw.discover_models_async("ollama")
        except Exception as exc:
            logger.debug("Ollama force refresh discovery skipped: %s", exc)
    target_inst = gw.registry.get(target_provider)
    return {
        "provider": target_provider,
        "base_url": getattr(target_inst, "base_url", None) if target_inst else None,
        "healthy": record.healthy,
        "status": record.status.value,
        "message": record.message,
        "latency_ms": record.latency_ms,
        "checked_at": record.checked_at.isoformat() if record.checked_at else None,
        "providers": {k: v.to_dict() for k, v in all_records.items()},
    }


@router.get("/models/providers/config")
async def get_provider_configs(auth: Any = Depends(require_auth)) -> Dict[str, Any]:
    """Return online provider configuration status with masked keys only (never raw secrets)."""
    return _build_providers_config_status()


@router.post("/models/providers/config")
async def connect_online_provider(
    payload: ProviderConfigConnectRequest,
    request: Request,
    auth: Any = Depends(require_scope("desktop", "mobile", "admin")),
) -> Dict[str, Any]:
    """Validate, encrypt, and configure an online intelligence provider API key."""
    from sunday.core.audit import AuditEvent, AuditEventType, log_config_changed, redact_secrets
    from sunday.intelligence.credentials import CredentialResolver
    from sunday.intelligence.health import HealthCheckRecord
    from sunday.intelligence.model_catalog import HealthStatus
    from sunday.intelligence.providers.openai_compatible import (
        DeepSeekProvider,
        GeminiProvider,
        GrokProvider,
        MyGpuProvider,
        NvidiaProvider,
        validate_my_gpu_url,
    )

    provider_id = payload.provider.strip().lower()
    if provider_id == "xai":
        provider_id = "grok"
    elif provider_id in {"google", "google_gemini"}:
        provider_id = "gemini"
    elif provider_id in {"nvidia_nim", "nim"}:
        provider_id = "nvidia"
    elif provider_id in {"my-gpu", "mygpu"}:
        provider_id = "my_gpu"
    if provider_id not in {"grok", "deepseek", "gemini", "nvidia", "my_gpu"}:
        raise HTTPException(status_code=400, detail=f"Unsupported online provider: {provider_id}")

    api_key = payload.api_key.strip()
    if not api_key:
        raise HTTPException(status_code=400, detail="API key must not be empty.")

    if _get_effective_offline_lock() == "locked":
        raise HTTPException(
            status_code=409,
            detail="Offline Lock is engaged. Disengage Offline Lock before connecting an external provider.",
        )

    blocked = runtime._strict_local_profile_rejection("connect online provider", provider_id)
    if blocked is not None:
        raise HTTPException(status_code=403, detail="Strict local-only profile blocks external provider activation.")

    normalized_my_gpu_url: Optional[str] = None
    if provider_id == "my_gpu":
        raw_url = (payload.base_url or "").strip() or (CredentialResolver.get_base_url("my_gpu") or "")
        try:
            normalized_my_gpu_url = validate_my_gpu_url(raw_url)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        probe = MyGpuProvider(base_url=normalized_my_gpu_url, api_key=api_key)
        health_res, discovered_my_gpu = await probe.connect_probe()
    elif provider_id == "deepseek":
        probe = DeepSeekProvider(api_key=api_key)
        health_res = await probe.health()
    elif provider_id == "gemini":
        probe = GeminiProvider(api_key=api_key)
        health_res = await probe.health()
    elif provider_id == "nvidia":
        probe = NvidiaProvider(api_key=api_key)
        health_res = await probe.health()
    else:
        probe = GrokProvider(api_key=api_key)
        health_res = await probe.health()
    request_id = request.headers.get("x-request-id")

    if not health_res.healthy:
        safe_msg = redact_secrets(health_res.message or f"Failed to validate {provider_id} API key.")
        AuditEvent(
            event_type=AuditEventType.CONFIG_CHANGED,
            action="validate_online_provider",
            outcome="failure",
            details={"provider": provider_id, "reason": safe_msg},
            request_id=request_id,
        ).log()
        status_code = 401 if health_res.status == HealthStatus.AUTHENTICATION_FAILURE else 400
        raise HTTPException(status_code=status_code, detail=safe_msg)

    gw = runtime.get_model_gateway()
    CredentialResolver.set_api_key(provider_id, api_key, append=bool(payload.append_key))

    if provider_id == "my_gpu":
        assert normalized_my_gpu_url is not None
        CredentialResolver.set_base_url("my_gpu", normalized_my_gpu_url)
        discovered = discovered_my_gpu
        CredentialResolver.set_cached_models("my_gpu", [e.name for e in discovered])
        entries = gw.sync_my_gpu_models(discovered if discovered else None, selected_model=payload.preferred_model)
        available_names = [e.name for e in entries]
        if payload.preferred_model and payload.preferred_model.strip() in available_names:
            primary_model = payload.preferred_model.strip()
        elif available_names:
            primary_model = available_names[0]
        else:
            primary_model = MyGpuProvider.DEFAULT_MODELS[0]
        if hasattr(gw, "_provider_selected_models"):
            gw._provider_selected_models["my_gpu"] = primary_model
        default_msg = "Connected to My GPU"
    elif provider_id == "deepseek":
        primary_model = DeepSeekProvider.normalize_selected_model(payload.preferred_model)
        gw.sync_deepseek_models(selected_model=primary_model)
        default_msg = "Connected to DeepSeek"
    elif provider_id == "gemini":
        discovered = await probe.discover_models()
        primary_model = GeminiProvider.normalize_selected_model(payload.preferred_model)
        entries = gw.sync_gemini_models(discovered if discovered else None, selected_model=primary_model)
        available_names = [e.name for e in entries]
        if primary_model not in available_names and available_names:
            primary_model = "gemini-2.5-flash" if "gemini-2.5-flash" in available_names else available_names[0]
        default_msg = "Connected to Google Gemini"
    elif provider_id == "nvidia":
        discovered = await probe.discover_models()
        entries = gw.sync_nvidia_models(discovered if discovered else None)
        available_names = [e.name for e in entries]
        if payload.preferred_model and payload.preferred_model in available_names:
            primary_model = payload.preferred_model
        elif "nvidia/nemotron-3.5-super-vl-120b-a12b" in available_names:
            primary_model = "nvidia/nemotron-3.5-super-vl-120b-a12b"
        else:
            primary_model = available_names[0] if available_names else "nvidia/nemotron-3.5-super-vl-120b-a12b"
        default_msg = "Connected to NVIDIA NIM"
    else:
        discovered = await probe.discover_models()
        entries = gw.sync_grok_models(discovered if discovered else None)
        available_names = [e.name for e in entries]
        if payload.preferred_model and payload.preferred_model in available_names:
            primary_model = payload.preferred_model
        elif "grok-3-mini" in available_names:
            primary_model = "grok-3-mini"
        else:
            primary_model = available_names[0] if available_names else "grok-3-mini"
        default_msg = "Connected to Grok (xAI)"

    if hasattr(gw, "sync_all_configured_online_providers"):
        gw.sync_all_configured_online_providers()

    now_utc = datetime.now(timezone.utc)
    gw.health_monitor._cache[provider_id] = HealthCheckRecord(
        provider=provider_id,
        status=HealthStatus.AVAILABLE,
        healthy=True,
        message=redact_secrets(health_res.message) or default_msg,
        checked_at=now_utc,
        last_success_at=now_utc,
    )

    gw.preferences.preferred_provider = provider_id
    gw.preferences.preferred_model = primary_model
    gw.preferences.online_preferred_provider = provider_id
    gw.preferences.online_preferred_model = primary_model
    if hasattr(gw, "_provider_selected_models"):
        gw._provider_selected_models[provider_id] = primary_model
    existing_priority = [p for p in (gw.preferences.provider_priority or []) if p != provider_id]
    gw.preferences.provider_priority = [provider_id] + existing_priority

    if payload.activate_online:
        runtime.settings.operating_mode = "online"
        gw.preferences.prefer_local = False
        gw.preferences.allow_cloud_fallback = True
        _emit_mode_changed_event(mode="online", provider=provider_id, model=primary_model)

    log_config_changed(
        config_key=f"provider_credentials.{provider_id}",
        old_value="unconfigured",
        new_value="configured",
        request_id=request_id,
    )
    runtime._save_runtime_routing_state(gw)

    cfg = _build_providers_config_status()
    return {
        **cfg,
        "mode": runtime.settings.operating_mode,
        "offline_lock": _get_effective_offline_lock(),
    }


@router.delete("/models/providers/config/{provider_name}")
async def remove_online_provider(
    provider_name: str,
    request: Request,
    key_id: Optional[str] = Query(default=None),
    auth: Any = Depends(require_scope("desktop", "mobile", "admin")),
) -> Dict[str, Any]:
    """Remove a configured external provider key (or one stacked key_id) and safely revert to LOCAL mode if needed."""
    from sunday.core.audit import log_config_changed
    from sunday.intelligence.credentials import CredentialResolver

    norm = provider_name.strip().lower()
    if norm == "xai":
        norm = "grok"
    elif norm in {"google", "google_gemini"}:
        norm = "gemini"
    elif norm in {"nvidia_nim", "nim"}:
        norm = "nvidia"
    elif norm in {"my-gpu", "mygpu"}:
        norm = "my_gpu"
    if norm not in {"grok", "openai", "anthropic", "deepseek", "gemini", "nvidia", "my_gpu"}:
        raise HTTPException(status_code=400, detail=f"Unsupported provider: {provider_name}")

    CredentialResolver.delete_api_key(norm, key_id=key_id)
    gw = runtime.get_model_gateway()
    if not CredentialResolver.has_api_key(norm):
        gw.clear_provider_models(norm)
        gw.health_monitor._cache.pop(norm, None)
        if getattr(gw.preferences, "provider_priority", None):
            gw.preferences.provider_priority = [p for p in gw.preferences.provider_priority if p != norm]
        if gw.preferences.preferred_provider == norm:
            gw.preferences.preferred_provider = None
            gw.preferences.preferred_model = None
        if getattr(gw.preferences, "online_preferred_provider", None) == norm:
            gw.preferences.online_preferred_provider = None
            gw.preferences.online_preferred_model = None
        if getattr(gw.preferences, "auto_preferred_provider", None) == norm:
            gw.preferences.auto_preferred_provider = None
            gw.preferences.auto_preferred_model = None

    cfg = _build_providers_config_status()
    if gw.preferences.preferred_provider is None and cfg.get("active_provider"):
        gw.preferences.preferred_provider = cfg["active_provider"]
        gw.preferences.preferred_model = cfg.get("active_model")
    if getattr(gw.preferences, "online_preferred_provider", None) is None and cfg.get("active_provider"):
        gw.preferences.online_preferred_provider = cfg["active_provider"]
        gw.preferences.online_preferred_model = cfg.get("active_model")
    if runtime.settings.operating_mode == "online" and not cfg["online_ready"]:
        runtime.settings.operating_mode = "local"
        gw.preferences.prefer_local = True
        _emit_mode_changed_event(mode="local", reason="online_provider_removed")

    log_config_changed(
        config_key=f"provider_credentials.{norm}",
        old_value="configured",
        new_value="removed" if not CredentialResolver.has_api_key(norm) else f"removed_key:{key_id}",
        request_id=request.headers.get("x-request-id"),
    )
    runtime._save_runtime_routing_state(gw)

    return {
        **cfg,
        "mode": runtime.settings.operating_mode,
        "offline_lock": _get_effective_offline_lock(),
    }


@router.put("/models/providers/config/{provider_name}/primary")
async def set_primary_online_provider(
    provider_name: str,
    payload: Optional[Dict[str, Any]] = None,
    auth: Any = Depends(require_scope("desktop", "mobile", "admin")),
) -> Dict[str, Any]:
    """Promote a configured provider (and optionally one of its stacked keys/models) as Primary."""
    from sunday.intelligence.credentials import CredentialResolver
    from sunday.intelligence.providers.openai_compatible import DeepSeekProvider, GeminiProvider

    norm = provider_name.strip().lower()
    if norm == "xai":
        norm = "grok"
    elif norm in {"google", "google_gemini"}:
        norm = "gemini"
    elif norm in {"nvidia_nim", "nim"}:
        norm = "nvidia"
    elif norm in {"my-gpu", "mygpu"}:
        norm = "my_gpu"
    if norm not in {"grok", "deepseek", "gemini", "nvidia", "my_gpu"}:
        raise HTTPException(status_code=400, detail=f"Unsupported online provider: {provider_name}")
    if not CredentialResolver.has_api_key(norm) or (norm == "my_gpu" and not CredentialResolver.get_base_url("my_gpu")):
        raise HTTPException(status_code=404, detail=f"Provider '{norm}' is not configured.")

    body = payload or {}
    key_id = body.get("key_id")
    if isinstance(key_id, str) and key_id.strip():
        CredentialResolver.set_primary_api_key(norm, key_id.strip())

    gw = runtime.get_model_gateway()
    gw.preferences.preferred_provider = norm
    gw.preferences.online_preferred_provider = norm
    rest = [p for p in (gw.preferences.provider_priority or []) if p != norm]
    gw.preferences.provider_priority = [norm] + rest

    pref_model = body.get("preferred_model")
    raw_model = pref_model.strip() if isinstance(pref_model, str) else ""
    if raw_model.lower().startswith(f"{norm}:"):
        raw_model = raw_model.split(":", 1)[1].strip()

    chosen: Optional[str] = None
    if raw_model:
        if norm == "deepseek":
            chosen = DeepSeekProvider.normalize_selected_model(raw_model)
            gw.sync_deepseek_models(selected_model=chosen)
        elif norm == "gemini":
            chosen = GeminiProvider.normalize_selected_model(raw_model)
        elif norm == "my_gpu":
            chosen = raw_model
            gw.sync_my_gpu_models(selected_model=chosen)
        else:
            chosen = raw_model
    else:
        entries = gw.catalog.list_by_provider(norm)
        if entries:
            chosen = entries[0].name
        elif norm == "deepseek":
            chosen = "deepseek-chat"
        elif norm == "gemini":
            chosen = "gemini-2.5-flash"

    if chosen:
        gw.preferences.preferred_model = chosen
        gw.preferences.online_preferred_model = chosen
        if hasattr(gw, "_provider_selected_models"):
            gw._provider_selected_models[norm] = chosen

    online_providers = {"grok", "deepseek", "gemini", "nvidia", "my_gpu"}
    auto_prov = getattr(gw.preferences, "auto_preferred_provider", None)
    if auto_prov in online_providers or str(getattr(runtime.settings, "operating_mode", "") or "").lower() == "auto":
        gw.preferences.auto_preferred_provider = norm
        if chosen:
            gw.preferences.auto_preferred_model = chosen

    if body.get("activate_online"):
        runtime.settings.operating_mode = "online"
        gw.preferences.prefer_local = False
        gw.preferences.allow_cloud_fallback = True
    _emit_mode_changed_event(
        mode=runtime.settings.operating_mode,
        provider=norm,
        model=gw.preferences.preferred_model,
    )

    runtime._save_runtime_routing_state(gw)
    cfg = _build_providers_config_status()
    return {
        **cfg,
        "mode": runtime.settings.operating_mode,
        "offline_lock": _get_effective_offline_lock(),
    }


@router.post("/models/routing/preview")
async def preview_routing_post(
    req: RoutingPreviewRequest,
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    """Preview model routing decision via POST body without executing model inference."""
    blocked = runtime._strict_local_profile_rejection(req.prompt, req.provider)
    if blocked:
        return blocked
    gw = runtime.get_model_gateway()
    await _discover_local_ollama_if_needed(gw)
    hints = req.hints or {}
    if req.category:
        hints["category"] = req.category
    if req.privacy_level:
        hints["privacy_level"] = req.privacy_level

    try:
        from sunday.intelligence.modes import OfflineLock, OperatingMode

        decision = gw.preview(
            prompt=req.prompt,
            hints=hints,
            operating_mode=OperatingMode(req.operating_mode) if req.operating_mode else None,
            offline_lock=OfflineLock(req.offline_lock) if req.offline_lock else None,
            requested_provider=req.provider,
            requested_model=req.model,
        )
        data = decision.to_dict()
        data["eligible"] = True
        return data
    except Exception as exc:
        reasons = getattr(exc, "reasons", {})
        return {
            "eligible": False,
            "error": str(exc),
            "reasons": reasons,
            "operating_mode": req.operating_mode or runtime.settings.operating_mode,
            "offline_lock": req.offline_lock or runtime.settings.offline_lock,
        }


@router.get("/models/routing/preview")
async def preview_routing(
    prompt: str = Query(..., description="Prompt or task description to preview routing for"),
    category: Optional[str] = Query(default=None),
    privacy_level: Optional[str] = Query(default=None),
    provider: Optional[str] = Query(default=None),
    model: Optional[str] = Query(default=None),
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    """Preview model routing decision without executing model inference."""
    blocked = runtime._strict_local_profile_rejection(prompt, provider)
    if blocked:
        return blocked
    gw = runtime.get_model_gateway()
    await _discover_local_ollama_if_needed(gw)
    hints = {}
    if category:
        hints["category"] = category
    if privacy_level:
        hints["privacy_level"] = privacy_level

    try:
        decision = gw.preview(
            prompt=prompt,
            hints=hints,
            requested_provider=provider,
            requested_model=model,
        )
        data = decision.to_dict()
        data["eligible"] = True
        return data
    except Exception as exc:
        reasons = getattr(exc, "reasons", {})
        return {
            "eligible": False,
            "error": str(exc),
            "reasons": reasons,
            "operating_mode": runtime.settings.operating_mode,
            "offline_lock": runtime.settings.offline_lock,
        }


@router.get("/models/routing/preferences")
async def get_routing_preferences(auth: Any = Depends(require_auth)) -> Dict[str, Any]:
    """Get active user model routing preferences."""
    gw = runtime.get_model_gateway()
    return gw.preferences.to_dict()


@router.put("/models/routing/preferences")
async def update_routing_preferences(
    payload: Dict[str, Any],
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    """Update user model routing preferences."""
    gw = runtime.get_model_gateway()
    pref = gw.preferences
    if "prefer_local" in payload and isinstance(payload["prefer_local"], bool):
        pref.prefer_local = payload["prefer_local"]
    if "prefer_fast" in payload and isinstance(payload["prefer_fast"], bool):
        pref.prefer_fast = payload["prefer_fast"]
    if "prefer_cost" in payload and isinstance(payload["prefer_cost"], bool):
        pref.prefer_cost = payload["prefer_cost"]
    if "preferred_provider" in payload:
        pref.preferred_provider = payload["preferred_provider"] or None
    if "preferred_model" in payload:
        raw_pm = str(payload["preferred_model"] or "").strip()
        if raw_pm and pref.preferred_provider and raw_pm.lower().startswith(f"{pref.preferred_provider}:"):
            raw_pm = raw_pm.split(":", 1)[1].strip()
        pref.preferred_model = raw_pm if raw_pm and "embed" not in raw_pm.lower() else None
    if "local_preferred_provider" in payload:
        pref.local_preferred_provider = (
            str(payload["local_preferred_provider"]).strip().lower() or None
            if payload["local_preferred_provider"]
            else None
        )
    if "local_preferred_model" in payload:
        raw_lm = str(payload["local_preferred_model"] or "").strip()
        if raw_lm and "embed" not in raw_lm.lower():
            pref.local_preferred_model = raw_lm
        elif not raw_lm:
            pref.local_preferred_model = None
    if "online_preferred_provider" in payload:
        pref.online_preferred_provider = (
            str(payload["online_preferred_provider"]).strip().lower() or None
            if payload["online_preferred_provider"]
            else None
        )
    if "online_preferred_model" in payload:
        raw_om = str(payload["online_preferred_model"] or "").strip()
        if raw_om and pref.online_preferred_provider and raw_om.lower().startswith(f"{pref.online_preferred_provider}:"):
            raw_om = raw_om.split(":", 1)[1].strip()
        pref.online_preferred_model = raw_om or None
    if "auto_preferred_provider" in payload:
        pref.auto_preferred_provider = (
            str(payload["auto_preferred_provider"]).strip().lower() or None
            if payload["auto_preferred_provider"]
            else None
        )
    if "auto_preferred_model" in payload:
        raw_am = str(payload["auto_preferred_model"] or "").strip()
        if raw_am and pref.auto_preferred_provider and raw_am.lower().startswith(f"{pref.auto_preferred_provider}:"):
            raw_am = raw_am.split(":", 1)[1].strip()
        pref.auto_preferred_model = raw_am or None
    if "provider_priority" in payload and isinstance(payload["provider_priority"], list):
        pref.provider_priority = [str(p).strip().lower() for p in payload["provider_priority"] if str(p).strip()]
    if "allow_cloud_fallback" in payload and isinstance(payload["allow_cloud_fallback"], bool):
        pref.allow_cloud_fallback = payload["allow_cloud_fallback"]
    if "allow_cloud_for_sensitive" in payload and isinstance(payload["allow_cloud_for_sensitive"], bool):
        pref.allow_cloud_for_sensitive = payload["allow_cloud_for_sensitive"]
    if "enable_collaborative_stacking" in payload and isinstance(payload["enable_collaborative_stacking"], bool):
        pref.enable_collaborative_stacking = payload["enable_collaborative_stacking"]
    if "adaptive_complexity_routing" in payload and isinstance(payload["adaptive_complexity_routing"], bool):
        pref.adaptive_complexity_routing = payload["adaptive_complexity_routing"]
    if "max_cost_per_request" in payload:
        pref.max_cost_per_request = payload["max_cost_per_request"]

    mode = (getattr(runtime.settings, "operating_mode", "local") or "local").strip().lower()
    if mode not in {"local", "online", "auto"}:
        mode = "local"

    if mode == "local" and ("local_preferred_provider" in payload or "local_preferred_model" in payload):
        pref.preferred_provider = pref.local_preferred_provider or "ollama"
        pref.preferred_model = pref.local_preferred_model
    elif mode == "online" and ("online_preferred_provider" in payload or "online_preferred_model" in payload):
        pref.preferred_provider = pref.online_preferred_provider
        pref.preferred_model = pref.online_preferred_model
    elif mode == "auto" and ("auto_preferred_provider" in payload or "auto_preferred_model" in payload):
        pref.preferred_provider = pref.auto_preferred_provider
        pref.preferred_model = pref.auto_preferred_model
    elif "preferred_provider" in payload or "preferred_model" in payload:
        if mode == "local" and "local_preferred_provider" not in payload and "local_preferred_model" not in payload:
            if not pref.preferred_provider or pref.preferred_provider == "ollama":
                pref.local_preferred_provider = pref.preferred_provider or "ollama"
                pref.local_preferred_model = pref.preferred_model
        elif mode == "online" and "online_preferred_provider" not in payload and "online_preferred_model" not in payload:
            if not pref.preferred_provider or pref.preferred_provider in {"grok", "deepseek", "gemini", "nvidia", "my_gpu"}:
                pref.online_preferred_provider = pref.preferred_provider
                pref.online_preferred_model = pref.preferred_model
        elif mode == "auto" and "auto_preferred_provider" not in payload and "auto_preferred_model" not in payload:
            pref.auto_preferred_provider = pref.preferred_provider
            pref.auto_preferred_model = pref.preferred_model

    if gw.credential_resolver.has_api_key("deepseek"):
        from sunday.intelligence.providers.openai_compatible import DeepSeekProvider

        for p_attr, m_attr in (
            ("preferred_provider", "preferred_model"),
            ("online_preferred_provider", "online_preferred_model"),
            ("auto_preferred_provider", "auto_preferred_model"),
        ):
            if getattr(pref, p_attr, None) == "deepseek":
                chosen_ds = DeepSeekProvider.normalize_selected_model(getattr(pref, m_attr, None))
                setattr(pref, m_attr, chosen_ds)
                if p_attr in {"preferred_provider", "online_preferred_provider"}:
                    gw.sync_deepseek_models(selected_model=chosen_ds)

    if gw.credential_resolver.has_api_key("gemini"):
        from sunday.intelligence.providers.openai_compatible import GeminiProvider

        for p_attr, m_attr in (
            ("preferred_provider", "preferred_model"),
            ("online_preferred_provider", "online_preferred_model"),
            ("auto_preferred_provider", "auto_preferred_model"),
        ):
            raw_gem_model = getattr(pref, m_attr, None)
            if getattr(pref, p_attr, None) == "gemini" and raw_gem_model:
                norm_gem = GeminiProvider.normalize_selected_model(raw_gem_model)
                setattr(pref, m_attr, norm_gem)
                if p_attr in {"preferred_provider", "online_preferred_provider"} and hasattr(gw, "_provider_selected_models"):
                    gw._provider_selected_models["gemini"] = norm_gem

    if gw.credential_resolver.has_api_key("my_gpu") and gw.credential_resolver.get_base_url("my_gpu"):
        for p_attr, m_attr in (
            ("preferred_provider", "preferred_model"),
            ("online_preferred_provider", "online_preferred_model"),
            ("auto_preferred_provider", "auto_preferred_model"),
        ):
            raw_mg_model = getattr(pref, m_attr, None)
            if getattr(pref, p_attr, None) == "my_gpu" and raw_mg_model:
                if p_attr in {"preferred_provider", "online_preferred_provider"} and hasattr(gw, "_provider_selected_models"):
                    gw._provider_selected_models["my_gpu"] = raw_mg_model
                    gw.sync_my_gpu_models(selected_model=raw_mg_model)

    for prov_id in ("grok", "nvidia"):
        if gw.credential_resolver.has_api_key(prov_id):
            for p_attr, m_attr in (
                ("preferred_provider", "preferred_model"),
                ("online_preferred_provider", "online_preferred_model"),
                ("auto_preferred_provider", "auto_preferred_model"),
            ):
                raw_m = getattr(pref, m_attr, None)
                if getattr(pref, p_attr, None) == prov_id and raw_m:
                    if p_attr in {"preferred_provider", "online_preferred_provider"} and hasattr(gw, "_provider_selected_models"):
                        gw._provider_selected_models[prov_id] = raw_m

    priority_candidate = pref.online_preferred_provider or pref.preferred_provider
    if "online_preferred_provider" in payload and pref.online_preferred_provider in {"grok", "deepseek", "gemini", "nvidia", "my_gpu"}:
        priority_candidate = pref.online_preferred_provider
    elif "preferred_provider" in payload and pref.preferred_provider in {"grok", "deepseek", "gemini", "nvidia", "my_gpu"}:
        priority_candidate = pref.preferred_provider
    if priority_candidate in {"grok", "deepseek", "gemini", "nvidia", "my_gpu"}:
        rest = [p for p in (pref.provider_priority or []) if p != priority_candidate]
        pref.provider_priority = [priority_candidate] + rest

    runtime._save_runtime_routing_state(gw)
    routing_info = _resolve_mode_routing_status(_build_providers_config_status())
    _emit_mode_changed_event(
        mode=runtime.settings.operating_mode,
        provider=routing_info["active_provider"],
        model=routing_info["active_model"],
    )
    return {
        **pref.to_dict(),
        "active_provider": routing_info["active_provider"],
        "active_model": routing_info["active_model"],
        "mode_routing": routing_info["mode_routing"],
    }


@router.get("/models/routing/history")
async def get_routing_history(
    limit: int = Query(default=50, ge=1, le=200),
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    """Get recent routing decision traces."""
    gw = runtime.get_model_gateway()
    return {"history": gw.get_routing_history(limit=limit)}
