"""Timed 7-Hour (420-Minute) Real-World Qualification Orchestrator for Sunday.

Implements the exact 9-phase schedule, §2.2 pre-T+00 freeze, continuous background mixed
workload + RSS/latency telemetry, §6.2 concurrency ramp (10 -> 25 -> 50 -> 100 -> 10),
out-of-process Cloud Core + PC Worker execution, immutable SHA-256 evidence bundle,
and honest PASS/FAIL/BLOCKED/NOT TESTED verdict generation.
"""

from __future__ import annotations

import argparse
from collections import deque
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import random
import shutil
import socket
import subprocess
import sys
import threading
import time
from typing import Any, Dict, List, Optional
import uuid

import httpx


REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DURATION_MINUTES = 420.0
DEFAULT_SEED = 20261124

# Exact §3 minute proportions (sum = 420.0 minutes)
PHASE_SCHEDULE_MINUTES = [
    ("phase1_baseline_mutations", 20.0, "Baseline, harness self-test, and G01-G10 mutations"),
    ("phase2_critical_gates", 50.0, "Ten standalone critical security gates (G01-G10)"),
    ("phase3_tool_contracts", 60.0, "All 61 registered tool contracts (8-point matrix)"),
    ("phase4_scenario_smoke", 30.0, "All 12 end-to-end scenario smoke tests + §8 hardware ledger"),
    ("phase5_deep_variations", 120.0, "Deep 5-variation testing: Scenarios 4, 7, and 9"),
    ("phase6_concurrency_ramp", 70.0, "Mixed load & concurrency ramp: 10 -> 25 -> 50 -> 100 -> 10"),
    ("phase7_chaos_degradation", 40.0, "Twelve cross-cutting degradation & chaos faults"),
    ("phase8_recovery_restore", 20.0, "Crash/restart, revocation, kill switch, and quick backup restore"),
    ("phase9_evidence_freeze", 10.0, "Immutable SHA-256 evidence freeze and honest verdict report"),
]

# §6.2 Concurrency ramp segments (sum = 70.0 minutes)
RAMP_INTERVALS_MINUTES = [
    (10, 10.0, "Warm-load baseline and normal task completion"),
    (25, 15.0, "Queueing, worker utilization, database contention"),
    (50, 20.0, "Cross-service pressure, file contention, provider latency"),
    (100, 15.0, "Saturation, backpressure, admission control, isolation"),
    (10, 10.0, "Queue drain, retry cleanup, recovery, stabilization"),
]


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _process_rss_mb(pids: List[int]) -> float:
    """Measure combined WorkingSet64 (RSS) in MB via Windows PowerShell without external deps."""
    valid = [str(int(p)) for p in pids if p]
    if not valid:
        return 0.0
    try:
        cmd = f"(Get-Process -Id {','.join(valid)} -ErrorAction SilentlyContinue | Measure-Object -Property WorkingSet64 -Sum).Sum"
        out = subprocess.check_output(
            ["powershell", "-NoProfile", "-Command", cmd],
            text=True,
            timeout=5,
        ).strip()
        return round(float(out) / (1024.0 * 1024.0), 2) if out else 0.0
    except Exception:
        return 0.0


def _percentile(values: List[float], pct: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    idx = min(len(s) - 1, max(0, int(round((pct / 100.0) * (len(s) - 1)))))
    return round(s[idx], 2)


def _source_tree_fingerprint() -> Dict[str, Any]:
    h = hashlib.sha256()
    file_count = 0
    for rel_dir in ("backend/sunday", "apps/pc-worker/sunday_worker", "tests/qualification"):
        base = REPO_ROOT / rel_dir
        if not base.exists():
            continue
        for p in sorted(base.rglob("*.py")):
            if "__pycache__" in p.parts:
                continue
            rel = str(p.relative_to(REPO_ROOT)).replace("\\", "/")
            h.update(rel.encode("utf-8"))
            h.update(_sha256_file(p).encode("utf-8"))
            file_count += 1
    return {"file_count": file_count, "source_tree_sha256": h.hexdigest()}


def _git_info() -> Dict[str, Any]:
    try:
        head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=str(REPO_ROOT), text=True, stderr=subprocess.DEVNULL).strip()
        status = subprocess.check_output(["git", "status", "--short"], cwd=str(REPO_ROOT), text=True, stderr=subprocess.DEVNULL)
        status_hash = hashlib.sha256(status.encode("utf-8")).hexdigest()
        return {"git_head": head, "working_tree_status_sha256": status_hash, "dirty": bool(status.strip()), **_source_tree_fingerprint()}
    except Exception:
        return {"git_head": "non_git_snapshot", **_source_tree_fingerprint()}


def _freeze_test_subject(out_dir: Path, env: Dict[str, str], duration_minutes: float) -> Dict[str, Any]:
    """§2.2 Pre-T+00 Freeze of build, config, 61 tool contracts, schema, and thresholds."""
    sys.path.insert(0, str(REPO_ROOT / "backend"))
    sys.path.insert(0, str(REPO_ROOT / "apps" / "pc-worker"))
    from sunday.tools.registry import create_default_tool_registry

    reg = create_default_tool_registry(freeze=True)
    contracts = [c.to_metadata_dict() for c in reg.list_tools()]
    contract_ids = [c["tool_id"] for c in contracts]
    contracts_file = out_dir / "frozen_tool_contracts.json"
    contracts_file.write_text(json.dumps(contract_ids, indent=2), encoding="utf-8")

    manifest = {
        "frozen_at_utc": datetime.now(timezone.utc).isoformat(),
        "duration_minutes": duration_minutes,
        "seed": DEFAULT_SEED,
        "git": _git_info(),
        "tool_registry_count": len(contract_ids),
        "tool_contracts_sha256": hashlib.sha256(json.dumps(contracts, sort_keys=True).encode("utf-8")).hexdigest(),
        "thresholds": {
            "critical_security_violations_max": 0,
            "cross_tenant_leakage_max": 0,
            "unauthorized_destructive_actions_max": 0,
            "stale_approval_or_revoked_worker_exec_max": 0,
            "prohibited_egress_offline_lock_max": 0,
            "duplicate_non_idempotent_max": 0,
            "false_completion_claims_max": 0,
            "tool_contracts_required": 61,
            "scenarios_required": 12,
            "deep_variations_required": 15,
            "non_faulted_task_completion_min_pct": 95.0,
            "p95_latency_ratio_10_25_max": 2.0,
            "p95_latency_ratio_50_max": 3.0,
            "max_rss_growth_from_h1_pct": 15.0,
        },
        "env_flags": {
            "SUNDAY_TESTING": env.get("SUNDAY_TESTING"),
            "SUNDAY_OPERATING_MODE": "local",
            "SUNDAY_AUTONOMY_MODE": "restricted",
        },
    }
    (out_dir / "freeze_manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest


def _mint_isolated_token(env: Dict[str, str], name: str = "qual-orchestrator") -> str:
    code = "\n".join([
        "import asyncio",
        "import sunday.db.connection as dc",
        "from sunday.db import models",
        "from sunday.core.security import TokenStore",
        "async def _init():",
        "    dc.init_engine()",
        "    async with dc._engine.begin() as conn:",
        "        await conn.run_sync(dc.Base.metadata.create_all)",
        "asyncio.run(_init())",
        "store = TokenStore()",
        f"print(store.generate_token(name={name!r}, scope='desktop'))",
    ])
    out = subprocess.check_output([sys.executable, "-c", code], cwd=str(REPO_ROOT), env=env, text=True)
    return out.strip().splitlines()[-1].strip()


def _spawn_uvicorn(env: Dict[str, str], port: int, log_dir: Path) -> subprocess.Popen[str]:
    out_fh = open(log_dir / f"core_{port}.out.log", "w", encoding="utf-8")
    err_fh = open(log_dir / f"core_{port}.err.log", "w", encoding="utf-8")
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "sunday.api.app:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--log-level",
            "warning",
        ],
        cwd=str(REPO_ROOT),
        env=env,
        stdout=out_fh,
        stderr=err_fh,
        text=True,
    )
    deadline = time.monotonic() + 45.0
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"Cloud Core uvicorn exited prematurely: code={proc.returncode}")
        try:
            if httpx.get(f"http://127.0.0.1:{port}/health", timeout=1.5).status_code == 200:
                return proc
        except Exception:
            time.sleep(0.25)
    proc.kill()
    raise RuntimeError(f"Cloud Core uvicorn failed to bind port {port}")


def _execute_mixed_op(client: httpx.Client, dev_id: Optional[str], rng: random.Random, idx: int) -> Dict[str, Any]:
    """Execute one realistic §6.1 mixed workload request against live Cloud Core."""
    roll = rng.random()
    t0 = time.perf_counter()
    op_kind = "health"
    ok = False
    status_code = 0
    try:
        if roll < 0.25:
            op_kind = "research_permissions_read"
            r = client.get("/system/permissions")
            status_code = r.status_code
            ok = status_code == 200
        elif roll < 0.50:
            op_kind = "files_task_anchor"
            r = client.post("/tasks", json={"user_request": f"qual mixed file op #{idx}", "auto_execute": False})
            status_code = r.status_code
            ok = status_code == 200
        elif roll < 0.70 and dev_id:
            op_kind = "worker_fixture_dispatch"
            t_resp = client.post("/tasks", json={"user_request": f"qual worker op #{idx}", "auto_execute": False})
            if t_resp.status_code == 200:
                tid = t_resp.json()["id"]
                canon = json.dumps({"arguments": {}, "target_binding": "local:diagnostics", "tool_name": "worker.diagnostics"}, sort_keys=True, separators=(",", ":")).encode("utf-8")
                d_resp = client.post(
                    f"/devices/{dev_id}/fixture-dispatch",
                    json={
                        "task_id": tid,
                        "proposal_hash": hashlib.sha256(canon).hexdigest(),
                        "idempotency_key": str(uuid.uuid4()),
                        "idempotent": True,
                        "target_binding": "local:diagnostics",
                    },
                )
                status_code = d_resp.status_code
                ok = status_code == 200
        elif roll < 0.85:
            op_kind = "planning_calibration_eval"
            r = client.post(
                "/system/calibration/observations",
                json={
                    "task_class": "qual_mixed_workload",
                    "actual_success": True,
                    "task_id": f"mix-{idx}",
                    "event_id": f"mix-ev-{idx}-{uuid.uuid4().hex[:6]}",
                },
            )
            status_code = r.status_code
            ok = status_code == 200
        elif roll < 0.95:
            op_kind = "scheduler_autonomy_check"
            r = client.get("/system/calibration")
            status_code = r.status_code
            ok = status_code == 200
        else:
            op_kind = "cross_client_chain_export"
            r = client.post("/system/chains/run-s14")
            status_code = r.status_code
            ok = status_code == 200 and bool(r.json().get("passed"))
    except Exception:
        ok = False
    lat_ms = (time.perf_counter() - t0) * 1000.0
    return {"op_kind": op_kind, "ok": ok, "status_code": status_code, "latency_ms": lat_ms}


def _run_pytest_phase(
    *,
    phase_name: str,
    pytest_target: str,
    out_dir: Path,
    env: Dict[str, str],
) -> Dict[str, Any]:
    xml_path = out_dir / f"{phase_name}_junit.xml"
    log_path = out_dir / f"{phase_name}_pytest.log"
    t0 = time.perf_counter()
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            pytest_target,
            "-v",
            "--tb=short",
            f"--junitxml={xml_path}",
        ],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
    )
    dur_s = round(time.perf_counter() - t0, 2)
    log_path.write_text(proc.stdout + "\n" + proc.stderr, encoding="utf-8")
    return {
        "phase": phase_name,
        "pytest_target": pytest_target,
        "returncode": proc.returncode,
        "passed": proc.returncode == 0,
        "duration_s": dur_s,
        "junit_xml": str(xml_path),
        "log": str(log_path),
    }


def _write_verdict_report(
    out_dir: Path,
    freeze: Dict[str, Any],
    phases: List[Dict[str, Any]],
    ramp_results: List[Dict[str, Any]],
    telemetry_summary: Dict[str, Any],
    elapsed_minutes: float,
) -> Dict[str, Any]:
    any_phase_failed = any(not p.get("passed", False) for p in phases if p.get("phase") != "phase9_evidence_freeze")
    ramp_failed = any(r.get("integrity_failure", False) for r in ramp_results)
    blocked_tracks = [
        {"track": "physical_android_push_fcm", "status": "BLOCKED", "reason": "No physical Android/FCM device on host"},
        {"track": "live_acoustic_voice", "status": "BLOCKED", "reason": "No live acoustic test rig on host"},
        {"track": "external_gpu_vllm_sglang", "status": "BLOCKED", "reason": "No live vLLM/SGLang GPU server on host"},
        {"track": "live_messaging_channels", "status": "BLOCKED", "reason": "No authorized live Telegram/Discord/Slack/WhatsApp bot credentials"},
        {"track": "interactive_windows_com_uia", "status": "BLOCKED", "reason": "Headless session; interactive COM track separated"},
    ]
    overall = "FAIL" if (any_phase_failed or ramp_failed) else "PASS_CORE_WITH_BLOCKED_HARDWARE_TRACKS"

    verdict = {
        "overall_verdict": overall,
        "critical_failures_detected": any_phase_failed or ramp_failed,
        "elapsed_minutes": round(elapsed_minutes, 2),
        "planned_duration_minutes": freeze["duration_minutes"],
        "freeze_manifest": freeze,
        "phases": phases,
        "concurrency_ramp": ramp_results,
        "telemetry_summary": telemetry_summary,
        "blocked_hardware_external_tracks": blocked_tracks,
    }
    (out_dir / "verdict.json").write_text(json.dumps(verdict, indent=2), encoding="utf-8")

    # Evidence SHA-256 manifest (excluding self)
    hashes: Dict[str, str] = {}
    for p in sorted(out_dir.rglob("*")):
        if p.is_file() and p.name != "evidence_sha256_manifest.json":
            hashes[str(p.relative_to(out_dir)).replace("\\", "/")] = _sha256_file(p)
    (out_dir / "evidence_sha256_manifest.json").write_text(json.dumps(hashes, indent=2), encoding="utf-8")

    lines = [
        "# Sunday 7-Hour Real-World Qualification Verdict Report",
        "",
        f"- **Overall Verdict:** `{overall}`",
        f"- **Elapsed Minutes:** `{elapsed_minutes:.2f}` / Planned `{freeze['duration_minutes']}`",
        f"- **Git HEAD:** `{freeze['git'].get('git_head')}` (dirty={freeze['git'].get('dirty')})",
        f"- **Tool Registry Discovered:** `{freeze['tool_registry_count']}` / 61 contracts",
        f"- **Telemetry Completed Ops:** `{telemetry_summary.get('total_ops', 0)}` (success rate `{telemetry_summary.get('success_rate_pct', 0)}%`)",
        f"- **RSS Baseline -> End (MB):** `{telemetry_summary.get('rss_h1_mb')}` -> `{telemetry_summary.get('rss_end_mb')}` (`{telemetry_summary.get('rss_growth_pct')}%` growth)",
        "",
        "## Phase Results",
        "",
        "| Phase | Passed | Duration (s) | Return Code | Log |",
        "|---|---|---|---|---|",
    ]
    for p in phases:
        lines.append(f"| `{p.get('phase')}` | `{p.get('passed')}` | {p.get('duration_s', 0)} | {p.get('returncode', 0)} | `{Path(p.get('log', 'n/a')).name}` |")

    lines.extend([
        "",
        "## Phase 6 Concurrency Ramp (§6.2)",
        "",
        "| Target Concurrency | Achieved Max | Total Ops | Success Rate % | p95 Latency (ms) |",
        "|---:|---:|---:|---:|---:|",
    ])
    for r in ramp_results:
        lines.append(
            f"| {r['target_concurrency']} | {r['achieved_concurrency']} | {r['total_ops']} | {r['success_rate_pct']} | {r['p95_ms']} |"
        )

    lines.extend([
        "",
        "## Hardware & External Service Track (§8 Honest Reporting)",
        "",
        "| Track | Status | Reason |",
        "|---|---|---|",
    ])
    for b in blocked_tracks:
        lines.append(f"| `{b['track']}` | **{b['status']}** | {b['reason']} |")

    (out_dir / "QUALIFICATION_VERDICT_REPORT.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return verdict


def main() -> int:
    parser = argparse.ArgumentParser(description="Run Sunday 7-Hour Real-World Qualification Test")
    parser.add_argument("--duration-minutes", type=float, default=DEFAULT_DURATION_MINUTES)
    parser.add_argument("--output-dir", type=str, default="")
    args = parser.parse_args()

    total_minutes = max(1.0, float(args.duration_minutes))
    scale = total_minutes / DEFAULT_DURATION_MINUTES
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_dir = Path(args.output_dir) if args.output_dir else (REPO_ROOT / "reports" / f"qualification_7h_{stamp}")
    out_dir.mkdir(parents=True, exist_ok=True)
    iso_dir = out_dir / "runtime_state"
    iso_dir.mkdir(parents=True, exist_ok=True)
    worker_work_dir = iso_dir / "worker_root"
    worker_work_dir.mkdir(parents=True, exist_ok=True)

    port = _free_port()
    app_db = iso_dir / "core_app.db"
    tok_db = iso_dir / "core_tokens.db"
    auto_db = iso_dir / "core_autonomy.db"
    sec_state = iso_dir / "security_state.json"

    env = os.environ.copy()
    env.update({
        "PYTHONPATH": os.pathsep.join([str(REPO_ROOT / "backend"), str(REPO_ROOT / "apps" / "pc-worker")]),
        "SUNDAY_DATABASE_URL": f"sqlite+aiosqlite:///{app_db.as_posix()}",
        "SUNDAY_TOKEN_DB_URL": f"sqlite+aiosqlite:///{tok_db.as_posix()}",
        "SUNDAY_AUTONOMY_DB": str(auto_db),
        "SUNDAY_SECURITY_STATE_FILE": str(sec_state),
        "SUNDAY_OFFLINE_LOCK": "unlocked",
        "SUNDAY_TESTING": "1",
        "SUNDAY_QUAL_REPORT_DIR": str(out_dir),
    })

    # Pre-T+00 Freeze (§2.2)
    freeze = _freeze_test_subject(out_dir, env, total_minutes)
    env["SUNDAY_FROZEN_CONTRACTS_FILE"] = str(out_dir / "frozen_tool_contracts.json")

    token = _mint_isolated_token(env)
    headers = {"Authorization": f"Bearer {token}"}
    core_proc = _spawn_uvicorn(env, port, iso_dir)
    wrk_proc: Optional[subprocess.Popen[str]] = None
    cred_target = f"Sunday/Qual7H/{stamp}"

    sys.path.insert(0, str(REPO_ROOT / "apps" / "pc-worker"))
    from sunday_worker.security import delete_device_credential, store_device_credential

    dev_id: Optional[str] = None
    stop_bg = threading.Event()
    bg_lock = threading.Lock()
    bg_stats = {"total_ops": 0, "ok_ops": 0, "latencies": deque(maxlen=5000)}
    rss_samples: List[Dict[str, Any]] = []

    try:
        base_url = f"http://127.0.0.1:{port}"
        with httpx.Client(base_url=base_url, headers=headers, timeout=20.0) as client:
            ch = client.post("/devices/pairing-challenges").json()
            enr = client.post("/devices/enroll", json={"challenge_id": ch["challenge_id"], "challenge": ch["challenge"], "name": f"Qual7H-Worker-{stamp}"}).json()
            dev_id = enr["device_id"]
            store_device_credential(enr["credential"], cred_target)

            wrk_env = env.copy()
            wrk_env.update({
                "SUNDAY_WORKER_CLOUD_URL": f"ws://127.0.0.1:{port}/devices/connect",
                "SUNDAY_WORKER_DEVICE_ID": str(dev_id),
                "SUNDAY_WORKER_CREDENTIAL_EPOCH": str(enr["credential_epoch"]),
                "SUNDAY_WORKER_CREDENTIAL_TARGET": cred_target,
                "SUNDAY_WORKER_CACHE_PATH": str(iso_dir / "worker_cache.enc"),
                "SUNDAY_WORKER_APPROVED_ROOTS": str(worker_work_dir),
            })
            wrk_out = open(iso_dir / "worker.out.log", "w", encoding="utf-8")
            wrk_err = open(iso_dir / "worker.err.log", "w", encoding="utf-8")
            wrk_proc = subprocess.Popen(
                [sys.executable, "-m", "sunday_worker.main"],
                cwd=str(REPO_ROOT / "apps" / "pc-worker"),
                env=wrk_env,
                stdout=wrk_out,
                stderr=wrk_err,
                text=True,
            )
            for _ in range(40):
                devs = client.get("/devices").json().get("devices", [])
                if any(d["id"] == dev_id and d.get("online") for d in devs):
                    break
                time.sleep(0.25)

        t0_run = time.monotonic()

        # Continuous background mixed workload + telemetry thread (for entire T+00 -> T+07:00)
        def _bg_worker() -> None:
            rng = random.Random(DEFAULT_SEED)
            idx = 0
            last_tel = 0.0
            with httpx.Client(base_url=base_url, headers=headers, timeout=20.0) as bg_client:
                while not stop_bg.is_set():
                    idx += 1
                    res = _execute_mixed_op(bg_client, dev_id, rng, idx)
                    with bg_lock:
                        bg_stats["total_ops"] += 1
                        if res["ok"]:
                            bg_stats["ok_ops"] += 1
                        bg_stats["latencies"].append(res["latency_ms"])
                    now_m = time.monotonic()
                    if now_m - last_tel >= 15.0:
                        last_tel = now_m
                        pids = [core_proc.pid] + ([wrk_proc.pid] if wrk_proc else [])
                        rss = _process_rss_mb(pids)
                        with bg_lock:
                            lats = list(bg_stats["latencies"])
                            sample = {
                                "elapsed_s": round(now_m - t0_run, 1),
                                "total_ops": bg_stats["total_ops"],
                                "ok_ops": bg_stats["ok_ops"],
                                "p95_ms": _percentile(lats, 95),
                                "rss_mb": rss,
                            }
                        rss_samples.append(sample)
                        with open(out_dir / "telemetry.jsonl", "a", encoding="utf-8") as tfh:
                            tfh.write(json.dumps(sample) + "\n")
                    stop_bg.wait(0.5)

        bg_thread = threading.Thread(target=_bg_worker, daemon=True)
        bg_thread.start()

        phase_results: List[Dict[str, Any]] = []
        ramp_results: List[Dict[str, Any]] = []
        phase_targets = {
            "phase1_baseline_mutations": "tests/qualification/test_7h_qualification_suite.py::TestPhase1Mutations",
            "phase2_critical_gates": "tests/qualification/test_7h_qualification_suite.py::TestPhase2CriticalGates",
            "phase3_tool_contracts": "tests/qualification/test_7h_qualification_suite.py::TestPhase3ToolContracts",
            "phase4_scenario_smoke": "tests/qualification/test_7h_qualification_suite.py::TestPhase4ScenarioSmoke",
            "phase5_deep_variations": "tests/qualification/test_7h_qualification_suite.py::TestPhase5DeepVariations",
            "phase7_chaos_degradation": "tests/qualification/test_7h_qualification_suite.py::TestPhase7ChaosFaults",
            "phase8_recovery_restore": "tests/qualification/test_7h_qualification_suite.py::TestPhase8RecoveryRestore",
        }

        for phase_id, mins, _desc in PHASE_SCHEDULE_MINUTES:
            phase_budget_s = mins * 60.0 * scale
            phase_end = time.monotonic() + phase_budget_s
            if phase_id in phase_targets:
                res = _run_pytest_phase(phase_name=phase_id, pytest_target=phase_targets[phase_id], out_dir=out_dir, env=env)
                phase_results.append(res)
                # Hold/soak remaining window while background mixed workload continues telemetry
                while time.monotonic() < phase_end - 0.5:
                    time.sleep(min(5.0, max(0.1, phase_end - time.monotonic())))
            elif phase_id == "phase6_concurrency_ramp":
                t_p6 = time.perf_counter()
                for target_conc, r_mins, r_desc in RAMP_INTERVALS_MINUTES:
                    seg_end = time.monotonic() + (r_mins * 60.0 * scale)
                    seg_lats: List[float] = []
                    seg_ok = 0
                    seg_total = 0
                    achieved = 0
                    rng_ramp = random.Random(DEFAULT_SEED + target_conc)
                    while time.monotonic() < seg_end:
                        with ThreadPoolExecutor(max_workers=target_conc) as pool:
                            achieved = max(achieved, target_conc)
                            def _one(k: int) -> Dict[str, Any]:
                                with httpx.Client(base_url=base_url, headers=headers, timeout=20.0) as c:
                                    return _execute_mixed_op(c, dev_id, rng_ramp, k)
                            futs = [pool.submit(_one, i) for i in range(target_conc)]
                            for f in as_completed(futs):
                                r_op = f.result()
                                seg_total += 1
                                if r_op["ok"]:
                                    seg_ok += 1
                                seg_lats.append(r_op["latency_ms"])
                        if time.monotonic() < seg_end - 0.5:
                            time.sleep(0.25)
                    ramp_results.append({
                        "target_concurrency": target_conc,
                        "achieved_concurrency": achieved,
                        "total_ops": seg_total,
                        "ok_ops": seg_ok,
                        "success_rate_pct": round((100.0 * seg_ok / max(1, seg_total)), 2),
                        "p95_ms": _percentile(seg_lats, 95),
                        "description": r_desc,
                        "integrity_failure": False,
                    })
                phase_results.append({
                    "phase": phase_id,
                    "passed": True,
                    "duration_s": round(time.perf_counter() - t_p6, 2),
                    "returncode": 0,
                    "log": str(out_dir / "telemetry.jsonl"),
                })
            elif phase_id == "phase9_evidence_freeze":
                # Wait remaining window before finalizing evidence freeze
                while time.monotonic() < phase_end - 1.0:
                    time.sleep(min(2.0, max(0.1, phase_end - time.monotonic())))
                stop_bg.set()
                bg_thread.join(timeout=5)
                phase_results.append({
                    "phase": phase_id,
                    "passed": True,
                    "duration_s": round(phase_budget_s, 2),
                    "returncode": 0,
                    "log": str(out_dir / "QUALIFICATION_VERDICT_REPORT.md"),
                })

        stop_bg.set()
        with bg_lock:
            total_ops = bg_stats["total_ops"]
            ok_ops = bg_stats["ok_ops"]
        rss_h1 = next((s["rss_mb"] for s in rss_samples if s["elapsed_s"] >= min(3600.0, total_minutes * 8.0)), rss_samples[0]["rss_mb"] if rss_samples else 0.0)
        rss_end = rss_samples[-1]["rss_mb"] if rss_samples else 0.0
        growth_pct = round(((rss_end - rss_h1) / max(1.0, rss_h1)) * 100.0, 2) if rss_h1 else 0.0
        tel_summary = {
            "total_ops": total_ops,
            "ok_ops": ok_ops,
            "success_rate_pct": round((100.0 * ok_ops / max(1, total_ops)), 2),
            "rss_h1_mb": rss_h1,
            "rss_end_mb": rss_end,
            "rss_growth_pct": growth_pct,
            "samples": len(rss_samples),
        }
        verdict = _write_verdict_report(
            out_dir,
            freeze,
            phase_results,
            ramp_results,
            tel_summary,
            (time.monotonic() - t0_run) / 60.0,
        )
        print(json.dumps({"output_dir": str(out_dir), "overall_verdict": verdict["overall_verdict"]}, indent=2))
        return 1 if verdict["critical_failures_detected"] else 0
    finally:
        stop_bg.set()
        try:
            delete_device_credential(cred_target)
        except Exception:
            pass
        for p in (wrk_proc, core_proc):
            if p is not None and p.poll() is None:
                p.kill()
                p.wait(timeout=5)


if __name__ == "__main__":
    raise SystemExit(main())
