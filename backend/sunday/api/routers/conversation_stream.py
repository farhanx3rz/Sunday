"""Streaming conversation endpoint router (/conversation/stream)."""
from __future__ import annotations

import asyncio
import logging
from typing import Any
import uuid

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, StreamingResponse

from sunday.api import conversation_intent, runtime
from sunday.api.conversation_history import prepare_history_for_stream
from sunday.api.conversation_prompt import (
    ConversationRequest,
    _conversation_prompt,
    _normalize_conversation_attachments_sync,
    _routing_classification_text,
    _should_inject_draw_dsl,
    build_conversation_messages,
)
from sunday.api.conversation_routing import (
    _resolve_conversation_route,
    _run_collaborative_team_scout,
)
from sunday.api.conversation_stream_helpers import (
    _maybe_dispatch_chat_autonomy,
    _prepare_conversation_context,
    _stream_gateway_with_fallback,
)
from sunday.api.routers import system_modes
from sunday.core.security import require_auth

logger = logging.getLogger("sunday.api.routers.conversation_stream")

router = APIRouter(tags=["conversation"])


@router.post("/conversation/stream")
async def stream_conversation(
    request: Request,
    payload: ConversationRequest,
    auth: Any = Depends(require_auth),
):
    """Stream a conversation through ModelGateway, or execute tasks when Full Autonomy is enabled."""
    try:
        runtime._MAIN_EVENT_LOOP = asyncio.get_running_loop()
    except RuntimeError:
        pass
    if (not payload.message.strip() and not payload.attachments) or len(payload.message) > 4000:
        return JSONResponse(status_code=400, content={"error": "invalid_conversation_message"})

    strict_block = runtime._strict_local_profile_rejection(
        _routing_classification_text(payload.message, payload.attachments),
        payload.provider,
    )
    if strict_block:
        return strict_block

    if payload.attachments:
        normalized_attachments = await asyncio.to_thread(
            _normalize_conversation_attachments_sync,
            payload.attachments,
            allow_ocr=bool(getattr(runtime.settings, "document_allow_ocr", False)),
            allow_audio_transcription=bool(getattr(runtime.settings, "document_allow_audio_transcription", False)),
        )
        payload = payload.model_copy(update={"attachments": normalized_attachments})
        strict_block_post = runtime._strict_local_profile_rejection(
            _routing_classification_text(payload.message, payload.attachments),
            payload.provider,
        )
        if strict_block_post:
            return strict_block_post

    autonomy_mode = str(getattr(runtime.settings, "autonomy_mode", "restricted") or "restricted").lower()
    conversation_id = payload.conversation_id or str(uuid.uuid4())

    if (autonomy_resp := await _maybe_dispatch_chat_autonomy(request, payload, auth, conversation_id, autonomy_mode)) is not None:
        return autonomy_resp

    images_b64 = [
        att.data_base64
        for att in payload.attachments
        if (att.kind == "image" or att.mime_type.startswith("image/")) and att.data_base64
    ][:6]

    gateway = runtime.get_model_gateway()
    (
        target_provider,
        target_model,
        is_local_model,
        route_reason,
        extracted_image_text,
        pass_images_to_model,
        err_response,
    ) = await _resolve_conversation_route(gateway=gateway, payload=payload, images_b64=images_b64)
    if err_response is not None or not target_provider:
        return err_response or JSONResponse(status_code=400, content={"error": "unsupported_conversation_model"})

    blocked = runtime._strict_local_profile_rejection(payload.message, target_provider)
    if blocked:
        return blocked

    if not is_local_model:
        from sunday.core.config import settings as active_settings
        from sunday.core.network_policy import network_policy

        durable_state = network_policy.state_store.load()
        if durable_state.offline_lock.value == "locked" or active_settings.offline_lock == "locked":
            return JSONResponse(status_code=403, content={"error": "offline_lock_active", "detail": "Offline Lock blocks external model streaming."})
        if active_settings.operating_mode == "local":
            return JSONResponse(status_code=403, content={"error": "local_mode_active", "detail": "Switch to ONLINE mode to use an external model."})

    op_mode = str(getattr(runtime.settings, "operating_mode", "local") or "local").lower()
    eff_lock = system_modes._get_effective_offline_lock()
    (
        target_provider,
        target_model,
        is_local_model,
        route_reason,
        local_team_analysis,
        collaboration_meta,
    ) = await _run_collaborative_team_scout(
        gateway=gateway,
        payload=payload,
        target_provider=target_provider,
        target_model=target_model,
        is_local_model=is_local_model,
        route_reason=route_reason,
        op_mode=op_mode,
        eff_lock=eff_lock,
        autonomy_mode=autonomy_mode,
    )

    account_uuid = runtime._account_id(auth)
    (
        mem_bridge,
        personal_context,
        introspection_answer,
        system_awareness_summary,
        extracted_url_documents,
        screen_ctx,
        learned_howtos_section,
    ) = await _prepare_conversation_context(
        request=request,
        payload=payload,
        auth=auth,
        account_uuid=account_uuid,
        conversation_id=conversation_id,
        is_local_model=is_local_model,
        op_mode=op_mode,
        eff_lock=eff_lock,
    )

    drawing_active = _should_inject_draw_dsl(
        payload.message,
        enable_drawing=payload.enable_drawing,
        scroll_continuation=payload.scroll_continuation,
        screen_map=screen_ctx.screen_map,
        highlighted_text=screen_ctx.highlighted_text,
        canvas_state=payload.canvas_state,
    )
    model_cw, older_summary = await prepare_history_for_stream(
        history=payload.history, personal_context=personal_context, target_model=target_model,
        gateway=gateway, is_local=is_local_model, conversation_id=conversation_id,
    )
    prompt_kwargs = dict(
        personal_context=personal_context,
        introspection_answer=introspection_answer,
        autonomy_mode=autonomy_mode,
        local_team_analysis=local_team_analysis,
        extracted_url_documents=extracted_url_documents,
        voice_mode=payload.voice_mode,
        enable_drawing=payload.enable_drawing,
        scroll_continuation=payload.scroll_continuation,
        auto_scroll_approved=payload.auto_scroll_approved,
        screen_map=screen_ctx.screen_map,
        highlighted_text=screen_ctx.highlighted_text,
        canvas_state=payload.canvas_state,
        learned_howtos_section=learned_howtos_section,
        conversation_id=conversation_id,
        system_awareness_summary=system_awareness_summary,
        context_window=model_cw,
        is_local_model=is_local_model,
        older_history_summary=older_summary,
    )
    prompt = _conversation_prompt(
        payload.history,
        payload.message,
        payload.attachments,
        extracted_image_text,
        **prompt_kwargs,
    )
    chat_messages = build_conversation_messages(
        payload.history,
        payload.message,
        payload.attachments,
        extracted_image_text,
        **prompt_kwargs,
    )

    return StreamingResponse(
        _stream_gateway_with_fallback(
            request=request,
            payload=payload,
            prompt=prompt,
            messages=chat_messages,
            drawing_active=drawing_active,
            gateway=gateway,
            account_uuid=account_uuid,
            conversation_id=conversation_id,
            mem_bridge=mem_bridge,
            personal_context=personal_context,
            target_provider=target_provider,
            target_model=target_model,
            is_local_model=is_local_model,
            route_reason=route_reason,
            collaboration_meta=collaboration_meta,
            extracted_image_text=extracted_image_text,
            images_b64=images_b64,
            pass_images_to_model=pass_images_to_model,
            companion_screenshot_b64=screen_ctx.screenshot_b64,
            active_screen_ctx=screen_ctx.active_screen_ctx,
            companion_window_title=screen_ctx.window_title,
            harvest_ms=screen_ctx.harvest_ms,
        ),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
