"""Voice transcription, live host microphone capture, and speech synthesis router."""
from __future__ import annotations

import asyncio
import importlib
import logging
import os
import threading
import time
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Body, Depends, Header, Query, Request
from fastapi.responses import JSONResponse, Response

from sunday.core.security import AuthenticationError, require_auth

logger = logging.getLogger("sunday.api.routers.voice")

router = APIRouter(tags=["voice"])


def _app_mod():
    return importlib.import_module("sunday.api.app")


@router.get("/voice/status")
async def voice_status(auth: Any = Depends(require_auth)) -> Dict[str, Any]:
    """Report only locally verified voice engine availability; no cloud fallback."""
    app_mod = _app_mod()
    return {
        "stt": app_mod.get_whistle_service().status(),
        "tts": {
            **app_mod.get_kokoro_service().status(),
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


@router.post("/voice/transcriptions")
async def transcribe_voice(
    request: Request,
    audio: bytes = Body(..., media_type="audio/wav"),
    language: str = Query(default="en"),
    auth: Any = Depends(_require_auth_or_loopback_wake_probe),
) -> Dict[str, Any]:
    """Transcribe browser-captured PCM WAV with the fixed local Whistle runtime."""
    from sunday.voice import WhistleUnavailableError

    app_mod = _app_mod()
    if request.client is None or not app_mod._is_local_voice_client(request.client.host):
        return JSONResponse(status_code=403, content={"error": "local_voice_only", "detail": "Raw audio transcription is available only through a loopback or local LAN Sunday API."})
    try:
        return await app_mod.get_whistle_service().transcribe(audio, language)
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
        except ValueError:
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
        except Exception as exc:
            logger.debug("Host live mic availability check failed: %s", exc)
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
        pcm_window = pcm_all[-480000:]
        wav_bytes = _pcm_to_wav(pcm_window, 16000)
        self._transcribing = True
        app_mod = _app_mod()

        async def _run_partial() -> None:
            try:
                res = await app_mod.get_whistle_service().transcribe(wav_bytes, self.language)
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
                        app_mod._emit_ws_raw(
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
                        except Exception as steer_exc:
                            logger.debug("Live session cancel steer skipped: %s", steer_exc)
            except Exception as stt_exc:
                logger.debug("Partial STT transcription skipped: %s", stt_exc)
            finally:
                self._transcribing = False

        try:
            asyncio.run_coroutine_threadsafe(_run_partial(), self._loop)
        except RuntimeError as exc:
            logger.debug("Partial STT scheduling skipped: %s", exc)
            self._transcribing = False

    def _capture_loop(self) -> None:
        import ctypes
        import ctypes.wintypes as wt

        app_mod = _app_mod()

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

        buf_len = 3200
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
                    if h.dwFlags & 0x00000001:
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
                                app_mod._emit_ws_raw(
                                    self.owner_account_id,
                                    "voice.live_bars",
                                    None,
                                    {"bars": bars, "level": level},
                                )
                        h.dwBytesRecorded = 0
                        h.dwFlags &= ~0x00000001
                        rc = int(winmm.waveInAddBuffer(hwi, ctypes.byref(h), ctypes.sizeof(h)))
                        if rc == 34:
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


@router.post("/voice/live/start")
async def start_live_voice(
    request: Request,
    language: str = Query(default="en"),
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    """Start real-time host microphone PCM capture for local/emulator live STT."""
    app_mod = _app_mod()
    if request.client is None or not app_mod._is_local_voice_client(request.client.host):
        return JSONResponse(status_code=403, content={"error": "local_voice_only"})
    caller_acc = str(app_mod._account_id(auth))
    loop = asyncio.get_running_loop()
    with app_mod._host_live_mic_lock:
        if app_mod._host_live_mic is not None:
            app_mod._host_live_mic.stop_and_get_wav()
        sess = app_mod._HostLiveMicSession(language=language, owner_account_id=caller_acc)
        started, available = sess.start(loop=loop)
        app_mod._host_live_mic = sess if started else None
    return {"started": started, "available": available}


@router.post("/voice/live/poll")
async def poll_live_voice(
    request: Request,
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    """Poll live waveform bars and streaming partial transcription from host mic."""
    app_mod = _app_mod()
    if request.client is None or not app_mod._is_local_voice_client(request.client.host):
        return JSONResponse(status_code=403, content={"error": "local_voice_only"})
    caller_acc = str(app_mod._account_id(auth))
    with app_mod._host_live_mic_lock:
        sess = app_mod._host_live_mic
    if sess is None:
        return {"active": False, "text": "", "bars": [0.14] * 28, "level": 0.0}
    if sess.owner_account_id not in {None, caller_acc}:
        return JSONResponse(status_code=403, content={"error": "live_voice_account_mismatch"})
    return sess.snapshot()


@router.post("/voice/live/stop")
async def stop_live_voice(
    request: Request,
    language: str = Query(default="en"),
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    """Stop live host mic capture and run final Whistle transcription on full audio."""
    app_mod = _app_mod()
    if request.client is None or not app_mod._is_local_voice_client(request.client.host):
        return JSONResponse(status_code=403, content={"error": "local_voice_only"})
    caller_acc = str(app_mod._account_id(auth))
    with app_mod._host_live_mic_lock:
        sess = app_mod._host_live_mic
        if sess is not None and sess.owner_account_id not in {None, caller_acc}:
            return JSONResponse(status_code=403, content={"error": "live_voice_account_mismatch"})
        app_mod._host_live_mic = None
    if sess is None:
        return {"text": "", "bars": [0.14] * 28, "engine": app_mod.get_whistle_service().status().get("engine")}
    snap_before = sess.snapshot()
    wav_bytes = await asyncio.to_thread(sess.stop_and_get_wav)
    final_text = snap_before["text"]
    engine = app_mod.get_whistle_service().status().get("engine")
    if len(wav_bytes) >= 44 + 1600:
        try:
            res = await app_mod.get_whistle_service().transcribe(wav_bytes, language or sess.language)
            if str(res.get("text") or "").strip():
                final_text = str(res["text"]).strip()
            engine = res.get("engine") or engine
        except Exception as exc:
            logger.debug("Final live STT fallback used partial text: %s", exc)
    if final_text:
        app_mod._emit_ws_raw(
            caller_acc,
            "voice.live_final",
            None,
            {"text": final_text, "engine": engine},
        )
        try:
            from sunday.desktop.live_session import get_live_session_manager

            get_live_session_manager().steer_active_for_account(caller_acc, final_text, interrupt=True)
        except Exception as steer_exc:
            logger.debug("Live session steer on final voice skipped: %s", steer_exc)
    return {"text": final_text, "bars": snap_before["bars"], "engine": engine}


@router.post("/voice/speech")
async def synthesize_voice(
    request: Request,
    payload: Dict[str, Any],
    auth: Any = Depends(require_auth),
) -> Response:
    """Return ElevenLabs (when ELEVENLABS_API_KEY is set) or local CPU-only Kokoro speech."""
    from sunday.browser.network_guard import BrowserNetworkGuard
    from sunday.voice import ElevenLabsService, ElevenLabsUnavailableError, KokoroUnavailableError

    app_mod = _app_mod()
    if request.client is None or not app_mod._is_local_voice_client(request.client.host):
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
        audio_bytes = await asyncio.to_thread(app_mod.get_kokoro_service().synthesize_wav, text)
        return Response(content=audio_bytes, media_type="audio/wav")
    except KokoroUnavailableError as exc:
        return JSONResponse(status_code=503, content={"error": "kokoro_unavailable", "detail": str(exc)})
    except ValueError as exc:
        return JSONResponse(status_code=400, content={"error": "invalid_speech_text", "detail": str(exc)})
    except Exception as exc:
        logger.warning("Local Kokoro synthesis failed: %s", exc)
        return JSONResponse(status_code=502, content={"error": "kokoro_failed", "detail": "Local speech synthesis failed."})
