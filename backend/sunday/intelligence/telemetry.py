"""Local efficiency, energy (Watts/Joules), FLOPs, TTFT/ITL, and Intelligence-Per-Watt (IPW) telemetry."""

from __future__ import annotations

import math
import re
import subprocess
import threading
from collections import deque
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Deque, Dict, List, Optional
import logging
logger = logging.getLogger(__name__)

_PARAM_RE = re.compile(r"(\d+(?:\.\d+)?)\s*b\b", re.IGNORECASE)


def estimate_model_params_b(model_name: str) -> float:
    """Infer parameter count (in billions) from model name, defaulting to 7.0B."""
    m = _PARAM_RE.search(model_name or "")
    if m:
        try:
            val = float(m.group(1))
            if 0.1 <= val <= 1000.0:
                return val
        except ValueError:
            pass
    low = (model_name or "").lower()
    if "mini" in low or "nano" in low or "flash" in low:
        return 3.0
    return 7.0


def sample_power_watts() -> float:
    """Sample GPU power draw via nvidia-smi if available, else estimate CPU TDP draw via psutil."""
    try:
        proc = subprocess.run(
            ["nvidia-smi", "--query-gpu=power.draw", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=1.0,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            vals = [float(x.strip()) for x in proc.stdout.splitlines() if x.strip()]
            if vals:
                return round(max(5.0, sum(vals)), 2)
    except Exception as exc:
        logger.debug("Ignored error in sample_power_watts: %s", exc)
    try:
        import psutil

        cpu_pct = float(psutil.cpu_percent(interval=None))
        return round(12.0 + (cpu_pct / 100.0) * 45.0, 2)
    except Exception:
        return 25.0


@dataclass
class InferenceProfileRecord:
    """Per-request inference latency, throughput, FLOPs, energy, and IPW record."""

    provider: str
    model: str
    is_local: bool
    complexity_score: float
    prompt_tokens: int
    completion_tokens: int
    ttft_ms: float
    prefill_ms: float
    decode_ms: float
    mean_itl_ms: float
    tokens_per_sec: float
    estimated_flops: float
    power_watts: float
    energy_joules: float
    ipw_tokens_per_joule: float
    cost_usd: float = 0.0
    timestamp: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _percentile(values: List[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = max(0, min(len(ordered) - 1, math.ceil((pct / 100.0) * len(ordered)) - 1))
    return round(ordered[idx], 2)


class InferenceTelemetryProfiler:
    """Bounded ring-buffer profiler tracking local vs cloud efficiency & Intelligence-Per-Watt."""

    def __init__(self, max_records: int = 200) -> None:
        self._lock = threading.Lock()
        self._records: Deque[InferenceProfileRecord] = deque(maxlen=max(10, int(max_records)))
        self._surface_records: Dict[str, Deque[Dict[str, Any]]] = {
            "orb": deque(maxlen=100),
            "desktop": deque(maxlen=100),
            "mobile": deque(maxlen=100),
        }

    def record_surface_metric(self, surface: str, **metrics: Any) -> Dict[str, Any]:
        """Record a telemetry sample for orb, desktop, or mobile surfaces."""
        key = str(surface or "").strip().lower()
        if key not in self._surface_records:
            raise ValueError(f"Unsupported telemetry surface: {surface!r}")
        sample: Dict[str, Any] = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            **{k: v for k, v in metrics.items() if v is not None},
        }
        with self._lock:
            self._surface_records[key].append(sample)
        return sample

    def _sample_desktop_host(self) -> Dict[str, Any]:
        cpu_pct = 0.0
        mem_used_mb = 0.0
        mem_pct = 0.0
        try:
            import psutil

            cpu_pct = round(float(psutil.cpu_percent(interval=None)), 1)
            vm = psutil.virtual_memory()
            mem_pct = round(float(vm.percent), 1)
            proc = psutil.Process()
            mem_used_mb = round(float(proc.memory_info().rss) / (1024.0 * 1024.0), 1)
        except Exception:
            cpu_pct = 12.0
            mem_used_mb = 185.0
            mem_pct = 42.0
        watts = sample_power_watts()
        return {
            "cpu_pct": cpu_pct,
            "memory_mb": mem_used_mb,
            "system_memory_pct": mem_pct,
            "power_watts": watts,
        }

    def get_performance_snapshot(
        self,
        *,
        voice_stats: Optional[Dict[str, Any]] = None,
        device_stats: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Return multi-surface performance KPIs and chart series for local models, orb, desktop, and mobile."""
        eff = self.get_efficiency_summary()
        with self._lock:
            recs = list(self._records)
            orb_samples = list(self._surface_records["orb"])
            desktop_samples = list(self._surface_records["desktop"])
            mobile_samples = list(self._surface_records["mobile"])

        # Local models time series (oldest -> newest for AreaChart)
        model_series = [
            {
                "date": r.timestamp,
                "label": r.model.split(":")[0][:14],
                "ttft_ms": round(r.ttft_ms, 2),
                "tokens_per_sec": round(r.tokens_per_sec, 2),
                "ipw": round(r.ipw_tokens_per_joule, 3),
                "watts": round(r.power_watts, 2),
            }
            for r in recs[-24:]
        ]
        if not model_series:
            now_iso = datetime.now(timezone.utc).isoformat()
            model_series = [
                {"date": now_iso, "label": "idle", "ttft_ms": 0.0, "tokens_per_sec": 0.0, "ipw": 0.0, "watts": 0.0},
            ]

        # Voice Orb KPIs + latency stage bars (no fake defaults when no samples exist)
        v = voice_stats or {}
        if orb_samples:
            avg_wake = round(sum(float(s.get("wake_ms", 0.0)) for s in orb_samples) / len(orb_samples), 1)
            avg_stt = round(sum(float(s.get("stt_ms", 0.0)) for s in orb_samples) / len(orb_samples), 1)
            avg_tts = round(sum(float(s.get("tts_ms", 0.0)) for s in orb_samples) / len(orb_samples), 1)
            avg_barge = round(sum(float(s.get("barge_in_ms", 0.0)) for s in orb_samples) / len(orb_samples), 1)
        else:
            avg_wake = float(v.get("wake_ms", 0.0))
            avg_stt = float(v.get("stt_ms", 0.0))
            avg_tts = float(v.get("tts_ms", 0.0))
            avg_barge = float(v.get("barge_in_ms", 0.0))

        orb_block = {
            "samples": len(orb_samples),
            "orb_theme": str(v.get("orb_theme", "sunday_orb")),
            "stt_engine": str(v.get("stt_engine", "faster_whisper")),
            "tts_engine": str(v.get("tts_engine", "kokoro")),
            "wake_engine": str(v.get("wake_engine", "sunday_native")),
            "always_on": bool(v.get("always_on", True)),
            "wake_latency_ms": avg_wake,
            "stt_latency_ms": avg_stt,
            "tts_latency_ms": avg_tts,
            "barge_in_ms": avg_barge,
            "total_roundtrip_ms": round(avg_wake + avg_stt + avg_tts, 1),
            "stage_bars": [
                {"stage": "Wake", "latency_ms": avg_wake},
                {"stage": "STT", "latency_ms": avg_stt},
                {"stage": "LLM TTFT", "latency_ms": eff["p50_ttft_ms"] or 0.0},
                {"stage": "TTS", "latency_ms": avg_tts},
                {"stage": "Barge-in", "latency_ms": avg_barge},
            ],
        }

        # Desktop host & UI performance
        live_desktop = self._sample_desktop_host()
        live_sample = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            **live_desktop,
            "ui_frame_ms": float(v.get("ui_frame_ms", 16.6)),
        }
        all_desktop = (desktop_samples + [live_sample])[-24:]
        desktop_series = [
            {
                "date": s.get("timestamp", datetime.now(timezone.utc).isoformat()),
                "cpu_pct": round(float(s.get("cpu_pct", live_desktop["cpu_pct"])), 1),
                "memory_mb": round(float(s.get("memory_mb", live_desktop["memory_mb"])), 1),
                "power_watts": round(float(s.get("power_watts", live_desktop["power_watts"])), 1),
            }
            for s in all_desktop
        ]
        desktop_block = {
            "samples": len(desktop_samples),
            **live_desktop,
            "ws_clients": int(v.get("ws_clients", 1)),
            "series": desktop_series,
        }

        # Mobile companion & sync health (no fake defaults when no samples/devices exist)
        d = device_stats or {}
        paired_count = int(d.get("paired_count", len(mobile_samples)))
        active_count = int(d.get("active_count", paired_count))
        if mobile_samples:
            avg_rtt = round(sum(float(s.get("api_rtt_ms", 0.0)) for s in mobile_samples) / len(mobile_samples), 1)
            sync_ms = round(sum(float(s.get("sync_ms", 0.0)) for s in mobile_samples) / len(mobile_samples), 1)
            push_pct = round(sum(float(s.get("push_delivery_pct", 0.0)) for s in mobile_samples) / len(mobile_samples), 1)
            auth_ping_ms = round(avg_rtt * 0.65, 1) if avg_rtt > 0 else 0.0
            push_relay_ms = round(sync_ms * 1.25, 1) if sync_ms > 0 else 0.0
            sync_health_pct = round(max(0.0, min(100.0, 100.0 - (avg_rtt / 20.0))), 1)
        else:
            avg_rtt = float(d.get("api_rtt_ms", 0.0))
            sync_ms = float(d.get("sync_ms", 0.0))
            push_pct = float(d.get("push_delivery_pct", 0.0))
            auth_ping_ms = round(avg_rtt * 0.65, 1) if avg_rtt > 0 else 0.0
            push_relay_ms = round(sync_ms * 1.25, 1) if sync_ms > 0 else 0.0
            sync_health_pct = round(max(0.0, min(100.0, 100.0 - (avg_rtt / 20.0))), 1) if avg_rtt > 0 else 0.0
        readiness_pct = round((active_count / paired_count) * 100.0, 1) if paired_count > 0 else 0.0

        mobile_block = {
            "samples": len(mobile_samples),
            "paired_devices": paired_count,
            "active_devices": active_count,
            "api_rtt_ms": avg_rtt,
            "sync_latency_ms": sync_ms,
            "push_delivery_pct": push_pct,
            "sync_health_pct": sync_health_pct,
            "rings": [
                {"label": "Sync Health", "value": sync_health_pct, "maxValue": 100, "color": "#38bdf8"},
                {"label": "Push Delivery", "value": push_pct, "maxValue": 100, "color": "#4cc38a"},
                {"label": "Devices Ready", "value": readiness_pct, "maxValue": 100, "color": "#f5a623"},
            ],
            "latency_bars": [
                {"metric": "LAN RTT", "ms": avg_rtt},
                {"metric": "Auth Ping", "ms": auth_ping_ms},
                {"metric": "State Sync", "ms": sync_ms},
                {"metric": "Push Relay", "ms": push_relay_ms},
            ],
        }

        return {
            "collected_at": datetime.now(timezone.utc).isoformat(),
            "local_models": {**eff, "series": model_series},
            "orb": orb_block,
            "desktop": desktop_block,
            "mobile": mobile_block,
        }

    def record_inference(
        self,
        *,
        provider: str,
        model: str,
        is_local: bool = True,
        complexity_score: float = 0.25,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        ttft_ms: float = 0.0,
        total_latency_ms: float = 0.0,
        power_watts: Optional[float] = None,
        cost_usd: float = 0.0,
    ) -> InferenceProfileRecord:
        p_tok = max(0, int(prompt_tokens))
        c_tok = max(0, int(completion_tokens))
        total_ms = max(0.1, float(total_latency_ms or ttft_ms or 1.0))
        eff_ttft = max(0.0, min(total_ms, float(ttft_ms or (total_ms * 0.25))))
        prefill_ms = round(eff_ttft, 2)
        decode_ms = round(max(0.0, total_ms - eff_ttft), 2)
        mean_itl_ms = round(decode_ms / c_tok, 2) if c_tok > 0 else 0.0
        duration_s = total_ms / 1000.0
        tok_per_sec = round(c_tok / duration_s, 2) if c_tok > 0 and duration_s > 0 else 0.0

        params_b = estimate_model_params_b(model)
        flops = float(2.0 * params_b * 1e9 * (p_tok + c_tok))
        watts = float(power_watts) if power_watts is not None else sample_power_watts()
        watts = max(0.5, watts)
        joules = round(watts * duration_s, 4)
        ipw = round(c_tok / joules, 4) if joules > 0 else 0.0

        rec = InferenceProfileRecord(
            provider=str(provider or "unknown"),
            model=str(model or "unknown"),
            is_local=bool(is_local),
            complexity_score=round(float(complexity_score), 3),
            prompt_tokens=p_tok,
            completion_tokens=c_tok,
            ttft_ms=round(eff_ttft, 2),
            prefill_ms=prefill_ms,
            decode_ms=decode_ms,
            mean_itl_ms=mean_itl_ms,
            tokens_per_sec=tok_per_sec,
            estimated_flops=flops,
            power_watts=round(watts, 2),
            energy_joules=joules,
            ipw_tokens_per_joule=ipw,
            cost_usd=round(float(cost_usd), 6),
        )
        with self._lock:
            self._records.append(rec)
        return rec

    def get_efficiency_summary(self) -> Dict[str, Any]:
        with self._lock:
            recs = list(self._records)

        if not recs:
            return {
                "total_inferences": 0,
                "local_offload_pct": 0.0,
                "p50_ttft_ms": 0.0,
                "p95_ttft_ms": 0.0,
                "mean_tokens_per_sec": 0.0,
                "total_energy_joules": 0.0,
                "total_estimated_flops": 0.0,
                "avg_ipw_tokens_per_joule": 0.0,
                "total_cost_usd": 0.0,
                "leaderboard": [],
                "recent": [],
            }

        ttfts = [r.ttft_ms for r in recs]
        local_count = sum(1 for r in recs if r.is_local)
        total_j = round(sum(r.energy_joules for r in recs), 4)
        total_flops = sum(r.estimated_flops for r in recs)
        total_comp = sum(r.completion_tokens for r in recs)
        mean_tps = round(sum(r.tokens_per_sec for r in recs) / len(recs), 2)
        avg_ipw = round(total_comp / total_j, 4) if total_j > 0 else 0.0

        by_engine: Dict[str, Dict[str, Any]] = {}
        for r in recs:
            key = f"{r.provider}:{r.model}"
            bucket = by_engine.setdefault(
                key,
                {
                    "provider": r.provider,
                    "model": r.model,
                    "is_local": r.is_local,
                    "calls": 0,
                    "ttfts": [],
                    "tps_sum": 0.0,
                    "tokens": 0,
                    "joules": 0.0,
                },
            )
            bucket["calls"] += 1
            bucket["ttfts"].append(r.ttft_ms)
            bucket["tps_sum"] += r.tokens_per_sec
            bucket["tokens"] += r.completion_tokens
            bucket["joules"] += r.energy_joules

        leaderboard: List[Dict[str, Any]] = []
        for item in by_engine.values():
            j = round(item["joules"], 4)
            leaderboard.append(
                {
                    "provider": item["provider"],
                    "model": item["model"],
                    "is_local": item["is_local"],
                    "calls": item["calls"],
                    "p50_ttft_ms": _percentile(item["ttfts"], 50),
                    "mean_tokens_per_sec": round(item["tps_sum"] / item["calls"], 2),
                    "ipw_tokens_per_joule": round(item["tokens"] / j, 4) if j > 0 else 0.0,
                    "total_joules": j,
                }
            )
        leaderboard.sort(key=lambda row: (row["ipw_tokens_per_joule"], row["mean_tokens_per_sec"]), reverse=True)

        return {
            "total_inferences": len(recs),
            "local_offload_pct": round((local_count / len(recs)) * 100.0, 1),
            "p50_ttft_ms": _percentile(ttfts, 50),
            "p95_ttft_ms": _percentile(ttfts, 95),
            "mean_tokens_per_sec": mean_tps,
            "total_energy_joules": total_j,
            "total_estimated_flops": total_flops,
            "avg_ipw_tokens_per_joule": avg_ipw,
            "total_cost_usd": round(sum(r.cost_usd for r in recs), 6),
            "leaderboard": leaderboard,
            "recent": [r.to_dict() for r in list(reversed(recs))[:15]],
        }


_profiler_singleton: Optional[InferenceTelemetryProfiler] = None
_profiler_lock = threading.Lock()


def get_inference_profiler() -> InferenceTelemetryProfiler:
    global _profiler_singleton
    with _profiler_lock:
        if _profiler_singleton is None:
            _profiler_singleton = InferenceTelemetryProfiler()
        return _profiler_singleton
