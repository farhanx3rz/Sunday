"""Model routing, collaborative team scouting, stream kwargs, and fallback selection for Sunday Chat."""
from __future__ import annotations

import logging
import os
import time
from typing import Any, Dict, List, Optional

from fastapi.responses import JSONResponse

from sunday.api import conversation_intent, runtime
from sunday.api.conversation_intent import (
    _chat_team_analysis_eligible,
    _is_visual_generation_request,
    _message_needs_screen_context,
)
from sunday.api.conversation_prompt import (
    _CONVERSATION_MODELS,
    ConversationRequest,
    _extract_text_from_images_ocr,
    _routing_classification_text,
)

logger = logging.getLogger("sunday.api.conversation_routing")


async def _resolve_conversation_route(
    gateway: Any,
    payload: ConversationRequest,
    images_b64: List[str],
) -> tuple[Optional[str], str, bool, str, str, bool, Optional[JSONResponse]]:
    """Resolve target provider & model automatically or manually within the active mode."""
    requested_provider = (payload.provider or "").strip().lower() or None
    req_model = (payload.model or "auto").strip()
    is_full_gateway = (
        hasattr(gateway, "catalog")
        and hasattr(gateway, "route")
        and hasattr(gateway, "credential_resolver")
    )

    if not is_full_gateway:
        from sunday.intelligence.modes import is_local_provider

        resolved_model = "qwen3.5-9b:latest" if req_model.lower() == "auto" else req_model
        if resolved_model in _CONVERSATION_MODELS and (requested_provider is None or is_local_provider(requested_provider)):
            default_local_provider = (
                "sensenova" if resolved_model == "SenseNova-Loop-9B"
                else "bonsai_local" if resolved_model == "bonsai-2.5-27b"
                else "ollama"
            )
            return requested_provider or default_local_provider, resolved_model, True, "Explicitly requested local model", "", bool(images_b64), None
        return None, req_model, False, "", "", False, JSONResponse(status_code=400, content={"error": "unsupported_conversation_model"})

    from sunday.intelligence.model_catalog import ModelCapability
    from sunday.intelligence.modes import OfflineLock, OperatingMode, is_local_provider
    from sunday.intelligence.providers.ollama import OllamaProvider
    from sunday.intelligence.providers.openai_compatible import GeminiProvider, GrokProvider, NvidiaProvider
    from sunday.intelligence.router import NoEligibleModelError, OfflineLockBlockedError, PrivacyPolicyViolationError
    from sunday.intelligence.traces import RoutingTraceRecord

    mode, lock = gateway._get_active_modes()

    if not [m for m in gateway.catalog.list_local() if m.id != "ollama:default"]:
        try:
            discovered = await gateway.discover_models_async("ollama")
            if discovered:
                gateway.catalog.remove("ollama:default")
        except Exception as exc:
            logger.debug("Ollama model auto-discovery skipped: %s", exc)

    if mode != OperatingMode.LOCAL and lock != OfflineLock.LOCKED:
        try:
            if hasattr(gateway, "sync_all_configured_online_providers"):
                gateway.sync_all_configured_online_providers()
            elif gateway.credential_resolver.has_api_key("grok") and not gateway.catalog.list_by_provider("grok"):
                gateway.sync_grok_models()
        except Exception as exc:
            logger.debug("Online provider model sync skipped: %s", exc)

    def _supports_vision(provider_name: str, model_name: str) -> bool:
        for entry in gateway.catalog.list():
            if entry.provider == provider_name and (entry.name == model_name or entry.id == model_name):
                return entry.supports(ModelCapability.VISION)
        if provider_name == "ollama":
            return ModelCapability.VISION in OllamaProvider.infer_capabilities(model_name)
        if provider_name == "grok":
            return ModelCapability.VISION in GrokProvider.infer_capabilities(model_name)
        if provider_name == "gemini":
            return ModelCapability.VISION in GeminiProvider.infer_capabilities(model_name)
        if provider_name == "nvidia":
            return ModelCapability.VISION in NvidiaProvider.infer_capabilities(model_name)
        return False

    extracted_image_text = ""
    if images_b64 and (mode != OperatingMode.ONLINE or lock == OfflineLock.LOCKED):
        extracted_image_text = await _extract_text_from_images_ocr(images_b64)

    has_ocr_text = bool(extracted_image_text.strip())
    effective_images = bool(images_b64) and not has_ocr_text

    routing_text = _routing_classification_text(payload.message, payload.attachments)
    if has_ocr_text:
        routing_text = f"{routing_text}\n{extracted_image_text[:500]}"
    task_hint = (payload.task_hint or "").strip().lower()
    hints: Dict[str, Any] = {"stream": True}
    if effective_images:
        hints.update({"has_images": True, "category": "vision", "required_capabilities": ["vision", "streaming"]})
    elif has_ocr_text:
        hints["category"] = "reasoning"
    elif task_hint in {"vision", "reasoning", "coding", "summarization", "research", "general"}:
        hints["category"] = task_hint
        if task_hint == "vision":
            hints["required_capabilities"] = ["vision", "streaming"]
        elif task_hint == "coding":
            hints["required_capabilities"] = ["code", "streaming"]
    elif not effective_images and getattr(payload, "include_screen_context", False):
        msg_l = (payload.message or "").lower()
        hints["category"] = (
            "summarization"
            if any(tok in msg_l for tok in ("summar", "brief", "tldr", "overview", "recap", "focus"))
            else "reasoning"
        )

    def _route_within_mode(route_hints: Dict[str, Any], force_provider: Optional[str] = None) -> tuple[str, str, bool, str]:
        provider_filter = force_provider or requested_provider
        decision = gateway.route(
            prompt=routing_text,
            hints=route_hints,
            operating_mode=mode.value,
            offline_lock=lock.value,
            requested_provider=provider_filter,
        )
        return (
            decision.selected_provider,
            decision.selected_model,
            bool(decision.is_local or is_local_provider(decision.selected_provider)),
            decision.reason,
        )

    target_provider: Optional[str] = None
    target_model = req_model
    is_local_model = False
    route_reason = ""

    if req_model.lower() == "auto":
        routed_visual = False
        if (
            requested_provider is None
            and mode in {OperatingMode.AUTO, OperatingMode.ONLINE}
            and lock == OfflineLock.UNLOCKED
            and (
                _is_visual_generation_request(
                    payload.message,
                    enable_drawing=bool(getattr(payload, "enable_drawing", False)),
                )
                or (
                    bool(getattr(payload, "enable_drawing", False))
                    and (
                        bool(getattr(payload, "scroll_continuation", False))
                        or (
                            bool(getattr(payload, "include_screen_context", False))
                            and _message_needs_screen_context(payload.message)
                        )
                    )
                )
            )
            and hasattr(gateway, "credential_resolver")
            and gateway.credential_resolver.has_api_key("gemini")
        ):
            resolved_gem_model = conversation_intent._resolve_visual_gemini_model(gateway)
            if (
                resolved_gem_model
                and (
                    bool(os.environ.get("PYTEST_CURRENT_TEST"))
                    or runtime._UNREACHABLE_STREAM_TARGETS.get(("gemini", resolved_gem_model), 0.0) <= time.monotonic()
                )
            ):
                target_provider = "gemini"
                target_model = resolved_gem_model
                is_local_model = False
                route_reason = f"Visual/drawing generation routed to gemini/{resolved_gem_model}"
                routed_visual = True
        if not routed_visual:
            try:
                target_provider, target_model, is_local_model, route_reason = _route_within_mode(hints)
            except (OfflineLockBlockedError, PrivacyPolicyViolationError) as exc:
                return None, req_model, False, "", extracted_image_text, False, JSONResponse(
                    status_code=403,
                    content={"error": "policy_blocked", "detail": str(exc)},
                )
            except NoEligibleModelError:
                if effective_images or hints.get("category") == "vision":
                    return None, req_model, False, "", extracted_image_text, False, JSONResponse(
                        status_code=400,
                        content={
                            "error": "no_vision_model_available",
                            "detail": f"No vision-capable model is available in {mode.value.upper()} mode.",
                        },
                    )
                from sunday.api.routers import system_modes

                cfg = system_modes._build_providers_config_status() if mode == OperatingMode.ONLINE and lock == OfflineLock.UNLOCKED else {}
                routing_info = system_modes._resolve_mode_routing_status(cfg)
                if mode == OperatingMode.ONLINE and lock == OfflineLock.UNLOCKED and cfg.get("online_ready") and routing_info.get("active_provider"):
                    target_provider = str(routing_info["active_provider"])
                    target_model = str(routing_info.get("active_model") or runtime.settings.preferred_model or "grok-3-mini")
                    is_local_model = False
                    route_reason = "Online mode default model fallback"
                else:
                    local_route = (routing_info.get("mode_routing") or {}).get("local") or {}
                    target_provider = str(local_route.get("provider") or "ollama")
                    target_model = str(local_route.get("model") or "qwen3.5-9b:latest")
                    is_local_model = True
                    route_reason = "Local mode default model fallback"
    else:
        matched_disabled = False
        for entry in gateway.catalog.list():
            if requested_provider and entry.provider.lower() != requested_provider:
                continue
            if entry.name == req_model or entry.id == req_model:
                if not getattr(entry, "enabled", True):
                    matched_disabled = True
                    break
                if is_local_provider(entry.provider) or entry.is_local or gateway.credential_resolver.has_api_key(entry.provider):
                    target_provider = entry.provider
                    target_model = entry.name
                    is_local_model = bool(entry.is_local or is_local_provider(entry.provider))
                    route_reason = f"Manually selected {target_provider}/{target_model}"
                    break

        if matched_disabled:
            return None, req_model, False, "", extracted_image_text, False, JSONResponse(
                status_code=400,
                content={"error": "model_disabled", "detail": f"Model '{req_model}' is disabled in catalog."},
            )

        if not target_provider and req_model in _CONVERSATION_MODELS and (requested_provider is None or is_local_provider(requested_provider)):
            default_local_provider = (
                "sensenova" if req_model == "SenseNova-Loop-9B"
                else "bonsai_local" if req_model == "bonsai-2.5-27b"
                else "ollama"
            )
            target_provider = requested_provider or default_local_provider
            target_model = req_model
            is_local_model = True
            route_reason = f"Manually selected local model {target_model}"

        if not target_provider:
            return None, req_model, False, "", extracted_image_text, False, JSONResponse(
                status_code=400,
                content={"error": "unsupported_conversation_model"},
            )

        if not is_local_model:
            if lock == OfflineLock.LOCKED:
                return None, req_model, False, "", extracted_image_text, False, JSONResponse(
                    status_code=403,
                    content={"error": "offline_lock_active", "detail": "Offline Lock blocks external model streaming."},
                )
            if mode == OperatingMode.LOCAL:
                return None, req_model, False, "", extracted_image_text, False, JSONResponse(
                    status_code=403,
                    content={"error": "local_mode_active", "detail": "Switch to ONLINE mode to use an external model."},
                )

        if effective_images and not _supports_vision(target_provider, target_model):
            vision_hints = {
                "stream": True,
                "has_images": True,
                "category": "vision",
                "required_capabilities": ["vision", "streaming"],
            }
            try:
                v_provider, v_model, v_local, v_reason = _route_within_mode(vision_hints)
                target_provider, target_model, is_local_model = v_provider, v_model, v_local
                route_reason = f"Auto-switched from {req_model} to vision model {v_model} ({v_reason})"
            except (NoEligibleModelError, OfflineLockBlockedError, PrivacyPolicyViolationError):
                return None, req_model, False, "", extracted_image_text, False, JSONResponse(
                    status_code=400,
                    content={
                        "error": "no_vision_model_available",
                        "detail": f"Model '{req_model}' does not support images and no vision-capable model is available in {mode.value.upper()} mode.",
                    },
                )

    pass_images_to_model = bool(images_b64)
    if has_ocr_text and is_local_model:
        pass_images_to_model = False
        enabled_local = [
            m for m in gateway.catalog.list_local()
            if getattr(m, "enabled", True) and m.id != "ollama:default"
        ]
        qwen_entry = next(
            (m for m in enabled_local if m.provider == "ollama" and m.name.startswith("qwen")),
            enabled_local[0] if enabled_local else None,
        )
        if qwen_entry and target_model != qwen_entry.name:
            target_provider = qwen_entry.provider
            target_model = qwen_entry.name
            is_local_model = True
        route_reason = f"Extracted image text via local OCR and routed to {target_model} for reasoning/answering"
    elif images_b64 and is_local_model and not _supports_vision(target_provider or "", target_model):
        pass_images_to_model = False

    if hasattr(gateway, "trace_repo"):
        try:
            gateway.trace_repo.record(
                RoutingTraceRecord(
                    selected_provider=target_provider or "ollama",
                    selected_model=target_model,
                    operating_mode=mode.value,
                    task_category=hints.get("category", "general"),
                    privacy_level="public",
                    reason=route_reason,
                    is_local=is_local_model,
                    outcome="routed",
                )
            )
        except Exception as exc:
            logger.debug("Routing trace record skipped: %s", exc)

    return target_provider, target_model, is_local_model, route_reason, extracted_image_text, pass_images_to_model, None


async def _run_collaborative_team_scout(
    *,
    gateway: Any,
    payload: ConversationRequest,
    target_provider: str,
    target_model: str,
    is_local_model: bool,
    route_reason: str,
    op_mode: str,
    eff_lock: str,
    autonomy_mode: str,
) -> tuple[str, str, bool, str, Optional[str], Optional[Dict[str, Any]]]:
    """Run optional Stage A analyst pass before Stage B specialist streaming."""
    local_team_analysis: Optional[str] = None
    collaboration_meta: Optional[Dict[str, Any]] = None
    stacking_enabled = bool(
        getattr(getattr(gateway, "preferences", None), "enable_collaborative_stacking", True)
    )
    team_frontier_provider: Optional[str] = None
    team_scout_provider: Optional[str] = None

    if (
        stacking_enabled
        and op_mode in {"auto", "online"}
        and eff_lock != "locked"
        and payload.model.lower() == "auto"
        and not payload.provider
        and _chat_team_analysis_eligible(payload.message, payload.attachments)
        and hasattr(gateway, "generate")
        and hasattr(gateway, "credential_resolver")
    ):
        from sunday.intelligence.task_classifier import PrivacyLevel, TaskClassifier

        team_req = TaskClassifier.classify(_routing_classification_text(payload.message, payload.attachments))
        allow_cloud_sens = bool(getattr(getattr(gateway, "preferences", None), "allow_cloud_for_sensitive", False))
        if team_req.privacy_level not in {PrivacyLevel.SENSITIVE, PrivacyLevel.PRIVATE} or allow_cloud_sens:
            if not is_local_model and target_provider in {"grok", "deepseek", "gemini", "my_gpu", "openai", "anthropic"}:
                team_frontier_provider = target_provider
            else:
                pref_prov_team = getattr(getattr(gateway, "preferences", None), "preferred_provider", None)
                team_order: List[str] = []
                if pref_prov_team and str(pref_prov_team).lower() in {"grok", "deepseek", "gemini", "my_gpu", "openai", "anthropic"}:
                    team_order.append(str(pref_prov_team).lower())
                for cand_prov in ("grok", "deepseek", "gemini", "my_gpu", "openai", "anthropic"):
                    if cand_prov not in team_order:
                        team_order.append(cand_prov)
                for cand_prov in team_order:
                    if gateway.credential_resolver.has_api_key(cand_prov):
                        team_frontier_provider = cand_prov
                        break

            if team_frontier_provider:
                if op_mode == "auto" and autonomy_mode == "full_autonomy":
                    team_scout_provider = "ollama"
                elif op_mode == "online":
                    for alt_prov in ("gemini", "grok", "deepseek", "my_gpu", "openai", "anthropic"):
                        if alt_prov != team_frontier_provider and gateway.credential_resolver.has_api_key(alt_prov):
                            team_scout_provider = alt_prov
                            break

    if team_frontier_provider and team_scout_provider:
        try:
            att_preview = "\n\n".join(
                f"[File {a.name}]\n{a.text_content[:2500]}" for a in payload.attachments if a.text_content
            )
            scout_prompt = (
                "Analyze this software/debugging/research request concisely, identify potential bugs, affected components, and key points before Lead Specialist synthesis:\n\n"
                f"Request: {payload.message}\n{att_preview}"
            )
            scout_res = await gateway.generate(prompt=scout_prompt, provider=team_scout_provider, temperature=0.2, max_tokens=250)
            local_team_analysis = (scout_res.text if hasattr(scout_res, "text") else str(scout_res)).strip()
            scout_model_name = getattr(scout_res, "model", "") or team_scout_provider
            frontier_entries = gateway.catalog.list_by_provider(team_frontier_provider) if hasattr(gateway, "catalog") else []
            frontier_names = [e.name for e in frontier_entries]
            pref_m = getattr(getattr(gateway, "preferences", None), "preferred_model", None)
            default_f = "grok-3-mini" if team_frontier_provider == "grok" else ""
            if target_provider == team_frontier_provider and target_model:
                frontier_model = target_model
            else:
                frontier_model = (
                    pref_m if pref_m in frontier_names
                    else (default_f if default_f in frontier_names else (frontier_names[0] if frontier_names else default_f or team_frontier_provider))
                )
            target_provider = team_frontier_provider
            target_model = frontier_model
            is_local_model = False
            collaboration_meta = {
                "mode": "collaborative_stack",
                "stage_a": f"{team_scout_provider}/{scout_model_name}",
                "stage_b": f"{target_provider}/{target_model}",
            }
            route_reason = f"Collaborative Stack: {team_scout_provider}/{scout_model_name} (Analyst) -> {target_provider}/{frontier_model} (Specialist)"
        except Exception as team_exc:
            logger.debug("Chat Collaborative Stack pre-analysis skipped: %s", team_exc)

    return target_provider, target_model, is_local_model, route_reason, local_team_analysis, collaboration_meta


def _build_stream_kwargs(
    gateway: Any,
    prov: str,
    mod: str,
    *,
    images_b64: List[str],
    pass_images_to_model: bool,
    companion_screenshot_b64: Optional[str],
) -> Dict[str, Any]:
    """Build provider-specific streaming kwargs including vision images and thinking toggles."""
    kw: Dict[str, Any] = {}
    p_low = (prov or "").lower()
    m_low = (mod or "").lower()
    if images_b64 and pass_images_to_model:
        kw["images"] = images_b64
    elif companion_screenshot_b64:
        try:
            from sunday.intelligence.model_catalog import ModelCapability
            from sunday.intelligence.providers.ollama import OllamaProvider
            from sunday.intelligence.providers.openai_compatible import GeminiProvider, GrokProvider, NvidiaProvider

            vis_ok = False
            if hasattr(gateway, "catalog"):
                for entry in gateway.catalog.list():
                    if entry.provider == p_low and (entry.name == mod or entry.id == mod):
                        vis_ok = entry.supports(ModelCapability.VISION)
                        break
            if not vis_ok:
                if p_low == "ollama":
                    vis_ok = ModelCapability.VISION in OllamaProvider.infer_capabilities(mod)
                elif p_low == "grok":
                    vis_ok = ModelCapability.VISION in GrokProvider.infer_capabilities(mod)
                elif p_low == "gemini":
                    vis_ok = ModelCapability.VISION in GeminiProvider.infer_capabilities(mod)
                elif p_low == "nvidia":
                    vis_ok = ModelCapability.VISION in NvidiaProvider.infer_capabilities(mod)
            if vis_ok:
                img_uri = (
                    companion_screenshot_b64
                    if companion_screenshot_b64.startswith("data:")
                    else f"data:image/jpeg;base64,{companion_screenshot_b64}"
                )
                kw["images"] = [img_uri]
        except (ImportError, AttributeError, ValueError, RuntimeError) as exc:
            logger.warning("Companion screenshot vision capability check failed: %s", exc)
    if p_low == "ollama":
        kw["keep_alive"] = "30m" if m_low.startswith("qwen") else "0"
        if m_low.startswith("qwen"):
            kw["think"] = False
    elif p_low in {"sensenova", "bonsai_local"}:
        kw["enable_thinking"] = False
    elif p_low == "nvidia" and m_low.startswith("nvidia/nemotron-"):
        kw["chat_template_kwargs"] = {"enable_thinking": False}
    return kw


def _select_fallback_stream_target(
    gateway: Any,
    payload: ConversationRequest,
    *,
    tried_models: set[tuple[str, str]],
    images_b64: List[str],
    pass_images_to_model: bool,
) -> Optional[Any]:
    """Select next eligible fallback model entry after a pre-output stream failure."""
    from sunday.intelligence.modes import OperatingMode
    from sunday.intelligence.task_classifier import TaskClassifier

    fb_mode, fb_lock = gateway._get_active_modes()
    fb_hints: Dict[str, Any] = {"stream": True}
    if images_b64 and pass_images_to_model:
        fb_hints.update(
            {"has_images": True, "category": "vision", "required_capabilities": ["vision", "streaming"]}
        )
    fb_req = TaskClassifier.classify(
        _routing_classification_text(payload.message, payload.attachments),
        fb_hints,
    )
    candidates, _ = gateway.router.filter_candidates(
        req=fb_req,
        operating_mode=fb_mode,
        offline_lock=fb_lock,
    )
    alt_candidates = [
        m for m in candidates
        if (m.provider, m.name) not in tried_models
        and m.name != "default"
        and (fb_mode != OperatingMode.LOCAL or m.is_local)
        and (
            bool(os.environ.get("PYTEST_CURRENT_TEST"))
            or runtime._UNREACHABLE_STREAM_TARGETS.get((m.provider, m.name), 0.0) <= time.monotonic()
        )
    ]
    if not alt_candidates:
        alt_candidates = [
            m for m in candidates
            if (m.provider, m.name) not in tried_models
            and m.name != "default"
            and (fb_mode != OperatingMode.LOCAL or m.is_local)
        ]
    if not alt_candidates:
        return None
    ranked_alts = gateway.router.rank_candidates(alt_candidates, fb_req, fb_mode)
    is_visual_turn = _is_visual_generation_request(
        payload.message,
        enable_drawing=bool(getattr(payload, "enable_drawing", False)),
    )
    if is_visual_turn and fb_mode in {OperatingMode.AUTO, OperatingMode.ONLINE}:
        def _visual_fb_key(item):
            cand = item[0]
            p_low = str(getattr(cand, "provider", "") or "").lower()
            n_low = str(getattr(cand, "name", "") or "").lower()
            if p_low == "gemini" and n_low == "gemini-3.5-flash-lite":
                return (0, 0)
            if p_low == "gemini" and n_low == "gemini-3.5-flash":
                return (0, 1)
            if p_low == "nvidia" and "nemotron-3.5-super-vl" in n_low:
                return (1, 0)
            if p_low == "nvidia" and "lightning" in n_low:
                return (1, 1)
            if p_low == "nvidia":
                return (1, 2)
            if p_low == "grok" and "vision" in n_low:
                return (2, 0)
            if p_low == "grok" and "mini" not in n_low:
                return (2, 1)
            if p_low == "grok":
                return (2, 2)
            if p_low == "gemini" and "lite" not in n_low:
                return (3, 0)
            if p_low == "gemini":
                return (3, 1)
            if not bool(getattr(cand, "is_local", False)):
                return (4, 0)
            return (5, 0)

        ranked_alts = sorted(ranked_alts, key=_visual_fb_key)
    return ranked_alts[0][0]
