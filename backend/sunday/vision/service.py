"""Cloud VisualPerceptionService routing VLM grounding strictly through ModelGateway."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import threading
from typing import Any, Dict, Optional
from weakref import WeakKeyDictionary

from sunday.intelligence.model_gateway import ModelGateway
from sunday.intelligence.router import OfflineLockBlockedError, PrivacyPolicyViolationError
from sunday.tools.contracts import ToolContext, ToolError

from .contracts import GroundElementInput, GroundElementOutput
from .grounding import fuse_ocr_and_vlm_candidates, match_ocr_candidates, parse_vlm_grounding_output


class VisualPerceptionService:
    """Produces structured visual grounding observations via ModelGateway without execution authority."""

    # Enforce single-flight VLM inference per running event loop on 16 GB system-RAM workstations (Blueprint 6C).
    _vision_sem_lock: threading.Lock = threading.Lock()
    _vision_semaphores: "WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore]" = WeakKeyDictionary()

    @classmethod
    def _get_vision_semaphore(cls) -> asyncio.Semaphore:
        loop = asyncio.get_running_loop()
        with cls._vision_sem_lock:
            sem = cls._vision_semaphores.get(loop)
            if sem is None:
                sem = asyncio.Semaphore(1)
                cls._vision_semaphores[loop] = sem
            return sem

    def __init__(self, model_gateway: Optional[ModelGateway] = None) -> None:
        self.model_gateway = model_gateway

    async def ground_element(
        self,
        args: GroundElementInput,
        ctx: Optional[ToolContext] = None,
    ) -> GroundElementOutput:
        captured_at = args.captured_at or datetime.now(timezone.utc).isoformat()
        ocr_candidates = match_ocr_candidates(
            args.query,
            args.ocr_items,
            image_width=args.image_width,
            image_height=args.image_height,
            crop_origin_left=args.crop_origin_left,
            crop_origin_top=args.crop_origin_top,
            monitor=args.monitor,
        )

        vlm_candidates = []
        model_used = "ocr_only"
        provider_used = "local_ocr"

        if args.model_type != "ocr_only" and args.cropped_image_b64 and self.model_gateway is not None:
            operating_mode = ctx.operating_mode if ctx is not None else "local"
            offline_lock = ctx.offline_lock if ctx is not None else "unlocked"
            prompt = (
                "Locate the exact UI element described by the user request in the provided screenshot.\n"
                f"Target: {args.query}\n"
                'Respond ONLY with JSON: {"bbox": [x1, y1, x2, y2], "element_type": "...", "description": "...", "confidence": 0.0-1.0} '
                "using normalized [0, 1000] coordinates."
            )
            hints: Dict[str, Any] = {
                "category": "vision",
                "has_images": True,
                "gui_grounding": True,
                "privacy_level": args.privacy_level,
            }
            async with self._get_vision_semaphore():
                try:
                    gen_res = await self.model_gateway.generate(
                        prompt=prompt,
                        provider="auto",
                        temperature=0.0,
                        max_tokens=256,
                        operating_mode=operating_mode,
                        offline_lock=offline_lock,
                        images=[args.cropped_image_b64],
                        hints=hints,
                        task_id=str(ctx.task_id) if ctx is not None else None,
                    )
                    model_used = gen_res.model
                    provider_used = gen_res.provider
                    eff_type = (
                        "qwen25vl"
                        if (args.model_type == "qwen25vl" or "1.5" in model_used.lower() or "qwen2.5" in model_used.lower())
                        else "qwen2vl"
                    )
                    vlm_candidates = parse_vlm_grounding_output(
                        gen_res.text,
                        image_width=args.image_width,
                        image_height=args.image_height,
                        crop_origin_left=args.crop_origin_left,
                        crop_origin_top=args.crop_origin_top,
                        monitor=args.monitor,
                        model_type=eff_type,
                    )
                except (OfflineLockBlockedError, PrivacyPolicyViolationError) as exc:
                    raise ToolError("offline_lock_blocked", str(exc)) from exc
                except Exception as exc:
                    if not ocr_candidates:
                        raise ToolError("vision_grounding_unavailable", f"Visual grounding failed: {exc}") from exc

        fused = fuse_ocr_and_vlm_candidates(
            ocr_candidates,
            vlm_candidates,
            min_confidence=args.min_confidence,
        )
        best = fused[0] if fused else None
        actionable = bool(best is not None and best.confidence >= args.min_confidence)
        refusal_reason = None
        if best is None:
            refusal_reason = f"No visual element matched query '{args.query}'"
        elif not actionable:
            refusal_reason = (
                f"Best candidate confidence {best.confidence:.2f} is below min_confidence {args.min_confidence:.2f}; stopping safely"
            )

        return GroundElementOutput(
            screenshot_id=args.screenshot_id,
            captured_at=captured_at,
            query=args.query,
            model_used=model_used,
            provider_used=provider_used,
            min_confidence=args.min_confidence,
            actionable=actionable,
            best_candidate=best,
            candidates=fused[:10],
            refusal_reason=refusal_reason,
        )
