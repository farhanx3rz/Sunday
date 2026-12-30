"""ElevenLabs cloud TTS adapter for Sunday."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
from typing import Any, Optional
import urllib.error
import urllib.request


_DEFAULT_VOICE_ID = "J5F1lipYnAdTsfWSVC6U"
_DEFAULT_MODEL_ID = "eleven_multilingual_v2"
_MAX_TEXT_LENGTH = 2500


def _read_env_fallback(key: str) -> str:
    val = (os.environ.get(key) or "").strip()
    if val:
        return val
    env_path = Path(__file__).resolve().parents[3] / ".env"
    if env_path.is_file():
        for line in env_path.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            if k.strip() == key:
                return v.strip().strip('"').strip("'")
    return ""


class ElevenLabsUnavailableError(RuntimeError):
    """ElevenLabs API key or service is unavailable."""


class ElevenLabsService:
    """TTS adapter calling the ElevenLabs v1 text-to-speech API."""

    def __init__(
        self,
        api_key: Optional[str] = None,
        voice_id: Optional[str] = None,
        model_id: Optional[str] = None,
    ) -> None:
        self.api_key = (api_key or _read_env_fallback("ELEVENLABS_API_KEY")).strip()
        self.voice_id = (voice_id or _read_env_fallback("ELEVENLABS_VOICE_ID") or _DEFAULT_VOICE_ID).strip()
        self.model_id = (model_id or _read_env_fallback("ELEVENLABS_MODEL_ID") or _DEFAULT_MODEL_ID).strip()

    def status(self) -> dict[str, Any]:
        ready = bool(self.api_key and self.voice_id)
        return {
            "available": ready,
            "engine": "ElevenLabs",
            "model": self.model_id,
            "voice": self.voice_id,
            "detail": None if ready else "ELEVENLABS_API_KEY is not configured.",
        }

    @staticmethod
    def _clean_speech_text(text: str) -> str:
        s = re.sub(r"```[\s\S]*?```", " ", text or "")
        s = re.sub(r"`([^`]*)`", r"\1", s)
        s = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", s)
        s = re.sub(r"^\s{0,3}(?:#{1,6}|[-*+])\s+", "", s, flags=re.MULTILINE)
        s = re.sub(r"[*_~]+", "", s)
        return " ".join(s.split())

    def synthesize_mp3(self, text: str, voice_id: Optional[str] = None) -> bytes:
        if not self.api_key:
            raise ElevenLabsUnavailableError("ELEVENLABS_API_KEY is not set")
        clean = self._clean_speech_text(text)
        if not clean or len(clean) > _MAX_TEXT_LENGTH:
            raise ValueError(f"Speech text must contain 1 to {_MAX_TEXT_LENGTH} characters")

        vid = (voice_id or self.voice_id).strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", vid):
            raise ValueError("Invalid ElevenLabs voice_id")
        url = f"https://api.elevenlabs.io/v1/text-to-speech/{vid}"
        from sunday.core.audit import redact_secrets
        from sunday.core.network_policy import network_policy

        network_policy.validate_outbound_call(url, component="voice")
        body = json.dumps(
            {
                "text": clean,
                "model_id": self.model_id,
                "voice_settings": {"stability": 0.5, "similarity_boost": 0.75},
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=body,
            method="POST",
            headers={
                "xi-api-key": self.api_key,
                "Content-Type": "application/json",
                "Accept": "audio/mpeg",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return resp.read()
        except urllib.error.HTTPError as exc:
            detail = redact_secrets(exc.read().decode("utf-8", errors="replace"))
            raise RuntimeError(f"ElevenLabs API error {exc.code}: {detail}") from exc
        except urllib.error.URLError as exc:
            raise ElevenLabsUnavailableError(f"ElevenLabs network error: {redact_secrets(str(exc.reason))}") from exc
