"""Local offline RapidOCR ONNX engine for Phase 6 visual perception."""

from __future__ import annotations

from pathlib import Path
import tempfile
import threading
from typing import Any, Callable, List, Optional, Sequence

from PIL import Image

from sunday.files.untrusted import scan_untrusted_document_text
from sunday.tools.contracts import ToolError
from sunday.vision.contracts import OcrTextItem
from sunday.vision.coordinates import build_bounding_box


class LocalOcrEngine:
    """Runs local offline RapidOCR ONNX inference on captured screenshots."""

    def __init__(self, ocr_callable: Optional[Callable[[str], Any]] = None) -> None:
        self._ocr_callable = ocr_callable
        self._engine: Any = None
        self._lock = threading.Lock()

    def _get_engine(self) -> Any:
        if self._ocr_callable is not None:
            return self._ocr_callable
        if self._engine is None:
            from rapidocr_onnxruntime import RapidOCR

            self._engine = RapidOCR()
        return self._engine

    def run_ocr(
        self,
        image_path: Path,
        *,
        screenshot_id: str,
        captured_at: str,
        min_confidence: float = 0.35,
        max_items: int = 200,
        max_dimension: Optional[int] = None,
    ) -> tuple[List[OcrTextItem], str, List[str]]:
        if not image_path.is_file():
            raise ToolError("not_found", f"Screenshot file does not exist: {image_path}")
        tmp_scaled_path: Optional[Path] = None
        ocr_input: Any = str(image_path)
        try:
            with Image.open(image_path) as im:
                width, height = im.size
                resized = im
                if max_dimension is not None and max(width, height) > int(max_dimension):
                    scale = float(max_dimension) / float(max(width, height))
                    new_w = max(1, int(round(width * scale)))
                    new_h = max(1, int(round(height * scale)))
                    resized = im.resize((new_w, new_h), Image.Resampling.LANCZOS)
                    width, height = new_w, new_h

                if self._ocr_callable is None:
                    try:
                        import numpy as np

                        ocr_input = np.array(resized.convert("RGB"))
                    except ImportError:
                        if resized is not im:
                            fd, tmp_name = tempfile.mkstemp(prefix="sunday_ocr_", suffix=".png")
                            import os

                            os.close(fd)
                            tmp_scaled_path = Path(tmp_name)
                            resized.save(tmp_scaled_path, format="PNG")
                            ocr_input = str(tmp_scaled_path)
                elif resized is not im:
                    fd, tmp_name = tempfile.mkstemp(prefix="sunday_ocr_", suffix=".png")
                    import os

                    os.close(fd)
                    tmp_scaled_path = Path(tmp_name)
                    resized.save(tmp_scaled_path, format="PNG")
                    ocr_input = str(tmp_scaled_path)
        except Exception as exc:
            if tmp_scaled_path is not None:
                tmp_scaled_path.unlink(missing_ok=True)
            raise ToolError("validation_error", f"Failed to open image for OCR: {exc}") from exc

        try:
            with self._lock:
                engine = self._get_engine()
                raw_res = engine(ocr_input)
        except Exception as exc:
            raise ToolError("ocr_failed", f"Local OCR failed: {exc}") from exc
        finally:
            if tmp_scaled_path is not None:
                tmp_scaled_path.unlink(missing_ok=True)

        # RapidOCR returns (results, elapse) where results is list of [box_4pts, text, score] or None
        entries: Sequence[Any] = ()
        if isinstance(raw_res, tuple) and len(raw_res) >= 1:
            entries = raw_res[0] or ()
        elif isinstance(raw_res, list):
            entries = raw_res

        items: List[OcrTextItem] = []
        text_parts: List[str] = []
        for entry in entries:
            if len(items) >= max_items:
                break
            if not isinstance(entry, (list, tuple)) or len(entry) < 3:
                continue
            pts, text_val, conf_raw = entry[0], str(entry[1] or ""), float(entry[2] or 0.0)
            if conf_raw < min_confidence or not text_val.strip():
                continue
            xs = [float(p[0]) for p in pts]
            ys = [float(p[1]) for p in pts]
            bbox = build_bounding_box(
                min(xs),
                min(ys),
                max(xs),
                max(ys),
                image_width=width,
                image_height=height,
            )
            items.append(
                OcrTextItem(
                    text=text_val.strip(),
                    bbox=bbox,
                    confidence=round(max(0.0, min(1.0, conf_raw)), 4),
                    screenshot_id=screenshot_id,
                    captured_at=captured_at,
                )
            )
            text_parts.append(text_val.strip())

        full_text = "\n".join(text_parts)
        warnings = scan_untrusted_document_text(full_text)
        return items, full_text, warnings
