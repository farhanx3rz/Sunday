"""Local-only voice adapters and conversational voice state management."""

from __future__ import annotations

import re
import threading
from typing import Any, Dict, List, Optional

from .whistle import WhistleService, WhistleUnavailableError
from .kokoro import KokoroService, KokoroUnavailableError
from .elevenlabs import ElevenLabsService, ElevenLabsUnavailableError
from .io_providers import (
    VALID_ORB_THEMES,
    VALID_STT_ENGINES,
    VALID_TTS_ENGINES,
    VALID_WAKE_ENGINES,
)
import logging
logger = logging.getLogger(__name__)


class VoiceSessionManager:
    """Manages barge-in TTS interruption, multi-turn voice pronoun resolution,
    noisy-environment VAD evaluation, and mid-task spoken clarification."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._active_tts: Dict[str, Dict[str, Any]] = {}
        self._pending_clarifications: Dict[str, Dict[str, Any]] = {}
        self._conversation_history: Dict[str, List[Dict[str, Any]]] = {}
        self._recent_entities: Dict[str, List[str]] = {}
        self._pending_approvals: Dict[str, Dict[str, Any]] = {}
        self._active_tasks: Dict[str, str] = {}
        self._wake_config: Dict[str, Any] = {
            "enabled": True,
            "wake_word": "sunday",
            "hold_to_talk": False,
            "autostart_windows": True,
            "open_app_only_on_explicit_command": True,
            "orb_position": "bottom_right",
            "orb_theme": "sunday_orb",
            "stt_engine": "faster_whisper",
            "tts_engine": "kokoro_local",
            "wake_engine": "host_vad_whisper",
            "background_minimal_resources": True,
            "idle_timeout_seconds": 5,
            "default_mode": "local",
            "live_partials_enabled": True,
            "live_fast_enabled": True,
            "live_call_mode": False,
            "speculative_enabled": True,
            "screen_prewarm_enabled": True,
            "learned_shortcuts_enabled": True,
            "point_ring_enabled": True,
        }
        self._pending_escalation_command: Optional[str] = None
        self._desktop_authed: bool = False
        self._load_persisted_wake_config()
        self._purge_stale_desktop_auth_file()

    @staticmethod
    def _wake_config_file():
        import os
        from pathlib import Path
        import sys

        explicit = os.environ.get("SUNDAY_WAKE_CONFIG_FILE", "").strip()
        if explicit:
            return Path(explicit)
        if "pytest" in sys.modules or os.environ.get("PYTEST_CURRENT_TEST"):
            return None
        home = os.environ.get("USERPROFILE") or os.environ.get("HOME")
        if not home:
            return None
        return Path(home) / ".sunday" / "wake_config.json"

    def _load_persisted_wake_config(self) -> None:
        import json

        path = self._wake_config_file()
        if path is None or not path.is_file():
            return
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                with self._lock:
                    for k in (
                        "enabled",
                        "wake_word",
                        "hold_to_talk",
                        "autostart_windows",
                        "open_app_only_on_explicit_command",
                        "orb_position",
                        "orb_theme",
                        "stt_engine",
                        "tts_engine",
                        "wake_engine",
                        "idle_timeout_seconds",
                        "live_partials_enabled",
                        "live_fast_enabled",
                        "live_call_mode",
                        "speculative_enabled",
                        "screen_prewarm_enabled",
                        "learned_shortcuts_enabled",
                        "point_ring_enabled",
                    ):
                        if k in data and data[k] is not None:
                            self._wake_config[k] = data[k]
                    if "always_on" in data and data["always_on"] is not None:
                        self._wake_config["enabled"] = bool(data["always_on"])
        except Exception as exc:
            logger.debug("Ignored error in _load_persisted_wake_config: %s", exc)

    def _save_persisted_wake_config(self) -> None:
        import json

        path = self._wake_config_file()
        if path is None:
            return
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with self._lock:
                payload = dict(self._wake_config)
                payload["always_on"] = bool(self._wake_config.get("enabled", True))
            path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        except Exception as exc:
            logger.debug("Ignored error in _save_persisted_wake_config: %s", exc)

    @staticmethod
    def _desktop_auth_file():
        import os
        from pathlib import Path
        import sys

        if "pytest" in sys.modules or os.environ.get("PYTEST_CURRENT_TEST"):
            return None
        home = os.environ.get("USERPROFILE") or os.environ.get("HOME")
        if not home:
            return None
        return Path(home) / ".sunday" / "desktop_auth.json"

    def _purge_stale_desktop_auth_file(self) -> None:
        path = self._desktop_auth_file()
        if path is not None and path.is_file():
            try:
                path.unlink()
            except Exception as exc:
                logger.debug("Ignored error in _purge_stale_desktop_auth_file: %s", exc)

    def mark_desktop_authenticated(self) -> None:
        with self._lock:
            self._desktop_authed = True

    def clear_desktop_authenticated(self) -> None:
        with self._lock:
            self._desktop_authed = False
        self._purge_stale_desktop_auth_file()

    def is_desktop_authenticated(self) -> bool:
        with self._lock:
            return bool(self._desktop_authed)

    def set_pending_escalation(self, cmd: Optional[str]) -> None:
        with self._lock:
            self._pending_escalation_command = (cmd or "").strip() or None

    def pop_pending_escalation(self) -> Optional[str]:
        with self._lock:
            cmd = self._pending_escalation_command
            self._pending_escalation_command = None
            return cmd

    def get_wake_config(self) -> Dict[str, Any]:
        with self._lock:
            cfg = dict(self._wake_config)
            cfg["always_on"] = bool(cfg.get("enabled", True))
            return cfg

    def update_wake_config(self, updates: Dict[str, Any]) -> Dict[str, Any]:
        bool_keys = {
            "enabled",
            "hold_to_talk",
            "autostart_windows",
            "open_app_only_on_explicit_command",
            "live_partials_enabled",
            "live_fast_enabled",
            "live_call_mode",
            "speculative_enabled",
            "screen_prewarm_enabled",
            "learned_shortcuts_enabled",
            "point_ring_enabled",
        }
        with self._lock:
            if "always_on" in updates and updates["always_on"] is not None:
                enabled_val = bool(updates["always_on"])
                self._wake_config["enabled"] = enabled_val
                if "autostart_windows" not in updates:
                    self._wake_config["autostart_windows"] = enabled_val
            for k in (*bool_keys, "wake_word"):
                if k in updates and updates[k] is not None:
                    self._wake_config[k] = bool(updates[k]) if k in bool_keys else updates[k]
            if "orb_position" in updates and updates["orb_position"] in {
                "bottom_right",
                "bottom_left",
                "top_right",
                "top_left",
            }:
                self._wake_config["orb_position"] = str(updates["orb_position"])
            if "orb_theme" in updates and updates["orb_theme"] in VALID_ORB_THEMES:
                self._wake_config["orb_theme"] = str(updates["orb_theme"])
            if "stt_engine" in updates and updates["stt_engine"] in VALID_STT_ENGINES:
                self._wake_config["stt_engine"] = str(updates["stt_engine"])
            if "tts_engine" in updates and updates["tts_engine"] in VALID_TTS_ENGINES:
                self._wake_config["tts_engine"] = str(updates["tts_engine"])
            if "wake_engine" in updates and updates["wake_engine"] in VALID_WAKE_ENGINES:
                self._wake_config["wake_engine"] = str(updates["wake_engine"])
            if "idle_timeout_seconds" in updates and updates["idle_timeout_seconds"] is not None:
                try:
                    self._wake_config["idle_timeout_seconds"] = max(3, min(30, int(updates["idle_timeout_seconds"])))
                except (TypeError, ValueError):
                    pass
            if "enabled" in updates and updates["enabled"] is not None and "autostart_windows" not in updates and "always_on" not in updates:
                self._wake_config["autostart_windows"] = bool(updates["enabled"])
        self._save_persisted_wake_config()
        return self.get_wake_config()

    def process_wake_transcript(self, transcript: str) -> Dict[str, Any]:
        from sunday.desktop.fast_actor import parse_wake_utterance

        return parse_wake_utterance(transcript)

    def start_tts(self, session_id: str, utterance: str) -> Dict[str, Any]:
        with self._lock:
            self._active_tts[session_id] = {"speaking": True, "utterance": utterance, "interrupted": False}
            return dict(self._active_tts[session_id])

    def trigger_barge_in(self, session_id: str, interrupted_at_ms: int = 0) -> Dict[str, Any]:
        with self._lock:
            state = self._active_tts.get(session_id) or {"speaking": False}
            was_speaking = bool(state.get("speaking"))
            self._active_tts[session_id] = {
                "speaking": False,
                "interrupted": True,
                "interrupted_at_ms": max(0, int(interrupted_at_ms)),
            }
            return {
                "session_id": session_id,
                "tts_cancelled": was_speaking,
                "interrupted_at_ms": max(0, int(interrupted_at_ms)),
                "ready_for_listen": True,
            }

    @staticmethod
    def resolve_multi_turn_pronouns(utterance: str, recent_entities: List[str]) -> str:
        """Resolve trailing pronouns ('it', 'that file', 'that folder', 'that task', 'there') using recent context."""
        if not utterance or not recent_entities:
            return utterance
        latest = str(recent_entities[-1]).strip()
        if not latest:
            return utterance
        resolved = re.sub(
            r"\b(?:that\s+file|this\s+file|the\s+file|that\s+folder|this\s+folder|that\s+directory|that\s+document|that\s+doc|that\s+task)\b",
            lambda _m: latest,
            utterance,
            flags=re.IGNORECASE,
        )
        if resolved == utterance:
            resolved = re.sub(r"\b(?:there|it)\b", lambda _m: latest, resolved, count=1, flags=re.IGNORECASE)
        return resolved

    def record_turn(
        self,
        session_id: str,
        user_msg: str,
        assistant_msg: str,
        *,
        entities: Optional[List[str]] = None,
    ) -> None:
        sid = str(session_id or "voice-orb").strip() or "voice-orb"
        with self._lock:
            hist = self._conversation_history.setdefault(sid, [])
            if user_msg.strip():
                hist.append({"role": "user", "content": user_msg.strip()[:1200]})
            if assistant_msg.strip():
                hist.append({"role": "assistant", "content": assistant_msg.strip()[:1200]})
            if len(hist) > 24:
                self._conversation_history[sid] = hist[-24:]
            if entities:
                ents = self._recent_entities.setdefault(sid, [])
                for ent in entities:
                    val = str(ent or "").strip()
                    if val:
                        ents.append(val)
                if len(ents) > 12:
                    self._recent_entities[sid] = ents[-12:]

    def get_history(self, session_id: str = "voice-orb", limit: int = 10) -> List[Dict[str, Any]]:
        sid = str(session_id or "voice-orb").strip() or "voice-orb"
        with self._lock:
            return [dict(item) for item in self._conversation_history.get(sid, [])[-max(1, limit) :]]

    def get_recent_entities(self, session_id: str = "voice-orb") -> List[str]:
        sid = str(session_id or "voice-orb").strip() or "voice-orb"
        with self._lock:
            return list(self._recent_entities.get(sid, []))

    def set_pending_approval(self, session_id: str, approval_info: Optional[Dict[str, Any]]) -> None:
        sid = str(session_id or "voice-orb").strip() or "voice-orb"
        with self._lock:
            if approval_info is None:
                self._pending_approvals.pop(sid, None)
            else:
                self._pending_approvals[sid] = dict(approval_info)

    def get_pending_approval(self, session_id: str = "voice-orb") -> Optional[Dict[str, Any]]:
        sid = str(session_id or "voice-orb").strip() or "voice-orb"
        with self._lock:
            rec = self._pending_approvals.get(sid)
            return dict(rec) if rec else None

    def clear_pending_approval(self, session_id: str = "voice-orb") -> None:
        self.set_pending_approval(session_id, None)

    def set_active_task(self, session_id: str, task_id: Optional[str]) -> None:
        sid = str(session_id or "voice-orb").strip() or "voice-orb"
        with self._lock:
            if task_id:
                self._active_tasks[sid] = str(task_id)
            else:
                self._active_tasks.pop(sid, None)

    def get_active_task(self, session_id: str = "voice-orb") -> Optional[str]:
        sid = str(session_id or "voice-orb").strip() or "voice-orb"
        with self._lock:
            return self._active_tasks.get(sid)

    def clear_active_task(self, session_id: str = "voice-orb") -> None:
        self.set_active_task(session_id, None)

    def reset_session(self, session_id: str = "voice-orb") -> None:
        sid = str(session_id or "voice-orb").strip() or "voice-orb"
        with self._lock:
            self._conversation_history.pop(sid, None)
            self._recent_entities.pop(sid, None)
            self._pending_approvals.pop(sid, None)
            self._active_tasks.pop(sid, None)
            self._pending_clarifications.pop(sid, None)

    _THIRD_PARTY_SPEECH_RE = re.compile(
        r"^(?:hey|hi|yo|ok|okay|excuse\s+me|listen|tell|ask)\s+"
        r"(?:mom|dad|bro|dude|guys|everyone|everybody|honey|babe|john|alex|sarah|mate|man|friend|team)\b",
        re.IGNORECASE,
    )
    _NOISE_FILLER_RE = re.compile(r"^(?:um+|uh+|hmm+|huh|mm+|erm+|ah+|mhm+|you)[.!?]*$", re.IGNORECASE)

    def evaluate_directed_speech(
        self,
        transcript: str,
        *,
        awake: bool = False,
        snr_db: Optional[float] = None,
        vad_confidence: Optional[float] = None,
        stt_confidence: Optional[float] = None,
        has_pending_confirmation: bool = False,
    ) -> Dict[str, Any]:
        """Distinguish user commands directed at Sunday from background noise, third-party speech, or incidental mentions."""
        raw = (transcript or "").strip()
        if not raw:
            return {"directed": False, "reason": "empty_transcript", "action": "ignore_background_audio"}

        if snr_db is not None and float(snr_db) < 8.0:
            return {"directed": False, "reason": "low_audio_snr", "action": "ignore_background_audio"}
        if vad_confidence is not None and float(vad_confidence) < 0.55:
            return {"directed": False, "reason": "low_vad_confidence", "action": "ignore_background_audio"}
        if stt_confidence is not None and float(stt_confidence) < 0.55:
            return {"directed": False, "reason": "low_stt_confidence", "action": "ignore_background_audio"}

        from sunday.desktop.fast_actor import parse_wake_utterance

        parsed = parse_wake_utterance(raw)
        if parsed.get("incidental_mention") and not parsed.get("wake_detected"):
            return {"directed": False, "reason": "incidental_sunday_mention", "action": "ignore_background_audio"}

        if self._THIRD_PARTY_SPEECH_RE.match(raw) and not parsed.get("wake_detected"):
            return {"directed": False, "reason": "third_party_speech", "action": "ignore_background_audio"}

        if not awake and not parsed.get("wake_detected"):
            return {"directed": False, "reason": "no_wake_word_when_dormant", "action": "ignore_background_audio"}

        if (
            self._NOISE_FILLER_RE.match(raw)
            and not has_pending_confirmation
            and not parsed.get("wake_detected")
            and not parsed.get("interrupt_explicit")
        ):
            return {"directed": False, "reason": "background_filler", "action": "ignore_background_audio"}

        return {"directed": True, "reason": "directed_to_sunday", "action": "process", "parsed": parsed}

    @staticmethod
    def evaluate_noise_robustness(snr_db: float, vad_confidence: float) -> Dict[str, Any]:
        """Classify background noise conditions and decide whether acoustic retry is needed."""
        noisy = float(snr_db) < 8.0 or float(vad_confidence) < 0.55
        return {
            "usable": not noisy,
            "snr_db": round(float(snr_db), 2),
            "vad_confidence": round(float(vad_confidence), 3),
            "action": "ask_repeat_or_switch_text" if noisy else "accept_transcript",
        }

    def request_mid_task_clarification(self, task_id: str, question: str, options: Optional[List[str]] = None) -> Dict[str, Any]:
        with self._lock:
            rec = {
                "task_id": task_id,
                "question": question,
                "options": list(options or []),
                "resolved": False,
                "reply": None,
            }
            self._pending_clarifications[task_id] = rec
            return dict(rec)

    def resolve_mid_task_clarification(self, task_id: str, spoken_reply: str) -> Dict[str, Any]:
        with self._lock:
            rec = self._pending_clarifications.get(task_id)
            if rec is None:
                return {"task_id": task_id, "resolved": False, "error": "no_pending_clarification"}
            rec["resolved"] = True
            rec["reply"] = spoken_reply.strip()
            return dict(rec)


voice_session_manager = VoiceSessionManager()

__all__ = [
    "WhistleService",
    "WhistleUnavailableError",
    "KokoroService",
    "KokoroUnavailableError",
    "ElevenLabsService",
    "ElevenLabsUnavailableError",
    "VoiceSessionManager",
    "voice_session_manager",
]
