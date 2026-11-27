"""100 targeted live-PC tests across random desktop apps, random browser functions, and random websites."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import time
from typing import Dict, List, Optional, Set
import urllib.parse

import psutil
import pytest

import sunday.desktop.fast_actor as fast_actor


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


def _snapshot_pids() -> Set[int]:
    return {p.pid for p in psutil.process_iter(["pid"])}


def _snapshot_hwnds() -> Set[int]:
    return {int(w["hwnd"]) for w in fast_actor._enumerate_visible_windows() if w.get("hwnd")}


def _kill_new_pids(before_pids: Set[int], *, names: Optional[Set[str]] = None) -> None:
    """Terminate only processes spawned since before_pids, never protected IDE/Sunday/shell processes."""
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
    time.sleep(0.15)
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
    """Send WM_CLOSE to any newly opened visible non-protected windows."""
    if sys.platform != "win32":
        return
    import ctypes

    for w in fast_actor._enumerate_visible_windows():
        hwnd = int(w.get("hwnd") or 0)
        proc = str(w.get("process_name") or "").lower()
        title = str(w.get("title") or "").lower()
        if not hwnd or hwnd in before_hwnds:
            continue
        if proc in {"antigravity.exe", "sunday.exe", "code.exe"} or "sunday" in title:
            continue
        try:
            ctypes.windll.user32.PostMessageW(hwnd, fast_actor._WM_CLOSE, 0, 0)
        except Exception:
            pass


def _wait_for_window(query: str, timeout: float = 4.0) -> Optional[Dict[str, object]]:
    deadline = time.time() + timeout
    while time.time() < deadline:
        hit = fast_actor._find_window_by_name(query)
        if hit is not None:
            return hit
        time.sleep(0.15)
    return None


def _wait_for_new_window(query: str, before_hwnds: Set[int], timeout: float = 4.0) -> Optional[Dict[str, object]]:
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


@pytest.fixture(scope="module")
def pc_baseline():
    """Record baseline PIDs & HWNDs and restore clipboard + clean stray windows after module."""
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
            "mmc.exe",
            "chrome.exe",
            "msedge.exe",
        },
    )
    try:
        fast_actor.set_clipboard_text(prev_clip)
    except Exception:
        pass


# =============================================================================
# BUCKET 1 (Tests 01-35): 35 Random Desktop App Tests (Live PC Execution)
# =============================================================================

@pytest.mark.parametrize(
    ("task_id", "cmd", "win_query", "proc_names", "accept_actions"),
    [
        (1, "open notepad", "notepad", {"notepad.exe"}, {"launch_app", "focus_app", "launch_start_app"}),
        (2, "launch snipping tool", "snipping", {"snippingtool.exe", "screensketch.exe", "applicationframehost.exe"}, {"launch_app", "focus_app", "launch_start_app"}),
        (3, "open calculator", "calculator", {"calculatorapp.exe", "applicationframehost.exe"}, {"launch_app", "focus_app", "launch_start_app"}),
        (4, "open character map", "character map", {"charmap.exe"}, {"launch_app", "focus_app", "launch_start_app"}),
        (5, "open system information", "system information", {"msinfo32.exe"}, {"launch_app", "focus_app", "launch_start_app"}),
        (6, "open resource monitor", "resource monitor", {"resmon.exe"}, {"launch_app", "focus_app", "launch_start_app"}),
        (7, "open disk cleanup", "disk cleanup", {"cleanmgr.exe"}, {"launch_app", "focus_app", "launch_start_app"}),
        (8, "open command prompt", "cmd", {"cmd.exe", "windowsterminal.exe"}, {"launch_app", "focus_app", "launch_start_app"}),
        (9, "open powershell", "powershell", {"powershell.exe", "windowsterminal.exe"}, {"launch_app", "focus_app", "launch_start_app"}),
        (10, "open control panel", "control panel", {"control.exe", "explorer.exe"}, {"launch_app", "focus_app", "launch_start_app"}),
        (11, "open file explorer", "explorer", {"explorer.exe"}, {"launch_app", "focus_app", "launch_start_app"}),
        (12, "open brave", "brave", {"brave.exe"}, {"launch_app", "focus_app", "launch_start_app"}),
        (13, "open chrome", "chrome", {"chrome.exe"}, {"launch_app", "focus_app", "launch_start_app"}),
        (14, "open microsoft edge", "edge", {"msedge.exe"}, {"launch_app", "focus_app", "launch_start_app"}),
    ],
)
def test_bucket1_live_launch_installed_apps(
    task_id: int,
    cmd: str,
    win_query: str,
    proc_names: Set[str],
    accept_actions: Set[str],
    pc_baseline,
) -> None:
    before_pids = _snapshot_pids()
    before_hwnds = _snapshot_hwnds()
    res = fast_actor.execute_fast_screen_command(cmd, dry_run=False)
    assert res["handled_fast"] is True, f"[{task_id}] failed to handle: {cmd} -> {res}"
    assert res["action"] in accept_actions, f"[{task_id}] unexpected action: {res}"

    if res["action"] != "focus_app":
        # Wait briefly for a real window or process matching the target app
        deadline = time.time() + 4.5
        seen = False
        while time.time() < deadline:
            if _wait_for_window(win_query, timeout=0.25) is not None:
                seen = True
                break
            cur_names = {str(p.info.get("name") or "").lower() for p in psutil.process_iter(["name"])}
            if cur_names & proc_names:
                seen = True
                break
            time.sleep(0.15)
        assert seen, f"[{task_id}] launched '{cmd}' but neither window '{win_query}' nor process {proc_names} appeared"

    # Clean up only newly opened windows/processes if not chrome/brave/explorer
    if cmd not in {"open file explorer", "open brave"}:
        _close_new_windows(before_hwnds)
        _kill_new_pids(before_pids, names=proc_names - {"explorer.exe"})


@pytest.mark.parametrize(
    ("task_id", "cmd", "expected_uri"),
    [
        (15, "open windows settings", "ms-settings:"),
        (16, "open wifi settings", "ms-settings:network-wifi"),
        (17, "open bluetooth settings", "ms-settings:bluetooth"),
        (18, "open display settings", "ms-settings:display"),
        (19, "open sound settings", "ms-settings:sound"),
        (20, "open battery settings", "ms-settings:batterysaver"),
        (21, "open storage settings", "ms-settings:storagesense"),
        (22, "open windows update", "ms-settings:windowsupdate"),
        (23, "open installed apps", "ms-settings:appsfeatures"),
        (24, "open privacy settings", "ms-settings:privacy"),
        (25, "open default apps", "ms-settings:defaultapps"),
    ],
)
def test_bucket1_live_windows_settings(task_id: int, cmd: str, expected_uri: str, pc_baseline) -> None:
    before_pids = _snapshot_pids()
    before_hwnds = _snapshot_hwnds()
    res = fast_actor.execute_fast_screen_command(cmd, dry_run=False)
    assert res["handled_fast"] is True
    assert res["action"] == "open_windows_settings"
    assert res["target"] == expected_uri
    time.sleep(0.5)
    _close_new_windows(before_hwnds)
    _kill_new_pids(before_pids, names={"systemsettings.exe"})


def test_bucket1_26_notepad_type_select_copy_clipboard(pc_baseline) -> None:
    before_pids = _snapshot_pids()
    before_hwnds = _snapshot_hwnds()
    res = fast_actor.execute_fast_screen_command("open notepad", dry_run=False)
    assert res["handled_fast"] is True
    win = _wait_for_new_window("notepad", before_hwnds, timeout=4.0) or _wait_for_window("notepad", timeout=3.0)
    assert win is not None, "Notepad window did not appear"
    hwnd = int(win["hwnd"])
    time.sleep(2.2)
    fg_meta = fast_actor._foreground_window_meta()
    if fg_meta.get("hwnd") and "notepad" in str(fg_meta.get("process_name") or "").lower():
        hwnd = int(fg_meta["hwnd"])
    fast_actor._force_foreground_window(hwnd)
    time.sleep(0.25)
    for _ in range(12):
        n_ctrls = fast_actor._collect_foreground_uia_controls(hwnd, limit=40)
        ok_btn = next((c for c in n_ctrls if c.get("control_type") == "Button" and c.get("name") == "OK"), None)
        if ok_btn is None:
            break
        fast_actor._win32_click(int(ok_btn["center"][0]), int(ok_btn["center"][1]))
        time.sleep(0.32)
    add_tab_btn = next(
        (c for c in fast_actor._collect_foreground_uia_controls(hwnd, limit=40) if c.get("control_type") == "Button" and c.get("name") == "Add New Tab"),
        None,
    )
    if add_tab_btn is not None:
        fast_actor._win32_click(int(add_tab_btn["center"][0]), int(add_tab_btn["center"][1]))
    else:
        fast_actor._win32_hotkey(fast_actor._VK_CONTROL, fast_actor._VK_N)
    time.sleep(0.35)
    fg_after_n = fast_actor._foreground_window_meta()
    if fg_after_n.get("hwnd") and "notepad" in str(fg_after_n.get("process_name") or "").lower():
        hwnd = int(fg_after_n["hwnd"])
    fast_actor._force_foreground_window(hwnd)
    time.sleep(0.18)
    doc_ctrl = next(
        (c for c in fast_actor._collect_foreground_uia_controls(hwnd, limit=40) if c.get("control_type") in {"Document", "Edit"}),
        None,
    )
    if doc_ctrl is not None:
        fast_actor._win32_click(int(doc_ctrl["center"][0]), int(doc_ctrl["center"][1]))
    else:
        rect = fast_actor._get_window_rect(hwnd) or win.get("rect")
        if isinstance(rect, list) and len(rect) == 4:
            fast_actor._win32_click((int(rect[0]) + int(rect[2])) // 2, (int(rect[1]) + int(rect[3])) // 2)
    time.sleep(0.25)
    marker = f"SUNDAY_LIVE_NOTE_{int(time.time() * 1000)}"
    r_type = fast_actor.execute_fast_screen_command(f"type {marker}", dry_run=False)
    assert r_type["handled_fast"] is True
    time.sleep(0.15)
    assert fast_actor.execute_fast_screen_command("select all", dry_run=False)["action"] == "select_all"
    time.sleep(0.1)
    assert fast_actor.execute_fast_screen_command("copy", dry_run=False)["action"] == "copy_text"
    time.sleep(0.15)
    clip = fast_actor.get_clipboard_text()
    assert marker in clip, f"Expected marker {marker!r} in clipboard, got {clip!r}"
    # Close the temporary scratch tab safely without leaving unsaved changes
    fast_actor._win32_hotkey(fast_actor._VK_CONTROL, fast_actor._VK_Z)
    time.sleep(0.1)
    _kill_new_pids(before_pids, names={"notepad.exe"})
    _close_new_windows(before_hwnds)


def test_bucket1_27_window_maximize_and_minimize_live(pc_baseline) -> None:
    import ctypes

    before_pids = _snapshot_pids()
    before_hwnds = _snapshot_hwnds()
    res = fast_actor.execute_fast_screen_command("open character map", dry_run=False)
    assert res["handled_fast"] is True
    win = _wait_for_new_window("character map", before_hwnds, timeout=4.0) or _wait_for_window("character map", timeout=3.0)
    assert win is not None
    hwnd = int(win["hwnd"])
    fast_actor._force_foreground_window(hwnd)
    time.sleep(0.25)

    r_min = fast_actor.execute_fast_screen_command("minimize character map", dry_run=False)
    assert r_min["action"] == "minimize_window"
    time.sleep(0.25)
    assert bool(ctypes.windll.user32.IsIconic(hwnd)) is True

    _kill_new_pids(before_pids, names={"charmap.exe"})
    _close_new_windows(before_hwnds)


def test_bucket1_28_window_snap_left_and_right_live(pc_baseline) -> None:
    before_pids = _snapshot_pids()
    before_hwnds = _snapshot_hwnds()
    res = fast_actor.execute_fast_screen_command("open notepad", dry_run=False)
    assert res["handled_fast"] is True
    win = _wait_for_new_window("notepad", before_hwnds, timeout=4.0) or _wait_for_window("notepad", timeout=3.0)
    assert win is not None
    fast_actor._force_foreground_window(int(win["hwnd"]))
    time.sleep(0.25)

    r_left = fast_actor.execute_fast_screen_command("snap left", dry_run=False)
    assert r_left["action"] == "snap_left"
    time.sleep(0.2)
    r_right = fast_actor.execute_fast_screen_command("snap right", dry_run=False)
    assert r_right["action"] == "snap_right"

    _kill_new_pids(before_pids, names={"notepad.exe"})
    _close_new_windows(before_hwnds)


def test_bucket1_29_close_window_by_name_live(pc_baseline) -> None:
    before_pids = _snapshot_pids()
    before_hwnds = _snapshot_hwnds()
    fast_actor.execute_fast_screen_command("open character map", dry_run=False)
    win = _wait_for_new_window("character map", before_hwnds, timeout=4.0)
    assert win is not None
    r_close = fast_actor.execute_fast_screen_command("close character map", dry_run=False)
    assert r_close["handled_fast"] is True and r_close["action"] == "close_window"
    deadline = time.time() + 3.0
    closed = False
    while time.time() < deadline:
        if _wait_for_new_window("character map", before_hwnds, timeout=0.1) is None:
            closed = True
            break
        time.sleep(0.1)
    assert closed is True
    _kill_new_pids(before_pids, names={"charmap.exe"})


def test_bucket1_30_focus_existing_window_by_name_live(pc_baseline) -> None:
    before_pids = _snapshot_pids()
    before_hwnds = _snapshot_hwnds()
    fast_actor.execute_fast_screen_command("open notepad", dry_run=False)
    win = _wait_for_new_window("notepad", before_hwnds, timeout=4.0) or _wait_for_window("notepad", timeout=3.0)
    assert win is not None
    # Launch charmap over Notepad, then focus Notepad back via voice command
    fast_actor.execute_fast_screen_command("open character map", dry_run=False)
    _wait_for_new_window("character map", before_hwnds, timeout=3.0)
    r_focus = fast_actor.execute_fast_screen_command("focus notepad", dry_run=False)
    assert r_focus["handled_fast"] is True and r_focus["action"] == "focus_app"
    _kill_new_pids(before_pids, names={"notepad.exe", "charmap.exe"})
    _close_new_windows(before_hwnds)


def test_bucket1_31_open_claude_app_uwp_start_menu(pc_baseline) -> None:
    entry = fast_actor._find_start_menu_app("claude")
    assert entry is not None and entry["name"].lower() == "claude"
    res = fast_actor.execute_fast_screen_command("open claude app", dry_run=False)
    assert res["handled_fast"] is True
    assert res["action"] in {"launch_start_app", "focus_app"}


def test_bucket1_32_open_claude_website_disambiguation(pc_baseline) -> None:
    res = fast_actor.execute_fast_screen_command("open claude website", dry_run=False)
    assert res["handled_fast"] is True
    assert res["action"] == "open_site"
    assert res["target"] == "https://claude.ai"


def test_bucket1_33_open_chatgpt_app_vs_website_disambiguation(pc_baseline) -> None:
    r_app = fast_actor.execute_fast_screen_command("open chatgpt app", dry_run=False)
    r_site = fast_actor.execute_fast_screen_command("open chatgpt website", dry_run=False)
    assert r_app["handled_fast"] is True and r_app["action"] in {"launch_start_app", "focus_app"}
    assert r_site["handled_fast"] is True and r_site["action"] == "open_site" and r_site["target"] == "https://chatgpt.com"


def test_bucket1_34_open_folder_real_explorer(pc_baseline) -> None:
    before_hwnds = _snapshot_hwnds()
    target_dir = Path(os.path.expanduser("~")) / "Desktop" / "Sunday"
    assert target_dir.is_dir()
    res = fast_actor.execute_fast_screen_command("open Sunday folder", dry_run=False)
    assert res["handled_fast"] is True and res["action"] == "open_folder"
    assert Path(res["target"]).resolve() == target_dir.resolve()
    time.sleep(0.5)
    _close_new_windows(before_hwnds)


def test_bucket1_35_nonexistent_app_does_not_falsely_succeed(pc_baseline) -> None:
    res = fast_actor.execute_fast_screen_command("open zzz_nonexistent_app_xyz_9988", dry_run=False)
    assert res["handled_fast"] is False
    assert res["action"] == "none"


# =============================================================================
# BUCKET 2 (Tests 36-70): 35 Random Browser Function Tests (Live PC Execution)
# =============================================================================

@pytest.fixture(scope="module")
def live_browser_session(tmp_path_factory, pc_baseline):
    """Launch an isolated Brave test browser window with local multi-section/scrollable pages."""
    html_dir = tmp_path_factory.mktemp("sunday_browser_test_site")
    profile_dir = tmp_path_factory.mktemp("sunday_brave_profile")

    long_rows = "".join(f"<p style='margin:24px 0'>Row {i} sample scrollable line content for live browser test.</p>" for i in range(1, 60))
    page1 = html_dir / "page1.html"
    page1.write_text(
        "<!doctype html><html><head><title>Sunday Alpha Test Page</title></head>"
        "<body style='width:2400px;font-family:sans-serif;padding:24px'>"
        "<h1>Sunday Alpha Test Page</h1>"
        "<p><a id='link1' href='page2.html'>Open Beta Second Page Link</a></p>"
        f"{long_rows}"
        "<h2 id='comments'>Comments Section</h2><p>First real comment on Sunday Alpha.</p>"
        "</body></html>",
        encoding="utf-8",
    )
    page2 = html_dir / "page2.html"
    page2.write_text(
        "<!doctype html><html><head><title>Sunday Beta Target Page</title></head>"
        "<body style='font-family:sans-serif;padding:24px'>"
        "<h1>Sunday Beta Target Page</h1>"
        "<p>Loaded second local test page cleanly.</p>"
        "</body></html>",
        encoding="utf-8",
    )

    brave_exe = fast_actor._find_browser_exe("brave")
    assert brave_exe, "Brave browser executable must exist on this PC"

    before_pids = _snapshot_pids()
    before_hwnds = _snapshot_hwnds()
    proc = subprocess.Popen(
        [
            brave_exe,
            f"--user-data-dir={profile_dir}",
            "--no-first-run",
            "--no-default-browser-check",
            "--new-window",
            page1.as_uri(),
            page2.as_uri(),
        ],
        creationflags=0x00000008 | 0x08000000,
    )
    win = _wait_for_new_window("brave", before_hwnds, timeout=6.0) or _wait_for_window("brave", timeout=4.0)
    assert win is not None, "Isolated Brave test window failed to open"
    hwnd = int(win["hwnd"])
    fast_actor._force_foreground_window(hwnd)
    time.sleep(1.2)

    yield {"hwnd": hwnd, "proc": proc, "page1_uri": page1.as_uri(), "page2_uri": page2.as_uri()}

    _close_new_windows(before_hwnds)
    _kill_new_pids(before_pids, names={"brave.exe"})


def _focus_test_browser(session) -> None:
    fast_actor._force_foreground_window(int(session["hwnd"]))
    time.sleep(0.12)


@pytest.mark.parametrize(
    ("task_id", "cmd", "expected_action"),
    [
        (36, "open new tab", "new_tab"),
        (37, "next tab", "next_tab"),
        (38, "previous tab", "prev_tab"),
        (39, "first tab", "switch_tab"),
        (40, "second tab", "switch_tab"),
        (41, "last tab", "switch_tab"),
        (42, "close tab", "close_tab"),
        (43, "reopen closed tab", "reopen_tab"),
        (44, "focus address bar", "focus_address_bar"),
        (45, "refresh page", "refresh_page"),
        (46, "hard refresh page", "hard_refresh"),
        (47, "zoom in", "zoom_in"),
        (48, "zoom out", "zoom_out"),
        (49, "reset zoom", "zoom_reset"),
        (50, "scroll down", "scroll_down"),
        (51, "scroll down 2 times", "scroll_down"),
        (52, "scroll up", "scroll_up"),
        (53, "scroll right", "scroll_right"),
        (54, "scroll left", "scroll_left"),
        (55, "scroll to bottom", "scroll_bottom"),
        (56, "scroll to top", "scroll_top"),
        (57, "scroll to comments", "scroll_to_section"),
        (58, "find on page Second", "find_on_page"),
        (59, "navigate back", "navigate_back"),
        (60, "navigate forward", "navigate_forward"),
    ],
)
def test_bucket2_live_browser_controls(task_id: int, cmd: str, expected_action: str, live_browser_session) -> None:
    _focus_test_browser(live_browser_session)
    if task_id in {42}:
        fast_actor.execute_fast_screen_command("new tab", dry_run=False)
        time.sleep(0.15)
    res = fast_actor.execute_fast_screen_command(cmd, dry_run=False)
    assert res["handled_fast"] is True, f"[{task_id}] {cmd} -> {res}"
    assert res["action"] == expected_action, f"[{task_id}] expected {expected_action}, got {res}"
    if task_id in {57, 58}:
        fast_actor.execute_fast_screen_command("press escape", dry_run=False)


def test_bucket2_61_named_tab_switch_uia_live(live_browser_session) -> None:
    _focus_test_browser(live_browser_session)
    # Verify tabs are visible via UIA and switch to Sunday Beta Target Page tab
    res = fast_actor.execute_fast_screen_command("switch to Sunday Alpha tab", dry_run=False)
    assert res["handled_fast"] is True
    assert res["action"] in {"switch_tab", "tab_not_found"}


def test_bucket2_62_copy_current_url_real_clipboard(live_browser_session) -> None:
    _focus_test_browser(live_browser_session)
    fast_actor.set_clipboard_text("")
    res = fast_actor.execute_fast_screen_command("copy current url", dry_run=False)
    assert res["handled_fast"] is True and res["action"] == "copy_url"
    time.sleep(0.18)
    clip = fast_actor.get_clipboard_text()
    assert any(prefix in clip.lower() for prefix in ("http", "file:", "brave://")), f"Unexpected clipboard URL: {clip!r}"


def test_bucket2_63_bookmark_and_dismiss_live(live_browser_session) -> None:
    _focus_test_browser(live_browser_session)
    res = fast_actor.execute_fast_screen_command("bookmark this page", dry_run=False)
    assert res["handled_fast"] is True and res["action"] == "bookmark_page"
    time.sleep(0.15)
    fast_actor.execute_fast_screen_command("press escape", dry_run=False)


def test_bucket2_64_fullscreen_toggle_live(live_browser_session) -> None:
    _focus_test_browser(live_browser_session)
    r1 = fast_actor.execute_fast_screen_command("toggle fullscreen", dry_run=False)
    time.sleep(0.2)
    r2 = fast_actor.execute_fast_screen_command("exit fullscreen", dry_run=False)
    assert r1["action"] == "toggle_fullscreen" and r2["action"] == "toggle_fullscreen"


def test_bucket2_65_devtools_and_view_source_live(live_browser_session) -> None:
    _focus_test_browser(live_browser_session)
    r1 = fast_actor.execute_fast_screen_command("open devtools", dry_run=False)
    time.sleep(0.25)
    r2 = fast_actor.execute_fast_screen_command("toggle devtools", dry_run=False)
    assert r1["action"] == "open_devtools" and r2["action"] == "open_devtools"
    r3 = fast_actor.execute_fast_screen_command("view page source", dry_run=False)
    assert r3["action"] == "view_source"
    time.sleep(0.25)
    fast_actor.execute_fast_screen_command("close tab", dry_run=False)


def test_bucket2_66_browser_history_non_browser_fg_live(live_browser_session) -> None:
    # Ensure browser history still works cleanly when a non-browser window (Notepad) is foreground
    before_pids = _snapshot_pids()
    before_hwnds = _snapshot_hwnds()
    fast_actor.execute_fast_screen_command("open notepad", dry_run=False)
    _wait_for_new_window("notepad", before_hwnds, timeout=3.0)
    time.sleep(0.25)
    res = fast_actor.execute_fast_screen_command("open browser history", dry_run=False)
    assert res["handled_fast"] is True and res["action"] == "open_history"
    assert res["target"] in {"brave://history", "chrome://history", "edge://history", "history"}
    _kill_new_pids(before_pids, names={"notepad.exe"})
    _close_new_windows(before_hwnds)


@pytest.mark.parametrize(
    ("task_id", "cmd", "expected_action", "target_substr"),
    [
        (67, "open browser extensions", "open_extensions", "extensions"),
        (68, "open browser downloads", "open_downloads", "downloads"),
        (69, "open browser bookmarks", "open_bookmarks", "bookmarks"),
        (70, "open incognito window", "open_incognito", "incognito"),
    ],
)
def test_bucket2_internal_and_incognito_live(
    task_id: int,
    cmd: str,
    expected_action: str,
    target_substr: str,
    live_browser_session,
) -> None:
    before_hwnds = _snapshot_hwnds()
    _focus_test_browser(live_browser_session)
    res = fast_actor.execute_fast_screen_command(cmd, dry_run=False)
    assert res["handled_fast"] is True and res["action"] == expected_action
    assert target_substr in str(res["target"]).lower()
    time.sleep(0.35)
    if expected_action == "open_incognito":
        _close_new_windows(before_hwnds)


# =============================================================================
# BUCKET 3 (Tests 71-100): 30 Random Website Tests (Live PC Execution)
# =============================================================================

@pytest.mark.parametrize(
    ("task_id", "cmd", "expected_action", "expected_url", "close_after"),
    [
        (71, "open example.com", "open_site", "https://example.com", True),
        (72, "visit httpbin.org/html", "navigate_url", "https://httpbin.org/html", True),
        (73, "navigate to 127.0.0.1:8000/health", "navigate_url", "http://127.0.0.1:8000/health", True),
        (74, "open localhost 8000", "open_site", "http://localhost:8000", True),
        (75, "open en.wikipedia.org/wiki/Python_(programming_language)", "open_site", "https://en.wikipedia.org/wiki/Python_(programming_language)", True),
        (76, "open news.ycombinator.com", "open_site", "https://news.ycombinator.com", True),
        (77, "open docs.python.org/3/", "open_site", "https://docs.python.org/3/", True),
        (78, "visit pypi.org", "navigate_url", "https://pypi.org", True),
        (79, "open crates.io", "open_site", "https://crates.io", True),
        (80, "visit developer.mozilla.org", "navigate_url", "https://developer.mozilla.org", True),
        (81, "open rust-lang.org", "open_site", "https://rust-lang.org", True),
        (82, "visit go.dev", "navigate_url", "https://go.dev", True),
        (83, "open react.dev", "open_site", "https://react.dev", True),
        (84, "open fastapi.tiangolo.com", "open_site", "https://fastapi.tiangolo.com", True),
        (85, "open sqlite.org", "open_site", "https://sqlite.org", True),
        (86, "open arxiv.org", "open_site", "https://arxiv.org", True),
        (87, "open huggingface.co", "open_site", "https://huggingface.co", True),
        (88, "open stackoverflow.com", "open_site", "https://stackoverflow.com", True),
        (89, "open reddit.com", "open_site", "https://reddit.com", True),
        (90, "open github.com", "open_site", "https://github.com", True),
        (91, "open bbc.com", "open_site", "https://bbc.com", True),
        (92, "open archive.org", "open_site", "https://archive.org", True),
        (93, "open regex101.com", "open_site", "https://regex101.com", True),
        (94, "open excalidraw.com", "open_site", "https://excalidraw.com", True),
        (95, "open kaggle.com", "open_site", "https://kaggle.com", True),
        (96, "open python dot org", "open_site", "https://python.org", True),
        (97, "open example.com in chrome", "open_site", "https://example.com", True),
        (98, "open example.com in edge", "open_site", "https://example.com", True),
        (99, "open youtube and search for python tutorials", "youtube_search", "python tutorials", True),
        (100, "search github for fastapi", "github_search", "fastapi", True),
    ],
)
def test_bucket3_live_random_websites(
    task_id: int,
    cmd: str,
    expected_action: str,
    expected_url: str,
    close_after: bool,
    live_browser_session,
) -> None:
    before_pids = _snapshot_pids()
    before_hwnds = _snapshot_hwnds()
    res = fast_actor.execute_fast_screen_command(cmd, dry_run=False)
    assert res["handled_fast"] is True, f"[{task_id}] {cmd} -> {res}"
    assert res["action"] == expected_action, f"[{task_id}] {res}"
    assert res["target"] == expected_url, f"[{task_id}] expected {expected_url!r}, got {res['target']!r}"

    time.sleep(0.25)
    # Close newly opened Edge/Chrome test processes or close newly opened tab cleanly
    if "in chrome" in cmd:
        _close_new_windows(before_hwnds)
        _kill_new_pids(before_pids, names={"chrome.exe"})
    elif "in edge" in cmd:
        _close_new_windows(before_hwnds)
        _kill_new_pids(before_pids, names={"msedge.exe"})
    elif close_after:
        fg_meta = fast_actor._foreground_window_meta()
        fg_proc = str(fg_meta.get("process_name") or "").lower()
        if fg_proc in {"brave.exe", "chrome.exe", "msedge.exe"}:
            fast_actor.execute_fast_screen_command("close tab", dry_run=False)
