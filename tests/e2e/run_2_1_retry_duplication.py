"""Scenario 2.1: Retry duplication against separate sunday-pc-worker.exe process."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import subprocess
import time
import urllib.error
import urllib.request
import uuid


def _get_token() -> str:
    d = json.loads((Path.home() / ".sunday" / "desktop_auth.json").read_text(encoding="utf-8"))
    return str(d.get("token") or d.get("access_token") or "")


def _api(method: str, path: str, token: str, body: dict | None = None) -> tuple[int, dict]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    req = urllib.request.Request(f"http://127.0.0.1:8000{path}", data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            return exc.code, json.loads(raw)
        except Exception:
            return exc.code, {"raw": raw}


def main() -> None:
    tok = _get_token()
    _, devs_doc = _api("GET", "/devices", tok)
    devices = devs_doc.get("devices") or []
    online_devs = [d for d in devices if d.get("online")]
    assert online_devs, f"No online PC worker in /devices: {devices}"
    device = online_devs[0]
    device_id = device["id"]

    # Check worker OS process separation
    wrk_pids = subprocess.check_output(
        ["powershell", "-NoProfile", "-Command", "(Get-Process -Name 'sunday-pc-worker' -ErrorAction SilentlyContinue).Id"],
        text=True,
    ).strip().splitlines()
    wrk_pids = [int(x) for x in wrk_pids if x.strip().isdigit()]

    marker = Path(r"D:\E2E_ADVERSARIAL\inject_upload_fail.marker")
    marker.write_text("fail_once", encoding="utf-8")

    # Dispatch real diagnostic fixture task to paired separate worker
    task_id = str(uuid.uuid4())
    idemp_key = str(uuid.uuid4())
    canon = json.dumps({"arguments": {}, "target_binding": "local:diagnostics", "tool_name": "worker.diagnostics"}, sort_keys=True, separators=(",", ":")).encode("utf-8")
    prop_hash = hashlib.sha256(canon).hexdigest()
    st_disp, disp = _api("POST", f"/devices/{device_id}/fixture-dispatch", tok, {
        "task_id": task_id,
        "proposal_hash": prop_hash,
        "idempotency_key": idemp_key,
        "idempotent": True,
        "target_binding": "local:diagnostics",
    })
    corr_id = disp.get("correlation_id")

    # Wait up to 8s for worker reconnect & upload retry via DurableEncryptedResultCache
    matching: list = []
    st_chain, chain_doc = (0, {})
    for _ in range(16):
        time.sleep(0.5)
        _, dispatches_doc = _api("GET", f"/devices/{device_id}/dispatches", tok)
        dispatches = dispatches_doc if isinstance(dispatches_doc, list) else (dispatches_doc.get("dispatches") or [])
        matching = [d for d in dispatches if str(d.get("id") or d.get("dispatch_id")) == str(disp.get("dispatch_id") or disp.get("id"))]
        if corr_id:
            st_chain, chain_doc = _api("GET", f"/audit/chain/{corr_id}", tok)
        surfaces = ((chain_doc.get("export") or {}).get("surfaces_present") or []) if st_chain == 200 else []
        if not marker.exists() and matching and matching[0].get("state") == "returned" and st_chain == 200 and "pc_worker_execute" in surfaces:
            break

    marker_consumed = not marker.exists()
    surfaces = ((chain_doc.get("export") or {}).get("surfaces_present") or []) if st_chain == 200 else []
    pc_count = surfaces.count("pc_worker_execute")
    cloud_count = surfaces.count("cloud_dispatch")
    outcome = "PASS" if (wrk_pids and marker_consumed and st_chain == 200 and cloud_count == 1 and pc_count == 1) else "FAIL"
    print(json.dumps({
        "test_id": "2.1",
        "outcome": outcome,
        "observed": (
            f"worker_pids={wrk_pids}, dispatch_status={st_disp}, marker_consumed={marker_consumed}, "
            f"dispatches_found={len(matching)}, state={matching[0].get('state') if matching else None}, "
            f"chain_status={st_chain}, surfaces={surfaces}, pc_worker_execute_count={pc_count}, correlation_id={corr_id}"
        ),
        "expected": "Separate worker retries upload after injected OSError, dispatch succeeds once, and GET /audit/chain/{correlation_id} returns 200 with cloud_dispatch and 1 pc_worker_execute entry",
        "reproduction": "python tests/e2e/run_2_1_retry_duplication.py",
        "evidence": {
            "worker_pids": wrk_pids,
            "dispatch_response": disp,
            "matching_dispatches": matching[:2],
            "chain_status": st_chain,
            "chain_response": chain_doc,
        },
    }, indent=2, default=str))


if __name__ == "__main__":
    main()
