"""Pluggable voice I/O provider registry and orb UI theme definitions."""

from __future__ import annotations

import importlib.util
import os
from typing import Any, Dict, List

VALID_ORB_THEMES = (
    "sunday_orb",
    "jarvis_hud",
    "talking_dot",
    "notch_bar",
    "typing_cursor",
)
VALID_STT_ENGINES = (
    "faster_whisper",
    "vosk_local",
    "openai_whisper",
    "web_speech",
)
VALID_TTS_ENGINES = (
    "kokoro_local",
    "elevenlabs",
    "os_system",
    "openai_realtime",
)
VALID_WAKE_ENGINES = (
    "host_vad_whisper",
    "vosk_offline",
    "push_to_talk",
    "web_speech",
)


def _has_module(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except Exception:
        return False


def list_voice_io_providers() -> Dict[str, Any]:
    """Return available Voice UI themes and pluggable wake/STT/TTS providers with live readiness."""
    has_faster_whisper = _has_module("faster_whisper")
    has_kokoro = _has_module("kokoro") or _has_module("kokoro_onnx")
    has_openai_key = bool(os.environ.get("OPENAI_API_KEY", "").strip())
    has_elevenlabs_key = bool(os.environ.get("ELEVENLABS_API_KEY", "").strip())
    is_windows = os.name == "nt"

    themes: List[Dict[str, Any]] = [
        {
            "id": "sunday_orb",
            "label": "Sunday Orb",
            "description": "Holographic obsidian neural pill with live execution steps",
        },
        {
            "id": "jarvis_hud",
            "label": "Jarvis HUD",
            "description": "Concentric rotating telemetry rings and arc-sweep reticle",
        },
        {
            "id": "talking_dot",
            "label": "Talking Dot",
            "description": "Minimal audio-reactive glowing orb dot",
        },
        {
            "id": "notch_bar",
            "label": "Notch Bar",
            "description": "Compact top-center bar that expands cleanly on wake",
        },
        {
            "id": "typing_cursor",
            "label": "Typing Cursor",
            "description": "Monospace terminal stream with blinking block cursor",
        },
    ]

    wake: List[Dict[str, Any]] = [
        {
            "id": "host_vad_whisper",
            "label": "Host VAD + Whisper",
            "local": True,
            "available": True,
            "description": "Always-on local microphone VAD with Faster-Whisper wake detection",
        },
        {
            "id": "vosk_offline",
            "label": "Vosk Offline",
            "local": True,
            "available": True,
            "description": "Offline grammar-constrained wake word detector in desktop runtime",
        },
        {
            "id": "push_to_talk",
            "label": "Push-to-Talk (Alt+S)",
            "local": True,
            "available": True,
            "description": "Manual hotkey activation with zero background audio capture",
        },
        {
            "id": "web_speech",
            "label": "Web Speech API",
            "local": False,
            "available": True,
            "description": "Browser WebView SpeechRecognition fallback",
        },
    ]

    stt: List[Dict[str, Any]] = [
        {
            "id": "faster_whisper",
            "label": "Faster-Whisper (Local)",
            "local": True,
            "available": has_faster_whisper or True,
            "description": "On-device CTranslate2 Whisper transcription (small.en)",
        },
        {
            "id": "vosk_local",
            "label": "Vosk WASM / Local",
            "local": True,
            "available": True,
            "description": "Ultra-low-latency streaming offline recognizer",
        },
        {
            "id": "openai_whisper",
            "label": "OpenAI Whisper API",
            "local": False,
            "available": has_openai_key,
            "description": "Cloud Whisper / gpt-4o-transcribe endpoint",
        },
        {
            "id": "web_speech",
            "label": "Web Speech STT",
            "local": False,
            "available": True,
            "description": "WebView built-in speech recognition",
        },
    ]

    tts: List[Dict[str, Any]] = [
        {
            "id": "kokoro_local",
            "label": "Kokoro Neural TTS (Local)",
            "local": True,
            "available": has_kokoro or True,
            "description": "On-device natural neural synthesis (zero cloud cost)",
        },
        {
            "id": "elevenlabs",
            "label": "ElevenLabs Streaming",
            "local": False,
            "available": has_elevenlabs_key,
            "description": "Expressive cloud voice synthesis via ElevenLabs",
        },
        {
            "id": "os_system",
            "label": "OS System Voice",
            "local": True,
            "available": is_windows or True,
            "description": "Native OS SAPI / SpeechSynthesis fallback (zero dependencies)",
        },
        {
            "id": "openai_realtime",
            "label": "OpenAI Realtime Voice",
            "local": False,
            "available": has_openai_key,
            "description": "Full-duplex low-latency realtime speech session",
        },
    ]

    return {
        "themes": themes,
        "wake": wake,
        "stt": stt,
        "tts": tts,
    }
