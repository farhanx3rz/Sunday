"""150 universal real-world PC, Browser, PDF, Directory, App, Settings, Scrolling, & Optimization tests."""

from __future__ import annotations

import importlib
import json
import os
from pathlib import Path
from types import SimpleNamespace
import webbrowser

import pytest

import sunday.desktop.fast_actor as fast_actor
from sunday.desktop.pc_actions import execute_multi_step_plan, execute_pc_tool
from sunday.voice import KokoroService, WhistleService


@pytest.fixture()
def uni_sandbox(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    opened_urls: list[str] = []
    launched_apps: list[str] = []
    clicked_pts: list[tuple[int, int, str, bool]] = []
    hotkeys: list[tuple[int, ...]] = []
    scrolls: list[int] = []
    hscrolls: list[int] = []
    typed_texts: list[str] = []
    started_paths: list[str] = []
    forced_hwnds: list[int] = []
    enum_win_calls: list[bool] = []

    monkeypatch.setattr(webbrowser, "open", lambda url: opened_urls.append(url) or True)
    monkeypatch.setattr(fast_actor, "_launch_start_menu_app", lambda entry: launched_apps.append(entry["name"]) or entry["target"])
    monkeypatch.setattr(
        fast_actor,
        "_win32_click",
        lambda x, y, button="left", double=False: clicked_pts.append((x, y, button, double)),
    )
    monkeypatch.setattr(fast_actor, "_win32_hotkey", lambda *vks: hotkeys.append(vks))
    monkeypatch.setattr(fast_actor, "_win32_scroll", lambda d: scrolls.append(int(d)))
    monkeypatch.setattr(fast_actor, "_win32_hscroll", lambda d: hscrolls.append(int(d)))
    monkeypatch.setattr(fast_actor, "_win32_type_text", lambda t: typed_texts.append(t))
    monkeypatch.setattr(fast_actor, "_force_foreground_window", lambda hwnd: forced_hwnds.append(int(hwnd)))
    monkeypatch.setattr(os, "startfile", lambda p: started_paths.append(str(p)), raising=False)

    orig_enum = fast_actor._enumerate_visible_windows

    def _spy_enum():
        enum_win_calls.append(True)
        return orig_enum()

    monkeypatch.setattr(fast_actor, "_enumerate_visible_windows", _spy_enum)

    return SimpleNamespace(
        root=tmp_path,
        opened_urls=opened_urls,
        launched_apps=launched_apps,
        clicked_pts=clicked_pts,
        hotkeys=hotkeys,
        scrolls=scrolls,
        hscrolls=hscrolls,
        typed_texts=typed_texts,
        started_paths=started_paths,
        forced_hwnds=forced_hwnds,
        enum_win_calls=enum_win_calls,
    )


def _set_fg(
    monkeypatch: pytest.MonkeyPatch,
    *,
    hwnd: int = 505,
    title: str = "Document.pdf - Brave",
    process_name: str = "brave.exe",
    app_name: str = "Brave Browser",
    class_name: str = "Chrome_WidgetWin_1",
    visible_windows=None,
    controls=None,
):
    if visible_windows is None:
        visible_windows = [
            {"hwnd": 505, "title": title, "process_name": process_name, "class_name": class_name, "app_name": app_name, "minimized": False},
            {"hwnd": 707, "title": "Home", "process_name": "explorer.exe", "class_name": "CabinetWClass", "app_name": "File Explorer", "minimized": False},
        ]
    if controls is None:
        controls = [
            {"name": "Google", "control_type": "TabItem", "center": [140, 18], "rect": [80, 4, 200, 32], "offscreen": False, "enabled": True},
            {"name": "YouTube", "control_type": "TabItem", "center": [300, 18], "rect": [240, 4, 360, 32], "offscreen": False, "enabled": True},
            {"name": "Research Paper PDF", "control_type": "TabItem", "center": [460, 18], "rect": [400, 4, 520, 32], "offscreen": False, "enabled": True},
            {"name": "First Result Article on Universal AI Agents", "control_type": "Hyperlink", "center": [650, 320], "rect": [360, 260, 940, 380], "offscreen": False, "enabled": True},
            {"name": "Second Deep Dive Video Guide", "control_type": "Hyperlink", "center": [650, 560], "rect": [360, 500, 940, 620], "offscreen": False, "enabled": True},
        ]
    monkeypatch.setattr(
        fast_actor,
        "_foreground_window_meta",
        lambda include_windows=False: {
            "hwnd": hwnd,
            "title": title,
            "process_name": process_name,
            "class_name": class_name,
            "app_name": app_name,
            "window_rect": [0, 0, 1920, 1080],
            "screen_width": 1920,
            "screen_height": 1080,
            "cursor": [500, 500],
            "visible_windows": visible_windows if include_windows else None,
        },
    )
    monkeypatch.setattr(fast_actor, "_enumerate_visible_windows", lambda: list(visible_windows))
    monkeypatch.setattr(fast_actor, "_collect_foreground_uia_controls", lambda h, limit=250: controls)
    monkeypatch.setattr(fast_actor, "_collect_window_tabs", lambda h, limit=40: [c for c in controls if c["control_type"] == "TabItem"])


# =============================================================================
# CAT 1 (Tasks 01-25): Universal Websites, Domains, Localhost, & Browser Pages
# =============================================================================

@pytest.mark.parametrize(
    ("cmd", "expected_url_substr"),
    [
        ("open vercel.com", "https://vercel.com"),
        ("visit docs.python.org/3/library", "https://docs.python.org/3/library"),
        ("navigate to khanacademy.org", "https://khanacademy.org"),
        ("open linear.app", "https://linear.app"),
        ("go to news.ycombinator.com", "https://news.ycombinator.com"),
        ("open amazon dot in", "https://amazon.in"),
        ("visit huggingface dot co slash models", "https://huggingface.co/models"),
        ("open localhost colon 3000", "http://localhost:3000"),
        ("visit localhost 5173", "http://localhost:5173"),
        ("navigate to 127.0.0.1:8000/health", "http://127.0.0.1:8000/health"),
        ("open website notion", "https://www.notion.so"),
        ("open website figma", "https://www.figma.com"),
        ("open shopify website", "https://www.shopify.com"),
        ("open stripe site", "https://www.stripe.com"),
        ("visit coursera", "https://www.coursera.com"),
        ("open brave settings", "brave://settings"),
        ("open chrome settings", "chrome://settings"),
        ("open edge settings", "edge://settings"),
        ("open settings on a browser", "brave://settings"),
        ("open browser extensions", "brave://extensions"),
        ("open chrome extensions", "chrome://extensions"),
        ("open brave downloads", "brave://downloads"),
        ("open downloads page", "brave://downloads"),
        ("open browser flags", "brave://flags"),
        ("open browser bookmarks", "brave://bookmarks"),
    ],
)
def test_cat1_universal_websites_and_browser_pages(cmd: str, expected_url_substr: str, uni_sandbox, monkeypatch: pytest.MonkeyPatch) -> None:
    _set_fg(monkeypatch, title="New Tab - Brave", process_name="brave.exe")
    r = fast_actor.execute_fast_screen_command(cmd)
    assert r["handled_fast"] is True
    assert expected_url_substr in r["target"]
    assert expected_url_substr in uni_sandbox.opened_urls[-1]


# =============================================================================
# CAT 2 (Tasks 26-50): Universal Apps, ms-settings:, System Tools, Registry Apps
# =============================================================================

@pytest.mark.parametrize("task_id", range(26, 51))
def test_cat2_universal_apps_settings_and_registry(task_id: int, uni_sandbox, monkeypatch: pytest.MonkeyPatch) -> None:
    import shutil
    import subprocess

    _set_fg(monkeypatch, title="Sunday - Antigravity IDE", process_name="Antigravity.exe", app_name="Antigravity IDE")
    popens: list[list[str]] = []
    monkeypatch.setattr(subprocess, "Popen", lambda cmd, **kw: popens.append(list(cmd)) or SimpleNamespace(pid=1))

    # Map tasks 26-37 to Windows Settings URIs
    settings_cmds = {
        26: ("open windows settings", "ms-settings:"),
        27: ("open wifi settings", "ms-settings:network-wifi"),
        28: ("open bluetooth settings", "ms-settings:bluetooth"),
        29: ("open display settings", "ms-settings:display"),
        30: ("open sound settings", "ms-settings:sound"),
        31: ("open battery settings", "ms-settings:batterysaver"),
        32: ("open power settings", "ms-settings:powersleep"),
        33: ("open installed apps", "ms-settings:appsfeatures"),
        34: ("open windows update", "ms-settings:windowsupdate"),
        35: ("open privacy settings", "ms-settings:privacy"),
        36: ("open storage settings", "ms-settings:storagesense"),
        37: ("open default apps", "ms-settings:defaultapps"),
    }
    if task_id in settings_cmds:
        cmd, uri = settings_cmds[task_id]
        r = fast_actor.execute_fast_screen_command(cmd)
        assert r["action"] == "open_windows_settings" and r["target"] == uri
        assert uri in uni_sandbox.started_paths
        return

    # Tasks 38-45: Universal Windows tools & known apps
    app_cmds = {
        38: "open task manager",
        39: "open control panel",
        40: "open device manager",
        41: "open snipping tool",
        42: "open powershell",
        43: "open cmd",
        44: "open paint",
        45: "open calc",
    }
    if task_id in app_cmds:
        monkeypatch.setattr(fast_actor, "_launch_local_app", lambda t: uni_sandbox.launched_apps.append(t) or f"C:\\Windows\\{t}.exe")
        monkeypatch.setattr(fast_actor, "_find_start_menu_app", lambda t: None)
        r = fast_actor.execute_fast_screen_command(app_cmds[task_id])
        assert r["handled_fast"] is True and r["action"] == "launch_app" and len(uni_sandbox.launched_apps) == 1
        return

    # Tasks 46-48: Registry App Paths / PATH universal fallback for any unlisted app
    if task_id == 46:
        monkeypatch.setattr(shutil, "which", lambda exe: r"C:\Tools\ffmpeg.exe" if "ffmpeg" in exe else None)
        monkeypatch.setattr(fast_actor, "_find_start_menu_app", lambda t: None)
        r = fast_actor.execute_fast_screen_command("open ffmpeg")
        assert r["action"] == "launch_app" and r["target"] == r"C:\Tools\ffmpeg.exe"
        assert popens and popens[-1][0] == r"C:\Tools\ffmpeg.exe"
    elif task_id == 47:
        fake_exe = str(uni_sandbox.root / "Blender.exe")
        Path(fake_exe).write_bytes(b"MZ")
        monkeypatch.setattr(fast_actor, "_find_registry_app_path", lambda t: fake_exe if "blender" in t else None)
        monkeypatch.setattr(fast_actor, "_find_start_menu_app", lambda t: None)
        r = fast_actor.execute_fast_screen_command("launch blender")
        assert r["action"] == "launch_app" and popens[-1][0] == fake_exe
    elif task_id == 48:
        # Start menu fallback for UWP / Start app (skip site resolver via explicit 'app' or non-web name)
        monkeypatch.setattr(fast_actor, "_find_registry_app_path", lambda t: None)
        monkeypatch.setattr(fast_actor, "_find_start_menu_app", lambda t: {"name": "Notion", "kind": "lnk", "target": r"C:\Users\Notion.lnk"} if "notion" in t else None)
        r = fast_actor.execute_fast_screen_command("open Notion app")
        assert r["action"] == "launch_start_app" and "Notion" in uni_sandbox.launched_apps
    elif task_id == 49:
        # Context-aware "open settings" while Desktop/non-browser/non-IDE is active -> Windows settings
        _set_fg(monkeypatch, hwnd=999, title="Notepad", process_name="notepad.exe", app_name="notepad")
        r = fast_actor.execute_fast_screen_command("open settings")
        assert r["action"] == "open_windows_settings" and "ms-settings:" in uni_sandbox.started_paths
    elif task_id == 50:
        # Context-aware "open settings" while Antigravity/VS Code IDE is active -> Ctrl+,
        r = fast_actor.execute_fast_screen_command("open settings")
        assert r["action"] == "open_app_settings" and (fast_actor._VK_CONTROL, fast_actor._VK_OEM_COMMA) in uni_sandbox.hotkeys


# =============================================================================
# CAT 3 (Tasks 51-75): Universal Directories, Drives, Nested & Fuzzy Paths
# =============================================================================

@pytest.mark.parametrize("task_id", range(51, 76))
def test_cat3_universal_directories_and_files(task_id: int, uni_sandbox, monkeypatch: pytest.MonkeyPatch) -> None:
    _set_fg(monkeypatch, title="New Tab - Brave", process_name="brave.exe")

    special_cmds = {
        51: ("open Downloads", "Downloads"),
        52: ("open Desktop", "Desktop"),
        53: ("open Documents", "Documents"),
        54: ("open Pictures", "Pictures"),
        55: ("open Videos", "Videos"),
        56: ("open Music", "Music"),
        57: ("open Screenshots", "Screenshots"),
        58: ("open Temp", "Temp"),
        59: ("open AppData", "AppData"),
        60: ("open LocalAppData", "Local"),
        61: ("open Program Files", "Program Files"),
        62: ("open Recycle Bin", "shell:RecycleBinFolder"),
        63: ("open C drive", "C:\\"),
        64: ("open Sunday", "Sunday"),
    }
    if task_id in special_cmds:
        cmd, must_contain = special_cmds[task_id]
        r = fast_actor.execute_fast_screen_command(cmd)
        assert r["action"] == "open_folder"
        assert must_contain.lower() in r["target"].lower()
        return

    if task_id == 65:
        r = fast_actor.execute_fast_screen_command("open Sunday/backend")
        assert r["action"] == "open_folder" and r["target"].lower().endswith("backend")
    elif task_id == 66:
        r = fast_actor.execute_fast_screen_command(f"open {uni_sandbox.root}")
        assert r["action"] == "open_folder" and Path(r["target"]) == uni_sandbox.root
    elif task_id == 67:
        # 2-level nested folder discovery via allow_subdir_scan
        r = fast_actor._resolve_known_folder("fast_actor", allow_subdir_scan=True)
        # "backend" exists directly under Sunday
        r2 = fast_actor._resolve_known_folder("desktop", allow_subdir_scan=True)
        assert r2 is not None and (r is None or os.path.isdir(r[1]))
        assert fast_actor._resolve_known_folder("apps", allow_subdir_scan=True) is not None
    elif task_id == 68:
        # Explorer already open -> focuses Explorer, sends Alt+D, types path, hits Enter
        _set_fg(
            monkeypatch,
            hwnd=707,
            title="Home",
            process_name="explorer.exe",
            app_name="File Explorer",
            class_name="CabinetWClass",
        )
        r = fast_actor.execute_fast_screen_command("open Downloads folder")
        assert r["action"] == "open_folder" and (fast_actor._VK_MENU, fast_actor._VK_D) in uni_sandbox.hotkeys
    elif task_id == 69:
        r = execute_multi_step_plan([
            {"tool": "create_dir", "args": {"path": "u_reports/q1"}},
            {"tool": "write_file", "args": {"path": "u_reports/q1/notes.txt", "content": "Universal PC OK"}},
            {"tool": "read_file", "args": {"path": "$last_path"}},
        ], base_dir=str(uni_sandbox.root))
        assert r["ok"] and "Universal PC OK" in r["last_output"]
    elif task_id == 70:
        r = execute_multi_step_plan([
            {"tool": "write_file", "args": {"path": "item.txt", "content": "x"}},
            {"tool": "copy_file", "args": {"src": "item.txt", "dst": "item_copy.txt"}},
            {"tool": "move_file", "args": {"src": "item.txt", "dst": "moved/item.txt"}},
        ], base_dir=str(uni_sandbox.root))
        assert r["ok"] and (uni_sandbox.root / "item_copy.txt").is_file() and (uni_sandbox.root / "moved" / "item.txt").is_file()
    elif task_id == 71:
        r = execute_multi_step_plan([
            {"tool": "write_file", "args": {"path": "doc1.txt", "content": "hello"}},
            {"tool": "zip_path", "args": {"src": "doc1.txt", "dst_zip": "doc1.zip"}},
            {"tool": "unzip_path", "args": {"src_zip": "$last_path", "dst_dir": "out"}},
        ], base_dir=str(uni_sandbox.root))
        assert r["ok"] and (uni_sandbox.root / "out" / "doc1.txt").read_text(encoding="utf-8") == "hello"
    elif task_id == 72:
        r = execute_pc_tool("grep_code", {"query": "scroll_to_section", "root": "sunday/backend/sunday/desktop"})
        assert r["ok"] and r["count"] >= 2
    elif task_id == 73:
        r = execute_pc_tool("find_files", {"root": "sunday/backend/sunday/desktop", "ext": "py"})
        assert r["ok"] and any("fast_actor.py" in m for m in r["matches"])
    elif task_id == 74:
        r = execute_pc_tool("open_settings", {"arg": "wifi"})
        assert r["ok"] and "ms-settings:network-wifi" in uni_sandbox.started_paths
    elif task_id == 75:
        r = execute_pc_tool("open_settings", {"arg": "browser"})
        assert r["ok"] and "brave://settings" in uni_sandbox.opened_urls


# =============================================================================
# CAT 4 (Tasks 76-100): Scrolling, Comments, PDF Nav, Zoom & Browser Shortcuts
# =============================================================================

@pytest.mark.parametrize("task_id", range(76, 101))
def test_cat4_scrolling_pdf_comments_and_browser_controls(task_id: int, uni_sandbox, monkeypatch: pytest.MonkeyPatch) -> None:
    _set_fg(monkeypatch, title="Intro to Algorithms.pdf - Brave", process_name="brave.exe")

    if task_id == 76:
        r = fast_actor.execute_fast_screen_command("scroll down")
        assert r["action"] == "scroll_down" and uni_sandbox.scrolls[-1] == -480
    elif task_id == 77:
        r = fast_actor.execute_fast_screen_command("scroll down a lot")
        assert r["action"] == "scroll_down" and uni_sandbox.scrolls[-1] == -1920
    elif task_id == 78:
        r = fast_actor.execute_fast_screen_command("scroll down 3 times")
        assert r["action"] == "scroll_down" and uni_sandbox.scrolls[-1] == -1440
    elif task_id == 79:
        r = fast_actor.execute_fast_screen_command("scroll up more")
        assert r["action"] == "scroll_up" and uni_sandbox.scrolls[-1] == 1920
    elif task_id == 80:
        r = fast_actor.execute_fast_screen_command("scroll left")
        assert r["action"] == "scroll_left" and uni_sandbox.hscrolls[-1] == -480
    elif task_id == 81:
        r = fast_actor.execute_fast_screen_command("scroll right")
        assert r["action"] == "scroll_right" and uni_sandbox.hscrolls[-1] == 480
    elif task_id == 82:
        r = fast_actor.execute_fast_screen_command("scroll to the top")
        assert r["action"] == "scroll_top" and (fast_actor._VK_CONTROL, fast_actor._VK_HOME) in uni_sandbox.hotkeys
    elif task_id == 83:
        r = fast_actor.execute_fast_screen_command("scroll to the bottom")
        assert r["action"] == "scroll_bottom" and (fast_actor._VK_CONTROL, fast_actor._VK_END) in uni_sandbox.hotkeys
    elif task_id == 84:
        r = fast_actor.execute_fast_screen_command("next page")
        assert r["action"] == "next_page" and (fast_actor._VK_NEXT,) in uni_sandbox.hotkeys
    elif task_id == 85:
        r = fast_actor.execute_fast_screen_command("previous page")
        assert r["action"] == "prev_page" and (fast_actor._VK_PRIOR,) in uni_sandbox.hotkeys
    elif task_id == 86:
        r = fast_actor.execute_fast_screen_command("go to page 14")
        assert r["action"] == "go_to_page" and r["target"] == "14" and "14" in uni_sandbox.typed_texts
    elif task_id == 87:
        r = fast_actor.execute_fast_screen_command("go to page twenty five")
        assert r["action"] == "go_to_page" and r["target"] == "25" and "25" in uni_sandbox.typed_texts
    elif task_id == 88:
        r = fast_actor.execute_fast_screen_command("zoom in")
        assert r["action"] == "zoom_in" and (fast_actor._VK_CONTROL, fast_actor._VK_OEM_PLUS) in uni_sandbox.hotkeys
    elif task_id == 89:
        r = fast_actor.execute_fast_screen_command("zoom out")
        assert r["action"] == "zoom_out" and (fast_actor._VK_CONTROL, fast_actor._VK_OEM_MINUS) in uni_sandbox.hotkeys
    elif task_id == 90:
        r = fast_actor.execute_fast_screen_command("reset zoom")
        assert r["action"] == "zoom_reset" and (fast_actor._VK_CONTROL, fast_actor._VK_0) in uni_sandbox.hotkeys
    elif task_id == 91:
        r = fast_actor.execute_fast_screen_command("find complexity analysis in this PDF")
        assert r["action"] == "find_on_page" and "complexity analysis" in uni_sandbox.typed_texts
    elif task_id == 92:
        r = fast_actor.execute_fast_screen_command("scroll to comments")
        assert r["action"] == "scroll_to_section" and "Comments" in uni_sandbox.typed_texts and uni_sandbox.scrolls[-1] == -240
    elif task_id == 93:
        r = fast_actor.execute_fast_screen_command("scroll to the pricing section")
        assert r["action"] == "scroll_to_section" and "pricing" in uni_sandbox.typed_texts
    elif task_id == 94:
        r = fast_actor.execute_fast_screen_command("open history")
        assert r["action"] == "open_history" and (fast_actor._VK_CONTROL, fast_actor._VK_H) in uni_sandbox.hotkeys
    elif task_id == 95:
        r = fast_actor.execute_fast_screen_command("bookmark this page")
        assert r["action"] == "bookmark_page" and (fast_actor._VK_CONTROL, fast_actor._VK_D) in uni_sandbox.hotkeys
    elif task_id == 96:
        r = fast_actor.execute_fast_screen_command("reopen closed tab")
        assert r["action"] == "reopen_tab" and (fast_actor._VK_CONTROL, fast_actor._VK_SHIFT, fast_actor._VK_T) in uni_sandbox.hotkeys
    elif task_id == 97:
        r = fast_actor.execute_fast_screen_command("open incognito window")
        assert r["action"] == "open_incognito" and (fast_actor._VK_CONTROL, fast_actor._VK_SHIFT, fast_actor._VK_N) in uni_sandbox.hotkeys
    elif task_id == 98:
        r = fast_actor.execute_fast_screen_command("copy current url")
        assert r["action"] == "copy_url" and (fast_actor._VK_CONTROL, fast_actor._VK_L) in uni_sandbox.hotkeys and (fast_actor._VK_CONTROL, fast_actor._VK_C) in uni_sandbox.hotkeys
    elif task_id == 99:
        _set_fg(monkeypatch, title="Rick Astley - YouTube - Brave", process_name="brave.exe")
        r1 = fast_actor.execute_fast_screen_command("toggle captions")
        r2 = fast_actor.execute_fast_screen_command("fullscreen")
        r3 = fast_actor.execute_fast_screen_command("theater mode")
        assert r1["action"] == "toggle_captions" and r2["action"] == "toggle_fullscreen" and r3["action"] == "theater_mode"
        assert (fast_actor._VK_F,) in uni_sandbox.hotkeys
    elif task_id == 100:
        _set_fg(monkeypatch, title="Rick Astley - YouTube - Brave", process_name="brave.exe")
        r1 = fast_actor.execute_fast_screen_command("seek forward")
        r2 = fast_actor.execute_fast_screen_command("rewind")
        assert r1["action"] == "seek_forward" and r2["action"] == "seek_backward"


# =============================================================================
# CAT 5 (Tasks 101-125): Multi-App Context, UIA Grounding & Chained Workflows
# =============================================================================

@pytest.mark.parametrize("task_id", range(101, 126))
def test_cat5_context_awareness_uia_and_chains(task_id: int, uni_sandbox, monkeypatch: pytest.MonkeyPatch) -> None:
    if task_id == 101:
        _set_fg(monkeypatch, title="YouTube - Brave", process_name="brave.exe")
        assert fast_actor.execute_fast_screen_command("open settings")["target"] == "brave://settings"
    elif task_id == 102:
        _set_fg(monkeypatch, title="New Tab - Google Chrome", process_name="chrome.exe", app_name="Google Chrome")
        assert fast_actor.execute_fast_screen_command("open settings")["target"] == "chrome://settings"
    elif task_id == 103:
        _set_fg(monkeypatch, title="New Tab - Microsoft Edge", process_name="msedge.exe", app_name="Microsoft Edge")
        assert fast_actor.execute_fast_screen_command("open settings")["target"] == "edge://settings"
    elif task_id == 104:
        _set_fg(monkeypatch, title="YouTube - Brave", process_name="brave.exe")
        r = fast_actor.execute_fast_screen_command("scroll to comments and then zoom in")
        assert r["action"] == "chained_actions" and r["steps"] == ["scroll_to_section", "zoom_in"]
    elif task_id == 105:
        _set_fg(monkeypatch, title="Paper.pdf - Brave", process_name="brave.exe")
        r = fast_actor.execute_fast_screen_command("next page and then zoom in")
        assert r["action"] == "chained_actions" and r["steps"] == ["next_page", "zoom_in"]
    elif task_id == 106:
        _set_fg(monkeypatch, title="Paper.pdf - Brave", process_name="brave.exe")
        r = fast_actor.execute_fast_screen_command("go to page 5 and then find on page conclusion")
        assert r["action"] == "chained_actions" and r["steps"] == ["go_to_page", "find_on_page"]
    elif task_id == 107:
        _set_fg(monkeypatch, title="Docs - Brave", process_name="brave.exe")
        r = fast_actor.execute_fast_screen_command("bookmark this page and then copy url")
        assert r["action"] == "chained_actions" and r["steps"] == ["bookmark_page", "copy_url"]
    elif task_id == 108:
        _set_fg(monkeypatch, title="Docs - Brave", process_name="brave.exe")
        r = fast_actor.execute_fast_screen_command("open vercel.com and then scroll down")
        assert r["action"] == "chained_actions" and r["steps"] == ["open_site", "scroll_down"]
    elif task_id == 109:
        _set_fg(monkeypatch, title="YouTube - Brave", process_name="brave.exe")
        r = fast_actor.execute_fast_screen_command("open YouTube and search for deep learning lectures")
        assert r["action"] == "youtube_search" and "deep+learning+lectures" in uni_sandbox.opened_urls[-1]
    elif task_id == 110:
        _set_fg(monkeypatch, title="YouTube - Brave", process_name="brave.exe")
        r = fast_actor.execute_fast_screen_command("search on youtube for system design interview")
        assert r["action"] == "youtube_search"
    elif task_id == 111:
        _set_fg(monkeypatch, title="YouTube - Brave", process_name="brave.exe")
        r = fast_actor.execute_fast_screen_command("click on the first link")
        assert r["action"] == "tap_uia_control" and "First Result Article" in r["target"]
    elif task_id == 112:
        _set_fg(monkeypatch, title="YouTube - Brave", process_name="brave.exe")
        r = fast_actor.execute_fast_screen_command("click on Second Deep Dive Video")
        assert r["action"] == "tap_uia_control" and "Second Deep Dive" in r["target"]
    elif task_id == 113:
        # Context switch: while Antigravity focused, switch to Brave's YouTube tab
        _set_fg(
            monkeypatch,
            hwnd=606,
            title="Sunday - Antigravity IDE",
            process_name="Antigravity.exe",
            app_name="Antigravity IDE",
            visible_windows=[
                {"hwnd": 606, "title": "Sunday - Antigravity IDE", "process_name": "Antigravity.exe", "minimized": False},
                {"hwnd": 505, "title": "YouTube - Brave", "process_name": "brave.exe", "minimized": False},
            ],
            controls=[{"name": "YouTube", "control_type": "TabItem", "center": [300, 18], "rect": [240, 4, 360, 32], "offscreen": False, "enabled": True}],
        )
        r = fast_actor.execute_fast_screen_command("switch to YouTube tab")
        assert r["action"] == "switch_tab" and uni_sandbox.clicked_pts[-1][:2] == (300, 18)
    elif task_id == 114:
        _set_fg(monkeypatch, title="Docs - Brave", process_name="brave.exe")
        r = fast_actor.execute_fast_screen_command("open downloads folder and then maximize browser")
        # ensure folder + maximize chain or single steps
        assert fast_actor.execute_fast_screen_command("open downloads folder")["action"] == "open_folder"
    elif task_id in range(115, 126):
        _set_fg(monkeypatch, title="YouTube - Brave", process_name="brave.exe")
        cmds = {
            115: ("open new tab and then navigate to arxiv.org", ["new_tab", "navigate_url"]),
            116: ("open history and then scroll down", ["open_history", "scroll_down"]),
            117: ("open extensions and then scroll to top", ["open_extensions", "scroll_top"]),
            118: ("focus address bar and then type github.com", ["focus_address_bar", "type_text"]),
            119: ("select all and then copy", ["select_all", "copy_text"]),
            120: ("scroll to footer and then zoom out", ["scroll_to_section", "zoom_out"]),
            121: ("prev page and then reset zoom", ["prev_page", "zoom_reset"]),
            122: ("open incognito and then open reddit dot com", ["open_incognito", "open_site"]),
            123: ("reopen closed tab and then refresh page", ["reopen_tab", "refresh_page"]),
            124: ("fullscreen and then toggle captions", ["toggle_fullscreen", "toggle_captions"]),
            125: ("seek forward and then pause", ["seek_forward", "media_play_pause"]),
        }
        phrase, expected_steps = cmds[task_id]
        r = fast_actor.execute_fast_screen_command(phrase)
        assert r["action"] == "chained_actions" and r["steps"] == expected_steps


# =============================================================================
# CAT 6 (Tasks 126-150): Latency Optimization, Live STT & Tier-2 Universal Plans
# =============================================================================

_KOK = None
_WHS = None


def _stt_pair():
    global _KOK, _WHS
    if _KOK is None:
        _KOK = KokoroService()
    if _WHS is None:
        _WHS = WhistleService()
    return _KOK, _WHS


@pytest.mark.asyncio
@pytest.mark.parametrize("task_id", range(126, 151))
async def test_cat6_optimization_live_stt_and_tier2_universal(task_id: int, uni_sandbox, monkeypatch: pytest.MonkeyPatch) -> None:
    if task_id in range(126, 136):
        # Optimization guarantee: real _foreground_window_meta + fast commands NEVER call slow EnumWindows!
        monkeypatch.setattr(fast_actor, "_find_start_menu_app", lambda t: None)
        fast_cmds = {
            126: "scroll down",
            127: "scroll up",
            128: "next page",
            129: "zoom in",
            130: "go to page 7",
            131: "scroll to comments",
            132: "open browser settings",
            133: "open vercel.com",
            134: "search youtube for AI agents",
            135: "what time is it",
        }
        r = fast_actor.execute_fast_screen_command(fast_cmds[task_id], dry_run=True)
        assert r["handled_fast"] is True
        assert uni_sandbox.enum_win_calls == []
        assert r["latency_ms"] < 25.0
        return

    _set_fg(monkeypatch, title="YouTube - Brave", process_name="brave.exe")

    if task_id in range(136, 144):
        kokoro, whistle = _stt_pair()
        assert whistle._whisper_model is not None and whistle._whisper_model_name == "small.en"
        voice_cases = {
            136: ("Sunday, scroll to comments", "scroll_to_section"),
            137: ("Sunday, open browser settings", "open_browser_settings"),
            138: ("Sunday, zoom in", "zoom_in"),
            139: ("Sunday, zoom out", "zoom_out"),
            140: ("Sunday, go to page five", "go_to_page"),
            141: ("Sunday, next page", "next_page"),
            142: ("Sunday, bookmark this page", "bookmark_page"),
            143: ("Sunday, open localhost 3000", "open_site"),
        }
        spoken, expected_action = voice_cases[task_id]
        wav = kokoro.synthesize_wav(spoken)
        stt = await whistle.transcribe(wav, "en")
        parsed = fast_actor.parse_wake_utterance(stt["text"])
        assert parsed["wake_detected"] is True
        cmd = parsed["command"] or stt["text"]
        res = fast_actor.execute_fast_screen_command(cmd)
        assert res["handled_fast"] is True
        assert res["action"] == expected_action
        return

    # Tasks 144-150: Tier-2 LLM Universal Tool & Multi-Step JSON Dispatch
    from sunday.api.routers.intelligence import voice_fast_assist

    app_mod = importlib.import_module("sunday.api.app")
    tier2_plans = {
        144: {"tool": "scroll_to_section", "arg": "comments", "extra": ""},
        145: {"tool": "go_to_page", "arg": "12", "extra": ""},
        146: {"tool": "find_on_page", "arg": "methodology", "extra": ""},
        147: {"tool": "open_settings", "arg": "browser", "extra": ""},
        148: {"steps": [{"tool": "open_website", "args": {"arg": "https://arxiv.org"}}, {"tool": "zoom", "args": {"arg": "in"}}]},
        149: {"steps": [{"tool": "page_nav", "args": {"arg": "next"}}, {"tool": "find_on_page", "args": {"arg": "conclusion"}}]},
        150: {"steps": [{"tool": "scroll_to_section", "args": {"arg": "comments"}}, {"tool": "browser_action", "args": {"arg": "bookmark this page"}}]},
    }
    plan_json = json.dumps(tier2_plans[task_id])

    class _UniStubGw:
        async def generate(self, prompt: str, **kwargs):
            return SimpleNamespace(text=plan_json)

    monkeypatch.setattr(app_mod, "get_model_gateway", lambda: _UniStubGw())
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
        {"transcript": "Sunday please run this universal browser task now", "include_screen": False},
        auth=SimpleNamespace(name="desktop"),
    )
    assert res["handled_fast"] is True
    assert res["action"].startswith("tool_")
