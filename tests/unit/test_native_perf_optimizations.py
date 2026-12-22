"""Parity, fallback, and correctness tests for Rust `sunday_native` and Python perf optimizations."""
from __future__ import annotations

import asyncio
import hashlib
import io
import math
from pathlib import Path
import random
import struct
import sys

from PIL import Image, ImageDraw
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "apps" / "pc-worker"))

from sunday import native_bridge
import sunday.desktop.fast_actor as fast_actor
from sunday.memory.retrieval import _cosine_similarity_with_norm, batch_cosine_similarities, cosine_similarity
from sunday.voice.whistle import WhistleService


def _pure_py_cosine(v1, v2):
    if not v1 or not v2 or len(v1) != len(v2):
        return 0.0
    dot = sum(a * b for a, b in zip(v1, v2))
    n1 = math.sqrt(sum(a * a for a in v1))
    n2 = math.sqrt(sum(b * b for b in v2))
    if n1 == 0.0 or n2 == 0.0:
        return 0.0
    return max(0.0, min(1.0, dot / (n1 * n2)))


def test_native_bridge_loads_and_runs_on_windows() -> None:
    if sys.platform != "win32":
        pytest.skip("Windows-only native library")
    if not native_bridge.is_native_available():
        pytest.skip("sunday_native.dll not built in this environment")
    assert native_bridge.get_native_version() == "0.1.0"

    cap = native_bridge.capture_screen_fast(0, 0, 128, 128, max_width=128)
    assert cap is not None
    assert cap["width"] == 128
    assert cap["height"] == 128
    assert isinstance(cap["dhash"], int)
    assert len(cap["dhash_hex"]) == 16
    assert len(cap["jpeg_b64"]) > 64

    # Synthetic image with clear large text for WinRT OCR
    img = Image.new("RGB", (480, 160), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    draw.text((40, 60), "SUNDAY TEST", fill=(0, 0, 0))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    ocr_rows = native_bridge.winrt_ocr_bytes(buf.getvalue())
    assert ocr_rows is not None

    apps = native_bridge.index_windows_start_apps()
    assert apps is not None and len(apps) > 0


def test_native_bridge_disable_flag_falls_back_cleanly(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SUNDAY_DISABLE_NATIVE", "1")
    monkeypatch.setattr(native_bridge, "_LIB", None)
    monkeypatch.setattr(native_bridge, "_LOAD_ATTEMPTED", False)

    assert native_bridge.is_native_available() is False
    assert native_bridge.capture_screen_fast(0, 0, 64, 64) is None
    assert native_bridge.winrt_ocr_bytes(b"1234") is None
    assert native_bridge.collect_uia_snapshot(1234) is None
    assert native_bridge.index_windows_start_apps() is None


def test_vectorized_cosine_similarity_matches_reference() -> None:
    rng = random.Random(123)
    for _ in range(25):
        v1 = [rng.uniform(-1.0, 1.0) for _ in range(128)]
        v2 = [rng.uniform(-1.0, 1.0) for _ in range(128)]
        ref = _pure_py_cosine(v1, v2)
        assert cosine_similarity(v1, v2) == pytest.approx(ref, abs=1e-6)
        n1 = math.sqrt(sum(a * a for a in v1))
        assert _cosine_similarity_with_norm(v1, n1, v2) == pytest.approx(ref, abs=1e-6)

    # Edge cases: empty, mismatched, zero, negative
    assert cosine_similarity([], []) == 0.0
    assert cosine_similarity([1.0, 2.0], [1.0]) == 0.0
    assert cosine_similarity([0.0, 0.0], [1.0, 1.0]) == 0.0
    assert cosine_similarity([1.0, 0.0], [-1.0, 0.0]) == 0.0
    assert cosine_similarity([1.0, 0.0], [1.0, 0.0]) == pytest.approx(1.0, abs=1e-6)
    assert _cosine_similarity_with_norm([1.0, 0.0], 0.0, [1.0, 0.0]) == 0.0

    # Batch cosine similarity parity
    q_batch = [rng.uniform(-1.0, 1.0) for _ in range(64)]
    vecs_batch = [[rng.uniform(-1.0, 1.0) for _ in range(64)] for _ in range(10)] + [[], [1.0]]
    batch_res = batch_cosine_similarities(q_batch, vecs_batch)
    assert len(batch_res) == len(vecs_batch)
    for v, got in zip(vecs_batch, batch_res):
        assert got == pytest.approx(_pure_py_cosine(q_batch, v), abs=1e-6)


def _make_wav(samples_i16: list[int]) -> bytes:
    pcm = struct.pack(f"<{len(samples_i16)}h", *samples_i16)
    header = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF",
        36 + len(pcm),
        b"WAVE",
        b"fmt ",
        16,
        1,
        1,
        16000,
        32000,
        2,
        16,
        b"data",
        len(pcm),
    )
    return header + pcm


def test_normalize_pcm_wav_vectorized_matches_expected_behavior() -> None:
    # Quiet signal (peak ~ 0.018) -> amplified by up to 10x
    quiet = _make_wav([600, -600] * 32)
    out_quiet = WhistleService._normalize_pcm_wav(quiet)
    unpacked_quiet = struct.unpack("<64h", out_quiet[44:])
    assert max(abs(x) for x in unpacked_quiet) > 5000

    # Pure silence (peak < 0.005) -> unchanged
    silent = _make_wav([10, -10] * 32)
    assert WhistleService._normalize_pcm_wav(silent) == silent

    # Already loud (peak >= 0.35) -> unchanged
    loud = _make_wav([20000, -20000] * 32)
    assert WhistleService._normalize_pcm_wav(loud) == loud

    # Malformed bytes -> returned untouched
    assert WhistleService._normalize_pcm_wav(b"not-a-wav") == b"not-a-wav"


def test_pc_worker_ocr_and_capture_in_memory_paths(tmp_path: Path) -> None:
    from sunday_worker.vision.capture import ScreenCaptureManager
    from sunday_worker.vision.ocr import LocalOcrEngine

    # CaptureManager hashes PNG in memory and matches disk SHA-256
    mgr = ScreenCaptureManager(tmp_path / "staging")
    img = Image.new("RGB", (200, 120), color=(240, 240, 240))
    img_path = tmp_path / "sample.png"
    img.save(img_path, format="PNG")

    # Test injected callable path (resized path still works)
    seen_paths: list[str] = []

    def _fake_ocr(p: str):
        seen_paths.append(p)
        return ([[[[10, 10], [80, 10], [80, 30], [10, 30]], "SAVE", 0.95]], 0.01)

    engine = LocalOcrEngine(ocr_callable=_fake_ocr)
    items, full_text, _warnings = engine.run_ocr(
        img_path, screenshot_id="s1", captured_at="2026-12-20T00:00:00Z", max_dimension=100
    )
    assert len(items) == 1
    assert full_text == "SAVE"
    assert len(seen_paths) == 1
    assert mgr.captures_dir.is_dir()
    rec = mgr.register_existing_image(img_path)
    assert rec.image_sha256 == hashlib.sha256(img_path.read_bytes()).hexdigest()


def test_visual_ground_and_click_dry_run_and_prewarm_invalidation(monkeypatch: pytest.MonkeyPatch) -> None:
    # Seed prewarm cache and ensure _win32_click invalidates it
    with fast_actor._PREWARM_LOCK:
        fast_actor._PREWARM_CACHE = (999999999.0, {"hwnd": 123})
    fast_actor._invalidate_prewarm_screen_context()
    with fast_actor._PREWARM_LOCK:
        assert fast_actor._PREWARM_CACHE is None

    # Dry-run visual_ground_and_click never clicks
    clicks: list[tuple] = []
    monkeypatch.setattr(fast_actor, "_win32_click", lambda *a, **kw: clicks.append((a, kw)))
    monkeypatch.setattr(
        fast_actor,
        "_foreground_window_meta",
        lambda **_kw: {"hwnd": 42, "title": "Editor", "process_name": "code.exe", "screen_width": 1920, "screen_height": 1080, "cursor": [0, 0]},
    )
    monkeypatch.setattr(
        fast_actor,
        "_collect_foreground_uia_controls",
        lambda hwnd, limit=320: [{"name": "Save", "control_type": "Button", "center": [100, 200], "rect": [80, 185, 120, 215]}],
    )

    res = asyncio.run(fast_actor.visual_ground_and_click("Save", dry_run=True))
    assert res["handled_fast"] is True
    assert res["coords"] == [100, 200]
    assert clicks == []


def test_native_capture_frame_delta_and_disable_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    if sys.platform != "win32":
        pytest.skip("Windows-only native library")
    if not native_bridge.is_native_available():
        pytest.skip("sunday_native.dll not built in this environment")
    first = native_bridge.capture_frame_delta(0, 0, 128, 128, max_width=128, force_encode=True)
    assert first is not None
    assert first["ok"] is True
    assert first["changed"] is True
    assert first["backend"] in {"dxgi", "gdi"}
    assert len(first["jpeg_b64"]) > 64

    second = native_bridge.capture_frame_delta(
        0, 0, 128, 128, max_width=128, prev_dhash=int(first["dhash"]), timeout_ms=0, force_encode=False
    )
    assert second is not None
    assert second["ok"] is True
    if second["changed"] is False:
        assert second["jpeg_b64"] == ""

    monkeypatch.setenv("SUNDAY_DISABLE_NATIVE", "1")
    monkeypatch.setattr(native_bridge, "_LIB", None)
    monkeypatch.setattr(native_bridge, "_LOAD_ATTEMPTED", False)
    assert native_bridge.capture_frame_delta(0, 0, 64, 64) is None
