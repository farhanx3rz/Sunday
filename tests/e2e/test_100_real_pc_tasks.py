"""100 real-world multi-step PC user tasks benchmark across files, codebase, git, browser/UIA, OS, and live STT."""

from __future__ import annotations

import array
import importlib
import json
import os
from pathlib import Path
import struct
from types import SimpleNamespace
import webbrowser
import zipfile

import pytest
from PIL import Image

import sunday.desktop.fast_actor as fast_actor
from sunday.desktop.pc_actions import execute_multi_step_plan, execute_pc_tool, resolve_user_path
from sunday.voice import KokoroService, WhistleService


@pytest.fixture()
def pc_sandbox(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Redirect GUI popups/clicks to recorders while keeping ALL file, codebase, git, clipboard, screenshot, and STT real."""
    opened_urls: list[str] = []
    launched_apps: list[str] = []
    clicked_pts: list[tuple[int, int, str, bool]] = []
    hotkeys: list[tuple[int, ...]] = []
    typed_texts: list[str] = []
    posted_closes: list[tuple[int, int]] = []
    shown_windows: list[tuple[int, int]] = []
    locked_calls: list[bool] = []
    started_paths: list[str] = []
    forced_hwnds: list[int] = []

    monkeypatch.setattr(webbrowser, "open", lambda url: opened_urls.append(url) or True)
    monkeypatch.setattr(fast_actor, "_launch_local_app", lambda name: launched_apps.append(name) or name)
    monkeypatch.setattr(fast_actor, "_launch_start_menu_app", lambda entry: launched_apps.append(entry["name"]) or entry["target"])
    monkeypatch.setattr(
        fast_actor,
        "_win32_click",
        lambda x, y, button="left", double=False: clicked_pts.append((x, y, button, double)),
    )
    monkeypatch.setattr(fast_actor, "_win32_hotkey", lambda *vks: hotkeys.append(vks))
    monkeypatch.setattr(fast_actor, "_win32_scroll", lambda delta: None)
    monkeypatch.setattr(fast_actor, "_win32_type_text", lambda txt: typed_texts.append(txt))
    monkeypatch.setattr(fast_actor, "_force_foreground_window", lambda hwnd: forced_hwnds.append(int(hwnd)))
    monkeypatch.setattr(os, "startfile", lambda p: started_paths.append(str(p)), raising=False)
    monkeypatch.setattr(
        fast_actor.ctypes.windll.user32,
        "PostMessageW",
        lambda hwnd, msg, wp, lp: posted_closes.append((int(hwnd), int(msg))) or 1,
        raising=False,
    )
    monkeypatch.setattr(
        fast_actor.ctypes.windll.user32,
        "ShowWindow",
        lambda hwnd, cmd: shown_windows.append((int(hwnd), int(cmd))) or 1,
        raising=False,
    )
    monkeypatch.setattr(
        fast_actor.ctypes.windll.user32,
        "LockWorkStation",
        lambda: locked_calls.append(True) or 1,
        raising=False,
    )

    return SimpleNamespace(
        root=tmp_path,
        opened_urls=opened_urls,
        launched_apps=launched_apps,
        clicked_pts=clicked_pts,
        hotkeys=hotkeys,
        typed_texts=typed_texts,
        posted_closes=posted_closes,
        shown_windows=shown_windows,
        locked_calls=locked_calls,
        started_paths=started_paths,
        forced_hwnds=forced_hwnds,
    )


def _mock_browser_env(monkeypatch: pytest.MonkeyPatch, hwnd: int = 505, title: str = "YouTube - Brave"):
    fake_windows = [
        {
            "hwnd": 505,
            "title": "avengers doomsday trailer - YouTube - Brave",
            "process_name": "brave.exe",
            "class_name": "Chrome_WidgetWin_1",
            "app_name": "Brave Browser",
            "minimized": False,
            "rect": [0, 0, 1920, 1080],
        },
        {
            "hwnd": 606,
            "title": "Sunday - Antigravity IDE",
            "process_name": "Antigravity.exe",
            "class_name": "Chrome_WidgetWin_1",
            "app_name": "Antigravity IDE",
            "minimized": False,
            "rect": [0, 0, 1920, 1080],
        },
        {
            "hwnd": 707,
            "title": "Downloads",
            "process_name": "explorer.exe",
            "class_name": "CabinetWClass",
            "app_name": "File Explorer",
            "minimized": False,
            "rect": [100, 100, 1200, 800],
        },
    ]
    fake_controls = [
        {"name": "Google", "control_type": "TabItem", "center": [140, 18], "rect": [80, 4, 200, 32], "offscreen": False, "enabled": True},
        {"name": "WhatsApp", "control_type": "TabItem", "center": [300, 18], "rect": [240, 4, 360, 32], "offscreen": False, "enabled": True},
        {"name": "YouTube", "control_type": "TabItem", "center": [460, 18], "rect": [400, 4, 520, 32], "offscreen": False, "enabled": True},
        {"name": "Home", "control_type": "Hyperlink", "center": [60, 200], "rect": [10, 180, 110, 220], "offscreen": False, "enabled": True},
        {"name": "Shorts", "control_type": "Hyperlink", "center": [60, 250], "rect": [10, 230, 110, 270], "offscreen": False, "enabled": True},
        {"name": "Ghost Offscreen Link", "control_type": "Hyperlink", "center": [650, 320], "rect": [360, 260, 940, 380], "offscreen": True, "enabled": True},
        {"name": "Disabled Link", "control_type": "Hyperlink", "center": [650, 320], "rect": [360, 260, 940, 380], "offscreen": False, "enabled": False},
        {"name": "Avengers: Doomsday Official Doctor Doom Trailer (2026)", "control_type": "Hyperlink", "center": [650, 320], "rect": [360, 260, 940, 380], "offscreen": False, "enabled": True},
        {"name": "Avengers Doomsday Final Trailer Breakdown & Easter Eggs by New Rockstars", "control_type": "Hyperlink", "center": [650, 560], "rect": [360, 500, 940, 620], "offscreen": False, "enabled": True},
        {"name": "Third Quantum Physics Documentary Full HD", "control_type": "Hyperlink", "center": [650, 760], "rect": [360, 700, 940, 820], "offscreen": False, "enabled": True},
        {"name": "Send", "control_type": "Button", "center": [1820, 960], "rect": [1790, 940, 1850, 980], "offscreen": False, "enabled": True},
    ]
    monkeypatch.setattr(
        fast_actor,
        "_foreground_window_meta",
        lambda: {
            "hwnd": hwnd,
            "title": title,
            "process_name": "brave.exe" if hwnd == 505 else "Antigravity.exe",
            "class_name": "Chrome_WidgetWin_1",
            "app_name": "Brave Browser" if hwnd == 505 else "Antigravity IDE",
            "window_rect": [0, 0, 1920, 1080],
            "screen_width": 1920,
            "screen_height": 1080,
            "cursor": [500, 500],
            "visible_windows": fake_windows,
        },
    )
    monkeypatch.setattr(fast_actor, "_collect_foreground_uia_controls", lambda h, limit=250: fake_controls if int(h) == 505 else [fake_controls[0]])
    monkeypatch.setattr(fast_actor, "_collect_window_tabs", lambda h, limit=40: [c for c in fake_controls if c["control_type"] == "TabItem"] if int(h) == 505 else [{"name": "fast_actor.py", "control_type": "TabItem", "center": [200, 42], "rect": [140, 30, 260, 54]}])
    monkeypatch.setattr(fast_actor, "_find_start_menu_app", lambda t: {"name": "Spotify", "kind": "uwp", "target": "SpotifyAB!Spotify"} if "spotify" in t.lower() else None)


# =============================================================================
# CATEGORY A (Tasks 01-20): Real Filesystem & Directory Multi-Step Workflows
# =============================================================================

@pytest.mark.parametrize("task_id", range(1, 21))
def test_category_a_file_and_dir_workflows(task_id: int, pc_sandbox, monkeypatch: pytest.MonkeyPatch) -> None:
    base = str(pc_sandbox.root)

    if task_id == 1:
        res = execute_multi_step_plan([
            {"tool": "create_dir", "args": {"path": "proj/docs"}},
            {"tool": "write_file", "args": {"path": "proj/docs/readme.txt", "content": "Sunday v2.0"}},
            {"tool": "read_file", "args": {"path": "$last_path"}},
        ], base_dir=base)
        assert res["ok"] and res["verified"] and "Sunday v2.0" in res["last_output"]
    elif task_id == 2:
        res = execute_multi_step_plan([
            {"tool": "write_file", "args": {"path": "notes.txt", "content": "Line 1"}},
            {"tool": "append_file", "args": {"path": "notes.txt", "content": "Line 2"}},
            {"tool": "read_file", "args": {"path": "notes.txt"}},
        ], base_dir=base)
        assert res["ok"] and "Line 1\nLine 2" in res["last_output"]
    elif task_id == 3:
        res = execute_multi_step_plan([
            {"tool": "create_dir", "args": {"path": "alpha"}},
            {"tool": "write_file", "args": {"path": "alpha/config.json", "content": '{"always_on": true}'}},
            {"tool": "copy_file", "args": {"src": "alpha/config.json", "dst": "beta/config_copy.json"}},
            {"tool": "read_file", "args": {"path": "$last_path"}},
        ], base_dir=base)
        assert res["ok"] and json.loads(res["last_output"])["always_on"] is True
    elif task_id == 4:
        res = execute_multi_step_plan([
            {"tool": "write_file", "args": {"path": "draft.txt", "content": "move me"}},
            {"tool": "create_dir", "args": {"path": "archive"}},
            {"tool": "move_file", "args": {"src": "draft.txt", "dst": "archive/draft.txt"}},
            {"tool": "read_file", "args": {"path": "archive/draft.txt"}},
        ], base_dir=base)
        assert res["ok"] and not (pc_sandbox.root / "draft.txt").exists() and "move me" in res["last_output"]
    elif task_id == 5:
        res = execute_multi_step_plan([
            {"tool": "write_file", "args": {"path": "old_name.log", "content": "ok"}},
            {"tool": "rename_path", "args": {"src": "old_name.log", "new_name": "final_name.log"}},
            {"tool": "file_info", "args": {"path": "$last_path"}},
        ], base_dir=base)
        assert res["ok"] and (pc_sandbox.root / "final_name.log").is_file() and "bytes" in res["last_output"]
    elif task_id == 6:
        res = execute_multi_step_plan([
            {"tool": "write_file", "args": {"path": "bundle/a.txt", "content": "AAA"}},
            {"tool": "write_file", "args": {"path": "bundle/b.txt", "content": "BBB"}},
            {"tool": "zip_path", "args": {"src": "bundle", "dst_zip": "bundle.zip"}},
            {"tool": "unzip_path", "args": {"src_zip": "$last_path", "dst_dir": "extracted"}},
            {"tool": "read_file", "args": {"path": "extracted/bundle/b.txt"}},
        ], base_dir=base)
        assert res["ok"] and "BBB" in res["last_output"]
    elif task_id == 7:
        res = execute_multi_step_plan([
            {"tool": "write_file", "args": {"path": "temp.tmp", "content": "bye"}},
            {"tool": "delete_path", "args": {"path": "$last_path"}},
            {"tool": "list_dir", "args": {"path": "."}},
        ], base_dir=base)
        assert res["ok"] and not (pc_sandbox.root / "temp.tmp").exists()
    elif task_id == 8:
        res = execute_pc_tool("delete_path", {"path": r"C:\Windows"}, base_dir=base)
        assert res["ok"] is False and "protected" in res["summary"].lower()
    elif task_id == 9:
        res = execute_multi_step_plan([
            {"tool": "write_file", "args": {"path": "sub/x1.py", "content": "x=1"}},
            {"tool": "write_file", "args": {"path": "sub/x2.md", "content": "# md"}},
            {"tool": "find_files", "args": {"root": ".", "ext": "py"}},
        ], base_dir=base)
        assert res["ok"] and res["steps"][-1]["count"] == 1 and "x1.py" in res["last_output"]
    elif task_id == 10:
        res = execute_multi_step_plan([
            {"tool": "create_dir", "args": {"path": "metrics"}},
            {"tool": "write_file", "args": {"path": "metrics/data.csv", "content": "k,v\na,1\nb,2\nc,3"}},
            {"tool": "file_info", "args": {"path": "$last_path"}},
        ], base_dir=base)
        assert res["ok"] and res["steps"][-1]["lines"] == 4
    elif task_id == 11:
        res = fast_actor.execute_fast_screen_command(
            f"create a folder called voicesandbox in {base} and write file {base}/voicesandbox/hello.txt with text hi_sunday"
        )
        assert res["handled_fast"] is True and res["action"] == "chained_actions"
        assert (pc_sandbox.root / "voicesandbox" / "hello.txt").read_text(encoding="utf-8") == "hi_sunday"
        assert fast_actor.execute_fast_screen_command(f"create a folder called via_voice in {base}")["handled_fast"] is True
        assert (pc_sandbox.root / "via_voice").is_dir()
    elif task_id == 12:
        (pc_sandbox.root / "sample_notes.txt").write_text("alpha beta gamma", encoding="utf-8")
        r = fast_actor.execute_fast_screen_command(f"read file {pc_sandbox.root / 'sample_notes.txt'}")
        assert r["handled_fast"] and "alpha beta gamma" in r["output"]
    elif task_id == 13:
        (pc_sandbox.root / "d1").mkdir()
        (pc_sandbox.root / "d1" / "one.txt").write_text("1", encoding="utf-8")
        (pc_sandbox.root / "d1" / "two.txt").write_text("2", encoding="utf-8")
        r = fast_actor.execute_fast_screen_command(f"list files in {pc_sandbox.root / 'd1'}")
        assert r["handled_fast"] and r["count"] == 2
    elif task_id == 14:
        src = pc_sandbox.root / "orig.txt"
        src.write_text("copy_payload", encoding="utf-8")
        dst = pc_sandbox.root / "dup.txt"
        r = fast_actor.execute_fast_screen_command(f"copy file {src} to {dst}")
        assert r["handled_fast"] and dst.read_text(encoding="utf-8") == "copy_payload"
    elif task_id == 15:
        src = pc_sandbox.root / "ren.txt"
        src.write_text("r", encoding="utf-8")
        r = fast_actor.execute_fast_screen_command(f"rename file {src} to renamed.txt")
        assert r["handled_fast"] and (pc_sandbox.root / "renamed.txt").is_file()
    elif task_id == 16:
        src = pc_sandbox.root / "packme"
        src.mkdir()
        (src / "f.txt").write_text("zipdata", encoding="utf-8")
        r = fast_actor.execute_fast_screen_command(f"zip folder {src}")
        assert r["handled_fast"] and zipfile.is_zipfile(pc_sandbox.root / "packme.zip")
    elif task_id == 17:
        (pc_sandbox.root / "a").mkdir()
        (pc_sandbox.root / "a" / "target_99.txt").write_text("found", encoding="utf-8")
        r = fast_actor.execute_fast_screen_command(f"find files matching target_99 in {pc_sandbox.root}")
        assert r["handled_fast"] and r["count"] == 1
    elif task_id == 18:
        f = pc_sandbox.root / "sized.txt"
        f.write_bytes(b"12345\n67890")
        r = fast_actor.execute_fast_screen_command(f"file info for {f}")
        assert r["handled_fast"] and r["size_bytes"] == 11 and r["lines"] == 2
    elif task_id == 19:
        p = resolve_user_path("Downloads")
        assert p.name.lower() == "downloads" and p.is_absolute()
        p2 = resolve_user_path("sunday/backend/sunday/desktop/pc_actions.py")
        assert p2.is_file()
    elif task_id == 20:
        res = execute_multi_step_plan([
            {"tool": "create_dir", "args": {"path": "tree/l1/l2"}},
            {"tool": "write_file", "args": {"path": "tree/l1/l2/deep.txt", "content": "deep"}},
            {"tool": "copy_file", "args": {"src": "tree", "dst": "tree_backup"}},
            {"tool": "delete_path", "args": {"path": "tree"}},
            {"tool": "read_file", "args": {"path": "tree_backup/l1/l2/deep.txt"}},
        ], base_dir=base)
        assert res["ok"] and not (pc_sandbox.root / "tree").exists() and "deep" in res["last_output"]


# =============================================================================
# CATEGORY B (Tasks 21-40): Real Codebase, Git & Dev Workflows on Sunday Repo
# =============================================================================


def _init_temp_git_repo_if_missing(tmp_root: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    import subprocess
    import sunday.desktop.pc_actions as pc_actions

    if (pc_actions._REPO_ROOT / ".git").exists():
        return pc_actions._REPO_ROOT
    repo = tmp_root / "git_sandbox"
    repo.mkdir(parents=True, exist_ok=True)
    (repo / "README.md").write_text("Sunday test repo\n", encoding="utf-8")
    creation = 0x08000000 if os.name == "nt" else 0
    for cmd in (
        ["git", "init"],
        ["git", "config", "user.email", "test@sunday.local"],
        ["git", "config", "user.name", "Sunday Test"],
        ["git", "add", "README.md"],
        ["git", "commit", "-m", "Initial commit"],
    ):
        subprocess.run(cmd, cwd=str(repo), capture_output=True, check=True, creationflags=creation)
    monkeypatch.setattr(pc_actions, "_REPO_ROOT", repo)
    return repo


@pytest.mark.parametrize("task_id", range(21, 41))
def test_category_b_codebase_git_and_dev_workflows(task_id: int, pc_sandbox, monkeypatch: pytest.MonkeyPatch) -> None:
    out_base = str(pc_sandbox.root)

    if task_id in {21, 22, 23, 33}:
        _init_temp_git_repo_if_missing(pc_sandbox.root, monkeypatch)

    if task_id == 21:
        r = fast_actor.execute_fast_screen_command("git status")
        assert r["handled_fast"] and r["ok"]
    elif task_id == 22:
        r = fast_actor.execute_fast_screen_command("git branch")
        assert r["handled_fast"] and r["ok"] and bool(r["output"])
    elif task_id == 23:
        r = fast_actor.execute_fast_screen_command("git log")
        assert r["handled_fast"] and r["ok"] and len(r["output"]) > 0
    elif task_id == 24:
        r = fast_actor.execute_fast_screen_command("search codebase for HostWakeMonitor in sunday/backend/sunday/desktop")
        assert r["handled_fast"] and r["count"] >= 1
    elif task_id == 25:
        r = fast_actor.execute_fast_screen_command("grep VoiceSessionManager in sunday/backend/sunday/voice")
        assert r["handled_fast"] and r["count"] >= 1
    elif task_id == 26:
        r = execute_pc_tool("grep_code", {"query": "set_always_on_mode", "root": "sunday/apps/desktop/src-tauri/src"})
        assert r["ok"] and r["count"] >= 2
    elif task_id == 27:
        r = execute_pc_tool("grep_code", {"query": "_normalize_pcm_wav", "root": "sunday/backend/sunday/voice"})
        assert r["ok"] and r["count"] >= 2
    elif task_id == 28:
        r = execute_pc_tool("grep_code", {"query": "execute_multi_step_plan", "root": "sunday/backend/sunday"})
        assert r["ok"] and r["count"] >= 2
    elif task_id == 29:
        r = execute_pc_tool("find_files", {"root": "sunday/apps/desktop/src/components", "query": "Wake", "ext": "tsx"})
        assert r["ok"] and any("WakeWordOrb.tsx" in m for m in r["matches"])
    elif task_id == 30:
        r = execute_pc_tool("read_file", {"path": "sunday/apps/desktop/src-tauri/Cargo.toml"})
        assert r["ok"] and "sunday_tauri" in r["output"]
    elif task_id == 31:
        r = execute_pc_tool("read_file", {"path": "sunday/apps/desktop/package.json"})
        assert r["ok"] and "vitest" in r["output"]
    elif task_id == 32:
        r = execute_multi_step_plan([
            {"tool": "grep_code", "args": {"query": "class HostWakeMonitor", "root": "sunday/backend/sunday/desktop"}},
            {"tool": "write_file", "args": {"path": f"{out_base}/sym_report.txt", "content": "$last_output"}},
            {"tool": "read_file", "args": {"path": "$last_path"}},
        ])
        assert r["ok"] and "fast_actor.py" in r["last_output"]
    elif task_id == 33:
        r = execute_multi_step_plan([
            {"tool": "git_command", "args": {"subcommand": "branch"}},
            {"tool": "write_file", "args": {"path": f"{out_base}/branch.txt", "content": "$last_output"}},
            {"tool": "file_info", "args": {"path": "$last_path"}},
        ])
        assert r["ok"] and r["steps"][-1]["size_bytes"] > 0
    elif task_id == 34:
        r = execute_pc_tool("run_command", {"command": r'& "C:\Users\Farhan\AppData\Local\Programs\Python\Python312\python.exe" -c "print(6*7)"'})
        assert r["ok"] and "42" in r["output"]
    elif task_id == 35:
        r = execute_pc_tool("run_command", {"command": r'& "C:\Users\Farhan\AppData\Local\Programs\Python\Python312\python.exe" -m pytest --version'})
        assert r["ok"] and "pytest" in r["output"].lower()
    elif task_id == 36:
        r = execute_pc_tool("run_command", {"command": "Remove-Item -Recurse C:\\ -Force; rm -rf /"})
        assert r["ok"] is False and "Blocked" in r["summary"]
    elif task_id == 37:
        r = execute_pc_tool("git_command", {"subcommand": "push --force"})
        assert r["ok"] is False
    elif task_id == 38:
        r = execute_pc_tool("list_dir", {"path": "sunday/backend/sunday/desktop", "pattern": "*.py"})
        assert r["ok"] and any("pc_actions.py" in it["name"] for it in r["items"])
    elif task_id == 39:
        r = execute_pc_tool("grep_code", {"query": "always_on", "root": "sunday/apps/desktop/src", "glob": "*.tsx"})
        assert r["ok"] and r["count"] >= 1
    elif task_id == 40:
        r = execute_multi_step_plan([
            {"tool": "find_files", "args": {"root": "sunday/backend/sunday/voice", "ext": "py"}},
            {"tool": "write_file", "args": {"path": f"{out_base}/voice_files.txt", "content": "$last_output"}},
            {"tool": "zip_path", "args": {"src": "$last_path", "dst_zip": f"{out_base}/voice_files.zip"}},
        ])
        assert r["ok"] and zipfile.is_zipfile(pc_sandbox.root / "voice_files.zip")


# =============================================================================
# CATEGORY C (Tasks 41-60): Browser, URL, Search, Tab & DPI/UIA Click Workflows
# =============================================================================

@pytest.mark.parametrize("task_id", range(41, 61))
def test_category_c_browser_and_uia_workflows(task_id: int, pc_sandbox, monkeypatch: pytest.MonkeyPatch) -> None:
    _mock_browser_env(monkeypatch, hwnd=505, title="avengers doomsday trailer - YouTube - Brave")

    if task_id == 41:
        r = fast_actor.execute_fast_screen_command("open GitHub")
        assert r["action"] == "open_site" and pc_sandbox.opened_urls[-1] == "https://github.com"
    elif task_id == 42:
        r = fast_actor.execute_fast_screen_command("navigate to stackoverflow dot com")
        assert r["action"] == "navigate_url" and pc_sandbox.opened_urls[-1] == "https://stackoverflow.com"
    elif task_id == 43:
        r = fast_actor.execute_fast_screen_command("open perplexity dot ai")
        assert r["action"] == "open_site" and "perplexity.ai" in pc_sandbox.opened_urls[-1]
    elif task_id == 44:
        r = fast_actor.execute_fast_screen_command("search for python asyncio tutorial")
        assert r["action"] == "brave_search" and "search.brave.com/search?q=python+asyncio+tutorial" in pc_sandbox.opened_urls[-1]
    elif task_id == 45:
        r = fast_actor.execute_fast_screen_command("Can you search for Avengers Doomsday on YouTube?")
        assert r["action"] == "youtube_search" and "youtube.com/results?search_query=avengers+doomsday" in pc_sandbox.opened_urls[-1]
    elif task_id == 46:
        r = fast_actor.execute_fast_screen_command("search Google for Windows UI Automation InvokePattern")
        assert r["action"] == "google_search" and "google.com/search?q=" in pc_sandbox.opened_urls[-1]
    elif task_id == 47:
        r = fast_actor.execute_fast_screen_command("search github for faster-whisper")
        assert r["action"] == "github_search" and "github.com/search?q=faster-whisper" in pc_sandbox.opened_urls[-1]
    elif task_id == 48:
        r = fast_actor.execute_fast_screen_command("open Brave and then go to ChatGPT")
        assert r["action"] == "chained_actions" and pc_sandbox.opened_urls[-1] == "https://chatgpt.com"
    elif task_id == 49:
        r = fast_actor.execute_fast_screen_command("click on the first video")
        assert r["action"] == "tap_uia_control" and "Official Doctor Doom Trailer" in r["target"] and pc_sandbox.clicked_pts[-1][:2] == (650, 320)
    elif task_id == 50:
        r = fast_actor.execute_fast_screen_command("click on the second link")
        assert r["action"] == "tap_uia_control" and "Final Trailer Breakdown" in r["target"] and pc_sandbox.clicked_pts[-1][:2] == (650, 560)
    elif task_id == 51:
        r = fast_actor.execute_fast_screen_command("open the third video")
        assert r["action"] == "tap_uia_control" and "Quantum Physics" in r["target"] and pc_sandbox.clicked_pts[-1][:2] == (650, 760)
    elif task_id == 52:
        r = fast_actor.execute_fast_screen_command("click on Fine and Trailer Breakdown")
        assert r["action"] == "tap_uia_control" and "Final Trailer Breakdown" in r["target"]
    elif task_id == 53:
        r = fast_actor.execute_fast_screen_command("Open Doctor doomsday video")
        assert r["action"] == "tap_uia_control" and "Official Doctor Doom Trailer" in r["target"]
    elif task_id == 54:
        # Ghost offscreen / disabled / out-of-window controls must NEVER be selected
        filtered = fast_actor._filter_valid_uia_controls(
            [
                {"name": "Ghost", "control_type": "Button", "center": [50, 50], "rect": [10, 10, 90, 90], "offscreen": True, "enabled": True},
                {"name": "Ghost", "control_type": "Button", "center": [50, 50], "rect": [10, 10, 90, 90], "offscreen": False, "enabled": False},
                {"name": "Ghost", "control_type": "Button", "center": [2500, 50], "rect": [2450, 10, 2550, 90], "offscreen": False, "enabled": True},
            ],
            window_rect=[0, 0, 1920, 1080],
        )
        assert filtered == []
    elif task_id == 55:
        _mock_browser_env(monkeypatch, hwnd=606, title="Sunday - Antigravity IDE")
        r = fast_actor.execute_fast_screen_command("switch to WhatsApp tab")
        assert r["action"] == "switch_tab" and 505 in pc_sandbox.forced_hwnds and pc_sandbox.clicked_pts[-1][:2] == (300, 18)
    elif task_id == 56:
        r = fast_actor.execute_fast_screen_command("switch to second tab")
        assert r["action"] == "switch_tab" and pc_sandbox.clicked_pts[-1][:2] == (300, 18)
    elif task_id == 57:
        r = fast_actor.execute_fast_screen_command("next tab and then refresh the page")
        assert r["action"] == "chained_actions" and r["steps"] == ["next_tab", "refresh_page"]
    elif task_id == 58:
        r = fast_actor.execute_fast_screen_command("close the WhatsApp tab")
        assert r["action"] == "close_named_tab" and pc_sandbox.clicked_pts[-1][2] == "middle"
    elif task_id == 59:
        r = fast_actor.execute_fast_screen_command("go back and then scroll down")
        assert r["action"] == "chained_actions" and r["steps"] == ["navigate_back", "scroll_down"]
    elif task_id == 60:
        # Live desktop window enumeration returns cleanly + real name-based window matching works
        wins = fast_actor._enumerate_visible_windows()
        assert isinstance(wins, list)
        sample_wins = [
            {"hwnd": 11, "title": "Home", "process_name": "explorer.exe", "class_name": "CabinetWClass", "app_name": "File Explorer"},
            {"hwnd": 22, "title": "YouTube - Brave", "process_name": "brave.exe", "class_name": "Chrome_WidgetWin_1", "app_name": "Brave Browser"},
        ]
        assert fast_actor._find_window_by_name("File Explorer", sample_wins)["hwnd"] == 11
        assert fast_actor._find_window_by_name("Brave", sample_wins)["hwnd"] == 22


# =============================================================================
# CATEGORY D (Tasks 61-80): Real OS, Apps, Clipboard, Screenshot, Telemetry & Always-On
# =============================================================================

@pytest.mark.parametrize("task_id", range(61, 81))
def test_category_d_os_clipboard_screenshot_and_telemetry(task_id: int, pc_sandbox, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    if task_id >= 63:
        _mock_browser_env(monkeypatch, hwnd=505, title="YouTube - Brave")

    if task_id == 61:
        apps = fast_actor._index_windows_start_apps()
        assert isinstance(apps, list) and len(apps) >= 10
    elif task_id == 62:
        apps = fast_actor._index_windows_start_apps()
        assert any(fast_actor._find_start_menu_app(name, entries=apps) for name in ("Notepad", "Paint", "Edge", "PowerShell"))
    elif task_id == 63:
        r = fast_actor.execute_fast_screen_command("open Spotify")
        assert r["action"] == "launch_start_app" and "Spotify" in pc_sandbox.launched_apps
    elif task_id == 64:
        r = fast_actor.execute_fast_screen_command("minimize Brave")
        assert r["action"] == "minimize_window" and (505, fast_actor._SW_MINIMIZE) in pc_sandbox.shown_windows
    elif task_id == 65:
        r = fast_actor.execute_fast_screen_command("maximize File Explorer")
        assert r["action"] == "maximize_window" and (707, fast_actor._SW_MAXIMIZE) in pc_sandbox.shown_windows
    elif task_id == 66:
        r = fast_actor.execute_fast_screen_command("close File Explorer")
        assert r["action"] == "close_window" and (707, fast_actor._WM_CLOSE) in pc_sandbox.posted_closes
    elif task_id == 67:
        r = fast_actor.execute_fast_screen_command("navigate to Downloads folder in File Explorer")
        assert r["action"] == "open_folder" and 707 in pc_sandbox.forced_hwnds and any("downloads" in t.lower() for t in pc_sandbox.typed_texts)
    elif task_id == 68:
        # Real Windows clipboard round-trip
        marker = f"Sunday_Real_Clip_{os.getpid()}"
        r = execute_multi_step_plan([
            {"tool": "set_clipboard", "args": {"text": marker}},
            {"tool": "get_clipboard", "args": {}},
        ])
        assert r["ok"] and marker in r["last_output"]
    elif task_id == 69:
        r = execute_multi_step_plan([
            {"tool": "set_clipboard", "args": {"text": "saved_clip_payload"}},
            {"tool": "get_clipboard", "args": {}},
            {"tool": "write_file", "args": {"path": f"{pc_sandbox.root}/clip.txt", "content": "$last_output"}},
            {"tool": "read_file", "args": {"path": "$last_path"}},
        ])
        assert r["ok"] and "saved_clip_payload" in r["last_output"]
    elif task_id == 70:
        # Live screenshot capture: uses real mss when display available; PIL fallback if headless Session 0
        from PIL import ImageGrab

        orig_grab = ImageGrab.grab

        def _session_safe_grab(*a, **kw):
            try:
                return orig_grab(*a, **kw)
            except Exception:
                return Image.new("RGB", (1920, 1080), color=(15, 23, 42))

        monkeypatch.setattr(ImageGrab, "grab", _session_safe_grab)
        r = fast_actor.execute_fast_screen_command("take a screenshot")
        assert r["action"] == "take_screenshot" and Path(r["target"]).is_file()
        try:
            with Image.open(r["target"]) as im:
                assert im.width >= 640 and im.height >= 480
        finally:
            Path(r["target"]).unlink(missing_ok=True)
    elif task_id == 71:
        r = fast_actor.execute_fast_screen_command("system status")
        assert r["action"] == "system_status" and "cpu" in r["summary"].lower() and "memory" in r["summary"].lower()
    elif task_id == 72:
        assert fast_actor.execute_fast_screen_command("what time is it")["action"] == "time_now"
    elif task_id == 73:
        assert fast_actor.execute_fast_screen_command("what is today's date")["action"] == "date_now"
    elif task_id == 74:
        r = fast_actor.execute_fast_screen_command("turn up the volume and then mute")
        assert r["action"] == "chained_actions" and r["steps"] == ["volume_up", "volume_mute"]
    elif task_id == 75:
        r = fast_actor.execute_fast_screen_command("pause music and then snap left")
        assert r["action"] == "chained_actions" and r["steps"] == ["media_play_pause", "snap_left"]
    elif task_id == 76:
        r = fast_actor.execute_fast_screen_command("select all and then copy")
        assert r["action"] == "chained_actions" and r["steps"] == ["select_all", "copy_text"]
    elif task_id == 77:
        r = fast_actor.execute_fast_screen_command("show desktop")
        assert r["action"] == "show_desktop" and (fast_actor._VK_LWIN, fast_actor._VK_D) in pc_sandbox.hotkeys
    elif task_id == 78:
        r = fast_actor.execute_fast_screen_command("lock my computer")
        assert r["action"] == "lock_screen" and pc_sandbox.locked_calls == [True]
    elif task_id == 79:
        mon = fast_actor.HostWakeMonitor()
        mon.begin_thinking()
        assert mon._thinking is True
        mon.end_thinking()
        assert mon._thinking is False and 0.014 <= mon.compute_barge_in_threshold(0.004, 0.002) <= 0.03
    elif task_id == 80:
        from sunday.voice import VoiceSessionManager

        cfg_p = tmp_path / "ao.json"
        monkeypatch.setenv("SUNDAY_WAKE_CONFIG_FILE", str(cfg_p))
        m1 = VoiceSessionManager()
        m1.update_wake_config({"always_on": False})
        m2 = VoiceSessionManager()
        assert m2.get_wake_config()["always_on"] is False


# =============================================================================
# CATEGORY E (Tasks 81-100): Real Audio STT (Kokoro -> Peak Norm -> small.en) & Tier-2 Plans
# =============================================================================

_SHARED_KOKORO = None
_SHARED_WHISTLE = None


def _get_real_audio_engines():
    global _SHARED_KOKORO, _SHARED_WHISTLE
    if _SHARED_KOKORO is None:
        _SHARED_KOKORO = KokoroService()
    if _SHARED_WHISTLE is None:
        _SHARED_WHISTLE = WhistleService()
    return _SHARED_KOKORO, _SHARED_WHISTLE


def _attenuate_wav(wav_bytes: bytes, scale: float) -> bytes:
    data_pos = wav_bytes.find(b"data")
    assert data_pos >= 0
    pcm = wav_bytes[data_pos + 8 :]
    arr = array.array("h")
    arr.frombytes(pcm[: len(pcm) - (len(pcm) % 2)])
    att = array.array("h", (int(s * scale) for s in arr))
    return wav_bytes[: data_pos + 8] + att.tobytes()


@pytest.mark.asyncio
@pytest.mark.parametrize("task_id", range(81, 101))
async def test_category_e_real_stt_recovery_and_tier2_plans(task_id: int, pc_sandbox, monkeypatch: pytest.MonkeyPatch) -> None:
    _mock_browser_env(monkeypatch, hwnd=505, title="avengers doomsday trailer - YouTube - Brave")
    if task_id in {85, 96}:
        _init_temp_git_repo_if_missing(pc_sandbox.root, monkeypatch)
    if task_id == 99:
        from PIL import ImageGrab

        orig_grab = ImageGrab.grab

        def _session_safe_grab(*a, **kw):
            try:
                return orig_grab(*a, **kw)
            except Exception:
                return Image.new("RGB", (1920, 1080), color=(15, 23, 42))

        monkeypatch.setattr(ImageGrab, "grab", _session_safe_grab)

    if task_id in {81, 82, 83, 84, 85}:
        kokoro, whistle = _get_real_audio_engines()
        assert whistle._whisper_model is not None
        assert whistle._whisper_model_name == "small.en"
        spoken_map = {
            81: ("Sunday, open Brave", "brave"),
            82: ("Sunday, close File Explorer", "file explorer"),
            83: ("Sunday, search YouTube for jazz music", "youtube"),
            84: ("Sunday, click on the first video", "first"),
            85: ("Sunday, check git status", "git status"),
        }
        phrase, expected_kw = spoken_map[task_id]
        wav = kokoro.synthesize_wav(phrase)
        # Task 85 tests very quiet (-24dB) mic capture + _normalize_pcm_wav peak normalization!
        if task_id == 85:
            wav = _attenuate_wav(wav, 0.06)
        stt = await whistle.transcribe(wav, "en")
        txt = stt["text"].lower()
        assert expected_kw in txt or "sunday" in txt
        parsed = fast_actor.parse_wake_utterance(stt["text"])
        assert parsed["wake_detected"] is True
        cmd = parsed["command"] or stt["text"]
        res = fast_actor.execute_fast_screen_command(cmd)
        assert res["handled_fast"] is True
    elif task_id == 86:
        # Quiet WAV normalization amplifies quiet signal without touching pure silence
        _, whistle = _get_real_audio_engines()
        silent_pcm = b"\x00\x00" * 1600
        hdr = struct.pack("<4sI4s4sIHHIIHH4sI", b"RIFF", 36 + len(silent_pcm), b"WAVE", b"fmt ", 16, 1, 1, 16000, 32000, 2, 16, b"data", len(silent_pcm))
        assert whistle._normalize_pcm_wav(hdr + silent_pcm) == hdr + silent_pcm
    elif task_id == 87:
        r = fast_actor.execute_fast_screen_command("Clothes, File Explorer")
        assert r["action"] == "close_window" and (707, fast_actor._WM_CLOSE) in pc_sandbox.posted_closes
    elif task_id == 88:
        r = fast_actor.execute_fast_screen_command("Closest tab. Have a good one")
        assert r["action"] == "close_tab"
    elif task_id == 89:
        r = fast_actor.execute_fast_screen_command("Close desktop 2")
        assert r["action"] == "close_tab"
    elif task_id == 90:
        assert fast_actor._clean_wake_transcript("Subs by www.zeoranger.co.uk") == ""
        assert fast_actor._clean_wake_transcript("Open GitHub. We'll be right back up") == "Open GitHub"
        assert fast_actor._clean_wake_transcript("Yes, please open Brave. Have a nice day.") == "Yes, please open Brave"
    elif task_id == 91:
        assert fast_actor.parse_wake_utterance("sundy you can go now")["dismiss_explicit"] is True
        assert fast_actor.parse_wake_utterance("Sunday go to sleep")["dismiss_explicit"] is True
        assert fast_actor.parse_wake_utterance("Sunday minimize File Explorer")["dismiss_explicit"] is False
    elif task_id == 92:
        r = fast_actor.execute_fast_screen_command("Could you kindly open my GitHub in Brave please?")
        assert r["action"] == "open_site" and pc_sandbox.opened_urls[-1] == "https://github.com"
    elif task_id == 93:
        # Missing file error recovery never crashes
        r = execute_pc_tool("read_file", {"path": str(pc_sandbox.root / "missing_123.txt")})
        assert r["ok"] is False and "not found" in r["summary"].lower()
    elif task_id in range(94, 101):
        # End-to-end Tier-2 voice_fast_assist multi-step LLM JSON plans
        from sunday.api.routers.intelligence import voice_fast_assist

        app_mod = importlib.import_module("sunday.api.app")
        base = str(pc_sandbox.root)
        plans = {
            94: {
                "steps": [
                    {"tool": "create_dir", "args": {"path": f"{base}/t94"}},
                    {"tool": "write_file", "args": {"path": f"{base}/t94/a.txt", "content": "step94"}},
                    {"tool": "read_file", "args": {"path": "$last_path"}},
                ]
            },
            95: {
                "steps": [
                    {"tool": "grep_code", "args": {"query": "HostWakeMonitor", "root": "sunday/backend/sunday/desktop"}},
                    {"tool": "write_file", "args": {"path": f"{base}/t95.txt", "content": "$last_output"}},
                ]
            },
            96: {
                "steps": [
                    {"tool": "git_command", "args": {"subcommand": "status"}},
                    {"tool": "write_file", "args": {"path": f"{base}/t96_git.txt", "content": "$last_output"}},
                    {"tool": "file_info", "args": {"path": "$last_path"}},
                ]
            },
            97: {
                "steps": [
                    {"tool": "write_file", "args": {"path": f"{base}/t97.txt", "content": "zipper"}},
                    {"tool": "zip_path", "args": {"src": "$last_path", "dst_zip": f"{base}/t97.zip"}},
                ]
            },
            98: {
                "steps": [
                    {"tool": "open_folder", "args": {"arg": "downloads"}},
                    {"tool": "switch_tab", "args": {"arg": "WhatsApp"}},
                ]
            },
            99: {
                "steps": [
                    {"tool": "web_search", "args": {"arg": "rust async", "extra": "brave"}},
                    {"tool": "take_screenshot", "args": {}},
                ]
            },
            100: {
                "steps": [
                    {"tool": "set_clipboard", "args": {"text": "tier2_e2e_100"}},
                    {"tool": "get_clipboard", "args": {}},
                    {"tool": "write_file", "args": {"path": f"{base}/t100.txt", "content": "$last_output"}},
                    {"tool": "read_file", "args": {"path": "$last_path"}},
                ]
            },
        }
        plan_json = json.dumps(plans[task_id])

        class _MultiStepStubGw:
            async def generate(self, prompt: str, **kwargs):
                return SimpleNamespace(text=plan_json)

        monkeypatch.setattr(app_mod, "get_model_gateway", lambda: _MultiStepStubGw())
        monkeypatch.setattr(
            fast_actor,
            "capture_fast_screen_context",
            lambda **kw: {
                "window_title": "YouTube - Brave",
                "process_name": "brave.exe",
                "app_name": "Brave Browser",
                "screen_width": 1920,
                "screen_height": 1080,
                "visible_windows": ["YouTube - Brave"],
                "tabs": [],
                "controls": [],
                "screenshot_b64": None,
                "capture_ms": 2.0,
            },
        )
        res = await voice_fast_assist(
            {
                "transcript": "Sunday please run my requested multi-step workflow right now",
                "include_screen": False,
                "autonomy_mode": "full_autonomy",
                "base_dir": base,
            },
            auth=SimpleNamespace(name="desktop"),
        )
        assert res["action"] == "tool_multi_step_plan"
        assert res["execution"]["ok"] is True
        assert res["execution"]["verified"] is True
        if task_id == 99:
            shot = res["execution"]["steps"][1]["target"]
            if shot and Path(shot).is_file():
                Path(shot).unlink(missing_ok=True)
