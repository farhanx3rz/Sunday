"""High-accuracy, local-only Speech-to-Text runtime for Sunday.

Upgraded to Faster-Whisper with integrated Silero VAD (Voice Activity Detection)
and hallucination suppression. Falls back seamlessly to Cactus Whistle if needed.
Never sends raw audio over the network.
"""

import asyncio
import io
import json
import logging
import os
import re
import tempfile
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_DEFAULT_RUNTIME = Path.home() / "models" / "Cactus" / "windows-x86_64" / "cactus.exe"
_DEFAULT_MODEL = Path.home() / "models" / "Cactus" / "windows-x86_64" / "whistle.cact"
_MAX_WAV_BYTES = 10 * 1024 * 1024
_SUPPORTED_LANGUAGES = ("en", "de", "fr", "es", "it", "nl", "pl")

# Phantom hallucinations emitted unconditionally by subtitles/YouTube bias
_ALWAYS_HALLUCINATION_PATTERNS = [
    re.compile(r"^\s*thanks\s+for\s+watching[\s.!?,]*$", re.IGNORECASE),
    re.compile(r"^\s*subtitles\s+by[\s\S]*$", re.IGNORECASE),
    re.compile(r"^\s*subs?\s+(?:by|from)\b[\s\S]*$", re.IGNORECASE),
    re.compile(r".*\b(?:subs?|subtitles?|captions?)\b.*www\.[a-z0-9.-]+\.[a-z]{2,}.*", re.IGNORECASE),
    re.compile(r"^\s*amara\.org[\s\S]*$", re.IGNORECASE),
    re.compile(r"^\s*we'?ll\s+(?:see\s+you|be\s+right\s+back)[\s\S]*$", re.IGNORECASE),
    re.compile(r"^\s*see\s+you\s+(?:in\s+the\s+next|next\s+(?:time|week|video))[\s\S]*$", re.IGNORECASE),
    re.compile(r"^\s*thank\s+you\s+for\s+(?:your\s+time|watching|listening)[\s\S]*$", re.IGNORECASE),
    re.compile(r"^\s*(?:please\s+)?(?:like|comment)\s+and\s+subscribe[\s\S]*$", re.IGNORECASE),
    re.compile(r"^\s*have\s+a\s+(?:good\s+one|nice\s+day|great\s+day)[\s.!?,]*$", re.IGNORECASE),
    re.compile(r"^\s*[\d\s,.\-!?]+$"),
]

# Polite short utterances only filtered when acoustic speech probability is low / uncertain
_LOW_SPEECH_HALLUCINATION_PATTERNS = [
    re.compile(r"^\s*thank\s+you[\s.!?,]*$", re.IGNORECASE),
    re.compile(r"^\s*thank\s+you\s+very\s+much[\s.!?,]*$", re.IGNORECASE),
    re.compile(r"^\s*you('re|\s+are)\s+welcome[\s.!?,]*$", re.IGNORECASE),
    re.compile(r"^\s*bye[\s.!?,]*$", re.IGNORECASE),
    re.compile(r"^\s*goodbye[\s.!?,]*$", re.IGNORECASE),
]

_HALLUCINATION_PATTERNS = _ALWAYS_HALLUCINATION_PATTERNS + _LOW_SPEECH_HALLUCINATION_PATTERNS


class WhistleUnavailableError(RuntimeError):
    """The local STT runtime is not installed or not ready."""


class WhistleService:
    """Execute high-accuracy local Whisper STT with Silero VAD and hallucination filters."""

    def __init__(self, executable: Path | None = None, model: Path | None = None) -> None:
        self.executable = executable or Path(os.environ.get("SUNDAY_WHISTLE_EXECUTABLE", _DEFAULT_RUNTIME))
        self.model = model or Path(os.environ.get("SUNDAY_WHISTLE_MODEL", _DEFAULT_MODEL))
        self._whisper_model: Any = None
        self._whisper_model_name = self._resolve_default_model_name()
        self._init_faster_whisper()

    @staticmethod
    def _resolve_default_model_name() -> str:
        explicit = os.environ.get("SUNDAY_STT_MODEL", "").strip()
        if explicit:
            return explicit
        small_cache = Path.home() / ".cache" / "huggingface" / "hub" / "models--Systran--faster-whisper-small.en" / "snapshots"
        if small_cache.is_dir() and any(small_cache.iterdir()):
            return "small.en"
        return "base.en"

    @staticmethod
    def _normalize_pcm_wav(wav_bytes: bytes) -> bytes:
        """Peak-normalize quiet 16-bit PCM WAV captures without boosting pure silence."""
        import array
        import struct

        if len(wav_bytes) <= 44 or wav_bytes[:4] != b"RIFF" or wav_bytes[8:12] != b"WAVE":
            return wav_bytes
        try:
            # Verify PCM 16-bit mono/stereo format when standard 44-byte header
            fmt_pos = wav_bytes.find(b"fmt ")
            data_pos = wav_bytes.find(b"data")
            if fmt_pos < 0 or data_pos < 0 or data_pos + 8 >= len(wav_bytes):
                return wav_bytes
            audio_fmt = struct.unpack_from("<H", wav_bytes, fmt_pos + 8)[0]
            bits_per_sample = struct.unpack_from("<H", wav_bytes, fmt_pos + 22)[0]
            if audio_fmt != 1 or bits_per_sample != 16:
                return wav_bytes
            pcm = wav_bytes[data_pos + 8 :]
            even_len = len(pcm) - (len(pcm) % 2)
            if even_len < 32:
                return wav_bytes
            try:
                import numpy as np

                samples_np = np.frombuffer(pcm[:even_len], dtype="<i2")
                max_abs = int(np.max(np.abs(samples_np)))
                peak = max_abs / 32768.0
                if peak < 0.005 or peak >= 0.35:
                    return wav_bytes
                gain = min(10.0, 0.70 / peak)
                scaled_np = np.clip(np.trunc(samples_np.astype(np.float32) * gain), -32767, 32767).astype("<i2")
                return wav_bytes[: data_pos + 8] + scaled_np.tobytes()
            except ImportError:
                samples = array.array("h")
                samples.frombytes(pcm[:even_len])
                peak = max((abs(s) for s in samples), default=0) / 32768.0
                if peak < 0.005 or peak >= 0.35:
                    return wav_bytes
                gain = min(10.0, 0.70 / peak)
                scaled = array.array(
                    "h",
                    (max(-32767, min(32767, int(s * gain))) for s in samples),
                )
                return wav_bytes[: data_pos + 8] + scaled.tobytes()
        except Exception:
            return wav_bytes

    def _init_faster_whisper(self) -> None:
        """Attempt to load Faster-Whisper with INT8 CPU quantization strictly from local cache by default."""
        try:
            from faster_whisper import WhisperModel
            allow_download = (
                os.environ.get("SUNDAY_STT_ALLOW_DOWNLOAD", "").strip().lower() in {"1", "true", "yes"}
                and os.environ.get("SUNDAY_OFFLINE_LOCK", "").strip().lower() != "locked"
            )
            self._whisper_model = WhisperModel(
                self._whisper_model_name,
                device="cpu",
                compute_type="int8",
                cpu_threads=4,
                local_files_only=not allow_download,
            )
            logger.info("Faster-Whisper (%s) initialized successfully.", self._whisper_model_name)
        except Exception as exc:
            logger.warning("Could not initialize Faster-Whisper, will use Cactus fallback: %s", exc)
            self._whisper_model = None

    def status(self) -> dict[str, Any]:
        has_whisper = self._whisper_model is not None
        has_cactus = self.executable.is_file() and self.model.is_file()
        ready = has_whisper or has_cactus
        engine = f"Faster-Whisper ({self._whisper_model_name})" if has_whisper else "Cactus Whistle"
        return {
            "available": ready,
            "engine": engine,
            "model": self._whisper_model_name if has_whisper else "whistle.cact",
            "languages": list(_SUPPORTED_LANGUAGES),
            "retention": "Audio is processed purely in-memory in local CPU RAM and discarded immediately.",
            "detail": None if ready else "No local STT engine available.",
        }

    @staticmethod
    def _is_hallucination(text: str, *, no_speech_prob: float | None = None) -> bool:
        clean = text.strip()
        if not clean:
            return True
        if any(pat.match(clean) for pat in _ALWAYS_HALLUCINATION_PATTERNS):
            return True
        if any(pat.match(clean) for pat in _LOW_SPEECH_HALLUCINATION_PATTERNS):
            if no_speech_prob is None or float(no_speech_prob) >= 0.35:
                return True
        return False

    async def transcribe(self, wav_bytes: bytes, language: str = "en") -> dict[str, Any]:
        norm_lang = (language or "en").strip().lower().replace("_", "-").split("-")[0]
        if norm_lang not in _SUPPORTED_LANGUAGES:
            raise ValueError(f"Whistle supports only: {', '.join(_SUPPORTED_LANGUAGES)}")
        if not wav_bytes or len(wav_bytes) < 44 or len(wav_bytes) > _MAX_WAV_BYTES:
            raise ValueError("Voice recording must be a valid WAV file between 44 bytes and 10 MiB")
        if wav_bytes[:4] != b"RIFF" or wav_bytes[8:12] != b"WAVE":
            raise ValueError("Voice recording must be PCM WAV audio")

        # 1. Primary Engine: Faster-Whisper with Silero VAD filtering
        if self._whisper_model is not None:
            try:
                loop = asyncio.get_running_loop()
                return await loop.run_in_executor(None, self._transcribe_faster_whisper, wav_bytes, norm_lang)
            except Exception as exc:
                logger.warning("Faster-Whisper transcription failed, trying Cactus fallback: %s", exc)

        # 2. Fallback Engine: Cactus Whistle CLI
        if not self.executable.is_file() or not self.model.is_file():
            raise WhistleUnavailableError("No local speech recognition engine available")

        return await self._transcribe_cactus(wav_bytes, norm_lang)

    def _transcribe_faster_whisper(
        self,
        wav_bytes: bytes,
        language: str,
        *,
        vad_filter: bool = True,
        initial_prompt: str | None = None,
        vad_threshold: float = 0.35,
        vad_min_silence_ms: int = 300,
        vad_speech_pad_ms: int = 200,
        fast_mode: bool = False,
    ) -> dict[str, Any]:
        import time
        t0 = time.time()
        norm_wav = self._normalize_pcm_wav(wav_bytes)
        buf = io.BytesIO(norm_wav)

        # Transcribe with VAD filter, no condition on prior text (prevents hallucination loops)
        # fast_mode skips DTW word_timestamps and uses greedy beam_size=1 for sub-second wake/orb STT
        transcribe_kwargs: dict[str, Any] = {
            "language": language if language != "en" else "en",
            "beam_size": 1 if fast_mode else 2,
            "vad_filter": bool(vad_filter),
            "condition_on_previous_text": False,
            "temperature": 0.0,
            "log_prob_threshold": -1.0,
            "no_speech_threshold": 0.55,
            "compression_ratio_threshold": 2.2,
            "no_repeat_ngram_size": 3,
            "word_timestamps": not fast_mode,
        }
        if fast_mode:
            transcribe_kwargs["best_of"] = 1
        if vad_filter:
            transcribe_kwargs["hallucination_silence_threshold"] = 0.5
            transcribe_kwargs["vad_parameters"] = dict(
                min_silence_duration_ms=vad_min_silence_ms,
                speech_pad_ms=vad_speech_pad_ms,
                threshold=vad_threshold,
            )
        if initial_prompt and initial_prompt.strip():
            transcribe_kwargs["initial_prompt"] = initial_prompt.strip()

        segments, info = self._whisper_model.transcribe(buf, **transcribe_kwargs)

        text_pieces = []
        words_out = []
        max_no_speech_prob = 0.0
        for segment in segments:
            seg_no_speech = float(getattr(segment, "no_speech_prob", 0.0) or 0.0)
            seg_avg_logprob = float(getattr(segment, "avg_logprob", 0.0) or 0.0)
            if seg_no_speech >= 0.65 or seg_avg_logprob < -1.25:
                continue
            if self._is_hallucination(segment.text, no_speech_prob=seg_no_speech):
                continue
            max_no_speech_prob = max(max_no_speech_prob, seg_no_speech)
            text_pieces.append(segment.text.strip())
            if not fast_mode and getattr(segment, "words", None):
                for w in segment.words:
                    words_out.append({
                        "word": w.word,
                        "start": w.start,
                        "end": w.end,
                        "probability": w.probability,
                    })

        full_text = " ".join(text_pieces).strip()
        if self._is_hallucination(full_text, no_speech_prob=max_no_speech_prob):
            full_text = ""

        duration_ms = round((time.time() - t0) * 1000, 1)
        return {
            "text": full_text,
            "language": info.language if info else language,
            "words": words_out,
            "ttft_ms": duration_ms,
            "decode_tps": round(len(words_out) / max(0.001, duration_ms / 1000), 1),
        }

    async def _transcribe_cactus(self, wav_bytes: bytes, language: str) -> dict[str, Any]:
        temp_name: str | None = None
        try:
            with tempfile.NamedTemporaryFile(prefix="sunday-voice-", suffix=".wav", delete=False) as audio_file:
                audio_file.write(wav_bytes)
                temp_name = audio_file.name

            process = await asyncio.create_subprocess_exec(
                str(self.executable), "--model", str(self.model), "--audio", temp_name,
                "--audio-language", language, "--audio-word-timestamps",
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            )
            stdout, _stderr = await asyncio.wait_for(process.communicate(), timeout=30)
            if process.returncode != 0:
                raise RuntimeError("Whistle transcription failed")
            try:
                result = json.loads(stdout.decode("utf-8").strip())
            except json.JSONDecodeError as exc:
                raise RuntimeError("Whistle returned an invalid transcription response") from exc

            raw_text = str(result.get("text", "")).strip()
            if self._is_hallucination(raw_text):
                raw_text = ""

            return {
                "text": raw_text,
                "language": result.get("language", language),
                "words": result.get("words", []),
                "ttft_ms": result.get("ttft_ms"),
                "decode_tps": result.get("decode_tps"),
            }
        except TimeoutError as exc:
            raise RuntimeError("Whistle transcription timed out") from exc
        finally:
            if temp_name:
                try:
                    Path(temp_name).unlink(missing_ok=True)
                except OSError:
                    pass
