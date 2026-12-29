"""Direct Win32 SendInput mouse (VIRTUALDESK) and keyboard (AT Set-1 scan codes + Unicode) dispatch."""

from __future__ import annotations

import ctypes
import re
import sys
import time
from typing import Dict, List, Optional, Tuple

if sys.platform == "win32":
    from ctypes import wintypes

    _USER32 = ctypes.WinDLL("user32", use_last_error=True)

    _INPUT_MOUSE = 0
    _INPUT_KEYBOARD = 1

    _MOUSEEVENTF_MOVE = 0x0001
    _MOUSEEVENTF_LEFTDOWN = 0x0002
    _MOUSEEVENTF_LEFTUP = 0x0004
    _MOUSEEVENTF_RIGHTDOWN = 0x0008
    _MOUSEEVENTF_RIGHTUP = 0x0010
    _MOUSEEVENTF_MIDDLEDOWN = 0x0020
    _MOUSEEVENTF_MIDDLEUP = 0x0040
    _MOUSEEVENTF_VIRTUALDESK = 0x4000
    _MOUSEEVENTF_ABSOLUTE = 0x8000

    _KEYEVENTF_EXTENDEDKEY = 0x0001
    _KEYEVENTF_KEYUP = 0x0002
    _KEYEVENTF_UNICODE = 0x0004
    _KEYEVENTF_SCANCODE = 0x0008

    _SM_XVIRTUALSCREEN = 76
    _SM_YVIRTUALSCREEN = 77
    _SM_CXVIRTUALSCREEN = 78
    _SM_CYVIRTUALSCREEN = 79

    _ULONG_PTR = ctypes.c_size_t

    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [
            ("dx", wintypes.LONG),
            ("dy", wintypes.LONG),
            ("mouseData", wintypes.DWORD),
            ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", _ULONG_PTR),
        ]

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [
            ("wVk", wintypes.WORD),
            ("wScan", wintypes.WORD),
            ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", _ULONG_PTR),
        ]

    class HARDWAREINPUT(ctypes.Structure):
        _fields_ = [
            ("uMsg", wintypes.DWORD),
            ("wParamL", wintypes.WORD),
            ("wParamH", wintypes.WORD),
        ]

    class _INPUT_UNION(ctypes.Union):
        _fields_ = [
            ("mi", MOUSEINPUT),
            ("ki", KEYBDINPUT),
            ("hi", HARDWAREINPUT),
        ]

    class INPUT(ctypes.Structure):
        _fields_ = [
            ("type", wintypes.DWORD),
            ("union", _INPUT_UNION),
        ]

    _USER32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
    _USER32.SendInput.restype = wintypes.UINT
    _USER32.GetSystemMetrics.argtypes = [ctypes.c_int]
    _USER32.GetSystemMetrics.restype = ctypes.c_int
else:
    INPUT = None  # type: ignore[assignment,misc]


# IBM PC AT Set-1 physical scan codes. Bit 0x80 denotes extended E0-prefixed keys.
SCAN_CODES: Dict[str, int] = {
    "escape": 0x01,
    "esc": 0x01,
    "1": 0x02,
    "2": 0x03,
    "3": 0x04,
    "4": 0x05,
    "5": 0x06,
    "6": 0x07,
    "7": 0x08,
    "8": 0x09,
    "9": 0x0A,
    "0": 0x0B,
    "minus": 0x0C,
    "-": 0x0C,
    "equal": 0x0D,
    "=": 0x0D,
    "backspace": 0x0E,
    "bksp": 0x0E,
    "bs": 0x0E,
    "tab": 0x0F,
    "q": 0x10,
    "w": 0x11,
    "e": 0x12,
    "r": 0x13,
    "t": 0x14,
    "y": 0x15,
    "u": 0x16,
    "i": 0x17,
    "o": 0x18,
    "p": 0x19,
    "[": 0x1A,
    "]": 0x1B,
    "enter": 0x1C,
    "return": 0x1C,
    "ctrl": 0x1D,
    "control": 0x1D,
    "lctrl": 0x1D,
    "a": 0x1E,
    "s": 0x1F,
    "d": 0x20,
    "f": 0x21,
    "g": 0x22,
    "h": 0x23,
    "j": 0x24,
    "k": 0x25,
    "l": 0x26,
    ";": 0x27,
    "'": 0x28,
    "`": 0x29,
    "shift": 0x2A,
    "lshift": 0x2A,
    "\\": 0x2B,
    "z": 0x2C,
    "x": 0x2D,
    "c": 0x2E,
    "v": 0x2F,
    "b": 0x30,
    "n": 0x31,
    "m": 0x32,
    ",": 0x33,
    ".": 0x34,
    "/": 0x35,
    "rshift": 0x36,
    "alt": 0x38,
    "lalt": 0x38,
    "menu": 0x38,
    "space": 0x39,
    " ": 0x39,
    "capslock": 0x3A,
    "f1": 0x3B,
    "f2": 0x3C,
    "f3": 0x3D,
    "f4": 0x3E,
    "f5": 0x3F,
    "f6": 0x40,
    "f7": 0x41,
    "f8": 0x42,
    "f9": 0x43,
    "f10": 0x44,
    "f11": 0x57,
    "f12": 0x58,
    "f13": 0x64,
    "f14": 0x65,
    "f15": 0x66,
    "f16": 0x67,
    "f17": 0x68,
    "f18": 0x69,
    "f19": 0x6A,
    "f20": 0x6B,
    "f21": 0x6C,
    "f22": 0x6D,
    "f23": 0x6E,
    "f24": 0x76,
    # Extended E0-prefixed keys (bit 0x80 set)
    "rctrl": 0x9D,
    "ralt": 0xB8,
    "prtsc": 0xB7,
    "printscreen": 0xB7,
    "home": 0xC7,
    "up": 0xC8,
    "pgup": 0xC9,
    "pageup": 0xC9,
    "left": 0xCB,
    "right": 0xCD,
    "end": 0xCF,
    "down": 0xD0,
    "pgdn": 0xD1,
    "pagedown": 0xD1,
    "insert": 0xD2,
    "ins": 0xD2,
    "delete": 0xD3,
    "del": 0xD3,
    "win": 0xDB,
    "lwin": 0xDB,
    "meta": 0xDB,
    "rwin": 0xDC,
    "apps": 0xDD,
}

_SHIFTED_CHAR_MAP: Dict[str, str] = {
    "!": "1",
    "@": "2",
    "#": "3",
    "$": "4",
    "%": "5",
    "^": "6",
    "&": "7",
    "*": "8",
    "(": "9",
    ")": "0",
    "_": "-",
    "+": "=",
    "{": "[",
    "}": "]",
    "|": "\\",
    ":": ";",
    '"': "'",
    "~": "`",
    "<": ",",
    ">": ".",
    "?": "/",
}


def screen_to_virtual_absolute(
    x: int,
    y: int,
    *,
    virtual_rect: Optional[Tuple[int, int, int, int]] = None,
) -> Tuple[int, int]:
    """Convert virtual-desktop screen pixels to normalized [0, 65535] MOUSEEVENTF_VIRTUALDESK coords."""
    if virtual_rect is not None:
        vx, vy, vw, vh = virtual_rect
    elif sys.platform == "win32":
        vx = int(_USER32.GetSystemMetrics(_SM_XVIRTUALSCREEN))
        vy = int(_USER32.GetSystemMetrics(_SM_YVIRTUALSCREEN))
        vw = int(_USER32.GetSystemMetrics(_SM_CXVIRTUALSCREEN))
        vh = int(_USER32.GetSystemMetrics(_SM_CYVIRTUALSCREEN))
    else:
        vx, vy, vw, vh = 0, 0, 1920, 1080

    vw = max(2, vw)
    vh = max(2, vh)
    abs_x = int(round(((int(x) - vx) * 65535.0) / (vw - 1)))
    abs_y = int(round(((int(y) - vy) * 65535.0) / (vh - 1)))
    return max(0, min(65535, abs_x)), max(0, min(65535, abs_y))


def _dispatch_inputs(events: List["INPUT"]) -> None:
    if sys.platform != "win32":
        raise RuntimeError("SendInput requires Windows")
    if not events:
        return
    arr = (INPUT * len(events))(*events)
    sent = int(_USER32.SendInput(len(events), arr, ctypes.sizeof(INPUT)))
    if sent != len(events):
        err = ctypes.get_last_error()
        raise OSError(err, f"SendInput sent {sent}/{len(events)} events (win32 error {err})")


def _mouse_input(dx: int, dy: int, flags: int) -> "INPUT":
    inp = INPUT()
    inp.type = _INPUT_MOUSE
    inp.union.mi = MOUSEINPUT(dx=dx, dy=dy, mouseData=0, dwFlags=flags, time=0, dwExtraInfo=0)
    return inp


def send_mouse_move(x: int, y: int) -> None:
    ax, ay = screen_to_virtual_absolute(x, y)
    _dispatch_inputs([_mouse_input(ax, ay, _MOUSEEVENTF_MOVE | _MOUSEEVENTF_ABSOLUTE | _MOUSEEVENTF_VIRTUALDESK)])


def send_mouse_click(x: int, y: int, *, button: str = "left", double_click: bool = False) -> None:
    ax, ay = screen_to_virtual_absolute(x, y)
    if button == "right":
        down_flag, up_flag = _MOUSEEVENTF_RIGHTDOWN, _MOUSEEVENTF_RIGHTUP
    elif button == "middle":
        down_flag, up_flag = _MOUSEEVENTF_MIDDLEDOWN, _MOUSEEVENTF_MIDDLEUP
    else:
        down_flag, up_flag = _MOUSEEVENTF_LEFTDOWN, _MOUSEEVENTF_LEFTUP

    events = [
        _mouse_input(ax, ay, _MOUSEEVENTF_MOVE | _MOUSEEVENTF_ABSOLUTE | _MOUSEEVENTF_VIRTUALDESK),
        _mouse_input(0, 0, down_flag),
        _mouse_input(0, 0, up_flag),
    ]
    if double_click:
        events.extend([_mouse_input(0, 0, down_flag), _mouse_input(0, 0, up_flag)])
    _dispatch_inputs(events)


def send_mouse_drag(x: int, y: int, to_x: int, to_y: int, *, button: str = "left", steps: int = 6) -> None:
    ax1, ay1 = screen_to_virtual_absolute(x, y)
    down_flag = _MOUSEEVENTF_RIGHTDOWN if button == "right" else _MOUSEEVENTF_LEFTDOWN
    up_flag = _MOUSEEVENTF_RIGHTUP if button == "right" else _MOUSEEVENTF_LEFTUP

    _dispatch_inputs([
        _mouse_input(ax1, ay1, _MOUSEEVENTF_MOVE | _MOUSEEVENTF_ABSOLUTE | _MOUSEEVENTF_VIRTUALDESK),
        _mouse_input(0, 0, down_flag),
    ])
    n_steps = max(1, int(steps))
    for i in range(1, n_steps + 1):
        ix = int(round(x + (to_x - x) * (i / n_steps)))
        iy = int(round(y + (to_y - y) * (i / n_steps)))
        axi, ayi = screen_to_virtual_absolute(ix, iy)
        _dispatch_inputs([_mouse_input(axi, ayi, _MOUSEEVENTF_MOVE | _MOUSEEVENTF_ABSOLUTE | _MOUSEEVENTF_VIRTUALDESK)])
        time.sleep(0.004)
    _dispatch_inputs([_mouse_input(0, 0, up_flag)])


def _scan_event(encoded_scan: int, *, key_up: bool) -> Tuple[str, int, bool]:
    """Return ('scan', hw_scan, is_extended) tuple; also usable on non-Windows for unit testing."""
    return ("scan", encoded_scan & 0x7F, bool(encoded_scan & 0x80))


KeyStep = Tuple[str, int, bool, bool]  # (kind: 'scan'|'unicode', code, extended, key_up)


def _append_chord(steps: List[KeyStep], mods: List[int], key_scan: int) -> None:
    for m in mods:
        steps.append(("scan", m & 0x7F, bool(m & 0x80), False))
    steps.append(("scan", key_scan & 0x7F, bool(key_scan & 0x80), False))
    steps.append(("scan", key_scan & 0x7F, bool(key_scan & 0x80), True))
    for m in reversed(mods):
        steps.append(("scan", m & 0x7F, bool(m & 0x80), True))


def _append_unicode_text(steps: List[KeyStep], text: str) -> None:
    utf16 = text.encode("utf-16-le")
    for i in range(0, len(utf16), 2):
        unit = int.from_bytes(utf16[i : i + 2], "little")
        steps.append(("unicode", unit, False, False))
        steps.append(("unicode", unit, False, True))


def parse_key_sequence(keys: str, *, is_shortcut: bool = True) -> List[KeyStep]:
    """Parse human chords ('Ctrl+Shift+P'), pywinauto strings ('^s', '%{F4}', '{ENTER}'), or literal text."""
    if not keys:
        return []

    steps: List[KeyStep] = []
    if not is_shortcut:
        for ch in keys:
            if ch == "\n":
                _append_chord(steps, [], SCAN_CODES["enter"])
            elif ch == "\t":
                _append_chord(steps, [], SCAN_CODES["tab"])
            elif "a" <= ch <= "z":
                _append_chord(steps, [], SCAN_CODES[ch])
            elif "A" <= ch <= "Z":
                _append_chord(steps, [SCAN_CODES["shift"]], SCAN_CODES[ch.lower()])
            elif ch in SCAN_CODES:
                _append_chord(steps, [], SCAN_CODES[ch])
            elif ch in _SHIFTED_CHAR_MAP:
                _append_chord(steps, [SCAN_CODES["shift"]], SCAN_CODES[_SHIFTED_CHAR_MAP[ch]])
            else:
                _append_unicode_text(steps, ch)
        return steps

    # Human chord notation like "Ctrl+Shift+P" or "Alt+F4" (when '+' is separator, not pywinauto '+a')
    if "+" in keys and not any(ch in keys for ch in ("{", "}", "^", "%")):
        parts = [p.strip().lower() for p in keys.split("+") if p.strip()]
        if parts and all(p in SCAN_CODES for p in parts):
            mods = [SCAN_CODES[p] for p in parts[:-1]]
            target = SCAN_CODES[parts[-1]]
            _append_chord(steps, mods, target)
            return steps

    # Single named key like "Enter" or "Escape"
    low_whole = keys.strip().lower()
    if low_whole in SCAN_CODES and len(low_whole) > 1:
        _append_chord(steps, [], SCAN_CODES[low_whole])
        return steps

    # pywinauto-compatible sequence parser (^ = Ctrl, % = Alt, + = Shift, {KEY})
    i = 0
    n = len(keys)
    pending_mods: List[int] = []
    while i < n:
        ch = keys[i]
        if ch == "^":
            pending_mods.append(SCAN_CODES["ctrl"])
            i += 1
            continue
        if ch == "%":
            pending_mods.append(SCAN_CODES["alt"])
            i += 1
            continue
        if ch == "+":
            pending_mods.append(SCAN_CODES["shift"])
            i += 1
            continue
        if ch == "{":
            end = keys.find("}", i + 1)
            if end != -1:
                inner = keys[i + 1 : end].strip()
                m_rep = re.match(r"^(.+?)\s+(\d+)$", inner)
                tok = m_rep.group(1).strip().lower() if m_rep else inner.lower()
                repeat = min(50, max(1, int(m_rep.group(2)))) if m_rep else 1
                if tok in SCAN_CODES:
                    for _ in range(repeat):
                        _append_chord(steps, pending_mods, SCAN_CODES[tok])
                    pending_mods.clear()
                    i = end + 1
                    continue
                if len(tok) == 1:
                    for _ in range(repeat):
                        _append_unicode_text(steps, tok)
                    pending_mods.clear()
                    i = end + 1
                    continue
        if "a" <= ch <= "z":
            _append_chord(steps, pending_mods, SCAN_CODES[ch])
        elif "A" <= ch <= "Z":
            mods = list(pending_mods)
            if SCAN_CODES["shift"] not in mods:
                mods.append(SCAN_CODES["shift"])
            _append_chord(steps, mods, SCAN_CODES[ch.lower()])
        elif ch in SCAN_CODES:
            _append_chord(steps, pending_mods, SCAN_CODES[ch])
        elif ch in _SHIFTED_CHAR_MAP and not pending_mods:
            _append_chord(steps, [SCAN_CODES["shift"]], SCAN_CODES[_SHIFTED_CHAR_MAP[ch]])
        else:
            _append_unicode_text(steps, ch)
        pending_mods.clear()
        i += 1

    return steps


def send_keys_native(keys: str, *, is_shortcut: bool = True) -> int:
    """Dispatch a key sequence or text string via Win32 SendInput (scan codes / Unicode)."""
    steps = parse_key_sequence(keys, is_shortcut=is_shortcut)
    if sys.platform != "win32":
        raise RuntimeError("SendInput requires Windows")
    events: List[INPUT] = []
    for kind, code, extended, key_up in steps:
        inp = INPUT()
        inp.type = _INPUT_KEYBOARD
        if kind == "scan":
            flags = _KEYEVENTF_SCANCODE
            if extended:
                flags |= _KEYEVENTF_EXTENDEDKEY
            if key_up:
                flags |= _KEYEVENTF_KEYUP
            inp.union.ki = KEYBDINPUT(wVk=0, wScan=code, dwFlags=flags, time=0, dwExtraInfo=0)
        else:
            flags = _KEYEVENTF_UNICODE | (_KEYEVENTF_KEYUP if key_up else 0)
            inp.union.ki = KEYBDINPUT(wVk=0, wScan=code, dwFlags=flags, time=0, dwExtraInfo=0)
        events.append(inp)
    _dispatch_inputs(events)
    return len(events)
