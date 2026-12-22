"""Hyperaware desktop context harvesting: UIA highlight capture, multi-monitor focus, luminance & calm-space sampling."""

from __future__ import annotations

import base64
import ctypes
import io
import os
import sys
import time
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple
import logging
logger = logging.getLogger(__name__)


def _try_uia_selection() -> str:
    """Attempt to read selected text from the currently focused Windows UIA element via TextPattern."""
    if sys.platform != "win32" or os.environ.get("PYTEST_CURRENT_TEST"):
        return ""
    try:
        import comtypes.client  # type: ignore

        uia = comtypes.client.CreateObject(
            "{ff48dba4-60ef-4201-aa87-54103eef594e}",
            interface=None,
        )
        # Try pywinauto's already-initialized UIA wrapper first for reliability
    except Exception as exc:
        logger.debug("Ignored error in _try_uia_selection: %s", exc)
    try:
        from pywinauto.uia_defines import IUIA  # type: ignore

        iuia = IUIA()
        elem = iuia.iuia.GetFocusedElement()
        if not elem:
            return ""
        # UIA_TextPatternId = 10014
        pattern_unk = elem.GetCurrentPattern(10014)
        if not pattern_unk:
            return ""
        import comtypes.gen.UIAutomationClient as uia_gen  # type: ignore

        text_pattern = pattern_unk.QueryInterface(uia_gen.IUIAutomationTextPattern)
        sel_arr = text_pattern.GetSelection()
        if not sel_arr or sel_arr.Length == 0:
            return ""
        parts: List[str] = []
        for idx in range(min(sel_arr.Length, 8)):
            rng = sel_arr.GetElement(idx)
            chunk = str(rng.GetText(4000) or "")
            if chunk:
                parts.append(chunk)
        return "\n".join(parts).strip()
    except Exception:
        return ""


def harvest_highlighted_text(
    *,
    allow_clipboard_fallback: bool = True,
    uia_reader: Optional[Callable[[], str]] = None,
    clipboard_getter: Optional[Callable[[], str]] = None,
    clipboard_setter: Optional[Callable[[str], bool]] = None,
    send_copy_hotkey: Optional[Callable[[], None]] = None,
    max_chars: int = 4000,
) -> Dict[str, Any]:
    """Harvest currently highlighted text using UIA TextPattern first, then optional clipboard-safe Ctrl+C fallback."""
    t0 = time.perf_counter()
    reader = uia_reader or _try_uia_selection
    try:
        uia_text = (reader() or "").strip()
    except Exception:
        uia_text = ""

    if uia_text:
        return {
            "text": uia_text[:max_chars],
            "source": "uia",
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    is_win_live = sys.platform == "win32" and not os.environ.get("PYTEST_CURRENT_TEST")
    can_fallback = allow_clipboard_fallback and (
        is_win_live or (clipboard_getter is not None and send_copy_hotkey is not None)
    )
    if not can_fallback:
        return {
            "text": "",
            "source": "none",
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    from sunday.desktop.fast_actor import _win32_hotkey, get_clipboard_text, set_clipboard_text

    getter = clipboard_getter or get_clipboard_text
    setter = clipboard_setter or set_clipboard_text
    copy_fn = send_copy_hotkey or (lambda: _win32_hotkey(0x11, 0x43))

    previous_clip = ""
    try:
        previous_clip = getter() or ""
    except Exception:
        previous_clip = ""

    # Use a sentinel when restoring/detecting unchanged clipboard vs genuinely copied text
    try:
        copy_fn()
        if is_win_live and send_copy_hotkey is None:
            time.sleep(0.035)
        new_clip = (getter() or "").strip()
    except Exception:
        new_clip = ""

    if new_clip and new_clip != previous_clip.strip():
        try:
            setter(previous_clip)
        except Exception as exc:
            logger.debug("Ignored error in harvest_highlighted_text: %s", exc)
        return {
            "text": new_clip[:max_chars],
            "source": "clipboard",
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    return {
        "text": "",
        "source": "none",
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }


_CACHED_HIGHLIGHT: Dict[str, Any] = {
    "text": "",
    "source": "none",
    "window_title": "",
    "ts": 0.0,
}


def snapshot_highlighted_selection(
    *,
    allow_clipboard_fallback: bool = False,
    window_title: str = "",
    uia_reader: Optional[Callable[[], str]] = None,
) -> Dict[str, Any]:
    """Capture any currently highlighted selection (before focus shifts) and cache it briefly."""
    hl = harvest_highlighted_text(
        allow_clipboard_fallback=allow_clipboard_fallback,
        uia_reader=uia_reader,
    )
    txt = str(hl.get("text") or "").strip()
    if txt:
        _CACHED_HIGHLIGHT["text"] = txt
        _CACHED_HIGHLIGHT["source"] = str(hl.get("source") or "uia")
        _CACHED_HIGHLIGHT["window_title"] = str(window_title or "")
        _CACHED_HIGHLIGHT["ts"] = time.monotonic()
    return hl


def get_recent_cached_highlight(max_age_s: float = 45.0) -> str:
    """Return cached highlighted text if captured within `max_age_s` seconds, else empty string."""
    txt = str(_CACHED_HIGHLIGHT.get("text") or "").strip()
    if not txt:
        return ""
    age = time.monotonic() - float(_CACHED_HIGHLIGHT.get("ts") or 0.0)
    if age > max(0.0, float(max_age_s)):
        return ""
    return txt


def clear_cached_highlight() -> None:
    """Reset the cached highlight buffer."""
    _CACHED_HIGHLIGHT["text"] = ""
    _CACHED_HIGHLIGHT["source"] = "none"
    _CACHED_HIGHLIGHT["window_title"] = ""
    _CACHED_HIGHLIGHT["ts"] = 0.0


def harvest_active_page_context(
    hwnd: int = 0,
    *,
    window_meta: Optional[Dict[str, Any]] = None,
    cdp_tabs_fn: Optional[Callable[[], List[Dict[str, Any]]]] = None,
    max_text_chars: int = 2000,
) -> Dict[str, Any]:
    """Collect active window metadata, focused browser URL/tab if present, and visible UIA text snippet."""
    from sunday.desktop.fast_actor import _cdp_list_tabs, _foreground_window_meta

    meta = window_meta if window_meta is not None else _foreground_window_meta(include_windows=False)
    active_hwnd = int(hwnd or meta.get("hwnd") or 0)
    title = str(meta.get("title") or "")
    process_name = str(meta.get("process_name") or "")
    app_name = str(meta.get("app_name") or "")
    url = ""
    page_text = ""

    browser_procs = {"chrome.exe", "msedge.exe", "brave.exe", "arc.exe", "firefox.exe"}
    if process_name.lower() in browser_procs:
        try:
            tabs = (cdp_tabs_fn or _cdp_list_tabs)()
            for tab in tabs:
                tab_title = str(tab.get("title") or "")
                if tab_title and (tab_title.lower() in title.lower() or title.lower() in tab_title.lower()):
                    url = str(tab.get("url") or "")
                    break
            if not url and tabs:
                url = str(tabs[0].get("url") or "")
        except Exception as exc:
            logger.debug("Ignored error in harvest_active_page_context: %s", exc)

    if window_meta is not None and isinstance(window_meta.get("controls"), list) and window_meta.get("controls"):
        ctrls = list(window_meta.get("controls") or [])[:60]
        snippets = [str(c.get("name") or "").strip() for c in ctrls if str(c.get("name") or "").strip()]
        page_text = " | ".join(snippets)[:max_text_chars]
    elif active_hwnd and sys.platform == "win32" and not os.environ.get("PYTEST_CURRENT_TEST"):
        try:
            from sunday.desktop.fast_actor import _collect_foreground_uia_controls

            ctrls = _collect_foreground_uia_controls(active_hwnd, limit=60)
            snippets = [str(c.get("name") or "").strip() for c in ctrls if str(c.get("name") or "").strip()]
            page_text = " | ".join(snippets)[:max_text_chars]
        except Exception:
            page_text = ""

    return {
        "hwnd": active_hwnd,
        "window_title": title,
        "process_name": process_name,
        "app_name": app_name,
        "url": url,
        "page_text": page_text[:max_text_chars],
    }


def select_primary_monitor(
    monitors: Sequence[Dict[str, int]],
    cursor: Tuple[int, int],
) -> int:
    """Return the 0-based index of the monitor containing cursor (x, y), defaulting to 0."""
    cx, cy = int(cursor[0]), int(cursor[1])
    for idx, mon in enumerate(monitors):
        left = int(mon.get("left", 0))
        top = int(mon.get("top", 0))
        width = int(mon.get("width", 0))
        height = int(mon.get("height", 0))
        if left <= cx < left + width and top <= cy < top + height:
            return idx
    return 0


def capture_multimonitor_primary_focus(
    *,
    max_width: int = 1280,
    include_all_monitors: bool = True,
    include_screenshot_b64: bool = True,
) -> Dict[str, Any]:
    """Capture connected displays and mark the monitor containing the cursor as primary focus."""
    from sunday.desktop.fast_actor import _foreground_window_meta

    meta = _foreground_window_meta(include_windows=True)
    cursor = meta.get("cursor") or [0, 0]
    captures: List[Dict[str, Any]] = []

    if include_screenshot_b64:
        try:
            import mss
            from PIL import Image

            sct_cls = getattr(mss, "MSS", mss.mss)
            with sct_cls() as sct:
                raw_mons = list(sct.monitors[1:]) if len(sct.monitors) > 1 else [sct.monitors[0]]
                primary_idx = select_primary_monitor(raw_mons, (int(cursor[0]), int(cursor[1])))
                indices = range(len(raw_mons)) if include_all_monitors else [primary_idx]
                for idx in indices:
                    mon = raw_mons[idx]
                    shot = sct.grab(mon)
                    img = Image.frombytes("RGB", shot.size, shot.rgb)
                    if img.width > max_width:
                        ratio = max_width / float(img.width)
                        img = img.resize((max_width, max(1, int(img.height * ratio))), Image.Resampling.BILINEAR)
                    buf = io.BytesIO()
                    img.save(buf, format="JPEG", quality=72, optimize=False)
                    captures.append(
                        {
                            "screen_number": idx + 1,
                            "is_primary_focus": idx == primary_idx,
                            "bounds": {
                                "left": int(mon.get("left", 0)),
                                "top": int(mon.get("top", 0)),
                                "width": int(mon.get("width", 0)),
                                "height": int(mon.get("height", 0)),
                            },
                            "image_width": int(img.width),
                            "image_height": int(img.height),
                            "screenshot_b64": base64.b64encode(buf.getvalue()).decode("ascii"),
                        }
                    )
        except Exception:
            captures = []

    return {
        "cursor": [int(cursor[0]), int(cursor[1])],
        "monitors": captures,
        "window_title": meta.get("title", ""),
        "process_name": meta.get("process_name", ""),
        "app_name": meta.get("app_name", ""),
        "hwnd": int(meta.get("hwnd") or 0),
    }


def sample_region_ink_and_busyness(
    image: Any,
    rect: Tuple[int, int, int, int],
) -> Dict[str, Any]:
    """Compute perceived luminance, contrasting ink color, and edge-density busyness (0..1) for a screen region."""
    from PIL import ImageStat

    img_w, img_h = image.size
    x, y, w, h = rect
    x0 = max(0, min(img_w - 1, int(x)))
    y0 = max(0, min(img_h - 1, int(y)))
    x1 = max(x0 + 1, min(img_w, int(x + w)))
    y1 = max(y0 + 1, min(img_h, int(y + h)))

    crop = image.crop((x0, y0, x1, y1)).convert("RGB")
    stat = ImageStat.Stat(crop)
    r, g, b = stat.mean[:3]
    luminance = (0.299 * r + 0.587 * g + 0.114 * b) / 255.0

    gray = crop.convert("L")
    gray_stat = ImageStat.Stat(gray)
    # Standard deviation normalized against max contrast (~80) provides fast busyness proxy
    stddev = float(gray_stat.stddev[0]) if gray_stat.stddev else 0.0
    busyness = round(min(1.0, max(0.0, stddev / 72.0)), 4)

    return {
        "luminance": round(luminance, 4),
        "ink": "#FFFFFF" if luminance < 0.55 else "#15171C",
        "busyness": busyness,
        "is_calm": busyness < 0.16,
    }


def find_calm_rect(
    image: Any,
    width: int,
    height: int,
    *,
    avoid_rects: Sequence[Tuple[int, int, int, int]] = (),
    margin: int = 24,
) -> Tuple[int, int, int, int]:
    """Pick the calmest non-overlapping screen rectangle for placing floating cards or 3D stages."""
    img_w, img_h = image.size
    box_w = max(40, min(int(width), max(40, img_w - 2 * margin)))
    box_h = max(40, min(int(height), max(40, img_h - 2 * margin)))

    candidates: List[Tuple[int, int]] = [
        (img_w - box_w - margin, margin + 48),  # top-right (below notch)
        (margin, margin + 48),                  # top-left
        (img_w - box_w - margin, img_h - box_h - margin - 40),  # bottom-right
        (margin, img_h - box_h - margin - 40),                  # bottom-left
        (max(margin, (img_w - box_w) // 2), max(margin, (img_h - box_h) // 2)),  # center
    ]

    def _overlaps(ax: int, ay: int, aw: int, ah: int) -> bool:
        for bx, by, bw, bh in avoid_rects:
            if ax < bx + bw + 8 and ax + aw + 8 > bx and ay < by + bh + 8 and ay + ah + 8 > by:
                return True
        return False

    best_score = float("inf")
    best_rect = (candidates[0][0], candidates[0][1], box_w, box_h)

    for idx, (cx, cy) in enumerate(candidates):
        cx_c = max(margin, min(img_w - box_w - margin, cx))
        cy_c = max(margin, min(img_h - box_h - margin, cy))
        metrics = sample_region_ink_and_busyness(image, (cx_c, cy_c, box_w, box_h))
        overlap_penalty = 10.0 if _overlaps(cx_c, cy_c, box_w, box_h) else 0.0
        score = float(metrics["busyness"]) + overlap_penalty + idx * 0.002
        if score < best_score:
            best_score = score
            best_rect = (cx_c, cy_c, box_w, box_h)

    return best_rect


def shrink_older_screenshots(
    history: Sequence[Dict[str, Any]],
    *,
    max_dim: int = 512,
    keep_latest_full: int = 1,
) -> List[Dict[str, Any]]:
    """Downscale base64 images in older conversation history entries to cut VLM prefill latency."""
    from PIL import Image

    items = [dict(entry) for entry in history]
    cutoff = max(0, len(items) - max(0, keep_latest_full))
    for idx in range(cutoff):
        entry = items[idx]
        raw_b64 = entry.get("screenshot_b64") or entry.get("data_base64")
        if not isinstance(raw_b64, str) or len(raw_b64) < 128:
            continue
        try:
            raw_bytes = base64.b64decode(raw_b64)
            with Image.open(io.BytesIO(raw_bytes)) as im:
                w, h = im.size
                if max(w, h) <= max_dim:
                    continue
                scale = max_dim / float(max(w, h))
                resized = im.convert("RGB").resize(
                    (max(1, int(w * scale)), max(1, int(h * scale))),
                    Image.Resampling.BILINEAR,
                )
                buf = io.BytesIO()
                resized.save(buf, format="JPEG", quality=62, optimize=False)
                new_b64 = base64.b64encode(buf.getvalue()).decode("ascii")
                if "screenshot_b64" in entry:
                    entry["screenshot_b64"] = new_b64
                if "data_base64" in entry:
                    entry["data_base64"] = new_b64
                entry["shrunk_max_dim"] = max_dim
        except Exception:
            continue
    return items


def detect_visual_highlights_and_zones(
    screen_ctx: Dict[str, Any],
    ocr_items: Optional[Sequence[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Theme- and color-agnostic detection of visual selections and main content vs peripheral UI chrome."""
    items = list(ocr_items if ocr_items is not None else (screen_ctx.get("ocr_items") or []))
    sw = max(1, int(screen_ctx.get("screen_width") or 1920))
    sh = max(1, int(screen_ctx.get("screen_height") or 1080))
    win_rect = screen_ctx.get("window_rect")
    if isinstance(win_rect, (list, tuple)) and len(win_rect) == 4 and int(win_rect[2]) > int(win_rect[0]) and int(win_rect[3]) > int(win_rect[1]):
        win_left, win_top, win_right, win_bottom = int(win_rect[0]), int(win_rect[1]), int(win_rect[2]), int(win_rect[3])
    else:
        win_left, win_top, win_right, win_bottom = 0, 0, sw, sh
    win_w = max(1, win_right - win_left)
    win_h = max(1, win_bottom - win_top)

    rgb_img = None
    img_w = max(1, int(screen_ctx.get("image_width") or 0))
    img_h = max(1, int(screen_ctx.get("image_height") or 0))
    b64 = str(screen_ctx.get("screenshot_b64") or "").strip()
    if len(b64) >= 128:
        try:
            from PIL import Image

            raw_b64 = b64.split(",", 1)[1] if b64.startswith("data:") and "," in b64 else b64
            with Image.open(io.BytesIO(base64.b64decode(raw_b64, validate=False))) as im:
                rgb_img = im.convert("RGB")
                img_w, img_h = rgb_img.size
        except Exception:
            rgb_img = None

    crop_origin = screen_ctx.get("crop_origin") or [0, 0]
    ox = int(crop_origin[0]) if len(crop_origin) >= 1 else 0
    oy = int(crop_origin[1]) if len(crop_origin) >= 2 else 0
    if not screen_ctx.get("captured_full_monitor") and isinstance(win_rect, (list, tuple)) and len(win_rect) == 4:
        orig_w = max(1, int(win_rect[2]) - int(win_rect[0]))
        orig_h = max(1, int(win_rect[3]) - int(win_rect[1]))
    else:
        orig_w = max(1, int(screen_ctx.get("screen_width") or img_w))
        orig_h = max(1, int(screen_ctx.get("screen_height") or img_h))
    scale_x = img_w / float(max(1, orig_w))
    scale_y = img_h / float(max(1, orig_h))

    bg_r, bg_g, bg_b = 24, 24, 28
    if rgb_img is not None:
        bx0 = max(0, min(img_w - 2, int(round((win_left + win_w * 0.2 - ox) * scale_x))))
        by0 = max(0, min(img_h - 2, int(round((win_top + win_h * 0.15 - oy) * scale_y))))
        bx1 = max(bx0 + 1, min(img_w, int(round((win_right - win_w * 0.2 - ox) * scale_x))))
        by1 = max(by0 + 1, min(img_h, int(round((win_bottom - win_h * 0.15 - oy) * scale_y))))
        bg_sample = rgb_img.crop((bx0, by0, bx1, by1)).resize((48, 28))
        bg_bytes = bg_sample.tobytes()
        if len(bg_bytes) >= 3:
            rs = sorted(bg_bytes[0::3])
            gs = sorted(bg_bytes[1::3])
            bs = sorted(bg_bytes[2::3])
            mid = len(rs) // 2
            bg_r, bg_g, bg_b = rs[mid], gs[mid], bs[mid]

    existing_hl_low = str(screen_ctx.get("highlighted_text") or "").strip().lower()
    top_cut = win_top + min(100, max(72, int(win_h * 0.095)))
    top_hl_cut = win_top + min(88, max(64, int(win_h * 0.08)))
    bottom_cut = min(win_bottom - min(88, max(56, int(win_h * 0.085))), sh - 54)
    bottom_hl_cut = min(win_bottom - min(52, max(40, int(win_h * 0.05))), sh - 44)
    left_rail_cut = win_left + min(340, int(win_w * 0.22))
    right_rail_cut = win_right - min(300, int(win_w * 0.16))

    def _highlight_pixel_ratio(rect: Sequence[int]) -> float:
        if rgb_img is None or len(rect) < 4:
            return 0.0
        rx, ry, rw, rh = int(rect[0]), int(rect[1]), int(rect[2]), int(rect[3])
        ix0 = max(0, min(img_w - 1, int(round((rx - ox) * scale_x))))
        iy0 = max(0, min(img_h - 1, int(round((ry - oy) * scale_y))))
        ix1 = max(ix0 + 1, min(img_w, int(round((rx + rw - ox) * scale_x))))
        iy1 = max(iy0 + 1, min(img_h, int(round((ry + rh - oy) * scale_y))))
        patch = rgb_img.crop((ix0, iy0, ix1, iy1))
        pw, ph = patch.size
        if pw > 48 or ph > 18:
            patch = patch.resize((min(48, pw), min(18, ph)))
        raw = patch.tobytes()
        n_pix = len(raw) // 3
        if n_pix <= 0:
            return 0.0
        hits = 0
        for i in range(0, n_pix * 3, 3):
            r = raw[i]
            g = raw[i + 1]
            b = raw[i + 2]
            cmax = r if r >= g and r >= b else (g if g >= b else b)
            cmin = r if r <= g and r <= b else (g if g <= b else b)
            if (cmax - cmin >= 30 and cmax >= 65) and (abs(r - bg_r) + abs(g - bg_g) + abs(b - bg_b) >= 45):
                hits += 1
        return hits / float(n_pix)

    highlighted_items: List[Dict[str, Any]] = []
    non_chrome_items: List[Dict[str, Any]] = []
    left_rail_items: List[Dict[str, Any]] = []
    right_rail_items: List[Dict[str, Any]] = []
    workspace_items: List[Dict[str, Any]] = []

    for item in items:
        rect = item.get("rect") or [0, 0, 0, 0]
        ctr = item.get("center") or [int(rect[0]) + int(rect[2]) // 2, int(rect[1]) + int(rect[3]) // 2]
        rx, ry, rw, rh = int(rect[0]), int(rect[1]), int(rect[2]), int(rect[3])
        cx, cy = int(ctr[0]), int(ctr[1])
        txt = str(item.get("text") or "").strip()
        txt_low = txt.lower()

        is_hl = False
        if len(txt_low) >= 4 and existing_hl_low and (txt_low in existing_hl_low or existing_hl_low in txt_low):
            is_hl = True
        elif top_hl_cut <= cy <= bottom_hl_cut and _highlight_pixel_ratio(rect) >= 0.18:
            is_hl = True

        if is_hl:
            marked = dict(item)
            marked["is_highlighted"] = True
            highlighted_items.append(marked)
            continue

        if cy < top_cut or cy > bottom_cut:
            continue
        non_chrome_items.append(item)
        if rx + rw <= left_rail_cut:
            left_rail_items.append(item)
        elif rx >= right_rail_cut and rw < 180:
            right_rail_items.append(item)
        else:
            workspace_items.append(item)

    cursor = screen_ctx.get("cursor") or [-1, -1]
    cur_x = int(cursor[0]) if len(cursor) >= 1 else -1
    cur_y = int(cursor[1]) if len(cursor) >= 2 else -1
    cursor_in_vertical_band = top_cut <= cur_y <= bottom_cut
    cursor_in_left_rail = cursor_in_vertical_band and (win_left - 12 <= cur_x <= left_rail_cut + 12)
    cursor_in_right_rail = cursor_in_vertical_band and (right_rail_cut - 12 <= cur_x <= win_right + 12)

    avg_ws_w = (
        sum(int((it.get("rect") or [0, 0, 0, 0])[2]) for it in workspace_items) / float(len(workspace_items))
        if workspace_items
        else 0.0
    )
    avg_left_w = (
        sum(int((it.get("rect") or [0, 0, 0, 0])[2]) for it in left_rail_items) / float(len(left_rail_items))
        if left_rail_items
        else 0.0
    )
    avg_right_w = (
        sum(int((it.get("rect") or [0, 0, 0, 0])[2]) for it in right_rail_items) / float(len(right_rail_items))
        if right_rail_items
        else 0.0
    )

    is_wide_window = win_w >= int(sw * 0.55)
    has_workspace = len(workspace_items) >= 2 or bool(highlighted_items)
    strip_left = bool(
        left_rail_items
        and is_wide_window
        and has_workspace
        and (highlighted_items or not cursor_in_left_rail)
        and (highlighted_items or avg_ws_w >= max(1.0, avg_left_w) * 1.2)
    )
    strip_right = bool(
        right_rail_items
        and is_wide_window
        and has_workspace
        and (highlighted_items or not cursor_in_right_rail)
        and (highlighted_items or avg_ws_w >= max(1.0, avg_right_w) * 1.2)
    )

    if strip_left or strip_right:
        excluded_ids = {id(it) for it in ((left_rail_items if strip_left else []) + (right_rail_items if strip_right else []))}
        main_content_items = [it for it in non_chrome_items if id(it) not in excluded_ids]
    else:
        main_content_items = list(non_chrome_items)

    # Adaptive theme/color-agnostic high-contrast re-OCR on highlighted pixels
    if highlighted_items:
        if not str(screen_ctx.get("highlighted_text") or "").strip():
            joined_hl = " ".join(str(it.get("text") or "").strip() for it in highlighted_items if it.get("text")).strip()
            best_hl = joined_hl
            if rgb_img is not None and not os.environ.get("PYTEST_CURRENT_TEST"):
                try:
                    from PIL import Image
                    from sunday.desktop.fast_actor import extract_screen_ocr_items

                    min_x = min(int(it["rect"][0]) for it in highlighted_items)
                    min_y = min(int(it["rect"][1]) for it in highlighted_items)
                    max_x = max(int(it["rect"][0]) + int(it["rect"][2]) for it in highlighted_items)
                    max_y = max(int(it["rect"][1]) + int(it["rect"][3]) for it in highlighted_items)
                    ix0 = max(0, int(round((min_x - ox) * scale_x)) - 6)
                    iy0 = max(0, int(round((min_y - oy) * scale_y)) - 6)
                    ix1 = min(img_w, int(round((max_x - ox) * scale_x)) + 6)
                    iy1 = min(img_h, int(round((max_y - oy) * scale_y)) + 6)
                    if ix1 > ix0 + 8 and iy1 > iy0 + 8:
                        crop_im = rgb_img.crop((ix0, iy0, ix1, iy1))
                        crop_im = crop_im.resize((crop_im.width * 2, crop_im.height * 2), Image.Resampling.BILINEAR)
                        crop_bytes = crop_im.tobytes()
                        sat_r = sat_g = sat_b = sat_cnt = 0
                        for i in range(0, len(crop_bytes) - 2, 3):
                            r, g, b = crop_bytes[i], crop_bytes[i + 1], crop_bytes[i + 2]
                            cmax = r if r >= g and r >= b else (g if g >= b else b)
                            cmin = r if r <= g and r <= b else (g if g <= b else b)
                            if (cmax - cmin >= 30 and cmax >= 65) and (abs(r - bg_r) + abs(g - bg_g) + abs(b - bg_b) >= 45):
                                sat_r += r
                                sat_g += g
                                sat_b += b
                                sat_cnt += 1
                        if sat_cnt > 0:
                            hl_r = sat_r // sat_cnt
                            hl_g = sat_g // sat_cnt
                            hl_b = sat_b // sat_cnt
                            out_buf = bytearray(len(crop_bytes))
                            for i in range(0, len(crop_bytes) - 2, 3):
                                dist = abs(crop_bytes[i] - hl_r) + abs(crop_bytes[i + 1] - hl_g) + abs(crop_bytes[i + 2] - hl_b)
                                v = 16 if dist >= 85 else 255
                                out_buf[i] = v
                                out_buf[i + 1] = v
                                out_buf[i + 2] = v
                            clean_im = Image.frombytes("RGB", crop_im.size, bytes(out_buf))
                            buf = io.BytesIO()
                            clean_im.save(buf, format="PNG")
                            clean_b64 = base64.b64encode(buf.getvalue()).decode("ascii")
                            re_items = extract_screen_ocr_items(clean_b64, clean_im.width, clean_im.height)
                            re_text = " ".join(str(getattr(ri, "text", "") or "").strip() for ri in (re_items or [])).strip()
                            if len(re_text) > len(best_hl):
                                best_hl = re_text
                except Exception as exc:
                    logger.debug("Ignored error in detect_visual_highlights_and_zones: %s", exc)
            if best_hl:
                screen_ctx["highlighted_text"] = best_hl[:4000]
                screen_ctx["highlight_source"] = "visual_selection"
        screen_ctx["highlighted_rects"] = [list(it["rect"]) for it in highlighted_items if it.get("rect")]

    avoid_rects: List[Tuple[int, int, int, int]] = []
    for it in highlighted_items:
        r = it.get("rect") or [0, 0, 0, 0]
        avoid_rects.append((int(r[0]) - 24, int(r[1]) - 24, int(r[2]) + 48, int(r[3]) + 48))

    def _rect_overlaps(a: Sequence[int], b: Sequence[int]) -> bool:
        return a[0] < b[0] + b[2] + 16 and a[0] + a[2] + 16 > b[0] and a[1] < b[1] + b[3] + 16 and a[1] + a[3] + 16 > b[1]

    content_col_x: Optional[List[int]] = None
    content_rects = [
        it["rect"]
        for it in main_content_items
        if isinstance(it.get("rect"), (list, tuple)) and len(it["rect"]) >= 4 and int(it["rect"][2]) >= 16
    ]
    if len(content_rects) >= 2:
        xs_left = sorted(int(r[0]) for r in content_rects)
        xs_right = sorted(int(r[0]) + int(r[2]) for r in content_rects)
        c_left = xs_left[max(0, int(len(xs_left) * 0.1))]
        c_right = xs_right[min(len(xs_right) - 1, int(len(xs_right) * 0.9))]
        if c_right > c_left:
            content_col_x = [c_left, c_right]

    sidebar_right = win_left + 16
    if strip_left and left_rail_items:
        rail_right = max(
            int((it.get("rect") or [0, 0, 0, 0])[0]) + int((it.get("rect") or [0, 0, 0, 0])[2])
            for it in left_rail_items
        )
        if content_col_x:
            sidebar_right = min(max(win_left + 16, content_col_x[0] - 260), max(win_left + 16, rail_right + 16))
        else:
            sidebar_right = max(win_left + 16, rail_right + 16)

    left_margin_w = (content_col_x[0] - sidebar_right) if content_col_x else 0
    right_margin_w = (win_right - content_col_x[1]) if content_col_x else 0

    margin_candidates: List[List[int]] = []
    if content_col_x and (left_margin_w >= 250 or right_margin_w >= 250):
        m_slot_h = 435
        if left_margin_w >= 250:
            lw = min(410, max(260, left_margin_w - 22))
            lx = max(sidebar_right, content_col_x[0] - lw - 16)
            margin_candidates.extend([
                [lx, 96, lw, m_slot_h],
                [lx, max(548, sh - m_slot_h - 84), lw, m_slot_h],
            ])
        if right_margin_w >= 250:
            rw = min(410, max(260, right_margin_w - 22))
            rx = min(win_right - rw - 12, content_col_x[1] + 16)
            margin_candidates.extend([
                [rx, 96, rw, m_slot_h],
                [rx, max(548, sh - m_slot_h - 84), rw, m_slot_h],
            ])

    slot_w = min(440, max(280, sw // 4))
    slot_h = min(340, max(240, sh // 3))
    mid_x = max(32, min(sw - slot_w - 32, (sw - slot_w) // 2))
    fallback_candidates: List[List[int]] = [
        [32, 118, slot_w, slot_h],
        [max(32, sw - slot_w - 32), 118, slot_w, slot_h],
        [32, max(118, sh - slot_h - 84), slot_w, slot_h],
        [max(32, sw - slot_w - 32), max(118, sh - slot_h - 84), slot_w, slot_h],
        [max(32, min(sw - slot_w - 32, 280)), 130, slot_w, slot_h],
        [max(32, min(sw - slot_w - 32, sw - slot_w - 280)), 130, slot_w, slot_h],
        [max(32, min(sw - slot_w - 32, 280)), max(118, sh - slot_h - 84), slot_w, slot_h],
        [mid_x, max(118, sh - slot_h - 84), slot_w, slot_h],
    ]
    candidate_slots = margin_candidates if margin_candidates else fallback_candidates
    non_hl_candidates = [c for c in candidate_slots if not any(_rect_overlaps(c, av) for av in avoid_rects)]
    if not non_hl_candidates:
        non_hl_candidates = [candidate_slots[0]]

    def _slot_score(idx: int, cand: Sequence[int]) -> float:
        score = idx * 0.002
        if rgb_img is not None:
            ix = max(0, min(img_w - 8, int(round((cand[0] - ox) * scale_x))))
            iy = max(0, min(img_h - 8, int(round((cand[1] - oy) * scale_y))))
            iw = max(8, min(img_w - ix, int(round(cand[2] * scale_x))))
            ih = max(8, min(img_h - iy, int(round(cand[3] * scale_y))))
            score += float(sample_region_ink_and_busyness(rgb_img, (ix, iy, iw, ih)).get("busyness", 0.0))
        content_hits = sum(
            1
            for mc in main_content_items
            if mc.get("rect") and _rect_overlaps(cand, mc["rect"])
        )
        return score + content_hits * 0.18

    ranked_candidates = (
        list(enumerate(non_hl_candidates))
        if margin_candidates
        else sorted(enumerate(non_hl_candidates), key=lambda pair: _slot_score(pair[0], pair[1]))
    )
    calm_slots: List[List[int]] = []
    for _, cand in ranked_candidates:
        if any(_rect_overlaps(cand, chosen) for chosen in calm_slots):
            continue
        calm_slots.append(cand)
        if len(calm_slots) >= 6:
            break
    if not calm_slots:
        calm_slots.append(non_hl_candidates[0])

    embedded_diagrams: List[List[int]] = []
    if rgb_img is not None and content_col_x and (content_col_x[1] - content_col_x[0]) >= 300:
        try:
            col_l, col_r = int(content_col_x[0]), int(content_col_x[1])
            probe_l = max(win_left + 16, col_l - 80)
            probe_r = min(win_right - 16, col_r + 120)
            scan_x0 = max(0, min(img_w - 4, int(round((probe_l - ox) * scale_x))))
            scan_x1 = max(scan_x0 + 4, min(img_w, int(round((probe_r - ox) * scale_x))))
            scan_y0 = max(0, min(img_h - 4, int(round((top_cut - oy) * scale_y))))
            scan_y1 = max(scan_y0 + 4, min(img_h, int(round((bottom_cut - oy) * scale_y))))
            strip_im = rgb_img.crop((scan_x0, scan_y0, scan_x1, scan_y1))
            sw_p, sh_p = strip_im.size
            if sw_p >= 60 and sh_p >= 40:
                px_bytes = strip_im.tobytes()
                step_x = max(1, sw_p // 64)
                step_y = max(1, int(round(4 * scale_y)))
                active_rows: List[Tuple[int, int, int]] = []
                for py in range(0, sh_p, step_y):
                    row_off = py * sw_p * 3
                    dev = 0
                    tot = 0
                    min_dx = sw_p
                    max_dx = 0
                    for px_i in range(0, sw_p, step_x):
                        idx_b = row_off + px_i * 3
                        diff = abs(px_bytes[idx_b] - bg_r) + abs(px_bytes[idx_b + 1] - bg_g) + abs(px_bytes[idx_b + 2] - bg_b)
                        if diff >= 65:
                            dev += 1
                            if px_i < min_dx:
                                min_dx = px_i
                            if px_i > max_dx:
                                max_dx = px_i
                        tot += 1
                    if tot > 0 and (dev / float(tot)) >= 0.24 and (max_dx - min_dx) >= int(sw_p * 0.35):
                        active_rows.append((py, min_dx, max_dx))
                if active_rows:
                    bands: List[Tuple[int, int, int, int]] = []
                    b_start, b_minx, b_maxx = active_rows[0]
                    b_prev = b_start
                    max_gap = max(step_y * 2, int(round(20 * scale_y)))
                    for ry, rminx, rmaxx in active_rows[1:]:
                        if ry - b_prev <= max_gap:
                            b_prev = ry
                            b_minx = min(b_minx, rminx)
                            b_maxx = max(b_maxx, rmaxx)
                        else:
                            bands.append((b_start, b_prev, b_minx, b_maxx))
                            b_start, b_prev, b_minx, b_maxx = ry, ry, rminx, rmaxx
                    bands.append((b_start, b_prev, b_minx, b_maxx))
                    min_band_h = int(round(160 * scale_y))
                    for bs, be, bx0, bx1 in bands:
                        if (be - bs) >= min_band_h:
                            dx0 = int(round(ox + (scan_x0 + bx0) / max(0.01, scale_x)))
                            dx1 = int(round(ox + (scan_x0 + bx1 + step_x) / max(0.01, scale_x)))
                            dy = int(round(oy + (scan_y0 + bs) / max(0.01, scale_y)))
                            dh = int(round((be - bs + step_y) / max(0.01, scale_y)))
                            embedded_diagrams.append([dx0, dy, max(300, dx1 - dx0), dh])
                            if len(embedded_diagrams) >= 2:
                                break
        except Exception:
            embedded_diagrams = []

    if content_col_x and embedded_diagrams:
        content_col_x[0] = min(content_col_x[0], min(d[0] for d in embedded_diagrams))
        content_col_x[1] = max(content_col_x[1], max(d[0] + d[2] for d in embedded_diagrams))
        right_margin_w = win_right - content_col_x[1]
        if right_margin_w >= 250:
            rw = min(410, max(260, right_margin_w - 22))
            rx = min(win_right - rw - 12, content_col_x[1] + 16)
            calm_slots = [
                [rx, s[1], rw, s[3]] if s[0] > content_col_x[0] else s
                for s in calm_slots
            ]

    screen_ctx["highlighted_items"] = highlighted_items
    screen_ctx["main_content_items"] = main_content_items
    screen_ctx["calm_board_slots"] = calm_slots
    if content_col_x:
        screen_ctx["content_column_x"] = content_col_x
    if embedded_diagrams:
        screen_ctx["embedded_diagram_rects"] = embedded_diagrams
    return {
        "highlighted_items": highlighted_items,
        "main_content_items": main_content_items,
        "calm_board_slots": calm_slots,
        **({"content_column_x": content_col_x} if content_col_x else {}),
        **({"embedded_diagram_rects": embedded_diagrams} if embedded_diagrams else {}),
    }


def normalize_screen_ctx_to_canvas_space(
    screen_ctx: Dict[str, Any],
    target_w: int = 1920,
    target_h: int = 1080,
) -> Dict[str, Any]:
    """Normalize screen_ctx coordinates from active monitor pixel space into 1920x1080 canvas space."""
    if not isinstance(screen_ctx, dict) or screen_ctx.get("_canvas_normalized") is True:
        return screen_ctx

    mon_origin = screen_ctx.get("monitor_origin") or [0, 0]
    ox = int(mon_origin[0]) if isinstance(mon_origin, (list, tuple)) and len(mon_origin) >= 1 else 0
    oy = int(mon_origin[1]) if isinstance(mon_origin, (list, tuple)) and len(mon_origin) >= 2 else 0
    sw = max(1, int(screen_ctx.get("screen_width") or 1920))
    sh = max(1, int(screen_ctx.get("screen_height") or 1080))

    if ox == 0 and oy == 0 and sw == target_w and sh == target_h:
        screen_ctx["_canvas_normalized"] = True
        return screen_ctx

    sx = target_w / float(sw)
    sy = target_h / float(sh)

    def _scale_rect(rect: Sequence[Any]) -> List[int]:
        x = float(rect[0])
        y = float(rect[1])
        w = float(rect[2])
        h = float(rect[3])
        return [
            round((x - ox) * sx),
            round((y - oy) * sy),
            max(8, round(w * sx)),
            max(6, round(h * sy)),
        ]

    def _scale_pt(pt: Sequence[Any]) -> List[int]:
        cx = float(pt[0])
        cy = float(pt[1])
        return [round((cx - ox) * sx), round((cy - oy) * sy)]

    seen_item_ids: set[int] = set()
    scaled_items_by_id: Dict[int, Dict[str, Any]] = {}
    for key in ("ocr_items", "highlighted_items", "main_content_items", "controls", "tabs"):
        raw_list = screen_ctx.get(key)
        if not isinstance(raw_list, list):
            continue
        new_list: List[Any] = []
        for item in raw_list:
            if not isinstance(item, dict):
                new_list.append(item)
                continue
            item_id = id(item)
            if item_id in seen_item_ids:
                new_list.append(scaled_items_by_id[item_id])
                continue
            item_copy = dict(item)
            rect = item_copy.get("rect")
            if isinstance(rect, (list, tuple)) and len(rect) >= 4:
                item_copy["rect"] = _scale_rect(rect)
            center = item_copy.get("center")
            if isinstance(center, (list, tuple)) and len(center) >= 2:
                item_copy["center"] = _scale_pt(center)
            seen_item_ids.add(item_id)
            scaled_items_by_id[item_id] = item_copy
            new_list.append(item_copy)
        screen_ctx[key] = new_list

    raw_slots = screen_ctx.get("calm_board_slots")
    if isinstance(raw_slots, list):
        screen_ctx["calm_board_slots"] = [
            _scale_rect(slot) if isinstance(slot, (list, tuple)) and len(slot) >= 4 else slot
            for slot in raw_slots
        ]

    raw_hl_rects = screen_ctx.get("highlighted_rects")
    if isinstance(raw_hl_rects, list):
        screen_ctx["highlighted_rects"] = [
            _scale_rect(r) if isinstance(r, (list, tuple)) and len(r) >= 4 else r
            for r in raw_hl_rects
        ]

    raw_calm = screen_ctx.get("calm_rect")
    if isinstance(raw_calm, (list, tuple)) and len(raw_calm) >= 4:
        screen_ctx["calm_rect"] = _scale_rect(raw_calm)

    raw_col_x = screen_ctx.get("content_column_x")
    if isinstance(raw_col_x, (list, tuple)) and len(raw_col_x) >= 2:
        screen_ctx["content_column_x"] = [
            round((float(raw_col_x[0]) - ox) * sx),
            round((float(raw_col_x[1]) - ox) * sx),
        ]

    raw_diag = screen_ctx.get("embedded_diagram_rects")
    if isinstance(raw_diag, list):
        screen_ctx["embedded_diagram_rects"] = [
            _scale_rect(r) if isinstance(r, (list, tuple)) and len(r) >= 4 else r
            for r in raw_diag
        ]

    raw_cursor = screen_ctx.get("cursor")
    if isinstance(raw_cursor, (list, tuple)) and len(raw_cursor) >= 2:
        screen_ctx["cursor"] = _scale_pt(raw_cursor)

    screen_ctx["screen_width"] = target_w
    screen_ctx["screen_height"] = target_h
    screen_ctx["monitor_origin"] = [0, 0]
    screen_ctx["_canvas_normalized"] = True
    return screen_ctx


def build_structured_screen_map(
    screen_ctx: Dict[str, Any],
    *,
    max_controls: int = 10,
    max_ocr: int = 60,
) -> str:
    """Format a coordinate-grounded screen map prioritizing visual selections and main viewport content over UI chrome."""
    raw_ocr_items = list(screen_ctx.get("ocr_items") or [])
    if raw_ocr_items and "main_content_items" not in screen_ctx:
        detect_visual_highlights_and_zones(screen_ctx, raw_ocr_items)
    normalize_screen_ctx_to_canvas_space(screen_ctx)
    raw_ocr_items = list(screen_ctx.get("ocr_items") or [])

    lines: List[str] = ["[ACTIVE SCREEN MAP]"]
    win_title = str(screen_ctx.get("window_title") or "").strip()
    app_name = str(screen_ctx.get("app_name") or screen_ctx.get("process_name") or "").strip()
    url = str(screen_ctx.get("url") or "").strip()
    sw = int(screen_ctx.get("screen_width") or 1920)
    sh = int(screen_ctx.get("screen_height") or 1080)
    cursor = screen_ctx.get("cursor") or [0, 0]

    lines.append(f"display: {sw}x{sh}px | cursor: ({cursor[0]}, {cursor[1]})")
    if app_name or win_title:
        lines.append(f"active_window: {app_name} — {win_title[:140]}")
    if url:
        lines.append(f"active_url: {url[:200]}")

    hl = str(screen_ctx.get("highlighted_text") or "").strip()
    hl_items = list(screen_ctx.get("highlighted_items") or [])
    if hl or hl_items:
        lines.append("[USER'S SELECTED / HIGHLIGHTED SCREEN FOCUS — EXPLAIN THIS IMMEDIATELY]")
        if hl:
            lines.append(f"highlighted_text: {hl[:1800]}")
        if hl_items:
            lines.append("selected_line_rects:")
            for it in hl_items[:16]:
                txt = str(it.get("text") or "").strip()[:120]
                rect = it.get("rect")
                if txt and rect:
                    lines.append(f'  - "{txt}" rect={rect}')

    calm_slots = list(screen_ctx.get("calm_board_slots") or [])
    if calm_slots:
        lines.append("calm_board_slots: " + ", ".join(f"[x={s[0]}, y={s[1]}, w={s[2]}, h={s[3]}]" for s in calm_slots[:6]))
    col_x = screen_ctx.get("content_column_x")
    if isinstance(col_x, (list, tuple)) and len(col_x) >= 2:
        lines.append(f"content_column_x: [{col_x[0]}, {col_x[1]}] (KEEP BOARDS & 3D MODELS OUTSIDE THIS READING COLUMN)")
    diag_rects = list(screen_ctx.get("embedded_diagram_rects") or [])
    if diag_rects:
        lines.append(
            "embedded_diagram_rects: "
            + ", ".join(f"[x={d[0]}, y={d[1]}, w={d[2]}, h={d[3]}]" for d in diag_rects[:2])
            + " (place diagram rings/layer-boxes inside these exact pixel bounds)"
        )
    calm = screen_ctx.get("calm_rect")
    if isinstance(calm, (list, tuple)) and len(calm) == 4:
        lines.append(f"calm_card_rect: [x={calm[0]}, y={calm[1]}, w={calm[2]}, h={calm[3]}]")

    main_items = list(screen_ctx.get("main_content_items") or [])
    ocr_items = (main_items if main_items else raw_ocr_items)[:max_ocr]
    ocr_text_block = " ".join(str(item.get("text") or "").strip() for item in ocr_items if item.get("text"))
    if not ocr_text_block:
        ocr_text_block = str(screen_ctx.get("ocr_text") or "").strip()
    if ocr_text_block or ocr_items:
        lines.append("[MAIN VIEWPORT CONTENT (Focus here when nothing is highlighted — sidebars/tabs/taskbar excluded)]")
    if ocr_text_block:
        lines.append(f"visible_screen_text: {ocr_text_block[:4500]}")

    if ocr_items:
        lines.append("ocr_text:")
        for item in ocr_items:
            txt = str(item.get("text") or "").strip()[:100]
            center = item.get("center") or [0, 0]
            rect = item.get("rect")
            if rect:
                lines.append(f'  - "{txt}" rect={rect} @{center}')
            else:
                lines.append(f'  - "{txt}" @{center}')

    tabs = list(screen_ctx.get("tabs") or [])[:8]
    controls = list(screen_ctx.get("controls") or [])[:max_controls]
    if tabs or controls:
        lines.append("peripheral_ui_chrome (ignore unless user explicitly asks about tabs/buttons):")
    if tabs:
        tab_strs = [f'"{str(t.get("name", ""))[:40]}"@{t.get("center")}' for t in tabs]
        lines.append("tabs: " + "; ".join(tab_strs))

    if controls:
        lines.append("ui_controls:")
        for c in controls:
            name = str(c.get("name") or "").strip()[:50]
            ctype = str(c.get("control_type") or "ctrl")
            center = c.get("center") or [0, 0]
            rect = c.get("rect")
            if rect:
                lines.append(f'  - {ctype} "{name}" center={center} rect={rect}')
            else:
                lines.append(f'  - {ctype} "{name}" center={center}')

    return "\n".join(lines)


def extract_positioned_ocr_screen_items(
    screen_ctx: Dict[str, Any],
    *,
    max_items: int = 65,
    force: bool = False,
) -> List[Dict[str, Any]]:
    """Extract positioned desktop-pixel OCR rects (`rect=[x,y,w,h]`, `center=[cx,cy]`) sorted in reading order."""
    b64 = str(screen_ctx.get("screenshot_b64") or "").strip()
    if len(b64) < 128:
        return []
    if not force and os.environ.get("PYTEST_CURRENT_TEST"):
        return []

    img_w = max(1, int(screen_ctx.get("image_width") or 0))
    img_h = max(1, int(screen_ctx.get("image_height") or 0))
    if img_w <= 1 or img_h <= 1:
        try:
            from PIL import Image

            raw_b64 = b64.split(",", 1)[1] if b64.startswith("data:") and "," in b64 else b64
            with Image.open(io.BytesIO(base64.b64decode(raw_b64, validate=False))) as im:
                img_w, img_h = im.size
        except Exception:
            return []

    try:
        from sunday.desktop.fast_actor import extract_screen_ocr_items

        raw_items = extract_screen_ocr_items(b64, img_w, img_h)
    except Exception:
        return []
    if not raw_items:
        return []

    crop_origin = screen_ctx.get("crop_origin") or [0, 0]
    ox = int(crop_origin[0]) if len(crop_origin) >= 1 else 0
    oy = int(crop_origin[1]) if len(crop_origin) >= 2 else 0

    win_rect = screen_ctx.get("window_rect")
    if not screen_ctx.get("captured_full_monitor") and isinstance(win_rect, (list, tuple)) and len(win_rect) == 4:
        orig_w = max(1, int(win_rect[2]) - int(win_rect[0]))
        orig_h = max(1, int(win_rect[3]) - int(win_rect[1]))
    else:
        orig_w = max(1, int(screen_ctx.get("screen_width") or img_w))
        orig_h = max(1, int(screen_ctx.get("screen_height") or img_h))

    sx = orig_w / float(max(1, img_w))
    sy = orig_h / float(max(1, img_h))

    out: List[Dict[str, Any]] = []
    for item in raw_items:
        text = str(getattr(item, "text", "") or "").strip()
        bbox = getattr(item, "bbox", None)
        if not text or bbox is None:
            continue
        x1 = int(round(ox + float(bbox.x1) * sx))
        y1 = int(round(oy + float(bbox.y1) * sy))
        x2 = int(round(ox + float(bbox.x2) * sx))
        y2 = int(round(oy + float(bbox.y2) * sy))
        w = max(8, x2 - x1)
        h = max(6, y2 - y1)
        cx = int(round(x1 + w / 2.0))
        cy = int(round(y1 + h / 2.0))
        out.append({"text": text[:120], "rect": [x1, y1, w, h], "center": [cx, cy]})
    out.sort(key=lambda it: (it["rect"][1] // 18, it["rect"][0]))
    return out[:max_items]


def compute_calm_rect_from_b64(
    image_b64: str,
    *,
    width: int = 480,
    height: int = 400,
    crop_origin: Sequence[int] = (0, 0),
    window_rect: Optional[Sequence[int]] = None,
    screen_size: Tuple[int, int] = (1920, 1080),
) -> Optional[List[int]]:
    """Find a calm non-busy screen rectangle in desktop pixels from a base64 JPEG/PNG screenshot."""
    b64 = (image_b64 or "").strip()
    if len(b64) < 128:
        return None
    try:
        from PIL import Image

        raw_b64 = b64.split(",", 1)[1] if b64.startswith("data:") and "," in b64 else b64
        with Image.open(io.BytesIO(base64.b64decode(raw_b64, validate=False))) as im:
            rgb = im.convert("RGB")
            img_w, img_h = rgb.size
            if window_rect and len(window_rect) == 4:
                orig_w = max(1, int(window_rect[2]) - int(window_rect[0]))
                orig_h = max(1, int(window_rect[3]) - int(window_rect[1]))
            else:
                orig_w = max(1, int(screen_size[0] or img_w))
                orig_h = max(1, int(screen_size[1] or img_h))
            sx = orig_w / float(max(1, img_w))
            sy = orig_h / float(max(1, img_h))
            scaled_w = max(32, min(img_w - 16, int(round(width / sx))))
            scaled_h = max(32, min(img_h - 16, int(round(height / sy))))
            cx, cy, cw, ch = find_calm_rect(rgb, scaled_w, scaled_h)
            ox = int(crop_origin[0]) if len(crop_origin) >= 1 else 0
            oy = int(crop_origin[1]) if len(crop_origin) >= 2 else 0
            return [
                int(round(ox + cx * sx)),
                int(round(oy + cy * sy)),
                int(round(cw * sx)),
                int(round(ch * sy)),
            ]
    except Exception:
        return None
