"""Tests for local efficiency, FLOPs, energy (Joules), TTFT/ITL, and IPW telemetry (Pillar 5)."""

from __future__ import annotations

import importlib

from fastapi.testclient import TestClient

from sunday.core.security import require_auth
from sunday.intelligence.telemetry import InferenceTelemetryProfiler, estimate_model_params_b


def test_efficiency_profiler_flops_joules_ipw_and_leaderboard() -> None:
    assert estimate_model_params_b("qwen3.5-9b:latest") == 9.0
    assert estimate_model_params_b("bonsai-2.5-27b") == 27.0
    assert estimate_model_params_b("qwen2.5:3b-fast") == 3.0

    prof = InferenceTelemetryProfiler()
    r1 = prof.record_inference(
        provider="ollama",
        model="qwen3.5-9b:latest",
        is_local=True,
        complexity_score=0.12,
        prompt_tokens=100,
        completion_tokens=50,
        ttft_ms=120.0,
        total_latency_ms=1000.0,
        power_watts=25.0,
    )
    # 2 * 9e9 * (100 + 50) = 2.7e12 FLOPs; 25W * 1.0s = 25.0 J; 50 / 25 = 2.0 tok/J
    assert r1.estimated_flops == 2.7e12
    assert r1.energy_joules == 25.0
    assert r1.ipw_tokens_per_joule == 2.0
    assert r1.tokens_per_sec == 50.0

    r2 = prof.record_inference(
        provider="grok",
        model="grok-3-mini",
        is_local=False,
        complexity_score=0.80,
        prompt_tokens=200,
        completion_tokens=40,
        ttft_ms=420.0,
        total_latency_ms=2000.0,
        power_watts=20.0,
        cost_usd=0.0012,
    )
    assert r2.energy_joules == 40.0

    summary = prof.get_efficiency_summary()
    assert summary["total_inferences"] == 2
    assert summary["local_offload_pct"] == 50.0
    assert summary["p50_ttft_ms"] == 120.0
    assert summary["p95_ttft_ms"] == 420.0
    assert summary["total_energy_joules"] == 65.0
    assert len(summary["leaderboard"]) == 2
    assert summary["leaderboard"][0]["provider"] == "ollama"


def test_efficiency_telemetry_rest_endpoints() -> None:
    app_mod = importlib.import_module("sunday.api.app")
    old = app_mod.app.dependency_overrides.get(require_auth)
    app_mod.app.dependency_overrides[require_auth] = lambda: {"sub": "tel-owner", "account_id": "tel-owner"}
    try:
        with TestClient(app_mod.app) as client:
            rec = client.post(
                "/system/telemetry/record",
                json={
                    "provider": "ollama",
                    "model": "qwen3.5-9b:latest",
                    "is_local": True,
                    "prompt_tokens": 120,
                    "completion_tokens": 60,
                    "ttft_ms": 150.0,
                    "total_latency_ms": 1200.0,
                    "power_watts": 30.0,
                },
            )
            assert rec.status_code == 200
            assert rec.json()["recorded"] is True

            eff = client.get("/system/telemetry/efficiency")
            assert eff.status_code == 200
            assert eff.json()["total_inferences"] >= 1
            assert eff.json()["avg_ipw_tokens_per_joule"] > 0

            surf = client.post(
                "/system/telemetry/surface",
                json={"surface": "mobile", "api_rtt_ms": 22.5, "sync_ms": 38.0, "push_delivery_pct": 99.0},
            )
            assert surf.status_code == 200
            assert surf.json()["recorded"] is True

            perf = client.get("/system/telemetry/performance")
            assert perf.status_code == 200
            perf_data = perf.json()
            for section in ("local_models", "orb", "desktop", "mobile"):
                assert section in perf_data
            assert len(perf_data["local_models"]["series"]) >= 1
            assert len(perf_data["orb"]["stage_bars"]) >= 3
            assert len(perf_data["desktop"]["series"]) >= 1
            assert len(perf_data["mobile"]["rings"]) == 3

            obs = client.get("/system/observability")
            assert obs.status_code == 200
            assert "efficiency" in obs.json()
    finally:
        if old is None:
            app_mod.app.dependency_overrides.pop(require_auth, None)
        else:
            app_mod.app.dependency_overrides[require_auth] = old


def test_empty_telemetry_snapshot_has_no_fake_defaults() -> None:
    prof = InferenceTelemetryProfiler()
    snap = prof.get_performance_snapshot()

    assert snap["orb"]["wake_latency_ms"] == 0.0
    assert snap["orb"]["stt_latency_ms"] == 0.0
    assert snap["orb"]["tts_latency_ms"] == 0.0
    assert snap["orb"]["barge_in_ms"] == 0.0
    assert all(b["latency_ms"] == 0.0 for b in snap["orb"]["stage_bars"])

    assert snap["mobile"]["paired_devices"] == 0
    assert snap["mobile"]["active_devices"] == 0
    assert snap["mobile"]["api_rtt_ms"] == 0.0
    assert snap["mobile"]["sync_latency_ms"] == 0.0
    assert snap["mobile"]["push_delivery_pct"] == 0.0
    assert snap["mobile"]["sync_health_pct"] == 0.0
    assert all(r["value"] == 0.0 for r in snap["mobile"]["rings"])
    assert all(b["ms"] == 0.0 for b in snap["mobile"]["latency_bars"])
