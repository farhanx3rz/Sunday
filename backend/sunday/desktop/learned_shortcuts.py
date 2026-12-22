"""Self-learning deterministic desktop shortcut cache (zero-LLM replay & app-swap)."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import sys
import tempfile
import threading
import time
from typing import Any, Dict, List, Optional, Tuple
import logging
logger = logging.getLogger(__name__)


_FILLER_STOP = frozenset({
    "a", "an", "the", "to", "of", "in", "on", "for", "my", "me", "i", "you",
    "um", "uh", "umm", "hmm", "like", "so", "just", "actually", "okay", "ok",
    "hey", "sunday", "please", "can", "could", "would", "will", "now", "then",
    "quick", "quickly", "really", "and",
})

_SYNONYMS = {
    "launch": "open",
    "start": "open",
    "pull": "open",
    "create": "make",
    "snap": "move",
    "put": "move",
}

_DEICTIC_RE = re.compile(r"\b(?:this|that|these|those|it|here|there|them|him|her)\b", re.IGNORECASE)
_SHELL_OR_MUTATION_INTENT_RE = re.compile(
    r"(?:^|\b)(?:delete|remove|rm|rmdir|del|format|shutdown|reboot|restart|lock|close|quit|exit|kill|"
    r"send\s+(?:a\s+)?message|run_command|run\s+(?:python|code|command|shell|bash|powershell|cmd|script|tests?)|"
    r"execute\s+(?:python|code|command|shell|bash|powershell|cmd|script|tests?)|"
    r"write_file|append_file|copy_file|move_file|rename_path|delete_path|create_dir|zip_path|unzip_path|git_command|"
    r"click_ui|visual_click|type_text|hotkey|chained_actions)(?:\b|$)",
    re.IGNORECASE,
)
_SAFE_SHORTCUT_ACTIONS = frozenset({
    "launch_app",
    "launch_start_app",
    "focus_app",
    "switch_window",
    "minimize_window",
    "snap_left",
    "snap_right",
    "show_desktop",
    "open_site",
    "navigate_url",
    "brave_search",
    "google_search",
    "github_search",
    "youtube_search",
    "new_tab",
    "new_window",
    "next_tab",
    "prev_tab",
    "switch_tab",
    "reopen_tab",
    "navigate_back",
    "navigate_forward",
    "refresh_page",
    "hard_refresh",
    "scroll_up",
    "scroll_down",
    "scroll_left",
    "scroll_right",
    "scroll_top",
    "scroll_bottom",
    "scroll_to_section",
    "zoom_in",
    "zoom_out",
    "zoom_reset",
    "media_play_pause",
    "media_next",
    "media_prev",
    "volume_up",
    "volume_down",
    "volume_mute",
    "toggle_fullscreen",
    "toggle_captions",
    "theater_mode",
    "seek_forward",
    "seek_backward",
    "open_folder",
    "open_app_settings",
    "open_browser_settings",
    "open_windows_settings",
    "open_bookmarks",
    "open_downloads",
    "open_extensions",
    "open_history",
    "open_devtools",
    "open_incognito",
    "open_start_menu",
    "start_menu_search",
    "find_on_page",
    "go_to_page",
    "next_page",
    "prev_page",
    "system_status",
    "time_now",
    "date_now",
    "take_screenshot",
    "view_source",
    "bookmark_page",
    "open_app",
    "open_website",
    "web_search",
    "snap_window",
    "move_window",
    "scroll",
    "zoom",
    "media_control",
    "browser_action",
    "page_nav",
})

_SAFE_WINDOW_SNAP_RE = re.compile(
    r"^(?:put|snap|move)\s+[a-z0-9_ .-]{1,40}\s+(?:on\s+)?(?:the\s+)?(?:left|right)(?:\s+side|\s+half)?$",
    re.IGNORECASE,
)


def parse_and_validate_shortcut_command(cmd: str) -> Optional[Dict[str, Any]]:
    """Parse a shortcut command into a typed action and reject unsafe/mutating/shell actions."""
    clean = str(cmd or "").strip()
    if not clean or _SHELL_OR_MUTATION_INTENT_RE.search(clean):
        return None
    try:
        from sunday.desktop.fast_actor import execute_fast_screen_command

        probe = execute_fast_screen_command(clean, dry_run=True)
        if probe.get("handled_fast"):
            action = str(probe.get("action") or "").strip().lower()
            if action and action in _SAFE_SHORTCUT_ACTIONS:
                return {
                    "action": action,
                    "target": str(probe.get("target") or ""),
                    "command": clean,
                    "summary": str(probe.get("summary") or "Done."),
                }
            return None
        if _SAFE_WINDOW_SNAP_RE.match(clean):
            return {
                "action": "snap_left" if "left" in clean.lower() else "snap_right",
                "target": clean,
                "command": clean,
                "summary": "Moved window.",
            }
        return None
    except Exception:
        return None
_NAMED_SHORTCUT_RE = re.compile(
    r"^\s*(?:from\s+now\s+on[,\s]+)?when(?:ever)?\s+i\s+say\s+"
    r"(?:[\"“']([^\"”']{2,48})[\"”']|([^,:;\"“]{2,48}?)\s*(?:[,:;]|\b(?:do|then|can\s+you|please|you)\b))\s*[,:;\s]*(.+?)\s*$",
    re.IGNORECASE,
)


def _plain(text: str) -> str:
    cleaned = re.sub(r"[^\w\s'.-]", " ", (text or "").lower())
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def normalize_gist(text: str) -> List[str]:
    """Extract normalized content tokens, stripping filler/stop words and normalizing synonyms."""
    tokens = re.findall(r"[a-z0-9'.-]+", _plain(text))
    out: List[str] = []
    for tok in tokens:
        if tok in _FILLER_STOP:
            continue
        out.append(_SYNONYMS.get(tok, tok))
    return out


def parse_named_shortcut(text: str) -> Optional[Tuple[str, str]]:
    """Parse 'When I say <trigger>, <action>' user-defined macros."""
    m = _NAMED_SHORTCUT_RE.match((text or "").strip())
    if not m:
        return None
    name = (m.group(1) or m.group(2) or "").strip(" ,:;.!?")
    action = (m.group(3) or "").strip(" ,:;")
    if not name or not action or _NAMED_SHORTCUT_RE.match(action):
        return None
    return name, action


def _known_app_names() -> List[str]:
    try:
        from sunday.desktop.fast_actor import _KNOWN_APP_EXES, _KNOWN_WEB_URLS

        names = set(_KNOWN_APP_EXES.keys()) | set(_KNOWN_WEB_URLS.keys())
        return sorted((n.lower() for n in names if n), key=len, reverse=True)
    except Exception:
        return ["brave", "chrome", "notepad", "explorer", "vscode", "youtube", "github"]


def _extract_app_slot(gist_tokens: List[str]) -> Optional[Tuple[List[str], str]]:
    """Replace the single known app/site phrase in gist_tokens with '{app}'."""
    known = set(_known_app_names())
    for n in (3, 2, 1):
        for i in range(len(gist_tokens) - n + 1):
            phrase = " ".join(gist_tokens[i : i + n])
            if phrase in known:
                return gist_tokens[:i] + ["{app}"] + gist_tokens[i + n :], phrase
    return None


def _swap_app_in_commands(commands: List[str], old_app: str, new_app: str) -> Optional[List[str]]:
    if not old_app or not new_app or old_app == new_app:
        return None
    pat = re.compile(rf"\b{re.escape(old_app)}\b", re.IGNORECASE)
    swapped: List[str] = []
    changed = False
    for cmd in commands:
        new_cmd, count = pat.subn(new_app, cmd)
        if count > 0:
            changed = True
        swapped.append(new_cmd)
    return swapped if changed else None


class LearnedShortcutsStore:
    """Thread-safe persistent store of learned deterministic voice shortcuts."""

    def __init__(self, path: Optional[Path] = None) -> None:
        self._lock = threading.RLock()
        self._explicit_path = path
        self._entries: Dict[str, Dict[str, Any]] = {}
        self._load()

    def _storage_path(self) -> Optional[Path]:
        if self._explicit_path is not None:
            return self._explicit_path
        env_path = os.environ.get("SUNDAY_LEARNED_SHORTCUTS_FILE", "").strip()
        if env_path:
            return Path(env_path)
        if "pytest" in sys.modules or os.environ.get("PYTEST_CURRENT_TEST"):
            return None
        home = os.environ.get("USERPROFILE") or os.environ.get("HOME")
        if not home:
            return None
        return Path(home) / ".sunday" / "learned_shortcuts.json"

    def _load(self) -> None:
        path = self._storage_path()
        if path is None or not path.is_file():
            return
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                cleaned: Dict[str, Dict[str, Any]] = {}
                for k, v in raw.items():
                    if isinstance(v, dict) and isinstance(v.get("commands"), list) and v["commands"]:
                        cleaned[str(k)] = dict(v)
                with self._lock:
                    self._entries = cleaned
        except Exception as exc:
            logger.debug("Ignored error in _load: %s", exc)

    def _save(self) -> None:
        path = self._storage_path()
        if path is None:
            return
        cutoff = time.strftime("%Y-%m-%d", time.localtime(time.time() - 30 * 86400))
        with self._lock:
            pruned = {
                k: v
                for k, v in self._entries.items()
                if v.get("user_defined") or max(str(v.get("used", "")), str(v.get("at", ""))) >= cutoff
            }
            self._entries = pruned
            data = json.dumps(pruned, indent=2)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=str(path.parent),
                delete=False,
            ) as tmp:
                tmp.write(data)
                tmp_name = tmp.name
            os.replace(tmp_name, path)
        except Exception as exc:
            logger.debug("Ignored error in _save: %s", exc)

    @staticmethod
    def is_learnable(utterance: str, commands: List[str], *, user_defined: bool = False) -> bool:
        key = _plain(utterance)
        if not key or not commands:
            return False
        if not user_defined and _DEICTIC_RE.search(key):
            return False
        for cmd in commands:
            if parse_and_validate_shortcut_command(str(cmd)) is None:
                return False
        return True

    def learn(
        self,
        utterance: str,
        commands: List[str],
        summary: str,
        *,
        user_defined: bool = False,
    ) -> bool:
        """Persist a safe deterministic shortcut for zero-LLM replay."""
        clean_cmds = [str(c).strip() for c in commands if str(c).strip()]
        if not self.is_learnable(utterance, clean_cmds, user_defined=user_defined):
            return False
        key = _plain(utterance)
        today = time.strftime("%Y-%m-%d")
        with self._lock:
            existing = self._entries.get(key)
            is_new = existing is None or existing.get("commands") != clean_cmds
            self._entries[key] = {
                "trigger": utterance.strip(),
                "commands": clean_cmds,
                "parsed_actions": [parse_and_validate_shortcut_command(c) for c in clean_cmds],
                "summary": (summary or "Done.").strip(),
                "at": today,
                "used": today,
                "user_defined": bool(user_defined or (existing and existing.get("user_defined"))),
                "suggestion_only": not bool(user_defined),
            }
        self._save()
        return is_new

    def unlearn(self, utterance: str) -> bool:
        key = _plain(utterance)
        removed = False
        with self._lock:
            if key in self._entries:
                self._entries.pop(key, None)
                removed = True
            else:
                target_gist = sorted(normalize_gist(utterance))
                if target_gist:
                    for k in list(self._entries.keys()):
                        if sorted(normalize_gist(k)) == target_gist:
                            self._entries.pop(k, None)
                            removed = True
                            break
        if removed:
            self._save()
        return removed

    def match(self, utterance: str) -> Optional[Dict[str, Any]]:
        """Match exact trigger, bag-of-words gist, or single app-name swap."""
        key = _plain(utterance)
        if not key:
            return None
        with self._lock:
            snapshot = {k: dict(v) for k, v in self._entries.items()}

        if key in snapshot:
            hit = snapshot[key]
            self._touch_used(key)
            return {
                "matched_key": key,
                "commands": list(hit["commands"]),
                "summary": str(hit.get("summary") or "Done."),
                "swapped_app": None,
                "user_defined": bool(hit.get("user_defined")),
            }

        if _DEICTIC_RE.search(key):
            return None
        want_gist = normalize_gist(utterance)
        if not want_gist:
            return None
        sorted_want = sorted(want_gist)

        for k, entry in snapshot.items():
            if sorted(normalize_gist(k)) == sorted_want:
                self._touch_used(k)
                return {
                    "matched_key": k,
                    "commands": list(entry["commands"]),
                    "summary": str(entry.get("summary") or "Done."),
                    "swapped_app": None,
                    "user_defined": bool(entry.get("user_defined")),
                }

        new_slot = _extract_app_slot(want_gist)
        if new_slot is not None:
            new_pattern, new_app = new_slot
            sorted_new_pattern = sorted(new_pattern)
            for k, entry in snapshot.items():
                old_gist = normalize_gist(k)
                if len(old_gist) != len(want_gist):
                    continue
                old_slot = _extract_app_slot(old_gist)
                if old_slot is None:
                    continue
                old_pattern, old_app = old_slot
                if old_app == new_app or sorted(old_pattern) != sorted_new_pattern:
                    continue
                swapped_cmds = _swap_app_in_commands(list(entry["commands"]), old_app, new_app)
                if swapped_cmds:
                    summary = re.sub(
                        rf"\b{re.escape(old_app)}\b",
                        new_app,
                        str(entry.get("summary") or "Done."),
                        flags=re.IGNORECASE,
                    )
                    self._touch_used(k)
                    return {
                        "matched_key": k,
                        "commands": swapped_cmds,
                        "summary": summary,
                        "swapped_app": (old_app, new_app),
                        "user_defined": bool(entry.get("user_defined")),
                    }
        return None

    def _touch_used(self, key: str) -> None:
        today = time.strftime("%Y-%m-%d")
        changed = False
        with self._lock:
            if key in self._entries and self._entries[key].get("used") != today:
                self._entries[key]["used"] = today
                changed = True
        if changed:
            self._save()

    def list_trigger_names(self, limit: int = 15) -> List[str]:
        with self._lock:
            items = sorted(
                self._entries.values(),
                key=lambda e: (1 if e.get("user_defined") else 0, str(e.get("used", ""))),
                reverse=True,
            )
            return [str(e.get("trigger") or "").strip() for e in items[:limit] if e.get("trigger")]

    def list_entries(self) -> List[Dict[str, Any]]:
        with self._lock:
            items = sorted(
                self._entries.items(),
                key=lambda kv: (1 if kv[1].get("user_defined") else 0, str(kv[1].get("used", ""))),
                reverse=True,
            )
            return [
                {
                    "key": k,
                    "trigger": str(v.get("trigger") or k),
                    "commands": list(v.get("commands") or []),
                    "summary": str(v.get("summary") or ""),
                    "user_defined": bool(v.get("user_defined")),
                    "used": str(v.get("used") or ""),
                    "at": str(v.get("at") or ""),
                }
                for k, v in items
            ]


_store: Optional[LearnedShortcutsStore] = None


def get_learned_shortcuts() -> LearnedShortcutsStore:
    global _store
    if _store is None:
        _store = LearnedShortcutsStore()
    return _store
