"""Cloud-side verification checks for Phase 6 visual perception and fallback clicks."""

from __future__ import annotations

from typing import Any, Dict, List, Tuple


class VisualActionVerifier:
    """Validates screenshot provenance, normalized bounds, confidence thresholds, and post-click diffs."""

    @staticmethod
    def verify_ocr(output: Dict[str, Any]) -> Tuple[bool, List[str]]:
        issues: List[str] = []
        sid = output.get("screenshot_id")
        ts = output.get("captured_at")
        if not sid or not ts:
            issues.append("vision.ocr_screenshot: missing screenshot_id or captured_at provenance")
        for idx, item in enumerate(output.get("items") or []):
            if item.get("screenshot_id") != sid or not item.get("captured_at"):
                issues.append(f"vision.ocr_screenshot: item[{idx}] missing exact screenshot_id/timestamp linkage")
            bbox = item.get("bbox") or {}
            for k in ("norm_x1", "norm_y1", "norm_x2", "norm_y2"):
                v = bbox.get(k)
                if v is None or not (0.0 <= float(v) <= 1.0):
                    issues.append(f"vision.ocr_screenshot: item[{idx}] invalid {k}={v}")
        return len(issues) == 0, issues

    @staticmethod
    def verify_grounded_click(output: Dict[str, Any], *, min_confidence: float = 0.70) -> Tuple[bool, List[str]]:
        issues: List[str] = []
        if float(output.get("confidence", 0.0)) < min_confidence:
            issues.append("vision.click_grounded: confidence below threshold")
        if not output.get("post_screenshot_id"):
            issues.append("vision.click_grounded: missing post-action verification screenshot")
        if not output.get("verified", False):
            issues.append("vision.click_grounded: independent post-click visual verification failed")
        return len(issues) == 0, issues
