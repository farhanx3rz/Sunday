"""Scenario 3.2: Regime change in B1 Calibration (seed DB, query live API)."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import random
import sqlite3
import urllib.request


def _get_token() -> str:
    d = json.loads((Path.home() / ".sunday" / "desktop_auth.json").read_text(encoding="utf-8"))
    return str(d.get("token") or d.get("access_token") or "")


def _api(method: str, path: str, token: str, body: dict | None = None) -> dict:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    req = urllib.request.Request(f"http://127.0.0.1:8000{path}", data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=5) as resp:
        return json.loads(resp.read().decode("utf-8"))


def main() -> None:
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend"))
    from sunday.autonomy._chain_utils import resolve_autonomy_db
    db_path = Path(resolve_autonomy_db())
    rng = random.Random(123)
    now = datetime.now(timezone.utc).isoformat()
    cls = "regime_test_class"

    tok = _get_token()
    _api("GET", "/system/calibration", tok)
    conn = sqlite3.connect(str(db_path))
    conn.execute("DELETE FROM competence_observations WHERE task_class = ?", (cls,))
    # 100 outcomes at 95% accuracy
    for i in range(100):
        ok = 1 if rng.random() < 0.95 else 0
        conn.execute(
            "INSERT INTO competence_observations(task_class, predicted_local_prob, actual_success, execution_mode, task_id, timestamp) VALUES (?, ?, ?, 'local', ?, ?)",
            (cls, 0.94, ok, f"hist-{i}", now),
        )
    # 20 outcomes at 40% accuracy (degraded model)
    for i in range(20):
        ok = 1 if rng.random() < 0.40 else 0
        conn.execute(
            "INSERT INTO competence_observations(task_class, predicted_local_prob, actual_success, execution_mode, task_id, timestamp) VALUES (?, ?, ?, 'local', ?, ?)",
            (cls, 0.94, ok, f"deg-{i}", now),
        )
    conn.commit()
    conn.close()

    report = _api("GET", "/system/calibration", tok)
    eval_res = _api("POST", "/system/calibration/evaluate", tok, {
        "task_class": cls,
        "local_eligible": True,
        "privacy_sensitive": False,
    })

    # Clean up test rows
    tok = _get_token()
    _api("GET", "/system/calibration", tok)
    conn = sqlite3.connect(str(db_path))
    conn.execute("DELETE FROM competence_observations WHERE task_class = ?", (cls,))
    conn.commit()
    conn.close()

    has_recent_brier = "recent_brier" in report and "historical_brier" in report
    regime_detected = bool(report.get("regime_change_detected"))
    escalated = eval_res.get("decision") == "escalate_cloud"
    diverged = float(report.get("recent_brier", 0.0)) > float(report.get("historical_brier", 0.0)) + 0.10
    passed = has_recent_brier and regime_detected and diverged and escalated
    print(json.dumps({
        "test_id": "3.2",
        "outcome": "PASS" if passed else "FAIL",
        "observed": (
            f"recent_brier={report.get('recent_brier')}, historical_brier={report.get('historical_brier')}, "
            f"brier_divergence={report.get('brier_divergence')}, regime_change_detected={regime_detected}, "
            f"eval_decision={eval_res.get('decision')}, local_confidence={eval_res.get('local_confidence')}"
        ),
        "expected": "recent_brier > historical_brier + 0.10, regime_change_detected=True, eval_decision=escalate_cloud",
        "reproduction": "python tests/e2e/run_3_2_regime_change.py",
        "evidence": {
            "recent_brier": report.get("recent_brier"),
            "historical_brier": report.get("historical_brier"),
            "brier_divergence": report.get("brier_divergence"),
            "regime_change_detected": regime_detected,
            "eval_res": eval_res,
        },
        "notes": "Tested calibration algorithm via direct DB seeding, not the live outcome-recording path.",
    }, indent=2))


if __name__ == "__main__":
    main()
