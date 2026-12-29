"""Local PC Worker adapter executing paired_device Phase 6 vision.* tools."""

from __future__ import annotations

import base64
from datetime import datetime, timezone
import os
from pathlib import Path
import threading
from typing import Any, Dict, Optional, Sequence

from sunday.files.path_safety import PathSafetyError, PathSafetyGuard
from sunday.tools.contracts import ToolError
from sunday.vision.contracts import RedactionRegion, VisualElementCandidate
from sunday.vision.coordinates import norm_to_virtual_screen_px
from sunday.vision.registry import PHASE6_VISION_WORKER_TOOL_IDS
from sunday_worker.files.adapter import _resolve_approved_roots
from sunday_worker.windows.focus import FocusGuard
from sunday_worker.windows.native_input import send_mouse_click
from sunday_worker.windows.pointer import click_window_point
from sunday_worker.windows.probes import probe_point_target
from sunday_worker.windows.windows import Win32WindowDriver, verify_window_binding

from .capture import ScreenCaptureManager, dhash_hamming_distance
from .ocr import LocalOcrEngine


def _default_vision_staging_dir() -> Path:
    explicit = os.environ.get("SUNDAY_VISION_STAGING_DIR", "").strip()
    if explicit:
        return Path(explicit)
    return Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "Sunday" / ".sunday_staging"


class LocalVisionWorkerAdapter:
    """Executes local screen capture, offline RapidOCR, visual diff verification, and safety-gated fallback clicks."""

    SUPPORTED_TOOLS = set(PHASE6_VISION_WORKER_TOOL_IDS)

    def __init__(
        self,
        *,
        approved_roots: Optional[Sequence[str | Path]] = None,
        staging_dir: Optional[str | Path] = None,
        autonomy_mode: str = "restricted",
        capture_manager: Optional[ScreenCaptureManager] = None,
        ocr_engine: Optional[LocalOcrEngine] = None,
        window_driver: Optional[Win32WindowDriver] = None,
        focus_guard: Optional[FocusGuard] = None,
    ) -> None:
        try:
            self.approved_roots = [str(r) for r in _resolve_approved_roots(approved_roots, autonomy_mode=autonomy_mode)]
        except Exception:
            self.approved_roots = [os.getcwd()]
        self.staging_dir = Path(staging_dir).resolve() if staging_dir else _default_vision_staging_dir().resolve()
        self.staging_dir.mkdir(parents=True, exist_ok=True)
        self._scope_lock = threading.Lock()
        self.captures = capture_manager or ScreenCaptureManager(self.staging_dir)
        self.ocr = ocr_engine or LocalOcrEngine()
        self.driver = window_driver or Win32WindowDriver()
        self.focus_guard = focus_guard or FocusGuard(self.driver)

    def update_scope(
        self,
        *,
        approved_roots: Optional[Sequence[str | Path]] = None,
        staging_dir: Optional[str | Path] = None,
        autonomy_mode: str = "restricted",
    ) -> None:
        with self._scope_lock:
            try:
                self.approved_roots = [str(r) for r in _resolve_approved_roots(approved_roots, autonomy_mode=autonomy_mode)]
            except Exception:
                pass
            if staging_dir is not None and isinstance(staging_dir, (str, Path)):
                resolved_stage = Path(staging_dir).resolve()
                if resolved_stage != self.staging_dir:
                    self.staging_dir = resolved_stage
                    self.staging_dir.mkdir(parents=True, exist_ok=True)
                    self.captures = ScreenCaptureManager(self.staging_dir)

    def execute(self, tool_id: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
        if tool_id not in self.SUPPORTED_TOOLS:
            raise ValueError("unregistered tool")
        self.focus_guard.assert_interactive_session(tool_id)

        if tool_id == "vision.capture_region":
            regions = [RedactionRegion.model_validate(r) for r in (arguments.get("redaction_regions") or [])]
            rec, redacted_count = self.captures.capture_region(
                window_hwnd=arguments.get("window_hwnd"),
                monitor_index=int(arguments.get("monitor_index") or 1),
                crop_left=arguments.get("crop_left"),
                crop_top=arguments.get("crop_top"),
                crop_width=arguments.get("crop_width"),
                crop_height=arguments.get("crop_height"),
                redaction_regions=regions,
            )
            b64 = None
            if arguments.get("include_base64_preview"):
                b64 = base64.b64encode(rec.local_path.read_bytes()).decode("ascii")
            return {
                "screenshot_id": rec.screenshot_id,
                "local_path": str(rec.local_path),
                "captured_at": rec.captured_at,
                "image_sha256": rec.image_sha256,
                "dhash": rec.dhash,
                "width": rec.width,
                "height": rec.height,
                "crop_origin_left": rec.crop_origin_left,
                "crop_origin_top": rec.crop_origin_top,
                "monitor": rec.monitor.model_dump(mode="json"),
                "window_hwnd": rec.window_hwnd,
                "redacted_regions_count": redacted_count,
                "base64_png": b64,
                "cursor_shape": rec.cursor_shape,
                "capture_backend": rec.capture_backend,
            }

        if tool_id == "vision.ocr_screenshot":
            sid = arguments.get("screenshot_id")
            img_path_arg = arguments.get("image_path")
            if sid:
                rec = self.captures.get_record(str(sid))
            elif img_path_arg:
                guard = PathSafetyGuard([*self.approved_roots, str(self.staging_dir)])
                try:
                    resolved = guard.resolve_and_validate(str(img_path_arg), must_exist=True)
                except PathSafetyError as exc:
                    raise ToolError(exc.detail.code, exc.detail.message) from exc
                rec = self.captures.register_existing_image(resolved)
            else:
                raise ToolError("validation_error", "vision.ocr_screenshot requires screenshot_id or image_path")

            items, full_text, warnings = self.ocr.run_ocr(
                rec.local_path,
                screenshot_id=rec.screenshot_id,
                captured_at=rec.captured_at,
                min_confidence=float(arguments.get("min_confidence") or 0.35),
                max_items=int(arguments.get("max_items") or 200),
                max_dimension=int(arguments["max_dimension"]) if arguments.get("max_dimension") is not None else None,
            )
            return {
                "screenshot_id": rec.screenshot_id,
                "captured_at": rec.captured_at,
                "engine": "rapidocr_onnxruntime",
                "items": [i.model_dump(mode="json") for i in items],
                "full_text": full_text,
                "untrusted_warnings": warnings,
                "trust_level": "untrusted_visual_content",
                "is_authority": False,
            }

        if tool_id == "vision.verify_visual_state":
            prev_rec = self.captures.get_record(str(arguments["previous_screenshot_id"]))
            cur_rec, _ = self.captures.capture_region(
                window_hwnd=arguments.get("window_hwnd") if arguments.get("window_hwnd") is not None else prev_rec.window_hwnd,
                monitor_index=int(arguments.get("monitor_index") or prev_rec.monitor.monitor_index),
                crop_left=prev_rec.crop_origin_left,
                crop_top=prev_rec.crop_origin_top,
                crop_width=prev_rec.width,
                crop_height=prev_rec.height,
            )
            dist = dhash_hamming_distance(prev_rec.dhash, cur_rec.dhash)
            changed = dist > 0 or prev_rec.image_sha256 != cur_rec.image_sha256
            exp_present = arguments.get("expected_text_present")
            exp_absent = arguments.get("expected_text_absent")
            ocr_excerpt = ""
            cond_met = changed if (exp_present is None and exp_absent is None) else True
            details = f"Visual dhash distance={dist}"
            if arguments.get("run_ocr") or exp_present or exp_absent:
                _items, full_text, _warn = self.ocr.run_ocr(
                    cur_rec.local_path,
                    screenshot_id=cur_rec.screenshot_id,
                    captured_at=cur_rec.captured_at,
                )
                ocr_excerpt = full_text[:1000]
                if exp_present and exp_present.lower() not in full_text.lower():
                    cond_met = False
                    details += f"; expected_text_present '{exp_present}' not found"
                if exp_absent and exp_absent.lower() in full_text.lower():
                    cond_met = False
                    details += f"; expected_text_absent '{exp_absent}' still visible"
            return {
                "previous_screenshot_id": prev_rec.screenshot_id,
                "current_screenshot_id": cur_rec.screenshot_id,
                "captured_at": cur_rec.captured_at,
                "visual_changed": changed,
                "dhash_distance": dist,
                "expected_condition_met": cond_met,
                "ocr_excerpt": ocr_excerpt,
                "details": details,
            }

        if tool_id == "vision.click_grounded":
            cand = VisualElementCandidate.model_validate(arguments["candidate"])
            min_conf = float(arguments.get("min_confidence") or 0.70)
            if cand.confidence < min_conf:
                raise ToolError(
                    "low_confidence",
                    f"Visual candidate confidence {cand.confidence:.2f} below required threshold {min_conf:.2f}; refusing click",
                )

            rec = self.captures.get_record(str(arguments["screenshot_id"]))
            max_age = float(arguments.get("max_screenshot_age_seconds") or 5.0)
            age = (datetime.now(timezone.utc) - rec.captured_ts).total_seconds()
            if age > max_age:
                raise ToolError(
                    "stale_screenshot",
                    f"Screenshot '{rec.screenshot_id}' is {age:.2f}s old (> {max_age:.2f}s limit); re-capture before clicking",
                )

            hwnd = arguments.get("window_hwnd") if arguments.get("window_hwnd") is not None else rec.window_hwnd
            if hwnd is not None:
                verify_window_binding(
                    self.driver,
                    int(hwnd),
                    expected_pid=arguments.get("expected_pid"),
                    expected_process_name=arguments.get("expected_process_name"),
                    binding_token=arguments.get("binding_token"),
                )
                self.focus_guard.assert_window_focused(
                    int(hwnd),
                    expected_pid=arguments.get("expected_pid"),
                    expected_process_name=arguments.get("expected_process_name"),
                    binding_token=arguments.get("binding_token"),
                    tool_id="vision.click_grounded",
                )

            # Re-capture immediately before click to verify screen did not change unexpectedly
            pre_check, _ = self.captures.capture_region(
                window_hwnd=int(hwnd) if hwnd is not None else None,
                monitor_index=rec.monitor.monitor_index,
                crop_left=rec.crop_origin_left,
                crop_top=rec.crop_origin_top,
                crop_width=rec.width,
                crop_height=rec.height,
            )
            pre_drift = dhash_hamming_distance(rec.dhash, pre_check.dhash)
            max_drift = int(arguments.get("max_dhash_drift_bits") if arguments.get("max_dhash_drift_bits") is not None else 8)
            if pre_drift > max_drift:
                raise ToolError(
                    "stale_screenshot",
                    f"Screen changed significantly before click (dhash drift={pre_drift} > {max_drift}); re-observation required",
                    retryable=True,
                )

            cx_norm, cy_norm = cand.center_norm[0], cand.center_norm[1]
            sx, sy = norm_to_virtual_screen_px(
                cx_norm,
                cy_norm,
                image_width=rec.width,
                image_height=rec.height,
                crop_origin_left=rec.crop_origin_left,
                crop_origin_top=rec.crop_origin_top,
                monitor=rec.monitor,
            )

            point_target_dict: Optional[Dict[str, Any]] = None
            if hwnd is not None:
                pt_info = click_window_point(
                    self.driver,
                    self.focus_guard,
                    int(hwnd),
                    sx,
                    sy,
                    expected_pid=arguments.get("expected_pid"),
                    expected_process_name=arguments.get("expected_process_name"),
                    binding_token=arguments.get("binding_token"),
                    double_click=bool(arguments.get("double_click", False)),
                )
                if pt_info is not None:
                    point_target_dict = pt_info.model_dump(mode="json")
            else:
                point_target_dict = probe_point_target(sx, sy).model_dump(mode="json")
                send_mouse_click(sx, sy, button="left", double_click=bool(arguments.get("double_click", False)))

            post_rec, _ = self.captures.capture_region(
                window_hwnd=int(hwnd) if hwnd is not None else None,
                monitor_index=rec.monitor.monitor_index,
                crop_left=rec.crop_origin_left,
                crop_top=rec.crop_origin_top,
                crop_width=rec.width,
                crop_height=rec.height,
            )
            post_dist = dhash_hamming_distance(pre_check.dhash, post_rec.dhash)
            changed = post_dist > 0 or pre_check.image_sha256 != post_rec.image_sha256
            return {
                "clicked": True,
                "screen_x": sx,
                "screen_y": sy,
                "confidence": cand.confidence,
                "screenshot_id": rec.screenshot_id,
                "post_screenshot_id": post_rec.screenshot_id,
                "visual_changed": changed,
                "dhash_distance": post_dist,
                "verified": True,
                "point_target": point_target_dict,
            }

        raise ValueError("unregistered tool")
