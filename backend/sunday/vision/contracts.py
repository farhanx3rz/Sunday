"""Phase 6 (Milestone 02I) Visual Perception and Grounding contracts."""

from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, ConfigDict, Field


class MonitorGeometry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    monitor_index: int = 1
    left: int = 0
    top: int = 0
    width: int = Field(..., ge=1)
    height: int = Field(..., ge=1)
    dpi_scale: float = Field(default=1.0, gt=0.0, le=5.0)
    is_primary: bool = True


class BoundingBox(BaseModel):
    """Dual pixel (crop-relative) and normalized [0.0, 1.0] + [0, 1000] bounding box."""

    model_config = ConfigDict(extra="forbid")

    x1: int
    y1: int
    x2: int
    y2: int
    norm_x1: float = Field(..., ge=0.0, le=1.0)
    norm_y1: float = Field(..., ge=0.0, le=1.0)
    norm_x2: float = Field(..., ge=0.0, le=1.0)
    norm_y2: float = Field(..., ge=0.0, le=1.0)
    norm_1000_bbox: List[int] = Field(default_factory=list, min_length=4, max_length=4)


class RedactionRegion(BaseModel):
    """Crop-relative pixel or normalized rectangle to redact (black-box) prior to OCR/perception."""

    model_config = ConfigDict(extra="forbid")

    x1: Optional[int] = None
    y1: Optional[int] = None
    x2: Optional[int] = None
    y2: Optional[int] = None
    norm_x1: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    norm_y1: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    norm_x2: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    norm_y2: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    label: str = Field(default="sensitive_region", max_length=64)


class OcrTextItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str
    bbox: BoundingBox
    confidence: float = Field(..., ge=0.0, le=1.0)
    screenshot_id: str
    captured_at: str


class VisualElementCandidate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    candidate_id: str
    element_type: str = "unknown"
    description: str = ""
    bbox: BoundingBox
    center_norm: List[float] = Field(default_factory=list, min_length=2, max_length=2)
    center_screen_px: List[int] = Field(default_factory=list, min_length=2, max_length=2)
    confidence: float = Field(..., ge=0.0, le=1.0)
    source_method: str = "ocr"
    actionable: bool = False


class VisualObservation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    screenshot_id: str
    captured_at: str
    window_hwnd: Optional[int] = None
    tab_id: Optional[str] = None
    width: int
    height: int
    monitor: MonitorGeometry
    ocr_items: List[OcrTextItem] = Field(default_factory=list)
    candidates: List[VisualElementCandidate] = Field(default_factory=list)
    untrusted_warnings: List[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# 5 Phase 6 Visual Perception & Grounding Tool Contracts (extra="forbid")
# ---------------------------------------------------------------------------


class CaptureRegionInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    window_hwnd: Optional[int] = None
    monitor_index: int = Field(default=1, ge=0, le=16)
    crop_left: Optional[int] = None
    crop_top: Optional[int] = None
    crop_width: Optional[int] = Field(default=None, ge=1)
    crop_height: Optional[int] = Field(default=None, ge=1)
    redaction_regions: List[RedactionRegion] = Field(default_factory=list, max_length=32)
    include_base64_preview: bool = False


class CaptureRegionOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    screenshot_id: str
    local_path: str
    captured_at: str
    image_sha256: str
    dhash: str
    width: int
    height: int
    crop_origin_left: int
    crop_origin_top: int
    monitor: MonitorGeometry
    window_hwnd: Optional[int] = None
    redacted_regions_count: int = 0
    base64_png: Optional[str] = None
    cursor_shape: str = "default"
    capture_backend: str = "mss"


class OcrScreenshotInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    screenshot_id: Optional[str] = Field(default=None, max_length=128)
    image_path: Optional[str] = Field(default=None, max_length=1024)
    min_confidence: float = Field(default=0.35, ge=0.0, le=1.0)
    max_items: int = Field(default=200, ge=1, le=1000)
    max_dimension: Optional[int] = Field(default=None, ge=320, le=8192)


class OcrScreenshotOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    screenshot_id: str
    captured_at: str
    engine: str
    items: List[OcrTextItem] = Field(default_factory=list)
    full_text: str = ""
    untrusted_warnings: List[str] = Field(default_factory=list)
    trust_level: Literal["untrusted_visual_content"] = "untrusted_visual_content"
    is_authority: bool = False


class GroundElementInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str = Field(..., min_length=1, max_length=512)
    screenshot_id: str = Field(..., min_length=1, max_length=128)
    captured_at: Optional[str] = Field(default=None, max_length=64)
    image_width: int = Field(default=1280, ge=1)
    image_height: int = Field(default=800, ge=1)
    crop_origin_left: int = 0
    crop_origin_top: int = 0
    monitor: Optional[MonitorGeometry] = None
    window_hwnd: Optional[int] = None
    tab_id: Optional[str] = Field(default=None, max_length=128)
    ocr_items: List[OcrTextItem] = Field(default_factory=list, max_length=300)
    cropped_image_b64: Optional[str] = None
    min_confidence: float = Field(default=0.70, ge=0.0, le=1.0)
    model_type: Literal["auto", "qwen2vl", "qwen25vl", "ocr_only"] = "auto"
    privacy_level: Literal["public", "internal", "sensitive", "private"] = "internal"


class GroundElementOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    screenshot_id: str
    captured_at: str
    query: str
    model_used: str
    provider_used: str
    min_confidence: float
    actionable: bool
    best_candidate: Optional[VisualElementCandidate] = None
    candidates: List[VisualElementCandidate] = Field(default_factory=list)
    refusal_reason: Optional[str] = None


class VerifyVisualStateInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    previous_screenshot_id: str = Field(..., min_length=1, max_length=128)
    window_hwnd: Optional[int] = None
    monitor_index: int = Field(default=1, ge=0, le=16)
    expected_text_present: Optional[str] = Field(default=None, max_length=256)
    expected_text_absent: Optional[str] = Field(default=None, max_length=256)
    run_ocr: bool = False


class VerifyVisualStateOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    previous_screenshot_id: str
    current_screenshot_id: str
    captured_at: str
    visual_changed: bool
    dhash_distance: int
    expected_condition_met: bool
    ocr_excerpt: str = ""
    details: str = ""


class ClickGroundedInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    screenshot_id: str = Field(..., min_length=1, max_length=128)
    candidate: VisualElementCandidate
    window_hwnd: Optional[int] = None
    expected_pid: Optional[int] = None
    expected_process_name: Optional[str] = Field(default=None, max_length=128)
    binding_token: Optional[str] = Field(default=None, max_length=64)
    min_confidence: float = Field(default=0.70, ge=0.0, le=1.0)
    max_screenshot_age_seconds: float = Field(default=5.0, gt=0.1, le=60.0)
    max_dhash_drift_bits: int = Field(default=8, ge=0, le=64)
    is_external_or_destructive: bool = False
    double_click: bool = False


class ClickGroundedOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    clicked: bool
    screen_x: int
    screen_y: int
    confidence: float
    screenshot_id: str
    post_screenshot_id: str
    visual_changed: bool
    dhash_distance: int
    verified: bool
    point_target: Optional[Dict[str, Any]] = None
