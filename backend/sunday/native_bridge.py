"""ctypes bridge to the optional Windows-native Rust library (`sunday_native.dll`).

Every entrypoint catches errors and returns `None` if the DLL is missing,
disabled via `SUNDAY_DISABLE_NATIVE=1`, or running on a non-Windows platform,
so callers seamlessly fall back to their pure-Python implementations.
"""
from __future__ import annotations

import ctypes
import json
import logging
import os
from pathlib import Path
import sys
import threading
from typing import Any, Dict, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

_LOAD_LOCK = threading.Lock()
_LIB: Any = None
_LOAD_ATTEMPTED = False


def _candidate_dll_paths() -> List[Path]:
    paths: List[Path] = []
    explicit = os.environ.get("SUNDAY_NATIVE_DLL", "").strip()
    if explicit:
        paths.append(Path(explicit))
    pkg_root = Path(__file__).resolve().parent
    repo_root = pkg_root.parents[1]
    paths.append(pkg_root / "_native" / "sunday_native.dll")
    paths.append(repo_root / "crates" / "sunday_native" / "target" / "release" / "sunday_native.dll")
    return paths


def _get_lib() -> Any:
    global _LIB, _LOAD_ATTEMPTED
    if sys.platform != "win32":
        return None
    if os.environ.get("SUNDAY_DISABLE_NATIVE", "").strip().lower() in {"1", "true", "yes"}:
        return None
    if _LOAD_ATTEMPTED:
        return _LIB
    with _LOAD_LOCK:
        if _LOAD_ATTEMPTED:
            return _LIB
        _LOAD_ATTEMPTED = True
        for dll_path in _candidate_dll_paths():
            if not dll_path.is_file():
                continue
            try:
                lib = ctypes.CDLL(str(dll_path))
                lib.sunday_free_str.argtypes = [ctypes.c_void_p]
                lib.sunday_free_str.restype = None

                lib.sunday_native_version.argtypes = []
                lib.sunday_native_version.restype = ctypes.c_void_p

                lib.sunday_capture_screen_json.argtypes = [
                    ctypes.c_int32,
                    ctypes.c_int32,
                    ctypes.c_int32,
                    ctypes.c_int32,
                    ctypes.c_int32,
                    ctypes.c_int32,
                    ctypes.c_int32,
                    ctypes.c_int32,
                    ctypes.c_int32,
                    ctypes.c_uint8,
                ]
                lib.sunday_capture_screen_json.restype = ctypes.c_void_p

                if hasattr(lib, "sunday_capture_delta_json"):
                    lib.sunday_capture_delta_json.argtypes = [
                        ctypes.c_int32,
                        ctypes.c_int32,
                        ctypes.c_int32,
                        ctypes.c_int32,
                        ctypes.c_int32,
                        ctypes.c_int32,
                        ctypes.c_int32,
                        ctypes.c_int32,
                        ctypes.c_int32,
                        ctypes.c_uint8,
                        ctypes.c_uint64,
                        ctypes.c_int32,
                        ctypes.c_uint32,
                        ctypes.c_int32,
                    ]
                    lib.sunday_capture_delta_json.restype = ctypes.c_void_p

                lib.sunday_winrt_ocr_json.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
                lib.sunday_winrt_ocr_json.restype = ctypes.c_void_p

                lib.sunday_uia_snapshot_json.argtypes = [
                    ctypes.c_ssize_t,
                    ctypes.c_uint32,
                    ctypes.c_uint32,
                    ctypes.c_int32,
                    ctypes.c_int32,
                    ctypes.c_int32,
                    ctypes.c_int32,
                    ctypes.c_int32,
                    ctypes.c_int32,
                ]
                lib.sunday_uia_snapshot_json.restype = ctypes.c_void_p

                lib.sunday_index_start_apps_json.argtypes = []
                lib.sunday_index_start_apps_json.restype = ctypes.c_void_p

                if hasattr(lib, "sunday_capture_dxgi_raw"):
                    lib.sunday_capture_dxgi_raw.argtypes = [
                        ctypes.c_int32,
                        ctypes.c_int32,
                        ctypes.c_int32,
                        ctypes.c_int32,
                        ctypes.c_uint32,
                        ctypes.c_void_p,
                        ctypes.c_size_t,
                        ctypes.c_void_p,
                        ctypes.c_size_t,
                    ]
                    lib.sunday_capture_dxgi_raw.restype = ctypes.c_int32

                if hasattr(lib, "sunday_probe_text_focus_json"):
                    lib.sunday_probe_text_focus_json.argtypes = [ctypes.c_uint32]
                    lib.sunday_probe_text_focus_json.restype = ctypes.c_void_p

                _LIB = lib
                return _LIB
            except Exception as exc:
                logger.debug("Failed loading sunday_native.dll from %s: %r", dll_path, exc)
        return None


def _take_json(lib: Any, ptr: Any) -> Optional[Dict[str, Any]]:
    if not ptr:
        return None
    try:
        raw = ctypes.cast(ptr, ctypes.c_char_p).value
        if not raw:
            return None
        parsed = json.loads(raw.decode("utf-8", errors="replace"))
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        return None
    finally:
        try:
            lib.sunday_free_str(ptr)
        except Exception as exc:
            logger.debug("Ignored error in _take_json: %s", exc)


def is_native_available() -> bool:
    return _get_lib() is not None


def get_native_version() -> Optional[str]:
    lib = _get_lib()
    if lib is None:
        return None
    ptr = lib.sunday_native_version()
    if not ptr:
        return None
    try:
        raw = ctypes.cast(ptr, ctypes.c_char_p).value
        return raw.decode("utf-8", errors="replace") if raw else None
    finally:
        lib.sunday_free_str(ptr)


def capture_screen_fast(
    left: int,
    top: int,
    width: int,
    height: int,
    *,
    max_width: int = 1920,
    orb_rect: Tuple[int, int, int, int] = (0, 0, 0, 0),
    quality: int = 85,
) -> Optional[Dict[str, Any]]:
    lib = _get_lib()
    if lib is None:
        return None
    try:
        ptr = lib.sunday_capture_screen_json(
            int(left),
            int(top),
            int(width),
            int(height),
            int(max_width),
            int(orb_rect[0]),
            int(orb_rect[1]),
            int(orb_rect[2]),
            int(orb_rect[3]),
            max(10, min(100, int(quality))),
        )
        data = _take_json(lib, ptr)
        if data and data.get("ok") is True and data.get("jpeg_b64"):
            return data
        return None
    except Exception:
        return None


def capture_frame_delta(
    left: int,
    top: int,
    width: int,
    height: int,
    *,
    max_width: int = 1920,
    orb_rect: Tuple[int, int, int, int] = (0, 0, 0, 0),
    quality: int = 85,
    prev_dhash: Optional[int] = None,
    timeout_ms: int = 0,
    force_encode: bool = False,
) -> Optional[Dict[str, Any]]:
    lib = _get_lib()
    if lib is None or not hasattr(lib, "sunday_capture_delta_json"):
        return None
    try:
        ptr = lib.sunday_capture_delta_json(
            int(left),
            int(top),
            int(width),
            int(height),
            int(max_width),
            int(orb_rect[0]),
            int(orb_rect[1]),
            int(orb_rect[2]),
            int(orb_rect[3]),
            max(10, min(100, int(quality))),
            int(prev_dhash) if prev_dhash is not None else 0,
            1 if prev_dhash is not None else 0,
            max(0, int(timeout_ms)),
            1 if force_encode else 0,
        )
        data = _take_json(lib, ptr)
        if data and data.get("ok") is True:
            return data
        return None
    except Exception:
        return None


def winrt_ocr_bytes(image_bytes: bytes) -> Optional[List[Dict[str, Any]]]:
    lib = _get_lib()
    if lib is None or not image_bytes:
        return None
    try:
        buf = (ctypes.c_uint8 * len(image_bytes)).from_buffer_copy(image_bytes)
        ptr = lib.sunday_winrt_ocr_json(ctypes.cast(buf, ctypes.c_void_p), len(image_bytes))
        data = _take_json(lib, ptr)
        if data and data.get("ok") is True:
            items = data.get("items")
            return items if isinstance(items, list) else []
        return None
    except Exception:
        return None


def collect_uia_snapshot(
    hwnd: int,
    *,
    max_controls: int = 250,
    max_tabs: int = 40,
    win_rect: Optional[Sequence[int]] = None,
    tabs_only: bool = False,
) -> Optional[Dict[str, List[Dict[str, Any]]]]:
    lib = _get_lib()
    if lib is None or not hwnd:
        return None
    try:
        has_rect = 0
        wl = wt = wr = wb = 0
        if isinstance(win_rect, (list, tuple)) and len(win_rect) == 4:
            has_rect = 1
            wl, wt, wr, wb = int(win_rect[0]), int(win_rect[1]), int(win_rect[2]), int(win_rect[3])
        ptr = lib.sunday_uia_snapshot_json(
            int(hwnd),
            max(0, int(max_controls)),
            max(0, int(max_tabs)),
            wl,
            wt,
            wr,
            wb,
            has_rect,
            1 if tabs_only else 0,
        )
        data = _take_json(lib, ptr)
        if data and data.get("ok") is True:
            return {
                "tabs": list(data.get("tabs") or []),
                "controls": list(data.get("controls") or []),
            }
        return None
    except Exception:
        return None


def index_windows_start_apps() -> Optional[List[Dict[str, str]]]:
    lib = _get_lib()
    if lib is None:
        return None
    try:
        ptr = lib.sunday_index_start_apps_json()
        data = _take_json(lib, ptr)
        if data and data.get("ok") is True:
            apps = data.get("apps")
            return apps if isinstance(apps, list) else None
        return None
    except Exception:
        return None


def capture_region_bgra(
    left: int,
    top: int,
    width: int,
    height: int,
    *,
    timeout_ms: int = 0,
) -> Optional[Tuple[bytes, str]]:
    """Capture raw top-down BGRA bytes via DXGI Desktop Duplication (or native GDI fallback)."""
    lib = _get_lib()
    if lib is None or not hasattr(lib, "sunday_capture_dxgi_raw"):
        return None
    if width <= 0 or height <= 0:
        return None
    needed = int(width) * int(height) * 4
    try:
        buf = ctypes.create_string_buffer(needed)
        backend_buf = ctypes.create_string_buffer(16)
        n = int(
            lib.sunday_capture_dxgi_raw(
                int(left),
                int(top),
                int(width),
                int(height),
                max(0, int(timeout_ms)),
                ctypes.cast(buf, ctypes.c_void_p),
                needed,
                ctypes.cast(backend_buf, ctypes.c_void_p),
                16,
            )
        )
        if n <= 0:
            return None
        backend_raw = backend_buf.value.decode("ascii", errors="ignore").strip()
        backend = "dxgi" if backend_raw == "dxgi" else "gdi_native"
        return buf.raw[:n], backend
    except Exception:
        return None


def probe_text_focus(*, timeout_ms: int = 80) -> Optional[Dict[str, Any]]:
    """Timeout-bounded CUIAutomation8 probe of the currently focused control."""
    lib = _get_lib()
    if lib is None or not hasattr(lib, "sunday_probe_text_focus_json"):
        return None
    try:
        ptr = lib.sunday_probe_text_focus_json(max(20, min(500, int(timeout_ms))))
        data = _take_json(lib, ptr)
        if data and data.get("ok") is True:
            return data
        return None
    except Exception:
        return None
