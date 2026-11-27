"""Coordinate normalization, DPI/multi-monitor scaling, and ported UI-TARS / GUI-Actor geometry helpers.

Ported/adapted pure-Python geometry helpers from:
- ByteDance UI-TARS (`smart_resize`, `linear_resize`, `round_by_factor`, `ceil_by_factor`, `floor_by_factor`)
  [Apache-2.0, commit 582f3a7ea5d285ee8ed9e2e84048d1ab01453c49]
- Microsoft GUI-Actor (`do_boxes_overlap`, `draw_point`, `draw_bbox` concepts)
  [MIT, commit 23f27214d5043bc79dce3523af030364aadc4a0e]
"""

from __future__ import annotations

import math
from typing import Iterable, List, Optional, Tuple

from .contracts import BoundingBox, MonitorGeometry

IMAGE_FACTOR = 28
MIN_PIXELS = 100 * 28 * 28
MAX_PIXELS = 16384 * 28 * 28
MAX_RATIO = 200


def round_by_factor(number: float, factor: int) -> int:
    return round(number / factor) * factor


def ceil_by_factor(number: float, factor: int) -> int:
    return math.ceil(number / factor) * factor


def floor_by_factor(number: float, factor: int) -> int:
    return math.floor(number / factor) * factor


def linear_resize(
    height: int,
    width: int,
    factor: int = IMAGE_FACTOR,
    min_pixels: int = MIN_PIXELS,
    max_pixels: int = MAX_PIXELS,
) -> Tuple[int, int]:
    """Ported from UI-TARS action_parser.py."""
    if width * height > max_pixels:
        resize_factor = math.sqrt(max_pixels / (width * height))
        width, height = int(width * resize_factor), int(height * resize_factor)
    if width * height < min_pixels:
        resize_factor = math.sqrt(min_pixels / (width * height))
        width, height = math.ceil(width * resize_factor), math.ceil(height * resize_factor)
    return height, width


def smart_resize(
    height: int,
    width: int,
    factor: int = IMAGE_FACTOR,
    min_pixels: int = MIN_PIXELS,
    max_pixels: int = MAX_PIXELS,
) -> Tuple[int, int]:
    """Ported from UI-TARS action_parser.py for Qwen2.5-VL dynamic pixel-grid models."""
    if height <= 0 or width <= 0:
        raise ValueError(f"Invalid image dimensions: {width}x{height}")
    if max(height, width) / min(height, width) > MAX_RATIO:
        raise ValueError(
            f"Absolute aspect ratio must be smaller than {MAX_RATIO}, got {max(height, width) / min(height, width)}"
        )
    h_bar = max(factor, round_by_factor(height, factor))
    w_bar = max(factor, round_by_factor(width, factor))
    if h_bar * w_bar > max_pixels:
        beta = math.sqrt((height * width) / max_pixels)
        h_bar = floor_by_factor(height / beta, factor)
        w_bar = floor_by_factor(width / beta, factor)
    elif h_bar * w_bar < min_pixels:
        beta = math.sqrt(min_pixels / (height * width))
        h_bar = ceil_by_factor(height / beta, factor)
        w_bar = ceil_by_factor(width / beta, factor)
    return max(factor, h_bar), max(factor, w_bar)


def do_boxes_overlap(
    box1: Tuple[float, float, float, float],
    box2: Tuple[float, float, float, float],
) -> bool:
    """Ported from Microsoft GUI-Actor utils.py."""
    x1_min, y1_min, x1_max, y1_max = box1
    x2_min, y2_min, x2_max, y2_max = box2
    if x1_max < x2_min or x2_max < x1_min:
        return False
    if y1_max < y2_min or y2_max < y1_min:
        return False
    return True


def compute_box_iou(
    box1: Tuple[float, float, float, float],
    box2: Tuple[float, float, float, float],
) -> float:
    """Compute Intersection-over-Union between two (x1, y1, x2, y2) boxes."""
    if not do_boxes_overlap(box1, box2):
        return 0.0
    ix1 = max(box1[0], box2[0])
    iy1 = max(box1[1], box2[1])
    ix2 = min(box1[2], box2[2])
    iy2 = min(box1[3], box2[3])
    inter = max(0.0, ix2 - ix1) * max(0.0, iy2 - iy1)
    area1 = max(0.0, box1[2] - box1[0]) * max(0.0, box1[3] - box1[1])
    area2 = max(0.0, box2[2] - box2[0]) * max(0.0, box2[3] - box2[1])
    union = area1 + area2 - inter
    return (inter / union) if union > 0 else 0.0


def clamp01(value: float) -> float:
    return max(0.0, min(1.0, float(value)))


def build_bounding_box(
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    *,
    image_width: int,
    image_height: int,
) -> BoundingBox:
    """Construct a dual crop-pixel and normalized [0, 1] + [0, 1000] BoundingBox."""
    w = max(1, int(image_width))
    h = max(1, int(image_height))
    lx1, rx2 = (min(x1, x2), max(x1, x2))
    ty1, by2 = (min(y1, y2), max(y1, y2))

    nx1 = clamp01(lx1 / w)
    ny1 = clamp01(ty1 / h)
    nx2 = clamp01(rx2 / w)
    ny2 = clamp01(by2 / h)
    return BoundingBox(
        x1=max(0, min(w, int(round(lx1)))),
        y1=max(0, min(h, int(round(ty1)))),
        x2=max(0, min(w, int(round(rx2)))),
        y2=max(0, min(h, int(round(by2)))),
        norm_x1=round(nx1, 6),
        norm_y1=round(ny1, 6),
        norm_x2=round(nx2, 6),
        norm_y2=round(ny2, 6),
        norm_1000_bbox=[
            int(round(nx1 * 1000)),
            int(round(ny1 * 1000)),
            int(round(nx2 * 1000)),
            int(round(ny2 * 1000)),
        ],
    )


def convert_norm1000_to_bbox(
    coords: Iterable[float],
    *,
    image_width: int,
    image_height: int,
    point_half_size: int = 12,
) -> BoundingBox:
    """Convert UI-TARS-2B-SFT [0, 1000] normalized point or box into BoundingBox."""
    vals = [float(v) for v in coords]
    if len(vals) == 2:
        cx = clamp01(vals[0] / 1000.0) * image_width
        cy = clamp01(vals[1] / 1000.0) * image_height
        return build_bounding_box(
            cx - point_half_size,
            cy - point_half_size,
            cx + point_half_size,
            cy + point_half_size,
            image_width=image_width,
            image_height=image_height,
        )
    if len(vals) >= 4:
        return build_bounding_box(
            clamp01(vals[0] / 1000.0) * image_width,
            clamp01(vals[1] / 1000.0) * image_height,
            clamp01(vals[2] / 1000.0) * image_width,
            clamp01(vals[3] / 1000.0) * image_height,
            image_width=image_width,
            image_height=image_height,
        )
    raise ValueError(f"Expected 2 or 4 coordinates, got {len(vals)}")


def convert_smart_resize_to_bbox(
    coords: Iterable[float],
    *,
    image_width: int,
    image_height: int,
    point_half_size: int = 12,
) -> BoundingBox:
    """Convert Qwen2.5-VL / UI-TARS-1.5 smart_resize pixel coords back to original crop pixels."""
    vals = [float(v) for v in coords]
    resized_h, resized_w = smart_resize(image_height, image_width)
    scale_x = image_width / max(1, resized_w)
    scale_y = image_height / max(1, resized_h)
    if len(vals) == 2:
        cx = vals[0] * scale_x
        cy = vals[1] * scale_y
        return build_bounding_box(
            cx - point_half_size,
            cy - point_half_size,
            cx + point_half_size,
            cy + point_half_size,
            image_width=image_width,
            image_height=image_height,
        )
    if len(vals) >= 4:
        return build_bounding_box(
            vals[0] * scale_x,
            vals[1] * scale_y,
            vals[2] * scale_x,
            vals[3] * scale_y,
            image_width=image_width,
            image_height=image_height,
        )
    raise ValueError(f"Expected 2 or 4 coordinates, got {len(vals)}")


def norm_to_virtual_screen_px(
    norm_x: float,
    norm_y: float,
    *,
    image_width: int,
    image_height: int,
    crop_origin_left: int = 0,
    crop_origin_top: int = 0,
    monitor: Optional[MonitorGeometry] = None,
) -> Tuple[int, int]:
    """Map normalized [0, 1] crop coordinates to physical Windows virtual-screen pixels.

    Handles multi-monitor negative coordinates (e.g., left monitor left=-1920)
    and window/crop origin offsets accurately.
    """
    crop_px_x = clamp01(norm_x) * max(1, image_width)
    crop_px_y = clamp01(norm_y) * max(1, image_height)
    screen_x = int(round(crop_origin_left + crop_px_x))
    screen_y = int(round(crop_origin_top + crop_px_y))
    if monitor is not None:
        min_x = monitor.left
        max_x = monitor.left + monitor.width - 1
        min_y = monitor.top
        max_y = monitor.top + monitor.height - 1
        screen_x = max(min_x, min(max_x, screen_x))
        screen_y = max(min_y, min(max_y, screen_y))
    return screen_x, screen_y


def physical_to_logical_px(
    screen_x: int,
    screen_y: int,
    *,
    monitor: Optional[MonitorGeometry] = None,
) -> Tuple[int, int]:
    """Convert physical display pixels to logical DPI-unaware coordinates when dpi_scale != 1.0."""
    scale = monitor.dpi_scale if monitor and monitor.dpi_scale > 0 else 1.0
    if monitor is not None:
        rel_x = (screen_x - monitor.left) / scale
        rel_y = (screen_y - monitor.top) / scale
        return int(round(monitor.left / scale + rel_x)), int(round(monitor.top / scale + rel_y))
    return int(round(screen_x / scale)), int(round(screen_y / scale))
