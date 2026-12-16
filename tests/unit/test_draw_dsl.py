from __future__ import annotations

from sunday.voice.draw_dsl import StreamingDirectiveFilter, extract_directives_from_text


def test_extract_directives_strips_draw_and_memory_tags():
    raw = (
        'Click the export button on the top right. '
        'seen("user is editing spreadsheet") '
        '<<<DRAW {"op":"ring","id":"p1","x":400,"y":120,"w":90,"h":40,"label":"Export"} >>> '
        'noted("user prefers concise voice explanations")'
    )
    parsed = extract_directives_from_text(raw)
    assert parsed.clean_spoken_text == "Click the export button on the top right."
    assert len(parsed.draw_ops) == 1
    assert parsed.draw_ops[0]["op"] == "ring"
    assert parsed.draw_ops[0]["id"] == "p1"
    assert parsed.seen_items == ["user is editing spreadsheet"]
    assert parsed.noted_items == ["user prefers concise voice explanations"]


def test_streaming_directive_filter_handles_split_chunks():
    flt = StreamingDirectiveFilter()
    chunks = [
        "Look at ",
        "that gear. <<<DR",
        'AW {"op":"figure3d","id":"g1","x":800,"y":200,"w":300,"h":240,"parts":[{"kind":"gear"}]} >>',
        "> seen(\"studying gears\") It spins clockwise.",
    ]
    spoken_parts = []
    ops = []
    seen = []
    for ch in chunks:
        res = flt.feed(ch)
        if res.clean_spoken_text:
            spoken_parts.append(res.clean_spoken_text)
        ops.extend(res.draw_ops)
        seen.extend(res.seen_items)
    tail = flt.flush()
    if tail.clean_spoken_text:
        spoken_parts.append(tail.clean_spoken_text)
    ops.extend(tail.draw_ops)
    seen.extend(tail.seen_items)

    joined = " ".join(spoken_parts)
    assert "<<<DRAW" not in joined
    assert "seen(" not in joined
    assert "Look at" in joined and "It spins clockwise." in joined
    assert len(ops) == 1 and ops[0]["op"] == "figure3d"
    assert seen == ["studying gears"]


import pytest


@pytest.mark.asyncio
async def test_voice_fast_assist_injects_draw_dsl_and_returns_draw_ops(monkeypatch):
    import importlib
    from types import SimpleNamespace
    from sunday.api.routers.intelligence import voice_fast_assist

    app_mod = importlib.import_module("sunday.api.app")
    seen_prompts = []
    emitted_ws = []

    class _DrawGateway:
        async def generate(self, prompt: str, **kwargs):
            seen_prompts.append((prompt, kwargs))
            return SimpleNamespace(
                text=(
                    'Here is the solar system on your screen. '
                    '<<<DRAW {"op":"figure3d","id":"solar1","x":760,"y":240,"w":380,"h":280,'
                    '"title":"Solar System","parts":[{"kind":"sphere","r":0.6,"color":"gold"}]} >>>'
                )
            )

    monkeypatch.setattr(app_mod, "get_model_gateway", lambda: _DrawGateway())
    monkeypatch.setattr(app_mod, "get_memory_bridge", lambda: None)
    monkeypatch.setattr(
        app_mod,
        "_emit_ws_raw",
        lambda acc, ev_type, tid, payload: emitted_ws.append((ev_type, payload)),
        raising=False,
    )

    res = await voice_fast_assist(
        {"transcript": "Can you draw a solar system for me?", "awake": True},
        auth=SimpleNamespace(name="desktop"),
    )

    assert len(seen_prompts) == 1
    prompt_text, gen_kwargs = seen_prompts[0]
    assert "<<<DRAW" in prompt_text
    assert gen_kwargs.get("max_tokens", 0) >= 700
    assert res["action"] == "conversation_answer"
    assert "<<<DRAW" not in res["reply"]
    assert res["reply"] == "Here is the solar system on your screen."
    assert len(res.get("draw_ops") or []) == 1
    assert res["draw_ops"][0]["op"] == "figure3d"
    assert any(ev_t == "canvas.draw_op" for ev_t, _ in emitted_ws)


def test_streaming_directive_filter_preserves_whitespace_and_board_ops():
    flt = StreamingDirectiveFilter()
    raw_chunks = [
        "## Summary\n\n",
        "First",
        " token",
        " plus **bold**",
        ' <<<DRAW {"op":"board","id":"b1","x":120,"y":120,"w":460,"h":360,"app":"antigravity","headline":"Where is it?","elements":[{"kind":"text","x":40,"y":80,"text":"?"}]} >>>',
        " and trailing",
        " words.",
    ]
    joined = ""
    ops = []
    for ch in raw_chunks:
        out = flt.feed(ch)
        joined += out.clean_spoken_text
        ops.extend(out.draw_ops)
    tail = flt.flush()
    joined += tail.clean_spoken_text
    ops.extend(tail.draw_ops)

    assert "First token plus **bold**" in joined
    assert "and trailing words." in joined
    assert "## Summary\n\n" in joined
    assert len(ops) == 1 and ops[0]["op"] == "board"
    assert ops[0]["app"] == "antigravity"


def test_extract_directives_supports_board_add_reference_card_and_subtitle():
    raw = (
        'Step one opens permissions. '
        '<<<DRAW {"op":"board_add","board_id":"b1","line":1,"elements":[{"kind":"box","x":40,"y":90,"w":150,"h":50,"label":"Staff"}]} >>> '
        '<<<DRAW {"op":"reference_card","id":"ref1","x":1400,"y":200,"title":"Specs","facts":["Fast"]} >>> '
        '<<<DRAW {"op":"subtitle","text":"Checking access"} >>>'
    )
    parsed = extract_directives_from_text(raw)
    assert parsed.clean_spoken_text == "Step one opens permissions."
    assert [op["op"] for op in parsed.draw_ops] == ["board_add", "reference_card", "subtitle"]
    assert parsed.draw_ops[0]["board_id"] == "b1"
    assert parsed.draw_ops[0]["line"] == 1
    assert parsed.draw_ops[1]["facts"] == ["Fast"]


@pytest.mark.asyncio
async def test_voice_fast_assist_triggers_universal_visual_teaching_on_explain(monkeypatch):
    import importlib
    from types import SimpleNamespace
    from sunday.api.routers.intelligence import voice_fast_assist

    app_mod = importlib.import_module("sunday.api.app")
    captured = []

    class _ExplainGateway:
        async def generate(self, prompt: str, **kwargs):
            captured.append((prompt, kwargs))
            return SimpleNamespace(
                text=(
                    'B-trees keep keys sorted inside balanced nodes. '
                    '<<<DRAW {"op":"board","id":"b_idx","line":0,"x":140,"y":120,"w":460,"h":360,"app":"guide","headline":"How indexing works","elements":[]} >>> '
                    '<<<DRAW {"op":"board_add","board_id":"b_idx","line":1,"elements":[{"kind":"box","x":40,"y":90,"w":160,"h":52,"label":"Root Node"}]} >>>'
                )
            )

    monkeypatch.setattr(app_mod, "get_model_gateway", lambda: _ExplainGateway())
    monkeypatch.setattr(app_mod, "get_memory_bridge", lambda: None)

    res = await voice_fast_assist(
        {"transcript": "Explain how database indexing works", "awake": True},
        auth=SimpleNamespace(name="desktop"),
    )

    assert len(captured) == 1
    prompt_text, kw = captured[0]
    assert "<<<DRAW" in prompt_text
    assert kw.get("max_tokens", 0) >= 1200
    assert [op["op"] for op in res.get("draw_ops") or []] == ["board", "board_add"]
    assert "B-trees keep keys sorted inside balanced nodes." == res["reply"]


def test_windows_ocr_uses_utf8_encoding_and_replaces_errors(monkeypatch) -> None:
    import base64
    import importlib
    import types

    app_mod = importlib.import_module("sunday.api.app")

    seen: dict = {}

    def fake_run(cmd, **kwargs):
        seen["cmd"] = cmd
        seen["kwargs"] = kwargs
        return types.SimpleNamespace(stdout="U3 — Memory usage\nRetained size: 12.4 MB\n", stderr="", returncode=0)

    monkeypatch.setattr(app_mod.sys, "platform", "win32")
    monkeypatch.setattr(app_mod.subprocess, "run", fake_run)
    dummy_b64 = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"0" * 128).decode("ascii")
    out = app_mod._extract_windows_ocr_text_sync(dummy_b64)

    assert "Memory usage" in out
    assert seen["kwargs"].get("encoding") == "utf-8"
    assert seen["kwargs"].get("errors") == "replace"
    assert seen["kwargs"].get("text") is True


def test_reference_image_obeys_offline_lock(monkeypatch) -> None:
    import asyncio
    from sunday.api.routers.companion import get_companion_reference_image
    from sunday.browser.network_guard import BrowserNetworkGuard

    monkeypatch.setattr(BrowserNetworkGuard, "is_offline_locked", classmethod(lambda cls: True))
    res = asyncio.run(get_companion_reference_image(q="Apollo 11"))
    assert res["offline_locked"] is True
    assert res["data_uri"] is None
    assert res["source"] == "offline_lock"


def test_reference_image_skips_disambiguation_and_resolves_mediawiki(monkeypatch) -> None:
    import asyncio
    import types
    import sunday.api.routers.companion as comp_mod
    from sunday.browser.network_guard import BrowserNetworkGuard

    comp_mod._REF_IMAGE_CACHE.clear()
    monkeypatch.setattr(BrowserNetworkGuard, "is_offline_locked", classmethod(lambda cls: False))

    class _FakeResp:
        def __init__(self, status_code=200, json_data=None, content=b"", headers=None):
            self.status_code = status_code
            self._json = json_data
            self.content = content
            self.headers = headers or {}

        def json(self):
            return self._json

    class _FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def get(self, url, params=None):
            if "/page/summary/" in url:
                return _FakeResp(200, {"type": "disambiguation", "title": "Mark III"})
            if "en.wikipedia.org/w/api.php" in url:
                return _FakeResp(
                    200,
                    {
                        "query": {
                            "pages": {
                                "1": {
                                    "index": 1,
                                    "title": "Iron Man's armor",
                                    "thumbnail": {"source": "https://upload.wikimedia.org/mark3/120px-armor.png"},
                                }
                            }
                        }
                    },
                )
            if "upload.wikimedia.org" in url:
                return _FakeResp(200, content=b"\x89PNG\r\n\x1a\n" + b"x" * 64, headers={"content-type": "image/png"})
            return _FakeResp(404)

    import httpx

    monkeypatch.setattr(httpx, "AsyncClient", _FakeAsyncClient)
    res = asyncio.run(comp_mod.get_companion_reference_image(q="Iron Man Mark III"))
    assert res["source"] == "wikipedia"
    assert res["data_uri"] and res["data_uri"].startswith("data:image/png;base64,")


def test_draw_dsl_includes_sculpting_standard_and_reference_pairing() -> None:
    from sunday.voice.draw_dsl import DRAW_DSL_PROMPT_ADDENDUM

    for kw in ("MANDATORY VISUAL RULE", "wedge", "ellipsoid", "visor", "disc", "mirror", "reference_card"):
        assert kw in DRAW_DSL_PROMPT_ADDENDUM


def test_reference_image_rejects_unrelated_wikipedia_bios(monkeypatch) -> None:
    import asyncio
    import httpx
    import sunday.api.routers.companion as comp_mod
    from sunday.browser.network_guard import BrowserNetworkGuard

    comp_mod._REF_IMAGE_CACHE.clear()
    monkeypatch.setattr(BrowserNetworkGuard, "is_offline_locked", classmethod(lambda cls: False))

    class _FakeResp:
        def __init__(self, status_code=200, json_data=None):
            self.status_code = status_code
            self._json = json_data

        def json(self):
            return self._json

    class _FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def get(self, url, params=None):
            if "/page/summary/" in url:
                return _FakeResp(404, {})
            if "en.wikipedia.org/w/api.php" in url:
                return _FakeResp(
                    200,
                    {
                        "query": {
                            "pages": {
                                "1": {
                                    "index": 1,
                                    "title": "Aadeel Akhtar",
                                    "thumbnail": {"source": "https://upload.wikimedia.org/aadeel/200px-aadeel.jpg"},
                                }
                            }
                        }
                    },
                )
            if "commons.wikimedia.org/w/api.php" in url:
                return _FakeResp(
                    200,
                    {
                        "query": {
                            "pages": {
                                "2": {
                                    "index": 1,
                                    "title": "File:Random Unrelated Bio.jpg",
                                    "imageinfo": [{"url": "https://upload.wikimedia.org/random.jpg", "mime": "image/jpeg"}],
                                }
                            }
                        }
                    },
                )
            return _FakeResp(404, {})

    monkeypatch.setattr(httpx, "AsyncClient", _FakeAsyncClient)
    res = asyncio.run(comp_mod.get_companion_reference_image(q="Iron Man arc reactor"))
    assert res["data_uri"] is None
    assert res["source"] == "none"


def test_visual_generation_routes_to_gemini_flash_when_online(monkeypatch) -> None:
    import asyncio
    import importlib
    import types
    from sunday.intelligence.modes import OfflineLock, OperatingMode

    app_mod = importlib.import_module("sunday.api.app")

    class _FakeCreds:
        def has_api_key(self, prov: str) -> bool:
            return prov in {"gemini", "deepseek"}

    class _FakeCatalog:
        def list_local(self):
            return [types.SimpleNamespace(id="ollama:qwen", name="qwen3.5-9b:latest", provider="ollama", enabled=True)]

        def list(self):
            return [
                types.SimpleNamespace(id="gemini:gemini-2.5-flash", name="gemini-2.5-flash", provider="gemini", enabled=True),
            ]

    state = {"mode": OperatingMode.AUTO, "lock": OfflineLock.UNLOCKED}

    class _FakeGateway:
        catalog = _FakeCatalog()
        credential_resolver = _FakeCreds()

        def _get_active_modes(self):
            return state["mode"], state["lock"]

        def route(self, **kwargs):
            return types.SimpleNamespace(
                selected_provider="deepseek",
                selected_model="deepseek-chat",
                is_local=False,
                reason="Default route",
            )

    gw = _FakeGateway()
    req_draw = app_mod.ConversationRequest(message="draw an iron man arc reactor", enable_drawing=True)
    prov, mod, is_local, reason, *_ = asyncio.run(app_mod._resolve_conversation_route(gw, req_draw, []))
    assert (prov, mod, is_local) == ("gemini", "gemini-2.5-flash", False)

    req_img = app_mod.ConversationRequest(message="generate an image of a turbine")
    prov2, mod2, *_ = asyncio.run(app_mod._resolve_conversation_route(gw, req_img, []))
    assert (prov2, mod2) == ("gemini", "gemini-2.5-flash")

    # Respects OfflineLock / LOCAL mode
    state["lock"] = OfflineLock.LOCKED
    prov3, mod3, *_ = asyncio.run(app_mod._resolve_conversation_route(gw, req_draw, []))
    assert (prov3, mod3) != ("gemini", "gemini-2.5-flash")


def test_build_user_content_detects_jpeg_vs_png_mime() -> None:
    from sunday.intelligence.providers.openai_compatible import _build_user_content, _detect_base64_image_mime

    assert _detect_base64_image_mime("/9j/4AAQSkZJRgABAQAAAQABAAD") == "image/jpeg"
    assert _detect_base64_image_mime("iVBORw0KGgoAAAANSUhEUg==") == "image/png"
    assert _detect_base64_image_mime("UklGRh4AAABXRUJQ") == "image/webp"

    msg_jpg = _build_user_content("look", ["/9j/4AAQSk"])
    assert msg_jpg[1]["image_url"]["url"].startswith("data:image/jpeg;base64,")
    msg_png = _build_user_content("look", ["iVBORw0KGgo="])
    assert msg_png[1]["image_url"]["url"].startswith("data:image/png;base64,")


def test_reference_image_skips_ultrawide_banner_thumbnail(monkeypatch) -> None:
    import asyncio
    import httpx
    import sunday.api.routers.companion as comp_mod
    from sunday.browser.network_guard import BrowserNetworkGuard

    comp_mod._REF_IMAGE_CACHE.clear()
    monkeypatch.setattr(BrowserNetworkGuard, "is_offline_locked", classmethod(lambda cls: False))

    class _FakeResp:
        def __init__(self, status_code=200, json_data=None, content=b"", headers=None):
            self.status_code = status_code
            self._json = json_data
            self.content = content
            self.headers = headers or {}

        def json(self):
            return self._json

    class _FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def get(self, url, params=None):
            if "/page/summary/" in url:
                return _FakeResp(
                    200,
                    {
                        "title": "Solar System",
                        "thumbnail": {"source": "https://upload.wikimedia.org/wide-banner.jpg", "width": 1200, "height": 300},
                    },
                )
            if "en.wikipedia.org/w/api.php" in url:
                return _FakeResp(
                    200,
                    {
                        "query": {
                            "pages": {
                                "10": {
                                    "index": 1,
                                    "title": "Solar System planets overview",
                                    "thumbnail": {"source": "https://upload.wikimedia.org/balanced-planets.jpg", "width": 600, "height": 450},
                                }
                            }
                        }
                    },
                )
            if "balanced-planets.jpg" in url:
                return _FakeResp(200, content=b"\xff\xd8\xff\xe0" + b"x" * 64, headers={"content-type": "image/jpeg"})
            return _FakeResp(404)

    monkeypatch.setattr(httpx, "AsyncClient", _FakeAsyncClient)
    res = asyncio.run(comp_mod.get_companion_reference_image(q="Solar System planets"))
    assert res["source"] == "wikipedia"
    assert res["title"] == "Solar System planets overview"
    assert res["data_uri"] and res["data_uri"].startswith("data:image/jpeg;base64,")


def test_draw_dsl_prompt_requires_full_solar_system_and_horizontal_rings():
    from sunday.voice.draw_dsl import DRAW_DSL_PROMPT_ADDENDUM

    for expected in ("Mercury", "Venus", "Earth", "Mars", "Jupiter", "Saturn", "Uranus", "Neptune", "up to 12 labels"):
        assert expected in DRAW_DSL_PROMPT_ADDENDUM
    assert '"axis": "y"' in DRAW_DSL_PROMPT_ADDENDUM


def test_reference_image_accepts_fair_use_pilicense_and_extract_match(monkeypatch):
    import asyncio
    import httpx
    import sunday.api.routers.companion as comp_mod
    from sunday.browser.network_guard import BrowserNetworkGuard

    comp_mod._REF_IMAGE_CACHE.clear()
    monkeypatch.setattr(BrowserNetworkGuard, "is_offline_locked", classmethod(lambda cls: False))
    seen_params = []

    class _FakeResp:
        def __init__(self, status_code=200, json_data=None, content=b"", headers=None):
            self.status_code = status_code
            self._json = json_data
            self.content = content
            self.headers = headers or {}

        def json(self):
            return self._json

    class _FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def get(self, url, params=None):
            if "/page/summary/" in url:
                return _FakeResp(404)
            if "en.wikipedia.org/w/api.php" in url:
                seen_params.append(dict(params or {}))
                return _FakeResp(
                    200,
                    {
                        "query": {
                            "pages": {
                                "1": {
                                    "index": 0,
                                    "title": "Aadeel Akhtar",
                                    "extract": "Aadeel Akhtar is an American roboticist.",
                                    "thumbnail": {"source": "https://upload.wikimedia.org/bio.jpg", "width": 400, "height": 500},
                                },
                                "2": {
                                    "index": 1,
                                    "title": "Iron Man's armor",
                                    "extract": "Tony Stark powers his suit with a miniaturized arc reactor in his chest.",
                                    "thumbnail": {"source": "https://upload.wikimedia.org/iron-man-reactor.jpg", "width": 500, "height": 500},
                                },
                            }
                        }
                    },
                )
            if "iron-man-reactor.jpg" in url:
                return _FakeResp(200, content=b"\xff\xd8\xff\xe0" + b"x" * 64, headers={"content-type": "image/jpeg"})
            return _FakeResp(404)

    monkeypatch.setattr(httpx, "AsyncClient", _FakeAsyncClient)
    res = asyncio.run(comp_mod.get_companion_reference_image(q="Iron Man arc reactor"))
    assert seen_params and seen_params[0].get("pilicense") == "any"
    assert res["source"] == "wikipedia"
    assert res["title"] == "Iron Man's armor"
    assert res["data_uri"] and res["data_uri"].startswith("data:image/jpeg;base64,")


def test_is_visual_generation_request_matches_screen_explain_when_drawing_enabled():
    import importlib

    app_mod = importlib.import_module("sunday.api.app")
    assert app_mod._is_visual_generation_request("explain this", enable_drawing=True) is True
    assert app_mod._is_visual_generation_request("my screen", enable_drawing=True) is True
    assert app_mod._is_visual_generation_request("open brave browser", enable_drawing=True) is False
    assert app_mod._is_visual_generation_request("explain this", enable_drawing=False) is False


def test_message_needs_screen_context_gating():
    import importlib

    app_mod = importlib.import_module("sunday.api.app")
    assert app_mod._message_needs_screen_context("draw a solar system") is False
    assert app_mod._message_needs_screen_context("how does photosynthesis work") is False
    assert app_mod._message_needs_screen_context("explain merge sort") is False
    assert app_mod._message_needs_screen_context("explain this") is True
    assert app_mod._message_needs_screen_context("my screen") is True
    assert app_mod._message_needs_screen_context("fix this error") is True
    assert app_mod._message_needs_screen_context("what is on line 42") is True
    assert app_mod._message_needs_screen_context("explain") is True
    assert app_mod._message_needs_screen_context("break it down?", has_cached_highlight=True) is True


def test_extract_screen_ocr_items_sha1_cache_avoids_duplicate_runs(monkeypatch):
    import base64
    import sys
    import sunday.desktop.fast_actor as fa

    fa._OCR_ITEMS_CACHE.clear()
    calls = {"count": 0}

    class _FakeOcrEngine:
        def __call__(self, arr):
            calls["count"] += 1
            return ([[[[10, 10], [120, 10], [120, 32], [10, 32]], "Cached OCR Text", 0.96]], None)

    monkeypatch.setattr(fa, "_RAPID_OCR_ENGINE", _FakeOcrEngine())
    # Minimal valid 32x32 PNG bytes so PIL decodes cleanly without relying on external fixtures
    import io
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (32, 32), color=(20, 30, 40)).save(buf, format="PNG")
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")

    res1 = fa.extract_screen_ocr_items(b64, 1920, 1080)
    res2 = fa.extract_screen_ocr_items(b64, 1920, 1080)
    assert len(res1) == 1 and res1[0].text == "Cached OCR Text"
    assert len(res2) == 1 and res2[0].text == "Cached OCR Text"
    assert calls["count"] == 1
    assert sys.modules["sunday.desktop.fast_actor"] is fa


def test_resolve_visual_gemini_model_supports_cloud_and_web2api_catalog():
    import importlib
    import types

    app_mod = importlib.import_module("sunday.api.app")

    class _Cat:
        def __init__(self, entries):
            self._entries = entries

        def list(self):
            return self._entries

    gw_cloud = types.SimpleNamespace(
        catalog=_Cat([types.SimpleNamespace(provider="gemini", name="gemini-2.5-flash", enabled=True)])
    )
    assert app_mod._resolve_visual_gemini_model(gw_cloud) == "gemini-2.5-flash"

    gw_web2api = types.SimpleNamespace(
        catalog=_Cat([
            types.SimpleNamespace(provider="gemini", name="gemini-3.8-flash", enabled=True),
            types.SimpleNamespace(provider="gemini", name="gemini-4-hydrogen", enabled=True),
            types.SimpleNamespace(provider="gemini", name="gemini-4-carbon", enabled=True),
        ])
    )
    assert app_mod._resolve_visual_gemini_model(gw_web2api) == "gemini-4-hydrogen"

    gw_disabled = types.SimpleNamespace(
        catalog=_Cat([types.SimpleNamespace(provider="gemini", name="gemini-2.5-flash", enabled=False)])
    )
    assert app_mod._resolve_visual_gemini_model(gw_disabled) is None


def test_extract_directives_strips_accidental_line_prefixes_and_prompt_adapts_to_request():
    from sunday.voice.draw_dsl import DRAW_DSL_PROMPT_ADDENDUM, extract_directives_from_text

    raw = (
        "line: 0: Outer titanium shell locks the frame.\n"
        "line: 1: Seated plasma core pulses steadily.\n"
        "Keep the explanation natural with a colon: like time 12:30."
    )
    parsed = extract_directives_from_text(raw)
    assert "line: 0:" not in parsed.clean_spoken_text
    assert "line: 1:" not in parsed.clean_spoken_text
    assert "Outer titanium shell locks the frame." in parsed.clean_spoken_text
    assert "time 12:30." in parsed.clean_spoken_text
    assert "ADAPTIVE GEOMETRY & MOTION RULES" in DRAW_DSL_PROMPT_ADDENDUM
    assert "NEVER put `spin` on static housings" in DRAW_DSL_PROMPT_ADDENDUM


def test_reference_image_accepts_verbose_query_with_filler_words(monkeypatch) -> None:
    import asyncio
    import httpx
    import sunday.api.routers.companion as comp_mod
    from sunday.browser.network_guard import BrowserNetworkGuard

    comp_mod._REF_IMAGE_CACHE.clear()
    monkeypatch.setattr(BrowserNetworkGuard, "is_offline_locked", classmethod(lambda cls: False))

    class _FakeResp:
        def __init__(self, status_code=200, json_data=None, content=b"", headers=None):
            self.status_code = status_code
            self._json = json_data
            self.content = content
            self.headers = headers or {}

        def json(self):
            return self._json

    seen_searches = []

    class _FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def get(self, url, params=None):
            if "/page/summary/" in url:
                return _FakeResp(404, {})
            if "en.wikipedia.org/w/api.php" in url:
                q_term = (params or {}).get("gsrsearch", "")
                seen_searches.append(q_term)
                return _FakeResp(
                    200,
                    {
                        "query": {
                            "pages": {
                                "1": {
                                    "index": 0,
                                    "title": "Iron Man's armor (Marvel Cinematic Universe)",
                                    "extract": "Tony Stark powered armor featuring the chest Arc Reactor.",
                                    "thumbnail": {
                                        "source": "https://upload.wikimedia.org/armor/400px-armor.png",
                                        "width": 400,
                                        "height": 500,
                                    },
                                }
                            }
                        }
                    },
                )
            if "upload.wikimedia.org" in url:
                return _FakeResp(200, content=b"\x89PNG\r\n\x1a\n" + b"x" * 64, headers={"content-type": "image/png"})
            return _FakeResp(404)

    monkeypatch.setattr(httpx, "AsyncClient", _FakeAsyncClient)
    res = asyncio.run(comp_mod.get_companion_reference_image(q="Arc reactor Iron Man prop design"))
    assert res["source"] == "wikipedia"
    assert res["title"] == "Iron Man's armor (Marvel Cinematic Universe)"
    assert res["data_uri"] and res["data_uri"].startswith("data:image/png;base64,")
    assert seen_searches[0] == "Arc reactor Iron Man prop design"


def test_extract_directives_normalizes_shape_type_and_parts_aliases() -> None:
    from sunday.voice.draw_dsl import extract_directives_from_text

    raw = (
        '<<<DRAW {"op":"figure3d","id":"f1","shapes":['
        '{"shape":"tube","r":1.2,"h":0.3,"mat":"titanium"},'
        '{"type":"torus","r":0.8,"tube":0.06,"mat":"copper"},'
        '{"primitive":"sphere","r":0.3,"mat":"glow:sky"}'
        ']} >>>'
    )
    parsed = extract_directives_from_text(raw)
    assert len(parsed.draw_ops) == 1
    parts = parsed.draw_ops[0]["parts"]
    assert [pt["kind"] for pt in parts] == ["tube", "torus", "sphere"]


def test_reference_image_falls_back_cleanly_on_disambiguation_search(monkeypatch) -> None:
    import asyncio
    import httpx
    import sunday.api.routers.companion as comp_mod
    from sunday.browser.network_guard import BrowserNetworkGuard

    comp_mod._REF_IMAGE_CACHE.clear()
    monkeypatch.setattr(BrowserNetworkGuard, "is_offline_locked", classmethod(lambda cls: False))

    class _FakeResp:
        def __init__(self, status_code=200, json_data=None, content=b"", headers=None):
            self.status_code = status_code
            self._json = json_data
            self.content = content
            self.headers = headers or {}

        def json(self):
            return self._json

    class _FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def get(self, url, params=None):
            if "/page/summary/" in url:
                return _FakeResp(200, {"type": "disambiguation", "title": "Arc reactor"})
            if "en.wikipedia.org/w/api.php" in url:
                return _FakeResp(
                    200,
                    {
                        "query": {
                            "pages": {
                                "1": {
                                    "index": 0,
                                    "title": "Arc reactor",
                                    "pageprops": {"disambiguation": ""},
                                },
                                "2": {
                                    "index": 1,
                                    "title": "List of MCU devices",
                                    "thumbnail": {"source": "https://upload.wikimedia.org/list.png", "width": 300, "height": 300},
                                },
                                "3": {
                                    "index": 2,
                                    "title": "Tony Stark (Marvel Cinematic Universe)",
                                    "extract": "Fictional superhero character.",
                                    "thumbnail": {"source": "https://upload.wikimedia.org/tony/220px-tony.png", "width": 220, "height": 264},
                                },
                                "4": {
                                    "index": 3,
                                    "title": "Iron Man's armor (Marvel Cinematic Universe)",
                                    "extract": "Miniature power source worn in the chestplate.",
                                    "thumbnail": {"source": "https://upload.wikimedia.org/armor/220px-armor.png", "width": 220, "height": 264},
                                },
                            }
                        }
                    },
                )
            if "upload.wikimedia.org" in url:
                return _FakeResp(200, content=b"\x89PNG\r\n\x1a\n" + b"x" * 64, headers={"content-type": "image/png"})
            return _FakeResp(404)

    monkeypatch.setattr(httpx, "AsyncClient", _FakeAsyncClient)
    res = asyncio.run(comp_mod.get_companion_reference_image(q="Arc reactor"))
    assert res["source"] == "wikipedia"
    assert res["title"] == "Iron Man's armor (Marvel Cinematic Universe)"
    assert res["data_uri"] and res["data_uri"].startswith("data:image/png;base64,")


def test_normalize_screen_ctx_to_canvas_space_secondary_monitor():
    from sunday.desktop.context_harvester import normalize_screen_ctx_to_canvas_space

    raw_ctx = {
        "screen_width": 2560,
        "screen_height": 1440,
        "monitor_origin": [1920, 0],
        "cursor": [3200, 720],
        "ocr_items": [
            {"text": "Leader Election", "rect": [2560, 360, 640, 48], "center": [2880, 384]},
        ],
        "calm_board_slots": [
            [1960, 144, 560, 400],
            [3840, 144, 560, 400],
        ],
    }

    norm = normalize_screen_ctx_to_canvas_space(raw_ctx)
    assert norm["screen_width"] == 1920
    assert norm["screen_height"] == 1080
    assert norm["monitor_origin"] == [0, 0]
    assert norm["_canvas_normalized"] is True

    # cursor: (3200 - 1920) * (1920 / 2560) = 1280 * 0.75 = 960; 720 * 0.75 = 540
    assert norm["cursor"] == [960, 540]
    # ocr_items: (2560 - 1920)*0.75=480, 360*0.75=270, 640*0.75=480, 48*0.75=36
    assert norm["ocr_items"][0]["rect"] == [480, 270, 480, 36]
    assert norm["ocr_items"][0]["center"] == [720, 288]
    # calm_board_slots: (1960 - 1920)*0.75=30, 144*0.75=108, 560*0.75=420, 400*0.75=300
    assert norm["calm_board_slots"][0] == [30, 108, 420, 300]
    assert norm["calm_board_slots"][1] == [1440, 108, 420, 300]


def test_snap_draw_op_to_screen_context_target_text_and_vlm_normalized():
    from sunday.voice.draw_dsl import snap_draw_op_to_screen_context

    screen_ctx = {
        "screen_width": 1920,
        "screen_height": 1080,
        "monitor_origin": [0, 0],
        "_canvas_normalized": True,
        "ocr_items": [
            {
                "text": "Leader Election: Randomized election timeouts avoid split votes",
                "rect": [340, 220, 620, 28],
            },
            {
                "text": "Log Replication: AppendEntries RPC commits once majority ACKs",
                "rect": [340, 260, 640, 28],
            },
            {
                "text": "Safety Property: Leaders must contain all committed entries",
                "rect": [700, 600, 500, 30],
            },
        ],
    }

    # 1. Off-target highlight with target_text snaps onto exact OCR line rect
    op_by_text = {
        "op": "highlight",
        "id": "hl_text",
        "x": 90,
        "y": 90,
        "w": 200,
        "h": 24,
        "target_text": "Randomized election timeouts avoid split votes",
    }
    snapped_text = snap_draw_op_to_screen_context(op_by_text, screen_ctx)
    assert snapped_text["x"] == 336
    assert snapped_text["y"] == 218
    assert snapped_text["w"] == 628
    assert snapped_text["h"] == 32

    # 2. 0..1000 VLM-normalized highlight (no target_text) maps to 1920x1080 OCR rect:
    # OCR [700, 600, 500, 30] in 0..1000 coords is ~ [365, 556, 260, 28]
    op_vlm = {
        "op": "highlight",
        "id": "hl_vlm",
        "x": 365,
        "y": 556,
        "w": 260,
        "h": 28,
    }
    snapped_vlm = snap_draw_op_to_screen_context(op_vlm, screen_ctx)
    assert snapped_vlm["x"] == 696
    assert snapped_vlm["y"] == 598
    assert snapped_vlm["w"] == 508
    assert snapped_vlm["h"] == 34


def test_classify_visual_depth_modes():
    from sunday.voice.draw_dsl import classify_visual_depth

    assert classify_visual_depth("where is settings") == "focused"
    assert classify_visual_depth("draw a 3D gear") == "structured"
    assert (
        classify_visual_depth(
            "explain how distributed Raft consensus leader election and log replication work in depth"
        )
        == "deep"
    )


def test_draw_dsl_coaxial_arc_reactor_rules_and_centered_coords():
    from sunday.voice.draw_dsl import DRAW_DSL_PROMPT_ADDENDUM, build_adaptive_visual_directive

    assert "+Z" in DRAW_DSL_PROMPT_ADDENDUM
    assert "NEVER put `gear` parts on electromagnetic/plasma reactors" in DRAW_DSL_PROMPT_ADDENDUM
    assert '"x":580,"y":230,"w":760,"h":560' in DRAW_DSL_PROMPT_ADDENDUM
    assert "x=730" in DRAW_DSL_PROMPT_ADDENDUM
    assert "x=242" in build_adaptive_visual_directive("deep", has_screen=False)


def test_is_visual_generation_request_matches_design_and_follow_up_show_working():
    import importlib

    app_mod = importlib.import_module("sunday.api.app")
    assert app_mod._is_visual_generation_request("design a modern arc reactor", enable_drawing=True) is True
    assert app_mod._is_visual_generation_request("also show its working and estimated power output", enable_drawing=True) is True
    assert app_mod._is_visual_generation_request("sculpt an arc reactor", enable_drawing=False) is True
    assert app_mod._is_visual_generation_request("open brave browser", enable_drawing=True) is False


def test_draw_dsl_includes_cutaway_primitives_coupled_kinematics_and_followups():
    from sunday.voice.draw_dsl import DRAW_DSL_PROMPT_ADDENDUM, extract_directives_from_text

    for kw in (
        "cutaway_block",
        "crankshaft",
        "crank_piston",
        "crank_rod",
        "valve_intake",
        "spark_flash",
        "followups",
        '"x":580,"y":230,"w":760,"h":560',
    ):
        assert kw in DRAW_DSL_PROMPT_ADDENDUM

    parsed = extract_directives_from_text(
        'Engine ready. <<<DRAW {"op":"followups","items":["Show 4 cylinders","Quiz me"]} >>>'
    )
    assert parsed.clean_spoken_text == "Engine ready."
    assert parsed.draw_ops == [{"op": "followups", "items": ["Show 4 cylinders", "Quiz me"]}]


def test_resolve_visual_gemini_model_prefers_flash_lite_over_rate_limited_flash():
    import importlib
    import types

    app_mod = importlib.import_module("sunday.api.app")

    class _Cat:
        def __init__(self, entries):
            self._entries = entries

        def list(self):
            return self._entries

    gw = types.SimpleNamespace(
        catalog=_Cat([
            types.SimpleNamespace(provider="gemini", name="gemini-3.5-flash-lite", enabled=True),
            types.SimpleNamespace(provider="gemini", name="gemini-3.5-flash", enabled=True),
        ])
    )
    assert app_mod._resolve_visual_gemini_model(gw) == "gemini-3.5-flash-lite"


def test_draw_dsl_includes_universal_3d_coordinate_and_clearance_grounding():
    from sunday.voice.draw_dsl import DRAW_DSL_PROMPT_ADDENDUM

    for kw in (
        "Coordinate & Clearance Grounding",
        "`+Y` is up",
        "`+Z` faces the viewer",
        "[-1.5, 1.5]",
        "`from`/`to` endpoints",
        "at most ONE upright `cutaway_block`",
    ):
        assert kw in DRAW_DSL_PROMPT_ADDENDUM


def test_figure3d_block_parsing_streaming_and_prompt_docs():
    from sunday.voice.draw_dsl import (
        DRAW_DSL_PROMPT_ADDENDUM,
        StreamingDirectiveFilter,
        extract_directives_from_text,
    )

    for kw in (
        "<<<FIGURE3D",
        "f.tick",
        "f.beat",
        "thick",
        "cut: true",
        "f.blob",
        "f.lathe",
        "f.extrude",
        "f.surface",
        "f.readout",
    ):
        assert kw in DRAW_DSL_PROMPT_ADDENDUM

    raw = (
        "Watch how the chamber compresses.\n"
        '<<<FIGURE3D id="pump1" title="Heart Pump" x=580 y=230 w=760 h=560\n'
        "f.beat(0)\n"
        "const body = f.blob({ balls: [[0,0,0,0.4]], mat: 'paint:crimson' })\n"
        "f.tick((t) => { body.scale = 1 + 0.08 * sin(t * 4) })\n"
        ">>>\n"
        "Now it pumps steadily."
    )
    parsed = extract_directives_from_text(raw)
    assert "FIGURE3D" not in parsed.clean_spoken_text
    assert "f.tick" not in parsed.clean_spoken_text
    assert "Watch how the chamber compresses." in parsed.clean_spoken_text
    assert "Now it pumps steadily." in parsed.clean_spoken_text
    assert len(parsed.draw_ops) == 1
    fig = parsed.draw_ops[0]
    assert fig["op"] == "figure3d"
    assert fig["id"] == "pump1"
    assert fig["title"] == "Heart Pump"
    assert fig["framed"] is False
    assert "f.blob" in fig["code"]

    filt = StreamingDirectiveFilter()
    chunks = [
        "First sentence. <<<FIG",
        'URE3D id="f2"\nf.beat(0)\nf.cyl({ r: 0.5',
        ", h: 1 })\n>>> Second sentence.",
    ]
    spoken = []
    ops = []
    for c in chunks:
        d = filt.feed(c)
        spoken.append(d.clean_spoken_text)
        ops.extend(d.draw_ops)
    tail = filt.flush()
    spoken.append(tail.clean_spoken_text)
    ops.extend(tail.draw_ops)

    full_spoken = "".join(spoken)
    assert "FIGURE3D" not in full_spoken
    assert "f.beat" not in full_spoken
    assert "First sentence." in full_spoken
    assert "Second sentence." in full_spoken
    assert len(ops) == 1
    assert ops[0]["op"] == "figure3d"
    assert ops[0]["id"] == "f2"
    assert "f.cyl" in ops[0]["code"]


def test_figure3d_fenced_and_unclosed_tail_recovery():
    from sunday.voice.draw_dsl import StreamingDirectiveFilter, extract_directives_from_text

    fenced = (
        "Here is the model.\n"
        "```text\n"
        '<<<FIGURE3D id="fenced1" title="Piston"\n'
        "f.cyl({ r: 0.4, h: 0.8 })\n"
        ">>>\n"
        "```\n"
        "Done."
    )
    parsed = extract_directives_from_text(fenced)
    assert "```" not in parsed.clean_spoken_text
    assert "f.cyl" not in parsed.clean_spoken_text
    assert len(parsed.draw_ops) == 1
    assert parsed.draw_ops[0]["id"] == "fenced1"

    filt = StreamingDirectiveFilter()
    d1 = filt.feed('Intro line.\n<<<FIGURE3D id="unclosed1"\nf.sphere({ r: 0.5 })')
    d2 = filt.flush()
    spoken = d1.clean_spoken_text + d2.clean_spoken_text
    ops = d1.draw_ops + d2.draw_ops
    assert "f.sphere" not in spoken
    assert "Intro line." in spoken
    assert len(ops) == 1
    assert ops[0]["id"] == "unclosed1"
    assert "f.sphere" in ops[0]["code"]


def test_figure3d_strips_inner_markdown_fences():
    from sunday.voice.draw_dsl import extract_directives_from_text

    raw = (
        '<<<FIGURE3D id="inner_fence"\n'
        "```js\n"
        "const f = figure()\n"
        "f.box({ w: 1, h: 1, d: 1 })\n"
        "```\n"
        ">>>"
    )
    parsed = extract_directives_from_text(raw)
    assert len(parsed.draw_ops) == 1
    code = parsed.draw_ops[0]["code"]
    assert not code.startswith("```")
    assert not code.endswith("```")
    assert "f.box" in code


def test_companion_debug_render_saves_files_and_respects_disable_flag(monkeypatch):
    import base64
    import os
    from pathlib import Path
    from fastapi.testclient import TestClient
    from sunday.api.app import app
    from sunday.core.security import token_store

    tok = token_store.generate_token("draw-dsl-debug", scope="desktop")
    client = TestClient(app, headers={"Authorization": f"Bearer {tok}"})
    png_b64 = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32).decode("ascii")
    custom_debug = os.environ.get("SUNDAY_DEBUG_RENDERS_DIR", "").strip()
    debug_dir = Path(custom_debug) if custom_debug else (Path(__file__).resolve().parents[2] / "debug_renders")
    created_files: list[Path] = []
    try:
        monkeypatch.setenv("SUNDAY_SAVE_DEBUG_RENDERS", "1")
        res = client.post(
            "/companion/debug-render",
            json={
                "id": "unit_test_fig",
                "title": "Test Reactor",
                "kind": "figure3d_program",
                "data_uri": f"data:image/png;base64,{png_b64}",
                "code": "f.box({ w: 1, h: 1, d: 1 })",
                "node_count": 1,
                "width": 760,
                "height": 560,
            },
        )
        assert res.status_code == 200
        body = res.json()
        assert body["ok"] is True
        assert body["saved"] is True
        for key in ("png_file", "js_file", "meta_file"):
            p = debug_dir / body[key]
            created_files.append(p)
            assert p.exists()

        monkeypatch.setenv("SUNDAY_SAVE_DEBUG_RENDERS", "0")
        res_off = client.post(
            "/companion/debug-render",
            json={
                "id": "unit_test_fig_off",
                "data_uri": f"data:image/png;base64,{png_b64}",
            },
        )
        assert res_off.status_code == 200
        assert res_off.json()["saved"] is False
    finally:
        for p in created_files:
            if p.exists():
                p.unlink()


def test_draw_dsl_prompt_enforces_universal_3d_detail_craftsmanship():
    from sunday.voice.draw_dsl import DRAW_DSL_PROMPT_ADDENDUM, build_adaptive_visual_directive, classify_visual_depth

    for kw in ("20–55 parts", "f.fan", "counter-rotating", "copies", "around", "axis: 'z'"):
        assert kw in DRAW_DSL_PROMPT_ADDENDUM
    assert "progressive explanation `board`s" in DRAW_DSL_PROMPT_ADDENDUM
    assert "up to 2 side-by-side `<<<FIGURE3D>>>`" in DRAW_DSL_PROMPT_ADDENDUM

    assert classify_visual_depth("show the working of a car engine") == "deep"
    assert classify_visual_depth("compare turbocharger vs supercharger") == "deep"
    assert classify_visual_depth("draw a 3D gear") == "structured"
    deep_dir = build_adaptive_visual_directive("deep", has_screen=False)
    assert "progressive explanation `board`s" in deep_dir


def test_single_line_figure3d_extraction_and_visual_gemini_model_selection(monkeypatch):
    import importlib
    import types
    from sunday.voice.draw_dsl import extract_directives_from_text

    raw = (
        "Here is your Arc Reactor.\n"
        '<<<FIGURE3D id="arc1" title="Arc Reactor" x=580 y=230 w=760 h=560 framed=false '
        "f.beat(0) const a = f.cyl({ r: 0.8 }) f.label(a, 'Housing') >>>\n"
        "Done."
    )
    parsed = extract_directives_from_text(raw)
    assert len(parsed.draw_ops) == 1
    assert parsed.draw_ops[0]["id"] == "arc1"
    assert parsed.draw_ops[0]["title"] == "Arc Reactor"
    assert "f.beat(0)" in parsed.draw_ops[0]["code"]
    assert "f.cyl" not in parsed.clean_spoken_text

    app_mod = importlib.import_module("sunday.api.app")
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.delenv("SUNDAY_GEMINI_MODEL", raising=False)
    monkeypatch.setattr(app_mod.settings, "gemini_model", "gemini-3.5-flash-lite", raising=False)

    class _Cat:
        def list(self):
            return [
                types.SimpleNamespace(provider="gemini", name="gemini-3.5-flash-lite", enabled=True),
                types.SimpleNamespace(provider="gemini", name="gemini-3.5-flash", enabled=True),
            ]

    gw = types.SimpleNamespace(catalog=_Cat())
    assert app_mod._resolve_visual_gemini_model(gw) == "gemini-3.5-flash-lite"


def test_draw_dsl_prompt_has_universal_spatial_craftsmanship_rules() -> None:
    from sunday.voice.draw_dsl import DRAW_DSL_PROMPT_ADDENDUM

    assert "align: 'tangent'" in DRAW_DSL_PROMPT_ADDENDUM
    assert "recessed backplate" in DRAW_DSL_PROMPT_ADDENDUM
    assert "for" in DRAW_DSL_PROMPT_ADDENDUM


def test_refine_figure3d_endpoint_critique_and_toggle(monkeypatch) -> None:
    import importlib
    import types
    from fastapi.testclient import TestClient
    from sunday.intelligence.modes import OfflineLock, OperatingMode

    app_mod = importlib.import_module("sunday.api.app")

    class _FakeCreds:
        def has_api_key(self, prov: str) -> bool:
            return prov == "gemini"

    class _FakeCat:
        def list(self):
            return [types.SimpleNamespace(provider="gemini", name="gemini-2.5-flash", enabled=True)]

    reply_state = {"text": "LOOKS_GOOD"}

    class _FakeGateway:
        catalog = _FakeCat()
        credential_resolver = _FakeCreds()

        def _get_active_modes(self):
            return OperatingMode.AUTO, OfflineLock.UNLOCKED

        async def generate(self, **kwargs):
            return types.SimpleNamespace(text=reply_state["text"])

    monkeypatch.setattr(app_mod, "get_model_gateway", lambda: _FakeGateway())
    monkeypatch.delenv("SUNDAY_3D_VISUAL_CRITIQUE", raising=False)

    from sunday.core.security import token_store
    tok = token_store.generate_token("draw-dsl-refine", scope="desktop")
    client = TestClient(app_mod.app, headers={"Authorization": f"Bearer {tok}"})
    dummy_png = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
    base_payload = {
        "id": "arc1",
        "title": "Arc Reactor",
        "code": "f.beat(0); const c = f.tube({ r: 1.2, h: 0.2, thick: 0.1, axis: 'z' });",
        "data_uri": dummy_png,
        "node_count": 4,
    }

    r1 = client.post("/companion/refine-figure3d", json=base_payload)
    assert r1.status_code == 200
    assert r1.json()["refined"] is False

    refined_js = (
        "f.beat(0);\n"
        "const backplate = f.cyl({ r: 1.25, h: 0.08, mat: 'gunmetal', axis: 'z', pos: [0, 0, -0.08] });\n"
        "const ring = f.torus({ r: 0.78, tube: 0.08, mat: 'glow:cyan', axis: 'z' });\n"
        "const coils = f.torus({ r: 0.16, tube: 0.03, mat: 'copper', pos: [0, 0.78, 0], around: { count: 10, axis: 'z', align: 'tangent' } });\n"
    )
    reply_state["text"] = f"```js\n{refined_js}```"
    r2 = client.post("/companion/refine-figure3d", json=base_payload)
    assert r2.status_code == 200
    body2 = r2.json()
    assert body2["refined"] is True
    assert "```" not in body2["code"]
    assert "align: 'tangent'" in body2["code"]

    monkeypatch.setenv("SUNDAY_3D_VISUAL_CRITIQUE", "0")
    r3 = client.post("/companion/refine-figure3d", json=base_payload)
    assert r3.status_code == 200
    assert r3.json() == {"ok": True, "refined": False, "reason": "disabled"}

    r4 = client.post(
        "/companion/debug-render",
        json={
            "id": "board_float_test",
            "title": "Float Width Test",
            "kind": "board",
            "data_uri": dummy_png,
            "node_count": 3,
            "width": 440.6,
            "height": 340.2,
        },
    )
    assert r4.status_code == 200
    assert r4.json()["ok"] is True


def test_hybrid_draw_figure3d_and_unclosed_stream_recovery(monkeypatch) -> None:
    import importlib
    from fastapi.testclient import TestClient
    from sunday.voice.draw_dsl import StreamingDirectiveFilter, extract_directives_from_text

    hybrid_raw = (
        "<<<DRAW {\"op\":\"clear\"} >>>\n"
        "<<<DRAW {\"op\":\"figure3d\",\"id\":\"tok1\",\"title\":\"Tokamak\"}\n"
        "f.beat(0);\n"
        "const c = f.cyl({ r: 0.5, h: 1.0 });\n"
        ">>>\n"
        "Here is the tokamak."
    )
    parsed = extract_directives_from_text(hybrid_raw)
    figs = [op for op in parsed.draw_ops if op.get("op") == "figure3d"]
    assert len(figs) == 1
    assert figs[0]["id"] == "tok1"
    assert "f.cyl" in figs[0]["code"]
    assert parsed.clean_spoken_text == "Here is the tokamak."

    flt = StreamingDirectiveFilter()
    p1 = flt.feed('Here is the model. <<<DRAW {"op":"figure3d","id":"u1"}\nf.beat(0); const a = f.box({})')
    assert p1.clean_spoken_text == "Here is the model. "
    p2 = flt.flush()
    assert len(p2.draw_ops) == 1
    assert p2.draw_ops[0]["id"] == "u1"
    assert "f.box" in p2.draw_ops[0]["code"]

    app_mod = importlib.import_module("sunday.api.app")
    monkeypatch.setattr(app_mod, "_resolve_visual_gemini_model", lambda gw: None)
    from sunday.core.security import token_store
    tok = token_store.generate_token("draw-dsl-hybrid", scope="desktop")
    client = TestClient(app_mod.app, headers={"Authorization": f"Bearer {tok}"})
    dummy_png = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
    r_disabled = client.post(
        "/companion/refine-figure3d",
        json={
            "id": "arc1",
            "title": "Arc",
            "code": "f.beat(0); const c = f.cyl({ r: 0.5 });",
            "data_uri": dummy_png,
            "node_count": 1,
        },
    )
    assert r_disabled.status_code == 200
    assert r_disabled.json() == {"ok": True, "refined": False, "reason": "vision_unavailable"}


def test_fast_assist_extracts_figure3d_and_forwards_canvas_state(monkeypatch) -> None:
    import importlib
    import types
    from fastapi.testclient import TestClient
    from sunday.api.routers.intelligence import _optional_loopback_wake_auth

    app_mod = importlib.import_module("sunday.api.app")
    captured_prompts: list[str] = []

    class _FakeGateway:
        async def generate(self, prompt: str, **kwargs):
            captured_prompts.append(prompt)
            return types.SimpleNamespace(
                text=(
                    'Here is a 3D turbine model. '
                    '<<<FIGURE3D id="turb1" title="Turbine" framed="false"\n'
                    'f.beat(0); f.cyl({ r: 0.4, h: 1.2, mat: "steel" });\n'
                    '>>>'
                )
            )

    monkeypatch.setattr(app_mod, "get_model_gateway", lambda: _FakeGateway())
    monkeypatch.setattr(app_mod, "_account_id", lambda auth: None)

    old_override = app_mod.app.dependency_overrides.get(_optional_loopback_wake_auth)
    app_mod.app.dependency_overrides[_optional_loopback_wake_auth] = lambda: {"sub": "test-user"}
    try:
        client = TestClient(app_mod.app)
        resp = client.post(
            "/voice/fast-assist",
            json={
                "transcript": "Draw a 3d turbine",
                "awake": True,
                "include_screen": False,
                "canvas_state": "board: prev_diagram_1",
            },
        )
        assert resp.status_code == 200
        data = resp.json()
        assert any("[Current On-Screen Canvas State]" in p and "board: prev_diagram_1" in p for p in captured_prompts)
        assert isinstance(data.get("draw_ops"), list) and len(data["draw_ops"]) == 1
        assert data["draw_ops"][0]["op"] == "figure3d"
        assert data["draw_ops"][0]["id"] == "turb1"
        assert "<<<FIGURE3D" not in data["reply"]
    finally:
        if old_override is None:
            app_mod.app.dependency_overrides.pop(_optional_loopback_wake_auth, None)
        else:
            app_mod.app.dependency_overrides[_optional_loopback_wake_auth] = old_override


def test_scroll_cue_and_walkthrough_directive() -> None:
    from sunday.voice.draw_dsl import (
        build_adaptive_visual_directive,
        extract_directives_from_text,
        is_multi_topic_screen_walkthrough,
    )

    assert is_multi_topic_screen_walkthrough("explain all 10 topics on my screen") is True
    assert is_multi_topic_screen_walkthrough("explain everything on my page") is True
    assert is_multi_topic_screen_walkthrough("explain every on my page") is True
    assert is_multi_topic_screen_walkthrough("walk me through the whole page") is True
    assert is_multi_topic_screen_walkthrough("normal question", scroll_continuation=True) is True
    assert is_multi_topic_screen_walkthrough("what is photosynthesis?") is False

    directive = build_adaptive_visual_directive(
        "deep",
        has_screen=True,
        scroll_continuation=True,
        is_walkthrough=True,
        auto_scroll_approved=True,
    )
    assert "LIVE SCROLL-FOLLOWING PAGE WALKTHROUGH MODE" in directive
    assert "transition_topic" in directive
    assert "Detailed Explanation Board" in directive
    assert "Auto-scroll is active" in directive

    parsed_tr = extract_directives_from_text('<<<DRAW {"op":"transition_topic"} >>> Next topic.')
    assert parsed_tr.draw_ops == [{"op": "transition_topic"}]
    assert parsed_tr.clean_spoken_text == "Next topic."

    parsed = extract_directives_from_text(
        'Scroll to topic 2 and we will draw that next. <<<DRAW {"op":"scroll_cue","id":"sc1","line":3,"label":"Scroll to topic 2","x":1320,"y":860} >>>'
    )
    assert len(parsed.draw_ops) == 1
    assert parsed.draw_ops[0]["op"] == "scroll_cue"
    assert parsed.draw_ops[0]["label"] == "Scroll to topic 2"
    assert "<<<DRAW" not in parsed.clean_spoken_text

    cleaned_empty = extract_directives_from_text("<<< >>>\nNeural networks learn.")
    assert cleaned_empty.clean_spoken_text == "Neural networks learn."
    cleaned_invented = extract_directives_from_text("<<<VISUAL_BEAT line=0>>>Game theory maps choices.")
    assert cleaned_invented.clean_spoken_text == "Game theory maps choices."


def test_diagram_safe_snapping_and_reading_column_clamp() -> None:
    from sunday.voice.draw_dsl import snap_draw_op_to_screen_context

    screen_ctx = {
        "screen_width": 1920,
        "screen_height": 1080,
        "_canvas_normalized": True,
        "content_column_x": [706, 1474],
        "embedded_diagram_rects": [[706, 360, 768, 432]],
        "ocr_items": [
            {"text": "4. Neural Networks", "rect": [706, 200, 320, 34], "center": [866, 217]},
        ],
    }
    # Unlabeled frame inside embedded_diagram_rects must preserve its diagram coordinates
    frame_op = {"op": "frame", "id": "nn_hid", "x": 860, "y": 390, "w": 240, "h": 350}
    snapped_frame = snap_draw_op_to_screen_context(frame_op, screen_ctx)
    assert (snapped_frame["x"], snapped_frame["y"], snapped_frame["w"], snapped_frame["h"]) == (860, 390, 240, 350)

    # Highlight bleeding into empty left margin is clamped to content_column_x
    hl_op = {"op": "highlight", "id": "h1", "x": 320, "y": 270, "w": 680, "h": 28}
    snapped_hl = snap_draw_op_to_screen_context(hl_op, screen_ctx)
    assert snapped_hl["x"] >= 700 and snapped_hl["x"] + snapped_hl["w"] <= 1480









