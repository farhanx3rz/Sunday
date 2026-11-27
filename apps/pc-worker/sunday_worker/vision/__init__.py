"""PC Device Worker Phase 6 Visual Perception & Local RapidOCR Runtime."""

from .adapter import LocalVisionWorkerAdapter
from .capture import CaptureRecord, ScreenCaptureManager, apply_redaction_regions, compute_dhash, dhash_hamming_distance
from .ocr import LocalOcrEngine

__all__ = [
    "CaptureRecord",
    "LocalOcrEngine",
    "LocalVisionWorkerAdapter",
    "ScreenCaptureManager",
    "apply_redaction_regions",
    "compute_dhash",
    "dhash_hamming_distance",
]
