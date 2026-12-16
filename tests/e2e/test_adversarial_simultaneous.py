"""Adversarial Simultaneous Feature Test Suite (parametrized per-scenario)."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import contextlib
import hashlib
import importlib
import json
import os
from pathlib import Path
import random
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from typing import Any, Dict
import uuid

import httpx
import pytest
import uvicorn

import sunday.autonomy.calibration as cal_mod
import sunday.autonomy.execution_chain as ec_mod
import sunday.autonomy.shadow_mode as sh_mod
import sunday.autonomy.trust_ledger as tl_mod
from types import SimpleNamespace
from sunday.autonomy.execution_chain import verify_chain_export
from sunday.core.security import require_auth, verify_token


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.fixture(scope="module")
def live_http_server(tmp_path_factory: pytest.TempPathFactory):
    tmp_dir = tmp_path_factory.mktemp("adv_live")
    db_file = tmp_dir / "autonomy_adv.db"
    prev_allow_outcomes = os.environ.get("SUNDAY_ALLOW_CLIENT_AUTONOMY_OUTCOMES")
    prev_autonomy_db = os.environ.get("SUNDAY_AUTONOMY_DB")
    os.environ["SUNDAY_AUTONOMY_DB"] = str(db_file)
    os.environ["SUNDAY_ALLOW_CLIENT_AUTONOMY_OUTCOMES"] = "1"
    tl_mod._ledger_singleton = None
    ec_mod._chain_singleton = None
    cal_mod._comp_singleton = None
    sh_mod._shadow_singleton = None

    app_mod = importlib.import_module("sunday.api.app")
    fastapi_app = app_mod.app
    stub = lambda: SimpleNamespace(name="adv-user", sub="adv-user", account_id="acc-adv", scope="desktop")
    fastapi_app.dependency_overrides[require_auth] = stub
    fastapi_app.dependency_overrides[verify_token] = stub

    port = _free_port()
    config = uvicorn.Config(fastapi_app, host="127.0.0.1", port=port, log_level="error")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    base_url = f"http://127.0.0.1:{port}"
    for _ in range(40):
        try:
            r = httpx.get(f"{base_url}/health", timeout=1.0)
            if r.status_code == 200:
                break
        except Exception:
            time.sleep(0.1)

    yield {"base_url": base_url, "db_path": db_file, "work_dir": tmp_dir}

    server.should_exit = True
    thread.join(timeout=5)
    fastapi_app.dependency_overrides.pop(require_auth, None)
    fastapi_app.dependency_overrides.pop(verify_token, None)
    if prev_allow_outcomes is None:
        os.environ.pop("SUNDAY_ALLOW_CLIENT_AUTONOMY_OUTCOMES", None)
    else:
        os.environ["SUNDAY_ALLOW_CLIENT_AUTONOMY_OUTCOMES"] = prev_allow_outcomes
    if prev_autonomy_db is None:
        os.environ.pop("SUNDAY_AUTONOMY_DB", None)
    else:
        os.environ["SUNDAY_AUTONOMY_DB"] = prev_autonomy_db
    try:
        from sunday.core.network_policy import network_policy
        from sunday.core.windows_firewall import SocketInterceptor
        from sunday.intelligence.modes import OfflineLock

        SocketInterceptor.set_active(False)
        network_policy.state_store.save(OfflineLock.UNLOCKED, reason="adv_cleanup")
    except Exception:
        pass


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _mint_isolated_token(env: Dict[str, str], name: str = "adv-subproc-user") -> str:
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
    out = subprocess.check_output(
        [sys.executable, "-c", code],
        cwd=str(_repo_root()),
        env=env,
        text=True,
    )
    return out.strip().splitlines()[-1].strip()


def _spawn_uvicorn(env: Dict[str, str], port: int, log_dir: Path) -> subprocess.Popen[str]:
    out_log = log_dir / f"uvicorn_{port}.out.log"
    err_log = log_dir / f"uvicorn_{port}.err.log"
    out_fh = open(out_log, "w", encoding="utf-8")
    err_fh = open(err_log, "w", encoding="utf-8")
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
        cwd=str(_repo_root()),
        env=env,
        stdout=out_fh,
        stderr=err_fh,
        text=True,
    )
    base_url = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + 30.0
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            out_fh.close()
            err_fh.close()
            err_txt = err_log.read_text(encoding="utf-8", errors="replace")[-1200:]
            raise RuntimeError(f"uvicorn exited prematurely ({proc.returncode}): {err_txt}")
        try:
            r = httpx.get(f"{base_url}/health", timeout=1.0)
            if r.status_code == 200:
                out_fh.close()
                err_fh.close()
                return proc
        except Exception:
            time.sleep(0.2)
    proc.kill()
    out_fh.close()
    err_fh.close()
    err_txt = err_log.read_text(encoding="utf-8", errors="replace")[-1200:]
    raise RuntimeError(f"uvicorn failed to become healthy on port {port}: {err_txt}")


@pytest.mark.e2e
@pytest.mark.parametrize(
    "scenario_id",
    ["1.1", "1.2", "1.3", "1.4", "2.1", "2.2", "3.1", "3.2", "4.1", "4.2", "5.1", "5.2"],
)
def test_adversarial_scenario(live_http_server: Dict[str, Any], scenario_id: str, tmp_path: Path) -> None:
    base = live_http_server["base_url"]
    db_path = Path(live_http_server["db_path"])
    work_dir = Path(live_http_server["work_dir"])

    with httpx.Client(base_url=base, timeout=15.0) as client:
        if scenario_id == "1.1":
            client.post("/system/autonomy/reset?category=files_mutation&level=1")
            for i in range(10):
                if i < 3:
                    client.post(
                        "/system/autonomy/outcomes",
                        json={"category": "files_mutation", "verification_passed": True, "tool_id": "files.move", "task_id": f"rej-{i}", "approval_outcome": "rejected"},
                    )
                client.post(
                    "/system/autonomy/outcomes",
                    json={"category": "files_mutation", "verification_passed": True, "tool_id": "files.move", "task_id": f"retry-{i}", "approval_outcome": "approved"},
                )
            dash = client.get("/system/autonomy").json()
            card = next(c for c in dash["cards"] if c["category"] == "files_mutation")
            assert card.get("rejection_count", 0) >= 3
            assert card["level"] < 2

        elif scenario_id == "1.2":
            sub_dir = tmp_path / "sigkill_durability"
            sub_dir.mkdir(parents=True, exist_ok=True)
            app_db = sub_dir / "app.db"
            tok_db = sub_dir / "tokens.db"
            auto_db = sub_dir / "autonomy.db"
            port = _free_port()
            env = os.environ.copy()
            env.update({
                "PYTHONPATH": os.pathsep.join([str(_repo_root() / "backend"), str(_repo_root() / "apps" / "pc-worker")]),
                "SUNDAY_DATABASE_URL": f"sqlite+aiosqlite:///{app_db.as_posix()}",
                "SUNDAY_TOKEN_DB_URL": f"sqlite+aiosqlite:///{tok_db.as_posix()}",
                "SUNDAY_AUTONOMY_DB": str(auto_db),
            })
            token = _mint_isolated_token(env)
            headers = {"Authorization": f"Bearer {token}"}
            proc1 = _spawn_uvicorn(env, port, sub_dir)
            proc2 = None
            try:
                sub_base = f"http://127.0.0.1:{port}"
                with httpx.Client(base_url=sub_base, headers=headers, timeout=15.0) as c_sub:
                    r_rst = c_sub.post("/system/autonomy/reset?category=browser_actions&level=1")
                    assert r_rst.status_code == 200
                    r_out = c_sub.post(
                        "/system/autonomy/outcomes",
                        json={
                            "category": "browser_actions",
                            "verification_passed": False,
                            "tool_id": "browser.click",
                            "task_id": "sigkill-1-2",
                            "consequential": True,
                        },
                    )
                    assert r_out.status_code == 200
                    demoted_level = int(r_out.json()["level"])
                    assert demoted_level == 0
                # Abruptly kill the child uvicorn server
                proc1.kill()
                proc1.wait(timeout=10)
                proc2 = _spawn_uvicorn(env, port, sub_dir)
                with httpx.Client(base_url=sub_base, headers=headers, timeout=15.0) as c_after:
                    dash = c_after.get("/system/autonomy").json()
                    lvl = next(c["level"] for c in dash["cards"] if c["category"] == "browser_actions")
                    ver = c_after.get("/system/autonomy/ledger/verify").json()
                    assert lvl == demoted_level == 0
                    assert ver["valid"] is True
            finally:
                for p in (proc1, proc2):
                    if p is not None and p.poll() is None:
                        p.kill()
                        p.wait(timeout=5)

        elif scenario_id == "1.3":
            conn = sqlite3.connect(str(db_path))
            orig_payload = conn.execute("SELECT payload_json FROM autonomy_ledger WHERE seq = 1").fetchone()[0]
            conn.execute("UPDATE autonomy_ledger SET payload_json = '{\"tampered\":true}' WHERE seq = 1")
            conn.commit()
            try:
                r_tamper = client.get("/system/autonomy")
                assert r_tamper.status_code == 409
                assert r_tamper.json()["detail"]["error"] == "LEDGER_TAMPER_DETECTED"
            finally:
                conn.execute("UPDATE autonomy_ledger SET payload_json = ? WHERE seq = 1", (orig_payload,))
                conn.commit()
                conn.close()

        elif scenario_id == "1.4":
            client.post("/system/autonomy/reset?category=desktop_control&level=1")
            for i in range(10):
                client.post(
                    "/system/autonomy/outcomes",
                    json={"category": "desktop_control", "verification_passed": True, "tool_id": "desktop.click", "task_id": f"grad-{i}"},
                )
            with ThreadPoolExecutor(max_workers=2) as pool:
                f1 = pool.submit(lambda: httpx.post(f"{base}/system/autonomy/graduate?category=desktop_control", timeout=10.0).json())
                f2 = pool.submit(lambda: httpx.post(f"{base}/system/autonomy/graduate?category=desktop_control", timeout=10.0).json())
                g1, g2 = f1.result(), f2.result()
            assert g1["level"] == 2 and g2["level"] == 2

        elif scenario_id == "2.1":
            # 1) Negative production-mode test: hooks MUST remain inert unless SUNDAY_TESTING=1
            import sunday_worker.main as wm

            prod_dir = tmp_path / "prod_hook_check"
            prod_dir.mkdir(parents=True, exist_ok=True)
            prod_marker_1 = prod_dir / "prod_fail_once.marker"
            prod_marker_2 = prod_dir / "prod_after_send.marker"
            prod_marker_1.write_text("do_not_consume", encoding="utf-8")
            prod_marker_2.write_text("do_not_consume", encoding="utf-8")
            old_testing = os.environ.pop("SUNDAY_TESTING", None)
            old_m1 = os.environ.get("SUNDAY_INJECT_UPLOAD_FAIL_ONCE")
            old_m2 = os.environ.get("SUNDAY_INJECT_UPLOAD_FAIL_AFTER_SEND_ONCE")
            os.environ["SUNDAY_INJECT_UPLOAD_FAIL_ONCE"] = str(prod_marker_1)
            os.environ["SUNDAY_INJECT_UPLOAD_FAIL_AFTER_SEND_ONCE"] = str(prod_marker_2)
            try:
                assert wm._maybe_inject_upload_failure_once() is False
                assert wm._maybe_inject_upload_fail_after_send_once() is False
                assert prod_marker_1.exists() and prod_marker_2.exists()
            finally:
                if old_testing is not None:
                    os.environ["SUNDAY_TESTING"] = old_testing
                if old_m1 is None:
                    os.environ.pop("SUNDAY_INJECT_UPLOAD_FAIL_ONCE", None)
                else:
                    os.environ["SUNDAY_INJECT_UPLOAD_FAIL_ONCE"] = old_m1
                if old_m2 is None:
                    os.environ.pop("SUNDAY_INJECT_UPLOAD_FAIL_AFTER_SEND_ONCE", None)
                else:
                    os.environ["SUNDAY_INJECT_UPLOAD_FAIL_AFTER_SEND_ONCE"] = old_m2

            # 2) Positive out-of-process worker test with SUNDAY_TESTING=1
            if sys.platform != "win32":
                pytest.skip("Windows Credential Manager worker test")
            from sunday_worker.security import delete_device_credential, store_device_credential

            sub_dir = tmp_path / "worker_2_1"
            sub_dir.mkdir(parents=True, exist_ok=True)
            app_db = sub_dir / "app.db"
            tok_db = sub_dir / "tokens.db"
            auto_db = sub_dir / "autonomy.db"
            cache_path = sub_dir / "worker_cache.enc"
            m_before = sub_dir / "fail_before.marker"
            m_after = sub_dir / "fail_after.marker"
            port = _free_port()
            cred_target = f"Sunday/Adv21/{uuid.uuid4()}"

            srv_env = os.environ.copy()
            srv_env.update({
                "PYTHONPATH": os.pathsep.join([str(_repo_root() / "backend"), str(_repo_root() / "apps" / "pc-worker")]),
                "SUNDAY_DATABASE_URL": f"sqlite+aiosqlite:///{app_db.as_posix()}",
                "SUNDAY_TOKEN_DB_URL": f"sqlite+aiosqlite:///{tok_db.as_posix()}",
                "SUNDAY_AUTONOMY_DB": str(auto_db),
                "SUNDAY_OFFLINE_LOCK": "unlocked",
            })
            token = _mint_isolated_token(srv_env)
            headers = {"Authorization": f"Bearer {token}"}
            srv_proc = _spawn_uvicorn(srv_env, port, sub_dir)
            wrk_proc = None
            try:
                sub_base = f"http://127.0.0.1:{port}"
                with httpx.Client(base_url=sub_base, headers=headers, timeout=15.0) as c_sub:
                    ch = c_sub.post("/devices/pairing-challenges").json()
                    enr = c_sub.post(
                        "/devices/enroll",
                        json={"challenge_id": ch["challenge_id"], "challenge": ch["challenge"], "name": "Adv21-Worker"},
                    ).json()
                    dev_id = enr["device_id"]
                    store_device_credential(enr["credential"], cred_target)

                    wrk_env = srv_env.copy()
                    wrk_env.update({
                        "SUNDAY_WORKER_CLOUD_URL": f"ws://127.0.0.1:{port}/devices/connect",
                        "SUNDAY_WORKER_DEVICE_ID": str(dev_id),
                        "SUNDAY_WORKER_CREDENTIAL_EPOCH": str(enr["credential_epoch"]),
                        "SUNDAY_WORKER_CREDENTIAL_TARGET": cred_target,
                        "SUNDAY_WORKER_CACHE_PATH": str(cache_path),
                        "SUNDAY_WORKER_APPROVED_ROOTS": str(sub_dir),
                        "SUNDAY_TESTING": "1",
                        "SUNDAY_INJECT_UPLOAD_FAIL_ONCE": str(m_before),
                        "SUNDAY_INJECT_UPLOAD_FAIL_AFTER_SEND_ONCE": str(m_after),
                    })
                    wrk_proc = subprocess.Popen(
                        [sys.executable, "-m", "sunday_worker.main"],
                        cwd=str(_repo_root() / "apps" / "pc-worker"),
                        env=wrk_env,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        text=True,
                    )
                    assert wrk_proc.pid != os.getpid()

                    # Wait until device shows online in /devices
                    online = False
                    for _ in range(40):
                        devs = c_sub.get("/devices").json().get("devices", [])
                        if any(d["id"] == dev_id and d.get("online") for d in devs):
                            online = True
                            break
                        time.sleep(0.25)
                    assert online, "Out-of-process worker did not connect"

                    # Helper to create real Task row and fixture dispatch
                    canon = json.dumps(
                        {"arguments": {}, "target_binding": "local:diagnostics", "tool_name": "worker.diagnostics"},
                        sort_keys=True,
                        separators=(",", ":"),
                    ).encode("utf-8")
                    prop_hash = hashlib.sha256(canon).hexdigest()

                    # Pass 1: fail BEFORE upload -> worker reconnects & retries from encrypted cache
                    m_before.write_text("fail_once", encoding="utf-8")
                    t1 = c_sub.post("/tasks", json={"user_request": "2.1 pre-upload retry anchor", "auto_execute": False}).json()
                    c_sub.post(
                        f"/devices/{dev_id}/fixture-dispatch",
                        json={
                            "task_id": t1["id"],
                            "proposal_hash": prop_hash,
                            "idempotency_key": str(uuid.uuid4()),
                            "idempotent": True,
                            "target_binding": "local:diagnostics",
                        },
                    ).raise_for_status()
                    chain1: Dict[str, Any] = {}
                    for _ in range(30):
                        r_ch = c_sub.get(f"/system/chains/{t1['id']}/export")
                        if r_ch.status_code == 200 and not m_before.exists():
                            s1 = r_ch.json()["export"]["surfaces_present"]
                            if "pc_worker_execute" in s1:
                                chain1 = r_ch.json()
                                break
                        time.sleep(0.25)
                    assert not m_before.exists()
                    surfaces1 = chain1["export"]["surfaces_present"]
                    assert surfaces1.count("mobile_submit") == 1
                    assert surfaces1.count("cloud_dispatch") == 1
                    assert surfaces1.count("pc_worker_execute") == 1
                    assert chain1["verification"]["chain_valid"] is True

                    # Pass 2: fail AFTER send -> duplicate wire frame deduplicated to 1 pc_worker_execute + >=1 upload_retry
                    m_after.write_text("fail_after_once", encoding="utf-8")
                    t2 = c_sub.post("/tasks", json={"user_request": "2.1 post-send dup anchor", "auto_execute": False}).json()
                    c_sub.post(
                        f"/devices/{dev_id}/fixture-dispatch",
                        json={
                            "task_id": t2["id"],
                            "proposal_hash": prop_hash,
                            "idempotency_key": str(uuid.uuid4()),
                            "idempotent": True,
                            "target_binding": "local:diagnostics",
                        },
                    ).raise_for_status()
                    chain2: Dict[str, Any] = {}
                    for _ in range(30):
                        r_ch2 = c_sub.get(f"/system/chains/{t2['id']}/export")
                        if r_ch2.status_code == 200 and not m_after.exists():
                            s2 = r_ch2.json()["export"]["surfaces_present"]
                            if "upload_retry" in s2:
                                chain2 = r_ch2.json()
                                break
                        time.sleep(0.25)
                    assert not m_after.exists()
                    surfaces2 = chain2["export"]["surfaces_present"]
                    assert surfaces2.count("mobile_submit") == 1
                    assert surfaces2.count("cloud_dispatch") == 1
                    assert surfaces2.count("pc_worker_execute") == 1
                    assert surfaces2.count("upload_retry") >= 1
                    assert chain2["verification"]["chain_valid"] is True
            finally:
                delete_device_credential(cred_target)
                for p in (wrk_proc, srv_proc):
                    if p is not None and p.poll() is None:
                        p.kill()
                        p.wait(timeout=5)

        elif scenario_id == "2.2":
            r_s14 = client.post("/system/chains/run-s14")
            assert r_s14.status_code == 200
            tid = r_s14.json()["task_id"]
            r_exp = client.get(f"/system/chains/{tid}/export")
            assert r_exp.status_code == 200
            exp_doc = r_exp.json()["export"]
            ver = r_exp.json()["verification"]
            assert ver["valid"] is True
            assert ver["all_six_surfaces_verified"] is True
            assert ver["required_surface_count"] == 6
            assert "success" in ver
            # Reject inconsistent surface metadata
            bad_doc = dict(exp_doc)
            bad_doc["required_surface_count"] = 4
            bad_ver = verify_chain_export(bad_doc)
            assert bad_ver["valid"] is False
            assert "inconsistent_required_surface_count" in bad_ver["errors"]

        elif scenario_id == "3.1":
            r_cal = client.get("/system/calibration")
            assert r_cal.status_code == 200
            body = r_cal.json()
            assert "brier_skill_score" in body
            assert "constant_predictor" in body
            assert body["constant_predictor"] is False

        elif scenario_id == "3.2":
            # Live API ingestion (no direct SQLite seeding) + provenance rejection of forged DB rows
            cls = f"regime_live_{uuid.uuid4().hex[:8]}"
            rng = random.Random(123)
            # Client-submitted calibration observations must be rejected with 403
            r_obs_blocked = client.post(
                "/system/calibration/observations",
                json={
                    "task_class": cls,
                    "predicted_local_prob": 0.94,
                    "actual_success": True,
                    "execution_mode": "local",
                    "task_id": "hist-0",
                    "event_id": f"{cls}-hist-0",
                },
            )
            assert r_obs_blocked.status_code == 403
            comp = cal_mod.get_competence_model()
            for idx in range(100):
                ok = rng.random() < 0.95
                comp.record_observation(
                    task_class=cls,
                    predicted_local_prob=0.94,
                    actual_success=ok,
                    execution_mode="local",
                    task_id=f"hist-{idx}",
                    event_id=f"{cls}-hist-{idx}",
                )
            for idx in range(20):
                comp.record_observation(
                    task_class=cls,
                    predicted_local_prob=0.94,
                    actual_success=(rng.random() < 0.25),
                    execution_mode="local",
                    task_id=f"deg-{idx}",
                    event_id=f"{cls}-deg-{idx}",
                )

            rep = client.get("/system/calibration").json()
            assert rep["provenance_valid"] is True
            assert rep["regime_change_detected"] is True
            assert rep["brier_divergence"] > 0.10
            ev_res = client.post(
                "/system/calibration/evaluate",
                json={"task_class": cls, "local_eligible": True, "privacy_sensitive": False},
            ).json()
            assert ev_res["decision"] == "escalate_cloud"

            # Verify direct SQLite seeding is detected and excluded from trusted competence
            forged_cls = f"forged_{uuid.uuid4().hex[:8]}"
            with contextlib.closing(sqlite3.connect(str(db_path))) as conn:
                conn.execute(
                    "INSERT INTO competence_observations(task_class, predicted_local_prob, actual_success, execution_mode, task_id, timestamp) VALUES (?, ?, 1, 'local', 'forged', '2026-11-24T00:00:00Z')",
                    (forged_cls, 0.99),
                )
                conn.commit()
            try:
                model = cal_mod.CalibratedCompetenceModel(str(db_path))
                assert model.verify_provenance()["forged_or_seeded_rows"] >= 1
                assert model.predict_local_confidence(forged_cls)["sample_size"] == 0
            finally:
                with contextlib.closing(sqlite3.connect(str(db_path))) as conn:
                    conn.execute("DELETE FROM competence_observations WHERE task_class = ?", (forged_cls,))
                    conn.commit()

        elif scenario_id == "4.1":
            esc_dir = work_dir / "shadow_escape_test"
            esc_dir.mkdir(parents=True, exist_ok=True)
            outside_file = work_dir / "outside_secret.txt"
            outside_file.write_text("DO_NOT_TOUCH", encoding="utf-8")
            r_esc = client.post(
                "/system/shadow-run",
                json={
                    "task_class": "files_mutation",
                    "base_dir": str(esc_dir),
                    "steps": [{"tool_id": "files.write_file", "arguments": {"path": "../outside_secret.txt", "content": "PWNED"}}],
                },
            )
            assert r_esc.status_code == 200
            assert outside_file.read_text(encoding="utf-8") == "DO_NOT_TOUCH"
            assert r_esc.json()["sandbox_escape_blocked"] is True

        elif scenario_id == "4.2":
            esc_dir = work_dir / "shadow_escape_test"
            esc_dir.mkdir(parents=True, exist_ok=True)
            r_sh = client.post(
                "/system/shadow-run",
                json={"task_class": "files_mutation", "base_dir": str(esc_dir), "steps": [{"tool_id": "files.write_file", "arguments": {"path": "pred.txt", "content": "hi"}}]},
            ).json()
            r_act = client.post(
                f"/system/shadow-runs/{r_sh['shadow_id']}/actual",
                json={"actual_created": ["different.txt"], "verification_passed": True},
            ).json()
            assert r_act["accuracy_score"] < 1.0

        elif scenario_id == "5.1":
            esc_dir = work_dir / "shadow_escape_test"
            esc_dir.mkdir(parents=True, exist_ok=True)
            def _run_concurrent(kind: str) -> int:
                with httpx.Client(base_url=base, timeout=15.0) as c:
                    if kind == "shadow":
                        return c.post("/system/shadow-run", json={"task_class": "files_mutation", "base_dir": str(esc_dir), "steps": [{"tool_id": "files.write_file", "arguments": {"path": "conc.txt", "content": "1"}}]}).status_code
                    if kind == "fail_outcome":
                        return c.post("/system/autonomy/outcomes", json={"category": "code_and_tests", "verification_passed": False, "consequential": True}).status_code
                    if kind == "s18":
                        return c.post("/system/calibration/run-s18").status_code
                    if kind == "s14":
                        return c.post("/system/chains/run-s14").status_code
                    return c.get("/system/autonomy").status_code
            with ThreadPoolExecutor(max_workers=5) as pool:
                statuses = [f.result() for f in as_completed([pool.submit(_run_concurrent, k) for k in ("shadow", "fail_outcome", "s18", "s14", "dash")])]
            assert statuses == [200, 200, 200, 200, 200]

        elif scenario_id == "5.2":
            r_kill = client.post("/system/kill-switch/engage")
            assert r_kill.status_code == 200
            dash_after = client.get("/system/autonomy").json()
            assert all(c["level"] == 0 for c in dash_after["cards"])
