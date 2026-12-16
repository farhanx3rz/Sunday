"""Phase 6 (Milestone 02I) Visual Perception & Grounding Acceptance & Safety Test Suite."""

from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
from uuid import uuid4

from fastapi.testclient import TestClient
from PIL import Image, ImageDraw
import pytest

worker_root = Path(__file__).resolve().parents[2] / "apps" / "pc-worker"
if str(worker_root) not in sys.path:
    sys.path.insert(0, str(worker_root))

from sunday.api import app as fastapi_app
from sunday.cognition.schemas import ActionProposal
from sunday.core.network_policy import network_policy
from sunday.core.security import token_store
from sunday.device_protocol.contracts import (
    DeviceCapabilityReport,
    DeviceHello,
    DeviceTaskEnvelope,
    DeviceTaskResult,
)
from sunday.devices.service import DeviceService
from sunday.intelligence.model_catalog import HealthStatus, ModelCapability, ModelEntry, ModelHealth
from sunday.intelligence.model_gateway import ModelGateway
from sunday.intelligence.modes import OfflineLock, OperatingMode
from sunday.intelligence.providers.base import ProviderAdapter, ProviderHealth
from sunday.intelligence.types import GenerationResult, StreamChunk
from sunday.security.approvals import ApprovalStore
from sunday.security.permission_broker import PermissionBroker
from sunday.tools import ExecutionLocation, ToolContract, ToolError, ToolExecutor, create_default_tool_registry
from sunday.vision import (
    BoundingBox,
    GroundElementInput,
    MonitorGeometry,
    OcrTextItem,
    PHASE6_VISION_TOOL_IDS,
    RedactionRegion,
    VisualActionVerifier,
    VisualElementCandidate,
    VisualPerceptionService,
    build_bounding_box,
    compute_box_iou,
    convert_norm1000_to_bbox,
    convert_smart_resize_to_bbox,
    do_boxes_overlap,
    fuse_ocr_and_vlm_candidates,
    norm_to_virtual_screen_px,
    parse_vlm_grounding_output,
    physical_to_logical_px,
    smart_resize,
)
from sunday_worker.cache import EncryptedResultCache
from sunday_worker.config import WorkerConfig
from sunday_worker.dispatcher import execute as worker_execute, reset_worker_adapters
from sunday_worker.main import WorkerRuntime
from sunday_worker.vision.adapter import LocalVisionWorkerAdapter
from sunday_worker.vision.capture import ScreenCaptureManager, apply_redaction_regions
from sunday_worker.vision.ocr import LocalOcrEngine


class _FakeVisionProvider(ProviderAdapter):
    def __init__(self, *, name: str = "ollama", is_local: bool = True, reply: str = "") -> None:
        super().__init__(
            name=name,
            display_name=name,
            is_local=is_local,
            supported_capabilities={ModelCapability.VISION, ModelCapability.STREAMING},
        )
        self.reply = reply
        self.calls: list[dict] = []

    async def generate(self, prompt: str, model: str, temperature: float = 0.0, max_tokens=None, **kwargs):
        self.calls.append({"prompt": prompt, "model": model, "images": kwargs.get("images")})
        return GenerationResult(text=self.reply, model=model, provider=self.name)

    async def stream(self, prompt: str, model: str, temperature: float = 0.0, max_tokens=None, **kwargs):
        yield StreamChunk(text=self.reply, done=True)

    async def health(self, model=None):
        return ProviderHealth(healthy=True, status=HealthStatus.AVAILABLE)

    async def list_models(self):
        return ["hf.co/bartowski/UI-TARS-2B-SFT-GGUF:Q4_K_M"]


def _render_ui_fixture_image(out_path: Path) -> Path:
    img = Image.new("RGB", (640, 360), color=(248, 250, 252))
    draw = ImageDraw.Draw(img)
    draw.rectangle([20, 20, 620, 70], fill=(30, 41, 59))
    draw.text((40, 38), "SUNDAY CONTROL PANEL", fill=(255, 255, 255))
    draw.rectangle([40, 120, 240, 180], fill=(37, 99, 235))
    draw.text((68, 142), "SAVE REPORT", fill=(255, 255, 255))
    draw.rectangle([280, 120, 460, 180], fill=(220, 38, 38))
    draw.text((325, 142), "CANCEL", fill=(255, 255, 255))
    draw.text((40, 230), "SECRET TOKEN AREA", fill=(15, 23, 42))
    img.save(out_path, format="PNG")
    return out_path


def _make_vision_stack(tmp_path: Path, gateway: ModelGateway | None = None):
    from cryptography.fernet import Fernet

    approved = tmp_path / "approved"
    approved.mkdir(parents=True, exist_ok=True)
    staging = tmp_path / "staging"
    staging.mkdir(parents=True, exist_ok=True)

    reg = create_default_tool_registry(model_gateway=gateway)
    store = ApprovalStore()
    broker = PermissionBroker(reg, store)
    dev_svc = DeviceService()
    account_id = uuid4()
    chal, secret = dev_svc.create_challenge(account_id)
    dev, _cred = dev_svc.enroll(account_id, chal.id, secret, "Phase6-PC")

    cfg = WorkerConfig(
        cloud_url="wss://cloud.example.test/devices/connect",
        device_id=str(dev.id),
        credential_epoch=dev.credential_epoch,
        cache_path=staging / "worker_cache.enc",
        approved_roots=(str(approved),),
    )

    def _exec(tool_id, worker_id, protocol_version, arguments=None, *, approved_roots=None, autonomy_mode="restricted"):
        return worker_execute(
            tool_id,
            worker_id,
            protocol_version,
            arguments,
            approved_roots=approved_roots,
            staging_dir=staging,
            autonomy_mode=autonomy_mode,
        )

    runtime = WorkerRuntime(
        cfg,
        cache=EncryptedResultCache(Fernet.generate_key(), maximum=32),
        executor=_exec,
        approved_roots=[str(approved)],
    )
    hello = DeviceHello.model_validate(runtime.hello_message())
    assert "vision.capture_region" in hello.capabilities
    dev_svc.heartbeat(dev, hello.capabilities)

    async def dispatch_to_worker(envelope: DeviceTaskEnvelope, contract: ToolContract) -> DeviceTaskResult:
        leased = dev_svc.create_tool_dispatch(
            account_id=account_id,
            device_id=dev.id,
            task_id=envelope.task_id,
            tool_id=envelope.tool_id,
            tool_version=envelope.tool_version,
            arguments=envelope.arguments,
            proposal_hash=envelope.proposal_hash,
            idempotency_key=envelope.idempotency_key,
            invocation_id=envelope.invocation_id,
            idempotent=envelope.idempotent,
            target_binding=envelope.target_binding,
            approval_receipt=envelope.approval_receipt,
            required_capability=envelope.required_capability,
            autonomy_mode=envelope.autonomy_mode,
        )
        sent: list[dict] = []

        async def _send(msg: dict) -> None:
            sent.append(msg)

        await runtime.handle_message(leased.model_dump(mode="json"), _send)
        result_msg = next((m for m in sent if m.get("message_type") == "device.result"), None)
        if result_msg is None:
            reject_msg = next((m for m in sent if m.get("message_type") == "device.reject"), None)
            raise RuntimeError(reject_msg["reason"] if reject_msg else "worker rejected dispatch")
        parsed = DeviceTaskResult.model_validate(result_msg)
        dev_svc.accept_result(dev, parsed)
        return parsed

    executor = ToolExecutor(registry=reg, broker=broker, approval_store=store, device_dispatcher=dispatch_to_worker)
    return reg, store, broker, dev_svc, account_id, dev, approved, staging, executor


def test_phase6_vision_tools_registered_and_exposed_via_api():
    reg = create_default_tool_registry()
    registered = {t.tool_id: t for t in reg.list_tools()}
    for tid in PHASE6_VISION_TOOL_IDS:
        assert tid in registered
    assert registered["vision.ground_element"].execution_location == ExecutionLocation.CLOUD
    assert registered["vision.capture_region"].allow_result_upload is False
    assert registered["vision.click_grounded"].requires_explicit_approval is True

    token_store._tokens.clear()
    token = token_store.generate_token("phase6_api_test")
    client = TestClient(app=fastapi_app)
    client.headers.update({"Authorization": f"Bearer {token}"})
    r = client.get("/tools")
    assert r.status_code == 200
    assert set(PHASE6_VISION_TOOL_IDS) <= {t["tool_id"] for t in r.json()["tools"]}


def test_phase6_coordinates_multi_monitor_dpi_and_ported_uitars_gui_actor():
    # 1. Mixed DPI and negative multi-monitor coordinates (left monitor at -1920, 150% DPI)
    left_mon = MonitorGeometry(monitor_index=2, left=-1920, top=0, width=1920, height=1080, dpi_scale=1.5, is_primary=False)
    sx, sy = norm_to_virtual_screen_px(
        0.5,
        0.25,
        image_width=1000,
        image_height=600,
        crop_origin_left=-1720,
        crop_origin_top=100,
        monitor=left_mon,
    )
    assert sx == -1220
    assert sy == 250
    lx, ly = physical_to_logical_px(sx, sy, monitor=left_mon)
    assert lx == round(-1920 / 1.5 + (-1220 - (-1920)) / 1.5)
    assert ly == round(250 / 1.5)

    # 2. Ported UI-TARS [0, 1000] and Qwen2.5-VL smart_resize conversions
    rh, rw = smart_resize(1080, 1920)
    assert rh % 28 == 0 and rw % 28 == 0
    b_2b = convert_norm1000_to_bbox([500, 250], image_width=1920, image_height=1080)
    assert 940 <= b_2b.x1 <= 960 and 250 <= b_2b.y1 <= 270
    b_25 = convert_smart_resize_to_bbox([rw / 2, rh / 2], image_width=1920, image_height=1080)
    assert abs((b_25.norm_x1 + b_25.norm_x2) / 2.0 - 0.5) < 0.02

    # 3. Ported UI-TARS output parsing (<point>, Action: click, JSON) & GUI-Actor IoU/overlap
    cands = parse_vlm_grounding_output(
        "Thought: locate save\nAction: click(start_box='(200,400)')",
        image_width=1000,
        image_height=1000,
        model_type="qwen2vl",
    )
    assert len(cands) == 1
    assert abs(cands[0].center_norm[0] - 0.2) < 0.01
    assert abs(cands[0].center_norm[1] - 0.4) < 0.01

    assert do_boxes_overlap((0.1, 0.1, 0.3, 0.3), (0.2, 0.2, 0.4, 0.4)) is True
    assert do_boxes_overlap((0.1, 0.1, 0.2, 0.2), (0.5, 0.5, 0.6, 0.6)) is False
    assert compute_box_iou((0.0, 0.0, 0.2, 0.2), (0.0, 0.0, 0.2, 0.2)) == pytest.approx(1.0)


@pytest.mark.asyncio
async def test_phase6_redaction_offline_rapidocr_and_provenance(tmp_path: Path):
    pytest.importorskip("rapidocr_onnxruntime")
    reset_worker_adapters()
    _, _, _, _, account_id, dev, approved, staging, executor = _make_vision_stack(tmp_path)
    task_id = uuid4()

    fixture_img = _render_ui_fixture_image(approved / "ui_panel.png")

    # 1. Verify black-box redaction scrubs pixels strictly to (0,0,0) before OCR
    img_copy = Image.open(fixture_img).convert("RGB")
    applied = apply_redaction_regions(img_copy, [RedactionRegion(x1=30, y1=220, x2=300, y2=260, label="token")])
    assert applied == 1
    assert img_copy.getpixel((60, 235)) == (0, 0, 0)
    redacted_path = approved / "ui_panel_redacted.png"
    img_copy.save(redacted_path, format="PNG")

    # 2. Run real RapidOCR ONNX offline via ToolExecutor + PC worker
    r_ocr = await executor.execute(
        ActionProposal(
            tool_id="vision.ocr_screenshot",
            arguments={"image_path": str(redacted_path), "min_confidence": 0.3},
            target_binding=f"vision:{redacted_path}",
        ),
        task_id=task_id,
        step_id="v_ocr",
        account_id=str(account_id),
        device_id=dev.id,
        extra_context={"approved_roots": [str(approved)], "require_device_connected": True},
    )
    assert r_ocr.success is True
    ok, issues = VisualActionVerifier.verify_ocr(r_ocr.output)
    assert ok, issues
    assert r_ocr.output["is_authority"] is False
    assert "SECRET TOKEN AREA" not in r_ocr.output["full_text"].upper()
    assert "SAVE REPORT" in r_ocr.output["full_text"].upper() or "CONTROL PANEL" in r_ocr.output["full_text"].upper()

    # 3. Real capture_region on live Win32 window + redaction test
    if sys.platform == "win32":
        import subprocess, time

        win_script = """
import win32gui, win32con, win32api
def wnd_proc(hwnd, msg, wparam, lparam):
    if msg == win32con.WM_DESTROY:
        win32gui.PostQuitMessage(0)
        return 0
    return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)
wc = win32gui.WNDCLASS()
wc.lpfnWndProc = wnd_proc
wc.lpszClassName = "SundayVisionTestWin"
wc.hInstance = win32api.GetModuleHandle(None)
wc.hbrBackground = win32con.COLOR_WINDOW + 1
cls = win32gui.RegisterClass(wc)
hwnd = win32gui.CreateWindow(cls, "SundayVisionCap", win32con.WS_OVERLAPPEDWINDOW | win32con.WS_VISIBLE, 140, 140, 360, 200, 0, 0, wc.hInstance, None)
win32gui.CreateWindow("BUTTON", "RunCheck", win32con.WS_CHILD | win32con.WS_VISIBLE | win32con.BS_PUSHBUTTON, 20, 40, 140, 40, hwnd, 101, wc.hInstance, None)
win32gui.PumpMessages()
"""
        proc = subprocess.Popen([sys.executable, "-c", win_script])
        try:
            import win32gui

            hwnd = 0
            for _ in range(30):
                hwnd = win32gui.FindWindow(None, "SundayVisionCap")
                if hwnd:
                    break
                time.sleep(0.1)
            assert hwnd != 0
            r_cap = await executor.execute(
                ActionProposal(
                    tool_id="vision.capture_region",
                    arguments={
                        "window_hwnd": hwnd,
                        "redaction_regions": [{"norm_x1": 0.0, "norm_y1": 0.0, "norm_x2": 0.25, "norm_y2": 0.25}],
                    },
                    target_binding=f"vision:window:{hwnd}",
                ),
                task_id=task_id,
                step_id="v_cap",
                account_id=str(account_id),
                device_id=dev.id,
                extra_context={"require_device_connected": True},
            )
            assert r_cap.success is True
            assert r_cap.output["redacted_regions_count"] == 1
            assert r_cap.output["base64_png"] is None
            with Image.open(r_cap.output["local_path"]) as cap_im:
                assert cap_im.getpixel((5, 5)) == (0, 0, 0)
        finally:
            proc.terminate()
            proc.wait(timeout=5)
    reset_worker_adapters()


@pytest.mark.asyncio
async def test_phase6_model_gateway_routing_offline_lock_confidence_and_staleness_safety(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("SUNDAY_OFFLINE_LOCK", "off")
    network_policy.state_store.save(OfflineLock.UNLOCKED, reason="Phase 6 gateway test")

    # 1. Gateway routing selects compact UI-TARS-2B-SFT over heavier vision model & obeys OFFLINE LOCK
    gw = ModelGateway()
    local_prov = _FakeVisionProvider(
        name="ollama",
        is_local=True,
        reply='{"bbox": [60, 320, 380, 500], "element_type": "button", "description": "SAVE REPORT", "confidence": 0.92}',
    )
    cloud_prov = _FakeVisionProvider(
        name="grok",
        is_local=False,
        reply='{"bbox": [60, 320, 380, 500], "element_type": "button", "description": "SAVE REPORT", "confidence": 0.95}',
    )
    gw.register_provider("ollama", local_prov)
    gw.register_provider("grok", cloud_prov)
    gw.clear_provider_models("ollama")
    gw.clear_provider_models("grok")

    gw.register_model(
        ModelEntry(
            id="ollama:hf.co/bartowski/UI-TARS-2B-SFT-GGUF:Q4_K_M",
            name="hf.co/bartowski/UI-TARS-2B-SFT-GGUF:Q4_K_M",
            provider="ollama",
            capabilities=[ModelCapability.VISION, ModelCapability.STREAMING],
            is_local=True,
            estimated_vram_mb=1400,
            metadata={"gui_grounding": True},
        )
    )
    gw.register_model(
        ModelEntry(
            id="ollama:ui-tars-1.5-7b:latest",
            name="ui-tars-1.5-7b:latest",
            provider="ollama",
            capabilities=[ModelCapability.VISION, ModelCapability.STREAMING],
            is_local=True,
            estimated_vram_mb=5300,
            metadata={"gui_grounding": True},
        )
    )

    _, store, _, _, account_id, dev, approved, staging, executor = _make_vision_stack(tmp_path, gateway=gw)
    task_id = uuid4()

    b64_img = base64.b64encode(b"fake_png_payload").decode("ascii")
    r_ground = await executor.execute(
        ActionProposal(
            tool_id="vision.ground_element",
            arguments={
                "query": "Click SAVE REPORT",
                "screenshot_id": "vshot_test1",
                "image_width": 640,
                "image_height": 360,
                "cropped_image_b64": b64_img,
                "min_confidence": 0.70,
                "ocr_items": [
                    OcrTextItem(
                        text="SAVE REPORT",
                        bbox=build_bounding_box(40, 120, 240, 180, image_width=640, image_height=360),
                        confidence=0.95,
                        screenshot_id="vshot_test1",
                        captured_at=datetime.now(timezone.utc).isoformat(),
                    ).model_dump(mode="json")
                ],
            },
            target_binding="vision:vshot_test1",
        ),
        task_id=task_id,
        step_id="v_ground",
        account_id=str(account_id),
        device_id=dev.id,
        operating_mode="local",
        offline_lock="locked",
    )
    assert r_ground.success is True
    assert "UI-TARS-2B-SFT" in r_ground.output["model_used"]
    assert r_ground.output["actionable"] is True
    assert r_ground.output["best_candidate"]["confidence"] >= 0.90
    assert len(cloud_prov.calls) == 0  # Cloud never called under LOCAL + OFFLINE LOCK

    # 2. Low-confidence candidate stops safely & is rejected at BOTH broker and worker
    low_cand = VisualElementCandidate(
        candidate_id="low_1",
        element_type="button",
        description="Uncertain Button",
        bbox=build_bounding_box(10, 10, 50, 40, image_width=640, image_height=360),
        center_norm=[0.05, 0.06],
        center_screen_px=[30, 25],
        confidence=0.42,
        source_method="vlm_qwen2vl",
        actionable=False,
    )
    r_low_click = await executor.execute(
        ActionProposal(
            tool_id="vision.click_grounded",
            arguments={
                "screenshot_id": "vshot_test1",
                "candidate": low_cand.model_dump(mode="json"),
                "min_confidence": 0.70,
            },
            target_binding="vision:vshot_test1",
        ),
        task_id=task_id,
        step_id="v_low",
        account_id=str(account_id),
        device_id=dev.id,
        idempotency_key=uuid4(),
        extra_context={"autonomy_mode": "full_autonomy", "require_device_connected": True},
    )
    assert r_low_click.success is False
    assert r_low_click.error.code == "low_confidence"

    # 3. Worker rejects stale screenshot age and dhash screen-change drift
    cap_mgr = ScreenCaptureManager(staging)
    img1_path = _render_ui_fixture_image(approved / "screen_1.png")
    rec1 = cap_mgr.register_existing_image(img1_path)
    rec1.captured_ts = datetime.now(timezone.utc) - timedelta(seconds=30)

    ad = LocalVisionWorkerAdapter(approved_roots=[str(approved)], staging_dir=staging, capture_manager=cap_mgr)
    high_cand = low_cand.model_copy(update={"confidence": 0.95, "actionable": True})

    with pytest.raises(ToolError) as exc_age:
        ad.execute(
            "vision.click_grounded",
            {
                "screenshot_id": rec1.screenshot_id,
                "candidate": high_cand.model_dump(mode="json"),
                "min_confidence": 0.70,
                "max_screenshot_age_seconds": 5.0,
            },
        )
    assert exc_age.value.detail.code == "stale_screenshot"

    # Simulate screen-change dhash drift right before click
    rec_fresh = cap_mgr.register_existing_image(img1_path)
    changed_img = Image.new("RGB", (640, 360), color=(0, 0, 0))
    ImageDraw.Draw(changed_img).rectangle([0, 0, 320, 360], fill=(255, 255, 255))
    changed_path = approved / "screen_changed.png"
    changed_img.save(changed_path, format="PNG")
    changed_rec = cap_mgr.register_existing_image(changed_path)

    cap_mgr.capture_region = lambda **kw: (changed_rec, 0)  # type: ignore[method-assign]
    with pytest.raises(ToolError) as exc_drift:
        ad.execute(
            "vision.click_grounded",
            {
                "screenshot_id": rec_fresh.screenshot_id,
                "candidate": high_cand.model_dump(mode="json"),
                "min_confidence": 0.70,
                "max_screenshot_age_seconds": 30.0,
                "max_dhash_drift_bits": 2,
            },
        )
    assert exc_drift.value.detail.code == "stale_screenshot"

    # verify_visual_state detects change & OCR text
    v_state = ad.execute(
        "vision.verify_visual_state",
        {
            "previous_screenshot_id": rec_fresh.screenshot_id,
            "run_ocr": True,
            "expected_text_absent": "SAVE REPORT",
        },
    )
    assert v_state["visual_changed"] is True
    assert v_state["expected_condition_met"] is True

    # 4. Restricted mode requires SHA-256 approval for vision.click_grounded
    r_need_appr = await executor.execute(
        ActionProposal(
            tool_id="vision.click_grounded",
            arguments={
                "screenshot_id": rec_fresh.screenshot_id,
                "candidate": high_cand.model_dump(mode="json"),
                "min_confidence": 0.70,
            },
            target_binding=f"vision:{rec_fresh.screenshot_id}",
        ),
        task_id=task_id,
        step_id="v_appr",
        account_id=str(account_id),
        device_id=dev.id,
        idempotency_key=uuid4(),
        extra_context={"require_device_connected": True},
    )
    assert r_need_appr.dispatch_state == "waiting_approval"
