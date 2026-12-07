"""150 live-PC tests across websites, desktop apps, PC ops, browsing, specific UIA clicks, and screen summarizing."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import time
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Set

import psutil
import pytest

import sunday.desktop.fast_actor as fast_actor
from sunday.desktop.pc_actions import execute_multi_step_plan, execute_pc_tool


METRICS_PATH = Path(
    os.environ.get("SUNDAY_E2E_METRICS_PATH")
    or str(Path(__file__).resolve().parents[2] / "reports" / "metrics_150.json")
)
_METRICS_RECORDS: List[Dict[str, Any]] = []

_PROTECTED_PROCESS_NAMES = frozenset({
    "antigravity.exe",
    "sunday.exe",
    "sunday-pc-worker.exe",
    "python.exe",
    "pythonw.exe",
    "pwsh.exe",
    "powershell.exe",
    "conhost.exe",
    "openconsole.exe",
    "windowsterminal.exe",
    "explorer.exe",
    "code.exe",
})


def _record_metric(bucket: str, task_id: int, label: str, ok: bool, latency_ms: float) -> None:
    _METRICS_RECORDS.append({
        "bucket": bucket,
        "task_id": task_id,
        "label": label,
        "ok": bool(ok),
        "latency_ms": round(float(latency_ms), 2),
    })


def _snapshot_pids() -> Set[int]:
    return {p.pid for p in psutil.process_iter(["pid"])}


def _snapshot_hwnds() -> Set[int]:
    return {int(w["hwnd"]) for w in fast_actor._enumerate_visible_windows() if w.get("hwnd")}


def _kill_new_pids(before_pids: Set[int], *, names: Optional[Set[str]] = None) -> None:
    for p in psutil.process_iter(["pid", "name"]):
        try:
            pid = int(p.info["pid"])
            pname = str(p.info.get("name") or "").lower()
            if pid in before_pids or pname in _PROTECTED_PROCESS_NAMES:
                continue
            if names is not None and pname not in names:
                continue
            p.terminate()
        except Exception:
            continue
    time.sleep(0.12)
    for p in psutil.process_iter(["pid", "name"]):
        try:
            pid = int(p.info["pid"])
            pname = str(p.info.get("name") or "").lower()
            if pid in before_pids or pname in _PROTECTED_PROCESS_NAMES:
                continue
            if names is not None and pname not in names:
                continue
            if p.is_running():
                p.kill()
        except Exception:
            continue


def _close_new_windows(before_hwnds: Set[int]) -> None:
    if sys.platform != "win32":
        return
    import ctypes

    for w in fast_actor._enumerate_visible_windows():
        hwnd = int(w.get("hwnd") or 0)
        proc = str(w.get("process_name") or "").lower()
        title = str(w.get("title") or "").lower()
        if not hwnd or hwnd in before_hwnds:
            continue
        if proc in {"antigravity.exe", "sunday.exe", "code.exe"} or "sunday desktop" in title:
            continue
        try:
            ctypes.windll.user32.PostMessageW(hwnd, fast_actor._WM_CLOSE, 0, 0)
        except Exception:
            pass


def _wait_for_new_window(query: str, before_hwnds: Set[int], timeout: float = 4.5) -> Optional[Dict[str, Any]]:
    deadline = time.time() + timeout
    needle = query.lower()
    while time.time() < deadline:
        for w in fast_actor._enumerate_visible_windows():
            hwnd = int(w.get("hwnd") or 0)
            if hwnd in before_hwnds:
                continue
            blob = f"{w.get('title', '')} {w.get('process_name', '')} {w.get('app_name', '')}".lower()
            if needle in blob:
                return w
        time.sleep(0.15)
    return None


def _get_hwnd_title(hwnd: int) -> str:
    if sys.platform != "win32" or not hwnd:
        return ""
    import ctypes

    buf = ctypes.create_unicode_buffer(512)
    ctypes.windll.user32.GetWindowTextW(int(hwnd), buf, 512)
    return (buf.value or "").strip()


@pytest.fixture(scope="module")
def deep_baseline():
    _METRICS_RECORDS.clear()
    prev_clip = fast_actor.get_clipboard_text()
    base_pids = _snapshot_pids()
    base_hwnds = _snapshot_hwnds()
    yield {"pids": base_pids, "hwnds": base_hwnds}

    _close_new_windows(base_hwnds)
    time.sleep(0.2)
    _kill_new_pids(
        base_pids,
        names={
            "notepad.exe",
            "snippingtool.exe",
            "screensketch.exe",
            "charmap.exe",
            "msinfo32.exe",
            "resmon.exe",
            "cleanmgr.exe",
            "calculatorapp.exe",
            "applicationframehost.exe",
            "systemsettings.exe",
            "control.exe",
            "cmd.exe",
            "chrome.exe",
            "msedge.exe",
        },
    )
    try:
        fast_actor.set_clipboard_text(prev_clip)
    except Exception:
        pass

    by_bucket: Dict[str, Dict[str, Any]] = {}
    for rec in _METRICS_RECORDS:
        b = rec["bucket"]
        grp = by_bucket.setdefault(b, {"count": 0, "passed": 0, "latencies_ms": []})
        grp["count"] += 1
        if rec["ok"]:
            grp["passed"] += 1
        grp["latencies_ms"].append(rec["latency_ms"])

    summary: Dict[str, Any] = {"total": len(_METRICS_RECORDS), "passed": sum(1 for r in _METRICS_RECORDS if r["ok"]), "buckets": {}}
    for b, grp in by_bucket.items():
        lats = sorted(grp["latencies_ms"])
        avg_ms = round(sum(lats) / len(lats), 2) if lats else 0.0
        p95_ms = lats[min(len(lats) - 1, int(len(lats) * 0.95))] if lats else 0.0
        summary["buckets"][b] = {
            "count": grp["count"],
            "passed": grp["passed"],
            "avg_ms": avg_ms,
            "min_ms": lats[0] if lats else 0.0,
            "max_ms": lats[-1] if lats else 0.0,
            "p95_ms": p95_ms,
        }
    METRICS_PATH.parent.mkdir(parents=True, exist_ok=True)
    METRICS_PATH.write_text(json.dumps(summary, indent=2), encoding="utf-8")


@pytest.fixture(scope="module")
def rich_browser_session(tmp_path_factory, deep_baseline):
    """Launch an isolated Brave window with UIA accessibility enabled and rich interactive HTML pages."""
    html_dir = tmp_path_factory.mktemp("sunday_deep_site")
    profile_dir = tmp_path_factory.mktemp("sunday_deep_brave_profile")

    long_rows = "".join(f"<p style='margin:22px 0'>Paragraph {i}: Real-time desktop voice control benchmark text.</p>" for i in range(1, 55))
    dashboard = html_dir / "dashboard.html"
    dashboard.write_text(
        """<!doctype html>
<html>
<head><title>Sunday Deep UI Dashboard</title></head>
<body style="width:2400px;font-family:Segoe UI,sans-serif;padding:24px;line-height:1.8">
  <h1>Sunday Deep Control Surface</h1>
  <p id="status">READY</p>
  <script>
    function hit(tag) {
      document.title = "HIT:" + tag + " - Sunday Deep UI Dashboard";
      document.getElementById("status").textContent = "HIT:" + tag;
    }
  </script>
  <div style="display:flex;gap:16px;flex-wrap:wrap;margin:16px 0">
    <button type="button" style="padding:12px 22px;font-size:16px" onclick="hit('save_profile')">Save Profile</button>
    <button type="button" style="padding:12px 22px;font-size:16px" onclick="hit('run_diagnostics')">Run Diagnostics</button>
    <button type="button" style="padding:12px 22px;font-size:16px" onclick="hit('sync_workspace')">Sync Workspace</button>
    <button type="button" style="padding:12px 22px;font-size:16px" onclick="hit('export_report')">Export Report</button>
    <button type="button" style="padding:12px 22px;font-size:16px" onclick="hit('clear_cache')">Clear Cache</button>
  </div>
  <div style="margin:14px 0;font-size:16px">
    <label style="margin-right:24px"><input type="checkbox" aria-label="Dark Mode" onchange="hit('chk_dark_mode')"> Dark Mode</label>
    <label style="margin-right:24px"><input type="checkbox" aria-label="Auto Sync" onchange="hit('chk_auto_sync')"> Auto Sync</label>
    <label style="margin-right:24px"><input type="radio" name="mode" aria-label="Turbo Mode" onchange="hit('rad_turbo')"> Turbo Mode</label>
    <label style="margin-right:24px"><input type="radio" name="mode" aria-label="Balanced Mode" onchange="hit('rad_balanced')"> Balanced Mode</label>
  </div>
  <div style="margin:14px 0;font-size:16px">
    <label>Search Filter <input type="text" aria-label="Search Filter" onfocus="hit('inp_search')" placeholder="Type query" style="padding:8px;width:240px"></label>
    <label style="margin-left:20px">Region <select aria-label="Region" onchange="hit('sel_region')"><option>US East</option><option>EU West</option></select></label>
  </div>
  <div style="margin:18px 0;font-size:18px">
    <p><a href="#sec1" onclick="hit('link_first');return false;">Primary Documentation Link Article Guide</a></p>
    <p><a href="#sec2" onclick="hit('link_second');return false;">Secondary Architecture Overview Video Tutorial</a></p>
    <p><a href="article.html">Release Notes Detail Page</a></p>
  </div>
  <h2 id="sec1">Architecture Overview</h2>
  <p>Sunday combines sub-millisecond Win32 fast actions with UIA grounding and OCR screen summarization.</p>
"""
        + long_rows
        + '<h2 id="comments">Comments</h2><p>Verification comment block.</p></body></html>',
        encoding="utf-8",
    )

    article = html_dir / "article.html"
    article.write_text(
        "<!doctype html><html><head><title>Sunday Release Notes Detail</title></head>"
        "<body style='font-family:Segoe UI,sans-serif;padding:24px'>"
        "<h1>Sunday Release Notes Detail</h1>"
        "<p>Sunday version 2.9 adds universal website routing, Windows Settings URIs, and live UIA element targeting.</p>"
        "</body></html>",
        encoding="utf-8",
    )

    brave_exe = fast_actor._find_browser_exe("brave")
    assert brave_exe, "Brave must be installed on this PC"
    before_pids = _snapshot_pids()
    before_hwnds = _snapshot_hwnds()
    proc = subprocess.Popen(
        [
            brave_exe,
            f"--user-data-dir={profile_dir}",
            "--force-renderer-accessibility",
            "--no-first-run",
            "--no-default-browser-check",
            "--new-window",
            dashboard.as_uri(),
            article.as_uri(),
        ],
        creationflags=0x00000008 | 0x08000000,
    )
    win = _wait_for_new_window("brave", before_hwnds, timeout=6.0)
    assert win is not None, "Isolated Brave window failed to start"
    hwnd = int(win["hwnd"])
    fast_actor._force_foreground_window(hwnd)
    time.sleep(1.4)

    yield {
        "hwnd": hwnd,
        "proc": proc,
        "dashboard_uri": dashboard.as_uri(),
        "article_uri": article.as_uri(),
    }

    _close_new_windows(before_hwnds)
    _kill_new_pids(before_pids, names={"brave.exe"})


def _focus_rich_browser(sess: Dict[str, Any]) -> None:
    fast_actor._force_foreground_window(int(sess["hwnd"]))
    time.sleep(0.12)


def _ensure_dashboard_tab(sess: Dict[str, Any]) -> None:
    _focus_rich_browser(sess)
    hwnd = int(sess["hwnd"])
    if "sunday deep ui" not in _get_hwnd_title(hwnd).lower():
        r = fast_actor.execute_fast_screen_command("switch to Sunday Deep UI tab", dry_run=False)
        time.sleep(0.18)
        if r.get("action") != "switch_tab" or "sunday deep ui" not in _get_hwnd_title(hwnd).lower():
            fast_actor.execute_fast_screen_command("focus address bar", dry_run=False)
            time.sleep(0.08)
            fast_actor._win32_type_text(str(sess["dashboard_uri"]))
            time.sleep(0.05)
            fast_actor.execute_fast_screen_command("press enter", dry_run=False)
            deadline = time.time() + 2.0
            while time.time() < deadline:
                if "sunday deep ui" in _get_hwnd_title(hwnd).lower():
                    break
                time.sleep(0.08)


# =============================================================================
# BUCKET 1 (Tests 1-25): Multiple Websites & Multi-Browser (Live PC)
# =============================================================================

@pytest.mark.parametrize(
    ("task_id", "cmd", "expected_action", "expected_url"),
    [
        (1, "open example.com", "open_site", "https://example.com"),
        (2, "visit httpbin.org/html", "navigate_url", "https://httpbin.org/html"),
        (3, "open en.wikipedia.org/wiki/Python_(programming_language)", "open_site", "https://en.wikipedia.org/wiki/Python_(programming_language)"),
        (4, "open www.youtube.com/watch?v=dQw4w9WgXcQ", "open_site", "https://www.youtube.com/watch?v=dQw4w9WgXcQ"),
        (5, "navigate to 127.0.0.1:8000/health", "navigate_url", "http://127.0.0.1:8000/health"),
        (6, "open localhost 8000", "open_site", "http://localhost:8000"),
        (7, "open docs.python.org/3/library/asyncio.html", "open_site", "https://docs.python.org/3/library/asyncio.html"),
        (8, "open news.ycombinator.com", "open_site", "https://news.ycombinator.com"),
        (9, "visit pypi.org/project/fastapi/", "navigate_url", "https://pypi.org/project/fastapi/"),
        (10, "open developer.mozilla.org", "open_site", "https://developer.mozilla.org"),
        (11, "open rust-lang.org", "open_site", "https://rust-lang.org"),
        (12, "open fastapi.tiangolo.com", "open_site", "https://fastapi.tiangolo.com"),
        (13, "open github.com/encode/httpx", "open_site", "https://github.com/encode/httpx"),
        (14, "open arxiv.org", "open_site", "https://arxiv.org"),
        (15, "open huggingface.co", "open_site", "https://huggingface.co"),
        (16, "open stackoverflow.com", "open_site", "https://stackoverflow.com"),
        (17, "open sqlite.org", "open_site", "https://sqlite.org"),
        (18, "open python dot org", "open_site", "https://python.org"),
        (19, "open example.com in brave", "open_site", "https://example.com"),
        (20, "open example.com in chrome", "open_site", "https://example.com"),
        (21, "open httpbin.org/html in edge", "open_site", "https://httpbin.org/html"),
        (22, "open youtube and search for asyncio python", "youtube_search", "asyncio python"),
        (23, "search google for fastapi documentation", "google_search", "fastapi documentation"),
        (24, "search for sqlite wal mode", "brave_search", "sqlite wal mode"),
        (25, "search github for faster whisper", "github_search", "faster whisper"),
    ],
)
def test_bucket1_multiple_websites_live(
    task_id: int,
    cmd: str,
    expected_action: str,
    expected_url: str,
    rich_browser_session,
) -> None:
    before_pids = _snapshot_pids()
    before_hwnds = _snapshot_hwnds()
    t0 = time.perf_counter()
    res = fast_actor.execute_fast_screen_command(cmd, dry_run=False)
    lat = (time.perf_counter() - t0) * 1000.0
    ok = (
        res.get("handled_fast") is True
        and res.get("action") == expected_action
        and res.get("target") == expected_url
    )
    _record_metric("websites", task_id, cmd, ok, res.get("latency_ms", lat))
    assert ok, f"[{task_id}] {cmd} -> {res}"

    time.sleep(0.22)
    if "in chrome" in cmd:
        _close_new_windows(before_hwnds)
        _kill_new_pids(before_pids, names={"chrome.exe"})
    elif "in edge" in cmd:
        _close_new_windows(before_hwnds)
        _kill_new_pids(before_pids, names={"msedge.exe"})
    else:
        fg_proc = str(fast_actor._foreground_window_meta().get("process_name") or "").lower()
        if fg_proc == "brave.exe":
            fast_actor.execute_fast_screen_command("close tab", dry_run=False)


# =============================================================================
# BUCKET 2 (Tests 26-50): Multiple Desktop Apps & Windows Settings (Live PC)
# =============================================================================

@pytest.mark.parametrize(
    ("task_id", "cmd", "win_query", "proc_names"),
    [
        (26, "open notepad", "notepad", {"notepad.exe"}),
        (27, "open calculator", "calculator", {"calculatorapp.exe", "applicationframehost.exe"}),
        (28, "launch snipping tool", "snipping", {"snippingtool.exe", "screensketch.exe", "applicationframehost.exe"}),
        (29, "open character map", "character map", {"charmap.exe"}),
        (30, "open system information", "system information", {"msinfo32.exe"}),
        (31, "open resource monitor", "resource monitor", {"resmon.exe"}),
        (32, "open disk cleanup", "disk cleanup", {"cleanmgr.exe"}),
        (33, "open command prompt", "cmd", {"cmd.exe", "windowsterminal.exe"}),
        (34, "open powershell", "powershell", {"powershell.exe", "windowsterminal.exe"}),
        (35, "open control panel", "control panel", {"control.exe", "explorer.exe"}),
        (36, "open file explorer", "explorer", {"explorer.exe"}),
        (37, "open clock app", "clock", {"time.exe", "applicationframehost.exe"}),
        (38, "open chrome", "chrome", {"chrome.exe"}),
        (39, "open microsoft edge", "edge", {"msedge.exe"}),
    ],
)
def test_bucket2_desktop_apps_live(
    task_id: int,
    cmd: str,
    win_query: str,
    proc_names: Set[str],
    deep_baseline,
) -> None:
    before_pids = _snapshot_pids()
    before_hwnds = _snapshot_hwnds()
    res = fast_actor.execute_fast_screen_command(cmd, dry_run=False)
    ok = res.get("handled_fast") is True and res.get("action") in {"launch_app", "focus_app", "launch_start_app"}
    _record_metric("apps", task_id, cmd, ok, res.get("latency_ms", 0.0))
    assert ok, f"[{task_id}] {cmd} -> {res}"
    time.sleep(0.35)
    if cmd != "open file explorer":
        _close_new_windows(before_hwnds)
        _kill_new_pids(before_pids, names=proc_names - {"explorer.exe"})


@pytest.mark.parametrize(
    ("task_id", "cmd", "uri"),
    [
        (40, "open windows settings", "ms-settings:"),
        (41, "open wifi settings", "ms-settings:network-wifi"),
        (42, "open bluetooth settings", "ms-settings:bluetooth"),
        (43, "open display settings", "ms-settings:display"),
        (44, "open sound settings", "ms-settings:sound"),
        (45, "open storage settings", "ms-settings:storagesense"),
    ],
)
def test_bucket2_windows_settings_live(task_id: int, cmd: str, uri: str, deep_baseline) -> None:
    before_pids = _snapshot_pids()
    before_hwnds = _snapshot_hwnds()
    res = fast_actor.execute_fast_screen_command(cmd, dry_run=False)
    ok = res.get("action") == "open_windows_settings" and res.get("target") == uri
    _record_metric("apps", task_id, cmd, ok, res.get("latency_ms", 0.0))
    assert ok
    time.sleep(0.35)
    _close_new_windows(before_hwnds)
    _kill_new_pids(before_pids, names={"systemsettings.exe"})


def test_bucket2_46_notepad_type_undo_select_copy_live(deep_baseline) -> None:
    before_pids = _snapshot_pids()
    before_hwnds = _snapshot_hwnds()
    fast_actor.set_clipboard_text("")
    fast_actor.execute_fast_screen_command("open notepad", dry_run=False)
    win = _wait_for_new_window("notepad", before_hwnds, timeout=4.5) or fast_actor._find_window_by_name("notepad")
    assert win is not None
    # Win11 Notepad restores tabs asynchronously over ~2.4s; wait and drain all missing-file OK modals
    time.sleep(2.4)
    fg_meta = fast_actor._foreground_window_meta()
    target_hwnd = (
        int(fg_meta["hwnd"])
        if fg_meta.get("hwnd") and "notepad" in str(fg_meta.get("process_name") or "").lower()
        else int(win["hwnd"])
    )
    fast_actor._force_foreground_window(target_hwnd)
    time.sleep(0.25)
    for _ in range(15):
        n_ctrls = fast_actor._collect_foreground_uia_controls(target_hwnd, limit=40)
        ok_btn = next((c for c in n_ctrls if c.get("control_type") == "Button" and c.get("name") == "OK"), None)
        if ok_btn is None:
            break
        fast_actor._win32_click(int(ok_btn["center"][0]), int(ok_btn["center"][1]))
        time.sleep(0.32)
    add_tab_btn = next(
        (c for c in fast_actor._collect_foreground_uia_controls(target_hwnd, limit=40) if c.get("control_type") == "Button" and c.get("name") == "Add New Tab"),
        None,
    )
    if add_tab_btn is not None:
        fast_actor._win32_click(int(add_tab_btn["center"][0]), int(add_tab_btn["center"][1]))
    else:
        fast_actor._win32_hotkey(fast_actor._VK_CONTROL, fast_actor._VK_N)
    time.sleep(0.4)
    fg_after_n = fast_actor._foreground_window_meta()
    if fg_after_n.get("hwnd") and "notepad" in str(fg_after_n.get("process_name") or "").lower():
        target_hwnd = int(fg_after_n["hwnd"])
    fast_actor._force_foreground_window(target_hwnd)
    time.sleep(0.2)
    fresh_ctrls = fast_actor._collect_foreground_uia_controls(target_hwnd, limit=40)
    doc_ctrl = next((c for c in fresh_ctrls if c.get("control_type") in {"Document", "Edit"}), None)
    if doc_ctrl is not None:
        fast_actor._win32_click(int(doc_ctrl["center"][0]), int(doc_ctrl["center"][1]))
    else:
        fresh_rect = fast_actor._get_window_rect(target_hwnd) or win.get("rect")
        if isinstance(fresh_rect, list) and len(fresh_rect) == 4:
            fast_actor._win32_click((int(fresh_rect[0]) + int(fresh_rect[2])) // 2, (int(fresh_rect[1]) + int(fresh_rect[3])) // 2)
    time.sleep(0.28)
    marker = f"DEEP_NOTE_{int(time.time() * 1000)}"
    r_t = fast_actor.execute_fast_screen_command(f"type {marker}", dry_run=False)
    time.sleep(0.25)
    fast_actor.execute_fast_screen_command("select all", dry_run=False)
    time.sleep(0.18)
    fast_actor.execute_fast_screen_command("copy", dry_run=False)
    time.sleep(0.25)
    clip = fast_actor.get_clipboard_text()
    if marker not in clip:
        # Handle any late-appearing Win11 Notepad modal or window transition cleanly once
        late_ok = next(
            (
                c
                for c in fast_actor._collect_foreground_uia_controls(target_hwnd, limit=40)
                if c.get("control_type") == "Button" and c.get("name") == "OK"
            ),
            None,
        )
        if late_ok is not None:
            fast_actor._win32_click(int(late_ok["center"][0]), int(late_ok["center"][1]))
            time.sleep(0.25)
        fast_actor._force_foreground_window(target_hwnd)
        time.sleep(0.2)
        retry_doc = next(
            (
                c
                for c in fast_actor._collect_foreground_uia_controls(target_hwnd, limit=40)
                if c.get("control_type") in {"Document", "Edit"}
            ),
            None,
        )
        if retry_doc is not None:
            fast_actor._win32_click(int(retry_doc["center"][0]), int(retry_doc["center"][1]))
            time.sleep(0.18)
        fast_actor.execute_fast_screen_command(f"type {marker}", dry_run=False)
        time.sleep(0.25)
        fast_actor.execute_fast_screen_command("select all", dry_run=False)
        time.sleep(0.18)
        fast_actor.execute_fast_screen_command("copy", dry_run=False)
        time.sleep(0.25)
        clip = fast_actor.get_clipboard_text()
    ok = marker in clip
    _record_metric("apps", 46, "notepad type/select/copy", ok, r_t.get("latency_ms", 0.0))
    fast_actor.execute_fast_screen_command("undo", dry_run=False)
    time.sleep(0.15)
    fast_actor.execute_fast_screen_command("close tab", dry_run=False)
    time.sleep(0.2)
    dont_save = next(
        (
            c
            for c in fast_actor._collect_foreground_uia_controls(target_hwnd, limit=30)
            if c.get("control_type") == "Button" and "don't save" in c.get("name", "").lower()
        ),
        None,
    )
    if dont_save is not None:
        fast_actor._win32_click(int(dont_save["center"][0]), int(dont_save["center"][1]))
        time.sleep(0.15)
    _kill_new_pids(before_pids, names={"notepad.exe"})
    _close_new_windows(before_hwnds)
    fg_dbg = fast_actor._foreground_window_meta()
    assert ok, (
        f"Expected {marker!r} in {clip!r} | win={win!r} target_hwnd={target_hwnd} "
        f"add_btn={add_tab_btn!r} doc={doc_ctrl!r} fg={fg_dbg.get('process_name')!r}:{fg_dbg.get('title')!r}"
    )


def test_bucket2_47_window_minimize_maximize_snap_live(deep_baseline) -> None:
    before_pids = _snapshot_pids()
    before_hwnds = _snapshot_hwnds()
    fast_actor.execute_fast_screen_command("open character map", dry_run=False)
    win = _wait_for_new_window("character map", before_hwnds, timeout=4.0)
    assert win is not None
    fast_actor._force_foreground_window(int(win["hwnd"]))
    time.sleep(0.2)
    r_snap = fast_actor.execute_fast_screen_command("snap left", dry_run=False)
    r_min = fast_actor.execute_fast_screen_command("minimize character map", dry_run=False)
    ok = r_snap.get("action") == "snap_left" and r_min.get("action") == "minimize_window"
    _record_metric("apps", 47, "snap+minimize charmap", ok, r_snap.get("latency_ms", 0.0) + r_min.get("latency_ms", 0.0))
    _kill_new_pids(before_pids, names={"charmap.exe"})
    _close_new_windows(before_hwnds)
    assert ok


def test_bucket2_48_focus_and_close_app_live(deep_baseline) -> None:
    before_pids = _snapshot_pids()
    before_hwnds = _snapshot_hwnds()
    fast_actor.execute_fast_screen_command("open character map", dry_run=False)
    win = _wait_for_new_window("character map", before_hwnds, timeout=4.0)
    assert win is not None
    r_focus = fast_actor.execute_fast_screen_command("focus character map", dry_run=False)
    r_close = fast_actor.execute_fast_screen_command("close character map", dry_run=False)
    ok = r_focus.get("action") == "focus_app" and r_close.get("action") == "close_window"
    _record_metric("apps", 48, "focus+close charmap", ok, r_close.get("latency_ms", 0.0))
    _kill_new_pids(before_pids, names={"charmap.exe"})
    assert ok


def test_bucket2_49_claude_app_vs_website_live(deep_baseline) -> None:
    r_app = fast_actor.execute_fast_screen_command("open claude app", dry_run=False)
    r_web = fast_actor.execute_fast_screen_command("open claude website", dry_run=False)
    ok = r_app.get("action") in {"launch_start_app", "focus_app"} and r_web.get("action") == "open_site" and r_web.get("target") == "https://claude.ai"
    _record_metric("apps", 49, "app vs website disambig", ok, r_app.get("latency_ms", 0.0))
    fg_proc = str(fast_actor._foreground_window_meta().get("process_name") or "").lower()
    if fg_proc == "brave.exe":
        fast_actor.execute_fast_screen_command("close tab", dry_run=False)
    assert ok


def test_bucket2_50_unknown_app_negative_live(deep_baseline) -> None:
    res = fast_actor.execute_fast_screen_command("open qqq_nonexistent_desktop_tool_42", dry_run=False)
    ok = res.get("handled_fast") is False and res.get("action") == "none"
    _record_metric("apps", 50, "unknown app negative", ok, res.get("latency_ms", 0.0))
    assert ok, f"Unexpected match: {res}"


# =============================================================================
# BUCKET 3 (Tests 51-75): PC Files, Folders, Codebase, Git & Telemetry
# =============================================================================

_BUCKET3_IDS = list(range(51, 76))


@pytest.mark.parametrize("task_id", _BUCKET3_IDS)
def test_bucket3_pc_item(task_id: int, tmp_path: Path, deep_baseline) -> None:
    if task_id == 51:
        r = execute_pc_tool("create_dir", {"path": "d51/sub"}, base_dir=str(tmp_path))
        ok = r["ok"] and (tmp_path / "d51" / "sub").is_dir()
    elif task_id == 52:
        r = execute_pc_tool("write_file", {"path": "f52.txt", "content": "hello52"}, base_dir=str(tmp_path))
        ok = r["ok"] and (tmp_path / "f52.txt").read_text() == "hello52"
    elif task_id == 53:
        (tmp_path / "f53.txt").write_text("a", encoding="utf-8")
        r = execute_pc_tool("append_file", {"path": "f53.txt", "content": "b"}, base_dir=str(tmp_path))
        ok = r["ok"] and (tmp_path / "f53.txt").read_text() == "a\nb"
    elif task_id == 54:
        (tmp_path / "f54.txt").write_text("read_ok_54", encoding="utf-8")
        r = execute_pc_tool("read_file", {"path": "f54.txt"}, base_dir=str(tmp_path))
        ok = r["ok"] and "read_ok_54" in r["output"]
    elif task_id == 55:
        (tmp_path / "x.py").write_text("x", encoding="utf-8")
        r = execute_pc_tool("list_dir", {"path": "."}, base_dir=str(tmp_path))
        ok = r["ok"] and r["count"] >= 1
    elif task_id == 56:
        (tmp_path / "needle_56.txt").write_text("n", encoding="utf-8")
        r = execute_pc_tool("find_files", {"root": ".", "query": "needle_56"}, base_dir=str(tmp_path))
        ok = r["ok"] and len(r["matches"]) == 1
    elif task_id == 57:
        (tmp_path / "s57.txt").write_text("c", encoding="utf-8")
        r = execute_pc_tool("copy_file", {"src": "s57.txt", "dst": "d57.txt"}, base_dir=str(tmp_path))
        ok = r["ok"] and (tmp_path / "d57.txt").is_file()
    elif task_id == 58:
        (tmp_path / "s58.txt").write_text("r", encoding="utf-8")
        r = execute_pc_tool("rename_path", {"src": "s58.txt", "new_name": "n58.txt"}, base_dir=str(tmp_path))
        ok = r["ok"] and (tmp_path / "n58.txt").is_file()
    elif task_id == 59:
        (tmp_path / "s59.txt").write_text("m", encoding="utf-8")
        r = execute_pc_tool("move_file", {"src": "s59.txt", "dst": "sub/m59.txt"}, base_dir=str(tmp_path))
        ok = r["ok"] and (tmp_path / "sub" / "m59.txt").is_file()
    elif task_id == 60:
        (tmp_path / "z60.txt").write_text("zip", encoding="utf-8")
        r = execute_pc_tool("zip_path", {"src": "z60.txt", "dst_zip": "z60.zip"}, base_dir=str(tmp_path))
        ok = r["ok"] and (tmp_path / "z60.zip").is_file()
    elif task_id == 61:
        (tmp_path / "z61.txt").write_text("unzip61", encoding="utf-8")
        execute_pc_tool("zip_path", {"src": "z61.txt", "dst_zip": "z61.zip"}, base_dir=str(tmp_path))
        r = execute_pc_tool("unzip_path", {"src_zip": "z61.zip", "dst_dir": "out61"}, base_dir=str(tmp_path))
        ok = r["ok"] and (tmp_path / "out61" / "z61.txt").read_text() == "unzip61"
    elif task_id == 62:
        (tmp_path / "i62.txt").write_text("12345", encoding="utf-8")
        r = execute_pc_tool("file_info", {"path": "i62.txt"}, base_dir=str(tmp_path))
        ok = r["ok"] and r["size_bytes"] == 5
    elif task_id == 63:
        (tmp_path / "d63.txt").write_text("del", encoding="utf-8")
        r = execute_pc_tool("delete_path", {"path": "d63.txt"}, base_dir=str(tmp_path))
        ok = r["ok"] and not (tmp_path / "d63.txt").exists()
    elif task_id == 64:
        r = execute_pc_tool("grep_code", {"query": "_match_control", "root": "C:/Users/Farhan/Desktop/Sunday/backend/sunday/desktop"})
        ok = r["ok"] and r["count"] >= 2
    elif task_id in {65, 66, 67}:
        repo = tmp_path / "git_repo"
        repo.mkdir(parents=True, exist_ok=True)
        (repo / "README.md").write_text("sunday test\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(repo), "init"], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(repo), "config", "user.email", "test@sunday.local"], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(repo), "config", "user.name", "Sunday Test"], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(repo), "add", "README.md"], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(repo), "commit", "-m", "init"], check=True, capture_output=True)
        sub = {65: "status", 66: "branch", 67: "log"}[task_id]
        r = execute_pc_tool("git_command", {"subcommand": sub, "repo_path": str(repo)})
        ok = r["ok"]
    elif task_id == 68:
        r = execute_pc_tool("set_clipboard", {"text": "DEEP_CLIP_68"})
        ok = r["ok"] and fast_actor.get_clipboard_text() == "DEEP_CLIP_68"
    elif task_id == 69:
        fast_actor.set_clipboard_text("DEEP_CLIP_69")
        r = execute_pc_tool("get_clipboard", {})
        ok = r["ok"] and r["output"] == "DEEP_CLIP_69"
    elif task_id == 70:
        r = fast_actor.execute_fast_screen_command("what time is it", dry_run=False)
        ok = r["action"] == "time_now"
    elif task_id == 71:
        r = fast_actor.execute_fast_screen_command("what is today's date", dry_run=False)
        ok = r["action"] == "date_now"
    elif task_id == 72:
        r = fast_actor.execute_fast_screen_command("system status", dry_run=False)
        ok = r["action"] == "system_status" and "CPU" in r["summary"]
    elif task_id == 73:
        bh = _snapshot_hwnds()
        r = fast_actor.execute_fast_screen_command("open Sunday/backend folder", dry_run=False)
        ok = r["action"] == "open_folder"
        time.sleep(0.25)
        _close_new_windows(bh)
    elif task_id == 74:
        r = fast_actor.execute_fast_screen_command("take a screenshot", dry_run=False)
        sp = Path(r["target"])
        ok = r["action"] == "take_screenshot" and sp.is_file() and sp.stat().st_size > 1000
        if sp.is_file():
            sp.unlink(missing_ok=True)
    else:  # 75
        r = execute_multi_step_plan(
            [
                {"tool": "create_dir", "args": {"path": "m75"}},
                {"tool": "write_file", "args": {"path": "m75/f.txt", "content": "ok75"}},
                {"tool": "read_file", "args": {"path": "$last_path"}},
            ],
            base_dir=str(tmp_path),
        )
        ok = r["ok"] and "ok75" in r["last_output"]

    _record_metric("pc_ops", task_id, f"pc_{task_id}", bool(ok), r.get("latency_ms", 0.0))
    assert ok, f"[{task_id}] failed: {r}"


# =============================================================================
# BUCKET 4 (Tests 76-100): Deep Browsing Controls & Chains (Live PC)
# =============================================================================

@pytest.mark.parametrize(
    ("task_id", "cmd", "expected_action"),
    [
        (76, "open new tab", "new_tab"),
        (77, "next tab", "next_tab"),
        (78, "previous tab", "prev_tab"),
        (79, "first tab", "switch_tab"),
        (80, "second tab", "switch_tab"),
        (81, "last tab", "switch_tab"),
        (82, "close tab", "close_tab"),
        (83, "reopen closed tab", "reopen_tab"),
        (84, "focus address bar", "focus_address_bar"),
        (85, "refresh page", "refresh_page"),
        (86, "hard refresh page", "hard_refresh"),
        (87, "zoom in", "zoom_in"),
        (88, "zoom out", "zoom_out"),
        (89, "reset zoom", "zoom_reset"),
        (90, "scroll down 2 times", "scroll_down"),
        (91, "scroll up", "scroll_up"),
        (92, "scroll right", "scroll_right"),
        (93, "scroll left", "scroll_left"),
        (94, "scroll to bottom", "scroll_bottom"),
        (95, "scroll to top", "scroll_top"),
        (96, "scroll to comments", "scroll_to_section"),
        (97, "find on page Architecture", "find_on_page"),
        (98, "copy current url", "copy_url"),
        (99, "open browser extensions", "open_extensions"),
        (100, "scroll down and then zoom in", "chained_actions"),
    ],
)
def test_bucket4_deep_browsing_live(task_id: int, cmd: str, expected_action: str, rich_browser_session) -> None:
    _focus_rich_browser(rich_browser_session)
    if task_id == 82:
        fast_actor.execute_fast_screen_command("new tab", dry_run=False)
        time.sleep(0.15)
    if task_id == 98:
        fast_actor.execute_fast_screen_command("first tab", dry_run=False)
        time.sleep(0.2)
        fast_actor.set_clipboard_text("")
    res = fast_actor.execute_fast_screen_command(cmd, dry_run=False)
    ok = res.get("handled_fast") is True and res.get("action") == expected_action
    if task_id == 98:
        time.sleep(0.15)
        clip = fast_actor.get_clipboard_text().lower()
        ok = ok and any(p in clip for p in ("http", "file:", "brave://"))
    if task_id in {96, 97}:
        fast_actor.execute_fast_screen_command("press escape", dry_run=False)
    if task_id == 99:
        time.sleep(0.2)
        fast_actor.execute_fast_screen_command("close tab", dry_run=False)
    if task_id == 100:
        fast_actor.execute_fast_screen_command("reset zoom", dry_run=False)
    _record_metric("browsing", task_id, cmd, ok, res.get("latency_ms", 0.0))
    assert ok, f"[{task_id}] {cmd} -> {res}"


# =============================================================================
# BUCKET 5 (Tests 101-125): Clicking Specific UI Details (Live UIA)
# =============================================================================

@pytest.mark.parametrize(
    ("task_id", "cmd", "expected_title_tag", "expected_action"),
    [
        (101, "click Save Profile button", "HIT:save_profile", "tap_uia_control"),
        (102, "click Run Diagnostics button", "HIT:run_diagnostics", "tap_uia_control"),
        (103, "click Sync Workspace button", "HIT:sync_workspace", "tap_uia_control"),
        (104, "click Export Report button", "HIT:export_report", "tap_uia_control"),
        (105, "click Clear Cache button", "HIT:clear_cache", "tap_uia_control"),
        (106, "click Dark Mode checkbox", "HIT:chk_dark_mode", "tap_uia_control"),
        (107, "click Auto Sync checkbox", "HIT:chk_auto_sync", "tap_uia_control"),
        (108, "select Turbo Mode radio button", "HIT:rad_turbo", "tap_uia_control"),
        (109, "select Balanced Mode radio button", "HIT:rad_balanced", "tap_uia_control"),
        (110, "click Search Filter field", "HIT:inp_search", "tap_uia_control"),
        (111, "click Primary Documentation Link", "HIT:link_first", "tap_uia_control"),
        (112, "click Secondary Architecture Overview", "HIT:link_second", "tap_uia_control"),
        (113, "tap Save Profile", "HIT:save_profile", "tap_uia_control"),
        (114, "press Run Diagnostics button", "HIT:run_diagnostics", "tap_uia_control"),
        (115, "click Export Report", "HIT:export_report", "tap_uia_control"),
    ],
)
def test_bucket5_click_specific_ui_details_live(
    task_id: int,
    cmd: str,
    expected_title_tag: str,
    expected_action: str,
    rich_browser_session,
) -> None:
    _ensure_dashboard_tab(rich_browser_session)
    fast_actor.execute_fast_screen_command("scroll to top", dry_run=False)
    time.sleep(0.15)

    res = fast_actor.execute_fast_screen_command(cmd, dry_run=False)
    win_title = ""
    deadline = time.time() + 1.2
    while time.time() < deadline:
        win_title = _get_hwnd_title(int(rich_browser_session["hwnd"]))
        if expected_title_tag in win_title:
            break
        time.sleep(0.06)
    ok = (
        res.get("handled_fast") is True
        and res.get("action") == expected_action
        and expected_title_tag in win_title
    )
    _record_metric("uia_clicks", task_id, cmd, ok, res.get("latency_ms", 0.0))
    assert ok, f"[{task_id}] {cmd} -> {res}, window_title={win_title!r}"


@pytest.mark.parametrize("task_id", range(116, 126))
def test_bucket5_extra_uia_and_region_clicks_live(task_id: int, rich_browser_session) -> None:
    _ensure_dashboard_tab(rich_browser_session)
    fast_actor.execute_fast_screen_command("scroll to top", dry_run=False)
    time.sleep(0.12)

    if task_id == 116:
        res = fast_actor.execute_fast_screen_command("click on the first link", dry_run=False)
        ok = res["handled_fast"] and res["action"] == "tap_uia_control"
    elif task_id == 117:
        res = fast_actor.execute_fast_screen_command("click the second link", dry_run=False)
        ok = res["handled_fast"] and res["action"] == "tap_uia_control"
    elif task_id == 118:
        res = fast_actor.execute_fast_screen_command("switch to Sunday Release Notes tab", dry_run=False)
        ok = res["handled_fast"] and res["action"] == "switch_tab"
        time.sleep(0.15)
        fast_actor.execute_fast_screen_command("first tab", dry_run=False)
    elif task_id == 119:
        res = fast_actor.execute_fast_screen_command("switch to Sunday Deep UI tab", dry_run=False)
        ok = res["handled_fast"] and res["action"] == "switch_tab"
    elif task_id == 120:
        res = fast_actor.execute_fast_screen_command("click center", dry_run=False)
        ok = res["handled_fast"] and res["action"] == "tap_region"
    elif task_id == 121:
        res = fast_actor.execute_fast_screen_command("tap top left", dry_run=False)
        ok = res["handled_fast"] and res["action"] == "tap_region"
    elif task_id == 122:
        res = fast_actor.execute_fast_screen_command("tap top right", dry_run=False)
        ok = res["handled_fast"] and res["action"] == "tap_region"
    elif task_id == 123:
        res = fast_actor.execute_fast_screen_command("tap bottom left", dry_run=False)
        ok = res["handled_fast"] and res["action"] == "tap_region"
    elif task_id == 124:
        res = fast_actor.execute_fast_screen_command("click Region dropdown", dry_run=False)
        ok = res["handled_fast"] and res["action"] == "tap_uia_control"
        time.sleep(0.12)
        fast_actor.execute_fast_screen_command("press escape", dry_run=False)
    else:  # 125
        res = fast_actor.execute_fast_screen_command("right click center", dry_run=False)
        ok = res["handled_fast"] and res["action"] == "tap_region"
        time.sleep(0.12)
        fast_actor.execute_fast_screen_command("press escape", dry_run=False)

    _record_metric("uia_clicks", task_id, f"uia_{task_id}", bool(ok), res.get("latency_ms", 0.0))
    assert ok, f"[{task_id}] failed: {res}"


# =============================================================================
# BUCKET 6 (Tests 126-150): Live Screen Capture & Summarizing (Live PC)
# =============================================================================

@pytest.mark.asyncio
@pytest.mark.parametrize("task_id", range(126, 151))
async def test_bucket6_live_screen_capture_and_summarize(task_id: int, rich_browser_session, monkeypatch: pytest.MonkeyPatch) -> None:
    import importlib
    from sunday.api.routers.intelligence import voice_fast_assist

    app_mod = importlib.import_module("sunday.api.app")

    _focus_rich_browser(rich_browser_session)

    # Ensure deterministic grounded summary without hitting external paid APIs during automated 150-run
    class _ScreenAwareStubGw:
        async def generate(self, prompt: str, **kwargs):
            for line in prompt.splitlines():
                if line.startswith("ACTIVE FOREGROUND APP"):
                    return SimpleNamespace(text=f"Currently active: {line.split(':', 1)[1].strip()[:180]}")
            return SimpleNamespace(text="Currently viewing your active window.")

    monkeypatch.setattr(app_mod, "get_model_gateway", lambda: _ScreenAwareStubGw())

    if task_id in range(126, 134):
        # Live capture_fast_screen_context benchmarks across active tabs
        if task_id % 2 == 1:
            fast_actor.execute_fast_screen_command("first tab", dry_run=False)
        else:
            fast_actor.execute_fast_screen_command("second tab", dry_run=False)
        time.sleep(0.2)
        ctx = fast_actor.capture_fast_screen_context(include_screenshot_b64=True, include_controls=True)
        ok = (
            bool(ctx.get("window_title"))
            and ctx.get("process_name", "").lower() == "brave.exe"
            and isinstance(ctx.get("screenshot_b64"), str)
            and len(ctx["screenshot_b64"]) > 1000
            and len(ctx.get("controls") or []) >= 3
        )
        _record_metric("screen_summary", task_id, "capture_screen_ctx", ok, ctx.get("capture_ms", 0.0))
        assert ok, f"[{task_id}] capture failed: {list(ctx.keys())} title={ctx.get('window_title')!r} ctrls={len(ctx.get('controls') or [])}"
        return

    if task_id in range(134, 146):
        phrases = {
            134: "summarize this screen",
            135: "summarize this page",
            136: "summarize this article",
            137: "summarize this window",
            138: "summarize this document",
            139: "summarize this pdf",
            140: "summarize this tab",
            141: "describe my screen",
            142: "what is on my screen",
            143: "what's on my screen",
            144: "read my screen",
            145: "give me a summary of the current page",
        }
        t0 = time.perf_counter()
        res = await voice_fast_assist(
            {"transcript": f"Sunday, {phrases[task_id]}", "include_screen": True, "execute_actions": True},
            auth=SimpleNamespace(name="desktop"),
        )
        lat = (time.perf_counter() - t0) * 1000.0
        ok = (
            res.get("action") in {"summarize_screen", "screen_answer"}
            and "sunday" in res.get("reply", "").lower()
            and res.get("screen_context", {}).get("process_name", "").lower() == "brave.exe"
        )
        _record_metric("screen_summary", task_id, phrases[task_id], ok, lat)
        assert ok, f"[{task_id}] {phrases[task_id]} -> {res}"
        return

    if task_id in range(146, 149):
        sample_clip = (
            "Sunday executed 150 automated live tests on Windows Session 1 verifying Brave UIA clicks, "
            "window focus, file workflows, and screen summarization latency."
        )
        fast_actor.set_clipboard_text(sample_clip)

        class _ClipStubGw:
            async def generate(self, prompt: str, **kwargs):
                return SimpleNamespace(text="Summary: Sunday passed automated Windows Session 1 tests covering UIA, files, and summarization.")

        monkeypatch.setattr(app_mod, "get_model_gateway", lambda: _ClipStubGw())
        clip_phrases = {
            146: "summarize my clipboard",
            147: "summarize copied text",
            148: "explain what i copied",
        }
        t0 = time.perf_counter()
        res = await voice_fast_assist(
            {"transcript": f"Sunday, {clip_phrases[task_id]}", "include_screen": False},
            auth=SimpleNamespace(name="desktop"),
        )
        lat = (time.perf_counter() - t0) * 1000.0
        ok = res.get("action") == "summarize_clipboard" and "sunday" in res.get("reply", "").lower()
        _record_metric("screen_summary", task_id, clip_phrases[task_id], ok, lat)
        assert ok, f"[{task_id}] {res}"
        return

    # Tasks 149-150: Screen summary when Notepad is live foreground (different app context!)
    before_pids = _snapshot_pids()
    before_hwnds = _snapshot_hwnds()
    fast_actor.execute_fast_screen_command("open notepad", dry_run=False)
    nwin = _wait_for_new_window("notepad", before_hwnds, timeout=4.0) or fast_actor._find_window_by_name("notepad")
    assert nwin is not None
    fast_actor._force_foreground_window(int(nwin["hwnd"]))
    time.sleep(0.3)
    t0 = time.perf_counter()
    prompt = "Sunday, summarize this window" if task_id == 149 else "Sunday, what is on my screen"
    res = await voice_fast_assist(
        {"transcript": prompt, "include_screen": True},
        auth=SimpleNamespace(name="desktop"),
    )
    lat = (time.perf_counter() - t0) * 1000.0
    ok = (
        res.get("action") in {"summarize_screen", "screen_answer"}
        and "notepad" in res.get("screen_context", {}).get("process_name", "").lower()
        and "notepad" in res.get("reply", "").lower()
    )
    _kill_new_pids(before_pids, names={"notepad.exe"})
    _close_new_windows(before_hwnds)
    _record_metric("screen_summary", task_id, prompt, ok, lat)
    assert ok, f"[{task_id}] {res}"
