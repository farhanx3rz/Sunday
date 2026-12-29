"""Local multi-monitor/window screen capture, redaction, and perceptual dhash manager."""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import io
import os
from pathlib import Path
import sys
import threading
from typing import Dict, List, Optional
from uuid import uuid4

try:
    import mss
except ImportError:
    mss = None  # type: ignore[assignment]
from PIL import Image, ImageDraw

from sunday.tools.contracts import ToolError
from sunday.vision.contracts import MonitorGeometry, RedactionRegion
from sunday_worker.windows.probes import is_secure_desktop_active, query_cursor_shape


def compute_dhash(image: Image.Image, hash_size: int = 8) -> str:
    """Compute 64-bit difference hash (16 hex chars) for fast screen-change detection."""
    gray = image.convert("L").resize((hash_size + 1, hash_size), Image.Resampling.LANCZOS)
    pixels = list(gray.get_flattened_data() if hasattr(gray, "get_flattened_data") else gray.getdata())
    bits = 0
    for row in range(hash_size):
        row_start = row * (hash_size + 1)
        for col in range(hash_size):
            bits = (bits << 1) | (1 if pixels[row_start + col] > pixels[row_start + col + 1] else 0)
    return f"{bits:0{hash_size * hash_size // 4}x}"


def dhash_hamming_distance(h1: str, h2: str) -> int:
    try:
        return (int(h1, 16) ^ int(h2, 16)).bit_count()
    except Exception:
        return 64


def apply_redaction_regions(image: Image.Image, regions: List[RedactionRegion]) -> int:
    """Paint black redaction rectangles directly onto captured image pixels before OCR/export."""
    if not regions:
        return 0
    draw = ImageDraw.Draw(image)
    w, h = image.size
    count = 0
    for reg in regions:
        if reg.norm_x1 is not None and reg.norm_y1 is not None and reg.norm_x2 is not None and reg.norm_y2 is not None:
            x1 = max(0, min(w, int(round(reg.norm_x1 * w))))
            y1 = max(0, min(h, int(round(reg.norm_y1 * h))))
            x2 = max(0, min(w, int(round(reg.norm_x2 * w))))
            y2 = max(0, min(h, int(round(reg.norm_y2 * h))))
        elif reg.x1 is not None and reg.y1 is not None and reg.x2 is not None and reg.y2 is not None:
            x1 = max(0, min(w, int(reg.x1)))
            y1 = max(0, min(h, int(reg.y1)))
            x2 = max(0, min(w, int(reg.x2)))
            y2 = max(0, min(h, int(reg.y2)))
        else:
            continue
        lx1, rx2 = min(x1, x2), max(x1, x2)
        ty1, by2 = min(y1, y2), max(y1, y2)
        if rx2 > lx1 and by2 > ty1:
            draw.rectangle([lx1, ty1, rx2, by2], fill=(0, 0, 0))
            count += 1
    return count


def query_dpi_scale(hwnd: Optional[int] = None) -> float:
    if sys.platform != "win32":
        return 1.0
    try:
        import ctypes

        user32 = ctypes.windll.user32
        if hwnd and hasattr(user32, "GetDpiForWindow"):
            dpi = int(user32.GetDpiForWindow(int(hwnd)))
            if dpi > 0:
                return round(dpi / 96.0, 3)
        if hasattr(user32, "GetDpiForSystem"):
            dpi = int(user32.GetDpiForSystem())
            if dpi > 0:
                return round(dpi / 96.0, 3)
    except Exception:
        pass
    return 1.0


@dataclass
class CaptureRecord:
    screenshot_id: str
    local_path: Path
    captured_at: str
    captured_ts: datetime
    image_sha256: str
    dhash: str
    width: int
    height: int
    crop_origin_left: int
    crop_origin_top: int
    monitor: MonitorGeometry
    window_hwnd: Optional[int] = None
    capture_backend: str = "mss"
    cursor_shape: str = "default"


def capture_hwnd_printwindow(hwnd: int) -> Image.Image:
    """Capture a specific Windows HWND via Win32 PrintWindow (works even when screen BitBlt fails)."""
    if sys.platform != "win32":
        raise ToolError("platform_unsupported", "PrintWindow requires Windows")
    import ctypes
    import win32gui
    import win32ui

    if not win32gui.IsWindow(int(hwnd)):
        raise ToolError("window_not_found", f"Window {hwnd} does not exist")
    wl, wt, wr, wb = win32gui.GetWindowRect(int(hwnd))
    w, h = max(1, wr - wl), max(1, wb - wt)
    hwnd_dc = win32gui.GetWindowDC(int(hwnd))
    mfc_dc = win32ui.CreateDCFromHandle(hwnd_dc)
    save_dc = mfc_dc.CreateCompatibleDC()
    bmp = win32ui.CreateBitmap()
    bmp.CreateCompatibleBitmap(mfc_dc, w, h)
    save_dc.SelectObject(bmp)
    try:
        ok = ctypes.windll.user32.PrintWindow(int(hwnd), save_dc.GetSafeHdc(), 2)
        if not ok:
            ok = ctypes.windll.user32.PrintWindow(int(hwnd), save_dc.GetSafeHdc(), 0)
        if not ok:
            raise ToolError("screen_capture_unavailable", f"PrintWindow failed for hwnd {hwnd}")
        bmpinfo = bmp.GetInfo()
        bmpstr = bmp.GetBitmapBits(True)
        return Image.frombuffer("RGB", (bmpinfo["bmWidth"], bmpinfo["bmHeight"]), bmpstr, "raw", "BGRX", 0, 1)
    finally:
        win32gui.DeleteObject(bmp.GetHandle())
        save_dc.DeleteDC()
        mfc_dc.DeleteDC()
        win32gui.ReleaseDC(int(hwnd), hwnd_dc)


class ScreenCaptureManager:
    """Captures bounded local screenshots on the paired PC worker with LRU cleanup and redaction."""

    def __init__(self, staging_dir: Path, *, max_retained: int = 32) -> None:
        self.captures_dir = staging_dir / "vision_captures"
        self.captures_dir.mkdir(parents=True, exist_ok=True)
        self.max_retained = max(4, max_retained)
        self._lock = threading.RLock()
        self._records: OrderedDict[str, CaptureRecord] = OrderedDict()

    def get_record(self, screenshot_id: str) -> CaptureRecord:
        with self._lock:
            rec = self._records.get(screenshot_id)
        if rec is None or not rec.local_path.is_file():
            raise ToolError(
                "screenshot_not_found",
                f"Screenshot '{screenshot_id}' not found or expired in local worker store",
            )
        return rec

    def register_existing_image(self, image_path: Path, *, window_hwnd: Optional[int] = None) -> CaptureRecord:
        if not image_path.is_file():
            raise ToolError("not_found", f"Image path does not exist: {image_path}")
        with Image.open(image_path) as im:
            rgb = im.convert("RGB")
            dhash = compute_dhash(rgb)
            w, h = rgb.size
        now = datetime.now(timezone.utc)
        sid = f"vshot_{uuid4().hex[:12]}"
        sha = hashlib.sha256(image_path.read_bytes()).hexdigest()
        rec = CaptureRecord(
            screenshot_id=sid,
            local_path=image_path.resolve(),
            captured_at=now.isoformat(),
            captured_ts=now,
            image_sha256=sha,
            dhash=dhash,
            width=w,
            height=h,
            crop_origin_left=0,
            crop_origin_top=0,
            monitor=MonitorGeometry(monitor_index=1, left=0, top=0, width=max(1, w), height=max(1, h), dpi_scale=1.0),
            window_hwnd=window_hwnd,
        )
        self._store_record(rec)
        return rec

    def _store_record(self, rec: CaptureRecord) -> None:
        with self._lock:
            self._records[rec.screenshot_id] = rec
            self._records.move_to_end(rec.screenshot_id)
            while len(self._records) > self.max_retained:
                _old_id, old_rec = self._records.popitem(last=False)
                try:
                    if old_rec.local_path.parent == self.captures_dir:
                        old_rec.local_path.unlink(missing_ok=True)
                except Exception:
                    pass

    def capture_region(
        self,
        *,
        window_hwnd: Optional[int] = None,
        monitor_index: int = 1,
        crop_left: Optional[int] = None,
        crop_top: Optional[int] = None,
        crop_width: Optional[int] = None,
        crop_height: Optional[int] = None,
        redaction_regions: Optional[List[RedactionRegion]] = None,
    ) -> tuple[CaptureRecord, int]:
        if sys.platform == "win32":
            secure_active, desk_name = is_secure_desktop_active()
            if secure_active:
                raise ToolError(
                    "secure_desktop_active",
                    f"Windows secure desktop ('{desk_name}') is active (UAC prompt or Lock Screen); capture unavailable",
                    retryable=True,
                    details={"desktop_name": desk_name, "secure_desktop": True},
                )
        if mss is None:
            raise ToolError("dependency_missing", "mss is required for screen capture")
        with mss.MSS() as sct:
            mon_idx = monitor_index if 0 <= monitor_index < len(sct.monitors) else (1 if len(sct.monitors) > 1 else 0)
            mon_raw = sct.monitors[mon_idx]
            dpi = query_dpi_scale(window_hwnd)
            mon = MonitorGeometry(
                monitor_index=mon_idx,
                left=int(mon_raw["left"]),
                top=int(mon_raw["top"]),
                width=max(1, int(mon_raw["width"])),
                height=max(1, int(mon_raw["height"])),
                dpi_scale=dpi,
                is_primary=(mon_idx == 1),
            )

            win_left = 0
            win_top = 0
            if window_hwnd is not None and sys.platform == "win32":
                import win32gui

                if not win32gui.IsWindow(int(window_hwnd)):
                    raise ToolError("window_not_found", f"Window {window_hwnd} does not exist")
                wl, wt, wr, wb = win32gui.GetWindowRect(int(window_hwnd))
                win_left, win_top = int(wl), int(wt)
                reg_left = win_left if crop_left is None else int(crop_left)
                reg_top = win_top if crop_top is None else int(crop_top)
                reg_w = max(1, (wr - wl) if crop_width is None else int(crop_width))
                reg_h = max(1, (wb - wt) if crop_height is None else int(crop_height))
            else:
                reg_left = mon.left if crop_left is None else int(crop_left)
                reg_top = mon.top if crop_top is None else int(crop_top)
                reg_w = mon.width if crop_width is None else int(crop_width)
                reg_h = mon.height if crop_height is None else int(crop_height)

            capture_err: Optional[Exception] = None
            img: Optional[Image.Image] = None
            capture_backend = "mss"
            if window_hwnd is not None and sys.platform == "win32":
                try:
                    full_win_img = capture_hwnd_printwindow(int(window_hwnd))
                    cx1 = max(0, reg_left - win_left)
                    cy1 = max(0, reg_top - win_top)
                    cx2 = min(full_win_img.width, cx1 + reg_w)
                    cy2 = min(full_win_img.height, cy1 + reg_h)
                    if cx2 > cx1 and cy2 > cy1 and (cx1, cy1, cx2, cy2) != (0, 0, full_win_img.width, full_win_img.height):
                        img = full_win_img.crop((cx1, cy1, cx2, cy2))
                    else:
                        img = full_win_img
                    capture_backend = "printwindow"
                except Exception as exc:
                    capture_err = exc
                    img = None

            if img is None and sys.platform == "win32":
                try:
                    from sunday import native_bridge

                    native_cap = native_bridge.capture_region_bgra(
                        reg_left,
                        reg_top,
                        reg_w,
                        reg_h,
                        timeout_ms=0,
                    )
                    if native_cap is not None:
                        bgra_bytes, capture_backend = native_cap
                        img = Image.frombytes("RGB", (reg_w, reg_h), bgra_bytes, "raw", "BGRX")
                except Exception:
                    img = None

            if img is None:
                try:
                    grab = sct.grab({"left": reg_left, "top": reg_top, "width": reg_w, "height": reg_h})
                    img = Image.frombytes("RGB", grab.size, grab.bgra, "raw", "BGRX")
                    capture_backend = "mss"
                except Exception as exc:
                    raise ToolError(
                        "screen_capture_unavailable",
                        f"Desktop screen capture failed: {capture_err or exc}",
                    ) from exc

        redacted_count = apply_redaction_regions(img, redaction_regions or [])
        now = datetime.now(timezone.utc)
        sid = f"vshot_{uuid4().hex[:12]}"
        out_path = self.captures_dir / f"{sid}.png"
        buf = io.BytesIO()
        img.save(buf, format="PNG", compress_level=1)
        png_bytes = buf.getvalue()
        out_path.write_bytes(png_bytes)
        sha = hashlib.sha256(png_bytes).hexdigest()
        dhash = compute_dhash(img)
        cursor_shape = query_cursor_shape()

        rec = CaptureRecord(
            screenshot_id=sid,
            local_path=out_path.resolve(),
            captured_at=now.isoformat(),
            captured_ts=now,
            image_sha256=sha,
            dhash=dhash,
            width=int(img.width),
            height=int(img.height),
            crop_origin_left=reg_left,
            crop_origin_top=reg_top,
            monitor=mon,
            window_hwnd=window_hwnd,
            capture_backend=capture_backend,
            cursor_shape=cursor_shape,
        )
        self._store_record(rec)
        return rec, redacted_count
