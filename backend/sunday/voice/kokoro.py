"""CPU-only, local Kokoro speech synthesis for Sunday.

Kokoro is intentionally loaded with ONNX Runtime's CPU execution provider so
speech never competes with Ollama/ROCm reasoning workloads.  It has no network
fallback and retains neither input text nor generated audio after the response.
"""

import io
import os
from pathlib import Path
import re
from typing import Any


_DEFAULT_ROOT = Path(r"C:\Users\Farhan\models\Kokoro")
_DEFAULT_MODEL = _DEFAULT_ROOT / "onnx" / "model_quantized.onnx"
_DEFAULT_VOICES = _DEFAULT_ROOT / "voices-v1.0.bin"
_MAX_TEXT_LENGTH = 1500


class KokoroUnavailableError(RuntimeError):
    """Kokoro's approved local CPU runtime or asset is unavailable."""


class KokoroService:
    """A bounded, in-process CPU TTS adapter with a fixed original voice preset."""

    voice = "am_onyx"
    sample_rate = 24000

    def __init__(self, model_path: Path | None = None, voices_path: Path | None = None) -> None:
        self.model_path = model_path or Path(os.environ.get("SUNDAY_KOKORO_MODEL", _DEFAULT_MODEL))
        self.voices_path = voices_path or Path(os.environ.get("SUNDAY_KOKORO_VOICES", _DEFAULT_VOICES))
        self._engine: Any = None

    def status(self) -> dict[str, Any]:
        ready = self.model_path.is_file() and self.voices_path.is_file()
        return {
            "available": ready,
            "engine": "Kokoro 82M ONNX",
            "model": self.model_path.name,
            "provider": "CPUExecutionProvider",
            "voice": self.voice,
            "detail": None if ready else "Kokoro CPU model or voices bundle is not installed on this machine.",
        }

    def _get_engine(self):
        if not self.model_path.is_file() or not self.voices_path.is_file():
            raise KokoroUnavailableError("Kokoro CPU model or voices bundle is not installed on this machine")
        if self._engine is None:
            import onnxruntime as ort
            from kokoro_onnx import Kokoro

            # Explicitly force CPU: provider order must never select ROCm/CUDA.
            if "CPUExecutionProvider" not in ort.get_available_providers():
                raise KokoroUnavailableError("ONNX Runtime CPU execution provider is unavailable")
            self._engine = Kokoro(str(self.model_path), str(self.voices_path))
            if self._engine.sess.get_providers() != ["CPUExecutionProvider"]:
                raise KokoroUnavailableError("Kokoro did not initialize with CPU-only execution")
        return self._engine

    @staticmethod
    def _clean_speech_text(text: str) -> str:
        """Strip markdown symbols and formatting so Kokoro speaks natural prose cleanly."""
        s = re.sub(r"```[\s\S]*?```", " ", text or "")
        s = re.sub(r"`([^`]*)`", r"\1", s)
        s = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", s)
        s = re.sub(r"^\s{0,3}(?:#{1,6}|[-*+])\s+", "", s, flags=re.MULTILINE)
        s = re.sub(r"[*_~]+", "", s)
        return " ".join(s.split())

    def synthesize_wav(self, text: str) -> bytes:
        clean = self._clean_speech_text(text)
        if not clean or len(clean) > _MAX_TEXT_LENGTH:
            raise ValueError(f"Speech text must contain 1 to {_MAX_TEXT_LENGTH} characters")
        engine = self._get_engine()
        samples, sample_rate = engine.create(clean, voice=self.voice, speed=1.08, lang="en-us")
        import soundfile as sf

        output = io.BytesIO()
        sf.write(output, samples, sample_rate, format="WAV", subtype="PCM_16")
        return output.getvalue()
