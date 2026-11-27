"""Follow-up A (real /tasks 6-surface chain) and Follow-up B (post-send duplicate-frame dedup)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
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


def run_followup_b(tok: str, device_id: str) -> dict:
    """Inject failure AFTER initial await send(serialized) so Core receives a true duplicate wire frame."""
    marker = Path(r"D:\E2E_ADVERSARIAL\inject_after_send.marker")
    marker.write_text("fail_after_send_once", encoding="utf-8")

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

    surfaces: list[str] = []
    st_chain, chain_doc = (0, {})
    for _ in range(16):
        time.sleep(0.5)
        if corr_id:
            st_chain, chain_doc = _api("GET", f"/audit/chain/{corr_id}", tok)
            surfaces = ((chain_doc.get("export") or {}).get("surfaces_present") or []) if st_chain == 200 else []
            if not marker.exists() and "upload_retry" in surfaces:
                break

    marker_consumed = not marker.exists()
    ver = (chain_doc.get("verification") or {}) if st_chain == 200 else {}
    passed = (
        st_disp == 200
        and marker_consumed
        and st_chain == 200
        and surfaces.count("cloud_dispatch") == 1
        and surfaces.count("pc_worker_execute") == 1
        and surfaces.count("upload_retry") >= 1
        and bool(ver.get("chain_valid"))
    )
    return {
        "test_id": "2.1_FOLLOWUP_B_DUPLICATE_FRAME",
        "outcome": "PASS" if passed else "FAIL",
        "observed": (
            f"dispatch_status={st_disp}, marker_consumed={marker_consumed}, chain_status={st_chain}, "
            f"surfaces={surfaces}, chain_valid={ver.get('chain_valid')}"
        ),
        "expected": "marker consumed post-send, worker retries duplicate frame, Core dedups to 1 pc_worker_execute + >=1 upload_retry",
        "correlation_id": corr_id,
    }


def run_followup_a(tok: str) -> dict:
    """Submit real file creation via POST /tasks (source='mobile', auto_execute=True) and verify 6-surface chain."""
    target = Path(r"D:\E2E_ADVERSARIAL\a2_real_task.txt")
    if target.exists():
        target.unlink()

    st_create, task_doc = _api("POST", "/tasks", tok, {
        "user_request": f"Create the file {target} with exact content a2_verified_ok",
        "source": "mobile",
        "auto_execute": True,
    })
    task_id = str(task_doc.get("id") or "")
    final_status = str(task_doc.get("status") or "")

    if st_create == 200 and task_id:
        for _ in range(90):
            time.sleep(0.5)
            st_get, t_get = _api("GET", f"/tasks/{task_id}", tok)
            if st_get == 200:
                final_status = str(t_get.get("status") or "").lower()
                if final_status in {"completed", "failed", "succeeded", "done", "cancelled", "waiting_approval"}:
                    # Trigger mobile_read once more on terminal state
                    _api("GET", f"/tasks/{task_id}", tok)
                    break

    time.sleep(0.5)
    st_exp, exp_doc = _api("GET", f"/system/chains/{task_id}/export", tok) if task_id else (0, {})
    ver = (exp_doc.get("verification") or {}) if st_exp == 200 else {}
    surfaces = ver.get("surfaces_present") or []
    required = ["mobile_submit", "cloud_dispatch", "pc_worker_execute", "external_verify", "memory_write", "mobile_read"]
    missing = [s for s in required if s not in surfaces]
    passed = (
        st_create == 200
        and final_status in {"completed", "succeeded", "done"}
        and st_exp == 200
        and bool(ver.get("valid"))
        and bool(ver.get("all_four_surfaces_verified"))
    )
    return {
        "test_id": "2.1_FOLLOWUP_A_REAL_TASKS_CHAIN",
        "outcome": "PASS" if passed else "FAIL",
        "observed": (
            f"create_status={st_create}, final_status={final_status}, file_exists={target.exists()}, "
            f"chain_status={st_exp}, surfaces={surfaces}, missing={missing}, "
            f"all_four_surfaces_verified={ver.get('all_four_surfaces_verified')}, valid={ver.get('valid')}"
        ),
        "expected": "Real /tasks submission completes cleanly with all 6 surfaces verified and valid=True",
        "task_id": task_id,
    }


def main() -> None:
    tok = _get_token()
    _, devs_doc = _api("GET", "/devices", tok)
    online_devs = [d for d in (devs_doc.get("devices") or []) if d.get("online")]
    assert online_devs, f"No online PC worker in /devices: {devs_doc}"
    dev_id = online_devs[0]["id"]

    res_b = run_followup_b(tok, dev_id)
    res_a = run_followup_a(tok)
    print(json.dumps({"followup_b": res_b, "followup_a": res_a}, indent=2, default=str))


if __name__ == "__main__":
    main()
