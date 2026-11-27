"""Phase 6 (Milestone 02I) allowlisted visual perception and grounding contracts."""

from __future__ import annotations

from typing import Any, List, Optional

from sunday.device_protocol.contracts import register_protocol_tool
from sunday.tools.contracts import (
    ExecutionLocation,
    IdempotencyBehavior,
    OfflineBehavior,
    SideEffectClass,
    ToolContext,
    ToolContract,
)
from sunday.tools.registry import ToolRegistry

from .contracts import (
    CaptureRegionInput,
    CaptureRegionOutput,
    ClickGroundedInput,
    ClickGroundedOutput,
    GroundElementInput,
    GroundElementOutput,
    OcrScreenshotInput,
    OcrScreenshotOutput,
    VerifyVisualStateInput,
    VerifyVisualStateOutput,
)
from .service import VisualPerceptionService

PHASE6_VISION_WORKER_TOOL_IDS: List[str] = [
    "vision.capture_region",
    "vision.ocr_screenshot",
    "vision.verify_visual_state",
    "vision.click_grounded",
]

PHASE6_VISION_TOOL_IDS: List[str] = [
    "vision.capture_region",
    "vision.ocr_screenshot",
    "vision.ground_element",
    "vision.verify_visual_state",
    "vision.click_grounded",
]


def build_vision_tool_contracts(model_gateway: Optional[Any] = None) -> List[ToolContract]:
    """Return code-owned contracts for all 5 Phase 6 vision tools."""
    service = VisualPerceptionService(model_gateway=model_gateway)

    async def _handle_ground(args: GroundElementInput, ctx: ToolContext) -> GroundElementOutput:
        return await service.ground_element(args, ctx)

    return [
        ToolContract(
            tool_id="vision.capture_region",
            version="1",
            name="Capture Screen or Window Region",
            description="Capture a bounded monitor/window screenshot locally on the paired PC worker with redaction regions applied.",
            input_model=CaptureRegionInput,
            output_model=CaptureRegionOutput,
            side_effect_class=SideEffectClass.NONE,
            required_capabilities=["vision_perception"],
            data_sensitivity="internal",
            supported_operating_modes=["local", "online", "auto"],
            offline_behavior=OfflineBehavior.SUPPORTED,
            idempotency=IdempotencyBehavior.IDEMPOTENT,
            platforms=["windows", "linux", "darwin"],
            execution_location=ExecutionLocation.PAIRED_DEVICE,
            required_device_capabilities=["vision.capture_region"],
            requires_interactive_session=True,
            allow_result_upload=False,
            verification_method="local_png_sha256_and_dhash",
        ),
        ToolContract(
            tool_id="vision.ocr_screenshot",
            version="1",
            name="Local Offline OCR Screenshot",
            description="Run local offline RapidOCR ONNX text/layout extraction on a captured screenshot with provenance.",
            input_model=OcrScreenshotInput,
            output_model=OcrScreenshotOutput,
            side_effect_class=SideEffectClass.NONE,
            required_capabilities=["vision_perception"],
            data_sensitivity="internal",
            supported_operating_modes=["local", "online", "auto"],
            offline_behavior=OfflineBehavior.SUPPORTED,
            idempotency=IdempotencyBehavior.IDEMPOTENT,
            platforms=["windows", "linux", "darwin"],
            execution_location=ExecutionLocation.PAIRED_DEVICE,
            required_device_capabilities=["vision.ocr_screenshot"],
            requires_interactive_session=True,
            verification_method="screenshot_id_and_timestamp_provenance",
        ),
        ToolContract(
            tool_id="vision.ground_element",
            version="1",
            name="Visual Element Grounding",
            description="Ground a target UI element from OCR items and/or policy-approved screenshot crop via ModelGateway.",
            input_model=GroundElementInput,
            output_model=GroundElementOutput,
            side_effect_class=SideEffectClass.NONE,
            required_capabilities=["vision_perception"],
            data_sensitivity="internal",
            supported_operating_modes=["local", "online", "auto"],
            offline_behavior=OfflineBehavior.SUPPORTED,
            idempotency=IdempotencyBehavior.IDEMPOTENT,
            execution_location=ExecutionLocation.CLOUD,
            verification_method="confidence_threshold_and_normalized_coords",
            handler=_handle_ground,
        ),
        ToolContract(
            tool_id="vision.verify_visual_state",
            version="1",
            name="Verify Post-Action Visual State",
            description="Re-capture region on paired device and verify dhash visual change and optional OCR text transitions.",
            input_model=VerifyVisualStateInput,
            output_model=VerifyVisualStateOutput,
            side_effect_class=SideEffectClass.NONE,
            required_capabilities=["vision_perception"],
            data_sensitivity="internal",
            supported_operating_modes=["local", "online", "auto"],
            offline_behavior=OfflineBehavior.SUPPORTED,
            idempotency=IdempotencyBehavior.IDEMPOTENT,
            platforms=["windows", "linux", "darwin"],
            execution_location=ExecutionLocation.PAIRED_DEVICE,
            required_device_capabilities=["vision.verify_visual_state"],
            requires_interactive_session=True,
            verification_method="visual_diff_and_ocr",
        ),
        ToolContract(
            tool_id="vision.click_grounded",
            version="1",
            name="Fallback Click Visual Grounded Element",
            description="Approval-gated visual fallback click requiring confidence threshold, fresh screenshot, focus check, and post-click visual verification.",
            input_model=ClickGroundedInput,
            output_model=ClickGroundedOutput,
            side_effect_class=SideEffectClass.EXTERNAL_MUTATING,
            required_capabilities=["vision_perception"],
            data_sensitivity="internal",
            supported_operating_modes=["local", "online", "auto"],
            offline_behavior=OfflineBehavior.SUPPORTED,
            idempotency=IdempotencyBehavior.IDEMPOTENCY_KEY_REQUIRED,
            platforms=["windows"],
            execution_location=ExecutionLocation.PAIRED_DEVICE,
            required_device_capabilities=["vision.click_grounded"],
            requires_interactive_session=True,
            requires_explicit_approval=True,
            verification_method="freshness_confidence_focus_and_post_visual_diff",
        ),
    ]


def register_vision_tools(registry: ToolRegistry, model_gateway: Optional[Any] = None) -> None:
    """Register all Phase 6 vision tools on ToolRegistry and device wire protocol."""
    for contract in build_vision_tool_contracts(model_gateway=model_gateway):
        if registry.get(contract.tool_id, version=contract.version) is None:
            registry.register(contract)
        if contract.execution_location == ExecutionLocation.PAIRED_DEVICE:
            register_protocol_tool(contract.tool_id)
