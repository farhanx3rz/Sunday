"""FastAPI application for Sunday.

Endpoints:
  GET /health
  GET /system/status
  GET /system/modes
  PUT /system/modes
  GET /models
  GET /models/health
  POST /tasks
  GET /tasks
  GET /tasks/{task_id}
  POST /tasks/{task_id}/cancel
  POST /tasks/{task_id}/pause
  POST /tasks/{task_id}/resume
  WS /events

Store selection:
  Set SUNDAY_TASK_STORE=sql to use the PostgreSQL-backed SqlTaskStore.
  Default (or SUNDAY_TASK_STORE=memory) uses the in-memory store.

Authentication:
  All endpoints except /health require valid Bearer token authentication.
  WebSocket /events requires authentication via Authorization header or Sec-WebSocket-Protocol.
"""

import asyncio
import base64
import hashlib
import hmac
import ipaddress
import json
import logging
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any, AsyncIterator, Dict, List, Optional, Set

from fastapi import Body, Depends, FastAPI, Header, HTTPException, Query, Request, WebSocket, WebSocketDisconnect, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel

from sunday.core.config import settings, secret_settings, validate_production_config
from sunday.core.orchestrator import Orchestrator
from sunday.core.persistence import InMemoryTaskStore, AsyncTaskManager
from sunday.core.security import (
    AuthenticationError,
    SecurityConfig,
    generate_initial_token_async,
    is_allowed_ws_origin,
    password_auth_manager,
    pin_rate_limiter,
    require_auth,
    require_scope,
    token_store,
    verify_ws_token,
    pairing_manager,
    validate_provisioning_request,
)
from sunday.devices import DeviceService
from sunday.devices.repository import SqlDeviceRepository
from sunday.device_protocol.contracts import (
    DeviceCapabilityReport,
    DeviceHello,
    DeviceHeartbeat,
    DeviceTaskAck,
    DeviceTaskEnvelope,
    DeviceTaskProgress,
    DeviceTaskReject,
    DeviceTaskResult,
    export_protocol_schemas,
)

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
    from fastapi import Request
    from fastapi.responses import JSONResponse
    return JSONResponse(
        status_code=status.HTTP_401_UNAUTHORIZED,
        content={"detail": "Invalid or expired token"},
        headers={"WWW-Authenticate": "Bearer"},
    )


# Orchestrator singleton
orchestrator: Orchestrator | None = None
_model_gateway = None
device_service = DeviceService()  # Retained only for legacy unit tests; API uses SQL authority.
_device_repository: SqlDeviceRepository | None = None


def get_device_repository() -> SqlDeviceRepository:
    global _device_repository
    from sunday.db.connection import get_session_factory
    factory = get_session_factory()
    if _device_repository is None or _device_repository.sessions is not factory:
        _device_repository = SqlDeviceRepository(factory)
    return _device_repository


def _account_id(auth: Any) -> uuid.UUID:
    """Derive account scope from an authenticated server-side token record.

    In single-owner local runtime (outside pytest and non-cloud profiles),
    authenticated user clients share the canonical personal account UUID so
    memory, conversations, tasks, and the paired PC worker remain centralized.
    In cloud deployments (``SUNDAY_PROFILE=cloud``), multi-tenant per-token
    isolation is enforced by default unless explicitly opted in.
    """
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
    # Cloud intent is explicit for a non-local provider request; sensitive/private input
    # is also never allowed to reach a cloud profile in strict LOCAL mode.
    requires_cloud = bool(requested_provider and not is_local_provider(requested_provider)) or requirement.privacy_level in {PrivacyLevel.SENSITIVE, PrivacyLevel.PRIVATE}
    if requires_cloud:
        return JSONResponse(status_code=403, content={"error": "strict_local_profile", "detail": "Request requires cloud routing; refused in local-only profile."})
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


_kokoro_service = None


def get_kokoro_service():
    """Lazily retain one CPU-only local TTS engine per API process."""
    global _kokoro_service
    if _kokoro_service is None:
        from sunday.voice import KokoroService
        _kokoro_service = KokoroService()
    return _kokoro_service


class ConversationMessage(BaseModel):
    role: str
    content: str


class ConversationAttachmentPayload(BaseModel):
    name: str = "attachment"
    mime_type: str = "application/octet-stream"
    kind: str = "file"  # "image" | "file"
    data_base64: Optional[str] = None
    text_content: Optional[str] = None


class ConversationRequest(BaseModel):
    message: str = ""
    model: str = "auto"
    provider: Optional[str] = None
    task_hint: Optional[str] = None
    conversation_id: Optional[str] = None
    voice_mode: bool = False
    include_highlight: bool = False
    include_screen_context: bool = False
    enable_drawing: bool = False
    force_fresh_screen: bool = False
    scroll_continuation: bool = False
    auto_scroll_approved: bool = False
    canvas_state: Optional[str] = None
    background_handoff: bool = False
    attachments: List[ConversationAttachmentPayload] = []
    history: List[ConversationMessage] = []


class ProviderConfigConnectRequest(BaseModel):
    provider: str = "grok"
    api_key: str
    activate_online: bool = True
    preferred_model: Optional[str] = None
    append_key: bool = False


_CONVERSATION_MODELS = {"qwen3.5-9b:latest", "devstral-small-2:latest", "SenseNova-Loop-9B", "bonsai-2.5-27b"}


_STALE_VISION_REFUSAL_PHRASES = (
    "cannot analyze images directly",
    "can't answer questions directly",
    "copy and paste the text from",
    "don't have access to your local files or a clipboard",
    "i've copied the text from the image for you",
)


def _is_stale_vision_refusal(content: str) -> bool:
    lower = content.lower()
    return any(phrase in lower for phrase in _STALE_VISION_REFUSAL_PHRASES)


def _extract_windows_ocr_text_sync(image_b64: str) -> str:
    """Extract readable text from a base64-encoded image using Windows WinRT OCR."""
    if sys.platform != "win32" or not image_b64.strip():
        return ""
    raw = image_b64.strip()
    if raw.startswith("data:") and "," in raw:
        raw = raw.split(",", 1)[1]
    try:
        img_bytes = base64.b64decode(raw, validate=False)
    except Exception:
        return ""
    if len(img_bytes) < 64:
        return ""

    tmp_path = ""
    try:
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tf:
            tf.write(img_bytes)
            tmp_path = tf.name

        escaped_path = tmp_path.replace("'", "''")
        ps_script = f"""
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [System.Text.Encoding]::UTF8
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType = WindowsRuntime]
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType = WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Foundation, ContentType = WindowsRuntime]
$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {{ $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' }})[0]
function Await($WinRtTask, $ResultType) {{
    $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
    $netTask = $asTask.Invoke($null, @($WinRtTask))
    $netTask.Wait(-1) | Out-Null
    $netTask.Result
}}
$file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync('{escaped_path}')) ([Windows.Storage.StorageFile])
$stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
$decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
$bitmap = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if ($null -ne $engine) {{
    $result = Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
    Write-Output ($result.Lines | ForEach-Object {{ $_.Text }})
}}
$stream.Dispose()
"""
        encoded = base64.b64encode(ps_script.encode("utf-16le")).decode("ascii")
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-EncodedCommand", encoded],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=0x08000000 if sys.platform == "win32" else 0,
            timeout=6.0,
        )
        lines = [ln.strip() for ln in (proc.stdout or "").splitlines() if ln.strip()]
        return "\n".join(lines).strip()
    except Exception:
        return ""
    finally:
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


async def _extract_text_from_images_ocr(images_b64: List[str]) -> str:
    """Extract text from all attached images asynchronously without blocking the event loop."""
    if not images_b64:
        return ""
    extracted_parts: list[str] = []
    for idx, img_b64 in enumerate(images_b64[:4], start=1):
        text = await asyncio.to_thread(_extract_windows_ocr_text_sync, img_b64)
        if text:
            prefix = f"[Image {idx} Text]\n" if len(images_b64) > 1 else ""
            extracted_parts.append(f"{prefix}{text}")
    return "\n\n".join(extracted_parts).strip()


def _format_parsed_document_for_chat(parsed: Any, *, max_chars: int = 12000) -> str:
    """Format a ParseDocumentOutput into bounded Markdown with provenance and untrusted framing."""
    md_text = (getattr(parsed, "markdown_content", None) or "").strip()
    if not md_text:
        md_text = "\n\n".join(
            f"[{c.locator}] {c.text}" for c in (getattr(parsed, "chunks", None) or []) if getattr(c, "text", "").strip()
        ).strip()
    locators = [
        str(c.get("locator"))
        for c in (getattr(parsed, "citations", None) or [])[:12]
        if isinstance(c, dict) and c.get("locator")
    ]
    fmt_val = getattr(getattr(parsed, "format", None), "value", getattr(parsed, "format", "document"))
    engine_val = getattr(parsed, "converter_engine", "native")
    sha_short = str(getattr(parsed, "source_sha256", "") or "")[:12]
    warnings = list(getattr(parsed, "warnings", None) or [])
    header_parts = [f"format={fmt_val}", f"engine={engine_val}"]
    if sha_short:
        header_parts.append(f"sha256={sha_short}")
    if locators:
        header_parts.append("locators=" + ", ".join(locators[:6]))
    if warnings:
        header_parts.append("warnings=" + "; ".join(warnings[:3]))
    meta_line = f"[Document Provenance: {' | '.join(header_parts)} | trust=untrusted_document]"
    if not md_text:
        return meta_line
    return f"{meta_line}\n{md_text[:max_chars]}"


def _normalize_conversation_attachments_sync(
    attachments: List[ConversationAttachmentPayload],
    *,
    allow_ocr: bool = False,
    allow_audio_transcription: bool = False,
) -> List[ConversationAttachmentPayload]:
    """Automatically convert uploaded binary/structured file attachments into Markdown with provenance."""
    if not attachments:
        return []
    from pathlib import Path
    from sunday.files.contracts import DocumentFormat
    from sunday.files.parsers import detect_document_format, parse_document_bytes

    normalized: List[ConversationAttachmentPayload] = []
    for att in attachments[:6]:
        is_img = att.kind == "image" or (att.mime_type or "").lower().startswith("image/")
        if is_img:
            normalized.append(att)
            continue

        fmt = detect_document_format(Path(att.name or "attachment"), mime_type=att.mime_type)
        # Binary upload (PDF, DOCX, PPTX, XLSX, EPUB, audio, etc.) sent as base64
        if att.data_base64 and not att.text_content:
            raw_b64 = att.data_base64.strip()
            if raw_b64.startswith("data:") and "," in raw_b64:
                raw_b64 = raw_b64.split(",", 1)[1]
            try:
                raw_bytes = base64.b64decode(raw_b64, validate=False)
                parsed = parse_document_bytes(
                    raw_bytes,
                    filename=att.name or "attachment",
                    mime_type=att.mime_type,
                    allow_ocr=allow_ocr,
                    allow_audio_transcription=allow_audio_transcription,
                )
                normalized.append(
                    att.model_copy(
                        update={"text_content": _format_parsed_document_for_chat(parsed)}
                    )
                )
            except Exception as exc:
                logger.warning("Automatic conversion failed for attachment '%s': %s", att.name, exc)
                normalized.append(
                    att.model_copy(
                        update={"text_content": f"[Document conversion unavailable for {att.name}: {exc}]"}
                    )
                )
            continue

        # Structured text uploads (HTML/CSV) get automatic sanitization & Markdown normalization
        if att.text_content and fmt in {DocumentFormat.HTML, DocumentFormat.CSV}:
            try:
                parsed = parse_document_bytes(
                    att.text_content.encode("utf-8", errors="replace"),
                    filename=att.name or f"attachment.{fmt.value}",
                    mime_type=att.mime_type,
                )
                normalized.append(
                    att.model_copy(
                        update={"text_content": _format_parsed_document_for_chat(parsed)}
                    )
                )
            except Exception:
                normalized.append(att)
            continue

        normalized.append(att)
    return normalized


def _is_personal_or_project_query(message: str) -> bool:
    """Return True only when user asks about Sunday, software/code, or their own profile/memory/goals."""
    text = (message or "").lower()
    if any(
        kw in text
        for kw in (
            "sunday",
            "github.com",
            "memorymind",
            "architecture",
            "codebase",
            "my ",
            "about me",
            "who am i",
            "do you know me",
            "my goal",
            "my project",
            "my repo",
            "my task",
            "my memory",
            "our project",
            "voice stack",
            "routing",
            "autonomy",
            "offline lock",
        )
    ):
        return True
    return False


_PRONOUN_REF_RE = re.compile(r"\b(?:it|that|this|them|those|same|above)\b", re.IGNORECASE)
_LIVE_WEB_GROUNDING_RE = re.compile(
    r"(?:\bsearch\s+(?:the\s+)?web\b|\bweb\s+search\b|\blook\s+up\b|\bgoogle\s+|"
    r"\bprice\b|\bon[\s-]road\b|\bcost\b|\blaunch(?:ed)?\b|\bspecs?\b|\breview\b|"
    r"\blatest\b|\bnews\b|\btoday\b|\b202[5-9]\b|\bwhat\s+do\s+(?:u|you)\s+think\s+about\b)",
    re.IGNORECASE,
)


def _resolve_chat_followup_query(message: str, history: List[ConversationMessage]) -> str:
    """Resolve short pronoun follow-ups like 'search web for it' using recent user turns."""
    clean = (message or "").strip()
    if not clean or len(clean) > 85 or not _PRONOUN_REF_RE.search(clean):
        return clean
    prior_users = [
        h.content.strip()
        for h in reversed(history or [])
        if h.role == "user" and h.content and h.content.strip() and h.content.strip() != clean
    ]
    for prev in prior_users:
        if len(prev) <= 40 and _PRONOUN_REF_RE.search(prev) and any(
            v in prev.lower() for v in ("search", "look up", "check", "price")
        ):
            continue
        return prev if len(prev) <= 180 else prev[:180]
    return clean


def _clean_live_search_query(raw_query: str) -> str:
    q = (raw_query or "").strip()
    q = re.sub(
        r"^(?:please\s+)?(?:search\s+(?:the\s+)?web\s+(?:for|about)?|web\s+search\s+(?:for|about)?|"
        r"look\s+up|google|what\s+do\s+(?:u|you)\s+think\s+about|tell\s+me\s+about)\s+",
        "",
        q,
        flags=re.IGNORECASE,
    ).strip(" ?!.")
    return q or raw_query.strip()


async def _extract_chat_url_documents(
    message: str,
    *,
    operating_mode: str,
    offline_lock: str,
    history: Optional[List[ConversationMessage]] = None,
) -> List[Dict[str, str]]:
    """Automatically extract Markdown from explicit URLs, GitHub/Reddit refs, or live web queries."""
    from sunday.browser.network_guard import BrowserNetworkGuard

    if offline_lock == "locked" or BrowserNetworkGuard.is_offline_locked():
        return []
    import re
    from sunday.files.markitdown_adapter import DocumentConversionPolicy
    from sunday.files.parsers import parse_document_url
    from sunday.research.social_channels import extract_social_context_for_chat, is_social_channel_url

    extracted: List[Dict[str, str]] = await extract_social_context_for_chat(
        message,
        offline_lock=offline_lock,
    )
    if len(extracted) >= 2:
        return extracted[:2]

    urls = re.findall(r"https?://[^\s'\"<>]+", message or "", flags=re.IGNORECASE)
    if urls:
        policy = DocumentConversionPolicy.from_settings(
            allow_network=True,
            operating_mode="auto",
            offline_lock=offline_lock,
        )
        seen: Set[str] = {d["url"] for d in extracted if d.get("url")}
        for raw_url in urls:
            clean_url = raw_url.rstrip(".,;:)]}")
            if not clean_url or clean_url in seen or is_social_channel_url(clean_url):
                continue
            seen.add(clean_url)
            try:
                parsed = await asyncio.to_thread(parse_document_url, clean_url, policy=policy)
                body = _format_parsed_document_for_chat(parsed, max_chars=8000)
                extracted.append({"url": clean_url, "content": body})
            except Exception as exc:
                logger.debug("Automatic chat URL extraction skipped for '%s': %s", clean_url, exc)
            if len(extracted) >= 2:
                return extracted[:2]

    if (
        not extracted
        and _LIVE_WEB_GROUNDING_RE.search(message or "")
        and (not _is_personal_or_project_query(message) or "search" in (message or "").lower())
    ):
        resolved = _resolve_chat_followup_query(message, history or [])
        search_q = _clean_live_search_query(resolved)
        if len(search_q) >= 3:
            try:
                from sunday.research.search import HybridWebSearchProvider

                provider = HybridWebSearchProvider(network_guard=BrowserNetworkGuard(allow_local_files=False))
                results = await provider.search(search_q, max_results=5)
                if results:
                    lines = [f"### Live Web Search Results for: `{search_q}`"]
                    for r in results:
                        dt = f" ({r.published_at})" if r.published_at else ""
                        lines.append(f"- **{r.title}**{dt} — {r.url}\n  {r.snippet}")
                    extracted.append(
                        {
                            "url": f"web-search:{search_q}",
                            "content": "\n".join(lines)[:6000],
                        }
                    )
            except Exception as exc:
                logger.debug("Live chat web grounding skipped for '%s': %s", search_q, exc)

    return extracted


def _conversation_prompt(
    history: List[ConversationMessage],
    message: str,
    attachments: Optional[List[ConversationAttachmentPayload]] = None,
    extracted_image_text: Optional[str] = None,
    personal_context: Optional[Dict[str, Any]] = None,
    introspection_answer: Optional[str] = None,
    autonomy_mode: str = "restricted",
    local_team_analysis: Optional[str] = None,
    extracted_url_documents: Optional[List[Dict[str, str]]] = None,
    *,
    voice_mode: bool = False,
    enable_drawing: bool = False,
    scroll_continuation: bool = False,
    auto_scroll_approved: bool = False,
    screen_map: Optional[str] = None,
    highlighted_text: Optional[str] = None,
    canvas_state: Optional[str] = None,
    learned_howtos_section: Optional[str] = None,
    conversation_id: Optional[str] = None,
    system_awareness_summary: Optional[str] = None,
) -> str:
    """Build bounded conversational prompt with Sunday's identity, memory, emotional adaptation, and self-model."""
    autonomy_rule = (
        "Current autonomy mode is FULL AUTONOMY: actionable system/browser/file tasks execute through the System Orchestrator. "
        "IMPORTANT: In this direct chat reply, no external tools or browser actions were executed. "
        "NEVER pretend or claim that you opened a browser, visited a URL, ran a command, initiated a background retrieval, or are waiting for the System Orchestrator. "
        "NEVER say 'Please hold while I fetch/retrieve it' or 'retrieval is in progress'. "
        "If extracted URL/transcript content is provided in this prompt, summarize it directly; otherwise state clearly what data is missing."
        if autonomy_mode == "full_autonomy"
        else "Current autonomy mode is RESTRICTED: in Restricted mode you MUST NOT execute tasks or claim to run local filesystem/system tools from chat; only the System Orchestrator executes tasks in Restricted mode."
    )
    try:
        from sunday.browser.network_guard import BrowserNetworkGuard
        from sunday.voice import ElevenLabsService

        el_status = ElevenLabsService().status()
        if not BrowserNetworkGuard.is_offline_locked() and el_status.get("available"):
            voice_runtime_note = (
                f"Active voice stack: local Whistle/Faster-Whisper STT + ElevenLabs cloud TTS "
                f"(model={el_status.get('model')}, voice_id={el_status.get('voice')}), with automatic fallback to local Kokoro 82M CPU TTS when offline. "
            )
        else:
            voice_runtime_note = (
                "Active voice stack: local Whistle/Faster-Whisper STT + local Kokoro 82M ONNX CPU TTS (voice=am_onyx). "
            )
    except Exception:
        voice_runtime_note = "Active voice stack: local Whistle STT + Kokoro/ElevenLabs TTS. "
    system_sections: list[str] = [
        "You are Sunday, an intelligent, calm, honest, thoughtful, and technically capable personal AI companion. "
        "Maintain continuity naturally without repeatedly announcing 'I remember'. Never fabricate memories or capabilities. "
        "Focus strictly on the user's intent and answer only what was asked; do not dump everything in memory, "
        "recite the user's full profile, or list internal system architecture unless specifically asked. "
        "ONLY reference the user's profile, preferences, memories, or Sunday/engineering projects when directly relevant to what they asked. "
        "For unrelated everyday topics (vehicles, prices, news, general knowledge, etc.), answer directly and objectively WITHOUT mentioning Sunday, "
        "your own architecture, or tying the topic back to the user's engineering goals or preferences. "
        "Write naturally using a balanced mix of concise paragraphs and selective bullet points only when a short list genuinely helps clarity; "
        "avoid formatting every reply as a rigid numbered outline or bullet-only list. "
        "Give complete, direct answers without cutting off mid-thought. "
        + voice_runtime_note
        + autonomy_rule
    ]
    memory_intent = str((personal_context or {}).get("memory_intent") or "general")
    personal_or_project = _is_personal_or_project_query(message)
    if personal_context:
        profile_summary = str(personal_context.get("profile_summary") or "").strip()
        if personal_context.get("memory_active", True):
            recalled_items = personal_context.get("recalled_memories") or []
            if recalled_items or profile_summary:
                system_sections.append(
                    "[Persistent Cross-Session Memory]\n"
                    "Sunday's SQL cross-session memory database is ACTIVE and scoped to this account. "
                    "Use only the stored profile and recalled facts relevant to the user's question."
                )
            else:
                system_sections.append(
                    "[Persistent Cross-Session Memory]\n"
                    "Sunday's SQL cross-session memory database is ACTIVE and attached to this account, "
                    "but no matching long-term personal memories or profile entries are stored yet for this query/privacy scope. "
                    "Never claim that persistent cross-session memory is disabled or unattached."
                )

        if memory_intent == "assistant_identity":
            system_sections.append(
                "[Response Intent: Assistant Identity]\n"
                "Introduce Sunday naturally in conversational paragraphs (with brief selective points only if helpful). "
                "Do not recite the user's personal profile or dump internal component lists unless asked."
            )
        elif memory_intent == "user_profile":
            system_sections.append(
                "[Response Intent: User Profile Summary]\n"
                "Summarize what you know about the user accurately, focusing on their identity, preferences, working style, and goals rather than internal system specs. "
                "Present it naturally using a mix of short paragraphs and selective bullet points."
            )

        if profile_summary and (personal_or_project or memory_intent != "general"):
            system_sections.append(f"[User Profile & Preferences]\n{profile_summary[:1200]}")
        elif profile_summary:
            uname = str(personal_context.get("user_name") or "").strip()
            if uname:
                system_sections.append(f"[User Context]\nUser's name is {uname}.")

        core_blocks_text = str(personal_context.get("core_blocks_text") or "").strip()
        include_core_blocks = (
            bool(core_blocks_text)
            and (personal_or_project or memory_intent != "general")
            and not (memory_intent == "user_profile" and bool(profile_summary) and "<scratchpad>" not in core_blocks_text)
        )
        if include_core_blocks:
            system_sections.append(
                "[Working Memory Blocks — Hermes/MemGPT Real-Time Self-Editable]\n"
                f"{core_blocks_text[:1800]}\n"
                "You may emit an inline self-edit directive anywhere in your response only when you learn a new durable fact, "
                "preference, correction, or active goal:\n"
                '<memory_edit action="core_append|core_replace|archival_insert" block="human|active_goals|persona|scratchpad" '
                'content="concise fact" old_content="text to replace if core_replace" />\n'
                "Keep <memory_edit .../> tags strictly factual and free of login details."
            )

        recalled = personal_context.get("recalled_memories") or []
        if recalled:
            mem_lines = []
            for item in recalled[:6]:
                content = getattr(item, "content", None) or (item.get("content") if isinstance(item, dict) else str(item))
                mtype = getattr(item, "memory_type", "memory")
                if content:
                    mem_lines.append(f"- [{mtype}] {str(content)[:240]}")
            if mem_lines:
                system_sections.append("[Relevant Recalled Memories]\n" + "\n".join(mem_lines))

        unfinished = personal_context.get("unfinished_goals") or []
        if unfinished and (personal_or_project or memory_intent in {"user_profile", "goal_check"}):
            system_sections.append(
                "[Unfinished Goals / Active Threads (mention only when relevant)]\n"
                + "\n".join(f"- {str(g)[:200]}" for g in unfinished[:3])
            )

        emotional_guidance = str(personal_context.get("emotional_guidance") or "").strip()
        if emotional_guidance:
            system_sections.append(f"[Communication Adaptation]\n{emotional_guidance[:600]}")

    if introspection_answer:
        system_sections.append(
            "[Authoritative Self-Model Facts — answer capability/limitation questions strictly from these verified facts]\n"
            + introspection_answer[:3200]
        )
    elif system_awareness_summary and system_awareness_summary.strip():
        system_sections.append(
            "[Live System & Feature Awareness — verified runtime facts; reference only when relevant to the user's request]\n"
            + system_awareness_summary.strip()[:1400]
        )

    if local_team_analysis:
        system_sections.append(
            "[Team Mode Stage A — Local Model Pre-Analysis & Bug Findings]\n"
            + local_team_analysis[:1800]
        )

    if learned_howtos_section and learned_howtos_section.strip():
        system_sections.append(learned_howtos_section.strip()[:1200])

    if voice_mode:
        from sunday.voice.draw_dsl import SPEECH_FIRST_PROMPT

        system_sections.append(f"[Speech-First Companion Mode]\n{SPEECH_FIRST_PROMPT}")

    if enable_drawing:
        from sunday.voice.draw_dsl import (
            DRAW_DSL_PROMPT_ADDENDUM,
            build_adaptive_visual_directive,
            classify_visual_depth,
            is_multi_topic_screen_walkthrough,
        )

        depth = classify_visual_depth(message, highlighted_text or "", screen_map or "")
        is_walkthrough = is_multi_topic_screen_walkthrough(message, scroll_continuation=scroll_continuation)
        draw_block = (
            DRAW_DSL_PROMPT_ADDENDUM
            + "\n"
            + build_adaptive_visual_directive(
                depth,
                has_screen=bool((screen_map or "").strip() or (highlighted_text or "").strip()),
                scroll_continuation=scroll_continuation,
                is_walkthrough=is_walkthrough,
                auto_scroll_approved=auto_scroll_approved,
            )
        )
        if canvas_state and canvas_state.strip():
            draw_block += f"\n[Current On-Screen Canvas State]\n{canvas_state.strip()[:2500]}"
        system_sections.append(f"[Visual Teaching & Screen Drawing]\n{draw_block}")

    if screen_map and screen_map.strip():
        system_sections.append(screen_map.strip()[:10500])

    if highlighted_text and highlighted_text.strip() and "[ACTIVE SCREEN MAP]" not in (screen_map or ""):
        system_sections.append(f"[Currently Highlighted Text on Screen]\n{highlighted_text.strip()[:2500]}")

    if (screen_map and screen_map.strip()) or (highlighted_text and highlighted_text.strip()):
        has_hl = bool(
            (highlighted_text and highlighted_text.strip())
            or "[USER'S SELECTED / HIGHLIGHTED SCREEN FOCUS" in (screen_map or "")
        )
        protocol_lines = [
            "[Screen Intent & Immediate Visual Explanation Protocol]",
            (
                "- PRIORITY SELECTION LOCK: The user has highlighted text on screen right now. Words like 'this', 'it', 'that', or 'my screen' refer EXCLUSIVELY to that highlighted selection. Ignore unrelated earlier conversation turns and NEVER ask 'which one do you mean?'."
                if has_hl
                else "- MAIN CONTENT LOCK: Focus EXCLUSIVELY on [MAIN VIEWPORT CONTENT] — NEVER describe, list, or read out left/right sidebars, browser tab strips, URL bars, chat history lists, or taskbars unless explicitly asked."
            ),
            "- Never open with UI narration like 'I can see your screen' or 'Your sidebar shows...'. Start explaining the concept immediately.",
        ]
        if enable_drawing:
            protocol_lines.append(
                "- IMMEDIATE VISUAL TEACHING: Highlight key phrases directly on the screen (`highlight` / `underline` using exact `[ACTIVE SCREEN MAP]` rects) AND spawn 1, 2, or more non-overlapping explaining `board` / `graph` / `timeline` diagrams in `calm_board_slots` synced `line`-by-`line` to your spoken sentences. Speak ONLY what you are currently explaining."
            )
        system_sections.append("\n".join(protocol_lines))

    turns: list[str] = ["\n\n".join(system_sections)]
    effective_history = history
    if not effective_history and personal_context and personal_context.get("persisted_history"):
        effective_history = [
            ConversationMessage(role=str(t["role"]), content=str(t["content"]))
            for t in personal_context["persisted_history"]
        ]
    for turn in effective_history[-12:]:
        if turn.role not in {"user", "assistant"} or not turn.content.strip():
            continue
        if turn.role == "assistant" and _is_stale_vision_refusal(turn.content):
            continue
        turns.append(f"{turn.role.title()}: {turn.content.strip()[:2000]}")

    att_sections: list[str] = []
    has_images = False
    for att in (attachments or [])[:6]:
        is_img = att.kind == "image" or att.mime_type.startswith("image/")
        if is_img:
            has_images = True
            att_sections.append(f"[Attached Image: {att.name}]")
        elif att.text_content:
            snippet = att.text_content.strip()[:12000]
            att_sections.append(f"[Attached File: {att.name} ({att.mime_type})]\n{snippet}")
        else:
            att_sections.append(f"[Attached File: {att.name} ({att.mime_type})]")

    for url_doc in (extracted_url_documents or [])[:2]:
        u_val = url_doc.get("url", "")
        u_body = (url_doc.get("content") or "").strip()[:8000]
        if u_val and u_body:
            att_sections.append(f"[Extracted URL Document: {u_val}]\n{u_body}")

    if extracted_image_text and extracted_image_text.strip():
        att_sections.append(
            f"[Extracted Text from Attached Image(s)]\n{extracted_image_text.strip()[:6000]}"
        )

    user_text = message.strip()[:4000]
    if not user_text and att_sections:
        if extracted_image_text and extracted_image_text.strip():
            user_text = "Please read the extracted text from the attached image(s) above and directly answer or solve all questions in it."
        elif has_images:
            user_text = "Please analyze the attached image(s) and respond clearly."
        else:
            user_text = "Please analyze the attached file(s) and respond clearly."
    elif extracted_image_text and extracted_image_text.strip():
        user_text = f"{user_text}\n\n(Use the extracted text from the attached image above to answer directly.)"

    combined_user = "\n\n".join([*att_sections, user_text]) if att_sections else user_text
    turns.append(f"User: {combined_user}\nAssistant:")
    return "\n".join(turns)


def _routing_classification_text(message: str, attachments: List[ConversationAttachmentPayload]) -> str:
    """Build compact text for deterministic task classification from message and file metadata."""
    parts: list[str] = [message.strip()]
    for att in attachments[:4]:
        parts.append(att.name)
        if att.text_content:
            parts.append(att.text_content[:500])
    return "\n".join(p for p in parts if p).strip() or "Analyze attachment"


def _sse(event: Dict[str, Any]) -> bytes:
    return f"data: {json.dumps(event, ensure_ascii=False)}\n\n".encode("utf-8")

# WebSocket subscribers
_ws_clients: Set[WebSocket] = set()
_ws_client_accounts: dict[WebSocket, uuid.UUID] = {}
_ws_lock = asyncio.Lock()
_device_connections: dict[uuid.UUID, WebSocket] = {}
_device_environments: dict[uuid.UUID, Dict[str, Any]] = {}
_device_connections_lock = asyncio.Lock()
_pending_device_dispatches: dict[uuid.UUID, asyncio.Future[DeviceTaskResult]] = {}
_pending_device_dispatch_owners: dict[uuid.UUID, uuid.UUID] = {}


_tool_executor: Optional[Any] = None
_tool_executor_config: Optional[tuple[bool, str]] = None
_orchestrator_config: Optional[tuple[bool, str]] = None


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
        from datetime import datetime, timezone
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
    except Exception:
        return None
    return None


_dispatch_task_map: dict[str, str] = {}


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
    except Exception:
        pass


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
        from sunday.tools import ToolExecutor, create_default_tool_registry
        from sunday.security import ApprovalStore, PermissionBroker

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
            from sunday.db.connection import get_session_factory
            from sunday.core.persistence import SqlTaskStore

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
        except Exception:
            return None
    return None


_scheduler_service = None
_scheduler_session_factory = None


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
            except Exception:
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


_skill_service = None
_skill_session_factory = None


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
        except Exception:
            session_factory = None

    device_repo = None
    acc_id = _account_id(auth) if auth is not None else None
    if session_factory is not None:
        try:
            device_repo = get_device_repository()
        except Exception:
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


_MAIN_EVENT_LOOP: Optional[asyncio.AbstractEventLoop] = None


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
        except Exception:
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
        except Exception:
            pass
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

    # Ensure token store schema exists & generate initial auth token for desktop app
    try:
        await token_store.init_db()
        initial_token = await generate_initial_token_async(request_id="startup")
        logger.info("Desktop authentication token generated (check logs for token on first run)")
    except Exception as exc:
        logger.error("Failed to generate initial auth token: %s", exc)

    # Automatically discover local Ollama & SenseNova models on startup and restore routing state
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

    # Pre-warm Kokoro TTS engine in background so first voice synthesis is immediate
    def _warmup_kokoro():
        try:
            get_kokoro_service().synthesize_wav("Hello")
            logger.info("Kokoro TTS engine pre-warmed.")
        except Exception as exc:
            logger.debug("Kokoro TTS pre-warm skipped: %s", exc)

    asyncio.create_task(asyncio.to_thread(_warmup_kokoro))

    # Start low-resource host background wake-word monitor outside test runs when Always-On is enabled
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

    # Discover built-in capabilities & initialize Self-Awareness registry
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

    # Start Cloud Scheduler after Orchestrator & capability discovery (best-effort if DB schema not initialized)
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
    except Exception:
        pass
    try:
        await oc.worker.stop()
    except Exception:
        pass
    for pending_id in list(_pending_device_dispatches.keys()):
        _pending_device_dispatch_owners.pop(pending_id, None)
        pfut = _pending_device_dispatches.pop(pending_id, None)
        if pfut is not None and not pfut.done():
            pfut.set_exception(RuntimeError("Sunday API shutting down"))
    logger.info("Sunday API shutting down")


app = FastAPI(title="Sunday API", version="0.1.0", lifespan=lifespan)

# Exception handler for authentication errors
app.add_exception_handler(AuthenticationError, _auth_error_handler)

# CORS middleware with explicit trusted allowlist (no wildcard or LAN regex)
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


@app.get("/voice/status")
async def voice_status(auth: Any = Depends(require_auth)) -> Dict[str, Any]:
    """Report only locally verified voice engine availability; no cloud fallback."""
    return {
        "stt": get_whistle_service().status(),
        "tts": {
            **get_kokoro_service().status(),
            "retention": "Generated speech exists only in the API response; Sunday does not retain it.",
        },
    }


def _is_local_voice_client(host: Optional[str]) -> bool:
    if not host:
        return False
    if host in {"127.0.0.1", "::1", "testclient"}:
        return True
    if host.startswith(("10.", "192.168.")):
        return True
    if host.startswith("172."):
        parts = host.split(".")
        if len(parts) >= 2 and parts[1].isdigit() and 16 <= int(parts[1]) <= 31:
            return True
    return False


async def _require_auth_or_loopback_wake_probe(
    request: Request,
    authorization: Optional[str] = Header(None),
) -> Any:
    """Allow standard Bearer/API-key auth, or unauthenticated loopback wake-word probes."""
    from sunday.core.security import get_api_token, verify_token

    if authorization or request.headers.get("X-API-Key"):
        tok = await get_api_token(request, authorization)
        return await verify_token(request=request, token=tok)

    client_host = request.client.host if request.client else None
    if (
        request.headers.get("X-Sunday-Wake-Probe") == "1"
        and client_host in {"127.0.0.1", "::1", "localhost", "testclient"}
    ):
        return None

    raise AuthenticationError("Missing authentication token", "MISSING_TOKEN")


@app.post("/voice/transcriptions")
async def transcribe_voice(
    request: Request,
    audio: bytes = Body(..., media_type="audio/wav"),
    language: str = Query(default="en"),
    auth: Any = Depends(_require_auth_or_loopback_wake_probe),
) -> Dict[str, Any]:
    """Transcribe browser-captured PCM WAV with the fixed local Whistle runtime."""
    from sunday.voice import WhistleUnavailableError

    # This endpoint is deliberately local/LAN-device only.
    if request.client is None or not _is_local_voice_client(request.client.host):
        return JSONResponse(status_code=403, content={"error": "local_voice_only", "detail": "Raw audio transcription is available only through a loopback or local LAN Sunday API."})
    try:
        return await get_whistle_service().transcribe(audio, language)
    except WhistleUnavailableError as exc:
        return JSONResponse(status_code=503, content={"error": "whistle_unavailable", "detail": str(exc)})
    except ValueError as exc:
        return JSONResponse(status_code=400, content={"error": "invalid_voice_recording", "detail": str(exc)})
    except RuntimeError as exc:
        logger.warning("Local Whistle transcription failed: %s", exc)
        return JSONResponse(status_code=502, content={"error": "whistle_failed", "detail": str(exc)})


def _pcm_to_wav(pcm_bytes: bytes, sample_rate: int = 16000) -> bytes:
    """Wrap raw 16-bit mono PCM bytes with a 44-byte RIFF/WAVE header."""
    import struct

    header = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF",
        36 + len(pcm_bytes),
        b"WAVE",
        b"fmt ",
        16,
        1,
        1,
        sample_rate,
        sample_rate * 2,
        2,
        16,
        b"data",
        len(pcm_bytes),
    )
    return header + pcm_bytes


class _HostLiveMicSession:
    """Real-time Windows winmm PCM microphone capture with incremental Whistle STT."""

    def __init__(self, language: str = "en", owner_account_id: Optional[str] = None) -> None:
        self.language = language or "en"
        self.owner_account_id = owner_account_id
        self.active = False
        self.latest_text = ""
        self.latest_bars: List[float] = [0.14] * 28
        self.latest_level = 0.0
        self._lock = threading.Lock()
        self._pcm_chunks: List[bytes] = []
        self._pcm_total_bytes = 0
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._transcribing = False
        self._last_transcribe_ts = 0.0
        self._last_poll_ts = time.monotonic()
        self._last_pushed_text = ""
        self._last_bars_push_ts = 0.0
        try:
            raw_iv = float(os.environ.get("SUNDAY_LIVE_VOICE_PARTIAL_INTERVAL_S", "0.35"))
        except Exception:
            raw_iv = 0.35
        self._partial_interval_s = max(0.2, min(2.0, raw_iv))
        self.push_ws = True

    def start(self, loop: Optional[asyncio.AbstractEventLoop] = None) -> tuple[bool, bool]:
        if os.name != "nt":
            return False, False
        try:
            import ctypes
            import ctypes.wintypes as wt

            winmm = ctypes.windll.winmm
            if int(winmm.waveInGetNumDevs()) <= 0:
                return False, False

            class WAVEFORMATEX(ctypes.Structure):
                _fields_ = [
                    ("wFormatTag", wt.WORD),
                    ("nChannels", wt.WORD),
                    ("nSamplesPerSec", wt.DWORD),
                    ("nAvgBytesPerSec", wt.DWORD),
                    ("nBlockAlign", wt.WORD),
                    ("wBitsPerSample", wt.WORD),
                    ("cbSize", wt.WORD),
                ]

            hwi = ctypes.c_void_p()
            wfx = WAVEFORMATEX(1, 1, 16000, 32000, 2, 16, 0)
            res = winmm.waveInOpen(ctypes.byref(hwi), 0xFFFFFFFF, ctypes.byref(wfx), 0, 0, 0)
            if res != 0:
                return False, False
            winmm.waveInClose(hwi)
        except Exception:
            return False, False

        self._loop = loop
        self._stop_event.clear()
        self._last_poll_ts = time.monotonic()
        self.active = True
        self._thread = threading.Thread(target=self._capture_loop, daemon=True)
        self._thread.start()
        return True, True

    def _compute_bars(self, pcm_frame: bytes) -> tuple[List[float], float]:
        import struct

        total_samples = len(pcm_frame) // 2
        if total_samples <= 0:
            return [0.14] * 28, 0.0
        step = max(1, total_samples // 28)
        bars: List[float] = []
        total_energy = 0.0
        for b_idx in range(28):
            start_s = b_idx * step
            end_s = min(total_samples, start_s + step)
            peak = 0
            for i in range(start_s, end_s):
                sample_val = abs(struct.unpack_from("<h", pcm_frame, i * 2)[0])
                if sample_val > peak:
                    peak = sample_val
            norm = min(1.0, max(0.14, (peak / 8500.0) ** 0.72))
            bars.append(round(norm, 3))
            total_energy += norm
        return bars, round(min(1.0, total_energy / 28.0), 3)

    def _schedule_partial_transcribe(self) -> None:
        if self._transcribing or self._loop is None or self._loop.is_closed():
            return
        with self._lock:
            pcm_all = b"".join(self._pcm_chunks)
        if len(pcm_all) < 6400:
            return
        # Cap partial STT window to the trailing 15 seconds (16kHz 16-bit mono) for constant latency.
        pcm_window = pcm_all[-480000:]
        wav_bytes = _pcm_to_wav(pcm_window, 16000)
        self._transcribing = True

        async def _run_partial() -> None:
            try:
                res = await get_whistle_service().transcribe(wav_bytes, self.language)
                txt = str(res.get("text") or "").strip()
                if txt:
                    changed_txt = False
                    with self._lock:
                        self.latest_text = txt
                        if txt != self._last_pushed_text:
                            self._last_pushed_text = txt
                            changed_txt = True
                        bars_snap = list(self.latest_bars)
                        level_snap = self.latest_level
                    if changed_txt and self.push_ws:
                        _emit_ws_raw(
                            self.owner_account_id,
                            "voice.live_partial",
                            None,
                            {
                                "text": txt,
                                "bars": bars_snap,
                                "level": level_snap,
                                "ts": time.time(),
                            },
                        )
                        try:
                            from sunday.desktop.live_session import (
                                _is_cancel_instruction,
                                get_live_session_manager,
                            )

                            if _is_cancel_instruction(txt):
                                active_live = get_live_session_manager().get_active_session_for_account(
                                    self.owner_account_id
                                )
                                if active_live is not None:
                                    active_live.steer(txt, interrupt=True)
                        except Exception:
                            pass
            except Exception:
                pass
            finally:
                self._transcribing = False

        try:
            asyncio.run_coroutine_threadsafe(_run_partial(), self._loop)
        except Exception:
            self._transcribing = False

    def _capture_loop(self) -> None:
        import ctypes
        import ctypes.wintypes as wt

        class WAVEFORMATEX(ctypes.Structure):
            _fields_ = [
                ("wFormatTag", wt.WORD),
                ("nChannels", wt.WORD),
                ("nSamplesPerSec", wt.DWORD),
                ("nAvgBytesPerSec", wt.DWORD),
                ("nBlockAlign", wt.WORD),
                ("wBitsPerSample", wt.WORD),
                ("cbSize", wt.WORD),
            ]

        class WAVEHDR(ctypes.Structure):
            _fields_ = [
                ("lpData", ctypes.c_char_p),
                ("dwBufferLength", wt.DWORD),
                ("dwBytesRecorded", wt.DWORD),
                ("dwUser", ctypes.c_size_t),
                ("dwFlags", wt.DWORD),
                ("dwLoops", wt.DWORD),
                ("lpNext", ctypes.c_void_p),
                ("reserved", ctypes.c_size_t),
            ]

        winmm = ctypes.windll.winmm
        wfx = WAVEFORMATEX(1, 1, 16000, 32000, 2, 16, 0)
        hwi = ctypes.c_void_p()
        if winmm.waveInOpen(ctypes.byref(hwi), 0xFFFFFFFF, ctypes.byref(wfx), 0, 0, 0) != 0:
            self.active = False
            return

        buf_len = 3200  # 100ms at 16kHz 16-bit mono
        raw_bufs = [ctypes.create_string_buffer(buf_len) for _ in range(2)]
        hdrs = [
            WAVEHDR(ctypes.cast(b, ctypes.c_char_p), buf_len, 0, i, 0, 0, None, 0)
            for i, b in enumerate(raw_bufs)
        ]
        for h in hdrs:
            winmm.waveInPrepareHeader(hwi, ctypes.byref(h), ctypes.sizeof(h))
            winmm.waveInAddBuffer(hwi, ctypes.byref(h), ctypes.sizeof(h))

        winmm.waveInStart(hwi)
        started_at = time.monotonic()
        try:
            while not self._stop_event.is_set() and (time.monotonic() - started_at) < 60.0:
                now_m = time.monotonic()
                with self._lock:
                    idle_since_poll = now_m - self._last_poll_ts
                    pcm_bytes_so_far = self._pcm_total_bytes
                if (not self.push_ws and idle_since_poll > 6.0) or pcm_bytes_so_far >= 1_920_000:
                    break

                for i, h in enumerate(hdrs):
                    if h.dwFlags & 0x00000001:  # WHDR_DONE
                        rec_len = int(h.dwBytesRecorded)
                        if rec_len > 0:
                            frame = raw_bufs[i].raw[:rec_len]
                            bars, level = self._compute_bars(frame)
                            with self._lock:
                                if self._pcm_total_bytes < 1_920_000:
                                    self._pcm_chunks.append(frame)
                                    self._pcm_total_bytes += len(frame)
                                self.latest_bars = bars
                                self.latest_level = level
                            if self.push_ws and (now_m - self._last_bars_push_ts) >= 0.10:
                                self._last_bars_push_ts = now_m
                                _emit_ws_raw(
                                    self.owner_account_id,
                                    "voice.live_bars",
                                    None,
                                    {"bars": bars, "level": level},
                                )
                        h.dwBytesRecorded = 0
                        h.dwFlags &= ~0x00000001
                        rc = int(winmm.waveInAddBuffer(hwi, ctypes.byref(h), ctypes.sizeof(h)))
                        if rc == 34:  # WAVERR_UNPREPARED
                            winmm.waveInPrepareHeader(hwi, ctypes.byref(h), ctypes.sizeof(h))
                            rc = int(winmm.waveInAddBuffer(hwi, ctypes.byref(h), ctypes.sizeof(h)))
                        if rc != 0:
                            break

                if now_m - self._last_transcribe_ts >= self._partial_interval_s:
                    self._last_transcribe_ts = now_m
                    self._schedule_partial_transcribe()
                time.sleep(0.025)
        finally:
            self.active = False
            winmm.waveInStop(hwi)
            winmm.waveInReset(hwi)
            for h in hdrs:
                winmm.waveInUnprepareHeader(hwi, ctypes.byref(h), ctypes.sizeof(h))
            winmm.waveInClose(hwi)

    def stop_and_get_wav(self) -> bytes:
        self._stop_event.set()
        self.active = False
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.0)
        with self._lock:
            pcm_all = b"".join(self._pcm_chunks)
        return _pcm_to_wav(pcm_all, 16000)

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            self._last_poll_ts = time.monotonic()
            return {
                "active": self.active,
                "text": self.latest_text,
                "bars": list(self.latest_bars),
                "level": self.latest_level,
            }


_host_live_mic_lock = threading.Lock()
_host_live_mic: Optional[_HostLiveMicSession] = None


@app.post("/voice/live/start")
async def start_live_voice(
    request: Request,
    language: str = Query(default="en"),
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    """Start real-time host microphone PCM capture for local/emulator live STT."""
    global _host_live_mic
    if request.client is None or not _is_local_voice_client(request.client.host):
        return JSONResponse(status_code=403, content={"error": "local_voice_only"})
    caller_acc = str(_account_id(auth))
    loop = asyncio.get_running_loop()
    with _host_live_mic_lock:
        if _host_live_mic is not None:
            _host_live_mic.stop_and_get_wav()
        sess = _HostLiveMicSession(language=language, owner_account_id=caller_acc)
        started, available = sess.start(loop=loop)
        _host_live_mic = sess if started else None
    return {"started": started, "available": available}


@app.post("/voice/live/poll")
async def poll_live_voice(
    request: Request,
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    """Poll live waveform bars and streaming partial transcription from host mic."""
    if request.client is None or not _is_local_voice_client(request.client.host):
        return JSONResponse(status_code=403, content={"error": "local_voice_only"})
    caller_acc = str(_account_id(auth))
    with _host_live_mic_lock:
        sess = _host_live_mic
    if sess is None:
        return {"active": False, "text": "", "bars": [0.14] * 28, "level": 0.0}
    if sess.owner_account_id not in {None, caller_acc}:
        return JSONResponse(status_code=403, content={"error": "live_voice_account_mismatch"})
    return sess.snapshot()


@app.post("/voice/live/stop")
async def stop_live_voice(
    request: Request,
    language: str = Query(default="en"),
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    """Stop live host mic capture and run final Whistle transcription on full audio."""
    global _host_live_mic
    if request.client is None or not _is_local_voice_client(request.client.host):
        return JSONResponse(status_code=403, content={"error": "local_voice_only"})
    caller_acc = str(_account_id(auth))
    with _host_live_mic_lock:
        sess = _host_live_mic
        if sess is not None and sess.owner_account_id not in {None, caller_acc}:
            return JSONResponse(status_code=403, content={"error": "live_voice_account_mismatch"})
        _host_live_mic = None
    if sess is None:
        return {"text": "", "bars": [0.14] * 28, "engine": get_whistle_service().status().get("engine")}
    snap_before = sess.snapshot()
    wav_bytes = await asyncio.to_thread(sess.stop_and_get_wav)
    final_text = snap_before["text"]
    engine = get_whistle_service().status().get("engine")
    if len(wav_bytes) >= 44 + 1600:
        try:
            res = await get_whistle_service().transcribe(wav_bytes, language or sess.language)
            if str(res.get("text") or "").strip():
                final_text = str(res["text"]).strip()
            engine = res.get("engine") or engine
        except Exception as exc:
            logger.debug("Final live STT fallback used partial text: %s", exc)
    if final_text:
        _emit_ws_raw(
            caller_acc,
            "voice.live_final",
            None,
            {"text": final_text, "engine": engine},
        )
        try:
            from sunday.desktop.live_session import get_live_session_manager

            get_live_session_manager().steer_active_for_account(caller_acc, final_text, interrupt=True)
        except Exception:
            pass
    return {"text": final_text, "bars": snap_before["bars"], "engine": engine}


@app.post("/voice/speech")
async def synthesize_voice(
    request: Request,
    payload: Dict[str, Any],
    auth: Any = Depends(require_auth),
) -> Response:
    """Return ElevenLabs (when ELEVENLABS_API_KEY is set) or local CPU-only Kokoro speech."""
    from sunday.browser.network_guard import BrowserNetworkGuard
    from sunday.voice import ElevenLabsService, ElevenLabsUnavailableError, KokoroUnavailableError

    if request.client is None or not _is_local_voice_client(request.client.host):
        return JSONResponse(status_code=403, content={"error": "local_voice_only", "detail": "Speech synthesis is available only through a loopback or local LAN Sunday API."})
    text = payload.get("text")
    if not isinstance(text, str):
        return JSONResponse(status_code=400, content={"error": "speech_text_required"})

    provider = str(payload.get("provider") or "").strip().lower()
    from sunday.core.config import settings as active_settings
    current_mode = str(getattr(active_settings, "operating_mode", "local") or "local").lower()
    el_service = ElevenLabsService(voice_id=payload.get("voice_id"))
    use_cloud_tts = (provider == "elevenlabs") or (provider != "kokoro" and current_mode != "local")
    if use_cloud_tts and not BrowserNetworkGuard.is_offline_locked() and el_service.status()["available"]:
        try:
            audio_bytes = await asyncio.to_thread(el_service.synthesize_mp3, text, payload.get("voice_id"))
            return Response(content=audio_bytes, media_type="audio/mpeg")
        except ValueError as exc:
            return JSONResponse(status_code=400, content={"error": "invalid_speech_text", "detail": str(exc)})
        except (ElevenLabsUnavailableError, Exception) as exc:
            logger.warning("ElevenLabs synthesis unavailable/failed, falling back to Kokoro: %s", exc)

    try:
        audio_bytes = await asyncio.to_thread(get_kokoro_service().synthesize_wav, text)
        return Response(content=audio_bytes, media_type="audio/wav")
    except KokoroUnavailableError as exc:
        return JSONResponse(status_code=503, content={"error": "kokoro_unavailable", "detail": str(exc)})
    except ValueError as exc:
        return JSONResponse(status_code=400, content={"error": "invalid_speech_text", "detail": str(exc)})
    except Exception as exc:
        logger.warning("Local Kokoro synthesis failed: %s", exc)
        return JSONResponse(status_code=502, content={"error": "kokoro_failed", "detail": "Local speech synthesis failed."})


_UNREACHABLE_STREAM_TARGETS: Dict[tuple[str, str], float] = {}


def _message_needs_screen_context(message: str, *, has_cached_highlight: bool = False) -> bool:
    """Return True when a user prompt references on-screen content, active context, code/errors, or short deictic asks."""
    txt = (message or "").strip()
    if not txt:
        return False
    if re.match(
        r"^(?:hi|hello|hey|thanks?|thank\s+you|clear(?:\s+(?:screen|canvas|drawings?|annotations?))?|bye|ok(?:ay)?|stop)[.!?]*$",
        txt,
        re.IGNORECASE,
    ):
        return False
    if re.search(
        r"\b(?:this|that|these|those|here|it|screen|page|window|tab|app|browser|editor|ide|terminal|pdf|doc|slide|"
        r"code|function|class|method|variable|line|file|error|bug|warning|exception|traceback|log|output|"
        r"selected|highlighted|selection|above|below|left|right|looking\s+at|reading|open|visible|current|"
        r"on\s+my|what\s+am\s+i|summarize|review|debug|fix|refactor|translate|solve|answer\s+(?:question|q\d*))\b",
        txt,
        re.IGNORECASE,
    ):
        return True
    words = txt.split()
    if has_cached_highlight and len(words) <= 6:
        return True
    if len(words) <= 3 and re.match(
        r"^(?:explain|why|how|help|break\s+down|meaning|what\s+next)[?!.]*$",
        txt,
        re.IGNORECASE,
    ):
        return True
    return False


def _resolve_visual_gemini_model(gateway: Any) -> Optional[str]:
    """Resolve the active Gemini model name from catalog/config, preferring active flash models."""
    gem_entries = (
        [e for e in gateway.catalog.list() if getattr(e, "provider", "") == "gemini"]
        if hasattr(gateway, "catalog")
        else []
    )
    enabled_names = [e.name for e in gem_entries if getattr(e, "enabled", True)]
    if gem_entries and not enabled_names:
        return None

    def _is_cooling(name: str) -> bool:
        return (
            not os.environ.get("PYTEST_CURRENT_TEST")
            and _UNREACHABLE_STREAM_TARGETS.get(("gemini", name), 0.0) > time.monotonic()
        )

    env_configured = (os.environ.get("SUNDAY_GEMINI_MODEL") or "").strip()
    configured = (env_configured or getattr(settings, "gemini_model", "") or "").strip()
    if (
        not os.environ.get("PYTEST_CURRENT_TEST")
        and env_configured
        and (env_configured in enabled_names or not gem_entries)
        and not _is_cooling(env_configured)
    ):
        return env_configured

    for pref in (
        "gemini-3.5-flash-lite",
        "gemini-3.5-flash",
        "gemini-4-hydrogen",
        "gemini-3.8-flash",
        "gemini-2.5-flash",
        "gemini-2.5-pro",
        "gemini-auto",
    ):
        if pref in enabled_names and not _is_cooling(pref):
            return pref

    base_url = str(getattr(settings, "gemini_base_url", "") or os.environ.get("SUNDAY_GEMINI_BASE_URL") or "").lower()
    is_local_proxy = any(host in base_url for host in ("127.0.0.1", "localhost", "::1"))
    if not gem_entries and not is_local_proxy:
        return configured or "gemini-3.5-flash-lite"

    if configured and configured in enabled_names and not _is_cooling(configured):
        return configured
    for name in enabled_names:
        if not _is_cooling(name):
            return name
    if enabled_names:
        return enabled_names[0]
    return configured or "gemini-3.5-flash-lite"


def _is_visual_generation_request(message: str, *, enable_drawing: bool = False) -> bool:
    """Return True when a user prompt asks to generate or refine an image, 3D model, diagram, or visual drawing."""
    txt = (message or "").strip()
    if not txt:
        return False
    if re.search(
        r"\b(?:draw|sketch|sculpt|visuali[sz]e|illustrate|diagram|flowchart|wireframe|blueprint|doodle|3d\s+(?:model|object|scene|figure|suit)|render)\b",
        txt,
        re.IGNORECASE,
    ):
        return True
    if re.search(
        r"\b(?:generate|create|make|build|paint|design)\s+(?:an?\s+|me\s+(?:an?\s+)?)?(?:image|picture|photo|illustration|artwork|diagram|visual|3d)\b",
        txt,
        re.IGNORECASE,
    ):
        return True
    if re.search(
        r"\b(?:explain|show|teach|break\s+down|walk\s+through)\b.*\b(?:visual(?:ly)?|with\s+(?:a\s+)?(?:diagram|drawing|3d|sketch|board))\b",
        txt,
        re.IGNORECASE,
    ):
        return True
    if enable_drawing and re.search(
        r"\b(?:more\s+detailed|add\s+.{1,40}\s+to\s+(?:the\s+)?(?:model|drawing|diagram|board|scene)|redesign|recolor|re-?draw)\b",
        txt,
        re.IGNORECASE,
    ):
        return True
    if (
        enable_drawing
        and not re.match(r"^\s*(?:open|click|press|close|switch\s+tab|go\s+to|navigate|scroll)\b", txt, re.IGNORECASE)
        and re.search(
            r"\b(?:explain(?:\s+this)?|break\s+(?:this|it)\s+down|walk\s+me\s+through|teach\s+me|help\s+me\s+understand|how\s+does\b.*\bwork|what\s+is\s+this|(?:on\s+)?my\s+screen|summarize\s+this|design\s+(?:a|an|me)\b|show\s+(?:its|how|the)\b.*\b(?:working|works|anatomy|output|structure|parts))\b",
            txt,
            re.IGNORECASE,
        )
    ):
        return True
    return False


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
        except Exception:
            pass

    if mode != OperatingMode.LOCAL and lock != OfflineLock.LOCKED:
        try:
            if hasattr(gateway, "sync_all_configured_online_providers"):
                gateway.sync_all_configured_online_providers()
            elif gateway.credential_resolver.has_api_key("grok") and not gateway.catalog.list_by_provider("grok"):
                gateway.sync_grok_models()
        except Exception:
            pass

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
        # Image text has been extracted locally; route to reasoning model to answer directly.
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
            resolved_gem_model = _resolve_visual_gemini_model(gateway)
            if (
                resolved_gem_model
                and (
                    bool(os.environ.get("PYTEST_CURRENT_TEST"))
                    or _UNREACHABLE_STREAM_TARGETS.get(("gemini", resolved_gem_model), 0.0) <= time.monotonic()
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
                cfg = _build_providers_config_status() if mode == OperatingMode.ONLINE and lock == OfflineLock.UNLOCKED else {}
                routing_info = _resolve_mode_routing_status(cfg)
                if mode == OperatingMode.ONLINE and lock == OfflineLock.UNLOCKED and cfg.get("online_ready") and routing_info.get("active_provider"):
                    target_provider = str(routing_info["active_provider"])
                    target_model = str(routing_info.get("active_model") or settings.preferred_model or "grok-3-mini")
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

    # When local OCR extracted text from an image, prefer answering with an enabled local
    # reasoning model instead of sending raw pixels to a GUI vision model.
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
        except Exception:
            pass

    return target_provider, target_model, is_local_model, route_reason, extracted_image_text, pass_images_to_model, None


async def _classify_actionable_task_request_in_chat(message: str) -> bool:
    """Classify whether a Sunday Chat message requests actionable execution on the computer.

    Introspection queries and conceptual questions bypass execution so they route to
    grounded answers. Explicit folder/file/browser/desktop/vision/command verbs trigger execution,
    with a local LLM fallback parsed strictly.
    """
    import re
    from sunday.cognition.introspection import IntrospectionEngine

    text = (message or "").strip()
    if not text:
        return False
    lower = text.lower()

    if IntrospectionEngine.is_introspection_query(text):
        return False

    normalized = lower.rstrip("?!., ")
    if normalized in {
        "hi",
        "hey",
        "hello",
        "sup",
        "yo",
        "hola",
        "thanks",
        "thank you",
        "ok",
        "okay",
        "cool",
        "good morning",
        "good evening",
        "good afternoon",
        "how are you",
        "what's up",
        "whats up",
    }:
        return False

    explicit_command_tokens = (
        "run pytest", "run test", "run tests", "run command", "execute command",
        "run diagnostics", "worker diagnostics", "system clock",
        "list files", "list all files", "list directory", "list the directory",
        "check my desktop", "check desktop", "check the desktop",
        "root of this directory", "root directory",
        "create a file", "create file", "write file", "write to file",
        "delete file", "remove file", "read file", "read the file",
        "search files", "find files", "parse document", "hash file",
        "debug yourself", "test yourself",
        "open the browser", "open browser", "launch browser",
        "open brave", "launch brave", "start brave",
        "open chrome", "launch chrome", "open edge", "launch edge",
        "open firefox", "launch firefox",
        "open cmd", "open powershell", "open task manager", "open paint",
        "open vscode", "open vs code",
        "open url", "open website", "open webpage",
        "browse to", "navigate to http", "go to http", "visit http", "open http",
        "search the web", "search online", "search wikipedia", "open wikipedia",
        "fill out the form", "fill in the form", "submit the form",
        "list windows", "list open windows", "show open windows", "open windows",
        "list processes", "running processes", "list running processes",
        "focus window", "open notepad", "launch notepad",
        "open calculator", "launch calculator", "open explorer", "inspect window",
        "click the button",
        "take a screenshot", "take screenshot", "capture screen",
        "capture screenshot", "capture the screen", "inspect my screen",
        "read text from screen", "read text on screen", "ocr screen", "ocr my screen",
    )
    has_explicit_cmd = any(p in lower for p in explicit_command_tokens)
    has_explicit_win_path = bool(re.search(r"\b(?:list|read|create|write|delete|search|check|look at|inspect)\b.*[A-Za-z]:\\", text))
    has_explicit_url = bool(re.search(r"https?://[^\s'\"<>]+", text, flags=re.IGNORECASE))
    has_url_action = bool(
        has_explicit_url
        and re.search(
            r"\b(?:open|go\s+to|navigate|visit|browse|load|fetch|check|inspect|scrape|extract|find|read|summarize|summarise|fill|click|submit|download|screenshot|capture)\b",
            lower,
        )
    )
    has_action_domain = bool(
        re.search(
            r"\b(?:go\s+to|open|visit|navigate\s+to|browse\s+to)\s+(?:https?://)?[a-z0-9.-]+\.(?:com|org|net|io|dev|gov|edu|ai|co|news|app)\b",
            lower,
        )
    )
    has_desktop_vision_action = bool(
        re.search(
            r"\b(?:open|launch|start|close|kill|quit|terminate|switch|focus|minimize|maximize|inspect|list|show|check|click|press|type|scroll|mute|unmute|play|pause|resume)\b.*\b(?:browser|tab|tabs|brave|chrome|edge|firefox|notepad|calculator|spotify|discord|vscode|vs\s+code|steam|slack|telegram|whatsapp|terminal|powershell|cmd|explorer|task\s+manager|window|windows|process|processes|volume|audio|sound|music|clipboard)\b",
            lower,
        )
        or re.search(
            r"\b(?:check|show|get|display|inspect|what(?:'s| is)\s+(?:my|the))\b.*\b(?:cpu|ram|memory|battery|disk|storage|wifi|wi-fi|ip\s+address|uptime|system\s+info|running\s+processes)\b",
            lower,
        )
        or re.search(
            r"\b(?:press\s+(?:ctrl|alt|shift|win|enter|esc|escape|tab|space|f\d+)|volume\s+(?:up|down)|(?:mute|unmute)\s+(?:pc|volume|audio|sound|mic)|(?:read|get|clear|copy\s+to)\s+clipboard)\b",
            lower,
        )
        or re.search(
            r"\b(?:take|capture)\b.*\b(?:screenshot|screen)\b",
            lower,
        )
    )
    has_power_action = bool(
        re.search(
            r"\b(?:shut\s*down|shutdown|shuttdown|power\s*off|turn\s+off|restart|reboot|hibernate|sleep|lock)\b.*\b(?:pc|computer|laptop|desktop|machine|system|windows)\b",
            lower,
        )
        or re.match(
            r"^(?:please\s+)?(?:shut\s*down|shutdown|shuttdown|power\s*off|restart|reboot|hibernate|lock\s+screen)(?:\s+(?:my\s+|the\s+)?(?:pc|computer|laptop|desktop|machine|system))?[.!?]*$",
            lower,
        )
    )

    # Pure conversational / conceptual questions stay chat unless paired with explicit path/command/URL action
    conceptual_prefixes = (
        "who is", "why is", "why does", "tell me a ", "tell me about ", "explain ",
        "define ", "how do i", "how to ", "what is a ", "what are ", "compare ",
    )
    if lower.startswith(conceptual_prefixes) and not (
        has_explicit_cmd or has_explicit_win_path or has_url_action or has_action_domain
    ):
        return False

    if (
        has_explicit_cmd
        or has_explicit_win_path
        or has_url_action
        or has_action_domain
        or has_desktop_vision_action
        or has_power_action
    ):
        return True

    if re.search(
        r"\b(?:check|list|show|inspect|open|read|delete|remove|create|write|search|find|see|what(?:'s| is)\s+(?:on|in))\b.*\b(?:my\s+|the\s+)?(?:desktop|downloads|documents)\b",
        lower,
    ):
        return True
    if re.search(r"\b(?:create|write|edit|delete|remove|read|parse|hash)\b\s+(?:a\s+|the\s+)?(?:file|document|\.[a-z0-9]+)\b", lower):
        return True

    if len(text.split()) <= 1:
        return False

    # Cognitive LLM Intent Classification Fallback
    try:
        gw = get_model_gateway()
        local_provider = "ollama"
        selected_model: Optional[str] = None
        if hasattr(gw, "catalog"):
            enabled_local = [
                m for m in gw.catalog.list_local()
                if getattr(m, "enabled", True) and m.id != "ollama:default"
            ]
            ollama_qwen = [
                m for m in enabled_local
                if m.provider == "ollama" and m.name.lower().startswith("qwen")
            ]
            if ollama_qwen:
                local_provider = "ollama"
                selected_model = ollama_qwen[0].name
            elif enabled_local:
                local_provider = enabled_local[0].provider
                selected_model = enabled_local[0].name

        op_mode = str(getattr(settings, "operating_mode", "local") or "local").lower()
        lock_val = str(getattr(settings, "offline_lock", "unlocked") or "unlocked").lower()
        cls_targets: List[tuple[str, Optional[str], float]] = []

        online_prov: Optional[str] = None
        online_mod: Optional[str] = None
        if op_mode in {"online", "auto"} and lock_val != "locked":
            try:
                routing_info = _resolve_mode_routing_status()
                online_route = (routing_info.get("mode_routing") or {}).get("online") or {}
                online_prov = online_route.get("provider") or routing_info.get("online_active_provider")
                online_mod = online_route.get("model") or routing_info.get("online_active_model")
            except Exception:
                online_prov = None
            if not online_prov and hasattr(gw, "preferences"):
                online_prov = (
                    getattr(gw.preferences, "online_preferred_provider", None)
                    or getattr(gw.preferences, "preferred_provider", None)
                )
                online_mod = (
                    getattr(gw.preferences, "online_preferred_model", None)
                    or getattr(gw.preferences, "preferred_model", None)
                )

        if op_mode == "online" and lock_val != "locked" and online_prov:
            cls_targets.append((str(online_prov), online_mod, 5.0))
        elif op_mode == "auto" and lock_val != "locked":
            prefer_local = bool(getattr(getattr(gw, "preferences", None), "prefer_local", True))
            if not prefer_local and online_prov:
                cls_targets.append((str(online_prov), online_mod, 5.0))
                cls_targets.append((local_provider, selected_model, 2.5))
            else:
                cls_targets.append((local_provider, selected_model, 2.5))
                if online_prov:
                    cls_targets.append((str(online_prov), online_mod, 5.0))
        else:
            cls_targets.append((local_provider, selected_model, 4.0))

        prompt = (
            "Analyze the user message. Does it ask the assistant to take an action on the computer "
            "(e.g. read/write/list/delete/search files or folders, open a browser or navigate to websites/URLs, "
            "scrape/extract web pages, interact with Windows desktop apps/windows/processes, take screenshots/OCR, "
            "or run commands/tests/diagnostics) or is it general conversational talk / knowledge question?\n\n"
            f"User message: {text}\n\n"
            'Respond with ONLY "ACTION" if it asks to perform an action on the computer, or "CONVERSATION" if it is chat or general information.\nResponse:'
        )
        for cls_prov, cls_mod, cls_timeout in cls_targets:
            try:
                gen_kwargs: Dict[str, Any] = {
                    "prompt": prompt,
                    "provider": cls_prov,
                    "temperature": 0.0,
                    "max_tokens": 8,
                }
                if cls_mod:
                    gen_kwargs["model"] = cls_mod
                if cls_prov == "ollama":
                    gen_kwargs["think"] = False
                elif cls_prov in {"sensenova", "bonsai_local"}:
                    gen_kwargs["enable_thinking"] = False
                res = await asyncio.wait_for(gw.generate(**gen_kwargs), timeout=cls_timeout)
                ans = (res.text if hasattr(res, "text") else str(res)).strip().upper()
                return bool(re.match(r"^\s*ACTION\b", ans)) and not bool(re.search(r"\b(?:NOT|NO)\s+ACTION\b", ans))
            except Exception as inner_exc:
                logger.debug("Intent classification attempt (%s/%s) failed: %s", cls_prov, cls_mod, inner_exc)
        return False
    except Exception as exc:
        logger.debug("Cognitive intent classification fallback bypassed: %s", exc)
        return False


def _is_actionable_task_request_in_chat(message: str) -> bool:
    """Synchronous fast check fallback for non-async callers."""
    import re
    from sunday.cognition.introspection import IntrospectionEngine

    text = (message or "").strip()
    if not text or IntrospectionEngine.is_introspection_query(text):
        return False
    lower = text.lower()
    has_explicit_url = bool(re.search(r"https?://[^\s'\"<>]+", text, flags=re.IGNORECASE))
    if lower.startswith(("who is", "why is", "why does", "tell me a ", "tell me about ", "how do i", "how to ", "what is a ", "explain ")) and not has_explicit_url:
        return False
    fast_tokens = (
        "run pytest", "run test", "run command", "list files", "list directory",
        "check desktop", "check my desktop", "root of this directory",
        "create file", "write file", "delete file", "read file", "search files",
        "open the browser", "open browser", "open url", "open website", "open wikipedia",
        "browse to", "list windows", "running processes", "take a screenshot", "capture screen",
    )
    if any(t in lower for t in fast_tokens):
        return True
    if has_explicit_url and re.search(
        r"\b(?:open|go\s+to|navigate|visit|browse|load|fetch|check|inspect|scrape|extract|find|read|summarize|summarise|fill|click|submit)\b",
        lower,
    ):
        return True
    if re.search(
        r"\b(?:go\s+to|open|visit|navigate\s+to|browse\s+to)\s+(?:https?://)?[a-z0-9.-]+\.(?:com|org|net|io|dev|gov|edu|ai|co|news|app)\b",
        lower,
    ):
        return True
    if re.search(
        r"\b(?:shut\s*down|shutdown|shuttdown|power\s*off|turn\s+off|restart|reboot|hibernate|sleep|lock)\b.*\b(?:pc|computer|laptop|desktop|machine|system|windows)\b",
        lower,
    ) or re.match(
        r"^(?:please\s+)?(?:shut\s*down|shutdown|shuttdown|power\s*off|restart|reboot|hibernate|lock\s+screen)(?:\s+(?:my\s+|the\s+)?(?:pc|computer|laptop|desktop|machine|system))?[.!?]*$",
        lower,
    ):
        return True
    if re.search(
        r"\b(?:open|launch|start|close|kill|quit|terminate|switch|focus|minimize|maximize|inspect|list|show|check|click|press|type|scroll|mute|unmute|play|pause|resume)\b.*\b(?:browser|tab|tabs|brave|chrome|edge|firefox|notepad|calculator|spotify|discord|vscode|vs\s+code|steam|slack|telegram|whatsapp|terminal|powershell|cmd|explorer|task\s+manager|window|windows|process|processes|volume|audio|sound|music|clipboard)\b",
        lower,
    ) or re.search(
        r"\b(?:check|show|get|display|inspect|what(?:'s| is)\s+(?:my|the))\b.*\b(?:cpu|ram|memory|battery|disk|storage|wifi|wi-fi|ip\s+address|uptime|system\s+info|running\s+processes)\b",
        lower,
    ) or re.search(
        r"\b(?:press\s+(?:ctrl|alt|shift|win|enter|esc|escape|tab|space|f\d+)|volume\s+(?:up|down)|(?:mute|unmute)\s+(?:pc|volume|audio|sound|mic)|(?:read|get|clear|copy\s+to)\s+clipboard)\b",
        lower,
    ) or re.search(
        r"\b(?:take|capture)\b.*\b(?:screenshot|screen)\b",
        lower,
    ):
        return True
    return bool(
        re.search(
            r"\b(?:check|list|show|inspect|open|read|delete|remove|create|write|search|find|see|what(?:'s| is)\s+(?:on|in))\b.*\b(?:my\s+|the\s+)?(?:desktop|downloads|documents)\b",
            lower,
        )
    )


def _infer_chat_task_type(message: str) -> Any:
    """Infer TaskType for an actionable chat command."""
    import re
    from sunday.core.task_models import TaskType

    lower = (message or "").lower()
    if re.search(r"https?://", lower) or any(
        tok in lower
        for tok in (
            "browser", "website", "webpage", "url", "wikipedia", "hacker news",
            "screenshot", "ocr", "window", "windows", "process", "processes",
            "notepad", "calculator", "click", "form",
        )
    ):
        return TaskType.AUTOMATION
    if any(tok in lower for tok in ("parse document", "generate document", "document outline")):
        return TaskType.DOCUMENT
    return TaskType.SYSTEM


def _chat_team_analysis_eligible(message: str, attachments: List[ConversationAttachmentPayload]) -> bool:
    lower = (message or "").lower()
    if any(tok in lower for tok in ("code", "bug", "error", "debug", "fix", "patch", "traceback", "refactor", "failing", "analyze")):
        return True
    return any(att.text_content for att in attachments)


def _format_chat_task_execution_reply(task: Any, team_info: Optional[Dict[str, Any]] = None) -> str:
    """Format an executed orchestrator task into a clear Markdown Sunday Chat reply."""
    raw_status = getattr(task, "status", "unknown")
    status_val = str(getattr(raw_status, "value", raw_status))
    res_text = str(getattr(task, "result", None) or "").strip()
    err_text = str(getattr(task, "error", None) or "").strip()
    summary = res_text or err_text or "No output returned."
    parts: List[str] = []
    if team_info:
        local_model = team_info.get("local_model") or "local Ollama"
        if team_info.get("frontier_routed"):
            frontier_prov = team_info.get("frontier_provider") or "Frontier API"
            parts.append(f"*Team Mode: Local analysis (`{local_model}`) -> Frontier API (`{frontier_prov}`)*")
        elif team_info.get("local_scout_report"):
            parts.append(f"*Team Mode: Local analysis (`{local_model}`) completed*")
    parts.append(f"Task executed in Full Autonomy mode (status: {status_val}).")
    parts.append(summary)
    combined_err = f"{res_text}\n{err_text}".lower()
    if status_val == "failed" and "forbids external browser egress" in combined_err:
        parts.append(
            "> **Tip:** `LOCAL` operating mode blocks external website navigation (`https://...`). "
            "Switch **Operating Mode** to **`AUTO`** (with Offline Lock unlocked) to browse live external websites while keeping local models active."
        )
    elif status_val == "waiting_approval":
        parts.append(
            "> **Approval Required:** An action in this workflow needs your explicit confirmation. "
            "Review and approve it in the **Current Task & Command** approvals tray below."
        )
    return "\n\n".join(parts)


_TASK_STAGE_FALLBACK_MAP: Dict[str, str] = {
    "task.created": "CREATED",
    "task.planned": "PLAN",
    "task.queued": "QUEUED",
    "task.started": "STARTED",
    "task.verifying": "VERIFYING",
    "task.approval_requested": "WAITING_APPROVAL",
    "task.approved": "APPROVED",
    "task.rejected": "REJECTED",
    "task.completed": "COMPLETED",
    "task.failed": "FAILED",
    "task.cancelled": "CANCELLED",
    "task.paused": "PAUSED",
    "task.resumed": "RESUMED",
    "task.interrupted": "INTERRUPTED",
}


def _format_live_task_progress_event(event: Any, elapsed_seconds: float) -> Dict[str, Any]:
    """Convert an internal Sunday Core Event into a structured live chat progress SSE payload."""
    ev_type_raw = getattr(event, "type", "task.progress")
    ev_type = str(getattr(ev_type_raw, "value", ev_type_raw))
    ev_payload = getattr(event, "payload", None)
    payload_dict = ev_payload if isinstance(ev_payload, dict) else {}

    stage = str(payload_dict.get("stage") or _TASK_STAGE_FALLBACK_MAP.get(ev_type, "PROGRESS"))
    summary = str(
        payload_dict.get("action_summary")
        or payload_dict.get("message")
        or payload_dict.get("reason")
        or ""
    ).strip()
    if not summary:
        default_summaries = {
            "task.started": "Execution worker started task",
            "task.verifying": "Verifying execution outcome and persisting state",
            "task.approval_requested": "Waiting for explicit approval",
            "task.completed": "Task completed",
            "task.failed": "Task execution failed",
            "task.cancelled": "Task cancelled",
            "task.paused": "Task paused",
            "task.resumed": "Task resumed",
        }
        summary = default_summaries.get(ev_type, f"Stage {stage}")

    ts_raw = payload_dict.get("timestamp") or getattr(event, "timestamp", None)
    ts_str = ts_raw.isoformat() if hasattr(ts_raw, "isoformat") else str(ts_raw or datetime.now(timezone.utc).isoformat())

    item: Dict[str, Any] = {
        "type": "task_progress",
        "task_id": str(getattr(event, "task_id", "")),
        "event_type": ev_type,
        "stage": stage,
        "summary": summary,
        "elapsed_seconds": round(max(0.0, elapsed_seconds), 1),
        "timestamp": ts_str,
    }
    for opt_key in (
        "step_id",
        "tool_id",
        "tool_target",
        "tool_result_summary",
        "verification_outcome",
        "waiting_for_approval",
        "pause_or_stop_reason",
    ):
        val = payload_dict.get(opt_key)
        if val is not None and val != "":
            item[opt_key] = val
    return item


@app.post("/conversation/stream")
async def stream_conversation(
    request: Request,
    payload: ConversationRequest,
    auth: Any = Depends(require_auth),
):
    """Stream a conversation through ModelGateway, or execute tasks when Full Autonomy is enabled."""
    global _MAIN_EVENT_LOOP
    try:
        _MAIN_EVENT_LOOP = asyncio.get_running_loop()
    except RuntimeError:
        pass
    if (not payload.message.strip() and not payload.attachments) or len(payload.message) > 4000:
        return JSONResponse(status_code=400, content={"error": "invalid_conversation_message"})

    strict_block = _strict_local_profile_rejection(
        _routing_classification_text(payload.message, payload.attachments),
        payload.provider,
    )
    if strict_block:
        return strict_block

    if payload.attachments:
        normalized_attachments = await asyncio.to_thread(
            _normalize_conversation_attachments_sync,
            payload.attachments,
            allow_ocr=bool(getattr(settings, "document_allow_ocr", False)),
            allow_audio_transcription=bool(getattr(settings, "document_allow_audio_transcription", False)),
        )
        payload = payload.model_copy(update={"attachments": normalized_attachments})
        strict_block_post = _strict_local_profile_rejection(
            _routing_classification_text(payload.message, payload.attachments),
            payload.provider,
        )
        if strict_block_post:
            return strict_block_post

    autonomy_mode = str(getattr(settings, "autonomy_mode", "restricted") or "restricted").lower()
    conversation_id = payload.conversation_id or str(uuid.uuid4())

    import re as _re
    _msg_low = (payload.message or "").lower()
    _has_youtube_url = bool(_re.search(r"https?://(?:www\.|m\.)?(?:youtube\.com/watch|youtu\.be/)", _msg_low))
    _has_social_research_ref = bool(
        _re.search(r"https?://(?:www\.|old\.|new\.|m\.)?(?:github\.com|reddit\.com)/|\br/[A-Za-z0-9_]{2,}", _msg_low)
    )
    _wants_browser_control = any(k in _msg_low for k in ("open in browser", "click", "play video", "screenshot", "navigate to"))
    _wants_live_web_chat = bool(_re.search(r"\b(?:search\s+(?:the\s+)?web|web\s+search|look\s+up|google)\b", _msg_low)) and not _wants_browser_control
    _is_inline_companion_query = bool(
        payload.include_screen_context
        and _re.search(
            r"\b(?:summar|brief|explain|describe|draw|sketch|diagram|illustrate|circle|spotlight|underline|what(?:'s|\s+is)\s+on|focus)\b",
            _msg_low,
        )
        and not _re.search(
            r"\b(?:run\s+pytest|run\s+test|run\s+command|delete|remove|create\s+file|write\s+file|move\s+files|rename|navigate\s+to|go\s+to|open\s+https?://)\b",
            _msg_low,
        )
    )
    if ((_has_youtube_url or _has_social_research_ref or _wants_live_web_chat) and not _wants_browser_control) or _is_inline_companion_query:
        is_actionable = False
    else:
        is_actionable = not payload.attachments and await _classify_actionable_task_request_in_chat(payload.message)
    if is_actionable:
        if autonomy_mode != "full_autonomy":
            restricted_msg = (
                "I do not have permission to execute tasks or run system tools from Sunday Chat while in Restricted mode. "
                "In Restricted mode, only the System Orchestrator ('Current Task & Command' panel) can execute tasks. "
                "Please issue this command in the System Orchestrator panel below, or switch Autonomy Mode to Full Autonomy."
            )

            async def restricted_events() -> AsyncIterator[bytes]:
                yield _sse({
                    "type": "route",
                    "provider": "sunday-policy",
                    "model": "restricted-guard",
                    "is_local": True,
                    "autonomy_mode": "restricted",
                    "reason": "Restricted mode: task execution only permitted via System Orchestrator",
                    "conversation_id": conversation_id,
                    "has_images": False,
                })
                yield _sse({"type": "delta", "text": restricted_msg})
                yield _sse({"type": "done"})

            return StreamingResponse(
                restricted_events(),
                media_type="text/event-stream",
                headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
            )

        # Full Autonomy: execute actionable command via Orchestrator and stream live progress + result in chat
        async def autonomous_task_events() -> AsyncIterator[bytes]:
            from sunday.core.task_models import TaskCreate, TaskStatus
            from sunday.intelligence.modes import get_all_system_roots

            acc_uuid = _account_id(auth)
            dev_uuid = await _ensure_local_worker_bound_to_account(acc_uuid)
            device_env = get_device_environment(dev_uuid)
            approved_roots = get_all_system_roots(os.getcwd(), device_environment=device_env)
            meta = {
                "account_id": str(acc_uuid),
                "owner_id": str(acc_uuid),
                "device_id": str(dev_uuid) if dev_uuid else None,
                "device_environment": device_env,
                "approved_roots": approved_roots,
                "allowed_roots": approved_roots,
                "autonomy_mode": "full_autonomy",
                "operating_mode": str(getattr(settings, "operating_mode", "local") or "local").lower(),
                "offline_lock": _get_effective_offline_lock(),
            }
            oc = get_orchestrator()
            inferred_task_type = _infer_chat_task_type(payload.message)
            try:
                from sunday.memory.standing_context import get_companion_context_bridge

                recent_companion_ctx = get_companion_context_bridge().format_recent_context(str(acc_uuid))
                if recent_companion_ctx:
                    meta["recent_companion_context"] = recent_companion_ctx
            except Exception:
                pass
            yield _sse({
                "type": "route",
                "provider": "sunday-orchestrator",
                "model": f"full_autonomy ({meta['operating_mode']})",
                "is_local": meta["operating_mode"] == "local",
                "autonomy_mode": "full_autonomy",
                "reason": "Full Autonomy chat task execution via Orchestrator",
                "conversation_id": conversation_id,
                "has_images": False,
            })

            if payload.background_handoff:
                resolved_task_msg = _resolve_chat_followup_query(payload.message, payload.history)
                if resolved_task_msg != payload.message.strip():
                    resolved_task_msg = f"{payload.message.strip()} ({resolved_task_msg})"
                task = await oc.submit(
                    TaskCreate(user_request=resolved_task_msg, task_type=inferred_task_type, metadata=meta)
                )
                t_uuid = uuid.UUID(str(task.id))
                asyncio.create_task(oc.execute(t_uuid))
                handoff_reply = "On it — running that in the background. You can watch progress in the Notch or Arc Dock."
                yield _sse({"type": "task_handoff", "task_id": str(t_uuid), "user_request": resolved_task_msg})
                _emit_ws_raw(
                    acc_uuid,
                    "task.handoff",
                    str(t_uuid),
                    {"task_id": str(t_uuid), "user_request": resolved_task_msg, "conversation_id": conversation_id},
                )
                yield _sse({"type": "delta", "text": handoff_reply})
                yield _sse({"type": "done"})
                return

            subscriptions: List[tuple[Any, Any]] = []
            try:
                resolved_task_msg = _resolve_chat_followup_query(payload.message, payload.history)
                if resolved_task_msg != payload.message.strip():
                    resolved_task_msg = f"{payload.message.strip()} ({resolved_task_msg})"
                task = await oc.submit(
                    TaskCreate(user_request=resolved_task_msg, task_type=inferred_task_type, metadata=meta)
                )
                t_uuid = uuid.UUID(str(task.id))
                started_mono = time.monotonic()
                raw_init_status = getattr(task, "status", "queued")
                _emit_ws_raw(
                    acc_uuid,
                    "conversation.turn",
                    str(t_uuid),
                    {
                        "phase": "started",
                        "conversation_id": conversation_id,
                        "user_message": payload.message.strip(),
                        "task_id": str(t_uuid),
                        "model": f"full_autonomy ({meta['operating_mode']})",
                        "provider": "sunday-orchestrator",
                    },
                )
                yield _sse({
                    "type": "task_started",
                    "task_id": str(t_uuid),
                    "task_type": inferred_task_type.value,
                    "status": str(getattr(raw_init_status, "value", raw_init_status)),
                    "request": payload.message.strip()[:240],
                    "operating_mode": meta["operating_mode"],
                    "autonomy_mode": "full_autonomy",
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                })

                loop = asyncio.get_running_loop()
                event_queue: asyncio.Queue[Dict[str, Any]] = asyncio.Queue()
                stream_closed = False

                def _enqueue_event(ev: Any) -> None:
                    if stream_closed:
                        return
                    ev_tid = getattr(ev, "task_id", None)
                    if ev_tid is None or str(ev_tid) != str(t_uuid):
                        return
                    ev_type_raw = getattr(ev, "type", "")
                    ev_type = str(getattr(ev_type_raw, "value", ev_type_raw))
                    if ev_type in {"task.created", "task.queued"}:
                        return
                    item = _format_live_task_progress_event(ev, elapsed_seconds=time.monotonic() - started_mono)
                    event_queue.put_nowait(item)

                def _on_pub_event(ev: Any) -> None:
                    if stream_closed:
                        return
                    try:
                        loop.call_soon_threadsafe(_enqueue_event, ev)
                    except RuntimeError:
                        pass

                seen_pub_ids: Set[int] = set()
                for pub_cand in (
                    getattr(oc, "publisher", None),
                    getattr(getattr(oc, "task_manager", None), "publisher", None),
                ):
                    if (
                        pub_cand is not None
                        and id(pub_cand) not in seen_pub_ids
                        and hasattr(pub_cand, "subscribe")
                        and hasattr(pub_cand, "unsubscribe")
                    ):
                        seen_pub_ids.add(id(pub_cand))
                        pub_cand.subscribe(_on_pub_event)
                        subscriptions.append((pub_cand, _on_pub_event))

                try:
                    await oc.execute(t_uuid)
                    worker_obj = getattr(oc, "worker", None)
                    worker_running = getattr(worker_obj, "_running", None) if worker_obj is not None else None
                    worker_task = worker_running.get(t_uuid) if isinstance(worker_running, dict) else None
                    last_emit_mono = started_mono

                    if worker_task is not None:
                        while not worker_task.done():
                            if await request.is_disconnected():
                                if hasattr(oc, "cancel"):
                                    try:
                                        await oc.cancel(t_uuid)
                                    except Exception:
                                        pass
                                break
                            if time.monotonic() - started_mono > 1800.0:
                                if hasattr(oc, "cancel"):
                                    try:
                                        await oc.cancel(t_uuid)
                                    except Exception:
                                        pass
                                raise asyncio.TimeoutError("Task execution exceeded 1800s budget")
                            try:
                                item = await asyncio.wait_for(event_queue.get(), timeout=0.35)
                                yield _sse(item)
                                last_emit_mono = time.monotonic()
                            except asyncio.TimeoutError:
                                now_mono = time.monotonic()
                                if now_mono - last_emit_mono >= 4.0:
                                    last_emit_mono = now_mono
                                    yield _sse({
                                        "type": "task_heartbeat",
                                        "task_id": str(t_uuid),
                                        "elapsed_seconds": round(now_mono - started_mono, 1),
                                        "timestamp": datetime.now(timezone.utc).isoformat(),
                                    })
                    else:
                        for _ in range(300):
                            while not event_queue.empty():
                                yield _sse(event_queue.get_nowait())
                                last_emit_mono = time.monotonic()
                            cur = await oc.get(t_uuid)
                            cur_raw = getattr(cur, "status", "") if cur is not None else ""
                            cur_status = str(getattr(cur_raw, "value", cur_raw)).lower()
                            if cur and cur_status in {
                                TaskStatus.COMPLETED.value,
                                TaskStatus.FAILED.value,
                                TaskStatus.CANCELLED.value,
                                TaskStatus.WAITING_APPROVAL.value,
                                TaskStatus.INTERRUPTED.value,
                            }:
                                break
                            await asyncio.sleep(0.05)

                    # Yield one event-loop turn so any scheduled call_soon_threadsafe progress callbacks flush cleanly
                    await asyncio.sleep(0)
                    while not event_queue.empty():
                        yield _sse(event_queue.get_nowait())
                finally:
                    stream_closed = True
                    for pub_cand, handler in subscriptions:
                        try:
                            pub_cand.unsubscribe(handler)
                        except Exception:
                            pass

                final_task = await oc.get(t_uuid) or task
                final_raw_status = getattr(final_task, "status", "unknown")
                final_status_val = str(getattr(final_raw_status, "value", final_raw_status))
                final_meta = getattr(final_task, "metadata", None) or {}
                yield _sse({
                    "type": "task_completed",
                    "task_id": str(t_uuid),
                    "status": final_status_val,
                    "elapsed_seconds": round(time.monotonic() - started_mono, 1),
                    "steps_count": len(final_meta.get("plan_steps") or []),
                    "error": getattr(final_task, "error", None),
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                })

                team_info = (final_meta.get("verification_evidence") or {}).get("team_collaboration")
                reply_text = _format_chat_task_execution_reply(final_task, team_info=team_info)
                _emit_ws_raw(
                    acc_uuid,
                    "conversation.turn",
                    str(t_uuid),
                    {
                        "phase": "completed",
                        "conversation_id": conversation_id,
                        "user_message": payload.message.strip(),
                        "assistant_message": reply_text,
                        "task_id": str(t_uuid),
                        "status": final_status_val,
                        "model": f"full_autonomy ({meta['operating_mode']})",
                        "provider": "sunday-orchestrator",
                    },
                )
                yield _sse({"type": "delta", "text": reply_text})
                yield _sse({"type": "done"})
                mem_bridge = get_memory_bridge()
                if mem_bridge is not None and payload.message.strip():
                    asyncio.create_task(
                        mem_bridge.process_conversation_turn_async(
                            account_id=acc_uuid,
                            owner_id=acc_uuid,
                            conversation_id=conversation_id,
                            user_message=payload.message,
                            assistant_message=reply_text,
                        )
                    )
            except Exception as exc:
                logger.warning("Autonomous chat task execution failed: %s", exc)
                yield _sse({"type": "delta", "text": f"Task execution failed: {exc}"})
                yield _sse({"type": "done"})

        return StreamingResponse(
            autonomous_task_events(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    image_attachments = [
        att for att in payload.attachments
        if (att.kind == "image" or att.mime_type.startswith("image/")) and att.data_base64
    ][:6]
    images_b64 = [att.data_base64 for att in image_attachments if att.data_base64]

    gateway = get_model_gateway()
    (
        target_provider,
        target_model,
        is_local_model,
        route_reason,
        extracted_image_text,
        pass_images_to_model,
        err_response,
    ) = await _resolve_conversation_route(
        gateway=gateway,
        payload=payload,
        images_b64=images_b64,
    )
    if err_response is not None or not target_provider:
        return err_response or JSONResponse(status_code=400, content={"error": "unsupported_conversation_model"})

    blocked = _strict_local_profile_rejection(payload.message, target_provider)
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

    local_team_analysis: Optional[str] = None
    collaboration_meta: Optional[Dict[str, Any]] = None
    op_mode = str(getattr(settings, "operating_mode", "local") or "local").lower()
    eff_lock = _get_effective_offline_lock()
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
            # Capability-matched Stage B specialist (respecting target_provider already routed by ModelRouter)
            if not is_local_model and target_provider in {"grok", "deepseek", "gemini", "openai", "anthropic"}:
                team_frontier_provider = target_provider
            else:
                pref_prov_team = getattr(getattr(gateway, "preferences", None), "preferred_provider", None)
                team_order: List[str] = []
                if pref_prov_team and str(pref_prov_team).lower() in {"grok", "deepseek", "gemini", "openai", "anthropic"}:
                    team_order.append(str(pref_prov_team).lower())
                for cand_prov in ("grok", "deepseek", "gemini", "openai", "anthropic"):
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
                    for alt_prov in ("gemini", "grok", "deepseek", "openai", "anthropic"):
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

    account_uuid = _account_id(auth)
    mem_bridge = get_memory_bridge()
    personal_context: Optional[Dict[str, Any]] = None
    if mem_bridge is not None:
        try:
            personal_context = await mem_bridge.prepare_conversation_context(
                account_id=account_uuid,
                owner_id=account_uuid,
                message=payload.message,
                history=[{"role": h.role, "content": h.content} for h in payload.history],
                is_online_model=not is_local_model,
                voice_mode=payload.voice_mode,
                conversation_id=payload.conversation_id,
            )
        except Exception as exc:
            logger.warning("Personal context preparation degraded: %s", exc)

    introspection_answer: Optional[str] = None
    system_awareness_summary: Optional[str] = None
    try:
        from sunday.cognition.capability_registry import get_capability_registry
        from sunday.cognition.introspection import IntrospectionEngine

        cap_reg = get_capability_registry()
        sm = await build_live_self_model(auth=auth, force_refresh=False)
        system_awareness_summary = sm.compact_awareness_block()
        if IntrospectionEngine.is_introspection_query(payload.message):
            hist = await cap_reg.load_persisted_history(limit=15)
            introspection_answer = IntrospectionEngine(cap_reg).answer(
                payload.message,
                self_model=sm,
                history=hist,
                account_id=str(_account_id(auth)),
            ).get("answer")
    except Exception as exc:
        logger.debug("Introspection grounding skipped: %s", exc)

    effective_chat_history = list(payload.history or [])
    if not effective_chat_history and personal_context and personal_context.get("persisted_history"):
        effective_chat_history = [
            ConversationMessage(role=str(t["role"]), content=str(t["content"]))
            for t in personal_context["persisted_history"]
        ]

    extracted_url_documents = await _extract_chat_url_documents(
        payload.message,
        operating_mode=op_mode,
        offline_lock=eff_lock,
        history=effective_chat_history,
    )

    companion_screen_map: Optional[str] = None
    companion_highlighted_text: Optional[str] = None
    companion_window_title: str = ""
    companion_screenshot_b64: Optional[str] = None
    active_screen_ctx: Optional[Dict[str, Any]] = None
    harvest_ms = 0.0
    is_scroll_cont = bool(payload.scroll_continuation)
    client_host = getattr(getattr(request, "client", None), "host", "") or ""
    is_loopback_client = client_host in {"127.0.0.1", "::1", "localhost", ""}
    if is_loopback_client and (payload.include_highlight or payload.include_screen_context):
        t_harvest_start = time.perf_counter()
        try:
            from sunday.desktop.context_harvester import (
                get_recent_cached_highlight,
                harvest_highlighted_text,
            )
            from sunday.desktop.fast_actor import (
                _foreground_window_meta,
                capture_fast_screen_context,
                get_prewarmed_screen_context,
            )

            recent_hl = get_recent_cached_highlight(max_age_s=30.0)
            needs_screen_ctx = (
                bool(payload.scroll_continuation or payload.force_fresh_screen)
                or _message_needs_screen_context(
                    payload.message,
                    has_cached_highlight=bool(recent_hl),
                )
            )
            if payload.include_screen_context and needs_screen_ctx:
                from sunday.desktop.context_harvester import (
                    build_structured_screen_map,
                    compute_calm_rect_from_b64,
                    detect_visual_highlights_and_zones,
                    extract_positioned_ocr_screen_items,
                    harvest_active_page_context,
                )

                force_fresh = bool(payload.force_fresh_screen or payload.scroll_continuation)
                prewarmed = (
                    None
                    if force_fresh
                    else await asyncio.to_thread(
                        get_prewarmed_screen_context,
                        max_age_s=12.0,
                        wait_s=0.25,
                    )
                )
                live_meta = (
                    await asyncio.to_thread(_foreground_window_meta, include_windows=False)
                    if (prewarmed and prewarmed.get("screenshot_b64"))
                    else None
                )
                live_hwnd = int((live_meta or {}).get("hwnd") or 0)
                if (
                    prewarmed
                    and prewarmed.get("screenshot_b64")
                    and (not live_hwnd or not prewarmed.get("hwnd") or int(prewarmed.get("hwnd") or 0) == live_hwnd)
                ):
                    s_ctx = dict(prewarmed)
                else:
                    s_ctx = await asyncio.to_thread(
                        capture_fast_screen_context,
                        include_screenshot_b64=True,
                        include_controls=not is_scroll_cont,
                    )
                active_screen_ctx = s_ctx
                if s_ctx.get("screenshot_b64"):
                    need_ocr = not s_ctx.get("ocr_items")
                    need_calm = not s_ctx.get("calm_rect")
                    if need_ocr and need_calm:
                        sw = int(s_ctx.get("screen_width") or 1920)
                        sh = int(s_ctx.get("screen_height") or 1080)
                        ocr_res, calm_res = await asyncio.gather(
                            asyncio.to_thread(extract_positioned_ocr_screen_items, s_ctx),
                            asyncio.to_thread(
                                compute_calm_rect_from_b64,
                                s_ctx["screenshot_b64"],
                                crop_origin=s_ctx.get("crop_origin") or (0, 0),
                                window_rect=s_ctx.get("window_rect"),
                                screen_size=(sw, sh),
                            ),
                            return_exceptions=True,
                        )
                        if not isinstance(ocr_res, Exception) and ocr_res:
                            s_ctx["ocr_items"] = ocr_res
                        if not isinstance(calm_res, Exception) and calm_res:
                            s_ctx["calm_rect"] = calm_res
                    elif need_ocr:
                        try:
                            pos_ocr = await asyncio.to_thread(extract_positioned_ocr_screen_items, s_ctx)
                            if pos_ocr:
                                s_ctx["ocr_items"] = pos_ocr
                        except Exception:
                            pass
                    elif need_calm:
                        try:
                            sw = int(s_ctx.get("screen_width") or 1920)
                            sh = int(s_ctx.get("screen_height") or 1080)
                            calm = await asyncio.to_thread(
                                compute_calm_rect_from_b64,
                                s_ctx["screenshot_b64"],
                                crop_origin=s_ctx.get("crop_origin") or (0, 0),
                                window_rect=s_ctx.get("window_rect"),
                                screen_size=(sw, sh),
                            )
                            if calm:
                                s_ctx["calm_rect"] = calm
                        except Exception:
                            pass

                # Merge unobstructed top-center OCR from pre-Notch snapshot if same foreground window
                if (
                    prewarmed
                    and prewarmed.get("screenshot_b64")
                    and (not s_ctx.get("hwnd") or prewarmed.get("hwnd") == s_ctx.get("hwnd"))
                ):
                    try:
                        pre_ocr = prewarmed.get("ocr_items") or await asyncio.to_thread(
                            extract_positioned_ocr_screen_items, prewarmed
                        )
                        sw_px = int(s_ctx.get("screen_width") or 1920)
                        cur_items = list(s_ctx.get("ocr_items") or [])
                        seen_txt = {str(it.get("text") or "").strip().lower() for it in cur_items}
                        merged_top: List[Dict[str, Any]] = []
                        for p_it in pre_ocr or []:
                            ctr = p_it.get("center") or [0, 0]
                            txt_k = str(p_it.get("text") or "").strip().lower()
                            if (
                                txt_k
                                and txt_k not in seen_txt
                                and abs(int(ctr[0]) - sw_px // 2) <= 250
                                and int(ctr[1]) <= 520
                            ):
                                merged_top.append(p_it)
                                seen_txt.add(txt_k)
                        if merged_top:
                            all_items = merged_top + cur_items
                            all_items.sort(key=lambda it: (int((it.get("rect") or [0, 0, 0, 0])[1]) // 18, int((it.get("rect") or [0, 0, 0, 0])[0])))
                            s_ctx["ocr_items"] = all_items[:65]
                    except Exception:
                        pass

                try:
                    await asyncio.to_thread(detect_visual_highlights_and_zones, s_ctx, s_ctx.get("ocr_items") or [])
                except Exception:
                    pass
                if (
                    not s_ctx.get("highlighted_text")
                    and prewarmed
                    and prewarmed.get("screenshot_b64")
                    and (not s_ctx.get("hwnd") or prewarmed.get("hwnd") == s_ctx.get("hwnd"))
                ):
                    try:
                        pre_ctx = dict(prewarmed)
                        if not pre_ctx.get("ocr_items"):
                            pre_ctx["ocr_items"] = await asyncio.to_thread(extract_positioned_ocr_screen_items, pre_ctx)
                        await asyncio.to_thread(detect_visual_highlights_and_zones, pre_ctx, pre_ctx.get("ocr_items") or [])
                        if pre_ctx.get("highlighted_text"):
                            s_ctx["highlighted_text"] = pre_ctx["highlighted_text"]
                            s_ctx["highlight_source"] = pre_ctx.get("highlight_source") or "visual_selection"
                            if pre_ctx.get("highlighted_items") and not s_ctx.get("highlighted_items"):
                                s_ctx["highlighted_items"] = pre_ctx["highlighted_items"]
                                s_ctx["highlighted_rects"] = pre_ctx.get("highlighted_rects") or []
                    except Exception:
                        pass

                companion_screenshot_b64 = (
                    s_ctx.get("screenshot_b64")
                    or (None if force_fresh else (prewarmed or {}).get("screenshot_b64"))
                )
                if not is_scroll_cont:
                    page_ctx = await asyncio.to_thread(
                        harvest_active_page_context,
                        int(s_ctx.get("hwnd") or 0),
                        window_meta=s_ctx,
                    )
                    if page_ctx.get("url") and not s_ctx.get("url"):
                        s_ctx["url"] = page_ctx["url"]

                ocr_snippet = " ".join(
                    str(it.get("text") or "").strip() for it in (s_ctx.get("ocr_items") or []) if it.get("text")
                ).strip()[:4500]
                if not ocr_snippet and s_ctx.get("screenshot_b64") and "_extract_text_from_images_ocr" in globals():
                    try:
                        raw_ocr = await _extract_text_from_images_ocr([s_ctx["screenshot_b64"]])
                        ocr_snippet = " ".join((raw_ocr or "").split())[:4500]
                    except Exception:
                        ocr_snippet = ""
                if ocr_snippet and not s_ctx.get("ocr_text"):
                    s_ctx["ocr_text"] = ocr_snippet

                has_real_screen = bool(
                    s_ctx.get("screenshot_b64")
                    or s_ctx.get("ocr_items")
                    or s_ctx.get("ocr_text")
                    or s_ctx.get("highlighted_text")
                    or int(s_ctx.get("hwnd") or 0) != 0
                )
                if has_real_screen:
                    companion_screen_map = (
                        build_structured_screen_map(s_ctx)
                        if (s_ctx.get("ocr_items") or s_ctx.get("ocr_text") or s_ctx.get("calm_rect") or not s_ctx.get("screen_map"))
                        else s_ctx.get("screen_map")
                    )
                elif re.search(
                    r"\b(?:my\s+screen|on\s+screen|this\s+screen|explain\s+this)\b",
                    payload.message or "",
                    re.IGNORECASE,
                ):
                    companion_screen_map = (
                        "[ACTIVE SCREEN MAP]\n"
                        "screen_capture_unavailable: No active desktop window could be captured right now. "
                        "Ask the user to click the window they want explained rather than guessing or inventing unrelated topics."
                    )
                else:
                    companion_screen_map = None
                companion_highlighted_text = s_ctx.get("highlighted_text") or ""
                if payload.include_highlight and not is_scroll_cont and not companion_highlighted_text:
                    hl = await asyncio.to_thread(harvest_highlighted_text, allow_clipboard_fallback=False)
                    companion_highlighted_text = hl.get("text") or get_recent_cached_highlight()
                companion_window_title = str(s_ctx.get("window_title") or "")
            elif payload.include_highlight and needs_screen_ctx and not is_scroll_cont:
                hl = await asyncio.to_thread(harvest_highlighted_text, allow_clipboard_fallback=False)
                companion_highlighted_text = hl.get("text") or recent_hl
        except Exception as ctx_exc:
            logger.debug("Companion screen/highlight harvest skipped: %s", ctx_exc)
        harvest_ms = round((time.perf_counter() - t_harvest_start) * 1000.0, 1)

    learned_howtos_section = ""
    try:
        from sunday.memory.standing_context import get_learned_howtos, get_standing_context_ledger

        raw_howto = get_learned_howtos().format_prompt_section(payload.message)
        if raw_howto and get_standing_context_ledger().needs_carrying(conversation_id, "howtos", raw_howto):
            learned_howtos_section = raw_howto
    except Exception:
        learned_howtos_section = ""

    prompt = _conversation_prompt(
        payload.history,
        payload.message,
        payload.attachments,
        extracted_image_text,
        personal_context=personal_context,
        introspection_answer=introspection_answer,
        autonomy_mode=autonomy_mode,
        local_team_analysis=local_team_analysis,
        extracted_url_documents=extracted_url_documents,
        voice_mode=payload.voice_mode,
        enable_drawing=payload.enable_drawing,
        scroll_continuation=payload.scroll_continuation,
        auto_scroll_approved=payload.auto_scroll_approved,
        screen_map=companion_screen_map,
        highlighted_text=companion_highlighted_text,
        canvas_state=payload.canvas_state,
        learned_howtos_section=learned_howtos_section,
        conversation_id=conversation_id,
        system_awareness_summary=system_awareness_summary,
    )

    def _stream_kwargs_for(prov: str, mod: str) -> Dict[str, Any]:
        kw: Dict[str, Any] = {}
        p_low = (prov or "").lower()
        m_low = (mod or "").lower()
        if images_b64 and pass_images_to_model:
            kw["images"] = images_b64
        elif companion_screenshot_b64:
            try:
                from sunday.intelligence.model_catalog import ModelCapability
                from sunday.intelligence.providers import GeminiProvider, GrokProvider, NvidiaProvider, OllamaProvider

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
            except Exception:
                pass
        if p_low == "ollama":
            kw["keep_alive"] = "30m" if m_low.startswith("qwen") else "0"
            if m_low.startswith("qwen"):
                kw["think"] = False
        elif p_low in {"sensenova", "bonsai_local"}:
            kw["enable_thinking"] = False
        elif p_low == "nvidia" and m_low.startswith("nvidia/nemotron-"):
            kw["chat_template_kwargs"] = {"enable_thinking": False}
        return kw

    async def events() -> AsyncIterator[bytes]:
        assistant_chunks: list[str] = []
        active_provider = target_provider
        active_model = target_model
        active_is_local = is_local_model
        active_reason = route_reason
        can_auto_fallback = (
            payload.model.lower() == "auto"
            and not payload.provider
            and hasattr(gateway, "router")
            and hasattr(gateway, "_get_active_modes")
            and hasattr(gateway, "registry")
        )
        tried_models: set[tuple[str, str]] = set()
        try:
            _emit_ws_raw(
                account_uuid,
                "conversation.turn",
                None,
                {
                    "phase": "started",
                    "conversation_id": conversation_id,
                    "user_message": payload.message.strip(),
                    "model": active_model,
                    "provider": active_provider,
                },
            )
            for attempt in range(4):
                tried_models.add((active_provider, active_model))
                yield _sse({
                    "type": "route",
                    "provider": active_provider,
                    "model": active_model,
                    "is_local": active_is_local,
                    "reason": active_reason,
                    "conversation_id": conversation_id,
                    "has_images": bool(images_b64),
                    **({"collaboration": collaboration_meta} if collaboration_meta and attempt == 0 else {}),
                    **({"extracted_image_text": extracted_image_text} if extracted_image_text else {}),
                })
                call_kwargs = _stream_kwargs_for(active_provider, active_model)
                tag_buffer = ""
                from sunday.voice.draw_dsl import StreamingDirectiveFilter, snap_draw_op_to_screen_context

                directive_filter = StreamingDirectiveFilter() if (payload.enable_drawing or payload.voice_mode) else None
                sentence_buf = ""
                sentence_line = 0
                t_stream_start = time.perf_counter()
                first_token_ms: Optional[float] = None
                first_subtitle_ms: Optional[float] = None

                def _clean_subtitle_text(raw: str) -> str:
                    s = re.sub(r"[`*_#>]+", "", raw or "")
                    s = re.sub(r"\s+", " ", s).strip()
                    return s

                def _pop_completed_subtitles(force_all: bool = False) -> list[str]:
                    nonlocal sentence_buf
                    emitted: list[str] = []
                    while sentence_buf:
                        m_sent = re.match(r"^\s*(.+?[.!?](?:[\"'’”\)\]]*)?)(?:\s+|\n+|$)", sentence_buf, re.DOTALL)
                        if m_sent and len(m_sent.group(1).strip()) >= 8:
                            cand = _clean_subtitle_text(m_sent.group(1))
                            sentence_buf = sentence_buf[m_sent.end():]
                            if cand:
                                emitted.append(cand)
                            continue
                        nl_idx = sentence_buf.find("\n")
                        if nl_idx != -1 and nl_idx >= 20:
                            cand = _clean_subtitle_text(sentence_buf[:nl_idx])
                            sentence_buf = sentence_buf[nl_idx + 1:]
                            if cand:
                                emitted.append(cand)
                            continue
                        if not force_all and sentence_line == 0 and not emitted:
                            m_clause = re.match(r"^\s*(.{38,160}?[,;:—–])(?:\s+|$)", sentence_buf, re.DOTALL)
                            if m_clause:
                                cand = _clean_subtitle_text(m_clause.group(1))
                                sentence_buf = sentence_buf[m_clause.end():]
                                if cand:
                                    emitted.append(cand)
                                continue
                        break
                    if force_all and sentence_buf.strip():
                        cand = _clean_subtitle_text(sentence_buf)
                        sentence_buf = ""
                        if cand:
                            emitted.append(cand)
                    return emitted

                async def _emit_filtered_text(raw_piece: str, *, flush: bool = False):
                    nonlocal sentence_buf, sentence_line, first_token_ms, first_subtitle_ms
                    if not raw_piece and not flush:
                        return
                    if directive_filter is None:
                        if raw_piece:
                            if first_token_ms is None:
                                first_token_ms = round((time.perf_counter() - t_stream_start) * 1000.0, 1)
                            assistant_chunks.append(raw_piece)
                            yield _sse({"type": "delta", "text": raw_piece})
                        return
                    parsed_dir = directive_filter.feed(raw_piece) if not flush else directive_filter.flush()
                    if parsed_dir.clean_spoken_text:
                        if first_token_ms is None:
                            first_token_ms = round((time.perf_counter() - t_stream_start) * 1000.0, 1)
                        assistant_chunks.append(parsed_dir.clean_spoken_text)
                        yield _sse({"type": "delta", "text": parsed_dir.clean_spoken_text})
                        sentence_buf += parsed_dir.clean_spoken_text
                        for sub_txt in _pop_completed_subtitles(force_all=False):
                            if first_subtitle_ms is None:
                                first_subtitle_ms = round((time.perf_counter() - t_stream_start) * 1000.0, 1)
                            yield _sse({"type": "subtitle", "text": sub_txt, "line": sentence_line})
                            sentence_line += 1
                    if parsed_dir.draw_ops:
                        try:
                            summary = [
                                f"{op.get('op')}(id={op.get('id')},code={len(op.get('code') or '')},parts={len(op.get('parts') or [])})"
                                for op in parsed_dir.draw_ops
                            ]
                            logger.info("[draw_dsl] emitted %d op(s): %s", len(parsed_dir.draw_ops), ", ".join(summary))
                            for op in parsed_dir.draw_ops:
                                if op.get("op") == "figure3d" and isinstance(op.get("code"), str) and op["code"].strip():
                                    preview = op["code"][:600].replace("\r", "").replace("\n", " | ")
                                    logger.info("[draw_dsl] figure3d code preview (%s): %s", op.get("id"), preview)
                        except Exception:
                            pass
                    for d_op in parsed_dir.draw_ops:
                        if isinstance(d_op.get("line"), int) and not isinstance(d_op.get("line"), bool):
                            if d_op["line"] > sentence_line + 2:
                                d_op["line"] = sentence_line + 1
                        d_op = snap_draw_op_to_screen_context(d_op, active_screen_ctx)
                        yield _sse({"type": "draw_op", "op": d_op})
                        _emit_ws_raw(account_uuid, "canvas.draw_op", None, {"op": d_op, "conversation_id": conversation_id})
                    if flush:
                        for sub_txt in _pop_completed_subtitles(force_all=True):
                            if first_subtitle_ms is None:
                                first_subtitle_ms = round((time.perf_counter() - t_stream_start) * 1000.0, 1)
                            yield _sse({"type": "subtitle", "text": sub_txt, "line": sentence_line})
                            sentence_line += 1
                        if is_scroll_cont:
                            logger.info(
                                "[walkthrough.latency] model=%s/%s harvest_ms=%.1f ttft_ms=%.1f first_subtitle_ms=%.1f",
                                active_provider,
                                active_model,
                                harvest_ms,
                                first_token_ms or -1.0,
                                first_subtitle_ms or -1.0,
                            )
                    for s_item in parsed_dir.seen_items:
                        try:
                            from sunday.memory.user_model import get_dialectic_user_model

                            get_dialectic_user_model().record_signal(
                                str(account_uuid), category="workflow_patterns", key=s_item[:80], value=s_item, note=s_item
                            )
                        except Exception:
                            pass
                    for n_item in parsed_dir.noted_items:
                        try:
                            from sunday.memory.user_model import get_dialectic_user_model

                            get_dialectic_user_model().record_signal(
                                str(account_uuid), category="preferences", key=n_item[:80], value=n_item, note=n_item
                            )
                        except Exception:
                            pass

                try:
                    stream_hints = {
                        **(call_kwargs.pop("hints", None) or {}),
                        "stream": True,
                        "classification_text": _routing_classification_text(payload.message, payload.attachments),
                    }
                    async for chunk in gateway.stream(
                        prompt=prompt, provider=active_provider, model=active_model,
                        temperature=0.35,
                        max_tokens=(6144 if payload.enable_drawing else 2048) if not active_is_local else (2048 if payload.enable_drawing else 1536),
                        hints=stream_hints,
                        **call_kwargs,
                    ):
                        if await request.is_disconnected():
                            break
                        if chunk.text:
                            tag_buffer += chunk.text
                            while True:
                                lower_buf = tag_buffer.lower()
                                tag_start = lower_buf.find("<memory_edit")
                                if tag_start == -1:
                                    # Hold back trailing partial '<memory_edit' prefix
                                    partial_idx = lower_buf.rfind("<")
                                    if partial_idx != -1 and "<memory_edit".startswith(lower_buf[partial_idx:]):
                                        safe_prefix = tag_buffer[:partial_idx]
                                        tag_buffer = tag_buffer[partial_idx:]
                                    else:
                                        safe_prefix = tag_buffer
                                        tag_buffer = ""
                                    if safe_prefix:
                                        async for sse_b in _emit_filtered_text(safe_prefix):
                                            yield sse_b
                                    break

                                if tag_start > 0:
                                    safe_prefix = tag_buffer[:tag_start]
                                    async for sse_b in _emit_filtered_text(safe_prefix):
                                        yield sse_b
                                    tag_buffer = tag_buffer[tag_start:]

                                gt_idx = tag_buffer.find(">")
                                if gt_idx == -1:
                                    if len(tag_buffer) > 1024:
                                        async for sse_b in _emit_filtered_text(tag_buffer):
                                            yield sse_b
                                        tag_buffer = ""
                                    break

                                end_close = tag_buffer.lower().find("</memory_edit>", gt_idx)
                                tag_end = (end_close + len("</memory_edit>")) if end_close != -1 else (gt_idx + 1)
                                complete_tag = tag_buffer[:tag_end]
                                tag_buffer = tag_buffer[tag_end:]
                                if mem_bridge is not None and hasattr(mem_bridge, "apply_inline_memory_edits"):
                                    cleaned_tag, applied_edits = await mem_bridge.apply_inline_memory_edits(
                                        account_id=account_uuid,
                                        owner_id=account_uuid,
                                        text=complete_tag,
                                    )
                                    if cleaned_tag:
                                        async for sse_b in _emit_filtered_text(cleaned_tag):
                                            yield sse_b
                                    if applied_edits:
                                        yield _sse({"type": "memory_edit", "edits": applied_edits})
                        if chunk.done:
                            if tag_buffer:
                                if mem_bridge is not None and hasattr(mem_bridge, "apply_inline_memory_edits"):
                                    cleaned_tail, applied_edits = await mem_bridge.apply_inline_memory_edits(
                                        account_id=account_uuid,
                                        owner_id=account_uuid,
                                        text=tag_buffer,
                                    )
                                    if cleaned_tail:
                                        async for sse_b in _emit_filtered_text(cleaned_tail):
                                            yield sse_b
                                    if applied_edits:
                                        yield _sse({"type": "memory_edit", "edits": applied_edits})
                                else:
                                    async for sse_b in _emit_filtered_text(tag_buffer):
                                        yield sse_b
                                tag_buffer = ""
                            async for sse_b in _emit_filtered_text("", flush=True):
                                yield sse_b
                            break
                    if tag_buffer:
                        async for sse_b in _emit_filtered_text(tag_buffer):
                            yield sse_b
                        tag_buffer = ""
                    async for sse_b in _emit_filtered_text("", flush=True):
                        yield sse_b
                    break
                except Exception as stream_exc:
                    from sunday.intelligence.modes import OperatingMode, is_local_provider
                    from sunday.intelligence.providers.base import (
                        AuthenticationError as ProvAuthError,
                        CapabilityNotSupportedError,
                        ProviderError,
                        ProviderUnavailableError,
                        RateLimitError,
                    )
                    from sunday.intelligence.router import OfflineLockBlockedError, PrivacyPolicyViolationError
                    from sunday.intelligence.task_classifier import TaskClassifier

                    if not os.environ.get("PYTEST_CURRENT_TEST"):
                        if isinstance(stream_exc, RateLimitError):
                            _UNREACHABLE_STREAM_TARGETS[(active_provider, active_model)] = time.monotonic() + 90.0
                        elif isinstance(stream_exc, ProviderUnavailableError):
                            _UNREACHABLE_STREAM_TARGETS[(active_provider, active_model)] = time.monotonic() + 25.0
                        elif isinstance(stream_exc, ProviderError) and not assistant_chunks:
                            _UNREACHABLE_STREAM_TARGETS[(active_provider, active_model)] = time.monotonic() + 45.0

                    if isinstance(
                        stream_exc,
                        (
                            OfflineLockBlockedError,
                            PrivacyPolicyViolationError,
                            CapabilityNotSupportedError,
                        ),
                    ):
                        raise
                    if isinstance(stream_exc, ProvAuthError) and not can_auto_fallback:
                        raise
                    if hasattr(gateway, "_mark_model_unhealthy_on_load_error"):
                        gateway._mark_model_unhealthy_on_load_error(active_provider, active_model, stream_exc)
                    if attempt >= 3 or assistant_chunks or not can_auto_fallback:
                        raise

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
                            or _UNREACHABLE_STREAM_TARGETS.get((m.provider, m.name), 0.0) <= time.monotonic()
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
                        raise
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
                    alt_entry = ranked_alts[0][0]
                    logger.warning(
                        "Primary conversation stream %s/%s failed before output (%s); falling back to %s/%s",
                        active_provider,
                        active_model,
                        type(stream_exc).__name__,
                        alt_entry.provider,
                        alt_entry.name,
                    )
                    prev_model = active_model
                    active_provider = alt_entry.provider
                    active_model = alt_entry.name
                    active_is_local = bool(alt_entry.is_local or is_local_provider(alt_entry.provider))
                    active_reason = f"Fallback after {prev_model} error"
            yield _sse({"type": "done"})

            assistant_full = "".join(assistant_chunks).strip()
            try:
                from sunday.memory.standing_context import get_companion_context_bridge

                get_companion_context_bridge().record_turn(
                    str(account_uuid),
                    payload.message,
                    assistant_full,
                    window_title=companion_window_title,
                )
            except Exception:
                pass
            _emit_ws_raw(
                account_uuid,
                "conversation.turn",
                None,
                {
                    "phase": "completed",
                    "conversation_id": conversation_id,
                    "user_message": payload.message.strip(),
                    "assistant_message": assistant_full,
                    "model": active_model,
                    "provider": active_provider,
                    "status": "completed",
                },
            )

            if mem_bridge is not None and payload.message.strip():
                assessment = (personal_context or {}).get("emotional_assessment")
                asyncio.create_task(
                    mem_bridge.process_conversation_turn_async(
                        account_id=account_uuid,
                        owner_id=account_uuid,
                        conversation_id=conversation_id,
                        user_message=payload.message,
                        assistant_message=assistant_full,
                        emotional_assessment=assessment,
                    )
                )
        except Exception as exc:
            from sunday.core.audit import redact_secrets
            logger.warning("Conversation stream failed: %s", redact_secrets(str(exc)))
            detail = "Local conversation generation failed." if active_is_local else "Online conversation generation failed."
            yield _sse({"type": "error", "detail": detail})

    return StreamingResponse(events(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# ---------------------------------------------------------------------------
# Authentication provisioning endpoints
# ---------------------------------------------------------------------------

@app.post("/auth/generate-pairing-code")
async def generate_pairing_code(request: Request) -> Dict[str, Any]:
    """Generate a one-time pairing code for first-time desktop provisioning.

    Security:
    - Restricted to loopback connections only (127.0.0.1 / ::1) with Host/Origin validation.
    - Once a desktop token or password exists, requires desktop/admin auth or valid X-Sunday-Provisioning-Secret.
    - Never returns plaintext pairing_code over HTTP unless caller presents valid X-Sunday-Provisioning-Secret or desktop/admin auth.
    """
    import hmac as _hmac

    validate_provisioning_request(request)
    ipc_secret = os.environ.get("SUNDAY_DESKTOP_IPC_SECRET", "").strip()
    prov_hdr = request.headers.get("x-sunday-provisioning-secret", "").strip()
    has_ipc_proof = bool(ipc_secret and prov_hdr and _hmac.compare_digest(ipc_secret, prov_hdr))

    authed_caller = False
    auth_hdr = request.headers.get("authorization", "").strip()
    if auth_hdr.startswith("Bearer ") or request.headers.get("x-api-key"):
        tok = auth_hdr[7:] if auth_hdr.startswith("Bearer ") else request.headers.get("x-api-key", "")
        rec = await token_store.validate_token_async(tok, client_ip=(request.client.host if request.client else None))
        if rec is None or str(getattr(rec, "scope", "") or "").lower() not in {"desktop", "admin"}:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Desktop or admin scope required")
        authed_caller = True

    already_provisioned = password_auth_manager.is_password_configured() or await token_store.has_active_token_async("desktop")
    if already_provisioned and not (authed_caller or has_ipc_proof):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Pairing code generation requires desktop authentication once provisioned",
        )

    try:
        code = await pairing_manager.generate()
    except Exception as exc:
        logger.error("Failed to generate pairing code: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to generate pairing code",
        )

    logger.info(
        "============================================================\n"
        "  SUNDAY PAIRING CODE (expires in 5 minutes):\n"
        "  %s\n"
        "  Paste this into the desktop app > Get Token tab.\n"
        "============================================================",
        code,
    )

    if has_ipc_proof or authed_caller:
        return {
            "pairing_code": code,
            "expires_in_seconds": pairing_manager.DEFAULT_TTL_SECONDS,
            "message": "Use this code in the desktop app Get Token tab within 5 minutes.",
        }
    return {
        "pairing_code_printed": True,
        "expires_in_seconds": pairing_manager.DEFAULT_TTL_SECONDS,
        "message": "Pairing code printed to Sunday server console. Enter it in the desktop app within 5 minutes.",
    }


@app.post("/auth/redeem-pairing-code")
async def redeem_pairing_code(payload: Dict[str, Any], request: Request) -> Dict[str, Any]:
    """Redeem a one-time pairing code and receive a new API token.

    Security:
    - Restricted to loopback connections only.
    - Code is single-use and consumed atomically (concurrent requests safe).
    - Rate-limited: 3 failures per 5-minute window → 10-minute lockout.
    - Returns plaintext token exactly once.
    - Never logs the token.
    """
    validate_provisioning_request(request)

    code = payload.get("pairing_code", "").strip()
    if not code:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="pairing_code is required",
        )

    raw_password = str(payload.get("password") or "").strip()
    if raw_password and len(raw_password) < 8:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Password must be at least 8 characters long.",
        )

    device_id = payload.get("device_id")
    device_name = payload.get("device_name", "Sunday Desktop")
    client_ip = request.client.host if request.client else "127.0.0.1"
    request_id = request.headers.get("x-request-id")

    # Redeem the pairing code — raises HTTPException on any failure
    new_token = await pairing_manager.redeem(
        code=code,
        client_ip=client_ip,
        device_id=device_id,
        device_name=device_name,
        request_id=request_id,
    )

    if raw_password:
        password_auth_manager.set_password(raw_password)
        from sunday.core.security import auth_rate_limiter
        auth_rate_limiter.record_success(client_ip)

    new_acc = await _account_id_for_plaintext_token(new_token)
    if new_acc is not None:
        try:
            await _bind_verified_local_worker_to_account(new_acc, client_host=client_ip)
        except Exception as bind_exc:
            logger.debug("Local worker bind on pairing redeem skipped: %s", bind_exc)

    try:
        from sunday.voice import voice_session_manager

        voice_session_manager.mark_desktop_authenticated()
    except Exception:
        pass

    # Token is returned exactly once — do NOT log it
    return {
        "token": new_token,
        "device_id": device_id,
        "device_name": device_name,
        "password_configured": password_auth_manager.is_password_configured(),
        "message": "Token issued. Store it securely — it cannot be retrieved again.",
    }


@app.post("/auth/validate")
async def validate_token_endpoint(
    payload: Dict[str, Any],
    request: Request,
) -> Dict[str, Any]:
    """Validate an existing API token without consuming a resource.

    Returns token metadata on success. Used by the frontend Connect flow to
    confirm a token is live before persisting it to Windows Credential Manager.
    Also accepts the configured Sunday password (or active 6-digit PIN) so
    returning users do not need to re-pair on every startup.
    """
    token = payload.get("token", "").strip()
    if not token:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="token is required",
        )

    from sunday.core.security import auth_rate_limiter, DatabaseAuthError
    client_ip = request.client.host if request.client else None
    request_id = request.headers.get("x-request-id")

    auth_rate_limiter.check_rate_limit(client_ip)

    try:
        record = await token_store.validate_token_async(
            token, request_id=request_id, client_ip=client_ip
        )
    except DatabaseAuthError as exc:
        logger.critical("Token validation DB failure: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Authentication service unavailable",
        )

    if record is None:
        looks_like_pin = len(re.sub(r"[\s-]+", "", token)) == 8 and re.sub(r"[\s-]+", "", token).isdigit()
        if looks_like_pin:
            pin_rate_limiter.check_rate_limit(client_ip)
        matched_pin = password_auth_manager.redeem_quick_pin(token)
        if looks_like_pin and not matched_pin:
            pin_rate_limiter.record_failure(client_ip, request_id=request_id)
        elif matched_pin:
            pin_rate_limiter.record_success(client_ip)
        matched_pw = (
            (not matched_pin)
            and password_auth_manager.is_password_configured()
            and password_auth_manager.verify_password(token)
        )
        if matched_pin or matched_pw:
            ttl_seconds = secret_settings.auth_token_ttl_seconds if secret_settings.auth_token_ttl_seconds > 0 else None
            issued_token = await token_store.generate_token_async(
                name="desktop",
                ttl_seconds=ttl_seconds,
                scope="desktop",
                client_identity=client_ip,
                request_id=request_id,
            )
            auth_rate_limiter.record_success(client_ip)
            new_acc = await _account_id_for_plaintext_token(issued_token)
            if new_acc is not None and client_ip in {"127.0.0.1", "::1", "localhost", "testclient"}:
                try:
                    await _bind_verified_local_worker_to_account(new_acc, client_host=client_ip)
                except Exception as bind_exc:
                    logger.debug("Local worker bind on password validate skipped: %s", bind_exc)
            try:
                from sunday.voice import voice_session_manager

                voice_session_manager.mark_desktop_authenticated()
            except Exception:
                pass
            return {
                "valid": True,
                "token": issued_token,
                "name": "desktop",
                "scope": "desktop",
                "auth_method": "quick_pin" if matched_pin else "password",
                "password_configured": True,
            }

        auth_rate_limiter.record_failure(client_ip, request_id=request_id)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
            headers={"WWW-Authenticate": "Bearer"},
        )

    auth_rate_limiter.record_success(client_ip)
    if record.scope == "desktop" and client_ip in {"127.0.0.1", "::1", "localhost", "testclient"}:
        try:
            await _bind_verified_local_worker_to_account(_account_id(record), client_host=client_ip)
        except Exception as bind_exc:
            logger.debug("Local worker bind on validate skipped: %s", bind_exc)
        try:
            from sunday.voice import voice_session_manager

            voice_session_manager.mark_desktop_authenticated()
        except Exception:
            pass
    return {
        "valid": True,
        "name": record.name,
        "scope": record.scope,
        "created_at": record.created_at,
        "expires_at": record.expires_at,
        "last_used_at": record.last_used_at,
    }


@app.post("/auth/logout")
async def logout_endpoint(auth: Any = Depends(require_auth)) -> Dict[str, Any]:
    """Lock the active desktop voice & UI session until the user re-authenticates."""
    try:
        from sunday.voice import voice_session_manager

        voice_session_manager.clear_desktop_authenticated()
    except Exception:
        pass
    try:
        from sunday.desktop.fast_actor import get_host_wake_monitor

        get_host_wake_monitor().deactivate_listening()
    except Exception:
        pass
    return {"ok": True, "logged_out": True}


def _detect_local_lan_urls(port: Optional[int] = None) -> List[str]:
    """Discover private LAN IPv4 URLs for connecting phones on the same Wi-Fi."""
    if os.environ.get("SUNDAY_PROFILE", "").lower() == "cloud":
        return []
    resolved_port = int(port or getattr(settings, "api_port", 8000) or 8000)
    urls: List[str] = []
    seen: Set[str] = set()

    def _add_ip(candidate: str) -> None:
        try:
            addr = ipaddress.ip_address(candidate)
        except ValueError:
            return
        if addr.version != 4 or addr.is_loopback or addr.is_link_local or addr.is_unspecified:
            return
        if addr.is_private:
            url = f"http://{candidate}:{resolved_port}"
            if url not in seen:
                seen.add(url)
                urls.append(url)

    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))
            _add_ip(s.getsockname()[0])
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            if info and info[4]:
                _add_ip(str(info[4][0]))
    except OSError:
        pass

    emu_url = f"http://10.0.2.2:{resolved_port}"
    if emu_url not in seen:
        seen.add(emu_url)
        urls.append(emu_url)
    return urls


@app.get("/auth/password-status")
async def get_password_status() -> Dict[str, Any]:
    """Return non-secret password/PIN setup status and local LAN URL hints."""
    return {
        "password_configured": password_auth_manager.is_password_configured(),
        "quick_pin_active": password_auth_manager.has_active_quick_pin(),
        "lan_urls": _detect_local_lan_urls(settings.api_port),
    }


@app.post("/auth/login")
async def login_with_password_or_pin(
    payload: Dict[str, Any],
    request: Request,
) -> Dict[str, Any]:
    """Authenticate a client via Sunday password, 6-digit Quick PIN, or API token."""
    from sunday.core.security import DatabaseAuthError, auth_rate_limiter

    raw_secret = str(payload.get("password") or payload.get("pin") or payload.get("token") or "").strip()
    if not raw_secret:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="password, pin, or token is required",
        )

    device_name = str(payload.get("device_name") or "Sunday Mobile").strip()[:80] or "Sunday Mobile"
    create_if_unset = bool(payload.get("create_if_unset", False))
    client_ip = request.client.host if request.client else None
    request_id = request.headers.get("x-request-id")

    auth_rate_limiter.check_rate_limit(client_ip)
    ttl_seconds = secret_settings.auth_token_ttl_seconds if secret_settings.auth_token_ttl_seconds > 0 else None

    async def _issue_mobile_session(auth_method: str, *, created_initial_password: bool = False) -> Dict[str, Any]:
        new_token = await token_store.generate_token_async(
            name=device_name,
            ttl_seconds=ttl_seconds,
            scope="mobile",
            client_identity=client_ip,
            request_id=request_id,
            device_name=device_name,
        )
        auth_rate_limiter.record_success(client_ip)
        new_acc = await _account_id_for_plaintext_token(new_token)
        if new_acc is not None and client_ip in {"127.0.0.1", "::1", "localhost", "testclient"}:
            try:
                await _bind_verified_local_worker_to_account(new_acc, client_host=client_ip)
            except Exception as bind_exc:
                logger.debug("Local worker bind on login skipped: %s", bind_exc)
        return {
            "valid": True,
            "token": new_token,
            "name": device_name,
            "scope": "mobile",
            "auth_method": auth_method,
            "password_configured": password_auth_manager.is_password_configured(),
            **({"created_initial_password": True} if created_initial_password else {}),
        }

    # 1. Single-use 8-digit Quick PIN
    looks_like_pin = len(re.sub(r"[\s-]+", "", raw_secret)) == 8 and re.sub(r"[\s-]+", "", raw_secret).isdigit()
    if looks_like_pin:
        pin_rate_limiter.check_rate_limit(client_ip)
    if password_auth_manager.redeem_quick_pin(raw_secret):
        pin_rate_limiter.record_success(client_ip)
        return await _issue_mobile_session("quick_pin")
    if looks_like_pin:
        pin_rate_limiter.record_failure(client_ip, request_id=request_id)

    # 2. Configured Sunday password
    if password_auth_manager.is_password_configured() and password_auth_manager.verify_password(raw_secret):
        return await _issue_mobile_session("password")

    # 3. Direct API token fallback
    try:
        record = await token_store.validate_token_async(
            raw_secret,
            request_id=request_id,
            client_ip=client_ip,
        )
    except DatabaseAuthError as exc:
        logger.critical("Login token DB failure: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Authentication service unavailable",
        ) from exc

    if record is not None:
        auth_rate_limiter.record_success(client_ip)
        if client_ip in {"127.0.0.1", "::1", "localhost", "testclient"}:
            try:
                await _bind_verified_local_worker_to_account(_account_id(record), client_host=client_ip)
            except Exception as bind_exc:
                logger.debug("Local worker bind on login token skipped: %s", bind_exc)
        return {
            "valid": True,
            "token": raw_secret,
            "name": record.name,
            "scope": record.scope,
            "auth_method": "token",
            "password_configured": password_auth_manager.is_password_configured(),
        }

    # 4. First-time initial password setup on loopback only when explicitly requested
    if (
        not password_auth_manager.is_password_configured()
        and create_if_unset
        and len(raw_secret) >= 8
    ):
        from sunday.core.security import validate_provisioning_request

        validate_provisioning_request(request)
        password_auth_manager.set_password(raw_secret)
        return await _issue_mobile_session("password_setup", created_initial_password=True)

    auth_rate_limiter.record_failure(client_ip, request_id=request_id)
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid password, 6-digit PIN, or token",
        headers={"WWW-Authenticate": "Bearer"},
    )


@app.post("/auth/password")
async def update_sunday_password(
    payload: Dict[str, Any],
    request: Request,
    auth: Any = Depends(require_scope("desktop", "mobile", "admin")),
) -> Dict[str, Any]:
    """Set or update the owner's Sunday password from an authenticated desktop/admin session."""
    from sunday.core.security import auth_rate_limiter

    client_ip = request.client.host if request.client else None
    request_id = request.headers.get("x-request-id")
    auth_rate_limiter.check_rate_limit(client_ip)

    new_password = str(payload.get("new_password") or "").strip()
    if len(new_password) < 8:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Password must be at least 8 characters long.",
        )
    if password_auth_manager.is_password_configured():
        current_password = str(payload.get("current_password") or "").strip()
        if not current_password or not password_auth_manager.verify_password(current_password):
            auth_rate_limiter.record_failure(client_ip, request_id=request_id)
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Current password is required and must be correct.",
            )
    password_auth_manager.set_password(new_password)
    auth_rate_limiter.record_success(client_ip)
    return {
        "updated": True,
        "password_configured": True,
        "message": "Sunday password updated.",
    }


@app.post("/auth/change-password")
async def change_sunday_password(
    payload: Dict[str, Any],
    request: Request,
) -> Dict[str, Any]:
    """Verify current password and set a new Sunday password."""
    from sunday.core.security import auth_rate_limiter

    client_ip = request.client.host if request.client else None
    request_id = request.headers.get("x-request-id")
    auth_rate_limiter.check_rate_limit(client_ip)

    current_password = str(payload.get("current_password") or "").strip()
    new_password = str(payload.get("new_password") or "").strip()
    if len(new_password) < 8:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="New password must be at least 8 characters long.",
        )

    if password_auth_manager.is_password_configured():
        matched = bool(current_password) and password_auth_manager.verify_password(current_password)
        if not matched:
            auth_rate_limiter.record_failure(client_ip, request_id=request_id)
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Current password is incorrect.",
            )
    else:
        from sunday.core.security import validate_provisioning_request

        validate_provisioning_request(request)

    password_auth_manager.set_password(new_password)
    auth_rate_limiter.record_success(client_ip)
    return {
        "updated": True,
        "password_configured": True,
        "message": "Sunday password changed successfully.",
    }


@app.post("/auth/quick-pin")
async def create_quick_pin(
    auth: Any = Depends(require_scope("desktop", "mobile", "admin")),
) -> Dict[str, Any]:
    """Generate a temporary 8-digit Quick PIN (5m TTL, single-use) for phone login."""
    pin, ttl = password_auth_manager.generate_quick_pin()
    return {
        "pin": pin,
        "expires_in_seconds": ttl,
        "lan_urls": _detect_local_lan_urls(settings.api_port),
    }


@app.post("/auth/rotate")
async def rotate_token(
    payload: Dict[str, Any],
    request: Request,
    auth: Any = Depends(require_scope("desktop", "mobile", "admin")),
) -> Dict[str, Any]:
    """Rotate the authenticated token: revoke old, issue new.

    Security:
    - Requires a valid existing token (authenticated endpoint).
    - Old token is revoked atomically before new token is issued.
    - New token is returned exactly once.
    - Existing sessions authenticated with the old token become invalid immediately.
    """
    request_id = request.headers.get("x-request-id")
    old_name = auth.name
    old_acc = _account_id(auth)
    device_name = payload.get("device_name") or auth.name
    ttl_seconds = secret_settings.auth_token_ttl_seconds if secret_settings.auth_token_ttl_seconds > 0 else None

    try:
        new_token = await token_store.rotate_token_async(
            name=old_name,
            ttl_seconds=ttl_seconds,
            request_id=request_id,
            scope=getattr(auth, "scope", None),
        )
    except Exception as exc:
        logger.error("Token rotation failed: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Token rotation failed — your existing token remains valid.",
        )

    new_acc = await _account_id_for_plaintext_token(new_token)
    if new_acc is not None and str(new_acc) != str(old_acc):
        try:
            await _migrate_account_devices(old_acc, new_acc)
        except Exception as mig_exc:
            logger.debug("Device migration on token rotation skipped: %s", mig_exc)

    # Do NOT log new_token
    logger.info("Token rotated successfully for name=%s", old_name)
    return {
        "token": new_token,
        "name": old_name,
        "message": "Token rotated. Store the new token — the old one is now revoked.",
    }


@app.post("/auth/revoke")
async def revoke_token_endpoint(
    payload: Dict[str, Any],
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    """Revoke the currently authenticated token (logout / device removal)."""
    requested_name = str(payload.get("name") or auth.name).strip()
    caller_scope = str(getattr(auth, "scope", "") or "").lower()
    if requested_name != auth.name and caller_scope != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Cannot revoke another client's token",
        )
    revoked = await token_store.revoke_token_async(requested_name)
    return {"revoked": revoked, "name": requested_name}


@app.get("/auth/devices")
async def list_devices(auth: Any = Depends(require_auth)) -> Dict[str, Any]:
    """List token/device metadata scoped to the authenticated caller token."""
    tokens = await token_store.list_tokens_async()
    caller_name = getattr(auth, "name", None) or getattr(auth, "token_name", None)
    caller_id = getattr(auth, "id", None)
    items = list(tokens.values())
    if caller_name is not None or caller_id is not None:
        items = [
            d for d in items
            if (caller_name is not None and d.get("name") == caller_name)
            or (caller_id is not None and str(d.get("id")) == str(caller_id))
        ]
    return {"devices": items}


# ---------------------------------------------------------------------------
# Phase 0.5 device enrollment and fixture-only dispatch APIs
# ---------------------------------------------------------------------------

@app.post("/devices/pairing-challenges")
async def create_device_pairing_challenge(auth: Any = Depends(require_scope("desktop", "mobile", "admin"))) -> Dict[str, Any]:
    challenge_id, secret, expires_at = await get_device_repository().create_challenge(_account_id(auth))
    # The secret is revealed exactly once to an already authenticated client.
    return {"challenge_id": str(challenge_id), "challenge": secret, "expires_at": expires_at.isoformat()}


@app.post("/devices/enroll")
async def enroll_device(payload: Dict[str, Any], auth: Any = Depends(require_scope("desktop", "admin"))) -> Dict[str, Any]:
    try:
        device, credential = await get_device_repository().enroll(
            _account_id(auth), uuid.UUID(payload["challenge_id"]), payload["challenge"], payload.get("name", "Sunday PC Worker"),
        )
    except (KeyError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="invalid pairing enrollment") from exc
    return {"device_id": str(device.id), "credential": credential, "credential_epoch": device.credential_epoch}


@app.get("/devices/protocol/schemas")
async def get_device_protocol_schemas(auth: Any = Depends(require_auth)) -> Dict[str, Any]:
    return {"protocol_version": "1.0", "schemas": export_protocol_schemas()}


def _evaluate_all_capabilities_for_current_mode(account_id: Any = None) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]], dict[str, Any]]:
    """Evaluate all registered tools against the active autonomy, operating, and offline-lock policies."""
    from sunday.core.network_policy import network_policy
    from sunday.core.policies import PolicyDecision
    from sunday.security.action_gate import resolve_server_approved_roots
    from sunday.security.approvals import ApprovalStore
    from sunday.security.permission_broker import PermissionBroker
    from sunday.tools.registry import create_default_tool_registry

    autonomy_mode = str(getattr(settings, "autonomy_mode", "restricted") or "restricted").lower()
    if autonomy_mode not in {"restricted", "full_autonomy"}:
        autonomy_mode = "restricted"
    operating_mode = str(getattr(settings, "operating_mode", "local") or "local").lower()
    if operating_mode not in {"local", "online", "auto"}:
        operating_mode = "local"
    try:
        offline_lock = str(network_policy.state_store.load().offline_lock.value).lower()
    except Exception:
        offline_lock = "locked"

    try:
        te = get_tool_executor()
        reg = te.registry
        broker = te.broker
    except Exception:
        reg = create_default_tool_registry()
        broker = PermissionBroker(reg, ApprovalStore())

    approved_roots = resolve_server_approved_roots(sys.modules[__name__])
    acct_str = str(account_id) if account_id is not None else "default"
    probe_args = {
        "hwnd": 1,
        "binding_token": "capability-probe",
        "candidate": {"confidence": 0.95},
        "min_confidence": 0.70,
    }

    system_capabilities: list[dict[str, Any]] = []
    policy_by_id: dict[str, dict[str, Any]] = {}
    allow_count = 0
    approval_count = 0
    deny_count = 0

    for contract in sorted(reg.list_tools(include_disabled=True), key=lambda c: c.tool_id):
        loc = getattr(contract.execution_location, "value", str(contract.execution_location))
        if not contract.enabled:
            decision_val = PolicyDecision.DENY.value
            reason: Optional[str] = "Tool disabled in registry"
        else:
            dec = broker.check_tool(
                contract.tool_id,
                {
                    "account_id": acct_str,
                    "owner_id": acct_str,
                    "autonomy_mode": autonomy_mode,
                    "operating_mode": operating_mode,
                    "offline_lock": offline_lock,
                    "read_only": False,
                    "approved_roots": approved_roots,
                    "arguments": probe_args,
                    "target_binding": "capability-probe",
                },
            )
            decision_val = dec.decision.value
            reason = dec.reason if decision_val == PolicyDecision.DENY.value else None

        if decision_val == PolicyDecision.ALLOW.value:
            allow_count += 1
        elif decision_val == PolicyDecision.REQUIRE_APPROVAL.value:
            approval_count += 1
        else:
            deny_count += 1

        entry = {
            "capability_id": contract.tool_id,
            "name": contract.name,
            "execution_location": loc,
            "healthy": bool(contract.enabled),
            "available": decision_val != PolicyDecision.DENY.value,
            "policy_decision": decision_val,
            "requires_approval": decision_val == PolicyDecision.REQUIRE_APPROVAL.value,
            "blocked_reason": reason,
        }
        system_capabilities.append(entry)
        policy_by_id[contract.tool_id] = entry

    summary = {
        "total": len(system_capabilities),
        "available": allow_count + approval_count,
        "allowed": allow_count,
        "requires_approval": approval_count,
        "blocked": deny_count,
        "autonomy_mode": autonomy_mode,
        "operating_mode": operating_mode,
        "offline_lock": offline_lock,
    }
    return system_capabilities, policy_by_id, summary


def _annotate_device_for_mode(item: dict[str, Any], policy_by_id: dict[str, dict[str, Any]]) -> None:
    annotated_caps: list[dict[str, Any]] = []
    for cap in item.get("capabilities") or []:
        cid = str(cap.get("capability_id") or "")
        healthy = bool(cap.get("healthy", False))
        pol = policy_by_id.get(cid)
        if pol is not None:
            decision = pol["policy_decision"]
            annotated_caps.append({
                "capability_id": cid,
                "name": pol["name"],
                "execution_location": pol["execution_location"],
                "healthy": healthy,
                "available": bool(healthy and decision != "deny"),
                "policy_decision": decision,
                "requires_approval": bool(pol["requires_approval"]),
                "blocked_reason": pol["blocked_reason"],
            })
        else:
            annotated_caps.append({
                "capability_id": cid,
                "execution_location": "paired_device",
                "healthy": healthy,
                "available": healthy,
                "policy_decision": "allow" if healthy else "deny",
                "requires_approval": False,
                "blocked_reason": None if healthy else "Reported unhealthy by device",
            })
    item["capabilities"] = annotated_caps


@app.get("/devices")
async def list_registered_devices(auth: Any = Depends(require_auth)) -> Dict[str, Any]:
    account_id = _account_id(auth)
    await _ensure_local_worker_bound_to_account(account_id)
    devices = await get_device_repository().list_devices_detailed(account_id)
    system_capabilities, policy_by_id, capability_summary = _evaluate_all_capabilities_for_current_mode(account_id)
    async with _device_connections_lock:
        online_ids = {str(k) for k in _device_connections.keys()}
        envs = {str(k): v for k, v in _device_environments.items()}
    for item in devices:
        item["online"] = item["id"] in online_ids and not item["revoked"]
        item["environment"] = envs.get(item["id"])
        _annotate_device_for_mode(item, policy_by_id)
    return {
        "devices": devices,
        "system_capabilities": system_capabilities,
        "capability_summary": capability_summary,
    }


@app.post("/devices/refresh")
async def refresh_registered_devices(auth: Any = Depends(require_auth)) -> Dict[str, Any]:
    """Request live capability reports from connected workers and return mode-evaluated device/system capabilities."""
    account_id = _account_id(auth)
    await _ensure_local_worker_bound_to_account(account_id)
    devices = await get_device_repository().list_devices_detailed(account_id)
    account_device_ids = {uuid.UUID(d["id"]) for d in devices if not d.get("revoked")}
    pinged = 0
    async with _device_connections_lock:
        sockets = [
            ws for dev_uid, ws in _device_connections.items() if dev_uid in account_device_ids
        ]
    for ws in sockets:
        try:
            await ws.send_text(json.dumps({"message_type": "device.refresh_capabilities"}))
            pinged += 1
        except Exception:
            pass
    if pinged > 0:
        await asyncio.sleep(0.25)
    payload = await list_registered_devices(auth=auth)
    payload["refreshed_at"] = datetime.now(timezone.utc).isoformat()
    payload["workers_pinged"] = pinged
    return payload


@app.get("/devices/{device_id}")
async def get_registered_device(device_id: str, auth: Any = Depends(require_auth)) -> Dict[str, Any]:
    try:
        uuid.UUID(device_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="invalid device_id") from exc
    account_id = _account_id(auth)
    devices = await get_device_repository().list_devices_detailed(account_id)
    _, policy_by_id, _ = _evaluate_all_capabilities_for_current_mode(account_id)
    async with _device_connections_lock:
        online_ids = {str(k) for k in _device_connections.keys()}
        envs = {str(k): v for k, v in _device_environments.items()}
    for item in devices:
        if item["id"] == device_id:
            item["online"] = item["id"] in online_ids and not item["revoked"]
            item["environment"] = envs.get(item["id"])
            _annotate_device_for_mode(item, policy_by_id)
            return item
    raise HTTPException(status_code=404, detail="device not found")


@app.post("/devices/{device_id}/rotate-credential")
async def rotate_device_credential(device_id: str, auth: Any = Depends(require_scope("desktop", "mobile", "admin"))) -> Dict[str, Any]:
    try:
        uid = uuid.UUID(device_id)
        device, new_credential = await get_device_repository().rotate_credential(_account_id(auth), uid)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="device not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    async with _device_connections_lock:
        active_ws = _device_connections.pop(uid, None)
        _device_environments.pop(uid, None)
    if active_ws is not None:
        try:
            await active_ws.close(code=1008, reason="Device credential rotated")
        except Exception:
            pass
    return {
        "device_id": str(device.id),
        "credential": new_credential,
        "credential_epoch": device.credential_epoch,
    }


@app.post("/devices/{device_id}/revoke")
async def revoke_registered_device(device_id: str, auth: Any = Depends(require_scope("desktop", "mobile", "admin"))) -> Dict[str, Any]:
    try:
        uid = uuid.UUID(device_id)
        await get_device_repository().revoke(_account_id(auth), uid)
    except (KeyError, ValueError) as exc:
        raise HTTPException(status_code=404, detail="device not found") from exc
    async with _device_connections_lock:
        active_ws = _device_connections.pop(uid, None)
        _device_environments.pop(uid, None)
    if active_ws is not None:
        try:
            await active_ws.close(code=1008, reason="Device revoked")
        except Exception:
            pass
    return {"revoked": True, "device_id": device_id}


@app.get("/devices/{device_id}/dispatches")
async def list_device_dispatches(device_id: str, auth: Any = Depends(require_auth)) -> Dict[str, Any]:
    try:
        uid = uuid.UUID(device_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="invalid device_id") from exc
    rows = await get_device_repository().list_dispatches(_account_id(auth), uid)
    return {
        "dispatches": [
            {
                "id": str(r.id),
                "task_id": str(r.task_id),
                "invocation_id": str(r.invocation_id),
                "lease_id": str(r.lease_id),
                "state": r.state,
                "idempotent": r.idempotent,
                "cancellation_version": r.cancellation_version,
                "expires_at": r.expires_at.isoformat(),
                "rejection_reason": r.rejection_reason,
                "result_metadata": json.loads(r.result_metadata) if r.result_metadata else None,
            }
            for r in rows
        ]
    }


@app.post("/devices/{device_id}/fixture-dispatch")
async def dispatch_fixture(device_id: str, payload: Dict[str, Any], auth: Any = Depends(require_auth)) -> Dict[str, Any]:
    """Create a lease for the sole harmless Phase-0.5 fixture capability."""
    try:
        envelope = await get_device_repository().create_fixture_dispatch(
            _account_id(auth),
            uuid.UUID(device_id),
            uuid.UUID(payload["task_id"]),
            payload["proposal_hash"],
            uuid.UUID(payload["idempotency_key"]),
            idempotent=bool(payload.get("idempotent", True)),
            target_binding=str(payload.get("target_binding", "local:diagnostics")),
            approval_receipt=payload.get("approval_receipt"),
            data_classification=str(payload.get("data_classification", "internal")),
        )
    except (KeyError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="fixture dispatch rejected") from exc
    serialized = envelope.model_dump(mode="json")
    _dispatch_task_map[str(envelope.dispatch_id)] = str(envelope.task_id)
    # Delivery is best-effort only. The lease remains cloud-owned and an
    # unavailable worker cannot alter task authority or dispatch state.
    async with _device_connections_lock:
        connection = _device_connections.get(uuid.UUID(device_id))
    if connection:
        try:
            await connection.send_text(json.dumps(serialized))
            serialized["delivery"] = "sent"
            _record_live_chain_surface(
                task_id=str(envelope.task_id),
                correlation_id=str(envelope.correlation_id),
                surface="cloud_dispatch",
                invocation_id=str(envelope.invocation_id),
                payload={"tool_id": envelope.tool_id, "dispatch_id": str(envelope.dispatch_id), "fixture": True},
                account_id=str(envelope.account_id),
            )
        except Exception:
            serialized["delivery"] = "pending_reconnect"
    else:
        serialized["delivery"] = "pending_reconnect"
    return serialized


@app.post("/devices/{device_id}/dispatches/{dispatch_id}/cancel")
async def cancel_device_dispatch(
    device_id: str,
    dispatch_id: str,
    payload: Optional[Dict[str, Any]] = None,
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    reason = str((payload or {}).get("reason", "user_cancelled"))
    try:
        dev_uid = uuid.UUID(device_id)
        disp_uid = uuid.UUID(dispatch_id)
        dispatch, cancel_msg = await get_device_repository().cancel_dispatch(_account_id(auth), dev_uid, disp_uid, reason=reason)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="dispatch not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    async with _device_connections_lock:
        connection = _device_connections.get(dev_uid)
    delivered = False
    if connection is not None:
        try:
            await connection.send_text(cancel_msg.model_dump_json())
            delivered = True
        except Exception:
            delivered = False
    return {
        "dispatch_id": str(dispatch.id),
        "state": dispatch.state,
        "cancellation_version": dispatch.cancellation_version,
        "delivered": delivered,
    }


def _sync_worker_health_on_event(
    file_ops_healthy: bool,
    *,
    browser_healthy: bool = False,
    desktop_healthy: bool = False,
    vision_healthy: bool = False,
) -> None:
    """Update SystemHealthMonitor passive signals when a paired PC worker reports live state."""
    from sunday.cognition.capability_registry import get_capability_registry
    from sunday.core.health_monitor import get_system_health_monitor

    hm = get_system_health_monitor()
    hm.record_passive_signal("pc_worker", healthy=True, detail="1 paired PC worker(s) online")
    if file_ops_healthy:
        hm.record_passive_signal("file_operations", healthy=True, detail="Ready via paired PC worker")
    if browser_healthy:
        hm.record_passive_signal("browser_runtime", healthy=True, detail="Playwright ready via paired PC worker")
    if desktop_healthy:
        hm.record_passive_signal("windows_uia", healthy=True, detail="Windows UIA ready via paired PC worker")
    if vision_healthy:
        hm.record_passive_signal("vision_runtime", healthy=True, detail="Screen capture & RapidOCR ready via paired PC worker")
    hm._last_full_check = None
    hm.sync_registry(get_capability_registry())


async def _resolve_desktop_account_id() -> uuid.UUID:
    """Resolve the active desktop token owner account UUID for local worker pairing."""
    target_account = uuid.uuid5(uuid.NAMESPACE_URL, "sunday-account:desktop")
    default_shared = "false" if os.environ.get("SUNDAY_PROFILE", "").lower() == "cloud" else "true"
    if (
        not os.environ.get("PYTEST_CURRENT_TEST")
        and os.environ.get("SUNDAY_SHARED_PERSONAL_ACCOUNT", default_shared).lower() in {"1", "true", "yes"}
    ):
        return target_account
    try:
        tokens = await token_store.list_tokens_async()
        desktop_tokens = [
            v for v in tokens.values()
            if not v.get("revoked") and v.get("scope", "desktop") == "desktop"
        ]
        if desktop_tokens:
            desktop_tokens.sort(
                key=lambda v: (v.get("last_used_at") or 0.0, v.get("created_at") or 0.0),
                reverse=True,
            )
            best = desktop_tokens[0]
            tok_id_or_name = best.get("id") or best.get("name") or "desktop"
            target_account = uuid.uuid5(uuid.NAMESPACE_URL, f"sunday-account:{tok_id_or_name}")
    except Exception:
        pass
    return target_account


def _read_local_os_worker_credential() -> Optional[str]:
    """Read the local PC worker secret from OS Credential Manager when available."""
    worker_pkg_dir = os.path.abspath(
        os.path.join(os.path.dirname(__file__), "..", "..", "..", "apps", "pc-worker")
    )
    if os.path.isdir(worker_pkg_dir) and worker_pkg_dir not in sys.path:
        sys.path.insert(0, worker_pkg_dir)

    try:
        from sunday_worker.security import get_device_credential

        return get_device_credential() or None
    except Exception:
        return None


async def _account_id_for_plaintext_token(raw_token: str) -> Optional[uuid.UUID]:
    """Derive account UUID for an active plaintext token without mutating use_count."""
    if not raw_token:
        return None
    token_hash = token_store._hash_token(raw_token)
    factory = token_store._get_session_factory()
    if factory is not None:
        from sqlalchemy import select
        from sunday.db.models import ApiToken

        async with factory() as session:
            row = await session.scalar(select(ApiToken).where(ApiToken.token_hash == token_hash))
            if row is not None and not row.revoked:
                return _account_id(row)
        return None

    with token_store._sync_lock:
        for rec in token_store._tokens.values():
            if not rec.revoked and hmac.compare_digest(rec.token_hash, token_hash):
                return _account_id(rec)
    return None


async def _bind_verified_local_worker_to_account(
    target_account: uuid.UUID,
    *,
    client_host: Optional[str],
) -> bool:
    """Bind the verified loopback local worker (matching OS credential hash) to target_account."""
    from sunday.core.config import settings as active_settings

    env_val = str(getattr(active_settings, "environment", "") or "").lower()
    if env_val in {"prod", "production"} or not active_settings.database_url:
        return False
    if client_host not in {"127.0.0.1", "::1", "localhost", "testclient"}:
        return False

    local_os_cred = _read_local_os_worker_credential()
    if not local_os_cred:
        return False

    cred_hash = hashlib.sha256(local_os_cred.encode()).hexdigest()
    from sqlalchemy import select
    from sunday.core.health_monitor import get_system_health_monitor
    from sunday.db.connection import get_session_factory
    from sunday.db.models import Device, PersonalProfileRecord
    from sunday.memory.models import MemoryItem

    factory = get_session_factory()
    now_naive = datetime.now(timezone.utc).replace(tzinfo=None)
    rebound = False
    prior_accounts: set[str] = set()
    async with factory() as session, session.begin():
        rows = (
            await session.scalars(
                select(Device).where(
                    Device.revoked == False,
                    Device.name == "Sunday-Local-Worker",
                    Device.credential_hash == cred_hash,
                )
            )
        ).all()
        for row in rows:
            if str(row.account_id) != str(target_account):
                prior_accounts.add(str(row.account_id))
                row.account_id = str(target_account)
                row.updated_at = now_naive
            rebound = True

        # Preserve local desktop owner's memories & profile when pairing a new desktop session token
        if prior_accounts and not os.environ.get("PYTEST_CURRENT_TEST"):
            target_str = str(target_account)
            for old_acc in prior_accounts:
                mem_rows = (
                    await session.scalars(
                        select(MemoryItem).where(MemoryItem.account_id == old_acc)
                    )
                ).all()
                for mr in mem_rows:
                    mr.account_id = target_str
                    mr.owner_id = target_str
                target_has_profile = await session.scalar(
                    select(PersonalProfileRecord.id).where(
                        PersonalProfileRecord.account_id == target_str,
                        PersonalProfileRecord.owner_id == target_str,
                    )
                )
                if not target_has_profile:
                    prof_rows = (
                        await session.scalars(
                            select(PersonalProfileRecord).where(PersonalProfileRecord.account_id == old_acc)
                        )
                    ).all()
                    for pr in prof_rows:
                        pr.account_id = target_str
                        pr.owner_id = target_str
    if rebound:
        get_system_health_monitor()._last_full_check = None
    return rebound


async def _migrate_account_devices(old_account: uuid.UUID, new_account: uuid.UUID) -> None:
    """Preserve paired worker ownership across explicit /auth/rotate token rotation."""
    from sunday.core.config import settings as active_settings

    if not active_settings.database_url:
        return
    from sqlalchemy import select
    from sunday.core.health_monitor import get_system_health_monitor
    from sunday.db.connection import get_session_factory
    from sunday.db.models import Device

    factory = get_session_factory()
    now_naive = datetime.now(timezone.utc).replace(tzinfo=None)
    changed = False
    async with factory() as session, session.begin():
        rows = (
            await session.scalars(
                select(Device).where(Device.account_id == str(old_account), Device.revoked == False)
            )
        ).all()
        for row in rows:
            row.account_id = str(new_account)
            row.updated_at = now_naive
            changed = True
    if changed:
        get_system_health_monitor()._last_full_check = None


async def _authenticate_or_heal_local_worker(
    ws: WebSocket,
    device_id: uuid.UUID,
    credential: str,
    epoch: int,
) -> Any:
    """Authenticate an inbound worker WebSocket, healing missing schema or wiped local worker rows on loopback."""
    await token_store.init_db()
    repo = get_device_repository()
    try:
        try:
            return await repo.authenticate(device_id, credential, epoch)
        except Exception as exc:
            if token_store._is_missing_relation_error(exc):
                logger.warning("Missing devices relation during worker auth; forcing schema init: %s", exc)
                await token_store.init_db(force=True)
                return await repo.authenticate(device_id, credential, epoch)
            raise
    except ValueError:
        client_host = ws.client.host if ws.client else None
        is_prod = str(getattr(settings, "environment", "") or "").lower() in {"prod", "production"}
        if is_prod or client_host not in {"127.0.0.1", "::1", "localhost"}:
            raise

        local_os_cred = _read_local_os_worker_credential()
        if not local_os_cred or not hmac.compare_digest(credential, local_os_cred):
            raise

        from sunday.db.connection import get_session_factory
        from sunday.db.models import Device

        target_account = await _resolve_desktop_account_id()
        cred_hash = hashlib.sha256(credential.encode()).hexdigest()
        factory = get_session_factory()
        async with factory() as session, session.begin():
            existing = await session.get(Device, str(device_id))
            if existing is not None:
                # Fail closed on explicit revocation or non-matching device records
                raise ValueError("device credential rejected")
            session.add(
                Device(
                    id=str(device_id),
                    account_id=str(target_account),
                    name="Sunday-Local-Worker",
                    credential_hash=cred_hash,
                    credential_epoch=epoch,
                    revoked=False,
                    revoked_at=None,
                )
            )

        logger.warning("Seeded missing local Sunday PC Worker device row %s via Windows Credential Manager", device_id)
        return await repo.authenticate(device_id, credential, epoch)


@app.websocket("/devices/connect")
async def device_connect(ws: WebSocket) -> None:
    """Dedicated outbound worker channel; never a client task or tool endpoint."""
    raw_device_id, raw_epoch = ws.headers.get("x-sunday-device-id"), ws.headers.get("x-sunday-device-epoch")
    auth_header = ws.headers.get("Authorization", "")
    if not raw_device_id or not raw_epoch or not auth_header.startswith("Bearer "):
        await ws.close(code=status.WS_1008_POLICY_VIOLATION, reason="Device authentication required")
        return
    try:
        device = await _authenticate_or_heal_local_worker(ws, uuid.UUID(raw_device_id), auth_header[7:], int(raw_epoch))
    except (ValueError, TypeError):
        await ws.close(code=status.WS_1008_POLICY_VIOLATION, reason="Invalid device credential")
        return
    except Exception as exc:
        logger.warning("Device connection failed due to internal error: %s", exc)
        await ws.close(code=status.WS_1011_INTERNAL_ERROR, reason="Device authentication error")
        return
    await ws.accept()
    device_uuid = uuid.UUID(str(device.id))
    async with _device_connections_lock:
        _device_connections[device_uuid] = ws
    try:
        while True:
            data = json.loads(await ws.receive_text())
            kind = data.get("message_type")
            if kind == "device.hello":
                hello = DeviceHello.model_validate(data)
                if hello.device_id != device_uuid or hello.credential_epoch != device.credential_epoch:
                    raise ValueError("hello binding rejected")
                repo = get_device_repository()
                await repo.record_device_hello(device, hello)
                if hello.environment is not None:
                    async with _device_connections_lock:
                        _device_environments[device_uuid] = hello.environment.model_dump(mode="json")
                _sync_worker_health_on_event(
                    "files.list_directory" in hello.capabilities,
                    browser_healthy="browser.open_url" in hello.capabilities,
                    desktop_healthy="desktop.list_windows" in hello.capabilities,
                    vision_healthy="vision.capture_region" in hello.capabilities,
                )
                pending = await repo.list_reconcilable_dispatches(uuid.UUID(str(device.account_id)), device_uuid)
                for envelope in pending:
                    await ws.send_text(envelope.model_dump_json())
            elif kind == "device.capability_report":
                report = DeviceCapabilityReport.model_validate(data)
                if report.device_id != device_uuid or report.credential_epoch != device.credential_epoch:
                    raise ValueError("capability report binding rejected")
                await get_device_repository().update_capabilities(device, report)
                healthy_ids = {c.capability for c in report.capabilities if c.healthy}
                _sync_worker_health_on_event(
                    "files.list_directory" in healthy_ids,
                    browser_healthy="browser.open_url" in healthy_ids,
                    desktop_healthy="desktop.list_windows" in healthy_ids,
                    vision_healthy="vision.capture_region" in healthy_ids,
                )
            elif kind == "device.heartbeat":
                beat = DeviceHeartbeat.model_validate(data)
                if beat.device_id != device_uuid or beat.credential_epoch != device.credential_epoch:
                    raise ValueError("heartbeat binding rejected")
                await get_device_repository().heartbeat(device, beat.capabilities)
                _sync_worker_health_on_event(
                    "files.list_directory" in beat.capabilities,
                    browser_healthy="browser.open_url" in beat.capabilities,
                    desktop_healthy="desktop.list_windows" in beat.capabilities,
                    vision_healthy="vision.capture_region" in beat.capabilities,
                )
            elif kind == "device.progress":
                progress = DeviceTaskProgress.model_validate(data)
                if progress.device_id != device_uuid:
                    raise ValueError("progress device binding rejected")
                await get_device_repository().accept_progress(device, progress)
            elif kind == "device.result":
                from sunday.device_protocol.contracts import DeviceResultAck

                result = DeviceTaskResult.model_validate(data)
                if result.device_id != device_uuid:
                    raise ValueError("result device binding rejected")
                await get_device_repository().accept_result(device, result)
                _record_live_chain_surface(
                    task_id=str(getattr(result, "task_id", "") or _dispatch_task_map.get(str(result.dispatch_id), "")),
                    correlation_id=str(result.correlation_id),
                    surface="pc_worker_execute",
                    invocation_id=str(result.invocation_id),
                    payload={
                        "dispatch_id": str(result.dispatch_id),
                        "success": bool(result.success),
                        "summary": str(result.summary or "")[:200],
                    },
                    account_id=str(device.account_id),
                )
                ack_msg = DeviceResultAck(
                    correlation_id=result.correlation_id,
                    device_id=device_uuid,
                    dispatch_id=result.dispatch_id,
                    lease_id=result.lease_id,
                    invocation_id=result.invocation_id,
                    result_message_id=result.message_id,
                )
                await ws.send_text(ack_msg.model_dump_json())
                fut = _pending_device_dispatches.pop(result.dispatch_id, None)
                if fut is not None and not fut.done():
                    fut.set_result(result)
            elif kind == "device.reject":
                reject = DeviceTaskReject.model_validate(data)
                if reject.device_id != device_uuid:
                    raise ValueError("reject device binding rejected")
                await get_device_repository().accept_reject(device, reject)
                fut = _pending_device_dispatches.pop(reject.dispatch_id, None)
                if fut is not None and not fut.done():
                    fut.set_result(
                        DeviceTaskResult(
                            correlation_id=reject.correlation_id,
                            device_id=device_uuid,
                            dispatch_id=reject.dispatch_id,
                            lease_id=reject.lease_id,
                            invocation_id=reject.invocation_id,
                            success=False,
                            summary=reject.reason,
                            evidence={"error_code": "rejected_by_worker"},
                        )
                    )
            elif kind == "device.ack":
                ack = DeviceTaskAck.model_validate(data)
                if ack.device_id != device_uuid:
                    raise ValueError("ack device binding rejected")
                await get_device_repository().accept_ack(device, ack)
            else:
                raise ValueError(f"unsupported device message: {kind!r}")
    except WebSocketDisconnect:
        pass
    except (ValueError, TypeError) as exc:
        logger.warning("Device channel message rejected: %s", exc)
        await ws.close(code=status.WS_1008_POLICY_VIOLATION)
    finally:
        async with _device_connections_lock:
            is_current_conn = _device_connections.get(device_uuid) is ws
            if is_current_conn:
                _device_connections.pop(device_uuid, None)
                _device_environments.pop(device_uuid, None)
            no_devices = len(_device_connections) == 0
        if is_current_conn:
            for disp_id in [k for k, owner in list(_pending_device_dispatch_owners.items()) if owner == device_uuid]:
                _pending_device_dispatch_owners.pop(disp_id, None)
                pfut = _pending_device_dispatches.pop(disp_id, None)
                if pfut is not None and not pfut.done():
                    pfut.set_exception(RuntimeError(f"Paired device '{device_uuid}' disconnected during execution"))
        if no_devices:
            from sunday.core.health_monitor import get_system_health_monitor

            get_system_health_monitor()._last_full_check = None


def _get_effective_offline_lock() -> str:
    from sunday.core.network_policy import network_policy
    durable_state = network_policy.state_store.load()
    if durable_state.offline_lock and durable_state.offline_lock.value == "locked":
        return "locked"
    return settings.offline_lock


def _emit_mode_changed_event(
    mode: str,
    provider: Optional[str] = None,
    model: Optional[str] = None,
    reason: Optional[str] = None,
    autonomy_mode: Optional[str] = None,
) -> None:
    try:
        from sunday.core.events import Event, EventType
        oc = get_orchestrator()
        oc.task_manager.publisher.publish(
            Event(
                type=EventType.MODE_CHANGED,
                payload={
                    "mode": mode,
                    "autonomy_mode": autonomy_mode or settings.autonomy_mode,
                    "provider": provider,
                    "model": model,
                    "reason": reason,
                },
            )
        )
    except Exception:
        pass


def _build_providers_config_status(sync_online: bool = True) -> Dict[str, Any]:
    from sunday.intelligence.credentials import CredentialResolver
    from sunday.intelligence.model_catalog import HealthStatus
    from sunday.intelligence.providers.openai_compatible import GeminiProvider, NvidiaProvider

    gw = get_model_gateway()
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

    grok_configured = CredentialResolver.has_api_key("grok")
    grok_masked = CredentialResolver.get_masked_key("grok") if grok_configured else None
    grok_models = [m.name for m in gw.catalog.list_by_provider("grok")]
    grok_ready, grok_health_status, grok_detail = _provider_health_meta("grok", grok_configured)
    grok_active_model: Optional[str] = None
    if grok_configured and grok_models:
        if gw.preferences.preferred_provider == "grok" and gw.preferences.preferred_model in grok_models:
            grok_active_model = gw.preferences.preferred_model
        elif "grok-3-mini" in grok_models:
            grok_active_model = "grok-3-mini"
        else:
            grok_active_model = grok_models[0]

    deepseek_configured = CredentialResolver.has_api_key("deepseek")
    deepseek_masked = CredentialResolver.get_masked_key("deepseek") if deepseek_configured else None
    deepseek_catalog_models = [m.name for m in gw.catalog.list_by_provider("deepseek")]
    deepseek_ready, deepseek_health_status, deepseek_detail = _provider_health_meta("deepseek", deepseek_configured)
    deepseek_active_model: Optional[str] = None
    if deepseek_configured:
        ds_selected = (
            gw._provider_selected_models.get("deepseek")
            if hasattr(gw, "_provider_selected_models")
            else None
        )
        if gw.preferences.preferred_provider == "deepseek" and gw.preferences.preferred_model in (
            "deepseek-chat",
            "deepseek-reasoner",
        ):
            deepseek_active_model = gw.preferences.preferred_model
        elif ds_selected in ("deepseek-chat", "deepseek-reasoner"):
            deepseek_active_model = ds_selected
        elif deepseek_catalog_models:
            deepseek_active_model = deepseek_catalog_models[0]
        else:
            deepseek_active_model = "deepseek-chat"

    gemini_configured = CredentialResolver.has_api_key("gemini")
    gemini_masked = CredentialResolver.get_masked_key("gemini") if gemini_configured else None
    gemini_models = [m.name for m in gw.catalog.list_by_provider("gemini")] or list(GeminiProvider.DEFAULT_MODELS)
    gemini_ready, gemini_health_status, gemini_detail = _provider_health_meta("gemini", gemini_configured)
    gemini_active_model: Optional[str] = None
    if gemini_configured and gemini_models:
        gem_selected = (
            gw._provider_selected_models.get("gemini")
            if hasattr(gw, "_provider_selected_models")
            else None
        )
        if gw.preferences.preferred_provider == "gemini" and gw.preferences.preferred_model in gemini_models:
            gemini_active_model = gw.preferences.preferred_model
        elif gem_selected and gem_selected in gemini_models:
            gemini_active_model = gem_selected
        elif "gemini-2.5-flash" in gemini_models:
            gemini_active_model = "gemini-2.5-flash"
        else:
            gemini_active_model = gemini_models[0]

    nvidia_configured = CredentialResolver.has_api_key("nvidia")
    nvidia_masked = CredentialResolver.get_masked_key("nvidia") if nvidia_configured else None
    nvidia_models = [m.name for m in gw.catalog.list_by_provider("nvidia")] or list(NvidiaProvider.DEFAULT_MODELS)
    nvidia_ready, nvidia_health_status, nvidia_detail = _provider_health_meta("nvidia", nvidia_configured)
    nvidia_active_model: Optional[str] = None
    if nvidia_configured and nvidia_models:
        nv_selected = (
            gw._provider_selected_models.get("nvidia")
            if hasattr(gw, "_provider_selected_models")
            else None
        )
        if gw.preferences.preferred_provider == "nvidia" and gw.preferences.preferred_model in nvidia_models:
            nvidia_active_model = gw.preferences.preferred_model
        elif nv_selected and nv_selected in nvidia_models:
            nvidia_active_model = nv_selected
        else:
            nvidia_active_model = nvidia_models[0]

    grok_keys = CredentialResolver.get_stacked_keys_metadata("grok") if grok_configured else []
    deepseek_keys = CredentialResolver.get_stacked_keys_metadata("deepseek") if deepseek_configured else []
    gemini_keys = CredentialResolver.get_stacked_keys_metadata("gemini") if gemini_configured else []
    nvidia_keys = CredentialResolver.get_stacked_keys_metadata("nvidia") if nvidia_configured else []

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
    gw = get_model_gateway()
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

    op_mode = str(getattr(settings, "operating_mode", "local") or "local").lower()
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


@app.get("/system/status")
async def system_status(auth: Any = Depends(require_auth)) -> Dict[str, Any]:
    oc = get_orchestrator()
    acc_str = str(_account_id(auth))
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
        "mode": settings.operating_mode,
        "autonomy_mode": settings.autonomy_mode,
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


def _count_by_status(tasks) -> Dict[str, int]:
    counts: Dict[str, int] = {}
    for t in tasks:
        counts[t.status] = counts.get(t.status, 0) + 1
    return counts


@app.get("/system/modes")
async def get_modes(auth: Any = Depends(require_auth)) -> Dict[str, Any]:
    cfg = _build_providers_config_status()
    routing_info = _resolve_mode_routing_status(cfg)
    return {
        "mode": settings.operating_mode,
        "autonomy_mode": settings.autonomy_mode,
        "offline_lock": _get_effective_offline_lock(),
        "available_modes": ["local", "online", "auto"],
        "available_autonomy_modes": ["restricted", "full_autonomy"],
        "available_locks": ["unlocked", "locked"],
        "online_ready": cfg["online_ready"],
        "active_provider": routing_info["active_provider"],
        "active_model": routing_info["active_model"],
        "mode_routing": routing_info["mode_routing"],
        "allow_local_browser_egress": getattr(settings, "allow_local_browser_egress", False),
    }


@app.put("/system/modes")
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
        settings.autonomy_mode = autonomy_mode
        os.environ["SUNDAY_AUTONOMY_MODE"] = autonomy_mode
        gw = get_model_gateway()
        gw_prefs = getattr(gw, "preferences", None)
        _emit_mode_changed_event(
            mode=settings.operating_mode,
            provider=getattr(gw_prefs, "preferred_provider", None),
            model=getattr(gw_prefs, "preferred_model", None),
            autonomy_mode=autonomy_mode,
        )
    if mode is not None:
        settings.operating_mode = mode
        gw = get_model_gateway()
        if mode == "online":
            gw.preferences.prefer_local = False
            gw.preferences.allow_cloud_fallback = True
            from sunday.intelligence.model_catalog import HealthStatus
            for prov_name in ("grok", "deepseek", "gemini", "openai", "anthropic"):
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
                for cand in list(gw.preferences.provider_priority or []) + ["grok", "deepseek", "gemini"]:
                    if gw.credential_resolver.has_api_key(cand):
                        gw.preferences.preferred_provider = cand
                        entries = gw.catalog.list_by_provider(cand)
                        names = [e.name for e in entries]
                        if cand == "grok":
                            gw.preferences.preferred_model = "grok-3-mini" if "grok-3-mini" in names else (names[0] if names else None)
                        elif cand == "gemini":
                            gw.preferences.preferred_model = "gemini-2.5-flash" if "gemini-2.5-flash" in names else (names[0] if names else None)
                        elif cand == "deepseek":
                            gw.preferences.preferred_model = names[0] if names else "deepseek-chat"
                        break
        elif mode == "auto":
            from sunday.intelligence.model_catalog import HealthStatus
            for prov_name in ("grok", "deepseek", "gemini", "openai", "anthropic"):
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
                except Exception:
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
            autonomy_mode=settings.autonomy_mode,
        )
    if offline_lock is not None:
        from sunday.core.network_policy import network_policy
        from sunday.core.windows_firewall import WindowsFirewallManager, SocketInterceptor
        from sunday.intelligence.modes import OfflineLock

        lock_enum = OfflineLock(offline_lock)
        settings.offline_lock = offline_lock

        # Enable/disable Python socket interceptor immediately
        SocketInterceptor.set_active(lock_enum == OfflineLock.LOCKED)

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

    allow_local_browser_egress = payload.get("allow_local_browser_egress")
    if allow_local_browser_egress is not None:
        settings.allow_local_browser_egress = bool(allow_local_browser_egress)
        os.environ["SUNDAY_ALLOW_LOCAL_BROWSER_EGRESS"] = "1" if allow_local_browser_egress else "0"

    _save_runtime_routing_state()

    cfg = _build_providers_config_status(sync_online=False)
    routing_info = _resolve_mode_routing_status(cfg)
    return {
        "mode": settings.operating_mode,
        "autonomy_mode": settings.autonomy_mode,
        "offline_lock": _get_effective_offline_lock(),
        "available_autonomy_modes": ["restricted", "full_autonomy"],
        "online_ready": cfg["online_ready"],
        "active_provider": routing_info["active_provider"],
        "active_model": routing_info["active_model"],
        "mode_routing": routing_info["mode_routing"],
        "allow_local_browser_egress": getattr(settings, "allow_local_browser_egress", False),
    }


@app.get("/security/offline-lock")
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


@app.post("/security/offline-lock")
async def set_offline_lock(payload: Dict[str, Any], auth: Any = Depends(require_scope("desktop", "mobile", "admin"))) -> Dict[str, Any]:
    """Toggle OFFLINE LOCK with reason and attempt Windows Firewall orchestration."""
    lock_str = payload.get("offline_lock")
    reason = payload.get("reason", "Operator explicit action")
    if lock_str not in {"locked", "unlocked"}:
        return JSONResponse(status_code=400, content={"error": "offline_lock must be 'locked' or 'unlocked'"})

    from sunday.core.network_policy import network_policy
    from sunday.core.windows_firewall import WindowsFirewallManager, SocketInterceptor
    from sunday.intelligence.modes import OfflineLock

    lock_enum = OfflineLock(lock_str)
    settings.offline_lock = lock_str

    # Update runtime socket interceptor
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


class CatalogModelToggleRequest(BaseModel):
    model_id: str
    enabled: bool


@app.get("/models")
async def list_models(auth: Any = Depends(require_auth)) -> Dict[str, Any]:
    gw = get_model_gateway()
    if not [m for m in gw.catalog.list_local() if m.id != "ollama:default"]:
        try:
            discovered = await gw.discover_models_async("ollama")
            if discovered:
                gw.catalog.remove("ollama:default")
        except Exception:
            pass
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


@app.put("/models/catalog/toggle")
@app.post("/models/catalog/toggle")
async def toggle_catalog_model(
    payload: CatalogModelToggleRequest,
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    """Enable or disable a model entry in the ModelCatalog (excluded from routing when disabled)."""
    gw = get_model_gateway()
    if not [m for m in gw.catalog.list_local() if m.id != "ollama:default"]:
        try:
            discovered = await gw.discover_models_async("ollama")
            if discovered:
                gw.catalog.remove("ollama:default")
        except Exception:
            pass

    entry = gw.catalog.set_enabled(payload.model_id, payload.enabled)
    if entry is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Model '{payload.model_id}' not found in catalog",
        )
    _save_runtime_routing_state(gw)
    return {
        "model": entry.to_dict(),
        "models": [m.to_dict() for m in gw.catalog.list()],
    }


@app.get("/models/health")
async def models_health(
    provider: Optional[str] = Query(default=None),
    model: Optional[str] = Query(default=None),
    force_refresh: bool = Query(default=False),
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    gw = get_model_gateway()
    target_provider = provider or "ollama"
    record = await gw.check_health(
        provider=target_provider,
        model=model,
        force_refresh=force_refresh,
        operating_mode=settings.operating_mode,
        offline_lock=settings.offline_lock,
    )
    all_records = await gw.check_all_health(
        force_refresh=force_refresh,
        operating_mode=settings.operating_mode,
        offline_lock=settings.offline_lock,
    )
    ollama_rec = all_records.get("ollama") or (record if target_provider == "ollama" else None)
    if force_refresh and ollama_rec is not None and ollama_rec.healthy:
        try:
            await gw.discover_models_async("ollama")
        except Exception:
            pass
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


@app.get("/models/providers/config")
async def get_provider_configs(auth: Any = Depends(require_auth)) -> Dict[str, Any]:
    """Return online provider configuration status with masked keys only (never raw secrets)."""
    return _build_providers_config_status()


@app.post("/models/providers/config")
async def connect_online_provider(
    payload: ProviderConfigConnectRequest,
    request: Request,
    auth: Any = Depends(require_scope("desktop", "mobile", "admin")),
) -> Dict[str, Any]:
    """Validate, encrypt, and configure an online intelligence provider API key."""
    from datetime import datetime, timezone
    from sunday.core.audit import AuditEvent, AuditEventType, log_config_changed, redact_secrets
    from sunday.intelligence.credentials import CredentialResolver
    from sunday.intelligence.health import HealthCheckRecord
    from sunday.intelligence.model_catalog import HealthStatus
    from sunday.intelligence.providers.openai_compatible import DeepSeekProvider, GeminiProvider, GrokProvider, NvidiaProvider

    provider_id = payload.provider.strip().lower()
    if provider_id == "xai":
        provider_id = "grok"
    elif provider_id in {"google", "google_gemini"}:
        provider_id = "gemini"
    elif provider_id in {"nvidia_nim", "nim"}:
        provider_id = "nvidia"
    if provider_id not in {"grok", "deepseek", "gemini", "nvidia"}:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported online provider: {provider_id}",
        )

    api_key = payload.api_key.strip()
    if not api_key:
        raise HTTPException(status_code=400, detail="API key must not be empty.")

    if _get_effective_offline_lock() == "locked":
        raise HTTPException(
            status_code=409,
            detail="Offline Lock is engaged. Disengage Offline Lock before connecting an external provider.",
        )

    blocked = _strict_local_profile_rejection("connect online provider", provider_id)
    if blocked is not None:
        raise HTTPException(status_code=403, detail="Strict local-only profile blocks external provider activation.")

    if provider_id == "deepseek":
        probe = DeepSeekProvider(api_key=api_key)
    elif provider_id == "gemini":
        probe = GeminiProvider(api_key=api_key)
    elif provider_id == "nvidia":
        probe = NvidiaProvider(api_key=api_key)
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

    gw = get_model_gateway()
    CredentialResolver.set_api_key(provider_id, api_key, append=bool(payload.append_key))

    if provider_id == "deepseek":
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
    existing_priority = [p for p in (gw.preferences.provider_priority or []) if p != provider_id]
    gw.preferences.provider_priority = [provider_id] + existing_priority

    if payload.activate_online:
        settings.operating_mode = "online"
        gw.preferences.prefer_local = False
        gw.preferences.allow_cloud_fallback = True
        _emit_mode_changed_event(mode="online", provider=provider_id, model=primary_model)

    log_config_changed(
        config_key=f"provider_credentials.{provider_id}",
        old_value="unconfigured",
        new_value="configured",
        request_id=request_id,
    )
    _save_runtime_routing_state(gw)

    cfg = _build_providers_config_status()
    return {
        **cfg,
        "mode": settings.operating_mode,
        "offline_lock": _get_effective_offline_lock(),
    }


@app.delete("/models/providers/config/{provider_name}")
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
    if norm not in {"grok", "openai", "anthropic", "deepseek", "gemini"}:
        raise HTTPException(status_code=400, detail=f"Unsupported provider: {provider_name}")

    CredentialResolver.delete_api_key(norm, key_id=key_id)
    gw = get_model_gateway()
    if not CredentialResolver.has_api_key(norm):
        gw.clear_provider_models(norm)
        gw.health_monitor._cache.pop(norm, None)
        if getattr(gw.preferences, "provider_priority", None):
            gw.preferences.provider_priority = [p for p in gw.preferences.provider_priority if p != norm]
        if gw.preferences.preferred_provider == norm:
            gw.preferences.preferred_provider = None
            gw.preferences.preferred_model = None

    cfg = _build_providers_config_status()
    if gw.preferences.preferred_provider is None and cfg.get("active_provider"):
        gw.preferences.preferred_provider = cfg["active_provider"]
        gw.preferences.preferred_model = cfg.get("active_model")
    if settings.operating_mode == "online" and not cfg["online_ready"]:
        settings.operating_mode = "local"
        gw.preferences.prefer_local = True
        _emit_mode_changed_event(mode="local", reason="online_provider_removed")

    log_config_changed(
        config_key=f"provider_credentials.{norm}",
        old_value="configured",
        new_value="removed" if not CredentialResolver.has_api_key(norm) else f"removed_key:{key_id}",
        request_id=request.headers.get("x-request-id"),
    )
    _save_runtime_routing_state(gw)

    return {
        **cfg,
        "mode": settings.operating_mode,
        "offline_lock": _get_effective_offline_lock(),
    }


@app.put("/models/providers/config/{provider_name}/primary")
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
    if norm not in {"grok", "deepseek", "gemini"}:
        raise HTTPException(status_code=400, detail=f"Unsupported online provider: {provider_name}")
    if not CredentialResolver.has_api_key(norm):
        raise HTTPException(status_code=404, detail=f"Provider '{norm}' is not configured.")

    body = payload or {}
    key_id = body.get("key_id")
    if isinstance(key_id, str) and key_id.strip():
        CredentialResolver.set_primary_api_key(norm, key_id.strip())

    gw = get_model_gateway()
    gw.preferences.preferred_provider = norm
    rest = [p for p in (gw.preferences.provider_priority or []) if p != norm]
    gw.preferences.provider_priority = [norm] + rest

    pref_model = body.get("preferred_model")
    if isinstance(pref_model, str) and pref_model.strip():
        if norm == "deepseek":
            chosen = DeepSeekProvider.normalize_selected_model(pref_model.strip())
            gw.preferences.preferred_model = chosen
            gw.sync_deepseek_models(selected_model=chosen)
        elif norm == "gemini":
            chosen = GeminiProvider.normalize_selected_model(pref_model.strip())
            gw.preferences.preferred_model = chosen
            if hasattr(gw, "_provider_selected_models"):
                gw._provider_selected_models["gemini"] = chosen
        else:
            gw.preferences.preferred_model = pref_model.strip()
    else:
        entries = gw.catalog.list_by_provider(norm)
        if entries:
            gw.preferences.preferred_model = entries[0].name

    if body.get("activate_online"):
        settings.operating_mode = "online"
        gw.preferences.prefer_local = False
        gw.preferences.allow_cloud_fallback = True
        _emit_mode_changed_event(mode="online", provider=norm, model=gw.preferences.preferred_model)

    _save_runtime_routing_state(gw)
    cfg = _build_providers_config_status()
    return {
        **cfg,
        "mode": settings.operating_mode,
        "offline_lock": _get_effective_offline_lock(),
    }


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
    except Exception:
        pass


@app.post("/models/routing/preview")
async def preview_routing_post(
    req: RoutingPreviewRequest,
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    """Preview model routing decision via POST body without executing model inference."""
    blocked = _strict_local_profile_rejection(req.prompt, req.provider)
    if blocked:
        return blocked
    gw = get_model_gateway()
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
        from sunday.intelligence.router import NoEligibleModelError, OfflineLockBlockedError, PrivacyPolicyViolationError
        reasons = getattr(exc, "reasons", {})
        return {
            "eligible": False,
            "error": str(exc),
            "reasons": reasons,
            "operating_mode": req.operating_mode or settings.operating_mode,
            "offline_lock": req.offline_lock or settings.offline_lock,
        }


@app.get("/models/routing/preview")
async def preview_routing(
    prompt: str = Query(..., description="Prompt or task description to preview routing for"),
    category: Optional[str] = Query(default=None),
    privacy_level: Optional[str] = Query(default=None),
    provider: Optional[str] = Query(default=None),
    model: Optional[str] = Query(default=None),
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    """Preview model routing decision without executing model inference."""
    blocked = _strict_local_profile_rejection(prompt, provider)
    if blocked:
        return blocked
    gw = get_model_gateway()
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
        from sunday.intelligence.router import NoEligibleModelError, OfflineLockBlockedError, PrivacyPolicyViolationError
        reasons = getattr(exc, "reasons", {})
        return {
            "eligible": False,
            "error": str(exc),
            "reasons": reasons,
            "operating_mode": settings.operating_mode,
            "offline_lock": settings.offline_lock,
        }


@app.get("/models/routing/preferences")
async def get_routing_preferences(auth: Any = Depends(require_auth)) -> Dict[str, Any]:
    """Get active user model routing preferences."""
    gw = get_model_gateway()
    return gw.preferences.to_dict()


@app.put("/models/routing/preferences")
async def update_routing_preferences(
    payload: Dict[str, Any],
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    """Update user model routing preferences."""
    gw = get_model_gateway()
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
        pref.online_preferred_model = (
            str(payload["online_preferred_model"]).strip() or None
            if payload["online_preferred_model"]
            else None
        )
    if "auto_preferred_provider" in payload:
        pref.auto_preferred_provider = (
            str(payload["auto_preferred_provider"]).strip().lower() or None
            if payload["auto_preferred_provider"]
            else None
        )
    if "auto_preferred_model" in payload:
        pref.auto_preferred_model = (
            str(payload["auto_preferred_model"]).strip() or None
            if payload["auto_preferred_model"]
            else None
        )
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

    mode = (getattr(settings, "operating_mode", "local") or "local").strip().lower()
    if mode not in {"local", "online", "auto"}:
        mode = "local"

    # Keep active mode's explicit preferences synchronized when per-mode keys or generic keys are updated.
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
            if not pref.preferred_provider or pref.preferred_provider in {"grok", "deepseek", "gemini"}:
                pref.online_preferred_provider = pref.preferred_provider
                pref.online_preferred_model = pref.preferred_model
        elif mode == "auto" and "auto_preferred_provider" not in payload and "auto_preferred_model" not in payload:
            pref.auto_preferred_provider = pref.preferred_provider
            pref.auto_preferred_model = pref.preferred_model

    # Normalize DeepSeek/Gemini selected models for online, auto, and active preferences.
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

    priority_candidate = pref.online_preferred_provider or pref.preferred_provider
    if "online_preferred_provider" in payload and pref.online_preferred_provider in {"grok", "deepseek", "gemini"}:
        priority_candidate = pref.online_preferred_provider
    elif "preferred_provider" in payload and pref.preferred_provider in {"grok", "deepseek", "gemini"}:
        priority_candidate = pref.preferred_provider
    if priority_candidate in {"grok", "deepseek", "gemini"}:
        rest = [p for p in (pref.provider_priority or []) if p != priority_candidate]
        pref.provider_priority = [priority_candidate] + rest

    _save_runtime_routing_state(gw)
    routing_info = _resolve_mode_routing_status(_build_providers_config_status())
    _emit_mode_changed_event(
        mode=settings.operating_mode,
        provider=routing_info["active_provider"],
        model=routing_info["active_model"],
    )
    return {
        **pref.to_dict(),
        "active_provider": routing_info["active_provider"],
        "active_model": routing_info["active_model"],
        "mode_routing": routing_info["mode_routing"],
    }


@app.get("/models/routing/history")
async def get_routing_history(
    limit: int = Query(default=50, ge=1, le=200),
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    """Get recent routing decision traces."""
    gw = get_model_gateway()
    return {"history": gw.get_routing_history(limit=limit)}


from sunday.api.routers.tools import router as _tools_router
from sunday.api.routers.tasks import router as _tasks_router
from sunday.api.routers.intelligence import router as _intelligence_router
from sunday.api.routers.conversations import router as _conversations_router
from sunday.api.routers.schedules import router as _schedules_router
from sunday.api.routers.skills import router as _skills_router
from sunday.api.routers.autonomy import router as _autonomy_router
from sunday.api.routers.channels import router as _channels_router
from sunday.api.routers.orchestrator import router as _orchestrator_router
from sunday.api.routers.companion import router as _companion_router

app.include_router(_tools_router)
app.include_router(_tasks_router)
app.include_router(_intelligence_router)
app.include_router(_conversations_router)
app.include_router(_schedules_router)
app.include_router(_skills_router)
app.include_router(_autonomy_router)
app.include_router(_channels_router)
app.include_router(_orchestrator_router)
app.include_router(_companion_router)

@app.websocket("/events")
async def events(ws: WebSocket) -> None:
    # Authenticate before accepting
    try:
        ws_auth = await verify_ws_token(ws)
    except Exception:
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
            # Validate message size and type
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
            # Handle ping/pong, subscribe/unsubscribe if needed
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


# ---------------------------------------------------------------------------
# Self-hosted Mobile OTA bundle distribution (for @capgo/capacitor-updater)
# ---------------------------------------------------------------------------

_OTA_BUNDLE_RE = re.compile(r"^sunday-mobile-ota-([A-Za-z0-9._-]+)\.zip$")
_OTA_CHECKSUM_CACHE: Dict[tuple[str, int, int], str] = {}


def _get_ota_release_dir() -> "Path":
    from pathlib import Path

    explicit = os.environ.get("SUNDAY_OTA_DIR", "").strip()
    if explicit:
        return Path(explicit).resolve()
    return (Path(__file__).resolve().parents[3] / "release-assets").resolve()


def _latest_ota_bundle() -> Optional[tuple["Path", str, str, int]]:
    ota_dir = _get_ota_release_dir()
    if not ota_dir.is_dir():
        return None
    candidates: List[tuple[int, "Path", str]] = []
    for p in ota_dir.glob("sunday-mobile-ota-*.zip"):
        if not p.is_file():
            continue
        m = _OTA_BUNDLE_RE.match(p.name)
        if not m:
            continue
        try:
            st = p.stat()
            candidates.append((st.st_mtime_ns, p, m.group(1)))
        except OSError:
            continue
    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0], reverse=True)
    _, bundle_path, version = candidates[0]
    st = bundle_path.stat()
    cache_key = (str(bundle_path), st.st_mtime_ns, st.st_size)
    checksum = _OTA_CHECKSUM_CACHE.get(cache_key)
    if not checksum:
        h = hashlib.sha256()
        with bundle_path.open("rb") as fh:
            for chunk in iter(lambda: fh.read(65536), b""):
                h.update(chunk)
        checksum = h.hexdigest()
        _OTA_CHECKSUM_CACHE.clear()
        _OTA_CHECKSUM_CACHE[cache_key] = checksum
    return bundle_path, version, checksum, st.st_size


@app.get("/ota/version.json")
async def get_ota_version(request: Request) -> Any:
    """Return latest self-hosted mobile OTA bundle manifest for @capgo/capacitor-updater."""
    found = _latest_ota_bundle()
    if found is None:
        return JSONResponse(status_code=404, content={"error": "no_ota_bundle"})
    bundle_path, version, checksum, size = found
    base = str(request.base_url).rstrip("/")
    return JSONResponse(
        content={
            "version": version,
            "url": f"{base}/ota/bundle/{bundle_path.name}",
            "checksum": checksum,
            "size": size,
        },
        headers={"Cache-Control": "no-store"},
    )


@app.get("/ota/bundle/{filename}")
async def download_ota_bundle(filename: str) -> Any:
    """Serve a validated self-hosted mobile OTA zip bundle from release-assets."""
    from fastapi.responses import FileResponse

    if not _OTA_BUNDLE_RE.match(filename):
        raise HTTPException(status_code=400, detail="invalid bundle filename")
    ota_dir = _get_ota_release_dir()
    target = (ota_dir / filename).resolve()
    try:
        target.relative_to(ota_dir)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="invalid bundle path") from exc
    if not target.is_file():
        raise HTTPException(status_code=404, detail="bundle not found")
    return FileResponse(path=str(target), media_type="application/zip", filename=filename)
