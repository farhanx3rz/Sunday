"""Reproducible Before-vs-After benchmark for Sunday's Skydive-like real-time computer-use pipeline."""
from __future__ import annotations

import asyncio
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from sunday import native_bridge
from sunday.desktop.fast_actor import capture_fast_screen_context
from sunday.desktop.live_session import LiveComputerUseSession
from sunday.desktop.take_back_guard import UserTakeBackGuard


def _stats(vals_ms: list[float]) -> dict[str, float]:
    return {
        "p50": round(statistics.median(vals_ms), 2),
        "mean": round(statistics.mean(vals_ms), 2),
        "min": round(min(vals_ms), 2),
        "max": round(max(vals_ms), 2),
        "fps": round(1000.0 / statistics.mean(vals_ms), 1) if statistics.mean(vals_ms) > 0 else 0.0,
    }


def bench_capture() -> None:
    print("=== 1. 1080p Screen Capture (15 frames) ===")
    # BEFORE: GDI BitBlt + forced JPEG every frame
    gdi_ts: list[float] = []
    gdi_bytes: list[int] = []
    for _ in range(15):
        t0 = time.perf_counter()
        c = native_bridge.capture_screen_fast(0, 0, 1920, 1080, max_width=1920, quality=85)
        gdi_ts.append((time.perf_counter() - t0) * 1000.0)
        gdi_bytes.append(len(c["jpeg_b64"]) if c else 0)
    print(f"BEFORE (capture_screen_fast GDI): {_stats(gdi_ts)} avg_b64_bytes={int(statistics.mean(gdi_bytes))}")

    # Warm DXGI once
    seed = native_bridge.capture_frame_delta(0, 0, 1920, 1080, max_width=1920, quality=85, force_encode=True)
    prev_dhash = int(seed["dhash"]) if seed else 0

    # AFTER (static screen skip): DXGI delta with prev_dhash
    dxgi_static_ts: list[float] = []
    dxgi_static_bytes: list[int] = []
    backends: set[str] = set()
    for _ in range(15):
        t0 = time.perf_counter()
        d = native_bridge.capture_frame_delta(
            0, 0, 1920, 1080, max_width=1920, quality=85, prev_dhash=prev_dhash, timeout_ms=0, force_encode=False
        )
        dxgi_static_ts.append((time.perf_counter() - t0) * 1000.0)
        if d:
            backends.add(str(d.get("backend")))
            dxgi_static_bytes.append(len(d.get("jpeg_b64") or ""))
            if d.get("dhash") is not None:
                prev_dhash = int(d["dhash"])
    print(f"AFTER  (capture_frame_delta static, backends={sorted(backends)}): {_stats(dxgi_static_ts)} avg_b64_bytes={int(statistics.mean(dxgi_static_bytes))}")

    # AFTER (forced encode): DXGI delta with force_encode=True
    dxgi_forced_ts: list[float] = []
    for _ in range(15):
        t0 = time.perf_counter()
        d = native_bridge.capture_frame_delta(
            0, 0, 1920, 1080, max_width=1920, quality=85, prev_dhash=None, timeout_ms=0, force_encode=True
        )
        dxgi_forced_ts.append((time.perf_counter() - t0) * 1000.0)
    print(f"AFTER  (capture_frame_delta forced encode): {_stats(dxgi_forced_ts)}")


def bench_context_vs_live_grounding() -> None:
    print("\n=== 2. Context Capture vs. Live Session Grounding ===")
    ctx_ts: list[float] = []
    for _ in range(5):
        t0 = time.perf_counter()
        capture_fast_screen_context(include_screenshot_b64=True, include_controls=True)
        ctx_ts.append((time.perf_counter() - t0) * 1000.0)
    print(f"BEFORE (full capture_fast_screen_context): {_stats(ctx_ts)}")

    # Live session dry-run grounding using real native UIA + DXGI delta
    live_ts: list[float] = []
    for _ in range(5):
        sess = LiveComputerUseSession(dry_run=True, allow_vlm=False, max_steps=1, frame_interval_ms=5)
        t0 = time.perf_counter()
        asyncio.run(_run_one(sess, "scroll down"))
        live_ts.append((time.perf_counter() - t0) * 1000.0)
    print(f"AFTER  (LiveComputerUseSession Tier-1 shortcut): {_stats(live_ts)}")


async def _run_one(sess: LiveComputerUseSession, cmd: str):
    await sess.start(cmd)
    return await sess._loop_task


def bench_steer_and_takeback() -> None:
    print("\n=== 3. Mid-Flight Steer & UserTakeBackGuard Abort (50 trials) ===")
    steer_ts: list[float] = []
    tb_ts: list[float] = []

    for _ in range(50):
        sess = LiveComputerUseSession(
            dry_run=True,
            frame_provider=lambda _p: {"ok": True, "changed": False, "dhash": 1, "jpeg_b64": ""},
            take_back_guard=UserTakeBackGuard(),
        )
        res = sess.steer("click Next", interrupt=True)
        steer_ts.append(float(res["steer_elapsed_ms"]))

        guard = UserTakeBackGuard(deviation_threshold_px=18.0)
        guard._live_cursor_pos = lambda: (500, 500)  # type: ignore[method-assign]
        guard._live_escape_pressed = lambda: False  # type: ignore[method-assign]
        guard.begin_session(expected_pos=(100, 100))
        t0 = time.perf_counter()
        tripped = guard.check_interrupted()
        tb_ts.append((time.perf_counter() - t0) * 1000.0)
        assert tripped is True

    print(f"steer() latency: {_stats(steer_ts)}")
    print(f"UserTakeBackGuard.check_interrupted() latency: {_stats(tb_ts)}")


if __name__ == "__main__":
    bench_capture()
    bench_context_vs_live_grounding()
    bench_steer_and_takeback()
