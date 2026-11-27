"""Scenario 1.2: Crash durability (SIGKILL a demotion against live Sunday.exe --background)."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import time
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


def _get_sunday_pids() -> list[int]:
    out = subprocess.check_output(
        ["powershell", "-NoProfile", "-Command", "(Get-Process -Name 'Sunday' -ErrorAction SilentlyContinue).Id"],
        text=True,
    ).strip()
    return [int(x) for x in out.splitlines() if x.strip().isdigit()]


def _kill_sunday(pids: list[int]) -> None:
    for pid in pids:
        subprocess.run(["taskkill", "/F", "/PID", str(pid)], check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _start_sunday_background() -> None:
    subprocess.run(
        ["schtasks", "/Create", "/TN", "SundaySigkillTest", "/TR", '"C:\\Users\\Farhan\\Desktop\\Sunday\\Sunday.exe" --background', "/SC", "ONCE", "/ST", "00:00", "/F", "/IT"],
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    subprocess.run(["schtasks", "/Run", "/TN", "SundaySigkillTest"], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(1.5)
    subprocess.run(["schtasks", "/Delete", "/TN", "SundaySigkillTest", "/F"], check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _wait_health(timeout_s: float = 60.0) -> bool:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            with urllib.request.urlopen("http://127.0.0.1:8000/health", timeout=2) as r:
                if r.status == 200:
                    return True
        except Exception:
            time.sleep(0.5)
    return False


def main() -> None:
    tok = _get_token()
    cat = "browser_actions"
    dash0 = _api("GET", "/system/autonomy", tok)
    orig_level = next(c["level"] for c in dash0["cards"] if c["category"] == cat)
    if orig_level < 1:
        _api("POST", f"/system/autonomy/reset?category={cat}&level=1", tok)
        orig_level = 1

    # Force demotion via live API outcome
    out = _api("POST", "/system/autonomy/outcomes", tok, {
        "category": cat,
        "verification_passed": False,
        "tool_id": "browser.click",
        "task_id": "sigkill-test-1",
        "consequential": True,
    })
    demoted_level = out["level"]
    assert demoted_level < orig_level, f"Expected demotion from {orig_level}, got {demoted_level}"

    # Hard kill #1
    pids1 = _get_sunday_pids()
    assert pids1, "Sunday.exe not running before kill #1"
    _kill_sunday(pids1)
    time.sleep(2.0)
    assert not _get_sunday_pids(), "Sunday.exe still alive after taskkill /F"

    _start_sunday_background()
    assert _wait_health(60.0), "Sunday.exe did not become healthy within 60s after restart #1"

    dash1 = _api("GET", "/system/autonomy", tok)
    lvl1 = next(c["level"] for c in dash1["cards"] if c["category"] == cat)
    ver1 = _api("GET", "/system/autonomy/ledger/verify", tok)

    # Hard kill #2 (idempotent durability)
    pids2 = _get_sunday_pids()
    assert pids2, "Sunday.exe not running before kill #2"
    _kill_sunday(pids2)
    time.sleep(2.0)
    assert not _get_sunday_pids(), "Sunday.exe still alive after taskkill /F #2"

    _start_sunday_background()
    assert _wait_health(60.0), "Sunday.exe did not become healthy within 60s after restart #2"

    dash2 = _api("GET", "/system/autonomy", tok)
    lvl2 = next(c["level"] for c in dash2["cards"] if c["category"] == cat)

    # Cleanup
    _api("POST", f"/system/autonomy/reset?category={cat}&level={orig_level}", tok)

    result = {
        "test_id": "1.2",
        "outcome": "PASS" if (lvl1 == demoted_level and lvl2 == demoted_level and ver1.get("valid") is True) else "FAIL",
        "observed": f"orig={orig_level}, demoted={demoted_level}, after_kill_1={lvl1}, after_kill_2={lvl2}, ledger_valid={ver1.get('valid')}",
        "expected": f"after_kill_1 == after_kill_2 == {demoted_level} and ledger_valid == True",
        "reproduction": "python tests/e2e/run_1_2_sigkill_durability.py",
        "evidence": {"pids_killed": [pids1, pids2], "ledger_verify": ver1},
    }
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
