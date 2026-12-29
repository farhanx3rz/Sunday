"""Prompt construction, attachment normalization, OCR, and URL document extraction for Sunday Chat."""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import re
import subprocess
import sys
import tempfile
from typing import Any, Dict, List, Optional, Set

from pydantic import BaseModel

logger = logging.getLogger("sunday.api.conversation_prompt")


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


_CONVERSATION_MODELS = {"qwen3.5-9b:latest", "devstral-small-2:latest", "SenseNova-Loop-9B", "bonsai-2.5-27b"}

_STALE_VISION_REFUSAL_PHRASES = (
    "cannot analyze images directly",
    "can't answer questions directly",
    "copy and paste the text from",
    "don't have access to your local files or a clipboard",
    "i've copied the text from the image for you",
)

_PRONOUN_REF_RE = re.compile(r"\b(?:it|that|this|them|those|same|above)\b", re.IGNORECASE)
_LIVE_WEB_GROUNDING_RE = re.compile(
    r"(?:\bsearch\s+(?:the\s+)?web\b|\bweb\s+search\b|\blook\s+up\b|\bgoogle\s+|"
    r"\bprice\b|\bon[\s-]road\b|\bcost\b|\blaunch(?:ed)?\b|\bspecs?\b|\breview\b|"
    r"\blatest\b|\bnews\b|\btoday\b|\b202[5-9]\b|\bwhat\s+do\s+(?:u|you)\s+think\s+about\b)",
    re.IGNORECASE,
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
    except (ValueError, TypeError):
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
    except (OSError, subprocess.SubprocessError) as exc:
        logger.debug("Windows OCR subprocess failed: %s", exc)
        return ""
    finally:
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except OSError as exc:
                logger.debug("OCR temp file cleanup skipped: %s", exc)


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
            except Exception as exc:
                logger.debug("Structured attachment normalization skipped for '%s': %s", att.name, exc)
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
            "my schedule",
            "my calendar",
            "remember that",
            "keep in mind",
            "our project",
            "voice stack",
            "routing",
            "autonomy",
            "offline lock",
        )
    ):
        return True
    return False


_BACKREF_PHRASE_RE = re.compile(
    r"\b(?:that\s+(?:table|list|file|report)|those\s+(?:listings|items|files)|the\s+list\s+above)\b",
    re.IGNORECASE,
)


def _resolve_chat_followup_query(message: str, history: List[ConversationMessage]) -> str:
    """Resolve short pronoun follow-ups or explicit back-references using recent turns."""
    clean = (message or "").strip()
    has_backref = bool(_BACKREF_PHRASE_RE.search(clean))
    if not clean or (not has_backref and (len(clean) > 85 or not _PRONOUN_REF_RE.search(clean))):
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


_VOICE_OR_AUDIO_QUERY_RE = re.compile(
    r"\b(?:voice|tts|stt|kokoro|elevenlabs|whistle|whisper|microphone|mic|speak|speech|audio)\b",
    re.IGNORECASE,
)
_AUTONOMY_OR_TOOL_QUERY_RE = re.compile(
    r"\b(?:autonomy|restricted|orchestrator|permission|execute|run\s+command|tool|file|browser|pc\s*worker|local\s+mode|offline\s+lock)\b",
    re.IGNORECASE,
)


def _is_voice_or_audio_query(message: str) -> bool:
    return bool(_VOICE_OR_AUDIO_QUERY_RE.search(message or ""))


def _is_autonomy_or_tool_query(message: str) -> bool:
    return bool(_AUTONOMY_OR_TOOL_QUERY_RE.search(message or ""))


def _should_inject_draw_dsl(
    message: str,
    *,
    enable_drawing: bool,
    scroll_continuation: bool,
    screen_map: Optional[str],
    highlighted_text: Optional[str],
    canvas_state: Optional[str],
) -> bool:
    if not enable_drawing:
        return False
    if (
        scroll_continuation
        or bool((screen_map or "").strip())
        or bool((highlighted_text or "").strip())
        or bool((canvas_state or "").strip())
    ):
        return True
    from sunday.api.conversation_intent import _is_visual_generation_request

    return bool(_is_visual_generation_request(message, enable_drawing=False))


def _build_conversation_parts(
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
    context_window: Optional[int] = None,
    is_local_model: bool = False,
    older_history_summary: Optional[str] = None,
) -> tuple[str, List[Dict[str, str]], str]:
    """Build structured (system_prompt, history_messages, user_message) for Sunday Chat."""
    if autonomy_mode == "full_autonomy":
        autonomy_rule = (
            "Current autonomy mode is FULL AUTONOMY: actionable system/browser/file tasks execute through the System Orchestrator. "
            "IMPORTANT: In this direct chat reply, no external tools or browser actions were executed. "
            "NEVER pretend or claim that you opened a browser, visited a URL, ran a command, initiated a background retrieval, or are waiting for the System Orchestrator. "
            "NEVER say 'Please hold while I fetch/retrieve it' or 'retrieval is in progress'. "
            "If extracted URL/transcript content is provided in this prompt, summarize it directly; otherwise state clearly what data is missing."
        )
    elif _is_autonomy_or_tool_query(message) or _is_personal_or_project_query(message):
        autonomy_rule = (
            "Current autonomy mode is RESTRICTED: in Restricted mode you MUST NOT execute tasks or claim to run local filesystem/system tools from chat; "
            "only the System Orchestrator executes tasks in Restricted mode."
        )
    else:
        autonomy_rule = (
            "You cannot execute local OS or filesystem commands directly from chat; if asked to run one, briefly say so naturally."
        )

    voice_runtime_note = ""
    if voice_mode or _is_voice_or_audio_query(message):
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
        except Exception as exc:
            logger.debug("Voice runtime status note fallback: %s", exc)
            voice_runtime_note = "Active voice stack: local Whistle STT + Kokoro/ElevenLabs TTS. "

    system_sections: list[str] = [
        "You are Sunday, a warm, sharp, honest, and genuinely helpful personal AI companion. "
        "Talk naturally like a thoughtful collaborator — direct, clear, and engaging, never stiff, robotic, or preachy. "
        "Match your depth and tone to the moment: keep casual chat effortless and concise, and give thorough, well-structured answers "
        "(using clean Markdown and code blocks where helpful) for deeper technical, creative, or analytical questions. "
        "Never open with canned filler like 'Great question!' or 'Certainly!', and never narrate your own instructions or internal architecture unless asked. "
        "Maintain continuity naturally without repeatedly announcing 'I remember', and never fabricate memories or capabilities. "
        "Focus strictly on the user's intent and answer only what was asked; do not dump everything in memory, "
        "recite the user's full profile, or list internal system architecture unless specifically asked. "
        "ONLY reference the user's profile, preferences, memories, or Sunday/engineering projects when directly relevant to what they asked. "
        "For unrelated everyday topics (vehicles, prices, news, general knowledge, etc.), answer directly and objectively WITHOUT mentioning Sunday, "
        "your own architecture, or tying the topic back to the user's engineering goals or preferences. "
        "Write naturally using a balanced mix of concise paragraphs and selective bullet points only when a short list genuinely helps clarity; "
        "avoid formatting every reply as a rigid numbered outline or bullet-only list. "
        "Never agree with a user correction that contradicts verified facts or prior tool outputs — verify first or politely hold your ground. "
        "Give complete, direct answers without cutting off mid-thought. "
        + voice_runtime_note
        + autonomy_rule
    ]
    memory_intent = str((personal_context or {}).get("memory_intent") or "general")
    personal_or_project = _is_personal_or_project_query(message)
    if personal_context:
        profile_summary = str(personal_context.get("profile_summary") or "").strip()
        recalled_items = personal_context.get("recalled_memories") or []
        if personal_context.get("memory_active", True) and (
            memory_intent != "chitchat" or bool(recalled_items) or bool(profile_summary)
        ):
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
            system_sections.append(f"[User Profile & Preferences]\n{profile_summary[:1800]}")
        elif profile_summary:
            uname = str(personal_context.get("user_name") or "").strip()
            if uname:
                system_sections.append(f"[User Context]\nUser's name is {uname}.")

        saved_prefs = personal_context.get("saved_preferences") or []
        if saved_prefs:
            pref_lines = "\n".join(f"- {str(p).strip()}" for p in saved_prefs[:12] if str(p).strip())
            if pref_lines:
                system_sections.append(
                    "[Saved User Preferences & Corrections — Always Follow]\n" + pref_lines[:2400]
                )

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
        emotional_assessment = personal_context.get("emotional_assessment")
        is_ambiguous_emotion = (
            emotional_assessment is not None
            and bool(getattr(emotional_assessment, "is_ambiguous", False))
        )
        if emotional_guidance and not is_ambiguous_emotion:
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

    inject_draw = _should_inject_draw_dsl(
        message,
        enable_drawing=enable_drawing,
        scroll_continuation=scroll_continuation,
        screen_map=screen_map,
        highlighted_text=highlighted_text,
        canvas_state=canvas_state,
    )
    if inject_draw:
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
        if inject_draw:
            protocol_lines.append(
                "- IMMEDIATE VISUAL TEACHING: Highlight key phrases directly on the screen (`highlight` / `underline` using exact `[ACTIVE SCREEN MAP]` rects) AND spawn 1, 2, or more non-overlapping explaining `board` / `graph` / `timeline` diagrams in `calm_board_slots` synced `line`-by-`line` to your spoken sentences. Speak ONLY what you are currently explaining."
            )
        system_sections.append("\n".join(protocol_lines))

    from sunday.api.conversation_history import compact_conversation_history, resolve_history_char_budget

    effective_history = history
    if not effective_history and personal_context and personal_context.get("persisted_history"):
        effective_history = [
            ConversationMessage(role=str(t["role"]), content=str(t["content"]))
            for t in personal_context["persisted_history"]
        ]
    hist_budget = resolve_history_char_budget(
        context_window=context_window,
        is_local=is_local_model,
        purpose="chat",
    )
    older_summary, history_messages, _older_turns = compact_conversation_history(
        effective_history,
        max_chars=hist_budget,
        precomputed_summary=older_history_summary,
    )
    if older_summary:
        system_sections.append(f"[Earlier Conversation Summary]\n{older_summary}")
    system_prompt = "\n\n".join(system_sections)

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
    return system_prompt, history_messages, combined_user


def build_conversation_messages(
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
    context_window: Optional[int] = None,
    is_local_model: bool = False,
    older_history_summary: Optional[str] = None,
) -> List[Dict[str, str]]:
    """Build structured OpenAI/Ollama/Anthropic chat messages for Sunday Chat."""
    system_prompt, history_messages, combined_user = _build_conversation_parts(
        history,
        message,
        attachments,
        extracted_image_text,
        personal_context=personal_context,
        introspection_answer=introspection_answer,
        autonomy_mode=autonomy_mode,
        local_team_analysis=local_team_analysis,
        extracted_url_documents=extracted_url_documents,
        voice_mode=voice_mode,
        enable_drawing=enable_drawing,
        scroll_continuation=scroll_continuation,
        auto_scroll_approved=auto_scroll_approved,
        screen_map=screen_map,
        highlighted_text=highlighted_text,
        canvas_state=canvas_state,
        learned_howtos_section=learned_howtos_section,
        conversation_id=conversation_id,
        system_awareness_summary=system_awareness_summary,
        context_window=context_window,
        is_local_model=is_local_model,
        older_history_summary=older_history_summary,
    )
    return [
        {"role": "system", "content": system_prompt},
        *history_messages,
        {"role": "user", "content": combined_user},
    ]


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
    context_window: Optional[int] = None,
    is_local_model: bool = False,
    older_history_summary: Optional[str] = None,
) -> str:
    """Build bounded conversational prompt with Sunday's identity, memory, emotional adaptation, and self-model."""
    system_prompt, history_messages, combined_user = _build_conversation_parts(
        history,
        message,
        attachments,
        extracted_image_text,
        personal_context=personal_context,
        introspection_answer=introspection_answer,
        autonomy_mode=autonomy_mode,
        local_team_analysis=local_team_analysis,
        extracted_url_documents=extracted_url_documents,
        voice_mode=voice_mode,
        enable_drawing=enable_drawing,
        scroll_continuation=scroll_continuation,
        auto_scroll_approved=auto_scroll_approved,
        screen_map=screen_map,
        highlighted_text=highlighted_text,
        canvas_state=canvas_state,
        learned_howtos_section=learned_howtos_section,
        conversation_id=conversation_id,
        system_awareness_summary=system_awareness_summary,
        context_window=context_window,
        is_local_model=is_local_model,
        older_history_summary=older_history_summary,
    )
    turns: list[str] = [system_prompt]
    for turn in history_messages:
        turns.append(f"{turn['role'].title()}: {turn['content']}")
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
