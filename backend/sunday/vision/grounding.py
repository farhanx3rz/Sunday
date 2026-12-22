"""Visual grounding output parsing and OCR + VLM candidate fusion.

Ported and adapted from ByteDance UI-TARS `action_parser.py`
(Apache-2.0, commit 582f3a7ea5d285ee8ed9e2e84048d1ab01453c49).
"""

from __future__ import annotations

import difflib
import json
import re
from typing import Any, Dict, List, Optional, Tuple
from uuid import uuid4

from .contracts import MonitorGeometry, OcrTextItem, VisualElementCandidate
from .coordinates import (
    build_bounding_box,
    compute_box_iou,
    convert_norm1000_to_bbox,
    convert_smart_resize_to_bbox,
    norm_to_virtual_screen_px,
)
import logging
logger = logging.getLogger(__name__)

_POINT_TAG_RE = re.compile(r"<point>\s*(\d+(?:\.\d+)?)\s+(\d+(?:\.\d+)?)\s*</point>", re.IGNORECASE)
_BOX_ARGS_RE = re.compile(
    r"(?:start_box|start_point|point)\s*=\s*['\"]?\(?\s*([0-9.,\s]+)\)?['\"]?",
    re.IGNORECASE,
)


def parse_vlm_grounding_output(
    raw_text: str,
    *,
    image_width: int,
    image_height: int,
    crop_origin_left: int = 0,
    crop_origin_top: int = 0,
    monitor: Optional[MonitorGeometry] = None,
    model_type: str = "qwen2vl",
    default_confidence: float = 0.85,
) -> List[VisualElementCandidate]:
    """Parse structured JSON or UI-TARS Action/<point> text into VisualElementCandidates."""
    text = (raw_text or "").strip()
    if not text:
        return []

    candidates: List[VisualElementCandidate] = []

    # 1. Try JSON payload first (optionally wrapped in markdown fences)
    stripped = text
    if stripped.startswith("```"):
        lines = stripped.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        stripped = "\n".join(lines).strip()

    if stripped.startswith("{") or stripped.startswith("["):
        try:
            parsed = json.loads(stripped)
            items = parsed if isinstance(parsed, list) else parsed.get("candidates", [parsed])
            for item in items:
                if not isinstance(item, dict):
                    continue
                conf = float(item.get("confidence", default_confidence))
                raw_box = item.get("bbox") or item.get("box_2d") or item.get("norm_1000_bbox")
                raw_pt = item.get("point") or item.get("center")
                bbox = None
                if isinstance(raw_box, (list, tuple)) and len(raw_box) >= 4:
                    coords = [float(v) for v in raw_box[:4]]
                    if all(0.0 <= v <= 1.0 for v in coords):
                        bbox = build_bounding_box(
                            coords[0] * image_width,
                            coords[1] * image_height,
                            coords[2] * image_width,
                            coords[3] * image_height,
                            image_width=image_width,
                            image_height=image_height,
                        )
                    elif model_type == "qwen25vl":
                        bbox = convert_smart_resize_to_bbox(
                            coords, image_width=image_width, image_height=image_height
                        )
                    else:
                        bbox = convert_norm1000_to_bbox(
                            coords, image_width=image_width, image_height=image_height
                        )
                elif isinstance(raw_pt, (list, tuple)) and len(raw_pt) >= 2:
                    coords = [float(v) for v in raw_pt[:2]]
                    if all(0.0 <= v <= 1.0 for v in coords):
                        coords = [coords[0] * 1000.0, coords[1] * 1000.0]
                    bbox = convert_norm1000_to_bbox(coords, image_width=image_width, image_height=image_height)

                if bbox is not None:
                    cx_norm = round((bbox.norm_x1 + bbox.norm_x2) / 2.0, 6)
                    cy_norm = round((bbox.norm_y1 + bbox.norm_y2) / 2.0, 6)
                    sx, sy = norm_to_virtual_screen_px(
                        cx_norm,
                        cy_norm,
                        image_width=image_width,
                        image_height=image_height,
                        crop_origin_left=crop_origin_left,
                        crop_origin_top=crop_origin_top,
                        monitor=monitor,
                    )
                    candidates.append(
                        VisualElementCandidate(
                            candidate_id=f"vlm_{uuid4().hex[:8]}",
                            element_type=str(item.get("element_type") or "ui_element"),
                            description=str(item.get("description") or item.get("label") or ""),
                            bbox=bbox,
                            center_norm=[cx_norm, cy_norm],
                            center_screen_px=[sx, sy],
                            confidence=max(0.0, min(1.0, conf)),
                            source_method=f"vlm_{model_type}",
                            actionable=False,
                        )
                    )
            if candidates:
                return candidates
        except Exception as exc:
            logger.debug("Ignored error in parse_vlm_grounding_output: %s", exc)

    # 2. UI-TARS <point>x y</point> or start_box='(x,y)' / start_box='(x1,y1,x2,y2)'
    extracted_coords: List[List[float]] = []
    for m in _POINT_TAG_RE.finditer(text):
        extracted_coords.append([float(m.group(1)), float(m.group(2))])
    for m in _BOX_ARGS_RE.finditer(text):
        nums = [float(n.strip()) for n in m.group(1).split(",") if n.strip()]
        if len(nums) in {2, 4}:
            extracted_coords.append(nums)

    for coords in extracted_coords:
        if model_type == "qwen25vl":
            bbox = convert_smart_resize_to_bbox(coords, image_width=image_width, image_height=image_height)
        else:
            bbox = convert_norm1000_to_bbox(coords, image_width=image_width, image_height=image_height)
        cx_norm = round((bbox.norm_x1 + bbox.norm_x2) / 2.0, 6)
        cy_norm = round((bbox.norm_y1 + bbox.norm_y2) / 2.0, 6)
        sx, sy = norm_to_virtual_screen_px(
            cx_norm,
            cy_norm,
            image_width=image_width,
            image_height=image_height,
            crop_origin_left=crop_origin_left,
            crop_origin_top=crop_origin_top,
            monitor=monitor,
        )
        candidates.append(
            VisualElementCandidate(
                candidate_id=f"vlm_{uuid4().hex[:8]}",
                element_type="ui_element",
                description="VLM grounded target",
                bbox=bbox,
                center_norm=[cx_norm, cy_norm],
                center_screen_px=[sx, sy],
                confidence=default_confidence,
                source_method=f"vlm_{model_type}",
                actionable=False,
            )
        )

    return candidates


def match_ocr_candidates(
    query: str,
    ocr_items: List[OcrTextItem],
    *,
    image_width: int,
    image_height: int,
    crop_origin_left: int = 0,
    crop_origin_top: int = 0,
    monitor: Optional[MonitorGeometry] = None,
) -> List[VisualElementCandidate]:
    """Match a natural-language target query against local OCR items deterministically."""
    q_clean = (query or "").strip().lower()
    for prefix in ("click ", "press ", "select ", "open ", "the ", "button ", "link "):
        if q_clean.startswith(prefix):
            q_clean = q_clean[len(prefix) :].strip()
    if not q_clean:
        return []

    scored: List[VisualElementCandidate] = []
    for item in ocr_items:
        txt = (item.text or "").strip()
        txt_l = txt.lower()
        if not txt_l:
            continue
        if q_clean == txt_l:
            sim = 1.0
        elif q_clean in txt_l or txt_l in q_clean:
            sim = max(0.82, len(min(q_clean, txt_l, key=len)) / max(1, len(max(q_clean, txt_l, key=len))))
        else:
            sim = difflib.SequenceMatcher(None, q_clean, txt_l).ratio()
        if sim < 0.55:
            continue

        combined_conf = round(max(0.0, min(1.0, sim * item.confidence)), 4)
        cx_norm = round((item.bbox.norm_x1 + item.bbox.norm_x2) / 2.0, 6)
        cy_norm = round((item.bbox.norm_y1 + item.bbox.norm_y2) / 2.0, 6)
        sx, sy = norm_to_virtual_screen_px(
            cx_norm,
            cy_norm,
            image_width=image_width,
            image_height=image_height,
            crop_origin_left=crop_origin_left,
            crop_origin_top=crop_origin_top,
            monitor=monitor,
        )
        scored.append(
            VisualElementCandidate(
                candidate_id=f"ocr_{uuid4().hex[:8]}",
                element_type="ocr_text_target",
                description=txt[:200],
                bbox=item.bbox,
                center_norm=[cx_norm, cy_norm],
                center_screen_px=[sx, sy],
                confidence=combined_conf,
                source_method="ocr",
                actionable=False,
            )
        )
    return scored


def fuse_ocr_and_vlm_candidates(
    ocr_candidates: List[VisualElementCandidate],
    vlm_candidates: List[VisualElementCandidate],
    *,
    min_confidence: float = 0.70,
) -> List[VisualElementCandidate]:
    """Fuse OCR and VLM grounding candidates, boosting corroborated overlaps and enforcing confidence thresholds."""
    fused: List[VisualElementCandidate] = []
    used_ocr = set()

    for vc in vlm_candidates:
        vbox = (vc.bbox.norm_x1, vc.bbox.norm_y1, vc.bbox.norm_x2, vc.bbox.norm_y2)
        best_conf = vc.confidence
        method = vc.source_method
        desc = vc.description
        for idx, oc in enumerate(ocr_candidates):
            obox = (oc.bbox.norm_x1, oc.bbox.norm_y1, oc.bbox.norm_x2, oc.bbox.norm_y2)
            if compute_box_iou(vbox, obox) > 0.1 or (
                oc.bbox.norm_x1 <= vc.center_norm[0] <= oc.bbox.norm_x2
                and oc.bbox.norm_y1 <= vc.center_norm[1] <= oc.bbox.norm_y2
            ):
                best_conf = min(1.0, round(max(vc.confidence, oc.confidence) + 0.08, 4))
                method = f"{vc.source_method}+ocr"
                if oc.description:
                    desc = oc.description
                used_ocr.add(idx)
                break
        fused.append(
            vc.model_copy(
                update={
                    "confidence": best_conf,
                    "source_method": method,
                    "description": desc,
                    "actionable": best_conf >= min_confidence,
                }
            )
        )

    for idx, oc in enumerate(ocr_candidates):
        if idx in used_ocr:
            continue
        fused.append(oc.model_copy(update={"actionable": oc.confidence >= min_confidence}))

    fused.sort(key=lambda c: c.confidence, reverse=True)
    return fused
