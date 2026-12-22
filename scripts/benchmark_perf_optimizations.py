"""Benchmark Sunday's voice, screen perception, UIA, and memory hot paths.

Run before and after optimizations to measure real latency deltas.
"""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import random
import statistics
import struct
import subprocess
import sys
import time
from typing import Any, Callable, Dict, List

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend"
WORKER_DIR = REPO_ROOT / "apps" / "pc-worker"
for p in (str(BACKEND_DIR), str(WORKER_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)


def _median_ms(fn: Callable[[], Any], *, runs: int = 5, warmup: int = 1) -> float:
    for _ in range(warmup):
        fn()
    samples: List[float] = []
    for _ in range(runs):
        t0 = time.perf_counter()
        fn()
        samples.append((time.perf_counter() - t0) * 1000.0)
    return round(statistics.median(samples), 2)


def _make_quiet_wav(duration_s: float = 5.0, sample_rate: int = 16000) -> bytes:
    n = int(duration_s * sample_rate)
    pcm = struct.pack("<h", 600) * n
    header = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF",
        36 + len(pcm),
        b"WAVE",
        b"fmt ",
        16,
        1,
        1,
        sample_rate,
        sample_rate * 2,
        2,
        16,
        b"data",
        len(pcm),
    )
    return header + pcm


def run_benchmarks() -> Dict[str, Any]:
    results: Dict[str, Any] = {
        "native_disabled": os.environ.get("SUNDAY_DISABLE_NATIVE", "0") == "1",
    }

    # 1. Memory cosine similarity + pairwise dedup (120 x 1536)
    from sunday.memory.retrieval import _cosine_similarity_with_norm, batch_cosine_similarities, cosine_similarity

    rng = random.Random(42)
    q = [rng.random() for _ in range(1536)]
    q_norm = math.sqrt(sum(a * a for a in q))
    vecs = [[rng.random() for _ in range(1536)] for _ in range(120)]

    def _bench_mem() -> None:
        _ = [_cosine_similarity_with_norm(q, q_norm, v) for v in vecs]
        for i in range(30):
            for j in range(min(i, 10)):
                cosine_similarity(vecs[i], vecs[j])

    results["memory_cosine_120x1536_with_dedup_ms"] = _median_ms(_bench_mem, runs=7, warmup=1)
    results["memory_batch_cosine_120x1536_ms"] = _median_ms(
        lambda: batch_cosine_similarities(q, vecs), runs=7, warmup=1
    )

    # 2. Voice PCM WAV normalization (5s 16kHz mono)
    from sunday.voice.whistle import WhistleService

    wav_5s = _make_quiet_wav(5.0)
    results["voice_normalize_pcm_wav_5s_ms"] = _median_ms(
        lambda: WhistleService._normalize_pcm_wav(wav_5s), runs=7, warmup=1
    )

    # 3. Desktop UIA & Screen Capture
    from sunday.desktop import fast_actor

    meta = fast_actor._foreground_window_meta(include_windows=False)
    hwnd = int(meta.get("hwnd") or 0)

    t0 = time.perf_counter()
    tabs_cold = fast_actor._collect_window_tabs(hwnd) if hwnd else []
    results["uia_collect_tabs_cold_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
    results["uia_collect_tabs_warm_ms"] = _median_ms(
        lambda: fast_actor._collect_window_tabs(hwnd) if hwnd else [], runs=5, warmup=1
    )
    results["uia_tabs_count"] = len(tabs_cold)

    t0 = time.perf_counter()
    ctrls_warm = fast_actor._collect_foreground_uia_controls(hwnd) if hwnd else []
    results["uia_collect_controls_cold_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
    results["uia_collect_controls_warm_ms"] = _median_ms(
        lambda: fast_actor._collect_foreground_uia_controls(hwnd) if hwnd else [], runs=5, warmup=1
    )
    results["uia_controls_count"] = len(ctrls_warm)

    results["capture_screen_no_uia_ms"] = _median_ms(
        lambda: fast_actor.capture_fast_screen_context(include_screenshot_b64=True, include_controls=False),
        runs=5,
        warmup=1,
    )
    results["capture_screen_with_uia_ms"] = _median_ms(
        lambda: fast_actor.capture_fast_screen_context(include_screenshot_b64=True, include_controls=True),
        runs=5,
        warmup=1,
    )

    ctx_sample = fast_actor.capture_fast_screen_context(include_screenshot_b64=True, include_controls=False)
    shot_b64 = ctx_sample.get("screenshot_b64") or ""
    img_w = int(ctx_sample.get("image_width") or 1920)
    img_h = int(ctx_sample.get("image_height") or 1080)
    results["inline_dhash_present"] = ctx_sample.get("dhash") is not None

    results["quick_dhash_from_b64_ms"] = _median_ms(
        lambda: fast_actor._quick_dhash(shot_b64), runs=7, warmup=1
    )

    # 4. Screen OCR cold & warm (clearing OCR cache between runs)
    fast_actor._OCR_ITEMS_CACHE.clear()
    t0 = time.perf_counter()
    ocr_items = fast_actor.extract_screen_ocr_items(shot_b64, img_w, img_h)
    results["screen_ocr_cold_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
    results["screen_ocr_items_count"] = len(ocr_items)

    def _bench_ocr_warm() -> None:
        fast_actor._OCR_ITEMS_CACHE.clear()
        fast_actor.extract_screen_ocr_items(shot_b64, img_w, img_h)

    results["screen_ocr_warm_ms"] = _median_ms(_bench_ocr_warm, runs=3, warmup=0)

    # 5. Start menu app indexing (cold)
    t0 = time.perf_counter()
    apps = fast_actor._index_windows_start_apps(force=True)
    results["index_start_apps_cold_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
    results["start_apps_count"] = len(apps)

    # 6. Fast voice commands (dry_run)
    voice_cmds = [
        "open brave",
        "search rust performance",
        "switch to second tab",
        "click save",
    ]
    results["fast_voice_commands_dry_run_ms"] = _median_ms(
        lambda: [fast_actor.execute_fast_screen_command(c, dry_run=True) for c in voice_cmds],
        runs=7,
        warmup=1,
    )

    # 7. Fresh subprocess import sunday.api.app
    env = os.environ.copy()
    env["PYTHONPATH"] = f"{BACKEND_DIR}{os.pathsep}{WORKER_DIR}"
    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            "import time; t0=time.perf_counter(); import sunday.api.app; print(round((time.perf_counter()-t0)*1000.0, 2))",
        ],
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
    )
    try:
        results["import_sunday_api_app_ms"] = float(proc.stdout.strip().splitlines()[-1])
    except Exception:
        results["import_sunday_api_app_ms"] = -1.0

    return results


def main() -> int:
    data = run_benchmarks()
    out_path = os.environ.get("SUNDAY_BENCH_OUT", "").strip()
    if out_path:
        Path(out_path).parent.mkdir(parents=True, exist_ok=True)
        Path(out_path).write_text(json.dumps(data, indent=2), encoding="utf-8")
    print(json.dumps(data, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
