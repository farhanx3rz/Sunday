from __future__ import annotations

import base64
import io

from PIL import Image, ImageDraw

from sunday.desktop.context_harvester import (
    build_structured_screen_map,
    find_calm_rect,
    harvest_highlighted_text,
    sample_region_ink_and_busyness,
    select_primary_monitor,
    shrink_older_screenshots,
)


def test_harvest_highlighted_text_prefers_uia():
    res = harvest_highlighted_text(uia_reader=lambda: "  selected error trace  ")
    assert res["source"] == "uia"
    assert res["text"] == "selected error trace"


def test_harvest_highlighted_text_clipboard_fallback_restores_clipboard():
    clip_state = {"val": "original-clip"}
    copied = {"called": False}

    def fake_get():
        return clip_state["val"]

    def fake_set(val: str) -> bool:
        clip_state["val"] = val
        return True

    def fake_copy() -> None:
        copied["called"] = True
        clip_state["val"] = "newly-highlighted-text"

    res = harvest_highlighted_text(
        allow_clipboard_fallback=True,
        uia_reader=lambda: "",
        clipboard_getter=fake_get,
        clipboard_setter=fake_set,
        send_copy_hotkey=fake_copy,
    )
    assert copied["called"] is True
    assert res["source"] == "clipboard"
    assert res["text"] == "newly-highlighted-text"
    assert clip_state["val"] == "original-clip"


def test_select_primary_monitor_and_screen_map():
    mons = [
        {"left": 0, "top": 0, "width": 1920, "height": 1080},
        {"left": 1920, "top": 0, "width": 2560, "height": 1440},
    ]
    assert select_primary_monitor(mons, (2100, 300)) == 1
    assert select_primary_monitor(mons, (100, 100)) == 0

    text = build_structured_screen_map({
        "window_title": "App.tsx - Sunday",
        "app_name": "VS Code",
        "url": "",
        "screen_width": 1920,
        "screen_height": 1080,
        "cursor": [500, 400],
        "highlighted_text": "const x = 42;",
        "calm_rect": [1400, 80, 360, 220],
        "controls": [{"name": "Run", "control_type": "Button", "center": [120, 45], "rect": [90, 30, 150, 60]}],
        "ocr_items": [{"text": "Terminal", "rect": [260, 888, 80, 24], "center": [300, 900]}],
    })
    assert "[ACTIVE SCREEN MAP]" in text
    assert "const x = 42;" in text
    assert 'Button "Run"' in text
    assert "calm_card_rect:" in text
    assert 'rect=[260, 888, 80, 24]' in text


def test_luminance_calm_rect_and_shrink_older_screenshots():
    img = Image.new("RGB", (800, 600), color=(240, 240, 240))
    draw = ImageDraw.Draw(img)
    # Paint noisy high-contrast stripes in top-right so calm_rect chooses a calmer corner
    for x in range(420, 790, 6):
        draw.line([(x, 20), (x, 300)], fill=(10, 10, 10), width=2)

    noisy = sample_region_ink_and_busyness(img, (440, 40, 200, 200))
    calm = sample_region_ink_and_busyness(img, (30, 60, 200, 160))
    assert noisy["busyness"] > calm["busyness"]
    assert calm["ink"] == "#15171C"  # bright background -> dark ink

    picked = find_calm_rect(img, 200, 140)
    assert picked[0] < 400

    # Shrink older screenshots
    big = Image.new("RGB", (1200, 900), color=(50, 120, 200))
    buf = io.BytesIO()
    big.save(buf, format="JPEG")
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")

    out = shrink_older_screenshots([{"screenshot_b64": b64}, {"screenshot_b64": b64}], max_dim=300, keep_latest_full=1)
    assert out[0].get("shrunk_max_dim") == 300
    assert out[1].get("shrunk_max_dim") is None


def test_snapshot_and_recent_cached_highlight() -> None:
    from sunday.desktop.context_harvester import (
        clear_cached_highlight,
        get_recent_cached_highlight,
        snapshot_highlighted_selection,
    )

    clear_cached_highlight()
    assert get_recent_cached_highlight() == ""

    snap = snapshot_highlighted_selection(
        window_title="Edge - U3 Memory usage",
        uia_reader=lambda: "  Heap snapshots show retained detached DOM nodes.  ",
    )
    assert snap["text"] == "Heap snapshots show retained detached DOM nodes."
    assert snap["source"] == "uia"
    assert get_recent_cached_highlight() == "Heap snapshots show retained detached DOM nodes."

    # Empty read must not clobber cached selection within the freshness window
    import time

    empty_snap = snapshot_highlighted_selection(window_title="Sunday", uia_reader=lambda: "")
    assert empty_snap["source"] == "none"
    assert get_recent_cached_highlight(max_age_s=45.0) == "Heap snapshots show retained detached DOM nodes."
    time.sleep(0.02)
    assert get_recent_cached_highlight(max_age_s=0.005) == ""

    clear_cached_highlight()
    assert get_recent_cached_highlight() == ""


def test_screen_map_prioritizes_visible_text_and_ocr_before_controls() -> None:
    import importlib
    from sunday.desktop.context_harvester import build_structured_screen_map

    heavy_controls = [
        {
            "name": f"Long Sidebar Conversation History Entry Number {i} " + ("x" * 35),
            "control_type": "ListItem",
            "center": [120, 120 + i * 24],
            "rect": [10, 110 + i * 24, 240, 132 + i * 24],
        }
        for i in range(40)
    ]
    ctx = {
        "window_title": "Question 4 — Browser",
        "app_name": "Microsoft Edge",
        "screen_width": 1920,
        "screen_height": 1080,
        "highlighted_text": "Explain dynamic programming state transition",
        "controls": heavy_controls,
        "ocr_items": [
            {"text": "Question 4: Find shortest path in DAG", "rect": [420, 220, 500, 28], "center": [670, 234]},
            {"text": "dp[v] = min(dp[u] + w(u, v))", "rect": [420, 260, 400, 28], "center": [620, 274]},
        ],
    }

    smap = build_structured_screen_map(ctx)
    assert smap.index("visible_screen_text:") < smap.index("ui_controls:")
    assert smap.index("ocr_text:") < smap.index("ui_controls:")
    assert "Question 4: Find shortest path in DAG" in smap[:1200]

    # Conversation prompt preserves screen_map well beyond old 3500 char ceiling
    app_mod = importlib.import_module("sunday.api.app")
    long_map = smap + "\n" + ("TAIL_OCR_MARKER " * 400)
    prompt = app_mod._conversation_prompt([], "explain this", screen_map=long_map)
    assert "Question 4: Find shortest path in DAG" in prompt
    assert "TAIL_OCR_MARKER" in prompt


def test_detect_visual_highlights_and_excludes_sidebar_and_tabs() -> None:
    from sunday.desktop.context_harvester import build_structured_screen_map, detect_visual_highlights_and_zones

    img = Image.new("RGB", (960, 540), color=(20, 22, 26))
    draw = ImageDraw.Draw(img)
    # Blue selection band corresponding to desktop y=300..360, x=720..1460 -> image x=360..730, y=150..180
    draw.rectangle([360, 150, 730, 180], fill=(34, 82, 178))
    buf = io.BytesIO()
    img.save(buf, format="JPEG")
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")

    ctx = {
        "screenshot_b64": b64,
        "image_width": 960,
        "image_height": 540,
        "screen_width": 1920,
        "screen_height": 1080,
        "captured_full_monitor": True,
        "window_title": "Database Auditing Environment - Brave",
        "app_name": "Brave",
        "ocr_items": [
            {"text": "ChatGPT Tab Open", "rect": [140, 24, 180, 22], "center": [230, 35]},
            {"text": "New chat Library U4 U5", "rect": [24, 240, 180, 28], "center": [114, 254]},
            {"text": "4. Distributed Database Applications", "rect": [730, 304, 420, 30], "center": [940, 319]},
            {"text": "Multiple databases communicate over a network.", "rect": [730, 336, 620, 26], "center": [1040, 349]},
            {"text": "Conclusion: Oracle VPD enforces row-level security.", "rect": [730, 660, 560, 28], "center": [1010, 674]},
        ],
    }

    zones = detect_visual_highlights_and_zones(ctx)
    hl_texts = [it["text"] for it in zones["highlighted_items"]]
    assert "4. Distributed Database Applications" in hl_texts
    assert "Multiple databases communicate over a network." in hl_texts
    assert ctx["highlight_source"] == "visual_selection"
    main_texts = [it["text"] for it in zones["main_content_items"]]
    assert "Conclusion: Oracle VPD enforces row-level security." in main_texts
    assert "ChatGPT Tab Open" not in main_texts
    assert "New chat Library U4 U5" not in main_texts

    for slot in zones["calm_board_slots"]:
        sx, sy, sw, sh = slot
        for it in zones["highlighted_items"]:
            hx, hy, hw, hh = it["rect"]
            overlaps = sx < hx + hw and sx + sw > hx and sy < hy + hh and sy + sh > hy
            assert not overlaps

    smap = build_structured_screen_map(ctx)
    assert "[USER'S SELECTED / HIGHLIGHTED SCREEN FOCUS" in smap
    assert "selected_line_rects:" in smap
    assert "calm_board_slots:" in smap
    assert smap.index("4. Distributed Database Applications") < smap.index("Conclusion: Oracle VPD enforces row-level security.")


def test_universal_any_color_highlights_and_cursor_sidebar_override() -> None:
    import warnings
    from sunday.desktop.context_harvester import detect_visual_highlights_and_zones

    # 1) Purple highlight on dark theme + Green highlight on light theme, with zero DeprecationWarnings
    cases = [
        ((22, 22, 26), (130, 60, 210), "PurpleDarkHighlight"),
        ((250, 250, 250), (140, 235, 165), "GreenLightHighlight"),
    ]
    for bg, hl, label in cases:
        img = Image.new("RGB", (960, 540), color=bg)
        draw = ImageDraw.Draw(img)
        draw.rectangle([320, 180, 640, 210], fill=hl)
        buf = io.BytesIO()
        img.save(buf, format="JPEG")
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        ctx = {
            "screenshot_b64": b64,
            "image_width": 960,
            "image_height": 540,
            "screen_width": 1920,
            "screen_height": 1080,
            "captured_full_monitor": True,
            "ocr_items": [
                {"text": f"{label} selected clause", "rect": [660, 366, 480, 36], "center": [900, 384]},
                {"text": "Surrounding normal paragraph content here", "rect": [660, 520, 560, 32], "center": [940, 536]},
            ],
        }
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always", DeprecationWarning)
            res = detect_visual_highlights_and_zones(ctx)
            dep_msgs = [str(w.message) for w in caught]
            assert not dep_msgs, f"Unexpected deprecation warnings: {dep_msgs}"
        assert any(label in it["text"] for it in res["highlighted_items"])

    # 2) Cursor-in-sidebar override: preserve left sidebar when cursor hovers inside it; strip when cursor is in main editor
    base_ocr = [
        {"text": "Explorer tree", "rect": [24, 240, 180, 28], "center": [114, 254]},
        {"text": "function computeLayout(nodes, bounds) { return nodes; }", "rect": [440, 320, 720, 28], "center": [800, 334]},
        {"text": "return avoidOverlapPlacement(rect, occupied, bounds);", "rect": [440, 360, 700, 28], "center": [790, 374]},
    ]
    ctx_in_sidebar = {"screen_width": 1920, "screen_height": 1080, "cursor": [90, 250], "ocr_items": base_ocr}
    zones_sidebar = detect_visual_highlights_and_zones(ctx_in_sidebar)
    assert any(it["text"] == "Explorer tree" for it in zones_sidebar["main_content_items"])

    ctx_in_editor = {"screen_width": 1920, "screen_height": 1080, "cursor": [800, 350], "ocr_items": base_ocr}
    zones_editor = detect_visual_highlights_and_zones(ctx_in_editor)
    assert all(it["text"] != "Explorer tree" for it in zones_editor["main_content_items"])
    assert any("computeLayout" in it["text"] for it in zones_editor["main_content_items"])


def test_margin_calm_board_slots_avoid_center_reading_column() -> None:
    from sunday.desktop.context_harvester import build_structured_screen_map, detect_visual_highlights_and_zones

    ctx = {
        "screen_width": 1920,
        "screen_height": 1080,
        "window_rect": [0, 0, 1920, 1080],
        "ocr_items": [
            {"text": "1. Quantum Entanglement", "rect": [560, 180, 320, 34], "center": [720, 197]},
            {"text": "Two particles share a quantum state across space.", "rect": [560, 230, 680, 26], "center": [900, 243]},
            {"text": "Measuring one spin immediately determines the other.", "rect": [560, 270, 720, 26], "center": [920, 283]},
        ],
    }
    res = detect_visual_highlights_and_zones(ctx)
    assert "content_column_x" in res
    col_l, col_r = res["content_column_x"]
    assert col_l >= 500 and col_r <= 1350
    slots = res["calm_board_slots"]
    assert len(slots) >= 4
    for sx, sy, sw, sh in slots:
        overlaps_center = sx < col_r and (sx + sw) > col_l
        assert not overlaps_center, f"Slot {[sx, sy, sw, sh]} overlapped center column {[col_l, col_r]}"

    smap = build_structured_screen_map(ctx)
    assert "content_column_x:" in smap


def test_sidebar_safe_margin_and_embedded_diagram_detection() -> None:
    from sunday.desktop.context_harvester import build_structured_screen_map, detect_visual_highlights_and_zones

    img = Image.new("RGB", (960, 540), color=(0, 0, 0))
    draw = ImageDraw.Draw(img)
    # White embedded diagram card inside central column [706..1474] -> half scale [353..737], y=[190..406]
    draw.rectangle([353, 190, 737, 406], fill=(248, 249, 250))
    buf = io.BytesIO()
    img.save(buf, format="JPEG")
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")

    ctx = {
        "screenshot_b64": b64,
        "image_width": 960,
        "image_height": 540,
        "screen_width": 1920,
        "screen_height": 1080,
        "window_rect": [0, 0, 1920, 1080],
        "captured_full_monitor": True,
        "cursor": [960, 500],
        "ocr_items": [
            {"text": "ChatGPT", "rect": [20, 120, 140, 26], "center": [90, 133]},
            {"text": "New chat", "rect": [20, 170, 210, 26], "center": [125, 183]},
            {"text": "4. Neural Networks", "rect": [706, 200, 340, 34], "center": [876, 217]},
            {"text": "Artificial neural networks learn patterns across layers.", "rect": [706, 260, 768, 28], "center": [1090, 274]},
        ],
    }
    res = detect_visual_highlights_and_zones(ctx)
    slots = res["calm_board_slots"]
    # Left margin slots must stay right of the 0..246 sidebar rail
    left_slots = [s for s in slots if s[0] < 706]
    assert left_slots and all(s[0] >= 246 for s in left_slots), f"Left slot overlapped sidebar: {left_slots}"
    diag_rects = res.get("embedded_diagram_rects") or []
    assert len(diag_rects) == 1
    assert 680 <= diag_rects[0][0] <= 720 and diag_rects[0][2] >= 700 and diag_rects[0][3] >= 360
    smap = build_structured_screen_map(ctx)
    assert "embedded_diagram_rects:" in smap


