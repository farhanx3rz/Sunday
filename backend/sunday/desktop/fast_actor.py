"""Ultra-fast local screen vision, wake-word parsing, and direct Win32/UIA tap & navigation engine."""

from __future__ import annotations

import asyncio
import base64
import ctypes
from difflib import SequenceMatcher
import io
import os
import queue
import re
import sys
import threading
import time
from typing import Any, Dict, List, Optional, Tuple
import webbrowser
import logging
logger = logging.getLogger(__name__)


def _enable_dpi_awareness() -> None:
    """Opt into Windows Per-Monitor-V2 DPI awareness so UIA & Win32 coordinates never mismatch."""
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            try:
                ctypes.windll.user32.SetProcessDPIAware()
            except Exception as exc:
                logger.debug("Ignored error in _enable_dpi_awareness: %s", exc)


_enable_dpi_awareness()


_WAKE_PREFIX_RE = re.compile(
    r"^\s*(?:(?:hey|ok|okay|yo|hi)\s+)?(?:sunday|sundy|sundae|sun\s+day)\b[\s,.:;!?-]*(.*)$"
    r"|^\s*(?:(?:hey|ok|okay|yo|hi)\s+)?someday[\s,.:;!?-]*()$",
    re.IGNORECASE | re.DOTALL,
)
_WAKE_ANYWHERE_RE = re.compile(r"\b(?:sunday|sundy|sundae|sun\s+day)\b", re.IGNORECASE)
_GREETING_VOCATIVE_RE = re.compile(r"^\s*(?:hey|ok|okay|yo|hi)\s+(?:sunday|sundy|sundae|sun\s+day)\b", re.IGNORECASE)
_INCIDENTAL_SUNDAY_RE = re.compile(
    r"(?:"
    r"\b(?:on|last|next|this|every|by|until|before|after|since|from|see\s+you(?:\s+on)?|born\s+on|open\s+on|closed\s+on|coming)\s+"
    r"(?:this\s+|next\s+|last\s+)?(?:sunday|sundy|sundae)\b"
    r"|^\s*sunday\s+(?:morning|afternoon|evening|night|service|school|brunch|dinner|football|paper|schedule)\b"
    r"|^\s*sunday\s+(?:is|was|will\s+be|sounds|looks|feels)\s+(?:a\s+|the\s+|my\s+|always|usually|great|good|bad|busy|free|fun|soon)"
    r")",
    re.IGNORECASE,
)
_INTERRUPT_CANCEL_RE = re.compile(
    r"^(?:(?:hey\s+)?(?:sunday|sundy|sundae)\s*[,.:;!?-]?\s*)?"
    r"(?:stop(?:\s+(?:talking|speaking|reading|playing|listening|now|it|everything|that|this|sunday))?|"
    r"cancel(?:\s+(?:that|it|this|everything|task|action))?|abort(?:\s+(?:that|it|task))?|"
    r"hold\s+on|wait(?:\s+a\s+second)?|be\s+quiet|shut\s+up|quiet|hush)[.!?]*$",
    re.IGNORECASE,
)
_APPROVAL_YES_RE = re.compile(
    r"^(?:(?:hey\s+)?(?:sunday|sundy|sundae)\s*[,.:;!?-]?\s*)?"
    r"(?:yes(?:\s+(?:please|go\s+ahead|do\s+it|proceed|confirm|approve(?:d)?))?|"
    r"(?:please\s+)?(?:approve|approved|confirm|confirmed|go\s+ahead|proceed|do\s+it))[.!?]*$",
    re.IGNORECASE,
)
_APPROVAL_NO_RE = re.compile(
    r"^(?:(?:hey\s+)?(?:sunday|sundy|sundae)\s*[,.:;!?-]?\s*)?"
    r"(?:no(?:(?:,\s*|\s+)(?:thanks|way|cancel(?:\s+(?:that|it|this))?|stop|don'?t(?:\s+do\s+(?:it|that))?))?|"
    r"reject|deny|don'?t(?:\s+do\s+(?:it|that))?|do\s+not(?:\s+do\s+(?:it|that))?|"
    r"cancel(?:\s+(?:that|it|this|approval))?|abort|never\s*mind)[.!?]*$",
    re.IGNORECASE,
)
_OPEN_APP_PATTERNS = (
    re.compile(r"\b(?:open|show|bring\s+up|launch|maximize)\s+(?:the\s+)?(?:sunday\s+)?(?:app|window|dashboard|interface|ui)\b", re.IGNORECASE),
    re.compile(r"^\s*(?:open|show)\s+sunday\s*[.!?]*$", re.IGNORECASE),
)
_DISMISS_PATTERNS = (
    re.compile(
        r"\b(?:"
        r"go\s+to\s+sleep|sleep|dismiss|hide\s+(?:yourself|the\s+orb|orb|visualizer)|"
        r"never\s*mind|stop\s+listening|minimize\s+(?:yourself|the\s+orb|orb|sunday)|"
        r"you\s+(?:can|may)\s+go(?:\s+now)?|go\s+away|leave\s+(?:me\s+alone|now)|"
        r"disappear|vanish|that(?:'s|\s+is)\s+all|all\s+done|stand\s+by"
        r")\b",
        re.IGNORECASE,
    ),
    re.compile(r"^\s*(?:minimize|bye|goodbye|see\s+you(?:\s+later)?)(?:\s+sunday)?\s*[.!?]*$", re.IGNORECASE),
)
_MODE_SWITCH_AUTO_RE = re.compile(
    r"\b(?:switch|set|change|put)\s+(?:(?:sunday|this|mode|it)\s+)?to\s+auto\s*(?:mode)?\b|"
    r"\b(?:use|enable|activate|go\s+to|choose)\s+auto\s*(?:mode)?\b|^\s*auto\s+mode\s*[.!?]*$",
    re.IGNORECASE,
)
_MODE_SWITCH_ONLINE_RE = re.compile(
    r"\b(?:switch|set|change|put)\s+(?:(?:sunday|this|mode|it)\s+)?to\s+online\s*(?:mode)?\b|"
    r"\b(?:use|enable|activate|go\s+to|choose)\s+online\s*(?:mode)?\b|^\s*online\s+mode\s*[.!?]*$",
    re.IGNORECASE,
)
_MODE_SWITCH_LOCAL_RE = re.compile(
    r"\b(?:switch|set|change|put)\s+(?:(?:sunday|this|mode|it)\s+)?to\s+local\s*(?:mode)?\b|"
    r"\b(?:stay\s+in|keep|use|choose)\s+local\s*(?:mode)?\b|^\s*local\s+mode\s*[.!?]*$",
    re.IGNORECASE,
)
_ONLINE_REQUIRED_RE = re.compile(
    r"\b(?:"
    r"find\s+(?:a\s+|me\s+)?youtube\s+video|search\s+youtube|youtube\s+search|"
    r"search\s+(?:the\s+)?web|web\s+search|look\s+up\s+online|search\s+online|"
    r"google\s+(?:this|that|for)|browse\s+(?:the\s+)?web|"
    r"latest\s+news|current\s+(?:price|weather|stock|score)|weather\s+in|"
    r"research\s+online|use\s+(?:frontier|cloud|grok|gemini|deepseek)"
    r")\b",
    re.IGNORECASE,
)

_MOUSEEVENTF_LEFTDOWN = 0x0002
_MOUSEEVENTF_LEFTUP = 0x0004
_MOUSEEVENTF_RIGHTDOWN = 0x0008
_MOUSEEVENTF_RIGHTUP = 0x0010
_MOUSEEVENTF_MIDDLEDOWN = 0x0020
_MOUSEEVENTF_MIDDLEUP = 0x0040
_MOUSEEVENTF_WHEEL = 0x0800
_MOUSEEVENTF_HWHEEL = 0x01000
_KEYEVENTF_KEYUP = 0x0002

_SW_RESTORE = 9
_SW_MINIMIZE = 6
_SW_MAXIMIZE = 3
_WM_CLOSE = 0x0010
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

_SKIP_WINDOW_TITLES = frozenset({
    "sunday orb",
    "sunday notch",
    "sunday canvas",
    "sunday arc dock",
    "sunday point ring",
    "program manager",
    "windows input experience",
    "microsoft text input application",
    "settings",
})
_SKIP_WINDOW_CLASSES = frozenset({
    "Shell_TrayWnd",
    "SecondaryTrayWnd",
    "NotifyIconOverflowWindow",
    "Progman",
    "WorkerW",
    "Windows.UI.Core.CoreWindow",
})

_KNOWN_WEB_URLS: Dict[str, str] = {
    "youtube": "https://www.youtube.com",
    "whatsapp": "https://web.whatsapp.com",
    "whatsapp web": "https://web.whatsapp.com",
    "gmail": "https://mail.google.com",
    "google": "https://www.google.com",
    "github": "https://github.com",
    "chatgpt": "https://chatgpt.com",
    "claude": "https://claude.ai",
    "reddit": "https://www.reddit.com",
    "twitter": "https://x.com",
    "x": "https://x.com",
    "instagram": "https://www.instagram.com",
    "linkedin": "https://www.linkedin.com",
    "facebook": "https://www.facebook.com",
    "netflix": "https://www.netflix.com",
    "amazon": "https://www.amazon.com",
    "wikipedia": "https://en.wikipedia.org",
    "stackoverflow": "https://stackoverflow.com",
    "stack overflow": "https://stackoverflow.com",
    "notion": "https://www.notion.so",
    "figma": "https://www.figma.com",
    "discord": "https://discord.com",
    "twitch": "https://www.twitch.tv",
    "bing": "https://www.bing.com",
    "duckduckgo": "https://duckduckgo.com",
    "maps": "https://maps.google.com",
    "google maps": "https://maps.google.com",
    "drive": "https://drive.google.com",
    "google drive": "https://drive.google.com",
    "docs": "https://docs.google.com",
    "google docs": "https://docs.google.com",
    "calendar": "https://calendar.google.com",
    "google calendar": "https://calendar.google.com",
    "bbc": "https://www.bbc.com",
    "cnn": "https://www.cnn.com",
    "hacker news": "https://news.ycombinator.com",
    "arxiv": "https://arxiv.org",
    "huggingface": "https://huggingface.co",
    "hugging face": "https://huggingface.co",
    "perplexity": "https://www.perplexity.ai",
}

_KNOWN_APP_EXES: Dict[str, List[str]] = {
    "brave": [
        "brave.exe",
        r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe",
        r"C:\Program Files (x86)\BraveSoftware\Brave-Browser\Application\brave.exe",
        r"%LOCALAPPDATA%\BraveSoftware\Brave-Browser\Application\brave.exe",
    ],
    "brave browser": [
        "brave.exe",
        r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe",
        r"C:\Program Files (x86)\BraveSoftware\Brave-Browser\Application\brave.exe",
        r"%LOCALAPPDATA%\BraveSoftware\Brave-Browser\Application\brave.exe",
    ],
    "chrome": [
        "chrome.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    ],
    "google chrome": [
        "chrome.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    ],
    "edge": [
        "msedge.exe",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    ],
    "microsoft edge": [
        "msedge.exe",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    ],
    "notepad": ["notepad.exe"],
    "calculator": ["calc.exe"],
    "calc": ["calc.exe"],
    "explorer": ["explorer.exe"],
    "file explorer": ["explorer.exe"],
    "terminal": ["wt.exe", "cmd.exe"],
    "windows terminal": ["wt.exe"],
    "cmd": ["cmd.exe"],
    "command prompt": ["cmd.exe"],
    "powershell": ["powershell.exe"],
    "windows powershell": ["powershell.exe"],
    "paint": ["mspaint.exe"],
    "vscode": ["code.cmd", "Code.exe"],
    "vs code": ["code.cmd", "Code.exe"],
    "antigravity": [
        "Antigravity.exe",
        r"%LOCALAPPDATA%\Programs\Antigravity\Antigravity.exe",
    ],
    "antigravity ide": [
        "Antigravity.exe",
        r"%LOCALAPPDATA%\Programs\Antigravity\Antigravity.exe",
    ],
    "task manager": ["taskmgr.exe"],
    "control panel": ["control.exe"],
    "device manager": ["devmgmt.msc"],
    "snipping tool": ["SnippingTool.exe"],
    "registry editor": ["regedit.exe"],
    "regedit": ["regedit.exe"],
    "disk management": ["diskmgmt.msc"],
    "system information": ["msinfo32.exe"],
    "resource monitor": ["resmon.exe"],
    "disk cleanup": ["cleanmgr.exe"],
    "character map": ["charmap.exe"],
    "word": ["WINWORD.EXE"],
    "microsoft word": ["WINWORD.EXE"],
    "excel": ["EXCEL.EXE"],
    "microsoft excel": ["EXCEL.EXE"],
    "powerpoint": ["POWERPNT.EXE"],
    "vlc": ["vlc.exe", r"C:\Program Files\VideoLAN\VLC\vlc.exe"],
    "obs": ["obs64.exe", r"C:\Program Files\obs-studio\bin\64bit\obs64.exe"],
    "steam": ["steam.exe", r"C:\Program Files (x86)\Steam\steam.exe"],
    "discord": ["Discord.exe", r"%LOCALAPPDATA%\Discord\Update.exe"],
    "slack": ["slack.exe", r"%LOCALAPPDATA%\slack\slack.exe"],
    "telegram": ["Telegram.exe", r"%APPDATA%\Telegram Desktop\Telegram.exe"],
    "firefox": ["firefox.exe", r"C:\Program Files\Mozilla Firefox\firefox.exe"],
    "notepad++": ["notepad++.exe", r"C:\Program Files\Notepad++\notepad++.exe"],
}

_WINDOWS_SETTINGS_URIS: Dict[str, str] = {
    "windows settings": "ms-settings:",
    "system settings": "ms-settings:",
    "pc settings": "ms-settings:",
    "wifi": "ms-settings:network-wifi",
    "wi-fi": "ms-settings:network-wifi",
    "wifi settings": "ms-settings:network-wifi",
    "wi-fi settings": "ms-settings:network-wifi",
    "network settings": "ms-settings:network-status",
    "bluetooth": "ms-settings:bluetooth",
    "bluetooth settings": "ms-settings:bluetooth",
    "display settings": "ms-settings:display",
    "sound settings": "ms-settings:sound",
    "audio settings": "ms-settings:sound",
    "battery settings": "ms-settings:batterysaver",
    "power settings": "ms-settings:powersleep",
    "apps settings": "ms-settings:appsfeatures",
    "installed apps": "ms-settings:appsfeatures",
    "windows update": "ms-settings:windowsupdate",
    "update settings": "ms-settings:windowsupdate",
    "privacy settings": "ms-settings:privacy",
    "storage settings": "ms-settings:storagesense",
    "notification settings": "ms-settings:notifications",
    "notifications settings": "ms-settings:notifications",
    "default apps": "ms-settings:defaultapps",
}

_VK_CONTROL = 0x11
_VK_MENU = 0x12  # Alt
_VK_SHIFT = 0x10
_VK_TAB = 0x09
_VK_RETURN = 0x0D
_VK_ESCAPE = 0x1B
_VK_PRIOR = 0x21
_VK_NEXT = 0x22
_VK_END = 0x23
_VK_HOME = 0x24
_VK_LEFT = 0x25
_VK_UP = 0x26
_VK_RIGHT = 0x27
_VK_DOWN = 0x28
_VK_DELETE = 0x2E
_VK_0 = 0x30
_VK_A = 0x41
_VK_B = 0x42
_VK_C = 0x43
_VK_D = 0x44
_VK_F = 0x46
_VK_G = 0x47
_VK_H = 0x48
_VK_I = 0x49
_VK_J = 0x4A
_VK_L = 0x4C
_VK_N = 0x4E
_VK_O = 0x4F
_VK_P = 0x50
_VK_R = 0x52
_VK_S = 0x53
_VK_T = 0x54
_VK_U = 0x55
_VK_V = 0x56
_VK_W = 0x57
_VK_X = 0x58
_VK_Y = 0x59
_VK_Z = 0x5A
_VK_LWIN = 0x5B
_VK_F11 = 0x7A
_VK_VOLUME_MUTE = 0xAD
_VK_VOLUME_DOWN = 0xAE
_VK_VOLUME_UP = 0xAF
_VK_MEDIA_NEXT_TRACK = 0xB0
_VK_MEDIA_PREV_TRACK = 0xB1
_VK_MEDIA_PLAY_PAUSE = 0xB3
_VK_OEM_PLUS = 0xBB
_VK_OEM_COMMA = 0xBC
_VK_OEM_MINUS = 0xBD

_ORDINAL_TAB_INDEX: Dict[str, int] = {
    "first": 1, "1st": 1, "one": 1, "1": 1,
    "second": 2, "2nd": 2, "two": 2, "2": 2,
    "third": 3, "3rd": 3, "three": 3, "3": 3,
    "fourth": 4, "4th": 4, "four": 4, "4": 4,
    "fifth": 5, "5th": 5, "five": 5, "5": 5,
    "sixth": 6, "6th": 6, "six": 6, "6": 6,
    "seventh": 7, "7th": 7, "seven": 7, "7": 7,
    "eighth": 8, "8th": 8, "eight": 8, "8": 8,
    "ninth": 9, "9th": 9, "nine": 9, "9": 9,
    "last": -1,
}

_CANNED_ECHO_PHRASES = (
    "right at your service",
    "at your service sir",
    "standing by sir",
    "staying in the background",
    "please sign in to sunday",
    "opening sunday",
)


def parse_wake_utterance(transcript: str) -> Dict[str, Any]:
    """Parse wake word 'Sunday', remaining command, incidental mentions, interrupts, and approvals."""
    raw = (transcript or "").strip()
    has_greeting = bool(_GREETING_VOCATIVE_RE.match(raw))
    m = _WAKE_PREFIX_RE.match(raw)
    incidental_mention = False

    if m:
        if not has_greeting and _INCIDENTAL_SUNDAY_RE.search(raw):
            wake_detected = False
            command = ""
            incidental_mention = True
        else:
            wake_detected = True
            command = (m.group(1) if m.group(1) is not None else (m.group(2) or "")).strip()
    else:
        anywhere = bool(_WAKE_ANYWHERE_RE.search(raw))
        if anywhere and not has_greeting and _INCIDENTAL_SUNDAY_RE.search(raw):
            wake_detected = False
            command = ""
            incidental_mention = True
        else:
            wake_detected = anywhere
            command = raw

    open_app_explicit = any(pat.search(command or raw) for pat in _OPEN_APP_PATTERNS)
    dismiss_explicit = (not open_app_explicit) and any(pat.search(command or raw) for pat in _DISMISS_PATTERNS)
    target_text = command or raw
    interrupt_explicit = bool(_INTERRUPT_CANCEL_RE.match(raw) or (command and _INTERRUPT_CANCEL_RE.match(command)))
    approval_response: Optional[str] = None
    if _APPROVAL_YES_RE.match(raw) or (command and _APPROVAL_YES_RE.match(command)):
        approval_response = "approve"
    elif _APPROVAL_NO_RE.match(raw) or (command and _APPROVAL_NO_RE.match(command)):
        approval_response = "reject"

    switch_mode: Optional[str] = None
    if _MODE_SWITCH_AUTO_RE.search(target_text):
        switch_mode = "auto"
    elif _MODE_SWITCH_ONLINE_RE.search(target_text):
        switch_mode = "online"
    elif _MODE_SWITCH_LOCAL_RE.search(target_text):
        switch_mode = "local"

    return {
        "wake_detected": wake_detected,
        "command": command,
        "incidental_mention": incidental_mention,
        "open_app_explicit": open_app_explicit,
        "dismiss_explicit": dismiss_explicit,
        "interrupt_explicit": interrupt_explicit,
        "approval_response": approval_response,
        "switch_mode": switch_mode,
    }


def requires_online_or_auto_mode(command: str) -> bool:
    """Return True when a command needs online search/tools or frontier cloud APIs."""
    return bool(_ONLINE_REQUIRED_RE.search((command or "").strip()))


def get_windows_autostart_enabled(app_name: str = "Sunday") -> bool:
    """Return True if Sunday is configured to launch on Windows startup."""
    if sys.platform != "win32":
        return False
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run", 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, app_name)
            return bool(str(val).strip())
    except Exception:
        return False


def set_windows_autostart_registry(enabled: bool, command_line: Optional[str] = None, app_name: str = "Sunday") -> bool:
    """Enable or disable HKCU Run autostart entry for Sunday background mode on Windows."""
    if sys.platform != "win32":
        return False
    import winreg

    run_path = r"Software\Microsoft\Windows\CurrentVersion\Run"
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, run_path) as key:
        if enabled:
            cmd = (command_line or "").strip()
            if not cmd:
                exe = sys.executable
                cmd = f'"{exe}" -m sunday.desktop.fast_actor --background'
            winreg.SetValueEx(key, app_name, 0, winreg.REG_SZ, cmd)
            return True
        try:
            winreg.DeleteValue(key, app_name)
        except FileNotFoundError:
            pass
        return False


def _get_window_process_name(hwnd: int) -> str:
    if sys.platform != "win32" or not hwnd:
        return ""
    try:
        import ctypes.wintypes as wt

        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        pid = wt.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if not pid.value:
            return ""
        h_proc = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid.value))
        if not h_proc:
            return ""
        try:
            size = wt.DWORD(512)
            buf = ctypes.create_unicode_buffer(512)
            if kernel32.QueryFullProcessImageNameW(h_proc, 0, buf, ctypes.byref(size)):
                return os.path.basename(buf.value or "")
        finally:
            kernel32.CloseHandle(h_proc)
    except Exception as exc:
        logger.debug("Ignored error in _get_window_process_name: %s", exc)
    return ""


def _get_window_class_name(hwnd: int) -> str:
    if sys.platform != "win32" or not hwnd:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(128)
        ctypes.windll.user32.GetClassNameW(hwnd, buf, 128)
        return (buf.value or "").strip()
    except Exception:
        return ""


def _get_window_rect(hwnd: int) -> Optional[List[int]]:
    if sys.platform != "win32" or not hwnd:
        return None
    try:
        class _RECT(ctypes.Structure):
            _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long), ("right", ctypes.c_long), ("bottom", ctypes.c_long)]

        rc = _RECT()
        if ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(rc)):
            if rc.right > rc.left and rc.bottom > rc.top:
                return [int(rc.left), int(rc.top), int(rc.right), int(rc.bottom)]
    except Exception as exc:
        logger.debug("Ignored error in _get_window_rect: %s", exc)
    return None


def _friendly_app_name(process_name: str, title: str, class_name: str = "") -> str:
    p = (process_name or "").lower()
    t = (title or "").lower()
    if p == "brave.exe" or " - brave" in t:
        return "Brave Browser"
    if p == "chrome.exe" or " - google chrome" in t:
        return "Google Chrome"
    if p == "msedge.exe" or " - microsoft edge" in t:
        return "Microsoft Edge"
    if p == "firefox.exe":
        return "Firefox"
    if p == "antigravity.exe" or "antigravity" in t:
        return "Antigravity IDE"
    if p == "code.exe" or "visual studio code" in t:
        return "VS Code"
    if class_name == "CabinetWClass" or p == "explorer.exe" or "file explorer" in t:
        return "File Explorer"
    if p == "sunday.exe":
        return "Sunday Desktop"
    if p:
        return os.path.splitext(process_name)[0]
    return title or "Desktop"


def _enumerate_visible_windows() -> List[Dict[str, Any]]:
    if sys.platform != "win32":
        return []
    user32 = ctypes.windll.user32
    windows: List[Dict[str, Any]] = []

    class _RECT(ctypes.Structure):
        _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long), ("right", ctypes.c_long), ("bottom", ctypes.c_long)]

    enum_proc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

    def _cb(hwnd: int, _lp: int) -> bool:
        try:
            if not user32.IsWindowVisible(hwnd):
                return True
            cls = _get_window_class_name(hwnd)
            if cls in _SKIP_WINDOW_CLASSES:
                return True
            length = int(user32.GetWindowTextLengthW(hwnd) or 0)
            if length <= 0:
                return True
            buf = ctypes.create_unicode_buffer(min(512, length + 1))
            user32.GetWindowTextW(hwnd, buf, len(buf))
            title = (buf.value or "").strip()
            if not title or title.lower() in _SKIP_WINDOW_TITLES:
                return True
            is_minimized = bool(user32.IsIconic(hwnd))
            rc = _RECT()
            rect_list: Optional[List[int]] = None
            if user32.GetWindowRect(hwnd, ctypes.byref(rc)):
                if not is_minimized and ((rc.right - rc.left) < 80 or (rc.bottom - rc.top) < 60):
                    return True
                if not is_minimized:
                    rect_list = [int(rc.left), int(rc.top), int(rc.right), int(rc.bottom)]
            proc_name = _get_window_process_name(hwnd)
            windows.append({
                "hwnd": int(hwnd),
                "title": title,
                "process_name": proc_name,
                "class_name": cls,
                "app_name": _friendly_app_name(proc_name, title, cls),
                "minimized": is_minimized,
                "rect": rect_list,
            })
        except Exception as exc:
            logger.debug("Ignored error in _cb: %s", exc)
        return True

    try:
        user32.EnumWindows(enum_proc(_cb), 0)
    except Exception as exc:
        logger.debug("Ignored error in _enumerate_visible_windows: %s", exc)
    return windows


def _foreground_window_meta(*, include_windows: bool = False) -> Dict[str, Any]:
    if sys.platform != "win32":
        return {
            "hwnd": 0,
            "title": "",
            "process_name": "",
            "class_name": "",
            "app_name": "",
            "window_rect": None,
            "screen_width": 1920,
            "screen_height": 1080,
            "cursor": [0, 0],
            "visible_windows": [] if include_windows else None,
        }
    user32 = ctypes.windll.user32
    hwnd = int(user32.GetForegroundWindow() or 0)
    buf = ctypes.create_unicode_buffer(512)
    if hwnd:
        user32.GetWindowTextW(hwnd, buf, 512)
    title = (buf.value or "").strip()
    cls = _get_window_class_name(hwnd) if hwnd else ""
    visible_windows: Optional[List[Dict[str, Any]]] = None
    needs_fallback = hwnd != 0 and (
        not title or title.lower() in _SKIP_WINDOW_TITLES or cls in _SKIP_WINDOW_CLASSES
    )
    if include_windows or (needs_fallback and title.lower() in _SKIP_WINDOW_TITLES):
        visible_windows = _enumerate_visible_windows()
        if needs_fallback and visible_windows:
            for w in visible_windows:
                if not w["minimized"]:
                    hwnd = int(w["hwnd"])
                    title = w["title"]
                    cls = w.get("class_name", "")
                    break

    proc_name = _get_window_process_name(hwnd)
    app_name = _friendly_app_name(proc_name, title, cls)
    win_rect = None if user32.IsIconic(hwnd) else _get_window_rect(hwnd)

    class _POINT(ctypes.Structure):
        _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

    pt = _POINT()
    user32.GetCursorPos(ctypes.byref(pt))
    sw = int(user32.GetSystemMetrics(0) or 1920)
    sh = int(user32.GetSystemMetrics(1) or 1080)
    return {
        "hwnd": hwnd,
        "title": title,
        "process_name": proc_name,
        "class_name": cls,
        "app_name": app_name,
        "window_rect": win_rect,
        "screen_width": sw,
        "screen_height": sh,
        "cursor": [int(pt.x), int(pt.y)],
        "visible_windows": visible_windows[:64] if visible_windows is not None else None,
    }


def _get_visible_windows(meta: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Lazily enumerate visible top-level windows only for commands that inspect background windows."""
    wins = meta.get("visible_windows")
    if wins is None:
        wins = _enumerate_visible_windows()[:64]
        meta["visible_windows"] = wins
    return wins


def _filter_valid_uia_controls(
    controls: List[Dict[str, Any]],
    window_rect: Optional[List[int]] = None,
) -> List[Dict[str, Any]]:
    """Filter out offscreen, disabled, zero-size, or out-of-window ghost UIA nodes."""
    valid: List[Dict[str, Any]] = []
    for ctrl in controls:
        if ctrl.get("offscreen") is True or ctrl.get("enabled") is False:
            continue
        rect = ctrl.get("rect")
        center = ctrl.get("center") or [0, 0]
        cx, cy = int(center[0]), int(center[1])
        if cx <= 0 and cy <= 0:
            continue
        if isinstance(rect, (list, tuple)) and len(rect) == 4:
            left, top, right, bottom = int(rect[0]), int(rect[1]), int(rect[2]), int(rect[3])
            if right <= left or bottom <= top:
                continue
        if window_rect and len(window_rect) == 4:
            wl, wt, wr, wb = int(window_rect[0]), int(window_rect[1]), int(window_rect[2]), int(window_rect[3])
            if cx < wl - 8 or cx > wr + 8 or cy < wt - 8 or cy > wb + 8:
                continue
        valid.append(ctrl)
    return valid


def _collect_foreground_uia_controls(hwnd: int, limit: int = 250) -> List[Dict[str, Any]]:
    if sys.platform != "win32" or not hwnd:
        return []
    win_rect = _get_window_rect(hwnd)
    try:
        from sunday import native_bridge

        native_res = native_bridge.collect_uia_snapshot(
            int(hwnd),
            max_controls=limit,
            max_tabs=0,
            win_rect=win_rect,
            tabs_only=False,
        )
        if native_res is not None:
            return list(native_res.get("controls") or [])[:limit]
    except Exception as exc:
        logger.debug("Ignored error in _collect_foreground_uia_controls: %s", exc)
    controls: List[Dict[str, Any]] = []
    try:
        from pywinauto.uia_defines import IUIA

        iuia = IUIA().iuia
        u_mod = IUIA().ui_automation_client
        type_map = {
            int(u_mod.UIA_ButtonControlTypeId): "Button",
            int(u_mod.UIA_HyperlinkControlTypeId): "Hyperlink",
            int(u_mod.UIA_TabItemControlTypeId): "TabItem",
            int(u_mod.UIA_MenuItemControlTypeId): "MenuItem",
            int(u_mod.UIA_EditControlTypeId): "Edit",
            int(u_mod.UIA_ListItemControlTypeId): "ListItem",
            int(u_mod.UIA_CheckBoxControlTypeId): "CheckBox",
            int(u_mod.UIA_RadioButtonControlTypeId): "RadioButton",
            int(u_mod.UIA_ComboBoxControlTypeId): "ComboBox",
            int(u_mod.UIA_TreeItemControlTypeId): "TreeItem",
            int(u_mod.UIA_SplitButtonControlTypeId): "SplitButton",
            int(u_mod.UIA_DocumentControlTypeId): "Document",
        }
        cond = None
        for cid in type_map:
            c = iuia.CreatePropertyCondition(u_mod.UIA_ControlTypePropertyId, cid)
            cond = c if cond is None else iuia.CreateOrCondition(cond, c)

        cr = iuia.CreateCacheRequest()
        cr.AddProperty(u_mod.UIA_NamePropertyId)
        cr.AddProperty(u_mod.UIA_ControlTypePropertyId)
        cr.AddProperty(u_mod.UIA_BoundingRectanglePropertyId)
        cr.AddProperty(u_mod.UIA_IsOffscreenPropertyId)
        cr.AddProperty(u_mod.UIA_IsEnabledPropertyId)
        cr.AddProperty(u_mod.UIA_AutomationIdPropertyId)

        root_el = iuia.ElementFromHandle(hwnd)
        if root_el is not None and cond is not None:
            arr = root_el.FindAllBuildCache(u_mod.TreeScope_Descendants, cond, cr)
            count = int(arr.Length or 0)
            for idx in range(count):
                if len(controls) >= limit:
                    break
                try:
                    el = arr.GetElement(idx)
                    name = str(el.CachedName or "").strip()
                    if not name:
                        continue
                    ctype = type_map.get(int(el.CachedControlType or 0), "")
                    if not ctype:
                        continue
                    is_offscreen = bool(getattr(el, "CachedIsOffscreen", False))
                    is_enabled_raw = getattr(el, "CachedIsEnabled", True)
                    is_enabled = True if is_enabled_raw is None else bool(is_enabled_raw)
                    if is_offscreen or not is_enabled:
                        continue
                    rect = el.CachedBoundingRectangle
                    left, top, right, bottom = int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)
                    if right <= left or bottom <= top:
                        continue
                    cx = (left + right) // 2
                    cy = (top + bottom) // 2
                    if cx <= 0 and cy <= 0:
                        continue
                    if win_rect and (cx < win_rect[0] - 8 or cx > win_rect[2] + 8 or cy < win_rect[1] - 8 or cy > win_rect[3] + 8):
                        continue
                    auto_id = str(getattr(el, "CachedAutomationId", "") or "").strip()[:80]
                    controls.append({
                        "name": name[:120],
                        "control_type": ctype,
                        "center": [cx, cy],
                        "rect": [left, top, right, bottom],
                        "offscreen": False,
                        "enabled": True,
                        "automation_id": auto_id,
                    })
                except Exception:
                    continue
            if controls:
                return controls
    except Exception as exc:
        logger.debug("Ignored error in _collect_foreground_uia_controls: %s", exc)

    try:
        from pywinauto import Desktop

        win = Desktop(backend="uia").window(handle=hwnd)
        for ctrl in win.descendants():
            if len(controls) >= limit:
                break
            try:
                info = ctrl.element_info
                ctype = str(getattr(info, "control_type", "") or "")
                if ctype not in {
                    "Button",
                    "Hyperlink",
                    "TabItem",
                    "MenuItem",
                    "Edit",
                    "ListItem",
                    "CheckBox",
                    "RadioButton",
                    "ComboBox",
                    "TreeItem",
                    "SplitButton",
                }:
                    continue
                if hasattr(info, "enabled") and info.enabled is False:
                    continue
                name = str(getattr(info, "name", "") or "").strip()
                if not name:
                    continue
                rect = info.rectangle
                cx = int((rect.left + rect.right) / 2)
                cy = int((rect.top + rect.bottom) / 2)
                if cx <= 0 and cy <= 0:
                    continue
                if win_rect and (cx < win_rect[0] - 8 or cx > win_rect[2] + 8 or cy < win_rect[1] - 8 or cy > win_rect[3] + 8):
                    continue
                controls.append({
                    "name": name[:120],
                    "control_type": ctype,
                    "center": [cx, cy],
                    "rect": [int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)],
                    "offscreen": False,
                    "enabled": True,
                    "automation_id": str(getattr(info, "automation_id", "") or "")[:80],
                })
            except Exception:
                continue
    except Exception as exc:
        logger.debug("Ignored error in _collect_foreground_uia_controls: %s", exc)
    return controls


def _collect_window_tabs(hwnd: int, limit: int = 40) -> List[Dict[str, Any]]:
    """Collect TabItem UIA controls sorted left-to-right so top browser/IDE tabs never get crowded out."""
    if sys.platform != "win32" or not hwnd:
        return []
    try:
        from sunday import native_bridge

        native_res = native_bridge.collect_uia_snapshot(
            int(hwnd),
            max_controls=0,
            max_tabs=limit,
            tabs_only=True,
        )
        if native_res is not None:
            return list(native_res.get("tabs") or [])[:limit]
    except Exception as exc:
        logger.debug("Ignored error in _collect_window_tabs: %s", exc)
    tabs: List[Dict[str, Any]] = []
    try:
        from pywinauto.uia_defines import IUIA

        iuia = IUIA().iuia
        u_mod = IUIA().ui_automation_client
        cond = iuia.CreatePropertyCondition(u_mod.UIA_ControlTypePropertyId, int(u_mod.UIA_TabItemControlTypeId))
        cr = iuia.CreateCacheRequest()
        cr.AddProperty(u_mod.UIA_NamePropertyId)
        cr.AddProperty(u_mod.UIA_BoundingRectanglePropertyId)
        root_el = iuia.ElementFromHandle(hwnd)
        if root_el is not None:
            arr = root_el.FindAllBuildCache(u_mod.TreeScope_Descendants, cond, cr)
            count = int(arr.Length or 0)
            for idx in range(count):
                if len(tabs) >= limit:
                    break
                try:
                    el = arr.GetElement(idx)
                    name = str(el.CachedName or "").strip()
                    if not name:
                        continue
                    rect = el.CachedBoundingRectangle
                    left, top, right, bottom = int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)
                    if right <= left or bottom <= top:
                        continue
                    cx = (left + right) // 2
                    cy = (top + bottom) // 2
                    if cx <= 0 and cy <= 0:
                        continue
                    tabs.append({
                        "name": name[:120],
                        "control_type": "TabItem",
                        "center": [cx, cy],
                        "rect": [left, top, right, bottom],
                    })
                except Exception:
                    continue
    except Exception as exc:
        logger.debug("Ignored error in _collect_window_tabs: %s", exc)
    tabs.sort(key=lambda t: (t["rect"][1] // 40, t["rect"][0]))
    return tabs


_DEFAULT_COLLECT_FOREGROUND_UIA_CONTROLS = _collect_foreground_uia_controls
_DEFAULT_COLLECT_WINDOW_TABS = _collect_window_tabs


def _get_monitor_rect_for_point_win32(x: int, y: int) -> Optional[Tuple[int, int, int, int]]:
    if sys.platform != "win32":
        return None
    try:
        import ctypes.wintypes as wt

        class _MONITORINFO(ctypes.Structure):
            _fields_ = [
                ("cbSize", wt.DWORD),
                ("rcMonitor", wt.RECT),
                ("rcWork", wt.RECT),
                ("dwFlags", wt.DWORD),
            ]

        user32 = ctypes.windll.user32
        pt = wt.POINT(int(x), int(y))
        hmon = user32.MonitorFromPoint(pt, 2)  # MONITOR_DEFAULTTONEAREST
        if not hmon:
            return None
        mi = _MONITORINFO()
        mi.cbSize = ctypes.sizeof(_MONITORINFO)
        if user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
            r = mi.rcMonitor
            return (int(r.left), int(r.top), int(r.right - r.left), int(r.bottom - r.top))
    except Exception as exc:
        logger.debug("Ignored error in _get_monitor_rect_for_point_win32: %s", exc)
    return None


def _dhash_from_pil_image(img: Any) -> Optional[int]:
    try:
        gray = img.convert("L").resize((9, 8))
        px = list(gray.get_flattened_data()) if hasattr(gray, "get_flattened_data") else list(gray.getdata())
        bits = 0
        idx = 0
        for row in range(8):
            row_off = row * 9
            for col in range(8):
                if px[row_off + col] > px[row_off + col + 1]:
                    bits |= 1 << idx
                idx += 1
        return bits
    except Exception:
        return None


def capture_fast_screen_context(
    *,
    include_screenshot_b64: bool = True,
    include_controls: bool = True,
    include_highlight: bool = False,
    include_screen_map: bool = False,
    capture_full_monitor: bool = True,
    max_width: int = 1920,
    prev_dhash: Optional[int] = None,
) -> Dict[str, Any]:
    """Capture active foreground window metadata, tabs/UIA targets, and cropped/full-monitor JPEG snapshot."""
    t0 = time.perf_counter()
    meta = _foreground_window_meta(include_windows=True)
    tabs: List[Dict[str, Any]] = []
    controls: List[Dict[str, Any]] = []
    if include_controls and meta["hwnd"]:
        used_single_pass = False
        if (
            _collect_foreground_uia_controls is _DEFAULT_COLLECT_FOREGROUND_UIA_CONTROLS
            and _collect_window_tabs is _DEFAULT_COLLECT_WINDOW_TABS
        ):
            try:
                from sunday import native_bridge

                snap = native_bridge.collect_uia_snapshot(
                    int(meta["hwnd"]),
                    max_controls=250,
                    max_tabs=40,
                    win_rect=meta.get("window_rect"),
                    tabs_only=False,
                )
                if snap is not None:
                    tabs = list(snap.get("tabs") or [])[:40]
                    controls = list(snap.get("controls") or [])[:250]
                    used_single_pass = True
            except Exception:
                used_single_pass = False
        if not used_single_pass:
            tabs = _collect_window_tabs(meta["hwnd"])
            controls = _collect_foreground_uia_controls(meta["hwnd"])
    if tabs:
        seen_tabs = {(c["name"], tuple(c["center"])) for c in controls if c.get("control_type") == "TabItem"}
        extra_tabs = [t for t in tabs if (t["name"], tuple(t["center"])) not in seen_tabs]
        if extra_tabs:
            controls = extra_tabs + controls
    screenshot_b64: Optional[str] = None
    computed_dhash: Optional[int] = None
    mon_l = 0
    mon_t = 0
    mon_w = int(meta["screen_width"] or 1920)
    mon_h = int(meta["screen_height"] or 1080)
    img_w = mon_w
    img_h = mon_h
    crop_origin = [0, 0]
    if include_screenshot_b64:
        win_rect = meta.get("window_rect")
        ref_pt = meta.get("cursor") or [0, 0]
        if isinstance(win_rect, list) and len(win_rect) == 4:
            ref_pt = [(int(win_rect[0]) + int(win_rect[2])) // 2, (int(win_rect[1]) + int(win_rect[3])) // 2]

        used_native_cap = False
        win_mon = _get_monitor_rect_for_point_win32(int(ref_pt[0]), int(ref_pt[1]))
        if win_mon is not None and win_mon[2] > 0 and win_mon[3] > 0:
            mon_l, mon_t, mon_w, mon_h = win_mon
            mon_r = mon_l + mon_w
            mon_b = mon_t + mon_h
            reg_l, reg_t, reg_w, reg_h = mon_l, mon_t, mon_w, mon_h
            if not capture_full_monitor and isinstance(win_rect, list) and len(win_rect) == 4:
                wl = max(mon_l, int(win_rect[0]))
                wt = max(mon_t, int(win_rect[1]))
                wr = min(mon_r, int(win_rect[2]))
                wb = min(mon_b, int(win_rect[3]))
                if (wr - wl) >= 200 and (wb - wt) >= 150:
                    reg_l, reg_t, reg_w, reg_h = wl, wt, wr - wl, wb - wt
            crop_origin = [reg_l, reg_t]
            scale_x = (max_width / float(reg_w)) if (max_width > 0 and reg_w > max_width) else 1.0
            scale_y = scale_x
            orb_l = max(reg_l, mon_r - 430)
            orb_t = max(reg_t, mon_b - 220)
            orb_r = min(reg_l + reg_w, mon_r)
            orb_b = min(reg_t + reg_h, mon_b)
            orb_rect = (
                (
                    int((orb_l - reg_l) * scale_x),
                    int((orb_t - reg_t) * scale_y),
                    int((orb_r - reg_l) * scale_x),
                    int((orb_b - reg_t) * scale_y),
                )
                if (orb_r > orb_l and orb_b > orb_t)
                else (0, 0, 0, 0)
            )
            try:
                from sunday import native_bridge

                nat = (
                    native_bridge.capture_frame_delta(
                        reg_l,
                        reg_t,
                        reg_w,
                        reg_h,
                        max_width=max_width,
                        orb_rect=orb_rect,
                        quality=85,
                        prev_dhash=prev_dhash,
                        timeout_ms=0,
                        force_encode=(prev_dhash is None),
                    )
                    if prev_dhash is not None
                    else native_bridge.capture_screen_fast(
                        reg_l,
                        reg_t,
                        reg_w,
                        reg_h,
                        max_width=max_width,
                        orb_rect=orb_rect,
                        quality=85,
                    )
                )
                if nat is not None:
                    screenshot_b64 = nat.get("jpeg_b64") or ""
                    img_w = int(nat["width"])
                    img_h = int(nat["height"])
                    computed_dhash = int(nat["dhash"]) if nat.get("dhash") is not None else None
                    if prev_dhash is None and not screenshot_b64:
                        nat_full = native_bridge.capture_screen_fast(
                            reg_l,
                            reg_t,
                            reg_w,
                            reg_h,
                            max_width=max_width,
                            orb_rect=orb_rect,
                            quality=85,
                        )
                        if nat_full is not None:
                            screenshot_b64 = nat_full["jpeg_b64"]
                    used_native_cap = True
            except Exception:
                used_native_cap = False

        if not used_native_cap:
            try:
                import mss
                from PIL import Image, ImageDraw

                sct_cls = getattr(mss, "MSS", mss.mss)
                with sct_cls() as sct:
                    monitors = sct.monitors[1:] if len(sct.monitors) > 1 else [sct.monitors[0]]
                    mon = monitors[0]
                    for cand in monitors:
                        cl = int(cand.get("left", 0))
                        ct = int(cand.get("top", 0))
                        cr = cl + int(cand.get("width", 0))
                        cb = ct + int(cand.get("height", 0))
                        if cl <= ref_pt[0] < cr and ct <= ref_pt[1] < cb:
                            mon = cand
                            break

                    mon_l = int(mon.get("left", 0))
                    mon_t = int(mon.get("top", 0))
                    mon_w = int(mon.get("width", meta["screen_width"]))
                    mon_h = int(mon.get("height", meta["screen_height"]))
                    mon_r = mon_l + mon_w
                    mon_b = mon_t + mon_h

                    grab_region = mon
                    if not capture_full_monitor and isinstance(win_rect, list) and len(win_rect) == 4:
                        wl = max(mon_l, int(win_rect[0]))
                        wt = max(mon_t, int(win_rect[1]))
                        wr = min(mon_r, int(win_rect[2]))
                        wb = min(mon_b, int(win_rect[3]))
                        if (wr - wl) >= 200 and (wb - wt) >= 150:
                            grab_region = {"left": wl, "top": wt, "width": wr - wl, "height": wb - wt}

                    shot = sct.grab(grab_region)
                    img = Image.frombytes("RGB", shot.size, shot.rgb)
                    reg_l = int(grab_region["left"])
                    reg_t = int(grab_region["top"])
                    crop_origin = [reg_l, reg_t]
                    scale_x = 1.0
                    scale_y = 1.0
                    if img.width > max_width:
                        scale_x = max_width / float(img.width)
                        h = max(1, int(img.height * scale_x))
                        scale_y = h / float(img.height)
                        img = img.resize((max_width, h), Image.Resampling.BILINEAR)
                    img_w, img_h = int(img.width), int(img.height)

                    # Mask the floating Sunday Orb area at bottom-right only where it overlaps the captured region
                    orb_l = max(reg_l, mon_r - 430)
                    orb_t = max(reg_t, mon_b - 220)
                    orb_r = min(reg_l + int(grab_region["width"]), mon_r)
                    orb_b = min(reg_t + int(grab_region["height"]), mon_b)
                    if orb_r > orb_l and orb_b > orb_t:
                        draw = ImageDraw.Draw(img)
                        draw.rectangle(
                            [
                                int((orb_l - reg_l) * scale_x),
                                int((orb_t - reg_t) * scale_y),
                                int((orb_r - reg_l) * scale_x),
                                int((orb_b - reg_t) * scale_y),
                            ],
                            fill=(12, 14, 18),
                        )
                    computed_dhash = _dhash_from_pil_image(img)
                    buf = io.BytesIO()
                    img.save(buf, format="JPEG", quality=85, optimize=False)
                    screenshot_b64 = base64.b64encode(buf.getvalue()).decode("ascii")
            except Exception:
                screenshot_b64 = None

    result: Dict[str, Any] = {
        "window_title": meta["title"],
        "process_name": meta.get("process_name", ""),
        "class_name": meta.get("class_name", ""),
        "app_name": meta.get("app_name", ""),
        "window_rect": meta.get("window_rect"),
        "hwnd": meta["hwnd"],
        "screen_width": mon_w if capture_full_monitor else meta["screen_width"],
        "screen_height": mon_h if capture_full_monitor else meta["screen_height"],
        "monitor_origin": [mon_l, mon_t],
        "image_width": img_w,
        "image_height": img_h,
        "crop_origin": crop_origin,
        "captured_full_monitor": bool(capture_full_monitor),
        "cursor": meta["cursor"],
        "visible_windows": [w["title"] for w in (meta.get("visible_windows") or [])[:12]],
        "tabs": tabs,
        "controls": controls,
        "screenshot_b64": screenshot_b64,
        "dhash": computed_dhash,
        "capture_ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }

    if include_highlight:
        try:
            from sunday.desktop.context_harvester import harvest_highlighted_text

            hl = harvest_highlighted_text(allow_clipboard_fallback=False)
            result["highlighted_text"] = hl.get("text", "")
            result["highlight_source"] = hl.get("source", "none")
        except Exception:
            result["highlighted_text"] = ""
            result["highlight_source"] = "none"

    if include_screen_map:
        try:
            from sunday.desktop.context_harvester import build_structured_screen_map

            result["screen_map"] = build_structured_screen_map(result)
        except Exception:
            result["screen_map"] = ""

    return result


_PREWARM_LOCK = threading.Lock()
_PREWARM_CACHE: Optional[Tuple[float, Dict[str, Any]]] = None
_PREWARM_INFLIGHT: Optional[threading.Event] = None


def _invalidate_prewarm_screen_context() -> None:
    global _PREWARM_CACHE
    with _PREWARM_LOCK:
        _PREWARM_CACHE = None


def prewarm_screen_context(*, force: bool = False) -> None:
    """Capture active window & screen snapshot in background on wake/key-down so screen queries have 0ms capture lag."""
    global _PREWARM_INFLIGHT
    if not force:
        if sys.platform != "win32":
            return
        if "pytest" in sys.modules or os.environ.get("PYTEST_CURRENT_TEST"):
            return
        try:
            from sunday.voice import voice_session_manager

            if not voice_session_manager.get_wake_config().get("screen_prewarm_enabled", True):
                return
        except Exception as exc:
            logger.debug("Ignored error in prewarm_screen_context: %s", exc)
    with _PREWARM_LOCK:
        if _PREWARM_INFLIGHT is not None:
            return
        if not force and _PREWARM_CACHE is not None and (time.monotonic() - _PREWARM_CACHE[0]) < 1.5:
            return
        done_ev = threading.Event()
        _PREWARM_INFLIGHT = done_ev

    def _worker() -> None:
        global _PREWARM_CACHE, _PREWARM_INFLIGHT
        try:
            ctx = capture_fast_screen_context(
                include_screenshot_b64=True,
                include_controls=True,
            )
            if ctx.get("screenshot_b64") and not os.environ.get("PYTEST_CURRENT_TEST"):
                try:
                    from sunday.desktop.context_harvester import (
                        detect_visual_highlights_and_zones,
                        extract_positioned_ocr_screen_items,
                    )

                    pos_ocr = extract_positioned_ocr_screen_items(ctx)
                    if pos_ocr:
                        ctx["ocr_items"] = pos_ocr
                    detect_visual_highlights_and_zones(ctx, pos_ocr)
                except Exception as exc:
                    logger.debug("Ignored error in _worker: %s", exc)
            with _PREWARM_LOCK:
                _PREWARM_CACHE = (time.monotonic(), ctx)
        except Exception as exc:
            logger.debug("Ignored error in _worker: %s", exc)
        finally:
            with _PREWARM_LOCK:
                if _PREWARM_INFLIGHT is done_ev:
                    _PREWARM_INFLIGHT = None
            done_ev.set()

    threading.Thread(target=_worker, name="sunday-screen-prewarm", daemon=True).start()


def get_prewarmed_screen_context(*, max_age_s: float = 6.0, wait_s: float = 0.5) -> Optional[Dict[str, Any]]:
    """Return fresh pre-warmed screen context if available, waiting briefly for an in-flight snapshot."""
    with _PREWARM_LOCK:
        cached = _PREWARM_CACHE
        inflight = _PREWARM_INFLIGHT
    if cached is not None and (time.monotonic() - cached[0]) <= max_age_s:
        return dict(cached[1])
    if inflight is not None and wait_s > 0:
        inflight.wait(timeout=wait_s)
        with _PREWARM_LOCK:
            cached2 = _PREWARM_CACHE
        if cached2 is not None and (time.monotonic() - cached2[0]) <= max_age_s:
            return dict(cached2[1])
    return None


_RAPID_OCR_ENGINE: Any = None
_OCR_CACHE_LOCK = threading.Lock()
_OCR_ITEMS_CACHE: Dict[Tuple[str, int, int], List[Any]] = {}


def extract_screen_ocr_items(
    image_b64: str,
    image_width: int,
    image_height: int,
    screenshot_id: str = "fast_shot",
) -> List[Any]:
    """Extract positioned OcrTextItems from a base64 screenshot using RapidOCR or Windows WinRT OCR."""
    global _RAPID_OCR_ENGINE
    if not (image_b64 or "").strip():
        return []
    import hashlib
    from datetime import datetime, timezone
    from sunday.vision.contracts import OcrTextItem
    from sunday.vision.coordinates import build_bounding_box

    raw_b64 = image_b64.strip()
    if raw_b64.startswith("data:") and "," in raw_b64:
        raw_b64 = raw_b64.split(",", 1)[1]
    try:
        img_bytes = base64.b64decode(raw_b64, validate=False)
    except Exception:
        return []
    if len(img_bytes) < 64:
        return []

    cache_key = (hashlib.sha1(img_bytes).hexdigest()[:20], int(image_width), int(image_height))
    with _OCR_CACHE_LOCK:
        cached = _OCR_ITEMS_CACHE.get(cache_key)
        if cached is not None:
            return list(cached)

    def _cache_and_return(found: List[OcrTextItem]) -> List[OcrTextItem]:
        trimmed = found[:250]
        if trimmed:
            with _OCR_CACHE_LOCK:
                if len(_OCR_ITEMS_CACHE) >= 8:
                    _OCR_ITEMS_CACHE.pop(next(iter(_OCR_ITEMS_CACHE)))
                _OCR_ITEMS_CACHE[cache_key] = list(trimmed)
        return trimmed

    captured_at = datetime.now(timezone.utc).isoformat()
    items: List[OcrTextItem] = []

    if sys.platform == "win32" and os.environ.get("SUNDAY_PREFER_RAPIDOCR", "").strip() != "1":
        # Preserve explicit test mocks injected into _RAPID_OCR_ENGINE
        has_custom_mock = _RAPID_OCR_ENGINE is not None and type(_RAPID_OCR_ENGINE).__name__ != "RapidOCR"
        if not has_custom_mock:
            try:
                from sunday import native_bridge

                native_rows = native_bridge.winrt_ocr_bytes(img_bytes)
                if native_rows:
                    for row in native_rows:
                        txt = str(row.get("text") or "").strip()
                        if not txt:
                            continue
                        bbox = build_bounding_box(
                            float(row.get("x1", 0)),
                            float(row.get("y1", 0)),
                            float(row.get("x2", 1)),
                            float(row.get("y2", 1)),
                            image_width=image_width,
                            image_height=image_height,
                        )
                        items.append(
                            OcrTextItem(
                                text=txt[:200],
                                bbox=bbox,
                                confidence=0.90,
                                screenshot_id=screenshot_id,
                                captured_at=captured_at,
                            )
                        )
                    if items:
                        return _cache_and_return(items)
            except Exception:
                items = []

    try:
        if _RAPID_OCR_ENGINE is None:
            from rapidocr_onnxruntime import RapidOCR

            _RAPID_OCR_ENGINE = RapidOCR()
        from PIL import Image

        pil_img = Image.open(io.BytesIO(img_bytes)).convert("RGB")
        try:
            import numpy as np

            ocr_input: Any = np.array(pil_img)
        except ImportError:
            ocr_input = pil_img
        result, _ = _RAPID_OCR_ENGINE(ocr_input)
        for row in result or []:
            if not row or len(row) < 3:
                continue
            pts, text, conf = row[0], str(row[1] or "").strip(), float(row[2] or 0.8)
            if not text or not pts:
                continue
            xs = [float(p[0]) for p in pts]
            ys = [float(p[1]) for p in pts]
            bbox = build_bounding_box(min(xs), min(ys), max(xs), max(ys), image_width=image_width, image_height=image_height)
            items.append(
                OcrTextItem(
                    text=text[:200],
                    bbox=bbox,
                    confidence=max(0.0, min(1.0, conf)),
                    screenshot_id=screenshot_id,
                    captured_at=captured_at,
                )
            )
        if items:
            return _cache_and_return(items)
    except Exception as exc:
        logger.debug("Ignored error in extract_screen_ocr_items: %s", exc)

    if sys.platform != "win32":
        return []

    try:
        from sunday import native_bridge

        native_apps = native_bridge.index_windows_start_apps()
        if native_apps:
            with _START_APPS_LOCK:
                _START_APPS_CACHE = (time.time(), native_apps)
            return native_apps
    except Exception as exc:
        logger.debug("Ignored error in extract_screen_ocr_items: %s", exc)

    import json
    import subprocess
    import tempfile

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
$out = @()
if ($null -ne $engine) {{
    $result = Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
    foreach ($line in $result.Lines) {{
        $words = @($line.Words)
        if ($words.Count -eq 0) {{ continue }}
        $minX = ($words | ForEach-Object {{ $_.BoundingRect.X }} | Measure-Object -Minimum).Minimum
        $minY = ($words | ForEach-Object {{ $_.BoundingRect.Y }} | Measure-Object -Minimum).Minimum
        $maxX = ($words | ForEach-Object {{ $_.BoundingRect.X + $_.BoundingRect.Width }} | Measure-Object -Maximum).Maximum
        $maxY = ($words | ForEach-Object {{ $_.BoundingRect.Y + $_.BoundingRect.Height }} | Measure-Object -Maximum).Maximum
        $out += @{{ text = $line.Text; x1 = $minX; y1 = $minY; x2 = $maxX; y2 = $maxY }}
    }}
}}
$stream.Dispose()
ConvertTo-Json -InputObject @($out) -Compress
"""
        encoded = base64.b64encode(ps_script.encode("utf-16le")).decode("ascii")
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-EncodedCommand", encoded],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=6.0,
            creationflags=0x08000000 if sys.platform == "win32" else 0,
        )
        raw_out = (proc.stdout or "").strip()
        if raw_out:
            parsed = json.loads(raw_out)
            if isinstance(parsed, dict):
                parsed = [parsed]
            for row in parsed:
                txt = str(row.get("text") or "").strip()
                if not txt:
                    continue
                bbox = build_bounding_box(
                    float(row.get("x1", 0)),
                    float(row.get("y1", 0)),
                    float(row.get("x2", 1)),
                    float(row.get("y2", 1)),
                    image_width=image_width,
                    image_height=image_height,
                )
                items.append(
                    OcrTextItem(
                        text=txt[:200],
                        bbox=bbox,
                        confidence=0.88,
                        screenshot_id=screenshot_id,
                        captured_at=captured_at,
                    )
                )
    except Exception as exc:
        logger.debug("Ignored error in extract_screen_ocr_items: %s", exc)
    finally:
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
    return _cache_and_return(items)


def _cdp_list_tabs(port: int = 9222, timeout: float = 0.25) -> List[Dict[str, Any]]:
    """Query Brave/Chromium DevTools Protocol /json/list for live open tabs."""
    import json as _json
    import urllib.request

    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=timeout) as resp:
            data = _json.loads(resp.read().decode("utf-8", errors="ignore"))
        if isinstance(data, list):
            return [t for t in data if isinstance(t, dict) and t.get("type") == "page" and t.get("url")]
    except Exception as exc:
        logger.debug("Ignored error in _cdp_list_tabs: %s", exc)
    return []


def _cdp_match_tab(query: str, tabs: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    clean_q = re.sub(r"\s+", " ", (query or "").strip().lower())
    if not clean_q or not tabs:
        return None
    q_tokens = [w for w in re.findall(r"[a-z0-9]+", clean_q) if w]
    best_tab = None
    best_score = 0.0
    for tab in tabs:
        hay = f"{tab.get('title') or ''} {tab.get('url') or ''}".lower()
        if not hay.strip():
            continue
        score = 0.0
        if clean_q in hay:
            score += 1.0
        if q_tokens:
            hits = sum(1 for tok in q_tokens if tok in hay)
            score += 0.7 * (hits / float(len(q_tokens)))
        score = max(score, SequenceMatcher(None, clean_q, (tab.get("title") or "").lower()).ratio())
        if score > best_score and score >= 0.45:
            best_score = score
            best_tab = tab
    return best_tab


def _cdp_activate_tab(query: str, port: int = 9222) -> Optional[Dict[str, Any]]:
    import urllib.request

    tabs = _cdp_list_tabs(port=port)
    tab = _cdp_match_tab(query, tabs)
    if not tab or not tab.get("id"):
        return None
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/activate/{tab['id']}", timeout=0.35):
            return tab
    except Exception as exc:
        import logging

        logging.getLogger("sunday.desktop.fast_actor").debug("_cdp_click_dom_element failed: %r", exc)
        return None


def _cdp_close_tab(query: str, port: int = 9222) -> Optional[Dict[str, Any]]:
    import urllib.request

    tabs = _cdp_list_tabs(port=port)
    tab = _cdp_match_tab(query, tabs)
    if not tab or not tab.get("id"):
        return None
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/close/{tab['id']}", timeout=0.35):
            return tab
    except Exception as exc:
        import logging

        logging.getLogger("sunday.desktop.fast_actor").debug("_cdp_click_dom_element failed: %r", exc)
        return None


async def _cdp_click_dom_element(query: str, port: int = 9222) -> Optional[Dict[str, Any]]:
    """Use Brave CDP Runtime.evaluate to locate & click any interactive DOM control by label/role."""
    import json as _json

    tabs = _cdp_list_tabs(port=port, timeout=0.2)
    ws_url = ""
    for tab in tabs:
        if tab.get("webSocketDebuggerUrl") and not str(tab.get("url") or "").startswith(("devtools://", "chrome-extension://")):
            ws_url = str(tab["webSocketDebuggerUrl"])
            break
    if not ws_url:
        return None

    try:
        import websockets
    except Exception as exc:
        import logging

        logging.getLogger("sunday.desktop.fast_actor").debug("_cdp_click_dom_element failed: %r", exc)
        return None

    js_expr = (
        "(function(q){"
        "var clean=(q||'').toLowerCase().replace(/\\s+/g,' ').trim();"
        "if(!clean)return null;"
        "var tokens=clean.split(/[^a-z0-9]+/).filter(Boolean);"
        "var sel=\"button,a,[role='button'],[role='tab'],[role='menuitem'],[role='link'],"
        "input[type='submit'],input[type='button'],summary,[aria-label]\";"
        "var els=Array.prototype.slice.call(document.querySelectorAll(sel));"
        "if(/\\b(play|pause|video|mute|fullscreen)\\b/.test(clean)){"
        "els=els.concat(Array.prototype.slice.call(document.querySelectorAll('video')));"
        "}"
        "var best=null,bestScore=0;"
        "for(var i=0;i<els.length;i++){"
        "var el=els[i];var r=el.getBoundingClientRect();"
        "if(!r||r.width<4||r.height<4)continue;"
        "var label=[el.getAttribute('aria-label')||'',el.innerText||el.textContent||'',"
        "el.getAttribute('title')||'',el.getAttribute('placeholder')||'',el.value||''].join(' ')"
        ".toLowerCase().replace(/\\s+/g,' ').trim();"
        "if(!label&&el.tagName==='VIDEO'&&/play|pause/.test(clean))label='play pause video';"
        "if(!label)continue;"
        "var sc=label===clean?2.0:(label.indexOf(clean)!==-1?1.3:0);"
        "if(tokens.length){var hits=0;for(var j=0;j<tokens.length;j++){if(label.indexOf(tokens[j])!==-1)hits++;}sc+=0.8*(hits/tokens.length);}"
        "if(sc>bestScore&&sc>=0.65){bestScore=sc;best={el:el,label:label.slice(0,80),tag:el.tagName.toLowerCase(),x:Math.round(r.left+r.width/2),y:Math.round(r.top+r.height/2)};}"
        "}"
        "if(!best)return null;"
        "try{best.el.scrollIntoView({block:'center',inline:'center'});}catch(e){}"
        "best.el.click();"
        "return {name:best.label,tag:best.tag,x:best.x,y:best.y};"
        "})(" + _json.dumps(query) + ")"
    )
    try:
        async with websockets.connect(ws_url, open_timeout=0.35, close_timeout=0.2) as ws:
            await ws.send(
                _json.dumps(
                    {
                        "id": 1,
                        "method": "Runtime.evaluate",
                        "params": {"expression": js_expr, "returnByValue": True, "awaitPromise": False},
                    }
                )
            )
            raw = await asyncio.wait_for(ws.recv(), timeout=0.6)
            msg = _json.loads(raw)
            val = (((msg.get("result") or {}).get("result")) or {}).get("value")
            if isinstance(val, dict) and val.get("name"):
                return val
    except Exception as exc:
        import logging

        logging.getLogger("sunday.desktop.fast_actor").debug("_cdp_click_dom_element failed: %r", exc)
        return None
    return None


def _quick_dhash(image_b64: Optional[str]) -> Optional[int]:
    """Compute a fast 64-bit difference hash (dHash) from base64 PNG/JPEG to detect visual state changes."""
    if not image_b64:
        return None
    try:
        import base64 as _b64
        import io as _io
        from PIL import Image as _PILImage

        raw = _b64.b64decode(image_b64)
        img = _PILImage.open(_io.BytesIO(raw)).convert("L").resize((9, 8))
        px = list(img.get_flattened_data()) if hasattr(img, "get_flattened_data") else list(img.getdata())
        bits = 0
        idx = 0
        for row in range(8):
            row_off = row * 9
            for col in range(8):
                if px[row_off + col] > px[row_off + col + 1]:
                    bits |= 1 << idx
                idx += 1
        return bits
    except Exception as exc:
        import logging

        logging.getLogger("sunday.desktop.fast_actor").debug("_cdp_click_dom_element failed: %r", exc)
        return None


def _dhash_distance(a: Optional[int], b: Optional[int]) -> int:
    if a is None or b is None:
        return -1
    return (a ^ b).bit_count()


async def visual_ground_and_click(
    target_query: str,
    *,
    model_gateway: Any = None,
    mode_val: str = "online",
    button: str = "left",
    double: bool = False,
    dry_run: bool = False,
) -> Dict[str, Any]:
    """Locate and click any visible UI target using UIA -> Brave CDP DOM -> OCR + VLM with Observe-Act-Verify."""
    import asyncio
    from uuid import uuid4

    t0 = time.perf_counter()
    clean_q = re.sub(r"\s+", " ", (target_query or "").strip())
    if not clean_q:
        return {"handled_fast": False, "action": "visual_click_not_found", "target": "", "coords": None, "summary": ""}

    meta = _foreground_window_meta()
    hwnd = int(meta.get("hwnd") or 0)
    win_title_low = str(meta.get("title") or "").lower()
    proc_low = str(meta.get("process_name") or "").lower()

    prewarm_ctx: Optional[Dict[str, Any]] = None
    if (
        not os.environ.get("PYTEST_CURRENT_TEST")
        and _collect_foreground_uia_controls is _DEFAULT_COLLECT_FOREGROUND_UIA_CONTROLS
    ):
        cand_prewarm = get_prewarmed_screen_context(max_age_s=2.0, wait_s=0.1)
        if (
            cand_prewarm is not None
            and int(cand_prewarm.get("hwnd") or 0) == hwnd
            and str(cand_prewarm.get("window_title") or "") == str(meta.get("title") or "")
        ):
            prewarm_ctx = cand_prewarm

    if hwnd:
        controls = (
            list(prewarm_ctx.get("controls") or [])
            if (prewarm_ctx is not None and prewarm_ctx.get("controls") is not None)
            else _collect_foreground_uia_controls(hwnd, limit=320)
        )
        matched = _match_control(clean_q, controls)
        if matched is not None:
            cx, cy = matched["center"]
            if not dry_run:
                _win32_click(cx, cy, button=button, double=double)
            return {
                "handled_fast": True,
                "action": "tap_uia_control",
                "target": matched["name"],
                "coords": [cx, cy],
                "verified": True,
                "window_title": meta.get("title", ""),
                "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "summary": f"Clicked {matched['name']}.",
            }

    if not dry_run and any(b in win_title_low or b in proc_low for b in ("brave", "chrome", "edge")):
        cdp_hit = await _cdp_click_dom_element(clean_q)
        if cdp_hit is not None:
            return {
                "handled_fast": True,
                "action": "cdp_dom_click",
                "target": str(cdp_hit.get("name") or clean_q),
                "coords": [int(cdp_hit.get("x") or 0), int(cdp_hit.get("y") or 0)],
                "method": "brave_cdp_dom",
                "verified": True,
                "window_title": meta.get("title", ""),
                "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "summary": f"Clicked {cdp_hit.get('name') or clean_q}.",
            }

    screen_ctx = (
        prewarm_ctx
        if (prewarm_ctx is not None and prewarm_ctx.get("screenshot_b64"))
        else capture_fast_screen_context(
            include_screenshot_b64=True,
            include_controls=False,
            max_width=4096,
        )
    )
    shot_b64 = screen_ctx.get("screenshot_b64")
    if not shot_b64:
        return {
            "handled_fast": False,
            "action": "visual_click_not_found",
            "target": clean_q,
            "coords": None,
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "summary": "",
        }

    img_w = int(screen_ctx.get("image_width") or screen_ctx.get("screen_width") or 1920)
    img_h = int(screen_ctx.get("image_height") or screen_ctx.get("screen_height") or 1080)
    origin = screen_ctx.get("crop_origin") or [0, 0]
    shot_id = f"orb_{uuid4().hex[:8]}"

    ocr_items = await asyncio.to_thread(extract_screen_ocr_items, shot_b64, img_w, img_h, shot_id)
    try:
        from sunday.tools.contracts import ToolContext
        from sunday.vision.contracts import GroundElementInput
        from sunday.vision.service import VisualPerceptionService

        svc = VisualPerceptionService(model_gateway=model_gateway)
        ctx = ToolContext(
            task_id=uuid4(),
            step_id="voice-visual-click",
            account_id="desktop",
            owner_id="desktop",
            operating_mode=mode_val,
            offline_lock="unlocked",
            approved_proposal_hash="voice-orb-visual",
        )
        ground_in = GroundElementInput(
            query=clean_q,
            screenshot_id=shot_id,
            image_width=img_w,
            image_height=img_h,
            crop_origin_left=int(origin[0]),
            crop_origin_top=int(origin[1]),
            window_hwnd=int(screen_ctx.get("hwnd") or 0) or None,
            ocr_items=ocr_items[:300],
            cropped_image_b64=shot_b64,
            min_confidence=0.55,
            model_type="auto" if model_gateway is not None else "ocr_only",
        )
        res = await svc.ground_element(ground_in, ctx=ctx)
        if res.actionable and res.best_candidate is not None and len(res.best_candidate.center_screen_px) == 2:
            chosen = res.best_candidate
            sx, sy = int(chosen.center_screen_px[0]), int(chosen.center_screen_px[1])
            verified = bool(dry_run)
            attempts = 1
            if not dry_run:
                before_hash = screen_ctx.get("dhash")
                if before_hash is None:
                    before_hash = _quick_dhash(shot_b64)
                _win32_click(sx, sy, button=button, double=double)
                await asyncio.sleep(0.15)
                after_ctx = capture_fast_screen_context(include_screenshot_b64=True, include_controls=False, max_width=1024)
                after_hash = after_ctx.get("dhash")
                if after_hash is None:
                    after_hash = _quick_dhash(after_ctx.get("screenshot_b64"))
                dist = _dhash_distance(before_hash, after_hash)
                win_changed = after_ctx.get("hwnd") != screen_ctx.get("hwnd") or after_ctx.get("window_title") != screen_ctx.get("window_title")
                verified = bool(win_changed or dist >= 2 or dist < 0)
                if not verified and len(res.candidates) > 1 and res.candidates[1].confidence >= 0.55 and len(res.candidates[1].center_screen_px) == 2:
                    alt = res.candidates[1]
                    ax, ay = int(alt.center_screen_px[0]), int(alt.center_screen_px[1])
                    if abs(ax - sx) > 4 or abs(ay - sy) > 4:
                        attempts = 2
                        chosen = alt
                        sx, sy = ax, ay
                        _win32_click(sx, sy, button=button, double=double)
                        await asyncio.sleep(0.15)
                        retry_ctx = capture_fast_screen_context(include_screenshot_b64=True, include_controls=False, max_width=1024)
                        retry_hash = retry_ctx.get("dhash")
                        if retry_hash is None:
                            retry_hash = _quick_dhash(retry_ctx.get("screenshot_b64"))
                        retry_dist = _dhash_distance(after_hash, retry_hash)
                        verified = bool(retry_ctx.get("window_title") != after_ctx.get("window_title") or retry_dist >= 2 or retry_dist < 0)
            return {
                "handled_fast": True,
                "action": "visual_click",
                "target": chosen.description or clean_q,
                "coords": [sx, sy],
                "method": chosen.source_method,
                "confidence": chosen.confidence,
                "verified": verified,
                "attempts": attempts,
                "window_title": screen_ctx.get("window_title", ""),
                "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "summary": f"Clicked {clean_q}.",
            }
    except Exception as exc:
        logger.debug("Ignored error in visual_ground_and_click: %s", exc)

    return {
        "handled_fast": False,
        "action": "visual_click_not_found",
        "target": clean_q,
        "coords": None,
        "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        "summary": "",
    }


def _win32_click(x: int, y: int, *, button: str = "left", double: bool = False) -> None:
    if sys.platform != "win32":
        return
    _invalidate_prewarm_screen_context()
    from sunday.desktop.take_back_guard import UserTakeBackError, get_take_back_guard

    guard = get_take_back_guard()
    if guard.check_interrupted():
        raise UserTakeBackError("User took back desktop control before click")

    import ctypes.wintypes as wt

    user32 = ctypes.windll.user32
    user32.SetCursorPos(int(x), int(y))
    guard.update_expected_pos((int(x), int(y)))
    time.sleep(0.01)
    if guard.check_interrupted():
        raise UserTakeBackError("User took back desktop control during click")
    if button == "right":
        down, up = _MOUSEEVENTF_RIGHTDOWN, _MOUSEEVENTF_RIGHTUP
    elif button == "middle":
        down, up = _MOUSEEVENTF_MIDDLEDOWN, _MOUSEEVENTF_MIDDLEUP
    else:
        down, up = _MOUSEEVENTF_LEFTDOWN, _MOUSEEVENTF_LEFTUP

    _INPUT_MOUSE = 0

    class _MOUSEINPUT(ctypes.Structure):
        _fields_ = [
            ("dx", wt.LONG),
            ("dy", wt.LONG),
            ("mouseData", wt.DWORD),
            ("dwFlags", wt.DWORD),
            ("time", wt.DWORD),
            ("dwExtraInfo", ctypes.c_size_t),
        ]

    class _KEYBDINPUT(ctypes.Structure):
        _fields_ = [
            ("wVk", wt.WORD),
            ("wScan", wt.WORD),
            ("dwFlags", wt.DWORD),
            ("time", wt.DWORD),
            ("dwExtraInfo", ctypes.c_size_t),
        ]

    class _HARDWAREINPUT(ctypes.Structure):
        _fields_ = [("uMsg", wt.DWORD), ("wParamL", wt.WORD), ("wParamH", wt.WORD)]

    class _INPUT_UNION(ctypes.Union):
        _fields_ = [("mi", _MOUSEINPUT), ("ki", _KEYBDINPUT), ("hi", _HARDWAREINPUT)]

    class _INPUT(ctypes.Structure):
        _fields_ = [("type", wt.DWORD), ("union", _INPUT_UNION)]

    repeats = 2 if double else 1
    for rep in range(repeats):
        try:
            in_down = _INPUT(_INPUT_MOUSE, _INPUT_UNION(mi=_MOUSEINPUT(0, 0, 0, down, 0, 0)))
            in_up = _INPUT(_INPUT_MOUSE, _INPUT_UNION(mi=_MOUSEINPUT(0, 0, 0, up, 0, 0)))
            user32.SendInput(1, ctypes.byref(in_down), ctypes.sizeof(_INPUT))
            time.sleep(0.025)
            user32.SendInput(1, ctypes.byref(in_up), ctypes.sizeof(_INPUT))
        except Exception:
            user32.mouse_event(down, 0, 0, 0, 0)
            time.sleep(0.025)
            user32.mouse_event(up, 0, 0, 0, 0)
        if double and rep == 0:
            time.sleep(0.05)


def _invoke_uia_control_by_name_or_point(
    hwnd: int,
    ctrl: Dict[str, Any],
    *,
    button: str = "left",
    double: bool = False,
) -> None:
    """Bring target window forward if needed and dispatch reliable DPI-aware click on the resolved UIA control."""
    if sys.platform == "win32" and hwnd:
        try:
            fg = int(ctypes.windll.user32.GetForegroundWindow() or 0)
            if fg != int(hwnd):
                _force_foreground_window(int(hwnd))
                time.sleep(0.03)
        except Exception as exc:
            logger.debug("Ignored error in _invoke_uia_control_by_name_or_point: %s", exc)
    cx, cy = ctrl["center"]
    _win32_click(cx, cy, button=button, double=double)


def _force_foreground_window(hwnd: int) -> None:
    if sys.platform != "win32" or not hwnd:
        return
    user32 = ctypes.windll.user32
    try:
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, _SW_RESTORE)
            time.sleep(0.03)
        else:
            user32.ShowWindow(hwnd, 5)  # SW_SHOW
        cur_tid = ctypes.windll.kernel32.GetCurrentThreadId()
        fg_hwnd = user32.GetForegroundWindow()
        fg_tid = user32.GetWindowThreadProcessId(fg_hwnd, None) if fg_hwnd else 0
        attached = False
        if fg_tid and fg_tid != cur_tid:
            attached = bool(user32.AttachThreadInput(fg_tid, cur_tid, True))
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
        if attached:
            user32.AttachThreadInput(fg_tid, cur_tid, False)
        if int(user32.GetForegroundWindow() or 0) != int(hwnd):
            _SWP_NOMOVE_NOSIZE_SHOW = 0x0001 | 0x0002 | 0x0040
            user32.SetWindowPos(hwnd, ctypes.c_void_p(-1), 0, 0, 0, 0, _SWP_NOMOVE_NOSIZE_SHOW)
            user32.SetWindowPos(hwnd, ctypes.c_void_p(-2), 0, 0, 0, 0, _SWP_NOMOVE_NOSIZE_SHOW)
            user32.SetForegroundWindow(hwnd)
    except Exception as exc:
        logger.debug("Ignored error in _force_foreground_window: %s", exc)


def _find_window_by_name(query: str, visible_windows: Optional[List[Dict[str, Any]]] = None) -> Optional[Dict[str, Any]]:
    needle = re.sub(r"\s+", " ", (query or "").strip().lower())
    if not needle:
        return None
    wins = visible_windows if visible_windows is not None else _enumerate_visible_windows()
    known_exe_names = {
        os.path.basename(os.path.expandvars(cand)).lower()
        for cand in _KNOWN_APP_EXES.get(needle, [])
        if cand
    }
    best: Optional[Tuple[Tuple[int, int], Dict[str, Any]]] = None
    for w in wins:
        title_l = str(w.get("title") or "").lower()
        proc_l = str(w.get("process_name") or "").lower()
        proc_stem = os.path.splitext(proc_l)[0] if proc_l else ""
        app_l = str(w.get("app_name") or "").lower()
        cls_l = str(w.get("class_name") or "")
        tier: Optional[int] = None
        if (
            (proc_l and proc_l in known_exe_names)
            or (proc_stem and proc_stem == needle)
            or (app_l and app_l == needle)
            or (needle in {"explorer", "file explorer", "files"} and (cls_l == "CabinetWClass" or proc_l == "explorer.exe"))
            or (needle in {"antigravity", "anti gravity", "anti-gravity", "ide"} and ("antigravity" in proc_l or "antigravity" in app_l))
        ):
            tier = 0
        elif (app_l and needle in app_l) or (proc_l and needle in proc_l):
            tier = 1
        elif needle in title_l:
            tier = 2
        if tier is not None:
            rank = (tier, 1 if w.get("minimized") else 0)
            if best is None or rank < best[0]:
                best = (rank, w)
    return best[1] if best is not None else None


def _win32_type_text(text: str) -> None:
    """Type unicode text cleanly into the focused control using Win32 SendInput."""
    if sys.platform != "win32" or not text:
        return
    _invalidate_prewarm_screen_context()
    from sunday.desktop.take_back_guard import UserTakeBackError, get_take_back_guard

    if get_take_back_guard().check_interrupted():
        raise UserTakeBackError("User took back desktop control before typing")
    import ctypes.wintypes as wt

    _INPUT_KEYBOARD = 1
    _KEYEVENTF_UNICODE = 0x0004
    _KEYEVENTF_KEYUP = 0x0002

    class _KEYBDINPUT(ctypes.Structure):
        _fields_ = [
            ("wVk", wt.WORD),
            ("wScan", wt.WORD),
            ("dwFlags", wt.DWORD),
            ("time", wt.DWORD),
            ("dwExtraInfo", ctypes.c_size_t),
        ]

    class _MOUSEINPUT(ctypes.Structure):
        _fields_ = [
            ("dx", wt.LONG),
            ("dy", wt.LONG),
            ("mouseData", wt.DWORD),
            ("dwFlags", wt.DWORD),
            ("time", wt.DWORD),
            ("dwExtraInfo", ctypes.c_size_t),
        ]

    class _HARDWAREINPUT(ctypes.Structure):
        _fields_ = [("uMsg", wt.DWORD), ("wParamL", wt.WORD), ("wParamH", wt.WORD)]

    class _INPUT_UNION(ctypes.Union):
        _fields_ = [("mi", _MOUSEINPUT), ("ki", _KEYBDINPUT), ("hi", _HARDWAREINPUT)]

    class _INPUT(ctypes.Structure):
        _fields_ = [("type", wt.DWORD), ("union", _INPUT_UNION)]

    inputs = []
    for ch in text:
        code = ord(ch)
        ki_down = _KEYBDINPUT(0, code, _KEYEVENTF_UNICODE, 0, 0)
        ki_up = _KEYBDINPUT(0, code, _KEYEVENTF_UNICODE | _KEYEVENTF_KEYUP, 0, 0)
        inputs.append(_INPUT(_INPUT_KEYBOARD, _INPUT_UNION(ki=ki_down)))
        inputs.append(_INPUT(_INPUT_KEYBOARD, _INPUT_UNION(ki=ki_up)))
    arr = (_INPUT * len(inputs))(*inputs)
    ctypes.windll.user32.SendInput(len(inputs), ctypes.byref(arr), ctypes.sizeof(_INPUT))


def _resolve_known_folder(name: str, *, allow_subdir_scan: bool = False) -> Optional[Tuple[str, str]]:
    raw = re.sub(r"\s+", " ", (name or "").strip().strip('"').strip("'"))
    low = raw.lower()
    if not low:
        return None
    home = os.path.expanduser("~")
    folder_map = {
        "download": ("Downloads", os.path.join(home, "Downloads")),
        "downloads": ("Downloads", os.path.join(home, "Downloads")),
        "desktop": ("Desktop", os.path.join(home, "Desktop")),
        "document": ("Documents", os.path.join(home, "Documents")),
        "documents": ("Documents", os.path.join(home, "Documents")),
        "my documents": ("Documents", os.path.join(home, "Documents")),
        "picture": ("Pictures", os.path.join(home, "Pictures")),
        "pictures": ("Pictures", os.path.join(home, "Pictures")),
        "photo": ("Pictures", os.path.join(home, "Pictures")),
        "photos": ("Pictures", os.path.join(home, "Pictures")),
        "images": ("Pictures", os.path.join(home, "Pictures")),
        "screenshots": ("Screenshots", os.path.join(home, "Pictures", "Screenshots")),
        "video": ("Videos", os.path.join(home, "Videos")),
        "videos": ("Videos", os.path.join(home, "Videos")),
        "music": ("Music", os.path.join(home, "Music")),
        "home": ("Home", home),
        "user": ("Home", home),
        "appdata": ("AppData", os.environ.get("APPDATA", os.path.join(home, "AppData", "Roaming"))),
        "localappdata": ("LocalAppData", os.environ.get("LOCALAPPDATA", os.path.join(home, "AppData", "Local"))),
        "temp": ("Temp", os.environ.get("TEMP", os.path.join(home, "AppData", "Local", "Temp"))),
        "program files": ("Program Files", os.environ.get("ProgramFiles", r"C:\Program Files")),
        "onedrive": ("OneDrive", os.environ.get("OneDrive", os.path.join(home, "OneDrive"))),
        "startup": ("Startup", os.path.join(home, "AppData", "Roaming", "Microsoft", "Windows", "Start Menu", "Programs", "Startup")),
        "recent": ("Recent", os.path.join(home, "AppData", "Roaming", "Microsoft", "Windows", "Recent")),
        "recycle bin": ("Recycle Bin", "shell:RecycleBinFolder"),
        "trash": ("Recycle Bin", "shell:RecycleBinFolder"),
        "sunday": ("Sunday", os.path.join(home, "Desktop", "Sunday")),
    }
    res = folder_map.get(low)
    if res and (res[1].startswith("shell:") or os.path.exists(res[1]) or low in {"downloads", "download", "desktop", "documents", "document"}):
        return res

    # Any drive letter: "c drive", "d drive", "e drive", "local disk e"
    m_drv = re.match(r"^(?:local\s+disk\s+)?([a-z])(?:\s+drive)?[:\\]*$", low)
    if m_drv and ("drive" in low or "local disk" in low or ":" in raw):
        drv_letter = m_drv.group(1).upper()
        drv_path = f"{drv_letter}:\\"
        if os.path.exists(drv_path):
            return f"{drv_letter} Drive", drv_path

    # Direct absolute path or slash/backslash path ("Desktop/Projects", "Sunday/backend", "C:\Users\...")
    expanded = os.path.expanduser(os.path.expandvars(raw))
    if os.path.isdir(expanded):
        return (os.path.basename(expanded.rstrip("\\/")) or expanded), os.path.abspath(expanded)
    if "/" in raw or "\\" in raw:
        parts = [p for p in re.split(r"[/\\]+", raw) if p]
        if parts and parts[0].lower() in folder_map:
            anchor = folder_map[parts[0].lower()][1]
            joined = os.path.join(anchor, *parts[1:])
            if os.path.isdir(joined):
                return parts[-1], joined

    if allow_subdir_scan and low:
        roots = [
            home,
            os.path.join(home, "Desktop"),
            os.path.join(home, "Documents"),
            os.path.join(home, "Downloads"),
            os.path.join(home, "Desktop", "Sunday"),
        ]
        # Pass 1: exact case-insensitive directory name (up to 2 levels deep)
        for root in roots:
            if not os.path.isdir(root):
                continue
            try:
                for entry in os.scandir(root):
                    if not entry.is_dir():
                        continue
                    if entry.name.lower() == low:
                        return entry.name, entry.path
                    try:
                        for sub in os.scandir(entry.path):
                            if sub.is_dir() and sub.name.lower() == low:
                                return sub.name, sub.path
                    except Exception:
                        continue
            except Exception:
                continue
        # Pass 2: fuzzy/substring match across top-level folders in roots
        best_dir: Optional[Tuple[float, str, str]] = None
        for root in roots:
            if not os.path.isdir(root):
                continue
            try:
                for entry in os.scandir(root):
                    if not entry.is_dir():
                        continue
                    en_low = entry.name.lower()
                    if low in en_low:
                        score = 0.90
                    else:
                        score = SequenceMatcher(None, low, en_low).ratio()
                    if best_dir is None or score > best_dir[0]:
                        best_dir = (score, entry.name, entry.path)
            except Exception:
                continue
        if best_dir and best_dir[0] >= 0.72:
            return best_dir[1], best_dir[2]
    return None


def _open_clipboard_with_retry(user32: Any, attempts: int = 6, delay_s: float = 0.015) -> bool:
    for idx in range(max(1, attempts)):
        if user32.OpenClipboard(None):
            return True
        if idx + 1 < attempts:
            time.sleep(delay_s)
    return False


def get_clipboard_text() -> str:
    """Read CF_UNICODETEXT from the Windows clipboard cleanly without blocking."""
    if sys.platform != "win32":
        return ""
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    _CF_UNICODETEXT = 13
    user32.GetClipboardData.argtypes = [ctypes.c_uint]
    user32.GetClipboardData.restype = ctypes.c_void_p
    kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalUnlock.restype = ctypes.c_bool
    if not _open_clipboard_with_retry(user32):
        return ""
    try:
        handle = user32.GetClipboardData(_CF_UNICODETEXT)
        if not handle:
            return ""
        ptr = kernel32.GlobalLock(handle)
        if not ptr:
            return ""
        try:
            return str(ctypes.wstring_at(ptr) or "")
        finally:
            kernel32.GlobalUnlock(handle)
    except Exception:
        return ""
    finally:
        user32.CloseClipboard()


def set_clipboard_text(text: str) -> bool:
    """Write CF_UNICODETEXT to the Windows clipboard cleanly with 64-bit-safe handles."""
    if sys.platform != "win32":
        return False
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    _CF_UNICODETEXT = 13
    _GMEM_MOVEABLE = 0x0002
    _GMEM_ZEROINIT = 0x0040
    payload = str(text or "")
    raw_bytes = (payload + "\0").encode("utf-16-le")

    kernel32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = ctypes.c_void_p
    kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalUnlock.restype = ctypes.c_bool
    kernel32.GlobalFree.argtypes = [ctypes.c_void_p]
    kernel32.GlobalFree.restype = ctypes.c_void_p
    user32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
    user32.SetClipboardData.restype = ctypes.c_void_p

    if not _open_clipboard_with_retry(user32):
        return False
    h_mem = None
    try:
        user32.EmptyClipboard()
        h_mem = kernel32.GlobalAlloc(_GMEM_MOVEABLE | _GMEM_ZEROINIT, len(raw_bytes))
        if not h_mem:
            return False
        ptr = kernel32.GlobalLock(h_mem)
        if not ptr:
            kernel32.GlobalFree(h_mem)
            h_mem = None
            return False
        try:
            ctypes.memmove(ptr, raw_bytes, len(raw_bytes))
        finally:
            kernel32.GlobalUnlock(h_mem)
        res = user32.SetClipboardData(_CF_UNICODETEXT, h_mem)
        if res:
            h_mem = None  # Owned by OS clipboard once SetClipboardData succeeds
            return True
        return False
    except Exception:
        return False
    finally:
        if h_mem:
            try:
                kernel32.GlobalFree(h_mem)
            except Exception as exc:
                logger.debug("Ignored error in set_clipboard_text: %s", exc)
        user32.CloseClipboard()


def _find_browser_exe(browser_name: str = "brave") -> Optional[str]:
    import shutil

    b_key = (browser_name or "brave").strip().lower()
    if b_key in {"brave", "chrome", "edge", "firefox"}:
        for cand in _KNOWN_APP_EXES.get(b_key, []):
            expanded = os.path.expandvars(cand)
            exe_path = expanded if os.path.isfile(expanded) else shutil.which(expanded)
            if exe_path:
                return exe_path
        reg = _find_registry_app_path(
            "msedge.exe" if b_key == "edge" else ("chrome.exe" if b_key == "chrome" else b_key)
        )
        if reg:
            return reg
    return None


def _find_brave_exe() -> Optional[str]:
    return _find_browser_exe("brave")


def _open_url_in_browser(
    url: str,
    *,
    prefer_brave: bool = True,
    browser: Optional[str] = None,
) -> str:
    """Open URL directly in the requested browser (or Brave by default) and bring it to foreground."""
    import subprocess

    if getattr(webbrowser.open, "__module__", "") != "webbrowser":
        webbrowser.open(url)
        return "webbrowser"
    req_browser = (browser or "").strip().lower()
    if not req_browser:
        url_low = (url or "").strip().lower()
        if url_low.startswith("chrome://"):
            req_browser = "chrome"
        elif url_low.startswith("edge://"):
            req_browser = "edge"
        elif url_low.startswith("brave://"):
            req_browser = "brave"
        elif prefer_brave:
            req_browser = "brave"
    if req_browser and sys.platform == "win32":
        exe = _find_browser_exe(req_browser)
        if exe:
            creation = 0x00000008 | 0x08000000
            subprocess.Popen([exe, url], creationflags=creation)
            win_query = "microsoft edge" if req_browser == "edge" else req_browser
            b_win = _find_window_by_name(win_query) or _find_window_by_name(req_browser)
            if b_win is None:
                time.sleep(0.18)
                b_win = _find_window_by_name(win_query) or _find_window_by_name(req_browser)
            if b_win is not None:
                _force_foreground_window(int(b_win["hwnd"]))
            return exe
    webbrowser.open(url)
    return "webbrowser"


def _extract_website_url(
    raw_target: str,
    *,
    explicit_site: bool = False,
    browser_scheme: str = "brave",
) -> Optional[str]:
    """Resolve spoken site names, domains, localhost ports, or browser pages while preserving path/query case."""
    cleaned = re.sub(r"\s+", " ", (raw_target or "").strip())
    cleaned = re.sub(r"^(?:the\s+)?(?:website|site|url|page)\s+", "", cleaned, flags=re.IGNORECASE).strip()
    cleaned = re.sub(r"\blocal\s+host\b", "localhost", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s+dot\s+", ".", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s+slash\s+", "/", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s+colon\s+", ":", cleaned, flags=re.IGNORECASE)
    for w_port, num_port in (
        ("three thousand", "3000"),
        ("four thousand", "4000"),
        ("five thousand", "5000"),
        ("eight thousand", "8000"),
        ("eighty eighty", "8080"),
    ):
        cleaned = re.sub(rf"\blocalhost\s+{w_port}\b", f"localhost:{num_port}", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\blocalhost\s+(\d{2,5})\b", r"localhost:\1", cleaned, flags=re.IGNORECASE)
    cleaned = cleaned.rstrip(".,!?")
    if not cleaned:
        return None
    cleaned_low = cleaned.lower()

    scheme = browser_scheme if browser_scheme in {"brave", "chrome", "edge"} else "brave"
    internal_map = {
        "browser settings": f"{scheme}://settings",
        "brave settings": "brave://settings",
        "chrome settings": "chrome://settings",
        "edge settings": "edge://settings",
        "browser extensions": f"{scheme}://extensions",
        "extensions": f"{scheme}://extensions",
        "brave extensions": "brave://extensions",
        "chrome extensions": "chrome://extensions",
        "edge extensions": "edge://extensions",
        "browser history": f"{scheme}://history",
        "brave history": "brave://history",
        "chrome history": "chrome://history",
        "edge history": "edge://history",
        "history page": f"{scheme}://history",
        "browser bookmarks": f"{scheme}://bookmarks",
        "brave bookmarks": "brave://bookmarks",
        "chrome bookmarks": "chrome://bookmarks",
        "edge bookmarks": "edge://favorites",
        "bookmarks page": f"{scheme}://bookmarks",
        "browser downloads": f"{scheme}://downloads",
        "downloads page": f"{scheme}://downloads",
        "brave downloads": "brave://downloads",
        "chrome downloads": "chrome://downloads",
        "edge downloads": "edge://downloads",
        "browser flags": f"{scheme}://flags",
        "brave flags": "brave://flags",
        "chrome flags": "chrome://flags",
        "edge flags": "edge://flags",
    }
    if cleaned_low in internal_map:
        return internal_map[cleaned_low]
    if re.match(r"^(?:brave|chrome|edge|about)://[^\s]+$", cleaned_low):
        sch_part, sep, rest = cleaned.partition("://")
        return f"{sch_part.lower()}{sep}{rest}"
    if cleaned_low in _KNOWN_WEB_URLS:
        return _KNOWN_WEB_URLS[cleaned_low]
    if cleaned_low.startswith(("http://", "https://")):
        sch_part, sep, rest = cleaned.partition("://")
        return f"{sch_part.lower()}{sep}{rest}"
    if re.match(r"^(?:localhost|127\.0\.0\.1):\d{2,5}(?:/[^\s]*)?$", cleaned_low):
        host_port, sep, rest = cleaned.partition("/")
        return f"http://{host_port.lower()}{sep}{rest}"
    if " " not in cleaned and re.match(r"^[a-z0-9-]+(?:\.[a-z0-9-]+)+(?:/[^\s]*)?$", cleaned_low):
        host_part, sep, rest = cleaned.partition("/")
        return f"https://{host_part.lower()}{sep}{rest}"
    if explicit_site and re.match(r"^[a-z0-9][a-z0-9 -]{0,40}$", cleaned_low):
        slug = cleaned_low.replace(" ", "")
        if slug:
            return f"https://www.{slug}.com"
    return None


_START_APPS_LOCK = threading.Lock()
_START_APPS_CACHE: Tuple[float, List[Dict[str, str]]] = (0.0, [])


def _index_windows_start_apps(force: bool = False) -> List[Dict[str, str]]:
    """Index installed Windows Start Menu shortcuts and UWP/Store apps (cached 5 minutes)."""
    global _START_APPS_CACHE
    now = time.time()
    with _START_APPS_LOCK:
        if not force and _START_APPS_CACHE[1] and (now - _START_APPS_CACHE[0]) < 300.0:
            return _START_APPS_CACHE[1]

    if sys.platform != "win32":
        return []

    try:
        from sunday import native_bridge

        native_apps = native_bridge.index_windows_start_apps()
        if native_apps:
            with _START_APPS_LOCK:
                _START_APPS_CACHE = (time.time(), native_apps)
            return native_apps
    except Exception as exc:
        logger.debug("Ignored error in _index_windows_start_apps: %s", exc)

    import json
    import subprocess

    entries: Dict[str, Dict[str, str]] = {}
    lnk_dirs = [
        os.path.expandvars(r"%APPDATA%\Microsoft\Windows\Start Menu\Programs"),
        os.path.expandvars(r"%PROGRAMDATA%\Microsoft\Windows\Start Menu\Programs"),
        os.path.expandvars(r"%USERPROFILE%\Desktop"),
        os.path.expandvars(r"%PUBLIC%\Desktop"),
    ]
    for root in lnk_dirs:
        if not root or not os.path.isdir(root):
            continue
        for dirpath, _, filenames in os.walk(root):
            for fn in filenames:
                if not fn.lower().endswith(".lnk"):
                    continue
                stem = os.path.splitext(fn)[0].strip()
                low = stem.lower()
                if not stem or "uninstall" in low or "uninst" in low:
                    continue
                entries.setdefault(low, {"name": stem, "kind": "lnk", "target": os.path.join(dirpath, fn)})

    try:
        creation = 0x08000000
        out = subprocess.check_output(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; Get-StartApps | ConvertTo-Json -Compress",
            ],
            encoding="utf-8",
            errors="replace",
            timeout=5,
            creationflags=creation,
        )
        raw_apps = json.loads(out or "[]")
        if isinstance(raw_apps, dict):
            raw_apps = [raw_apps]
        for item in raw_apps:
            name = str(item.get("Name") or "").strip()
            app_id = str(item.get("AppID") or "").strip()
            low = name.lower()
            if not name or not app_id or "uninstall" in low or "uninst" in low:
                continue
            entries.setdefault(low, {"name": name, "kind": "uwp", "target": app_id})
    except Exception as exc:
        logger.debug("Ignored error in _index_windows_start_apps: %s", exc)

    result = list(entries.values())
    with _START_APPS_LOCK:
        _START_APPS_CACHE = (time.time(), result)
    return result


def _find_start_menu_app(query: str, *, entries: Optional[List[Dict[str, str]]] = None) -> Optional[Dict[str, str]]:
    needle = re.sub(r"\s+", " ", (query or "").strip().lower())
    if not needle or len(needle) < 2:
        return None
    apps = entries if entries is not None else _index_windows_start_apps()
    if not apps:
        return None
    for e in apps:
        if e["name"].lower() == needle:
            return e
    prefix_hits = [e for e in apps if e["name"].lower().startswith(needle)]
    if prefix_hits:
        return min(prefix_hits, key=lambda x: len(x["name"]))
    word_pat = re.compile(rf"\b{re.escape(needle)}\b", re.IGNORECASE)
    word_hits = [e for e in apps if word_pat.search(e["name"])]
    if word_hits:
        return min(word_hits, key=lambda x: len(x["name"]))
    sub_hits = [e for e in apps if needle in e["name"].lower()]
    if sub_hits:
        return min(sub_hits, key=lambda x: len(x["name"]))
    best: Optional[Tuple[float, Dict[str, str]]] = None
    for e in apps:
        score = SequenceMatcher(None, needle, e["name"].lower()).ratio()
        if best is None or score > best[0]:
            best = (score, e)
    if best and best[0] >= 0.72:
        return best[1]
    return None


def _launch_start_menu_app(entry: Dict[str, str]) -> str:
    import subprocess

    kind = entry.get("kind")
    target = entry.get("target") or ""
    if kind == "lnk" and target:
        os.startfile(target)
        return target
    if kind == "uwp" and target:
        creation = 0x00000008 | 0x08000000 if sys.platform == "win32" else 0
        subprocess.Popen(["explorer.exe", f"shell:AppsFolder\\{target}"], creationflags=creation)
        return target
    return ""


def _find_registry_app_path(app_name: str) -> Optional[str]:
    """Lookup any installed Windows app via PATH or HKCU/HKLM App Paths registry keys."""
    import shutil

    slug = re.sub(r"[^a-z0-9_+.-]+", "", (app_name or "").strip().lower())
    if not slug:
        return None
    exe_names = [slug] if slug.endswith(".exe") else [f"{slug}.exe", slug]
    for en in exe_names:
        found = shutil.which(en)
        if found:
            return found
    if sys.platform != "win32":
        return None
    try:
        import winreg

        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            for en in exe_names:
                subkey = rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{en}"
                try:
                    with winreg.OpenKey(hive, subkey, 0, winreg.KEY_READ) as key:
                        val, _ = winreg.QueryValueEx(key, "")
                        cleaned = str(val or "").strip().strip('"')
                        if cleaned and os.path.isfile(cleaned):
                            return cleaned
                except OSError:
                    continue
    except Exception as exc:
        logger.debug("Ignored error in _find_registry_app_path: %s", exc)
    return None


def _spawn_local_exe(exe_path: str, extra_args: Optional[List[str]] = None) -> Optional[str]:
    import subprocess

    creation = 0x00000008 | 0x08000000 if sys.platform == "win32" else 0
    base = os.path.basename(exe_path).lower()
    if sys.platform == "win32" and not extra_args and (base.endswith(".msc") or base in {"taskmgr.exe", "regedit.exe"}):
        try:
            os.startfile(exe_path)
            return exe_path
        except Exception as exc:
            logger.debug("Ignored error in _spawn_local_exe: %s", exc)
    cmd = [exe_path, *(extra_args or [])]
    try:
        subprocess.Popen(cmd, creationflags=creation)
        return exe_path
    except OSError as exc:
        if sys.platform == "win32" and getattr(exc, "winerror", None) in {193, 740}:
            try:
                os.startfile(exe_path)
                return exe_path
            except Exception:
                return None
        return None
    except Exception as exc:
        import logging

        logging.getLogger("sunday.desktop.fast_actor").debug("_cdp_click_dom_element failed: %r", exc)
        return None


def _launch_local_app(target: str) -> Optional[str]:
    import shutil

    low = re.sub(r"\s+", " ", (target or "").strip().lower())
    extra_args = ["--remote-debugging-port=9222"] if low in {"brave", "brave browser", "browser"} else None
    candidates = _KNOWN_APP_EXES.get(low)
    if candidates:
        for cand in candidates:
            expanded = os.path.expandvars(cand)
            exe_path = expanded if os.path.isfile(expanded) else shutil.which(expanded)
            if exe_path:
                launched = _spawn_local_exe(exe_path, extra_args=extra_args)
                if launched:
                    return launched
    reg_path = _find_registry_app_path(low)
    if reg_path:
        return _spawn_local_exe(reg_path, extra_args=extra_args)
    return None


def _win32_scroll(delta: int) -> None:
    if sys.platform != "win32":
        return
    ctypes.windll.user32.mouse_event(_MOUSEEVENTF_WHEEL, 0, 0, int(delta), 0)


def _win32_hscroll(delta: int) -> None:
    if sys.platform != "win32":
        return
    ctypes.windll.user32.mouse_event(_MOUSEEVENTF_HWHEEL, 0, 0, int(delta), 0)


_EXTENDED_VKS = frozenset({0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2D, _VK_DELETE})


def _win32_hotkey(*vks: int) -> None:
    if sys.platform != "win32":
        return
    user32 = ctypes.windll.user32
    for vk in vks:
        scan = user32.MapVirtualKeyW(vk, 0)
        flags = 0x0001 if vk in _EXTENDED_VKS else 0  # KEYEVENTF_EXTENDEDKEY
        user32.keybd_event(vk, scan, flags, 0)
    time.sleep(0.012)
    for vk in reversed(vks):
        scan = user32.MapVirtualKeyW(vk, 0)
        flags = (0x0001 if vk in _EXTENDED_VKS else 0) | _KEYEVENTF_KEYUP
        user32.keybd_event(vk, scan, flags, 0)


_SPOKEN_NUM_ONES: Dict[str, int] = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11,
    "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16,
    "seventeen": 17, "eighteen": 18, "nineteen": 19,
}
_SPOKEN_NUM_TENS: Dict[str, int] = {
    "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50,
    "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90,
}


def _parse_spoken_number(raw: str) -> Optional[int]:
    txt = re.sub(r"[^a-z0-9\s-]", "", (raw or "").strip().lower()).replace("-", " ")
    txt = re.sub(r"\s+", " ", txt).strip()
    if not txt:
        return None
    if txt.isdigit():
        return int(txt)
    if txt in _SPOKEN_NUM_ONES:
        return _SPOKEN_NUM_ONES[txt]
    if txt in _SPOKEN_NUM_TENS:
        return _SPOKEN_NUM_TENS[txt]
    parts = txt.split()
    if len(parts) == 2 and parts[0] in _SPOKEN_NUM_TENS and parts[1] in _SPOKEN_NUM_ONES:
        return _SPOKEN_NUM_TENS[parts[0]] + _SPOKEN_NUM_ONES[parts[1]]
    return None


_MATCH_STOPWORDS = frozenset({
    "the", "a", "an", "on", "in", "to", "of", "for", "and", "or", "is",
    "this", "that", "video", "link", "page", "button", "tab",
})
_CHROME_LINK_SKIP = frozenset({
    "home", "shorts", "subscriptions", "you", "history", "library",
    "skip navigation", "youtube home", "sign in", "create", "notifications",
    "trending", "music", "gaming", "news", "sports", "all", "live",
    "podcasts", "recently uploaded", "watched", "new to you", "brave", "settings",
})
_POSITIONAL_LINK_INDEX: Dict[str, int] = {
    "first": 1, "1st": 1, "one": 1, "1": 1, "this": 1,
    "second": 2, "2nd": 2, "two": 2, "2": 2,
    "third": 3, "3rd": 3, "three": 3, "3": 3,
    "fourth": 4, "4th": 4, "four": 4, "4": 4,
    "fifth": 5, "5th": 5, "five": 5, "5": 5,
}


def _match_control(
    target: str,
    controls: List[Dict[str, Any]],
    *,
    preferred_type: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    needle = re.sub(r"\s+", " ", (target or "").strip().lower())
    filtered = _filter_valid_uia_controls(controls)
    if not needle or not filtered:
        return None
    q_all = re.findall(r"[a-z0-9]+", needle)
    q_tokens = [t for t in q_all if t not in _MATCH_STOPWORDS] or q_all
    best: Optional[Tuple[float, Dict[str, Any]]] = None
    for ctrl in filtered:
        name_low = ctrl["name"].lower()
        if name_low == needle:
            if not preferred_type:
                return ctrl
            score = 1.0
        elif needle in name_low or name_low in needle:
            score = 0.9 + (min(len(needle), len(name_low)) / max(1, max(len(needle), len(name_low)))) * 0.09
        else:
            seq_score = SequenceMatcher(None, needle, name_low).ratio()
            tok_score_weighted = 0.0
            name_tokens = re.findall(r"[a-z0-9]+", name_low)
            if q_tokens and name_tokens:
                tok_scores = [
                    max(
                        (
                            1.0
                            if (qt == ct or (min(len(qt), len(ct)) >= 4 and (qt in ct or ct in qt)))
                            else SequenceMatcher(None, qt, ct).ratio()
                        )
                        for ct in name_tokens
                    )
                    for qt in q_tokens
                ]
                hits = sum(1 for ts in tok_scores if ts >= 0.72)
                avg_tok = sum(tok_scores) / len(q_tokens)
                if (len(q_tokens) >= 2 and hits >= 2) or (len(q_tokens) == 1 and tok_scores[0] >= 0.82):
                    tok_score_weighted = min(0.89, 0.55 + 0.34 * avg_tok)
            score = max(seq_score if seq_score >= 0.66 else 0.0, tok_score_weighted)
        if score >= 0.45:
            if preferred_type and ctrl.get("control_type") == preferred_type:
                score += 0.03
            elif ctrl.get("control_type") in {"Hyperlink", "Button", "TabItem"}:
                score = min(0.999, score + 0.001)
        if best is None or score > best[0]:
            best = (score, ctrl)
    if best and best[0] >= 0.45:
        return best[1]
    return None


def _select_positional_content_link(
    controls: List[Dict[str, Any]],
    index: int,
    meta: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    """Select the Nth (1-based) visible content link/video, skipping browser chrome & sidebar nav."""
    controls = _filter_valid_uia_controls(controls)
    if not controls:
        return None
    pool = [c for c in controls if c.get("control_type") == "Hyperlink"]
    if not pool:
        pool = [c for c in controls if c.get("control_type") == "ListItem"]
    if not pool:
        return None

    win_rect = (meta or {}).get("window_rect") if isinstance((meta or {}).get("window_rect"), (list, tuple)) else None
    win_left = int(win_rect[0]) if win_rect and len(win_rect) == 4 else 0
    win_top = int(win_rect[1]) if win_rect and len(win_rect) == 4 else 0
    filtered: List[Dict[str, Any]] = []
    seen_names: set[str] = set()
    for ctrl in pool:
        name = str(ctrl.get("name") or "").strip()
        if len(name) < 4:
            continue
        name_low = name.lower()
        if name_low in _CHROME_LINK_SKIP:
            continue
        rect = ctrl.get("rect")
        if isinstance(rect, (list, tuple)) and len(rect) == 4:
            left, top, right, bottom = int(rect[0]), int(rect[1]), int(rect[2]), int(rect[3])
            if top < win_top + 110 or left < win_left + 8 or (right - left) < 60 or (bottom - top) < 14:
                continue
        center = ctrl.get("center") or [0, 0]
        cx, cy = int(center[0]), int(center[1])
        if name_low in seen_names:
            continue
        if any(abs(cx - int(ex["center"][0])) < 25 and abs(cy - int(ex["center"][1])) < 25 for ex in filtered):
            continue
        seen_names.add(name_low)
        filtered.append(ctrl)

    if not filtered:
        return None
    filtered.sort(key=lambda c: (int(c["center"][1]) // 40, int(c["center"][0])))
    if index < 0:
        return filtered[-1]
    if 1 <= index <= len(filtered):
        return filtered[index - 1]
    return None


_REPEATED_LOOP_RE = re.compile(
    r"\b([a-z0-9']+(?:\s+[a-z0-9']+){0,4})(?:[,\s.!?]+\1){2,}[,\s.!?]*",
    re.IGNORECASE,
)
_FULL_HALLUCINATION_RES = (
    re.compile(r"^\s*thanks?\s+for\s+(?:watching|listening|your\s+time)[\s.!?,]*$", re.IGNORECASE),
    re.compile(r"^\s*(?:subs?|subtitles?)\s+(?:by|from)\b[\s\S]*$", re.IGNORECASE),
    re.compile(r".*\b(?:subs?|subtitles?|captions?)\b.*www\.[a-z0-9.-]+\.[a-z]{2,}.*", re.IGNORECASE),
    re.compile(r"^\s*amara\.org[\s\S]*$", re.IGNORECASE),
    re.compile(r"^\s*we'?ll\s+(?:see\s+you|be\s+right\s+back)[\s\S]*$", re.IGNORECASE),
    re.compile(r"^\s*see\s+you\s+(?:in\s+the\s+next|next\s+(?:time|week|video))[\s\S]*$", re.IGNORECASE),
    re.compile(r"^\s*(?:please\s+)?(?:like|comment)\s+and\s+subscribe[\s\S]*$", re.IGNORECASE),
    re.compile(r"^\s*have\s+a\s+(?:good\s+one|nice\s+day|great\s+day)[\s.!?,]*$", re.IGNORECASE),
    re.compile(r"^\s*[\d\s,.\-!?]+$"),
)
_OUTRO_SENTENCE_RE = re.compile(
    r"[.!?]+\s*(?:"
    r"we'?ll\s+(?:see\s+you|be\s+right\s+back)[\s\S]*|"
    r"see\s+you\s+(?:in\s+the\s+next|next\s+(?:time|week|video))[\s\S]*|"
    r"thank\s+you\s+for\s+(?:your\s+time|watching|listening)[\s\S]*|"
    r"(?:subs?|subtitles?)\s+(?:by|from)[\s\S]*|"
    r"have\s+a\s+(?:good\s+one|nice\s+day|great\s+day)[\s\S]*|"
    r"to\s+be\s+able\s+to\s+do\s+it[\s\S]*"
    r")$",
    re.IGNORECASE,
)
_TRAILING_FILLER_TAG_RE = re.compile(
    r"(?:[.!]+\s*(?:you|thank\s+you|thanks|okay|ok|good|all\s+right|alright|no|yeah|uh|um|up|\.+))+[.!?\s]*$",
    re.IGNORECASE,
)
_LEADING_CONV_PREFIX_RE = re.compile(
    r"^(?:"
    r"(?:yes|yeah|yep|okay|ok|hey|well|actually|no\s+wait|then|also|so)[,\s]+|"
    r"first,\s+|first\s+(?=(?:open|launch|start|go|click|tap|switch|scroll|search|show|close|minimize|maximize|copy|paste|type)\b)|"
    r"(?:you(?:'ll|\s+will)\s+|now\s+|let'?s\s+)|"
    r"(?:i\s+(?:need|want|told|asked)\s+you\s+to|please\s+go\s+ahead\s+and|go\s+ahead\s+and|can\s+you|could\s+you|would\s+you|will\s+you|please|just|kindly)\s+"
    r")+",
    re.IGNORECASE,
)


def _clean_wake_transcript(text: str) -> str:
    """Scrub Whisper repetition loops, YouTube/subtitle hallucinations, and silent-tail filler artifacts."""
    cleaned = re.sub(r"\s+", " ", (text or "").strip())
    if not cleaned:
        return ""
    if any(pat.match(cleaned) for pat in _FULL_HALLUCINATION_RES):
        return ""
    cleaned = _REPEATED_LOOP_RE.sub(" ", cleaned)
    cleaned = re.sub(r"(?:\s*\.\s*){2,}$", "", cleaned).strip()
    cleaned = _OUTRO_SENTENCE_RE.sub("", cleaned).strip()
    if any(ch in cleaned for ch in (".", "!", "?")):
        stripped = _TRAILING_FILLER_TAG_RE.sub("", cleaned).strip()
        if stripped:
            cleaned = stripped
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" ,.;\t\r\n")
    if not cleaned or any(pat.match(cleaned) for pat in _FULL_HALLUCINATION_RES):
        return ""
    return cleaned


def _normalize_voice_command(command: str) -> str:
    """Normalize conversational wrappers and STT punctuation around direct desktop voice commands."""
    cleaned = _clean_wake_transcript(command)
    if not cleaned:
        return ""
    norm = _LEADING_CONV_PREFIX_RE.sub("", cleaned).strip()
    if not norm:
        norm = cleaned
    norm = re.sub(r"^clothes[,;:\s]+", "close ", norm, flags=re.IGNORECASE)
    norm = re.sub(r"^closest\s+tab\b", "close this tab", norm, flags=re.IGNORECASE)
    norm = re.sub(r"^close\s+desktop\s+(?:2|too|to)\b", "close this tab", norm, flags=re.IGNORECASE)
    norm = re.sub(r"\b(?:get|kid|kit)\s+(status|branch|log|diff)\b", r"git \1", norm, flags=re.IGNORECASE)
    norm = re.sub(
        r"^(open|launch|start|show|focus|go\s+to|switch\s+to|click\s+on|tap\s+on|select|close|minimize|maximize)[,;:]+\s+",
        r"\1 ",
        norm,
        flags=re.IGNORECASE,
    )
    norm = re.sub(
        r"^(open|launch|start|show|focus|go\s+to|navigate\s+to|visit)\s+my\s+",
        r"\1 ",
        norm,
        flags=re.IGNORECASE,
    )
    norm = re.sub(r"(\w)'s\s+tab\b", r"\1 tab", norm, flags=re.IGNORECASE)
    if any(ch in norm for ch in (".", "!")):
        tail_stripped = _TRAILING_FILLER_TAG_RE.sub("", norm).strip(" ,.;\t\r\n")
        if tail_stripped:
            norm = tail_stripped
    norm = re.sub(r"[\s,]+(?:please|for\s+me|right\s+now|again)\s*[.!?]*$", "", norm, flags=re.IGNORECASE).strip()
    if not re.search(r"\bsearch\b", norm, re.IGNORECASE):
        m_in_brave = re.match(
            r"^((?:open|launch|start|show|go\s+to|visit|navigate\s+to)\s+.+?)\s+(?:in|on)\s+brave[.!?]*$",
            norm,
            re.IGNORECASE,
        )
        if m_in_brave:
            norm = m_in_brave.group(1).strip()
    return norm or cleaned


def _execute_fast_core(
    clean: str,
    low: str,
    meta: Dict[str, Any],
    t0: float,
    *,
    dry_run: bool = False,
) -> Dict[str, Any]:
    """Core pattern dispatcher for normalized fast screen commands."""

    # 1. Explicit coordinate tap: "tap at 500 300" / "click 500, 300"
    m_xy = re.match(r"^(?:tap|click)\s+(?:at\s+)?(\d{1,4})\s*[,\sx]+\s*(\d{1,4})$", low)
    if m_xy:
        x, y = int(m_xy.group(1)), int(m_xy.group(2))
        if not dry_run:
            _win32_click(x, y)
        return {
            "handled_fast": True,
            "action": "tap_coords",
            "target": f"{x},{y}",
            "coords": [x, y],
            "window_title": meta["title"],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "summary": f"Tapped at ({x}, {y}).",
        }

    # Context awareness flags (no slow Win32 enumeration needed)
    proc_fg = str(meta.get("process_name") or "").lower()
    title_fg = str(meta.get("title") or "").lower()
    is_browser_fg = proc_fg in {"brave.exe", "chrome.exe", "msedge.exe", "firefox.exe"} or any(
        b in title_fg for b in ("brave", "chrome", "edge", "firefox", "youtube")
    )
    is_ide_fg = proc_fg in {"antigravity.exe", "code.exe"} or "antigravity" in title_fg or "visual studio code" in title_fg
    browser_scheme = (
        "chrome"
        if "chrome" in proc_fg or "google chrome" in title_fg
        else ("edge" if "edge" in proc_fg or "microsoft edge" in title_fg else "brave")
    )

    # 2. Universal scrolling, section jumping, PDF pagination & zoom
    has_chain_conj = bool(re.search(r"\s+(?:and\s+then|then|and)\s+|;\s+", low))

    if re.match(r"^(?:scroll|go|jump|back)\s+to\s+(?:the\s+)?top(?:\s+of\s+(?:the\s+)?(?:page|document|pdf))?[.!?]*$", low):
        if not dry_run:
            _win32_hotkey(_VK_CONTROL, _VK_HOME)
        return {
            "handled_fast": True,
            "action": "scroll_top",
            "target": "top",
            "coords": None,
            "window_title": meta["title"],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "summary": "Scrolled to the top.",
        }
    if re.match(r"^(?:scroll|go|jump)\s+to\s+(?:the\s+)?bottom(?:\s+of\s+(?:the\s+)?(?:page|document|pdf))?[.!?]*$", low):
        if not dry_run:
            _win32_hotkey(_VK_CONTROL, _VK_END)
        return {
            "handled_fast": True,
            "action": "scroll_bottom",
            "target": "bottom",
            "coords": None,
            "window_title": meta["title"],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "summary": "Scrolled to the bottom.",
        }
    if not has_chain_conj and re.match(r"^scroll\s+left(?:\s+more)?[.!?]*$", low):
        if not dry_run:
            _win32_hscroll(-480)
        return {
            "handled_fast": True,
            "action": "scroll_left",
            "target": "viewport",
            "coords": None,
            "window_title": meta["title"],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "summary": "Scrolled left.",
        }
    if not has_chain_conj and re.match(r"^scroll\s+right(?:\s+more)?[.!?]*$", low):
        if not dry_run:
            _win32_hscroll(480)
        return {
            "handled_fast": True,
            "action": "scroll_right",
            "target": "viewport",
            "coords": None,
            "window_title": meta["title"],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "summary": "Scrolled right.",
        }
    if not has_chain_conj and re.match(r"^(?:page\s+down|next\s+page)[.!?]*$", low):
        if not dry_run:
            _win32_hotkey(_VK_NEXT)
        return {
            "handled_fast": True,
            "action": "next_page" if "next page" in low else "page_down",
            "target": "page",
            "coords": None,
            "window_title": meta["title"],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "summary": "Moved to next page.",
        }
    if not has_chain_conj and re.match(r"^(?:page\s+up|(?:prev|previous)\s+page)[.!?]*$", low):
        if not dry_run:
            _win32_hotkey(_VK_PRIOR)
        return {
            "handled_fast": True,
            "action": "prev_page" if "page" in low and "up" not in low else "page_up",
            "target": "page",
            "coords": None,
            "window_title": meta["title"],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "summary": "Moved to previous page.",
        }

    m_goto_page = re.match(
        r"^(?:go|jump|skip|turn|move|open)\s+(?:to\s+)?page\s+([a-z0-9 -]+?)[.!?]*$",
        low,
    )
    if m_goto_page:
        pnum = _parse_spoken_number(m_goto_page.group(1))
        if pnum is not None and pnum >= 1:
            if not dry_run:
                _win32_hotkey(_VK_CONTROL, _VK_G)
                time.sleep(0.05)
                _win32_type_text(str(pnum))
                time.sleep(0.02)
                _win32_hotkey(_VK_RETURN)
            return {
                "handled_fast": True,
                "action": "go_to_page",
                "target": str(pnum),
                "coords": None,
                "window_title": meta["title"],
                "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "summary": f"Going to page {pnum}.",
            }

    if re.match(r"^zoom\s+in[.!?]*$", low):
        if not dry_run:
            _win32_hotkey(_VK_CONTROL, _VK_OEM_PLUS)
        return {
            "handled_fast": True,
            "action": "zoom_in",
            "target": "viewport",
            "coords": None,
            "window_title": meta["title"],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "summary": "Zoomed in.",
        }
    if re.match(r"^zoom\s+out[.!?]*$", low):
        if not dry_run:
            _win32_hotkey(_VK_CONTROL, _VK_OEM_MINUS)
        return {
            "handled_fast": True,
            "action": "zoom_out",
            "target": "viewport",
            "coords": None,
            "window_title": meta["title"],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "summary": "Zoomed out.",
        }
    if re.match(r"^(?:reset\s+zoom|actual\s+size|zoom\s+(?:100\s*%?|reset|default))[.!?]*$", low):
        if not dry_run:
            _win32_hotkey(_VK_CONTROL, _VK_0)
        return {
            "handled_fast": True,
            "action": "zoom_reset",
            "target": "viewport",
            "coords": None,
            "window_title": meta["title"],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "summary": "Reset zoom.",
        }

    m_find_page = re.match(
        r"^(?:find\s+(?:on\s+page|in\s+page|in\s+(?:this\s+)?(?:pdf|document|file))\s+(.+?)"
        r"|find\s+(.+?)\s+(?:on|in)\s+(?:this\s+|the\s+)?(?:page|pdf|document)"
        r"|search\s+(?:in\s+|on\s+)?(?:this\s+|the\s+)?(?:page|pdf|document)\s+(?:for\s+)?(.+?))[.!?]*$",
        clean,
        re.IGNORECASE,
    )
    if m_find_page:
        q_find = (m_find_page.group(1) or m_find_page.group(2) or m_find_page.group(3) or "").strip()
        if q_find:
            if not dry_run:
                _win32_hotkey(_VK_CONTROL, _VK_F)
                time.sleep(0.06)
                _win32_type_text(q_find)
                time.sleep(0.02)
                _win32_hotkey(_VK_RETURN)
            return {
                "handled_fast": True,
                "action": "find_on_page",
                "target": q_find,
                "coords": None,
                "window_title": meta["title"],
                "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "summary": f"Searching page for {q_find}.",
            }

    m_scroll_section = None if has_chain_conj else re.match(
        r"^(?:scroll|go|jump)\s+(?:down\s+)?to\s+(?:the\s+)?(.+?)[.!?]*$",
        clean,
        re.IGNORECASE,
    )
    if m_scroll_section and re.match(r"^scroll\b", low):
        sec_raw = re.sub(r"\s+(?:section|area|part)$", "", m_scroll_section.group(1).strip(), flags=re.IGNORECASE).strip()
        if sec_raw and sec_raw.lower() not in {"top", "bottom"}:
            kw = "Comments" if sec_raw.lower() in {"comment", "comments"} else sec_raw
            if not dry_run:
                _win32_hotkey(_VK_CONTROL, _VK_F)
                time.sleep(0.06)
                _win32_type_text(kw)
                time.sleep(0.02)
                _win32_hotkey(_VK_RETURN)
                time.sleep(0.04)
                _win32_hotkey(_VK_ESCAPE)
                _win32_scroll(-240)
            return {
                "handled_fast": True,
                "action": "scroll_to_section",
                "target": kw,
                "coords": None,
                "window_title": meta["title"],
                "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "summary": f"Scrolled to {kw}.",
            }

    if not has_chain_conj and re.search(r"\bscroll\s+down\b", low):
        mult = 4 if re.search(r"\b(?:a\s+lot|far|more|all\s+the\s+way|fast)\b", low) else (2 if "half" in low else 1)
        m_cnt = re.search(r"\b(\d+)\s+times\b", low)
        if m_cnt:
            mult = max(1, min(8, int(m_cnt.group(1))))
        if not dry_run:
            _win32_scroll(-480 * mult)
        return {
            "handled_fast": True,
            "action": "scroll_down",
            "target": "viewport",
            "coords": None,
            "window_title": meta["title"],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "summary": "Scrolled down.",
        }
    if not has_chain_conj and re.search(r"\bscroll\s+up\b", low):
        mult = 4 if re.search(r"\b(?:a\s+lot|far|more|all\s+the\s+way|fast)\b", low) else (2 if "half" in low else 1)
        m_cnt = re.search(r"\b(\d+)\s+times\b", low)
        if m_cnt:
            mult = max(1, min(8, int(m_cnt.group(1))))
        if not dry_run:
            _win32_scroll(480 * mult)
        return {
            "handled_fast": True,
            "action": "scroll_up",
            "target": "viewport",
            "coords": None,
            "window_title": meta["title"],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "summary": "Scrolled up.",
        }

    # 2b. Context-aware Settings ("open settings", "open browser settings", "open wifi settings")
    m_settings = re.match(
        r"^(?:(?:open|launch|show|go\s+to)\s+(?:the\s+)?)?"
        r"((?:(?:browser|brave|chrome|edge|windows|system|pc|wifi|wi-fi|network|bluetooth|display|sound|audio|battery|power|apps|privacy|storage|notification|notifications|update|windows\s+update|default\s+apps)\s+)?settings"
        r"|wifi|wi-fi|bluetooth|installed\s+apps|windows\s+update|default\s+apps)"
        r"(?:\s+(?:on|in)\s+(?:a\s+|the\s+)?(?:browser|brave|chrome|edge))?[.!?]*$",
        low,
    )
    if m_settings:
        s_key = m_settings.group(1).strip()
        if any(b in low for b in ("brave settings", "chrome settings", "edge settings", "browser settings", "on browser", "in browser", "on a browser", "in the browser", "on brave", "in brave", "on chrome", "in chrome", "on edge", "in edge")):
            target_scheme = (
                "chrome" if "chrome" in low else ("edge" if "edge" in low else ("brave" if "brave" in low else browser_scheme))
            )
            url = f"{target_scheme}://settings"
            if not dry_run:
                _open_url_in_browser(url, prefer_brave=True)
            return {
                "handled_fast": True,
                "action": "open_browser_settings",
                "target": url,
                "coords": None,
                "window_title": meta["title"],
                "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "summary": "Opened browser settings.",
            }
        if s_key in _WINDOWS_SETTINGS_URIS:
            uri = _WINDOWS_SETTINGS_URIS[s_key]
            if not dry_run and sys.platform == "win32":
                os.startfile(uri)
            return {
                "handled_fast": True,
                "action": "open_windows_settings",
                "target": uri,
                "coords": None,
                "window_title": meta["title"],
                "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "summary": f"Opened {s_key}.",
            }
        if s_key == "settings":
            if is_browser_fg:
                url = f"{browser_scheme}://settings"
                if not dry_run:
                    _open_url_in_browser(url, prefer_brave=True)
                return {
                    "handled_fast": True,
                    "action": "open_browser_settings",
                    "target": url,
                    "coords": None,
                    "window_title": meta["title"],
                    "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                    "summary": "Opened browser settings.",
                }
            if is_ide_fg:
                if not dry_run:
                    _win32_hotkey(_VK_CONTROL, _VK_OEM_COMMA)
                return {
                    "handled_fast": True,
                    "action": "open_app_settings",
                    "target": meta["title"] or "IDE",
                    "coords": None,
                    "window_title": meta["title"],
                    "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                    "summary": "Opened IDE settings.",
                }
            if not dry_run and sys.platform == "win32":
                os.startfile("ms-settings:")
            return {
                "handled_fast": True,
                "action": "open_windows_settings",
                "target": "ms-settings:",
                "coords": None,
                "window_title": meta["title"],
                "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "summary": "Opened Windows settings.",
            }

    # 2c. Universal browser & YouTube media shortcuts
    if re.match(r"^(?:open|show)\s+(?:(?:browser|brave|chrome|edge)\s+)?history$|^browser\s+history$", low):
        req_b = "chrome" if "chrome" in low else ("edge" if "edge" in low else ("brave" if "brave" in low else None))
        if req_b or not is_browser_fg:
            hist_scheme = req_b or browser_scheme
            hist_url = f"{hist_scheme}://history"
            if not dry_run:
                _open_url_in_browser(hist_url, prefer_brave=True, browser=req_b)
            return {
                "handled_fast": True,
                "action": "open_history",
                "target": hist_url,
                "coords": None,
                "window_title": meta["title"],
                "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "summary": "Opened browser history.",
            }
        if not dry_run:
            _win32_hotkey(_VK_CONTROL, _VK_H)
        return {
            "handled_fast": True,
            "action": "open_history",
            "target": "history",
            "coords": None,
            "window_title": meta["title"],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "summary": "Opened browser history.",
        }
    if re.match(r"^(?:open|show)\s+(?:browser\s+|brave\s+|chrome\s+|edge\s+)?bookmarks?$|^browser\s+bookmarks?$", low):
        req_b = "chrome" if "chrome" in low else ("edge" if "edge" in low else ("brave" if "brave" in low else None))
        if req_b or "browser" in low or not is_browser_fg:
            bm_scheme = req_b or browser_scheme
            bm_url = "edge://favorites" if bm_scheme == "edge" else f"{bm_scheme}://bookmarks"
            if not dry_run:
                _open_url_in_browser(bm_url, prefer_brave=True, browser=req_b)
            return {
                "handled_fast": True,
                "action": "open_bookmarks",
                "target": bm_url,
                "coords": None,
                "window_title": meta["title"],
                "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "summary": "Opened bookmarks.",
            }
        if not dry_run:
            _win32_hotkey(_VK_CONTROL, _VK_SHIFT, _VK_O)
        return {
            "handled_fast": True,
            "action": "open_bookmarks",
            "target": "bookmarks",
            "coords": None,
            "window_title": meta["title"],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "summary": "Opened bookmarks.",
        }
    if re.match(r"^(?:open|show)\s+(?:the\s+)?(?:(?:browser|brave|chrome|edge)\s+downloads|downloads\s+page)$|^browser\s+downloads$", low):
        req_b = "chrome" if "chrome" in low else ("edge" if "edge" in low else ("brave" if "brave" in low else None))
        dl_scheme = req_b or browser_scheme
        dl_url = f"{dl_scheme}://downloads"
        if req_b or not is_browser_fg or "page" in low or "browser" in low or any(b in low for b in ("brave", "chrome", "edge")):
            if not dry_run:
                _open_url_in_browser(dl_url, prefer_brave=True, browser=req_b)
            return {
                "handled_fast": True,
                "action": "open_downloads",
                "target": dl_url,
                "coords": None,
                "window_title": meta["title"],
                "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "summary": "Opened browser downloads.",
            }
        if not dry_run:
            _win32_hotkey(_VK_CONTROL, _VK_J)
        return {
            "handled_fast": True,
            "action": "open_downloads",
            "target": "downloads",
            "coords": None,
            "window_title": meta["title"],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "summary": "Opened browser downloads.",
        }
    if re.match(r"^(?:open|show|manage)\s+(?:browser\s+|brave\s+|chrome\s+|edge\s+)?extensions$", low):
        ext_scheme = "chrome" if "chrome" in low else ("edge" if "edge" in low else browser_scheme)
        ext_url = f"{ext_scheme}://extensions"
        if not dry_run:
            _open_url_in_browser(ext_url, prefer_brave=True)
        return {
            "handled_fast": True,
            "action": "open_extensions",
            "target": ext_url,
            "coords": None,
            "window_title": meta["title"],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "summary": "Opened extensions.",
        }
    if re.match(r"^(?:open|show|toggle|close)\s+(?:the\s+)?(?:developer\s+tools|devtools|dev\s+tools)$|^inspect\s+element$", low):
        if not dry_run:
            _win32_hotkey(_VK_CONTROL, _VK_SHIFT, _VK_I)
        return {
            "handled_fast": True,
            "action": "open_devtools",
            "target": "devtools",
            "coords": None,
            "window_title": meta["title"],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "summary": "Toggled developer tools.",
        }
    if re.match(r"^(?:view|show|open)\s+(?:the\s+)?page\s+source$", low):
        if not dry_run:
            _win32_hotkey(_VK_CONTROL, _VK_U)
        return {
            "handled_fast": True,
            "action": "view_source",
            "target": "source",
            "coords": None,
            "window_title": meta["title"],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "summary": "Opened page source.",
        }
    if re.match(r"^(?:hard\s+(?:refresh|reload)|force\s+(?:refresh|reload))(?:\s+(?:the\s+|this\s+)?(?:page|tab))?$", low):
        if not dry_run:
            _win32_hotkey(_VK_CONTROL, _VK_SHIFT, _VK_R)
        return {
            "handled_fast": True,
            "action": "hard_refresh",
            "target": meta["title"] or "page",
            "coords": None,
            "window_title": meta["title"],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "summary": "Hard refreshed page.",
        }
    if re.match(r"^print\s+(?:this\s+|the\s+)?page$", low):
        if not dry_run:
            _win32_hotkey(_VK_CONTROL, _VK_P)
        return {
            "handled_fast": True,
            "action": "print_page",
            "target": meta["title"] or "page",
            "coords": None,
            "window_title": meta["title"],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "summary": "Opened print dialog.",
        }
    if re.match(r"^save\s+(?:this\s+|the\s+)?page$", low):
        if not dry_run:
            _win32_hotkey(_VK_CONTROL, _VK_S)
        return {
            "handled_fast": True,
            "action": "save_page",
            "target": meta["title"] or "page",
            "coords": None,
            "window_title": meta["title"],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "summary": "Opened save page dialog.",
        }
    if re.match(r"^bookmark\s+(?:this\s+|the\s+)?(?:page|site|tab)$", low):
        if not dry_run:
            _win32_hotkey(_VK_CONTROL, _VK_D)
        return {
            "handled_fast": True,
            "action": "bookmark_page",
            "target": meta["title"] or "page",
            "coords": None,
            "window_title": meta["title"],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "summary": "Bookmarked this page.",
        }
    if re.match(r"^(?:reopen|restore)\s+(?:last\s+|the\s+)?closed\s+tab$|^undo\s+close\s+tab$", low):
        if not dry_run:
            _win32_hotkey(_VK_CONTROL, _VK_SHIFT, _VK_T)
        return {
            "handled_fast": True,
            "action": "reopen_tab",
            "target": "tab",
            "coords": None,
            "window_title": meta["title"],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "summary": "Reopened closed tab.",
        }
    if re.match(r"^(?:open\s+)?(?:new\s+)?(?:incognito|private)\s*(?:window|tab|mode)?(?:\s+(?:in|on)\s+(brave|chrome|edge|firefox))?$", low):
        m_inc = re.search(r"\b(?:in|on)\s+(brave|chrome|edge|firefox)$", low)
        req_b = m_inc.group(1) if m_inc else None
        if not dry_run:
            if is_browser_fg and (req_b is None or req_b == browser_scheme):
                _win32_hotkey(_VK_CONTROL, _VK_SHIFT, _VK_N)
            else:
                b_target = req_b or browser_scheme
                b_exe = _find_browser_exe(b_target)
                if b_exe:
                    import subprocess

                    flag = "--inprivate" if b_target == "edge" else ("--private-window" if b_target == "firefox" else "--incognito")
                    creation = 0x00000008 | 0x08000000 if sys.platform == "win32" else 0
                    subprocess.Popen([b_exe, flag], creationflags=creation)
                else:
                    _win32_hotkey(_VK_CONTROL, _VK_SHIFT, _VK_N)
        return {
            "handled_fast": True,
            "action": "open_incognito",
            "target": req_b or "incognito",
            "coords": None,
            "window_title": meta["title"],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "summary": "Opened private window.",
        }
    if re.match(r"^(?:open\s+)?(?:a\s+)?new\s+window$", low):
        if not dry_run:
            _win32_hotkey(_VK_CONTROL, _VK_N)
        return {
            "handled_fast": True,
            "action": "new_window",
            "target": "window",
            "coords": None,
            "window_title": meta["title"],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "summary": "Opened new window.",
        }
    if re.match(r"^(?:focus|click|select|open)\s+(?:the\s+)?address\s+bar$|^select\s+(?:the\s+)?url$", low):
        if not dry_run:
            _win32_hotkey(_VK_CONTROL, _VK_L)
        return {
            "handled_fast": True,
            "action": "focus_address_bar",
            "target": "address_bar",
            "coords": None,
            "window_title": meta["title"],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "summary": "Focused address bar.",
        }
    if re.match(r"^copy\s+(?:the\s+|current\s+)?(?:url|link|address)$", low):
        if not dry_run:
            _win32_hotkey(_VK_CONTROL, _VK_L)
            time.sleep(0.07)
            _win32_hotkey(_VK_CONTROL, _VK_C)
            time.sleep(0.025)
        return {
            "handled_fast": True,
            "action": "copy_url",
            "target": "clipboard",
            "coords": None,
            "window_title": meta["title"],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "summary": "Copied current URL.",
        }
    if re.match(r"^(?:(?:enter|exit|toggle)\s+)?full\s*screen$", low):
        if not dry_run:
            _win32_hotkey(_VK_F if "youtube" in title_fg else _VK_F11)
        return {
            "handled_fast": True,
            "action": "toggle_fullscreen",
            "target": meta["title"] or "window",
            "coords": None,
            "window_title": meta["title"],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "summary": "Toggled fullscreen.",
        }
    if re.match(r"^(?:(?:toggle|turn\s+on|turn\s+off)\s+)?(?:captions|subtitles)$", low):
        if not dry_run:
            _win32_hotkey(_VK_C)
        return {
            "handled_fast": True,
            "action": "toggle_captions",
            "target": "captions",
            "coords": None,
            "window_title": meta["title"],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "summary": "Toggled captions.",
        }
    if re.match(r"^(?:toggle\s+)?theater\s+mode$", low):
        if not dry_run:
            _win32_hotkey(_VK_T)
        return {
            "handled_fast": True,
            "action": "theater_mode",
            "target": "video",
            "coords": None,
            "window_title": meta["title"],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "summary": "Toggled theater mode.",
        }
    if re.match(r"^(?:seek|skip|fast)\s+forward(?:\s+10\s+seconds)?$", low):
        if not dry_run:
            _win32_hotkey(_VK_L if "youtube" in title_fg else _VK_RIGHT)
        return {
            "handled_fast": True,
            "action": "seek_forward",
            "target": "media",
            "coords": None,
            "window_title": meta["title"],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "summary": "Skipped forward.",
        }
    if re.match(r"^(?:rewind|seek\s+back|skip\s+back)(?:\s+10\s+seconds)?$", low):
        if not dry_run:
            _win32_hotkey(_VK_J if "youtube" in title_fg else _VK_LEFT)
        return {
            "handled_fast": True,
            "action": "seek_backward",
            "target": "media",
            "coords": None,
            "window_title": meta["title"],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "summary": "Rewound playback.",
        }

    # 3. Fast navigation shortcuts
    if re.match(r"^(?:go\s+)?back$|^navigate\s+back$", low):
        if not dry_run:
            _win32_hotkey(_VK_MENU, _VK_LEFT)
        return {
            "handled_fast": True,
            "action": "navigate_back",
            "target": meta["title"] or "window",
            "coords": None,
            "window_title": meta["title"],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "summary": "Navigated back.",
        }
    if re.match(r"^(?:go\s+)?forward$|^navigate\s+forward$", low):
        if not dry_run:
            _win32_hotkey(_VK_MENU, _VK_RIGHT)
        return {
            "handled_fast": True,
            "action": "navigate_forward",
            "target": meta["title"] or "window",
            "coords": None,
            "window_title": meta["title"],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "summary": "Navigated forward.",
        }
    if not has_chain_conj and re.search(r"\bnext\s+tab\b", low):
        if not dry_run:
            _win32_hotkey(_VK_CONTROL, _VK_TAB)
        return {
            "handled_fast": True,
            "action": "next_tab",
            "target": "tab",
            "coords": None,
            "window_title": meta["title"],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "summary": "Switched to next tab.",
        }
    if not has_chain_conj and re.search(r"\b(?:prev|previous)\s+tab\b", low):
        if not dry_run:
            _win32_hotkey(_VK_CONTROL, _VK_SHIFT, _VK_TAB)
        return {
            "handled_fast": True,
            "action": "prev_tab",
            "target": "tab",
            "coords": None,
            "window_title": meta["title"],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "summary": "Switched to previous tab.",
        }
    if not has_chain_conj and re.match(
        r"^(?:close|shut)\s+(?:(?:the|this|that|current|active|open|existing)\s+)*tab(?:\s+(?:that(?:'s|\s+is)\s+open|right\s+now|currently\s+open|from\s+(?:above|top)))?[.!?]*$",
        low,
    ):
        if not dry_run:
            _win32_hotkey(_VK_CONTROL, _VK_W)
        return {
            "handled_fast": True,
            "action": "close_tab",
            "target": "tab",
            "coords": None,
            "window_title": meta["title"],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "summary": "Closed current tab.",
        }
    if re.match(r"^(?:press\s+)?enter$", low):
        if not dry_run:
            _win32_hotkey(_VK_RETURN)
        return {
            "handled_fast": True,
            "action": "press_enter",
            "target": "keyboard",
            "coords": None,
            "window_title": meta["title"],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "summary": "Pressed Enter.",
        }
    if re.match(r"^(?:press\s+)?(?:esc|escape)$", low):
        if not dry_run:
            _win32_hotkey(_VK_ESCAPE)
        return {
            "handled_fast": True,
            "action": "press_escape",
            "target": "keyboard",
            "coords": None,
            "window_title": meta["title"],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "summary": "Pressed Escape.",
        }

    # 3a-2. Clipboard, editing, browser shortcuts & voice typing
    if re.match(r"^(?:copy|copy\s+(?:this|that|it|text|selection|selected\s+text))[.!?]*$", low):
        if not dry_run:
            _win32_hotkey(_VK_CONTROL, _VK_C)
        return {
            "handled_fast": True,
            "action": "copy_text",
            "target": "clipboard",
            "coords": None,
            "window_title": meta["title"],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "summary": "Copied.",
        }
    if re.match(r"^(?:paste|paste\s+(?:this|that|it|text|here|clipboard))[.!?]*$", low):
        if not dry_run:
            _win32_hotkey(_VK_CONTROL, _VK_V)
        return {
            "handled_fast": True,
            "action": "paste_text",
            "target": "clipboard",
            "coords": None,
            "window_title": meta["title"],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "summary": "Pasted.",
        }
    if re.match(r"^(?:cut|cut\s+(?:this|that|it|text|selection))[.!?]*$", low):
        if not dry_run:
            _win32_hotkey(_VK_CONTROL, _VK_X)
        return {
            "handled_fast": True,
            "action": "cut_text",
            "target": "clipboard",
            "coords": None,
            "window_title": meta["title"],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "summary": "Cut.",
        }
    if re.match(r"^(?:select\s+all|highlight\s+all)[.!?]*$", low):
        if not dry_run:
            _win32_hotkey(_VK_CONTROL, _VK_A)
        return {
            "handled_fast": True,
            "action": "select_all",
            "target": "selection",
            "coords": None,
            "window_title": meta["title"],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "summary": "Selected all.",
        }
    if re.match(r"^(?:undo|undo\s+that)[.!?]*$", low):
        if not dry_run:
            _win32_hotkey(_VK_CONTROL, _VK_Z)
        return {
            "handled_fast": True,
            "action": "undo",
            "target": "keyboard",
            "coords": None,
            "window_title": meta["title"],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "summary": "Undone.",
        }
    if re.match(r"^(?:redo|redo\s+that)[.!?]*$", low):
        if not dry_run:
            _win32_hotkey(_VK_CONTROL, _VK_Y)
        return {
            "handled_fast": True,
            "action": "redo",
            "target": "keyboard",
            "coords": None,
            "window_title": meta["title"],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "summary": "Redone.",
        }
    if re.match(r"^(?:(?:open|launch|create|make)\s+(?:a\s+|an\s+)?)?(?:new\s+)?tab[.!?]*$", low):
        if not dry_run:
            _win32_hotkey(_VK_CONTROL, _VK_T)
        return {
            "handled_fast": True,
            "action": "new_tab",
            "target": "tab",
            "coords": None,
            "window_title": meta["title"],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "summary": "Opened a new tab.",
        }
    if re.match(r"^(?:refresh|reload)(?:\s+(?:the\s+|this\s+)?(?:page|tab))?[.!?]*$", low):
        if not dry_run:
            _win32_hotkey(_VK_CONTROL, _VK_R)
        return {
            "handled_fast": True,
            "action": "refresh_page",
            "target": meta["title"] or "page",
            "coords": None,
            "window_title": meta["title"],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "summary": "Refreshed.",
        }
    m_type = None if (
        has_chain_conj
        or re.match(r"^write\s+(?:(?:a\s+)?file\b|.+?\s+(?:to|into|in)\s+)", clean, re.IGNORECASE)
    ) else re.match(r"^(?:type|write)\s+(.+)$", clean, re.IGNORECASE)
    if m_type:
        text_to_type = m_type.group(1).strip()
        if text_to_type:
            if not dry_run:
                _win32_type_text(text_to_type)
            return {
                "handled_fast": True,
                "action": "type_text",
                "target": text_to_type[:80],
                "coords": None,
                "window_title": meta["title"],
                "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "summary": f"Typed {text_to_type[:60]}.",
            }

    # 3a-3. Windows Start Menu open & search
    if re.match(r"^(?:open|show|press)\s+(?:the\s+)?(?:windows\s+)?start\s+menu[.!?]*$", low):
        if not dry_run:
            _win32_hotkey(_VK_LWIN)
        return {
            "handled_fast": True,
            "action": "open_start_menu",
            "target": "start_menu",
            "coords": None,
            "window_title": meta["title"],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "summary": "Opened Start menu.",
        }
    m_start_search = re.match(
        r"^(?:search|look\s+in|find\s+in)\s+(?:the\s+)?(?:windows\s+|start\s+menu|apps)(?:\s+for)?\s+(.+?)[.!?]*$",
        clean,
        re.IGNORECASE,
    )
    if m_start_search:
        sm_query = m_start_search.group(1).strip()
        if not dry_run:
            _win32_hotkey(_VK_LWIN)
            time.sleep(0.25)
            _win32_type_text(sm_query)
        return {
            "handled_fast": True,
            "action": "start_menu_search",
            "target": sm_query,
            "coords": None,
            "window_title": meta["title"],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "summary": f"Searching Start menu for {sm_query}.",
        }

    # 3a-4. Jarvis OS controls: Volume, Media, Window Snap, Desktop/Lock, Screenshot, & Instant Telemetry
    if re.match(r"^(?:volume\s+up|turn\s+up\s+(?:the\s+)?(?:volume|sound|audio)|increase\s+(?:the\s+)?volume|louder)[.!?]*$", low):
        if not dry_run:
            for _ in range(3):
                _win32_hotkey(_VK_VOLUME_UP)
        return {
            "handled_fast": True,
            "action": "volume_up",
            "target": "audio",
            "coords": None,
            "window_title": meta["title"],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "summary": "Turned volume up.",
        }
    if re.match(r"^(?:volume\s+down|turn\s+down\s+(?:the\s+)?(?:volume|sound|audio)|decrease\s+(?:the\s+)?volume|lower\s+(?:the\s+)?volume|quieter)[.!?]*$", low):
        if not dry_run:
            for _ in range(3):
                _win32_hotkey(_VK_VOLUME_DOWN)
        return {
            "handled_fast": True,
            "action": "volume_down",
            "target": "audio",
            "coords": None,
            "window_title": meta["title"],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "summary": "Turned volume down.",
        }
    if re.match(r"^(?:mute|unmute|mute\s+(?:the\s+)?(?:volume|sound|audio)|unmute\s+(?:the\s+)?(?:volume|sound|audio)|toggle\s+mute)[.!?]*$", low):
        if not dry_run:
            _win32_hotkey(_VK_VOLUME_MUTE)
        return {
            "handled_fast": True,
            "action": "volume_mute",
            "target": "audio",
            "coords": None,
            "window_title": meta["title"],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "summary": "Toggled mute.",
        }
    if re.match(r"^(?:play|pause|resume)(?:\s+(?:music|media|audio|song|track|video|this))?[.!?]*$", low):
        if not dry_run:
            _win32_hotkey(_VK_MEDIA_PLAY_PAUSE)
        return {
            "handled_fast": True,
            "action": "media_play_pause",
            "target": "media",
            "coords": None,
            "window_title": meta["title"],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "summary": "Toggled playback.",
        }
    m_click_play = re.match(
        r"^(?:click|tap|press|hit)\s+(?:the\s+)?(play|pause)(?:\s+button)?[.!?]*$",
        low,
    )
    if m_click_play:
        pp_word = m_click_play.group(1)
        if not dry_run and meta.get("hwnd"):
            controls = _collect_foreground_uia_controls(int(meta["hwnd"]), limit=220)
            matched_pp = _match_control(pp_word, controls, preferred_type="Button")
            if matched_pp is not None:
                cx, cy = matched_pp["center"]
                _win32_click(cx, cy)
                return {
                    "handled_fast": True,
                    "action": "tap_uia_control",
                    "target": matched_pp["name"],
                    "coords": [cx, cy],
                    "window_title": meta["title"],
                    "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                    "summary": f"Clicked {matched_pp['name']}.",
                }
        return {
            "handled_fast": False,
            "action": "none",
            "target": pp_word,
            "coords": None,
            "window_title": meta["title"],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "summary": "",
        }
    if re.match(r"^(?:next|skip)\s+(?:track|song|music)[.!?]*$", low):
        if not dry_run:
            _win32_hotkey(_VK_MEDIA_NEXT_TRACK)
        return {
            "handled_fast": True,
            "action": "media_next",
            "target": "media",
            "coords": None,
            "window_title": meta["title"],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "summary": "Skipped to next track.",
        }
    if re.match(r"^(?:prev|previous)\s+(?:track|song|music)[.!?]*$", low):
        if not dry_run:
            _win32_hotkey(_VK_MEDIA_PREV_TRACK)
        return {
            "handled_fast": True,
            "action": "media_prev",
            "target": "media",
            "coords": None,
            "window_title": meta["title"],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "summary": "Went to previous track.",
        }
    if re.match(r"^(?:show\s+(?:the\s+)?desktop|minimize\s+all(?:\s+windows)?)[.!?]*$", low):
        if not dry_run:
            _win32_hotkey(_VK_LWIN, _VK_D)
        return {
            "handled_fast": True,
            "action": "show_desktop",
            "target": "desktop",
            "coords": None,
            "window_title": meta["title"],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "summary": "Showing desktop.",
        }
    if re.match(r"^(?:switch\s+(?:window|app|apps)|alt\s+tab)[.!?]*$", low):
        if not dry_run:
            _win32_hotkey(_VK_MENU, _VK_TAB)
        return {
            "handled_fast": True,
            "action": "switch_window",
            "target": "window",
            "coords": None,
            "window_title": meta["title"],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "summary": "Switched window.",
        }
    if re.match(r"^snap(?:\s+(?:window|this|app))?\s+left[.!?]*$", low):
        if not dry_run:
            _win32_hotkey(_VK_LWIN, _VK_LEFT)
        return {
            "handled_fast": True,
            "action": "snap_left",
            "target": meta["title"] or "window",
            "coords": None,
            "window_title": meta["title"],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "summary": "Snapped window left.",
        }
    if re.match(r"^snap(?:\s+(?:window|this|app))?\s+right[.!?]*$", low):
        if not dry_run:
            _win32_hotkey(_VK_LWIN, _VK_RIGHT)
        return {
            "handled_fast": True,
            "action": "snap_right",
            "target": meta["title"] or "window",
            "coords": None,
            "window_title": meta["title"],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "summary": "Snapped window right.",
        }
    if re.match(r"^lock\s+(?:the\s+|my\s+)?(?:screen|computer|pc|laptop)[.!?]*$", low):
        if not dry_run and sys.platform == "win32":
            ctypes.windll.user32.LockWorkStation()
        return {
            "handled_fast": True,
            "action": "lock_screen",
            "target": "workstation",
            "coords": None,
            "window_title": meta["title"],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "summary": "Locking your screen.",
        }
    if re.match(r"^(?:take\s+(?:a\s+)?screenshot|capture\s+(?:the\s+)?screen|screenshot(?:\s+this)?)[.!?]*$", low):
        shot_dir = os.path.join(os.path.expanduser("~"), "Pictures", "Screenshots")
        shot_name = time.strftime("sunday_%Y%m%d_%H%M%S.png")
        shot_path = os.path.join(shot_dir, shot_name)
        if not dry_run:
            from PIL import Image

            os.makedirs(shot_dir, exist_ok=True)
            captured = False
            try:
                import mss

                sct_cls = getattr(mss, "MSS", mss.mss)
                with sct_cls() as sct:
                    mon = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
                    shot = sct.grab(mon)
                    Image.frombytes("RGB", shot.size, shot.rgb).save(shot_path, format="PNG")
                    captured = True
            except Exception:
                try:
                    from PIL import ImageGrab

                    ImageGrab.grab().save(shot_path, format="PNG")
                    captured = True
                except Exception:
                    captured = False
            if not captured:
                return {
                    "handled_fast": True,
                    "ok": False,
                    "action": "screenshot_unavailable",
                    "target": shot_path,
                    "coords": None,
                    "window_title": meta["title"],
                    "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                    "summary": "Screen capture is unavailable in a headless session.",
                }
        return {
            "handled_fast": True,
            "ok": True,
            "action": "take_screenshot",
            "target": shot_path,
            "coords": None,
            "window_title": meta["title"],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "summary": f"Saved screenshot to {shot_name}.",
        }
    if re.match(
        r"^(?:what\s+time\s+is\s+it|what(?:'s|\s+is)\s+(?:the\s+)?time|current\s+time|time\s+now|tell\s+me\s+(?:the\s+)?time)[.?]*$",
        low,
    ):
        now_t = time.strftime("%I:%M %p").lstrip("0")
        return {
            "handled_fast": True,
            "action": "time_now",
            "target": now_t,
            "coords": None,
            "window_title": meta["title"],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "summary": f"It is {now_t}.",
        }
    if re.match(
        r"^(?:what(?:'s|\s+is)\s+(?:today'?s\s+)?date|what\s+(?:day|date)\s+is\s+(?:it|today)|today'?s\s+date|current\s+date)[.?]*$",
        low,
    ):
        today_str = time.strftime("%A, %B %d, %Y")
        return {
            "handled_fast": True,
            "action": "date_now",
            "target": today_str,
            "coords": None,
            "window_title": meta["title"],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "summary": f"Today is {today_str}.",
        }
    if re.match(
        r"^(?:system\s+status|check\s+(?:system\s+|pc\s+|cpu|ram|memory|battery)|(?:cpu|ram|memory|battery)\s+(?:status|usage)|battery\s+level)[.?]*$",
        low,
    ):
        parts_stat: List[str] = []
        try:
            import psutil

            cpu_pct = round(psutil.cpu_percent(interval=0.05))
            ram_pct = round(psutil.virtual_memory().percent)
            parts_stat.append(f"CPU is at {cpu_pct} percent and memory is at {ram_pct} percent")
            bat = psutil.sensors_battery()
            if bat is not None:
                plug = "plugged in" if getattr(bat, "power_plugged", False) else "on battery"
                parts_stat.append(f"battery is {round(bat.percent)} percent and {plug}")
        except Exception:
            parts_stat.append("System telemetry is unavailable")
        summary_stat = ", ".join(parts_stat) + "."
        return {
            "handled_fast": True,
            "action": "system_status",
            "target": "telemetry",
            "coords": None,
            "window_title": meta["title"],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "summary": summary_stat,
        }

    # 3b. Switch tabs ("switch tab", "switch the tab from top", "switch to WhatsApp tab", "second tab")
    def _find_tab_across_windows(target_label: str) -> Tuple[Optional[Dict[str, Any]], int]:
        fg_tabs = _collect_window_tabs(meta["hwnd"]) if meta["hwnd"] else []
        hit = _match_control(target_label, fg_tabs)
        if hit is not None:
            return hit, int(meta["hwnd"])
        for w in _get_visible_windows(meta):
            w_title = str(w.get("title") or "").lower()
            w_proc = str(w.get("process_name") or "").lower()
            if (
                any(b in w_title or b in w_proc for b in ("brave", "chrome", "edge", "firefox", "antigravity", "code", "explorer"))
                and not w.get("minimized")
                and int(w["hwnd"]) != int(meta["hwnd"] or 0)
            ):
                w_tabs = _collect_window_tabs(int(w["hwnd"]))
                hit = _match_control(target_label, w_tabs)
                if hit is not None:
                    return hit, int(w["hwnd"])
        return None, 0

    m_ord_tab = re.match(
        r"^(?:(?:switch|go|move|change|click)\s+(?:to\s+)?(?:the\s+)?)?"
        r"(first|1st|one|1|second|2nd|two|2|third|3rd|three|3|fourth|4th|four|4|fifth|5th|five|5|"
        r"sixth|6th|six|6|seventh|7th|seven|7|eighth|8th|eight|8|ninth|9th|nine|9|last)"
        r"\s+tab(?:\s+(?:from\s+)?(?:above|top))?[.!?]*$",
        low,
    )
    if m_ord_tab:
        idx = _ORDINAL_TAB_INDEX[m_ord_tab.group(1)]
        if not dry_run:
            tabs = _collect_window_tabs(meta["hwnd"]) if meta["hwnd"] else []
            if tabs:
                picked = tabs[-1] if idx < 0 else (tabs[idx - 1] if 0 < idx <= len(tabs) else None)
                if picked is not None:
                    _win32_click(picked["center"][0], picked["center"][1])
                    return {
                        "handled_fast": True,
                        "action": "switch_tab",
                        "target": picked["name"],
                        "coords": picked["center"],
                        "window_title": meta["title"],
                        "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                        "summary": f"Switched to {picked['name']} tab.",
                    }
            vk_num = 0x39 if idx < 0 else (0x30 + min(9, max(1, idx)))
            _win32_hotkey(_VK_CONTROL, vk_num)
        return {
            "handled_fast": True,
            "action": "switch_tab",
            "target": m_ord_tab.group(1),
            "coords": None,
            "window_title": meta["title"],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "summary": f"Switched to the {m_ord_tab.group(1)} tab.",
        }

    if re.match(
        r"^(?:switch|change|cycle)\s+(?:to\s+)?(?:the\s+)?(?:other\s+|another\s+|top\s+)?tab(?:\s+(?:from\s+)?(?:above|top))?[.!?]*$",
        low,
    ):
        if not dry_run:
            _win32_hotkey(_VK_CONTROL, _VK_TAB)
        return {
            "handled_fast": True,
            "action": "next_tab",
            "target": "tab",
            "coords": None,
            "window_title": meta["title"],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "summary": "Switched tab.",
        }

    m_switch_tab = re.match(
        r"^(?:switch|go|move|change|open|focus|activate|select|bring\s+up)\s+(?:to\s+)?(?:the\s+)?(.+?)\s+tab(?:\s+(?:from\s+)?(?:above|top))?[.!?]*$",
        clean,
        re.IGNORECASE,
    )
    if m_switch_tab:
        tab_target = m_switch_tab.group(1).strip()
        if dry_run:
            return {
                "handled_fast": True,
                "action": "switch_tab",
                "target": tab_target,
                "coords": None,
                "window_title": meta["title"],
                "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "summary": f"Switched to {tab_target} tab.",
            }
        matched, target_hwnd = _find_tab_across_windows(tab_target)
        if matched is not None:
            if target_hwnd and target_hwnd != int(meta["hwnd"] or 0):
                _force_foreground_window(target_hwnd)
                time.sleep(0.05)
            cx, cy = matched["center"]
            _win32_click(cx, cy)
            return {
                "handled_fast": True,
                "action": "switch_tab",
                "target": matched["name"],
                "coords": [cx, cy],
                "window_title": meta["title"],
                "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "summary": f"Switched to {matched['name']} tab.",
            }
        cdp_tab = _cdp_activate_tab(tab_target)
        if cdp_tab is not None:
            for w in _get_visible_windows(meta):
                if any(b in (w.get("title") or "").lower() or b in (w.get("process_name") or "").lower() for b in ("brave", "chrome", "edge")):
                    _force_foreground_window(int(w["hwnd"]))
                    break
            tab_label = str(cdp_tab.get("title") or tab_target)
            return {
                "handled_fast": True,
                "action": "switch_tab",
                "target": tab_label,
                "coords": None,
                "method": "brave_cdp",
                "window_title": meta["title"],
                "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "summary": f"Switched to {tab_label} tab.",
            }
        return {
            "handled_fast": True,
            "action": "tab_not_found",
            "target": tab_target,
            "coords": None,
            "window_title": meta["title"],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "summary": f"I couldn't find a {tab_target} tab open.",
        }

    # 3c. Windows universal folder, drive, special dir & nested path navigation
    m_folder = re.match(
        r"^(?:(?:in|on)\s+(?:file\s+)?explorer\s+)?(?:navigate\s+to|go\s+to|open|show|switch\s+to|take\s+me\s+to|click(?:\s+on)?)\s+(?:the\s+)?"
        r"(downloads?|desktop|documents?|my\s+documents|pictures?|photos?|images?|screenshots?|videos?|music|home|user|"
        r"appdata|localappdata|temp|program\s+files|onedrive|startup|recent|recycle\s+bin|trash|sunday|"
        r"(?:local\s+disk\s+)?[a-z]\s+drive|local\s+disk\s+[a-z])"
        r"(?:\s+(?:folder|directory))?(?:\s+(?:in|on)\s+(?:file\s+)?explorer)?[.!?]*$",
        low,
    )
    m_custom_folder = None
    if not m_folder:
        m_custom_folder = re.match(
            r"^(?:(?:in|on)\s+(?:file\s+)?explorer\s+)?(?:navigate\s+to|go\s+to|open|show|take\s+me\s+to)\s+(?:the\s+)?(.+?)\s+(?:folder|directory)(?:\s+(?:in|on)\s+(?:file\s+)?explorer)?[.!?]*$",
            clean,
            re.IGNORECASE,
        )
    m_path_folder = None
    if not m_folder and not m_custom_folder:
        m_path_folder = re.match(
            r"^(?:navigate\s+to|go\s+to|open|show)\s+[\"']?((?:[a-z]:\\|~[/\\]|(?:desktop|downloads?|documents?|pictures?|videos?|music|sunday)[/\\]).+?)[\"']?[.!?]*$",
            clean,
            re.IGNORECASE,
        )
    if m_folder or m_custom_folder or m_path_folder:
        folder_key = (
            m_folder.group(1)
            if m_folder
            else (m_custom_folder.group(1).lower() if m_custom_folder else m_path_folder.group(1))  # type: ignore[union-attr]
        )
        resolved = _resolve_known_folder(folder_key, allow_subdir_scan=bool(m_custom_folder))
        if resolved is not None:
            label, folder_path = resolved
            if not dry_run:
                explorer_hwnd = int(meta["hwnd"] or 0) if meta.get("class_name") == "CabinetWClass" else 0
                if not explorer_hwnd:
                    for w in _get_visible_windows(meta):
                        if w.get("class_name") == "CabinetWClass" and not w.get("minimized"):
                            explorer_hwnd = int(w["hwnd"])
                            break
                if explorer_hwnd:
                    if explorer_hwnd != int(meta["hwnd"] or 0):
                        _force_foreground_window(explorer_hwnd)
                        time.sleep(0.06)
                    _win32_hotkey(_VK_MENU, _VK_D)
                    time.sleep(0.06)
                    _win32_type_text(folder_path)
                    time.sleep(0.02)
                    _win32_hotkey(_VK_RETURN)
                else:
                    os.startfile(folder_path)
            return {
                "handled_fast": True,
                "action": "open_folder",
                "target": folder_path,
                "coords": None,
                "window_title": meta["title"],
                "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "summary": f"Opened {label}.",
            }

    # 4. YouTube / Brave web search and direct URL/site navigation
    import urllib.parse

    m_yt = re.match(
        r"^(?:open\s+youtube\s+(?:and\s+)?search(?:\s+for)?|search\s+(?:on\s+)?youtube(?:\s+for)?|youtube\s+search(?:\s+for)?)\s+(.+?)[.!?]*$"
        r"|^search\s+(?:for\s+)?(.+?)\s+on\s+youtube[.!?]*$",
        low,
    )
    if m_yt:
        query_text = (m_yt.group(1) or m_yt.group(2) or "").strip()
        url = f"https://www.youtube.com/results?search_query={urllib.parse.quote_plus(query_text)}"
        if not dry_run:
            _open_url_in_browser(url, prefer_brave=True)
        return {
            "handled_fast": True,
            "action": "youtube_search",
            "target": query_text,
            "coords": None,
            "window_title": meta["title"],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "summary": f"Searching YouTube for {query_text}.",
        }

    m_gg = re.match(
        r"^(?:open\s+google\s+(?:and\s+)?search(?:\s+for)?|search\s+google(?:\s+for)?)\s+(.+?)[.!?]*$",
        low,
    )
    if m_gg:
        query_text = m_gg.group(1).strip()
        url = f"https://www.google.com/search?q={urllib.parse.quote_plus(query_text)}"
        if not dry_run:
            _open_url_in_browser(url, prefer_brave=True)
        return {
            "handled_fast": True,
            "action": "google_search",
            "target": query_text,
            "coords": None,
            "window_title": meta["title"],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "summary": f"Searching Google for {query_text}.",
        }

    m_brave_search = re.match(
        r"^(?:open\s+brave\s+(?:and\s+)?search(?:\s+for)?|search\s+brave(?:\s+for)?|search\s+for|look\s+up)\s+(.+?)[.!?]*$"
        r"|^search\s+(.+?)\s+(?:in|on)\s+brave[.!?]*$",
        low,
    )
    if m_brave_search:
        query_text = (m_brave_search.group(1) or m_brave_search.group(2) or "").strip()
        if query_text and query_text not in {"the web", "web", "online", "internet"} and not requires_online_or_auto_mode(clean):
            url = f"https://search.brave.com/search?q={urllib.parse.quote_plus(query_text)}"
            if not dry_run:
                _open_url_in_browser(url, prefer_brave=True)
            return {
                "handled_fast": True,
                "action": "brave_search",
                "target": query_text,
                "coords": None,
                "window_title": meta["title"],
                "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "summary": f"Searching in Brave for {query_text}.",
            }

    m_nav = re.match(
        r"^(?:navigate\s+to|go\s+to|open\s+site|open\s+website|open\s+url|visit)\s+(.+?)(?:\s+(?:in|on)\s+(brave|chrome|edge|firefox))?[.!?]*$",
        clean,
        re.IGNORECASE,
    )
    if m_nav:
        dest = m_nav.group(1).strip()
        explicit_browser = (m_nav.group(2) or "").strip().lower() or None
        url = _extract_website_url(
            dest,
            explicit_site=True,
            browser_scheme=explicit_browser or browser_scheme,
        )
        if url:
            if not dry_run:
                _open_url_in_browser(url, prefer_brave=True, browser=explicit_browser)
            return {
                "handled_fast": True,
                "action": "navigate_url",
                "target": url,
                "coords": None,
                "window_title": meta["title"],
                "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "summary": f"Navigating to {url}.",
            }

    # 4b. File, directory, codebase, Git, & clipboard PC commands
    from sunday.desktop.pc_actions import execute_pc_tool

    has_file_chain = bool(
        re.search(
            r"\s+(?:and\s+then|then|and)\s+(?:create|make|write|append|copy|move|rename|delete|read|zip|unzip|open)\b",
            clean,
            re.IGNORECASE,
        )
    )

    m_mkdir = None if has_file_chain else re.match(
        r"^(?:create|make|new)\s+(?:a\s+)?(?:folder|directory)\s+(?:called\s+|named\s+)?(.+?)(?:\s+(?:in|inside|on|at)\s+(?:the\s+)?(.+?))?[.!?]*$",
        clean,
        re.IGNORECASE,
    )
    if m_mkdir:
        folder_name = m_mkdir.group(1).strip().strip('"').strip("'")
        parent = (m_mkdir.group(2) or "").strip()
        target_p = f"{parent}/{folder_name}" if parent else folder_name
        return execute_pc_tool("create_dir", {"path": target_p}, dry_run=dry_run)

    m_write_to = None if has_file_chain else re.match(
        r"^(?:write|save|append)\s+[\"']?(.+?)[\"']?\s+(?:to|into|in)\s+(?:the\s+|file\s+)?(.+?)[.!?]*$",
        clean,
        re.IGNORECASE,
    )
    if m_write_to and not re.match(r"^(?:write)\s+(?:a\s+)?file\b", clean, re.IGNORECASE):
        is_append = low.startswith("append")
        return execute_pc_tool(
            "append_file" if is_append else "write_file",
            {"path": m_write_to.group(2).strip(), "content": m_write_to.group(1), "append": is_append},
            dry_run=dry_run,
        )

    m_mkfile_body = None if has_file_chain else re.match(
        r"^(?:create|make|new|write)\s+(?:a\s+)?file\s+(?:called\s+|named\s+)?(.+?)\s+(?:with\s+(?:text|content)|saying)\s+[\"']?(.+?)[\"']?(?:\s+(?:in|inside|on|at)\s+(?:the\s+)?(.+?))?[.!?]*$",
        clean,
        re.IGNORECASE,
    )
    m_mkfile_plain = None if (has_file_chain or m_mkfile_body) else re.match(
        r"^(?:create|make|new|write)\s+(?:a\s+)?file\s+(?:called\s+|named\s+)?(.+?)(?:\s+(?:in|inside|on|at)\s+(?:the\s+)?(.+?))?[.!?]*$",
        clean,
        re.IGNORECASE,
    )
    if m_mkfile_body or m_mkfile_plain:
        if m_mkfile_body:
            fname = m_mkfile_body.group(1).strip().strip('"').strip("'")
            content = m_mkfile_body.group(2).strip()
            parent = (m_mkfile_body.group(3) or "").strip()
        else:
            fname = m_mkfile_plain.group(1).strip().strip('"').strip("'")  # type: ignore[union-attr]
            content = ""
            parent = (m_mkfile_plain.group(2) or "").strip()  # type: ignore[union-attr]
        target_p = f"{parent}/{fname}" if parent else fname
        return execute_pc_tool("write_file", {"path": target_p, "content": content}, dry_run=dry_run)

    m_read_file = re.match(
        r"^(?:read|open\s+contents\s+of|show\s+contents\s+of|inspect)\s+(?:the\s+)?file\s+(.+?)[.!?]*$",
        clean,
        re.IGNORECASE,
    )
    if m_read_file:
        return execute_pc_tool("read_file", {"path": m_read_file.group(1).strip()}, dry_run=dry_run)

    m_list_dir = re.match(
        r"^(?:list|show)\s+(?:the\s+)?(?:files|contents|items)(?:\s+(?:in|inside|of|at)\s+(?:the\s+)?(.+?))?[.!?]*$",
        clean,
        re.IGNORECASE,
    )
    if m_list_dir:
        return execute_pc_tool("list_dir", {"path": (m_list_dir.group(1) or ".").strip()}, dry_run=dry_run)

    m_find_files = re.match(
        r"^(?:find|search\s+for)\s+files?\s+(?:matching\s+|named\s+|called\s+)?(.+?)(?:\s+(?:in|inside)\s+(?:the\s+)?(.+?))?[.!?]*$",
        clean,
        re.IGNORECASE,
    )
    if m_find_files:
        return execute_pc_tool(
            "find_files",
            {"query": m_find_files.group(1).strip(), "root": (m_find_files.group(2) or ".").strip()},
            dry_run=dry_run,
        )

    m_copy_file = re.match(r"^copy\s+(?:the\s+)?(?:file|folder)\s+(.+?)\s+to\s+(.+?)[.!?]*$", clean, re.IGNORECASE)
    if m_copy_file:
        return execute_pc_tool("copy_file", {"src": m_copy_file.group(1).strip(), "dst": m_copy_file.group(2).strip()}, dry_run=dry_run)

    m_move_file = re.match(r"^move\s+(?:the\s+)?(?:file|folder)?\s*(.+?)\s+to\s+(.+?)[.!?]*$", clean, re.IGNORECASE)
    if m_move_file and not re.search(r"\btab\b", clean, re.IGNORECASE):
        return execute_pc_tool("move_file", {"src": m_move_file.group(1).strip(), "dst": m_move_file.group(2).strip()}, dry_run=dry_run)

    m_rename = re.match(r"^rename\s+(?:the\s+)?(?:file|folder)?\s*(.+?)\s+to\s+(.+?)[.!?]*$", clean, re.IGNORECASE)
    if m_rename:
        return execute_pc_tool("rename_path", {"src": m_rename.group(1).strip(), "new_name": m_rename.group(2).strip()}, dry_run=dry_run)

    m_delete_sel = re.match(
        r"^(?:yes\s*,?\s+)?(?:deleted?|removed?)\s+(?:"
        r"(?:this|that|the)\s+(?:selected\s+)?(?:file|folder|item)(?:\s+(?:that\s+you\s+can\s+see|you\s+can\s+see|on\s+screen|here))?"
        r"|this|that|it|selected(?:\s+(?:file|folder|item))?"
        r"|this\s+.+?"
        r")[.!?]*$",
        clean,
        re.IGNORECASE,
    )
    if m_delete_sel and (
        meta.get("class_name") == "CabinetWClass"
        or proc_fg == "explorer.exe"
        or "delete this" in low
        or "deleted this" in low
        or "delete selected" in low
        or "delete it" in low
        or "you can see" in low
        or "on screen" in low
    ):
        runtime_mod_cur = sys.modules.get("sunday.api.runtime")
        cur_autonomy = str(
            getattr(getattr(runtime_mod_cur, "settings", None), "autonomy_mode", "")
            or os.environ.get("SUNDAY_AUTONOMY_MODE", "restricted")
        ).strip().lower()
        if cur_autonomy != "full_autonomy":
            return {
                "handled_fast": True,
                "action": "delete_requires_full_autonomy",
                "target": "selection",
                "coords": None,
                "window_title": meta["title"],
                "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "summary": "Deleting selected items requires Full Autonomy mode.",
            }
        if not dry_run:
            _win32_hotkey(_VK_DELETE)
        return {
            "handled_fast": True,
            "action": "delete_selection",
            "target": "selection",
            "coords": None,
            "window_title": meta["title"],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "summary": "Deleted selected item.",
        }

    m_delete = re.match(r"^(?:delete|remove)\s+(?:the\s+)?(?:file|folder)\s+(.+?)[.!?]*$", clean, re.IGNORECASE)
    if m_delete:
        del_target = m_delete.group(1).strip()
        if not re.search(r"^(?:this|that|it|selected)\b|\b(?:that you can see|you can see|that's|present in|on screen)\b", del_target, re.IGNORECASE):
            return execute_pc_tool("delete_path", {"path": del_target}, dry_run=dry_run)

    m_zip = re.match(r"^zip\s+(?:the\s+)?(?:file|folder)?\s*(.+?)(?:\s+(?:to|into|as)\s+(.+?))?[.!?]*$", clean, re.IGNORECASE)
    if m_zip:
        return execute_pc_tool("zip_path", {"src": m_zip.group(1).strip(), "dst_zip": (m_zip.group(2) or "").strip() or None}, dry_run=dry_run)

    m_unzip = re.match(r"^(?:unzip|extract)\s+(.+?)(?:\s+(?:to|into)\s+(.+?))?[.!?]*$", clean, re.IGNORECASE)
    if m_unzip:
        return execute_pc_tool("unzip_path", {"src_zip": m_unzip.group(1).strip(), "dst_dir": (m_unzip.group(2) or "").strip() or None}, dry_run=dry_run)

    m_finfo = re.match(r"^(?:file\s+info|check\s+size|size)\s+(?:of|for|on)\s+(.+?)[.!?]*$", clean, re.IGNORECASE)
    if m_finfo:
        return execute_pc_tool("file_info", {"path": m_finfo.group(1).strip()}, dry_run=dry_run)

    m_grep = re.match(
        r"^(?:search\s+(?:the\s+)?codebase\s+for|grep(?:\s+code(?:base)?)?(?:\s+for)?)\s+(.+?)(?:\s+in\s+(.+?))?[.!?]*$",
        clean,
        re.IGNORECASE,
    )
    if m_grep:
        return execute_pc_tool("grep_code", {"query": m_grep.group(1).strip(), "root": (m_grep.group(2) or ".").strip()}, dry_run=dry_run)

    m_git = re.match(r"^(?:check\s+|run\s+)?git\s+(status|branch|log|diff)[.!?]*$", low)
    if m_git:
        return execute_pc_tool("git_command", {"subcommand": m_git.group(1)}, dry_run=dry_run)

    if re.match(r"^(?:read\s+(?:the\s+)?clipboard|what(?:'s|\s+is)\s+(?:on|in)\s+(?:my\s+)?clipboard)[.!?]*$", low):
        return execute_pc_tool("get_clipboard", {}, dry_run=dry_run)

    m_clip_set = re.match(r"^(?:copy|put)\s+[\"'](.+?)[\"']\s+(?:to|on|in)\s+(?:the\s+)?clipboard[.!?]*$", clean, re.IGNORECASE)
    if m_clip_set:
        return execute_pc_tool("set_clipboard", {"text": m_clip_set.group(1)}, dry_run=dry_run)

    m_gh_search = re.match(r"^search\s+github\s+(?:for\s+)?(.+?)[.!?]*$", low)
    if m_gh_search:
        q = m_gh_search.group(1).strip()
        url = f"https://github.com/search?q={urllib.parse.quote_plus(q)}"
        if not dry_run:
            _open_url_in_browser(url, prefer_brave=True)
        return {
            "handled_fast": True,
            "action": "github_search",
            "target": q,
            "coords": None,
            "window_title": meta["title"],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "summary": f"Searching GitHub for {q}.",
        }

    # 4b-1. Close a named tab ("close the WhatsApp tab")
    m_close_tab = re.match(
        r"^(?:close|shut)\s+(?:the\s+)?(.+?)\s+tab(?:\s+(?:that(?:'s|\s+is)\s+open|from\s+(?:above|top)))?[.!?]*$",
        clean,
        re.IGNORECASE,
    )
    if m_close_tab:
        tab_target = m_close_tab.group(1).strip()
        if re.match(r"^(?:(?:the|this|that|current|active|open|existing)\s*)+$", tab_target, re.IGNORECASE):
            if not dry_run:
                _win32_hotkey(_VK_CONTROL, _VK_W)
            return {
                "handled_fast": True,
                "action": "close_tab",
                "target": "tab",
                "coords": None,
                "window_title": meta["title"],
                "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "summary": "Closed current tab.",
            }
        controls = _collect_foreground_uia_controls(meta["hwnd"]) if (meta["hwnd"] and not dry_run) else []
        tab_controls = [c for c in controls if c.get("control_type") == "TabItem"]
        matched = _match_control(tab_target, tab_controls or controls)
        if matched is None and not dry_run:
            for w in _get_visible_windows(meta):
                if any(b in w["title"].lower() for b in ("brave", "chrome", "edge", "firefox")) and not w["minimized"]:
                    b_ctrls = _collect_foreground_uia_controls(w["hwnd"])
                    b_tabs = [c for c in b_ctrls if c.get("control_type") == "TabItem"]
                    matched = _match_control(tab_target, b_tabs or b_ctrls)
                    if matched is not None:
                        _force_foreground_window(w["hwnd"])
                        break
        if matched is not None:
            cx, cy = matched["center"]
            if not dry_run:
                _win32_click(cx, cy, button="middle")
            return {
                "handled_fast": True,
                "action": "close_named_tab",
                "target": matched["name"],
                "coords": [cx, cy],
                "window_title": meta["title"],
                "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "summary": f"Closed {matched['name']} tab.",
            }
        if not dry_run:
            cdp_closed = _cdp_close_tab(tab_target)
            if cdp_closed is not None:
                closed_label = str(cdp_closed.get("title") or tab_target)
                return {
                    "handled_fast": True,
                    "action": "close_named_tab",
                    "target": closed_label,
                    "coords": None,
                    "method": "brave_cdp",
                    "window_title": meta["title"],
                    "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                    "summary": f"Closed {closed_label} tab.",
                }
        if dry_run:
            return {
                "handled_fast": True,
                "action": "close_named_tab",
                "target": tab_target,
                "coords": None,
                "window_title": meta["title"],
                "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "summary": f"Closing {tab_target} tab.",
            }

    # 4b-2. Close application or window ("close the application", "close Brave", "close File Explorer")
    m_close_app = re.match(
        r"^(?:close|quit|exit|shut\s+down|terminate)\s+(?:the\s+|this\s+|current\s+|active\s+)?(.+?)[.!?]*$",
        low,
    )
    if m_close_app and not re.search(r"\btab\b", m_close_app.group(1)):
        raw_close = m_close_app.group(1).strip()
        cleaned_close = re.sub(r"\b(?:app|application|window|program|browsers?)\b", "", raw_close).strip()
        target_hwnd = 0
        target_title = meta["title"]
        display_target = cleaned_close or raw_close
        is_generic = cleaned_close in {"", "it", "this", "current", "active"}
        if is_generic:
            if meta["title"].lower() not in {"sunday", "sunday orb"}:
                target_hwnd = int(meta["hwnd"] or 0)
                display_target = meta.get("app_name") or meta["title"] or "application"
        else:
            found_close = _find_window_by_name(cleaned_close, _get_visible_windows(meta))
            if found_close:
                target_hwnd = int(found_close["hwnd"])
                target_title = found_close["title"]
                display_target = found_close.get("app_name") or cleaned_close
            elif cleaned_close in (meta["title"] or "").lower() or cleaned_close in (meta.get("app_name") or "").lower():
                target_hwnd = int(meta["hwnd"] or 0)
        if target_hwnd or dry_run:
            if not dry_run and sys.platform == "win32" and target_hwnd:
                ctypes.windll.user32.PostMessageW(target_hwnd, _WM_CLOSE, 0, 0)
            return {
                "handled_fast": True,
                "action": "close_window",
                "target": target_title or display_target,
                "coords": None,
                "window_title": meta["title"],
                "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "summary": f"Closed {display_target}.",
            }

    # 4c. Minimize / maximize window, app, or active tab's window ("minimize Brave", "minimize this tab that is open")
    m_win = re.match(
        r"^(minimize|minimise|maximize|maximise)\s+(?:the\s+|this\s+|that\s+|my\s+)?(.+?)[.!?]*$",
        low,
    )
    if m_win:
        verb = m_win.group(1)
        raw_win_target = m_win.group(2).strip()
        is_min = verb.startswith("minim")
        is_generic_win = bool(
            re.match(
                r"^(?:(?:the|this|that|current|active|open|existing|foreground)\s+)*(?:window|app|application|tab|browser|screen)"
                r"(?:\s+(?:that(?:'s|\s+is)\s+open|right\s+now|currently\s+open|open))?$|^this$|^it$|^that$|^current$|^active$",
                raw_win_target,
                re.IGNORECASE,
            )
        )
        win_target = re.sub(
            r"\s+(?:window|app|application|browsers?|tab)(?:\s+(?:that(?:'s|\s+is)\s+open|right\s+now|currently\s+open))?$",
            "",
            raw_win_target,
            flags=re.IGNORECASE,
        ).strip() or raw_win_target
        target_hwnd = int(meta["hwnd"] or 0) if is_generic_win else 0
        target_title = meta["title"]
        display_target = (meta.get("app_name") or meta["title"] or "window") if is_generic_win else win_target
        if not target_hwnd:
            found_win = _find_window_by_name(win_target, _get_visible_windows(meta))
            if found_win:
                target_hwnd = int(found_win["hwnd"])
                target_title = found_win["title"]
                display_target = found_win.get("app_name") or win_target
            elif re.search(r"\btab\b", raw_win_target, re.IGNORECASE) and not dry_run:
                _, tab_hwnd = _find_tab_across_windows(win_target)
                if tab_hwnd:
                    target_hwnd = int(tab_hwnd)
        if target_hwnd or dry_run:
            if not dry_run and sys.platform == "win32" and target_hwnd:
                ctypes.windll.user32.ShowWindow(target_hwnd, _SW_MINIMIZE if is_min else _SW_MAXIMIZE)
            return {
                "handled_fast": True,
                "action": "minimize_window" if is_min else "maximize_window",
                "target": target_title or display_target,
                "coords": None,
                "window_title": meta["title"],
                "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "summary": f"{'Minimized' if is_min else 'Maximized'} {display_target}.",
            }

    # 4c-2. Positional webpage link/video click ("click on the first link", "open the first video")
    m_pos_link = re.match(
        r"^(?:click(?:\s+on)?|tap(?:\s+on)?|open|play|select)\s+(?:the\s+)?"
        r"(first|1st|one|1|second|2nd|two|2|third|3rd|three|3|fourth|4th|four|4|fifth|5th|five|5|this)\s+"
        r"(?:video|link|result|item)(?:\b.*)?$",
        low,
    )
    if m_pos_link:
        pos_idx = _POSITIONAL_LINK_INDEX[m_pos_link.group(1)]
        if dry_run:
            return {
                "handled_fast": True,
                "action": "tap_positional_link",
                "target": f"link_{pos_idx}",
                "coords": None,
                "window_title": meta["title"],
                "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "summary": f"Opening item {pos_idx}.",
            }
        controls = _collect_foreground_uia_controls(meta["hwnd"], limit=320) if meta["hwnd"] else []
        picked_link = _select_positional_content_link(controls, pos_idx, meta)
        if picked_link is not None:
            cx, cy = picked_link["center"]
            _win32_click(cx, cy)
            return {
                "handled_fast": True,
                "action": "tap_uia_control",
                "target": picked_link["name"],
                "coords": [cx, cy],
                "window_title": meta["title"],
                "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "summary": f"Opened {picked_link['name']}.",
            }

    # 4d. Open / focus / switch to known site, domain, running window, local/registry exe, or Start Menu app
    m_open = re.match(
        r"^(?:open|launch|start|show|focus|switch\s+to|bring\s+up)\s+(?:the\s+)?(.+?)(\s+website|\s+site|\s+app|\s+window|\s+browsers?)?(?:\s+(?:in|on)\s+(brave|chrome|edge|firefox))?[.!?]*$",
        clean,
        re.IGNORECASE,
    )
    if m_open:
        app_target_raw = m_open.group(1).strip()
        app_target = app_target_raw.lower()
        suffix_kind = (m_open.group(2) or "").strip().lower()
        explicit_browser = (m_open.group(3) or "").strip().lower() or None
        is_explicit_site = suffix_kind in {"website", "site"}
        is_explicit_app = suffix_kind in {"app", "window"}
        site_url = None if is_explicit_app else _extract_website_url(
            app_target_raw,
            explicit_site=is_explicit_site,
            browser_scheme=explicit_browser or browser_scheme,
        )
        if site_url:
            if not dry_run:
                _open_url_in_browser(site_url, prefer_brave=True, browser=explicit_browser)
            return {
                "handled_fast": True,
                "action": "open_site",
                "target": site_url,
                "coords": None,
                "window_title": meta["title"],
                "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "summary": f"Opening {app_target}.",
            }
        found_win = None if dry_run else _find_window_by_name(app_target, _get_visible_windows(meta))
        if found_win:
            _force_foreground_window(int(found_win["hwnd"]))
            return {
                "handled_fast": True,
                "action": "focus_app",
                "target": found_win["title"],
                "coords": None,
                "window_title": meta["title"],
                "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "summary": f"Opened {app_target}.",
            }
        if app_target in _KNOWN_APP_EXES:
            if dry_run:
                return {
                    "handled_fast": True,
                    "action": "launch_app",
                    "target": app_target,
                    "coords": None,
                    "window_title": meta["title"],
                    "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                    "summary": f"Opening {app_target}.",
                }
            launched_known = _launch_local_app(app_target)
            if launched_known:
                return {
                    "handled_fast": True,
                    "action": "launch_app",
                    "target": app_target,
                    "coords": None,
                    "window_title": meta["title"],
                    "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                    "summary": f"Opening {app_target}.",
                }
        start_entry = None if dry_run else _find_start_menu_app(app_target)
        if start_entry:
            _launch_start_menu_app(start_entry)
            return {
                "handled_fast": True,
                "action": "launch_start_app",
                "target": start_entry["name"],
                "coords": None,
                "window_title": meta["title"],
                "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "summary": f"Opening {start_entry['name']}.",
            }
        reg_exe = None if dry_run else _find_registry_app_path(app_target)
        if reg_exe:
            launched_reg = _launch_local_app(app_target)
            if launched_reg:
                return {
                    "handled_fast": True,
                    "action": "launch_app",
                    "target": reg_exe,
                    "coords": None,
                    "window_title": meta["title"],
                    "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                    "summary": f"Opening {app_target}.",
                }
        proc_low = str(meta.get("process_name") or "").lower()
        title_low = str(meta.get("title") or "").lower()
        is_browser = proc_low in {"brave.exe", "chrome.exe", "msedge.exe", "firefox.exe"} or any(
            b in title_low for b in ("brave", "chrome", "edge", "firefox", "youtube")
        )
        if not dry_run and is_browser and meta.get("hwnd"):
            link_needle = re.sub(r"\s+(?:video|link|result)$", "", app_target).strip() or app_target
            controls = _collect_foreground_uia_controls(int(meta["hwnd"]), limit=220)
            hyperlinks = [c for c in controls if c.get("control_type") == "Hyperlink"]
            matched_link = _match_control(link_needle, hyperlinks) or _match_control(link_needle, controls)
            if matched_link is not None:
                cx, cy = matched_link["center"]
                _win32_click(cx, cy)
                return {
                    "handled_fast": True,
                    "action": "tap_uia_control",
                    "target": matched_link["name"],
                    "coords": [cx, cy],
                    "window_title": meta["title"],
                    "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                    "summary": f"Opened {matched_link['name']}.",
                }

    # 5. Fast Tap / Click by screen region or foreground UIA control
    m_tap = re.match(r"^(?:(double|right)\s+)?(?:tap|click|press|hit|select)\s+(?:the\s+|on\s+)?(.+)$", clean, re.IGNORECASE)
    if m_tap:
        modifier = (m_tap.group(1) or "").lower()
        raw_target = m_tap.group(2).strip().rstrip(".!?")
        prefer_tab = bool(re.search(r"\b(?:tab|above|top)\b", raw_target, re.IGNORECASE))
        preferred_type: Optional[str] = None
        if re.search(r"\b(?:radio\s+button|radio)\b", raw_target, re.IGNORECASE):
            preferred_type = "RadioButton"
        elif re.search(r"\bcheck\s*box\b", raw_target, re.IGNORECASE):
            preferred_type = "CheckBox"
        elif re.search(r"\b(?:drop\s*down|combo\s*box)\b", raw_target, re.IGNORECASE):
            preferred_type = "ComboBox"
        elif re.search(r"\b(?:text\s*box|text\s+field|input\s+field|input|field)\b", raw_target, re.IGNORECASE):
            preferred_type = "Edit"
        elif re.search(r"\bbutton\b", raw_target, re.IGNORECASE):
            preferred_type = "Button"
        elif re.search(r"\b(?:link|hyperlink)\b", raw_target, re.IGNORECASE):
            preferred_type = "Hyperlink"
        elif re.search(r"\bmenu\s+item\b", raw_target, re.IGNORECASE):
            preferred_type = "MenuItem"
        elif re.search(r"\btab\b", raw_target, re.IGNORECASE):
            preferred_type = "TabItem"

        target = re.sub(
            r"\b(?:from\s+above|from\s+the\s+top|at\s+the\s+top|on\s+top|at\s+the\s+bottom|"
            r"radio\s+button|radio|check\s*box|drop\s*down|combo\s*box|text\s*box|text\s+field|"
            r"input\s+field|input|field|menu\s+item|tab|button|icon|hyperlink|link)\b",
            "",
            raw_target,
            flags=re.IGNORECASE,
        )
        target = re.sub(r"^(?:the|on)\s+", "", re.sub(r"\s+", " ", target).strip(), flags=re.IGNORECASE).strip()
        if not target:
            target = raw_target
        target_low = target.lower()
        sw, sh = meta["screen_width"], meta["screen_height"]
        region_map = {
            "center": (sw // 2, sh // 2),
            "top left": (int(sw * 0.15), int(sh * 0.15)),
            "top right": (int(sw * 0.85), int(sh * 0.15)),
            "bottom left": (int(sw * 0.15), int(sh * 0.85)),
            "bottom right": (int(sw * 0.85), int(sh * 0.85)),
        }
        if target_low in region_map:
            cx, cy = region_map[target_low]
            if not dry_run:
                _win32_click(cx, cy, button="right" if modifier == "right" else "left", double=modifier == "double")
            return {
                "handled_fast": True,
                "action": "tap_region",
                "target": target_low,
                "coords": [cx, cy],
                "window_title": meta["title"],
                "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "summary": f"Tapped {target_low}.",
            }

        controls = _collect_foreground_uia_controls(meta["hwnd"], limit=320) if (meta["hwnd"] and not dry_run) else []
        if prefer_tab:
            tab_controls = [c for c in controls if c.get("control_type") == "TabItem"]
            matched = _match_control(target, tab_controls, preferred_type="TabItem") or _match_control(target, controls, preferred_type=preferred_type)
            if matched is None and not dry_run:
                for w in _get_visible_windows(meta):
                    if (
                        any(b in str(w.get("title") or "").lower() for b in ("brave", "chrome", "edge", "firefox"))
                        and not w.get("minimized")
                        and int(w["hwnd"]) != int(meta["hwnd"] or 0)
                    ):
                        b_tabs = _collect_window_tabs(int(w["hwnd"]))
                        matched = _match_control(target, b_tabs, preferred_type="TabItem")
                        if matched is not None:
                            _force_foreground_window(int(w["hwnd"]))
                            break
        else:
            matched = _match_control(target, controls, preferred_type=preferred_type)
        if matched is not None:
            cx, cy = matched["center"]
            if not dry_run:
                _win32_click(cx, cy, button="right" if modifier == "right" else "left", double=modifier == "double")
            return {
                "handled_fast": True,
                "action": "tap_uia_control",
                "target": matched["name"],
                "coords": [cx, cy],
                "window_title": meta["title"],
                "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "summary": f"Clicked {matched['name']}.",
            }
        if dry_run:
            return {
                "handled_fast": True,
                "action": "tap_requested",
                "target": target,
                "coords": None,
                "window_title": meta["title"],
                "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "summary": f"Tap target '{target}' queued.",
            }

    return {
        "handled_fast": False,
        "action": "none",
        "target": clean,
        "coords": None,
        "window_title": meta["title"],
        "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        "summary": "",
    }


def execute_fast_screen_command(command: str, *, dry_run: bool = False) -> Dict[str, Any]:
    """Execute ultra-fast Win32/UIA tap, scroll, click, chained, or browser/OS navigation from voice text."""
    t0 = time.perf_counter()
    clean = _normalize_voice_command(command)
    low = clean.lower()
    meta = _foreground_window_meta()

    def _run_chain_if_valid(clauses: List[str]) -> Optional[Dict[str, Any]]:
        if not (2 <= len(clauses) <= 4):
            return None
        probes = [_execute_fast_core(c, c.lower(), meta, t0, dry_run=True) for c in clauses]
        if not all(p.get("handled_fast") for p in probes):
            return None
        if dry_run:
            executed = probes
        else:
            executed = []
            for idx, clause in enumerate(clauses):
                if idx > 0:
                    time.sleep(0.05)
                cur_meta = _foreground_window_meta()
                executed.append(_execute_fast_core(clause, clause.lower(), cur_meta, t0, dry_run=False))
        summaries = [str(step.get("summary") or "").rstrip(".") for step in executed if step.get("summary")]
        return {
            "handled_fast": True,
            "action": "chained_actions",
            "target": ", ".join(str(step.get("target") or "") for step in executed),
            "steps": [step.get("action") for step in executed],
            "coords": None,
            "window_title": meta["title"],
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "summary": (", then ".join(summaries) + ".") if summaries else "Done.",
        }

    # Explicit multi-step delimiters ("and then", "then", ";") execute as chains BEFORE greedy single-step matching
    if re.search(r"\s+(?:and\s+then|then)\s+|;\s+", clean, re.IGNORECASE):
        seq_clauses = [
            _normalize_voice_command(c)
            for c in re.split(r"\s+(?:and\s+then|then)\s+|;\s+", clean, flags=re.IGNORECASE)
            if c and c.strip()
        ]
        chained = _run_chain_if_valid(seq_clauses)
        if chained is not None:
            return chained

    res = _execute_fast_core(clean, low, meta, t0, dry_run=dry_run)
    if res.get("handled_fast"):
        return res
    parts = re.split(r"[.!]+(?:\s+|$)", clean, maxsplit=1)
    if len(parts) > 1 and parts[0].strip():
        first_clean = _normalize_voice_command(parts[0])
        if first_clean and first_clean.lower() != low:
            retry = _execute_fast_core(first_clean, first_clean.lower(), meta, t0, dry_run=dry_run)
            if retry.get("handled_fast"):
                return retry

    # Multi-step chained voice commands joined by "and": "open Brave and go to GitHub", "select all and copy"
    chain_clauses = [
        _normalize_voice_command(c)
        for c in re.split(r"\s+(?:and\s+then|then|and)\s+", clean, flags=re.IGNORECASE)
        if c and c.strip()
    ]
    chained = _run_chain_if_valid(chain_clauses)
    if chained is not None:
        return chained
    return res


def dispatch_structured_tool_call(
    tool: str,
    arg: str = "",
    extra: str = "",
    *,
    dry_run: bool = False,
) -> Dict[str, Any]:
    """Execute a structured Tier-2 LLM tool call deterministically through the unified PC/UIA engine."""
    from sunday.desktop.pc_actions import execute_pc_tool

    t_name = re.sub(r"\s+", "_", (tool or "").strip().lower())
    if not t_name or t_name == "none":
        return {"handled_fast": False, "action": "none", "target": (arg or "").strip(), "summary": ""}
    return execute_pc_tool(t_name, {"arg": arg, "extra": extra}, dry_run=dry_run)


class HostWakeMonitor:
    """Low-resource background Windows winmm microphone listener for the 'Sunday' wake word and optional Hold-to-Talk."""

    _SAFE_LIVE_ACTIONS = frozenset({
        "open_app",
        "focus_app",
        "open_url",
        "youtube_search",
        "web_search",
        "open_folder",
        "switch_tab",
    })

    def __init__(self) -> None:
        import collections

        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._stt_thread: Optional[threading.Thread] = None
        self._stt_queue: "queue.Queue[Tuple[Any, ...]]" = queue.Queue(maxsize=3)
        self._running = False
        self._seq = 0
        self._events: collections.deque[Dict[str, Any]] = collections.deque(maxlen=25)
        self._whistle: Any = None
        self._kokoro: Any = None
        self._tts_cache: Dict[str, tuple[bytes, float]] = {}
        self._tts_gen: int = 0
        self._tts_playing: bool = False
        self._thinking: bool = False
        self._tts_started_at: float = 0.0
        self._tts_ended_at: float = 0.0
        self._tts_until: float = 0.0
        self._last_spoken_text: str = ""
        self._last_spoken_at: float = 0.0
        self._active_wav_buf: Optional[bytes] = None
        self._awake_until: float = 0.0
        self._had_conversation: bool = False
        self._idle_timeout_s: float = 5.0
        self._level: float = 0.0
        self._state_event = threading.Event()
        self._state_version: int = 0
        self._ptt_active: bool = False
        self._ptt_chunks: List[bytes] = []
        self._partial_transcript: str = ""
        self._partial_busy: bool = False
        self._last_partial_ts: float = 0.0
        self._prev_partial_norm: str = ""
        self._live_steps: List[str] = []
        self._live_consumed_text: str = ""
        self._live_consumed_reply: str = ""
        self._live_consumed_at: float = 0.0
        self._prompt_cache_text: str = ""
        self._prompt_cache_ts: float = 0.0
        self._ask_metrics: collections.deque[Dict[str, Any]] = collections.deque(maxlen=30)
        self._last_stt_ms: float = 0.0

    def record_ask_metric(
        self,
        *,
        transcript: str,
        action: str,
        route_type: str,
        total_ms: float,
        stt_ms: Optional[float] = None,
    ) -> None:
        with self._lock:
            used_stt = float(self._last_stt_ms if stt_ms is None else stt_ms)
            self._last_stt_ms = 0.0
            total_val = round(max(1.0, float(total_ms)), 1)
            stt_val = round(max(0.0, min(total_val, used_stt)), 1)
            route_val = round(max(0.0, total_val - stt_val), 1)
            idx = len(self._ask_metrics) + 1
            short = (transcript or action or f"Ask {idx}").strip()
            if len(short) > 48:
                short = short[:45] + "..."
            self._ask_metrics.append({
                "label": f"#{idx}",
                "transcript": short,
                "action": action or "unknown",
                "route_type": route_type,
                "total_ms": total_val,
                "stt_ms": stt_val,
                "route_ms": route_val,
                "fast_ms": total_val if route_type in ("fast", "shortcut") else 0.0,
                "speculative_ms": total_val if route_type == "speculative" else 0.0,
                "llm_ms": total_val if route_type == "llm" else 0.0,
                "timestamp": time.time(),
            })

    def get_ask_metrics(self) -> Dict[str, Any]:
        with self._lock:
            asks = [dict(a) for a in self._ask_metrics]
        for i, a in enumerate(asks, start=1):
            a["label"] = f"#{i}"
        totals = sorted(a["total_ms"] for a in asks)
        median_ms = round(totals[len(totals) // 2], 1) if totals else 0.0
        instant_count = sum(1 for a in asks if a["route_type"] in ("fast", "shortcut"))
        instant_pct = round((instant_count / len(asks)) * 100.0, 1) if asks else 0.0
        spec_count = sum(1 for a in asks if a["route_type"] == "speculative")
        return {
            "asks": asks,
            "total_asks": len(asks),
            "median_ms": median_ms,
            "instant_pct": instant_pct,
            "speculative_hits": spec_count,
        }

    def _notify_state_change(self) -> None:
        self._state_version += 1
        self._state_event.set()

    def push_step(self, step: str) -> None:
        clean = (step or "").strip()
        if not clean:
            return
        with self._lock:
            if not self._live_steps or self._live_steps[-1] != clean:
                self._live_steps.append(clean)
                if len(self._live_steps) > 6:
                    self._live_steps = self._live_steps[-6:]
        self._notify_state_change()

    def clear_steps(self) -> None:
        with self._lock:
            self._live_steps = []
        self._notify_state_change()

    def consume_live_fast(self, transcript: str) -> Optional[str]:
        norm = re.sub(r"\s+", " ", (transcript or "").strip().lower()).strip(" .,!?")
        if not norm:
            return None
        with self._lock:
            if (
                self._live_consumed_text
                and self._live_consumed_text == norm
                and (time.time() - self._live_consumed_at) < 12.0
            ):
                reply = self._live_consumed_reply
                self._live_consumed_text = ""
                self._live_consumed_reply = ""
                return reply
        return None

    def start_ptt_capture(self) -> Dict[str, Any]:
        """Begin immediate hold-to-talk PCM buffering, bypassing VAD wake delay."""
        self.interrupt_speech()
        with self._lock:
            self._ptt_active = True
            self._ptt_chunks = []
            self._partial_transcript = ""
            self._prev_partial_norm = ""
            self._live_steps = []
            self._live_consumed_text = ""
            self._live_consumed_reply = ""
            self._awake_until = max(self._awake_until, time.time() + 60.0)
            snap = {"active": True, "ptt_active": True, "running": self._running}
        prewarm_screen_context()
        self._notify_state_change()
        return snap

    def stop_ptt_capture(self) -> Dict[str, Any]:
        """Flush buffered hold-to-talk audio directly to Whisper with zero trailing-silence wait."""
        with self._lock:
            was_active = self._ptt_active
            self._ptt_active = False
            pcm_all = b"".join(self._ptt_chunks)
            self._ptt_chunks = []
            self._awake_until = max(self._awake_until, time.time() + 15.0)
        if len(pcm_all) >= 3200:
            while self._stt_queue.full():
                try:
                    self._stt_queue.get_nowait()
                except queue.Empty:
                    break
            try:
                self._stt_queue.put_nowait((pcm_all, True, True))
            except queue.Full:
                pass
        self._notify_state_change()
        return {
            "active": True,
            "ptt_active": False,
            "was_active": was_active,
            "queued_bytes": len(pcm_all),
            "running": self._running,
        }

    def is_awake(self) -> bool:
        now = time.time()
        with self._lock:
            return now < self._awake_until

    def _flush_stt_queue(self) -> None:
        while not self._stt_queue.empty():
            try:
                self._stt_queue.get_nowait()
            except queue.Empty:
                break

    def begin_thinking(self) -> None:
        with self._lock:
            self._thinking = True
        self._flush_stt_queue()
        self._notify_state_change()

    def end_thinking(self) -> None:
        with self._lock:
            self._thinking = False
        self._notify_state_change()

    def activate_listening(
        self,
        seconds: Optional[float] = None,
        *,
        conversation_active: Optional[bool] = None,
    ) -> Dict[str, Any]:
        self.interrupt_speech()
        with self._lock:
            if conversation_active is True:
                self._had_conversation = True
                self._idle_timeout_s = 15.0
            elif conversation_active is False:
                self._had_conversation = False
                self._idle_timeout_s = 5.0
            dur = float(seconds) if seconds is not None else self._idle_timeout_s
            dur = max(1.0, min(60.0, dur))
            self._awake_until = max(time.time(), self._tts_until) + dur
            self._partial_transcript = ""
            self._live_steps = []
            snap = {
                "active": True,
                "awake_until": self._awake_until,
                "idle_timeout_seconds": self._idle_timeout_s,
                "running": self._running,
            }
        prewarm_screen_context()
        self._notify_state_change()
        return snap

    def deactivate_listening(self) -> Dict[str, Any]:
        self.interrupt_speech()
        with self._lock:
            self._awake_until = 0.0
            self._had_conversation = False
            self._idle_timeout_s = 5.0
            snap = {
                "active": False,
                "awake_until": 0.0,
                "idle_timeout_seconds": 5.0,
                "running": self._running,
            }
        self._notify_state_change()
        return snap

    def _get_kokoro(self):
        if self._kokoro is None:
            from sunday.voice import KokoroService

            self._kokoro = KokoroService()
        return self._kokoro

    def _synthesize_cached_wav(self, text: str) -> tuple[bytes, float]:
        import struct

        clean = " ".join((text or "").split()).strip()
        if not clean:
            return b"", 0.0
        cached = self._tts_cache.get(clean)
        if cached is not None:
            return cached
        wav_bytes = self._get_kokoro().synthesize_wav(clean)
        # Compute duration from WAV header (bytes 28..32 = byte_rate, 40..44 = data_size)
        duration_s = 0.6
        if len(wav_bytes) > 44:
            byte_rate = struct.unpack_from("<I", wav_bytes, 28)[0] or 48000
            data_size = len(wav_bytes) - 44
            duration_s = max(0.25, data_size / float(byte_rate))
        if len(self._tts_cache) >= 64:
            self._tts_cache.pop(next(iter(self._tts_cache)))
        self._tts_cache[clean] = (wav_bytes, duration_s)
        return wav_bytes, duration_s

    def _warmup_tts_cache(self) -> None:
        phrases = (
            "Right at your service, sir.",
            "Standing by, sir.",
            "Opened Sunday.",
            "Please sign in to Sunday.",
            "Opening Brave.",
            "Opening File Explorer.",
            "Opened Downloads.",
            "Switched to next tab.",
            "Closed current tab.",
            "Scrolled down.",
            "Scrolled up.",
            "Copied.",
            "Pasted.",
            "Searching in Brave.",
        )
        for p in phrases:
            if self._stop_event.is_set():
                break
            try:
                self._synthesize_cached_wav(p)
            except Exception:
                break

    def interrupt_speech(self) -> bool:
        """Abort active host TTS playback immediately on user barge-in or dismiss."""
        with self._lock:
            was_playing = self._tts_playing or time.time() < self._tts_until
            self._tts_gen += 1
            self._tts_playing = False
            self._tts_until = 0.0
            self._tts_ended_at = 0.0
        self._notify_state_change()
        if not was_playing:
            return False
        if sys.platform == "win32":
            try:
                import winsound

                winsound.PlaySound(None, getattr(winsound, "SND_PURGE", 0))
            except Exception:
                try:
                    import winsound

                    winsound.PlaySound(None, 0)
                except Exception as exc:
                    logger.debug("Ignored error in interrupt_speech: %s", exc)
        return True

    @staticmethod
    def _split_tts_sentences(text: str) -> List[str]:
        """Split text into compact speakable sentence chunks for low-latency streamed Kokoro synthesis."""
        raw = [p.strip() for p in re.split(r"(?<=[.!?])\s+", (text or "").strip()) if p.strip()]
        if len(raw) <= 1:
            return raw
        merged: List[str] = []
        buf = ""
        for part in raw:
            if not buf:
                buf = part
            elif len(buf) < 16 or (len(buf) + len(part) + 1 <= 220 and len(part) < 28):
                buf = f"{buf} {part}"
            else:
                merged.append(buf)
                buf = part
        if buf:
            merged.append(buf)
        return merged

    def speak_text(self, text: str, *, extend_awake: bool = True) -> bool:
        """Synthesize and stream speech sentence-by-sentence on Windows host with barge-in & echo tracking."""
        if sys.platform != "win32":
            return False
        clean = " ".join((text or "").split()).strip()
        if not clean:
            return False

        chunks = self._split_tts_sentences(clean) or [clean]

        def _play() -> None:
            import concurrent.futures
            import logging
            import tempfile

            wake_logger = logging.getLogger("sunday.wake")
            my_gen = 0
            try:
                import winsound

                with self._lock:
                    self._tts_gen += 1
                    my_gen = self._tts_gen
                    now = time.time()
                    self._thinking = False
                    self._tts_playing = True
                    self._tts_started_at = now
                    self._tts_until = now + 2.0
                    self._last_spoken_text = clean
                    self._last_spoken_at = now
                self._flush_stt_queue()
                self._notify_state_change()

                with concurrent.futures.ThreadPoolExecutor(max_workers=1) as synth_pool:
                    next_future = synth_pool.submit(self._synthesize_cached_wav, chunks[0])
                    for idx, _chunk in enumerate(chunks):
                        if self._stop_event.is_set():
                            return
                        with self._lock:
                            if self._tts_gen != my_gen or not self._tts_playing:
                                return
                        wav_bytes, duration_s = next_future.result()
                        if idx + 1 < len(chunks):
                            next_future = synth_pool.submit(self._synthesize_cached_wav, chunks[idx + 1])
                        if not wav_bytes:
                            continue
                        wav_path = os.path.join(
                            tempfile.gettempdir(),
                            f"sunday_host_tts_{os.getpid()}_{idx % 4}.wav",
                        )
                        with open(wav_path, "wb") as wf:
                            wf.write(wav_bytes)
                        with self._lock:
                            if self._tts_gen != my_gen or not self._tts_playing:
                                return
                            now_c = time.time()
                            end_ts = now_c + duration_s + 0.15
                            self._tts_until = end_ts
                            self._last_spoken_at = now_c
                            self._active_wav_buf = wav_bytes
                            if extend_awake:
                                self._awake_until = max(self._awake_until, end_ts + self._idle_timeout_s)
                        self._flush_stt_queue()
                        self._notify_state_change()
                        winsound.PlaySound(
                            wav_path,
                            winsound.SND_FILENAME | winsound.SND_ASYNC | getattr(winsound, "SND_NODEFAULT", 0),
                        )
                        while not self._stop_event.is_set():
                            with self._lock:
                                if self._tts_gen != my_gen or not self._tts_playing:
                                    return
                                if time.time() >= end_ts:
                                    break
                            time.sleep(0.035)
            except Exception as exc:
                wake_logger.warning("Host TTS playback failed: %s", exc)
            finally:
                self._flush_stt_queue()
                with self._lock:
                    if my_gen and self._tts_gen == my_gen:
                        self._tts_playing = False
                        self._tts_until = 0.0
                        now_end = time.time()
                        self._tts_ended_at = now_end
                        self._last_spoken_at = now_end
                self._notify_state_change()

        threading.Thread(target=_play, name="sunday-host-tts", daemon=True).start()
        return True

    def _warmup_stt_engine(self) -> None:
        try:
            if self._whistle is None:
                from sunday.voice import WhistleService

                self._whistle = WhistleService()
            _ = self._whistle.status()
        except Exception as exc:
            logger.debug("Ignored error in _warmup_stt_engine: %s", exc)

    def start(self) -> bool:
        import logging

        if sys.platform != "win32":
            return False
        if self._running and self._thread is not None and self._thread.is_alive():
            return True

        self._stop_event.clear()
        self._running = True
        self._stt_thread = threading.Thread(target=self._stt_worker_loop, name="sunday-wake-stt", daemon=True)
        self._stt_thread.start()
        self._thread = threading.Thread(target=self._listen_loop, name="sunday-wake-monitor", daemon=True)
        self._thread.start()
        threading.Thread(target=self._warmup_stt_engine, name="sunday-stt-warmup", daemon=True).start()
        threading.Thread(target=self._warmup_tts_cache, name="sunday-tts-warmup", daemon=True).start()
        threading.Thread(target=_index_windows_start_apps, name="sunday-start-index", daemon=True).start()
        logging.getLogger("sunday.wake").info("HostWakeMonitor threads started.")
        return True

    def stop(self) -> None:
        self._stop_event.set()
        self._running = False
        self.interrupt_speech()
        with self._lock:
            self._awake_until = 0.0
            self._had_conversation = False
            self._idle_timeout_s = 5.0
            self._thinking = False
            self._level = 0.0
        self._flush_stt_queue()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.5)
        if self._stt_thread is not None and self._stt_thread.is_alive():
            self._stt_thread.join(timeout=1.5)

    def get_events_since(self, since_seq: int = 0) -> Dict[str, Any]:
        now = time.time()
        with self._lock:
            ev = [e for e in self._events if int(e["seq"]) > int(since_seq)]
            awake = now < self._awake_until
            speaking = self._tts_playing or (now < self._tts_until)
            return {
                "running": self._running,
                "awake": awake,
                "speaking": speaking,
                "ptt_active": self._ptt_active,
                "partial_transcript": self._partial_transcript,
                "live_steps": list(self._live_steps),
                "idle_timeout_seconds": self._idle_timeout_s,
                "latest_seq": self._seq,
                "level": round(self._level, 3),
                "events": ev,
            }

    @staticmethod
    def _normalize_echo_tokens(text: str) -> List[str]:
        return re.findall(r"[a-z0-9]+", (text or "").lower())

    @staticmethod
    def compute_barge_in_threshold(echo_floor: float, speech_thresh: float) -> float:
        """Calibrated host microphone barge-in threshold balancing speaker rejection and close-mic interruption."""
        return max(0.014, min(0.12, float(echo_floor) * 1.95), float(speech_thresh) * 3.0)

    def _is_self_echo(self, transcript: str, now_ts: Optional[float] = None) -> bool:
        now = time.time() if now_ts is None else now_ts
        with self._lock:
            spoken = self._last_spoken_text
            spoken_at = self._last_spoken_at
            tts_playing = self._tts_playing or (now < self._tts_until)
        if not spoken:
            return False
        age = now - spoken_at
        if age > 8.0:
            return False
        norm_txt = " ".join(self._normalize_echo_tokens(transcript))
        if not norm_txt:
            return True
        parsed = parse_wake_utterance(transcript)
        # Explicit user wake+command overrides echo suppression unless literally repeating Sunday's auth prompt
        if parsed.get("wake_detected") and parsed.get("command") and "sign in to sunday" not in norm_txt:
            return False
        if not tts_playing and age > 2.0:
            return False
        if any(phrase in norm_txt for phrase in _CANNED_ECHO_PHRASES):
            return True
        norm_spoken = " ".join(self._normalize_echo_tokens(spoken))
        if not norm_spoken:
            return False
        if tts_playing:
            if norm_txt in norm_spoken and len(norm_txt) >= 5:
                return True
            t_words = set(norm_txt.split())
            s_words = set(norm_spoken.split())
            if t_words and (len(t_words & s_words) / float(len(t_words))) >= 0.40:
                return True
            return SequenceMatcher(None, norm_txt, norm_spoken).ratio() >= 0.40
        if norm_txt in norm_spoken and len(norm_txt) >= 8:
            return True
        t_words = set(norm_txt.split())
        s_words = set(norm_spoken.split())
        if len(t_words) >= 3 and (len(t_words & s_words) / float(len(t_words))) >= 0.70:
            return True
        return SequenceMatcher(None, norm_txt, norm_spoken).ratio() >= 0.70

    def _build_dynamic_prompt(self) -> str:
        """Build Whisper biasing prompt from open windows and learned shortcuts (cached 5s)."""
        now = time.monotonic()
        with self._lock:
            if self._prompt_cache_text and (now - self._prompt_cache_ts) < 5.0:
                return self._prompt_cache_text

        hints: List[str] = ["Sunday", "open", "close", "click", "switch tab", "search", "snap left", "snap right"]
        seen = {h.lower() for h in hints}
        is_test = "pytest" in sys.modules or bool(os.environ.get("PYTEST_CURRENT_TEST"))
        if sys.platform == "win32" and not is_test:
            try:
                for win in _enumerate_visible_windows()[:12]:
                    app_name = str(win.get("app_name") or "").strip()
                    if app_name and app_name.lower() not in seen:
                        seen.add(app_name.lower())
                        hints.append(app_name)
                    title = str(win.get("title") or "").split(" - ")[-1].strip()
                    if title and len(title) <= 32 and title.lower() not in seen:
                        seen.add(title.lower())
                        hints.append(title)
            except Exception as exc:
                logger.debug("Ignored error in _build_dynamic_prompt: %s", exc)
        try:
            from sunday.desktop.learned_shortcuts import get_learned_shortcuts

            for trig in get_learned_shortcuts().list_trigger_names(15):
                if trig and trig.lower() not in seen:
                    seen.add(trig.lower())
                    hints.append(trig)
        except Exception as exc:
            logger.debug("Ignored error in _build_dynamic_prompt: %s", exc)

        prompt = "Sunday: " + ", ".join(hints[:36]) + "."
        with self._lock:
            self._prompt_cache_text = prompt
            self._prompt_cache_ts = now
        return prompt

    def _transcribe_pcm(self, pcm_bytes: bytes, *, fast_mode: bool = True, vad_filter: bool = True) -> str:
        import asyncio
        import struct

        if len(pcm_bytes) < 3200:
            return ""
        if self._whistle is None:
            from sunday.voice import WhistleService

            self._whistle = WhistleService()

        header = struct.pack(
            "<4sI4s4sIHHIIHH4sI",
            b"RIFF",
            36 + len(pcm_bytes),
            b"WAVE",
            b"fmt ",
            16,
            1,
            1,
            16000,
            32000,
            2,
            16,
            b"data",
            len(pcm_bytes),
        )
        wav_bytes = header + pcm_bytes
        prompt = self._build_dynamic_prompt()
        t0_stt = time.perf_counter()
        if getattr(self._whistle, "_whisper_model", None) is not None:
            res = self._whistle._transcribe_faster_whisper(
                wav_bytes,
                "en",
                vad_filter=vad_filter,
                vad_threshold=0.28,
                vad_min_silence_ms=300,
                vad_speech_pad_ms=160,
                initial_prompt=prompt,
                fast_mode=fast_mode,
            )
        else:
            res = asyncio.run(self._whistle.transcribe(wav_bytes, "en"))
        if vad_filter or not self._partial_busy:
            with self._lock:
                self._last_stt_ms = round((time.perf_counter() - t0_stt) * 1000.0, 1)
        return _clean_wake_transcript(str((res or {}).get("text") or "").strip())

    def _run_partial_stt(self, pcm_bytes: bytes) -> None:
        try:
            from sunday.voice import voice_session_manager

            wake_cfg = voice_session_manager.get_wake_config()
            if not wake_cfg.get("live_partials_enabled", True):
                return
            allow_live_fast = bool(wake_cfg.get("live_fast_enabled", True))
        except Exception:
            allow_live_fast = True

        with self._lock:
            if self._partial_busy:
                return
            self._partial_busy = True
            self._last_partial_ts = time.time()

        def _worker() -> None:
            try:
                txt = self._transcribe_pcm(pcm_bytes, fast_mode=True, vad_filter=False)
                if not txt or self._is_self_echo(txt):
                    return
                parsed = parse_wake_utterance(txt)
                cmd = (parsed.get("command") or txt).strip()
                norm = re.sub(r"\s+", " ", cmd.lower()).strip(" .,!?")
                with self._lock:
                    was_same = bool(norm and norm == self._prev_partial_norm)
                    self._prev_partial_norm = norm
                    self._partial_transcript = txt
                    already_consumed = bool(self._live_consumed_text and self._live_consumed_text == norm)
                self._notify_state_change()

                # Mid-sentence safe deterministic execution when a non-mutating command stabilizes
                is_test = "pytest" in sys.modules or bool(os.environ.get("PYTEST_CURRENT_TEST"))
                if allow_live_fast and was_same and not already_consumed and not is_test and sys.platform == "win32" and cmd:
                    probe = execute_fast_screen_command(cmd, dry_run=True)
                    if probe.get("handled_fast") and probe.get("action") in self._SAFE_LIVE_ACTIONS:
                        exec_res = execute_fast_screen_command(cmd, dry_run=False)
                        if exec_res.get("handled_fast"):
                            with self._lock:
                                self._live_consumed_text = norm
                                self._live_consumed_reply = str(exec_res.get("summary") or "Done.")
                                self._live_consumed_at = time.time()
                            self.push_step(str(exec_res.get("summary") or "Done."))
            except Exception as exc:
                logger.debug("Ignored error in _worker: %s", exc)
            finally:
                with self._lock:
                    self._partial_busy = False

        threading.Thread(target=_worker, name="sunday-partial-stt", daemon=True).start()

    def _stt_worker_loop(self) -> None:
        import logging

        wake_logger = logging.getLogger("sunday.wake")
        while not self._stop_event.is_set() or not self._stt_queue.empty():
            try:
                item = self._stt_queue.get(timeout=0.15)
            except queue.Empty:
                continue
            if len(item) == 3:
                pcm_all, awake_at_capture, skip_vad = item
            else:
                pcm_all, awake_at_capture = item
                skip_vad = False
            try:
                txt = self._transcribe_pcm(pcm_all, fast_mode=True, vad_filter=not skip_vad)
                if not txt:
                    with self._lock:
                        self._partial_transcript = ""
                    self._notify_state_change()
                    continue
                if self._is_self_echo(txt):
                    wake_logger.debug("Suppressed speaker self-echo: %r", txt)
                    continue
                parsed = parse_wake_utterance(txt)
                with self._lock:
                    is_awake = awake_at_capture or (time.time() < self._awake_until)
                    if not (parsed.get("wake_detected") or is_awake):
                        continue
                    wake_logger.info("Wake speech detected: %r (awake=%s, skip_vad=%s)", txt, is_awake, skip_vad)
                    self._partial_transcript = ""
                    if parsed.get("dismiss_explicit"):
                        self._awake_until = 0.0
                        self._had_conversation = False
                        self._idle_timeout_s = 5.0
                    elif parsed.get("wake_detected") and not parsed.get("command") and not is_awake:
                        self._had_conversation = False
                        self._idle_timeout_s = 5.0
                        self._awake_until = time.time() + 5.0
                    else:
                        self._had_conversation = True
                        self._idle_timeout_s = 15.0
                        self._awake_until = time.time() + 15.0
                    self._seq += 1
                    self._events.append(
                        {
                            "seq": self._seq,
                            "transcript": txt,
                            "parsed": parsed,
                            "awake_at_capture": bool(is_awake),
                            "timestamp": time.time(),
                        }
                    )
                self._notify_state_change()
            except Exception as exc:
                wake_logger.debug("Host wake transcription failed: %s", exc)

    def _listen_loop(self) -> None:
        import array
        import collections
        import ctypes.wintypes as wt
        import logging
        import math

        wake_logger = logging.getLogger("sunday.wake")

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
        buf_len = 3200  # 100ms at 16kHz 16-bit mono

        def _enqueue_stt(pcm_bytes: bytes, awake_snap: bool) -> None:
            while self._stt_queue.full():
                try:
                    self._stt_queue.get_nowait()
                except queue.Empty:
                    break
            try:
                self._stt_queue.put_nowait((pcm_bytes, awake_snap))
            except queue.Full:
                pass

        no_dev_attempts = 0
        try:
            while not self._stop_event.is_set():
                try:
                    num_devs = int(winmm.waveInGetNumDevs())
                except Exception:
                    num_devs = 0
                if num_devs <= 0:
                    no_dev_attempts += 1
                    if no_dev_attempts == 1 or no_dev_attempts % 15 == 0:
                        wake_logger.warning(
                            "HostWakeMonitor waiting for Windows microphone input (waveInGetNumDevs=0, attempt=%s).",
                            no_dev_attempts,
                        )
                    wait_s = min(5.0, 1.0 * (1.5 ** min(no_dev_attempts - 1, 4)))
                    self._stop_event.wait(wait_s)
                    continue

                hwi = ctypes.c_void_p()
                open_rc = winmm.waveInOpen(ctypes.byref(hwi), 0xFFFFFFFF, ctypes.byref(wfx), 0, 0, 0)
                if open_rc != 0 or not hwi.value:
                    wake_logger.warning("HostWakeMonitor waveInOpen failed (rc=%s, devs=%s); retrying in 2s.", open_rc, num_devs)
                    self._stop_event.wait(2.0)
                    continue

                no_dev_attempts = 0
                raw_bufs = [ctypes.create_string_buffer(buf_len) for _ in range(8)]
                hdrs = [
                    WAVEHDR(ctypes.cast(b, ctypes.c_char_p), buf_len, 0, i, 0, 0, None, 0)
                    for i, b in enumerate(raw_bufs)
                ]
                preroll: collections.deque[bytes] = collections.deque(maxlen=6)
                speech_chunks: List[bytes] = []
                barge_frames: List[bytes] = []
                speech_active = False
                speech_awake_flag = False
                voiced_frames = 0
                silent_frames = 0
                noise_floor = 0.0010
                echo_floor = 0.008

                try:
                    for h in hdrs:
                        prep_rc = int(winmm.waveInPrepareHeader(hwi, ctypes.byref(h), ctypes.sizeof(h)))
                        if prep_rc != 0:
                            raise RuntimeError(f"waveInPrepareHeader failed (rc={prep_rc})")
                        add_rc = int(winmm.waveInAddBuffer(hwi, ctypes.byref(h), ctypes.sizeof(h)))
                        if add_rc != 0:
                            raise RuntimeError(f"initial waveInAddBuffer failed (rc={add_rc})")

                    start_rc = int(winmm.waveInStart(hwi))
                    if start_rc != 0:
                        raise RuntimeError(f"waveInStart failed (rc={start_rc})")
                    wake_logger.info("HostWakeMonitor microphone capture active (16kHz mono, devs=%s).", num_devs)
                    last_frame_ts = time.monotonic()

                    while not self._stop_event.is_set():
                        got_frame = False
                        for i, h in enumerate(hdrs):
                            if h.dwFlags & 0x00000001:  # WHDR_DONE
                                got_frame = True
                                last_frame_ts = time.monotonic()
                                rec_len = int(h.dwBytesRecorded)
                                if rec_len >= 2:
                                    now_ts = time.time()
                                    frame = raw_bufs[i].raw[:rec_len]
                                    samples = array.array("h")
                                    samples.frombytes(frame[: rec_len - (rec_len % 2)])
                                    rms = math.sqrt(sum(s * s for s in samples) / max(1, len(samples))) / 32768.0
                                    speech_thresh = max(0.0018, min(0.012, noise_floor * 2.4))

                                    with self._lock:
                                        tts_playing = self._tts_playing or (now_ts < self._tts_until)
                                        thinking = self._thinking
                                        tts_started_at = self._tts_started_at
                                        tts_ended_at = self._tts_ended_at
                                        cur_awake = now_ts < self._awake_until
                                        ptt_active = self._ptt_active
                                        last_partial_ts = self._last_partial_ts
                                        partial_busy = self._partial_busy

                                    if ptt_active:
                                        raw_level = min(1.0, max(0.0, (rms - noise_floor) * 65.0))
                                        self._level = max(raw_level, self._level * 0.65)
                                        ptt_snap: Optional[bytes] = None
                                        with self._lock:
                                            if len(self._ptt_chunks) < 600:
                                                self._ptt_chunks.append(frame)
                                            if len(self._ptt_chunks) >= 5 and (now_ts - last_partial_ts) >= 0.60 and not partial_busy:
                                                ptt_snap = b"".join(self._ptt_chunks)
                                        if ptt_snap:
                                            self._run_partial_stt(ptt_snap)
                                    elif tts_playing:
                                        self._level = round(0.32 + 0.36 * abs(math.sin(now_ts * 11.0)), 3)
                                        preroll.clear()
                                        speech_chunks = []
                                        speech_active = False
                                        voiced_frames = 0
                                        silent_frames = 0
                                        if (now_ts - tts_started_at) < 0.25:
                                            echo_floor = max(echo_floor * 0.70 + rms * 0.30, rms)
                                            barge_frames.clear()
                                        else:
                                            barge_thresh = self.compute_barge_in_threshold(echo_floor, speech_thresh)
                                            if rms >= barge_thresh:
                                                barge_frames.append(frame)
                                                if len(barge_frames) >= 2:
                                                    wake_logger.info("User barge-in detected (rms=%.4f thresh=%.4f)", rms, barge_thresh)
                                                    self.interrupt_speech()
                                                    speech_active = True
                                                    speech_awake_flag = True
                                                    voiced_frames = len(barge_frames)
                                                    speech_chunks = list(barge_frames)
                                                    barge_frames.clear()
                                                    silent_frames = 0
                                            else:
                                                barge_frames.clear()
                                                echo_floor = echo_floor * 0.85 + rms * 0.15
                                    elif thinking or (tts_ended_at and (now_ts - tts_ended_at) < 0.35):
                                        # Half-duplex THINKING gate + brief post-TTS reverb tail cooldown
                                        preroll.clear()
                                        barge_frames.clear()
                                        speech_chunks = []
                                        speech_active = False
                                        voiced_frames = 0
                                        silent_frames = 0
                                        self._level = round(self._level * 0.65, 3) if self._level > 0.02 else 0.0
                                    else:
                                        barge_frames.clear()
                                        raw_level = min(1.0, max(0.0, (rms - noise_floor) * 65.0))
                                        silence_limit = 7 if cur_awake else 5
                                        if rms > speech_thresh:
                                            self._level = max(raw_level, self._level * 0.65)
                                            if not speech_active:
                                                speech_active = True
                                                speech_awake_flag = cur_awake
                                                speech_chunks = list(preroll)
                                                voiced_frames = 1
                                                if speech_awake_flag:
                                                    prewarm_screen_context()
                                            else:
                                                speech_awake_flag = speech_awake_flag or cur_awake
                                                voiced_frames += 1
                                            if speech_awake_flag:
                                                with self._lock:
                                                    self._awake_until = max(self._awake_until, now_ts + 4.0)
                                            silent_frames = 0
                                            speech_chunks.append(frame)
                                            if (
                                                speech_awake_flag
                                                and len(speech_chunks) >= 6
                                                and (now_ts - last_partial_ts) >= 0.65
                                                and not partial_busy
                                            ):
                                                self._run_partial_stt(b"".join(speech_chunks))
                                        elif speech_active:
                                            self._level = max(raw_level, self._level * 0.72)
                                            silent_frames += 1
                                            speech_chunks.append(frame)
                                            max_capture_frames = 120 if (speech_awake_flag or cur_awake) else 55
                                            if silent_frames >= silence_limit or len(speech_chunks) >= max_capture_frames:
                                                pcm_all = b"".join(speech_chunks)
                                                awake_snap = speech_awake_flag
                                                has_speech = voiced_frames >= 2
                                                speech_chunks = []
                                                speech_active = False
                                                speech_awake_flag = False
                                                voiced_frames = 0
                                                silent_frames = 0
                                                if has_speech:
                                                    _enqueue_stt(pcm_all, awake_snap)
                                        else:
                                            noise_floor = max(0.0003, min(0.012, noise_floor * 0.96 + rms * 0.04))
                                            self._level = round(self._level * 0.65, 3) if self._level > 0.02 else 0.0
                                            preroll.append(frame)
                                h.dwBytesRecorded = 0
                                h.dwFlags &= ~0x00000001
                                rc = int(winmm.waveInAddBuffer(hwi, ctypes.byref(h), ctypes.sizeof(h)))
                                if rc == 34:  # WAVERR_UNPREPARED
                                    winmm.waveInPrepareHeader(hwi, ctypes.byref(h), ctypes.sizeof(h))
                                    rc = int(winmm.waveInAddBuffer(hwi, ctypes.byref(h), ctypes.sizeof(h)))
                                if rc != 0:
                                    raise RuntimeError(f"waveInAddBuffer failed (rc={rc})")
                        if not got_frame:
                            if (time.monotonic() - last_frame_ts) > 5.0:
                                raise RuntimeError("mic capture stalled (no frames for 5s)")
                            time.sleep(0.02)
                except Exception as exc:
                    wake_logger.warning("HostWakeMonitor capture loop interrupted (%s); restarting mic capture.", exc)
                finally:
                    self._level = 0.0
                    try:
                        winmm.waveInStop(hwi)
                        winmm.waveInReset(hwi)
                        for h in hdrs:
                            winmm.waveInUnprepareHeader(hwi, ctypes.byref(h), ctypes.sizeof(h))
                        winmm.waveInClose(hwi)
                    except Exception as exc:
                        logger.debug("Ignored error in _listen_loop: %s", exc)
                if not self._stop_event.is_set():
                    self._stop_event.wait(1.0)
        finally:
            self._level = 0.0
            self._running = False


_host_wake_monitor: Optional[HostWakeMonitor] = None


def get_host_wake_monitor() -> HostWakeMonitor:
    global _host_wake_monitor
    if _host_wake_monitor is None:
        _host_wake_monitor = HostWakeMonitor()
    return _host_wake_monitor
