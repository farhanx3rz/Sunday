"""API routes for Hyperaware Context, Scroll/Guided Canvas, Proactive Morning Deck, Learned How-Tos, and Chrome CDP."""

from __future__ import annotations

import os
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from sunday.core.security import require_auth, require_scope
from sunday.desktop.context_harvester import (
    build_structured_screen_map,
    extract_positioned_ocr_screen_items,
    get_recent_cached_highlight,
    harvest_active_page_context,
    harvest_highlighted_text,
    snapshot_highlighted_selection,
)
from sunday.desktop.fast_actor import capture_fast_screen_context, prewarm_screen_context
from sunday.desktop.guided_walkthrough import get_guided_walkthrough_controller
from sunday.desktop.scroll_and_stale_tracker import get_scroll_and_stale_tracker
from sunday.memory.standing_context import get_companion_context_bridge, get_learned_howtos
from sunday.memory.user_model import get_dialectic_user_model
from sunday.proactive import get_proactive_coordinator
import logging
from sunday.api import conversation_intent
from sunday.api import runtime
from sunday.api.routers import system_modes
logger = logging.getLogger(__name__)

router = APIRouter(tags=["companion"])


def _emit_canvas_ws(account_id: Any, event_type: str, payload: Dict[str, Any]) -> None:
    if hasattr(runtime, "_emit_ws_raw"):
        try:
            runtime._emit_ws_raw(account_id, event_type, None, payload)
        except Exception as exc:
            logger.debug("Ignored error in _emit_canvas_ws: %s", exc)


@router.get("/companion/desktop-health")
async def get_companion_desktop_health(request: Request) -> Dict[str, Any]:
    """Report whether the running backend owns an interactive Windows desktop capable of foreground inspection & capture."""
    import os
    from sunday.desktop.fast_actor import _foreground_window_meta

    client_host = getattr(getattr(request, "client", None), "host", "") or ""
    allowed_hosts = {"127.0.0.1", "::1", "localhost"}
    if os.environ.get("PYTEST_CURRENT_TEST"):
        allowed_hosts.add("testclient")
    if client_host not in allowed_hosts:
        raise HTTPException(status_code=403, detail="loopback_only")

    hwnd = 0
    can_capture = False
    try:
        meta = _foreground_window_meta(include_windows=False)
        hwnd = int(meta.get("hwnd") or 0)
    except Exception:
        hwnd = 0

    try:
        import mss

        sct_cls = getattr(mss, "MSS", mss.mss)
        with sct_cls() as sct:
            shot = sct.grab({"left": 0, "top": 0, "width": 1, "height": 1})
            can_capture = bool(shot is not None and getattr(shot, "size", None))
    except Exception:
        can_capture = False

    return {
        "ok": True,
        "has_desktop": bool(hwnd != 0 and can_capture),
        "hwnd": hwnd,
        "can_capture": can_capture,
    }


@router.get("/companion/context")
async def get_companion_context(
    include_screenshot: bool = False,
    allow_clipboard_fallback: bool = False,
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    """Capture active window, highlighted text, and DeepSeek-ready screen map."""
    hl = harvest_highlighted_text(allow_clipboard_fallback=allow_clipboard_fallback)
    ctx = capture_fast_screen_context(
        include_screenshot_b64=include_screenshot,
        include_controls=True,
    )
    if ctx.get("screenshot_b64") and not ctx.get("ocr_items"):
        pos_ocr = extract_positioned_ocr_screen_items(ctx)
        if pos_ocr:
            ctx["ocr_items"] = pos_ocr
            ctx["ocr_text"] = " ".join(str(it.get("text") or "").strip() for it in pos_ocr if it.get("text"))[:4500]
    page = harvest_active_page_context(int(ctx.get("hwnd") or 0), window_meta=ctx)
    ctx["highlighted_text"] = hl.get("text") or get_recent_cached_highlight()
    ctx["highlight_source"] = hl.get("source", "none")
    ctx["url"] = page.get("url", "")
    ctx["screen_map"] = build_structured_screen_map(ctx)
    return ctx


_REF_IMAGE_CACHE: Dict[str, Dict[str, Any]] = {}


@router.post("/companion/snapshot-selection")
async def snapshot_companion_selection(
    request: Request,
    auth: Any = Depends(require_scope("desktop", "admin")),
) -> Dict[str, Any]:
    """Snapshot any active UIA selection and prewarm unobstructed monitor capture before Notch focus/expansion."""
    from sunday.core.security import validate_provisioning_request

    client_host = getattr(getattr(request, "client", None), "host", "") or ""
    allowed_hosts = {"127.0.0.1", "::1", "localhost"}
    if os.environ.get("PYTEST_CURRENT_TEST"):
        allowed_hosts.add("testclient")
    if client_host not in allowed_hosts:
        raise HTTPException(status_code=403, detail="loopback_only")
    validate_provisioning_request(request)
    res = snapshot_highlighted_selection(allow_clipboard_fallback=False)
    try:
        prewarm_screen_context(force=True)
    except Exception as exc:
        logger.debug("Ignored error in snapshot_companion_selection: %s", exc)
    txt = str(res.get("text") or "").strip()
    return {"captured": bool(txt), "length": len(txt), "source": res.get("source", "none")}


@router.get("/companion/reference-image")
async def get_companion_reference_image(
    q: str = "",
    request: Request = None,
    auth: Any = Depends(require_scope("desktop", "admin")),
) -> Dict[str, Any]:
    """Fetch a clean thumbnail data URI for Polaroid reference_card visuals while obeying Offline Lock."""
    import base64
    import re as _re
    import urllib.parse
    import httpx
    from sunday.browser.network_guard import BrowserNetworkGuard

    if request is not None:
        client_host = getattr(getattr(request, "client", None), "host", "") or ""
        allowed_hosts = {"127.0.0.1", "::1", "localhost"}
        if _os.environ.get("PYTEST_CURRENT_TEST"):
            allowed_hosts.add("testclient")
            allowed_hosts.add("")
        if client_host not in allowed_hosts:
            raise HTTPException(status_code=403, detail="loopback_only")

    query = " ".join((q or "").strip().split())[:120]
    if not query:
        return {"data_uri": None, "title": "", "source": "none"}

    if BrowserNetworkGuard.is_offline_locked():
        return {"data_uri": None, "offline_locked": True, "title": query, "source": "offline_lock"}

    key = query.lower()
    if key in _REF_IMAGE_CACHE:
        return _REF_IMAGE_CACHE[key]

    _STOPWORDS = {
        "the", "and", "for", "with", "from", "into", "suit", "model", "drawing", "figure", "image",
        "prop", "design", "diagram", "concept", "illustration", "photo", "picture", "architecture",
        "overview", "render", "3d", "realistic", "schematic", "cutaway", "cross", "section",
        "view", "style", "detailed", "visual", "art", "artwork", "replica", "closeup", "close",
        "montage", "collage", "comparison", "scale", "order", "structure", "poster", "chart",
        "labeled", "labelled", "infographic",
    }

    def _stem(tok: str) -> str:
        return tok[:-1] if len(tok) >= 4 and tok.endswith("s") else tok

    def _score_candidate(candidate_title: str, extract: str = "", *, width: Any = 0, height: Any = 0, rank_idx: int = 0, min_commons: bool = False) -> float:
        c_low = (candidate_title or "").lower()
        q_tokens = [
            tok
            for tok in _re.findall(r"[a-z0-9]+", query.lower())
            if len(tok) >= 3 and tok not in _STOPWORDS
        ]
        if not q_tokens:
            q_tokens = [tok for tok in _re.findall(r"[a-z0-9]+", query.lower()) if len(tok) >= 2]
        if not q_tokens:
            return -1.0
        q_stems = [_stem(tok) for tok in q_tokens]
        c_tokens = set(_re.findall(r"[a-z0-9]+", c_low))
        c_stems = {_stem(tok) for tok in c_tokens}
        title_hits = sum(
            1
            for tok, st in zip(q_tokens, q_stems)
            if tok in c_tokens or st in c_stems or (len(st) >= 4 and st in c_low)
        )
        if min_commons:
            needed_common = 2 if len(q_tokens) >= 3 else (max(2, (len(q_tokens) + 1) // 2) if len(q_tokens) >= 2 else 1)
            if " ".join(q_tokens) in c_low or title_hits >= needed_common:
                return title_hits * 3.0 - rank_idx * 0.1
            return -1.0

        ext_low = (extract or "")[:300].lower()
        e_tokens = set(_re.findall(r"[a-z0-9]+", ext_low))
        combined_tokens = c_tokens | e_tokens
        combined_stems = {_stem(tok) for tok in combined_tokens}
        combined_text = f"{c_low} {ext_low}"
        combined_hits = sum(
            1
            for tok, st in zip(q_tokens, q_stems)
            if tok in combined_tokens or st in combined_stems or (len(st) >= 4 and st in combined_text)
        )
        needed = max(2, (len(q_tokens) + 1) // 2) if len(q_tokens) >= 2 else 1
        relevant = (
            (" ".join(q_tokens) in c_low)
            or (title_hits >= needed)
            or (title_hits >= 1 and combined_hits >= needed)
            or (len(q_tokens) >= 2 and combined_hits == len(q_tokens) and " ".join(q_tokens[-2:]) in combined_text)
        )
        if not relevant:
            return -1.0

        iw = int(width or 0)
        ih = int(height or 0)
        balanced_bonus = 1.2 if (iw <= 0 or ih <= 0 or 0.5 <= (iw / float(ih)) <= 2.05) else 0.0
        return title_hits * 3.0 + combined_hits * 1.5 + balanced_bonus - rank_idx * 0.12

    headers = {"User-Agent": "SundayCompanion/1.0 (https://github.com/sunday-local; desktop-reference)"}
    try:
        async with httpx.AsyncClient(timeout=4.5, headers=headers, follow_redirects=True) as client:
            slug = urllib.parse.quote(query.replace(" ", "_"), safe="")
            sum_resp = await client.get(f"https://en.wikipedia.org/api/rest_v1/page/summary/{slug}")
            sdata: Dict[str, Any] = sum_resp.json() if sum_resp.status_code == 200 else {}
            is_disambig = str(sdata.get("type") or "").lower() == "disambiguation"
            sum_title = str(sdata.get("title") or query)
            sum_extract = str(sdata.get("extract") or "")
            thumb_obj = sdata.get("thumbnail") or {}
            sw = int(thumb_obj.get("width") or 0)
            sh = int(thumb_obj.get("height") or 0)
            sum_score = _score_candidate(sum_title, extract=sum_extract, width=sw, height=sh) if sdata else -1.0
            sum_relevant = sum_score > 0.0
            raw_sum_thumb = str(thumb_obj.get("source") or "").strip() if sum_relevant else ""
            sum_balanced = not (sw > 0 and sh > 0 and (sw / sh > 2.05 or sh / sw > 2.2))
            thumb_url = "" if (is_disambig or not sum_relevant or not sum_balanced) else raw_sum_thumb
            title = sum_title

            def _is_balanced_dim(w_val: Any, h_val: Any) -> bool:
                iw = int(w_val or 0)
                ih = int(h_val or 0)
                if iw <= 0 or ih <= 0:
                    return True
                ratio = iw / float(ih)
                return 0.5 <= ratio <= 2.05

            # Step B: Wikipedia generator search + pageimages (score candidates universally by title, extract, aspect)
            async def _search_wiki(search_term: str, *, allow_disambig_fallback: bool = False) -> tuple[str, str]:
                if not search_term:
                    return "", title
                search_resp = await client.get(
                    "https://en.wikipedia.org/w/api.php",
                    params={
                        "action": "query",
                        "redirects": 1,
                        "generator": "search",
                        "gsrsearch": search_term,
                        "gsrlimit": 8,
                        "prop": "pageimages|extracts|pageprops",
                        "ppprop": "disambiguation",
                        "piprop": "thumbnail",
                        "pilicense": "any",
                        "pithumbsize": 600,
                        "exintro": 1,
                        "explaintext": 1,
                        "exchars": 300,
                        "format": "json",
                    },
                )
                if search_resp.status_code != 200:
                    return "", title
                pages_map = (search_resp.json().get("query") or {}).get("pages") or {}
                sorted_pages = sorted(pages_map.values(), key=lambda p: int(p.get("index", 999)))
                best_score = -1.0
                best_cand = ""
                best_title = title
                saw_disambig = allow_disambig_fallback
                disambig_fallback: tuple[str, str] = ("", title)
                for idx_pg, pg in enumerate(sorted_pages):
                    if "disambiguation" in (pg.get("pageprops") or {}):
                        saw_disambig = True
                        continue
                    pg_title = str(pg.get("title") or "")
                    pg_extract = str(pg.get("extract") or "")
                    th = pg.get("thumbnail") or {}
                    cand = str(th.get("source") or "").strip()
                    if not cand:
                        continue
                    ext_head = pg_extract[:180].lower()
                    is_bio_page = any(
                        m in ext_head
                        for m in ("fictional character", "superhero", "american actor", "born ")
                    )
                    if (
                        not disambig_fallback[0]
                        and not pg_title.lower().startswith("list of ")
                        and not is_bio_page
                        and _is_balanced_dim(th.get("width"), th.get("height"))
                    ):
                        disambig_fallback = (cand, pg_title or title)
                    sc = _score_candidate(
                        pg_title,
                        extract=pg_extract,
                        width=th.get("width"),
                        height=th.get("height"),
                        rank_idx=idx_pg,
                    )
                    if sc > best_score:
                        best_score = sc
                        best_cand = cand
                        best_title = pg_title or title
                if not best_cand and saw_disambig and disambig_fallback[0]:
                    return disambig_fallback
                return best_cand, best_title

            if not thumb_url:
                cand, cand_title = await _search_wiki(query, allow_disambig_fallback=is_disambig)
                if not cand:
                    core_tokens = [
                        tok
                        for tok in _re.findall(r"[a-z0-9]+", query.lower())
                        if len(tok) >= 3 and tok not in _STOPWORDS
                    ]
                    tried_terms = {query.lower()}
                    for candidate_q in (
                        " ".join(core_tokens[:2]) if len(core_tokens) >= 3 else "",
                        " ".join(core_tokens[:3]),
                        " ".join(core_tokens[-2:]) if len(core_tokens) >= 4 else "",
                    ):
                        if candidate_q and candidate_q not in tried_terms:
                            tried_terms.add(candidate_q)
                            cand, cand_title = await _search_wiki(candidate_q, allow_disambig_fallback=is_disambig)
                            if cand:
                                break
                if cand:
                    thumb_url = cand
                    title = cand_title

            # Step C: Wikimedia Commons File namespace fallback (prefer balanced aspect)
            if not thumb_url:
                commons_resp = await client.get(
                    "https://commons.wikimedia.org/w/api.php",
                    params={
                        "action": "query",
                        "generator": "search",
                        "gsrnamespace": 6,
                        "gsrsearch": query,
                        "gsrlimit": 6,
                        "prop": "imageinfo",
                        "iiprop": "url|mime|dimensions",
                        "iiurlwidth": 600,
                        "format": "json",
                    },
                )
                if commons_resp.status_code == 200:
                    pages_map = (commons_resp.json().get("query") or {}).get("pages") or {}
                    sorted_pages = sorted(pages_map.values(), key=lambda p: int(p.get("index", 999)))
                    fallback_cand = ""
                    for idx_c, pg in enumerate(sorted_pages):
                        pg_title = str(pg.get("title") or "")
                        if _score_candidate(pg_title, rank_idx=idx_c, min_commons=True) <= 0.0:
                            continue
                        infos = pg.get("imageinfo") or []
                        if not infos:
                            continue
                        info0 = infos[0]
                        mime = str(info0.get("mime") or "").lower()
                        if mime not in {"image/jpeg", "image/png", "image/webp"}:
                            continue
                        cand = str(info0.get("thumburl") or info0.get("url") or "").strip()
                        if cand:
                            if _is_balanced_dim(info0.get("thumbwidth") or info0.get("width"), info0.get("thumbheight") or info0.get("height")):
                                thumb_url = cand
                                break
                            if not fallback_cand:
                                fallback_cand = cand
                    if not thumb_url and fallback_cand:
                        thumb_url = fallback_cand
            if not thumb_url and not is_disambig and raw_sum_thumb:
                thumb_url = raw_sum_thumb

            if not thumb_url or not thumb_url.startswith(("https://", "http://")):
                return {"data_uri": None, "title": title, "source": "none"}

            upgraded_url = _re.sub(r"/\d+px-", "/600px-", thumb_url)
            img_resp = await client.get(upgraded_url)
            if (img_resp.status_code != 200 or len(img_resp.content) > 1_200_000) and upgraded_url != thumb_url:
                img_resp = await client.get(thumb_url)
            if img_resp.status_code != 200 or len(img_resp.content) > 1_200_000:
                return {"data_uri": None, "title": title, "source": "none"}
            ctype = str(img_resp.headers.get("content-type") or "image/jpeg").split(";")[0].strip()
            if not ctype.startswith("image/"):
                return {"data_uri": None, "title": title, "source": "none"}
            b64 = base64.b64encode(img_resp.content).decode("ascii")
            out = {"data_uri": f"data:{ctype};base64,{b64}", "title": title, "source": "wikipedia"}
            if len(_REF_IMAGE_CACHE) >= 32:
                _REF_IMAGE_CACHE.pop(next(iter(_REF_IMAGE_CACHE)))
            _REF_IMAGE_CACHE[key] = out
            try:
                import datetime as _dt
                import os as _os
                from pathlib import Path as _Path

                if _os.environ.get("SUNDAY_SAVE_DEBUG_RENDERS", "0").strip().lower() in {"1", "true", "yes", "on"}:
                    custom_dir = _os.environ.get("SUNDAY_DEBUG_RENDERS_DIR", "").strip()
                    debug_dir = _Path(custom_dir) if custom_dir else (_Path(__file__).resolve().parents[4] / "debug_renders")
                    debug_dir.mkdir(parents=True, exist_ok=True)
                    ts = _dt.datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:-3]
                    safe_q = _re.sub(r"[^a-zA-Z0-9_-]+", "_", query)[:40].strip("_") or "ref"
                    ext = "png" if "png" in ctype else "webp" if "webp" in ctype else "jpg"
                    (debug_dir / f"{ts}_ref_{safe_q}.{ext}").write_bytes(img_resp.content)
            except Exception as exc:
                logger.debug("Ignored error in get_companion_reference_image: %s", exc)
            return out
    except Exception:
        return {"data_uri": None, "title": query, "source": "none"}


class DebugRenderPayload(BaseModel):
    id: str = Field(..., min_length=1, max_length=120)
    title: str = ""
    kind: str = "figure3d"
    data_uri: str = ""
    code: Optional[str] = None
    node_count: int = 0
    error: Optional[str] = None
    warnings: List[str] = Field(default_factory=list)
    width: float = 0
    height: float = 0


@router.post("/companion/debug-render")
async def save_companion_debug_render(
    payload: DebugRenderPayload,
    request: Request,
    auth: Any = Depends(require_scope("desktop", "admin")),
) -> Dict[str, Any]:
    """Save 3D render PNG snapshots, JS code, and metadata into debug_renders/ during testing."""
    import base64
    import datetime as _dt
    import json as _json
    import os as _os
    import re as _re
    from pathlib import Path as _Path

    client_host = getattr(getattr(request, "client", None), "host", "") or ""
    allowed_hosts = {"127.0.0.1", "::1", "localhost"}
    if os.environ.get("PYTEST_CURRENT_TEST"):
        allowed_hosts.add("testclient")
    if client_host not in allowed_hosts:
        raise HTTPException(status_code=403, detail="loopback_only")

    if _os.environ.get("SUNDAY_SAVE_DEBUG_RENDERS", "0").strip().lower() not in {"1", "true", "yes", "on"}:
        return {"ok": True, "saved": False, "reason": "disabled"}

    custom_dir = _os.environ.get("SUNDAY_DEBUG_RENDERS_DIR", "").strip()
    debug_dir = _Path(custom_dir) if custom_dir else (_Path(__file__).resolve().parents[4] / "debug_renders")
    debug_dir.mkdir(parents=True, exist_ok=True)

    safe_id = _re.sub(r"[^a-zA-Z0-9_-]+", "_", payload.id)[:64].strip("_") or "fig"
    ts = _dt.datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:-3]
    stem = f"{ts}_{safe_id}"

    png_file: Optional[str] = None
    if payload.data_uri:
        m = _re.match(r"^data:image/(png|jpeg|webp);base64,([A-Za-z0-9+/=\s]+)$", payload.data_uri.strip())
        if not m:
            raise HTTPException(status_code=400, detail="invalid_data_uri")
        raw_bytes = base64.b64decode(m.group(2))
        if len(raw_bytes) > 8 * 1024 * 1024:
            raise HTTPException(status_code=413, detail="image_too_large")
        ext = "jpg" if m.group(1) == "jpeg" else m.group(1)
        png_file = f"{stem}.{ext}"
        (debug_dir / png_file).write_bytes(raw_bytes)

    js_file: Optional[str] = None
    if payload.code and payload.code.strip():
        js_file = f"{stem}.js"
        (debug_dir / js_file).write_text(payload.code, encoding="utf-8")

    meta_file = f"{stem}.json"
    meta = {
        "id": payload.id,
        "title": payload.title,
        "kind": payload.kind,
        "node_count": payload.node_count,
        "error": payload.error,
        "warnings": payload.warnings,
        "width": int(round(payload.width)),
        "height": int(round(payload.height)),
        "saved_at": _dt.datetime.now().isoformat(timespec="milliseconds"),
        "png_file": png_file,
        "js_file": js_file,
    }
    (debug_dir / meta_file).write_text(_json.dumps(meta, indent=2), encoding="utf-8")
    return {"ok": True, "saved": True, "png_file": png_file, "js_file": js_file, "meta_file": meta_file}


class RefineFigure3DPayload(BaseModel):
    id: str = Field(..., min_length=1, max_length=120)
    title: str = ""
    code: str = Field(..., min_length=10, max_length=30000)
    data_uri: str = ""
    node_count: int = 0


@router.post("/companion/refine-figure3d")
async def refine_companion_figure3d(
    payload: RefineFigure3DPayload,
    request: Request,
    auth: Any = Depends(require_scope("desktop", "admin")),
) -> Dict[str, Any]:
    """Universal Gemini Vision self-critique pass for live 3D figure() scripts."""
    import asyncio as _asyncio
    import base64
    import logging as _logging
    import os as _os
    import re as _re

    _log = _logging.getLogger("sunday.api")

    client_host = getattr(getattr(request, "client", None), "host", "") or ""
    allowed_hosts = {"127.0.0.1", "::1", "localhost"}
    if os.environ.get("PYTEST_CURRENT_TEST"):
        allowed_hosts.add("testclient")
    if client_host not in allowed_hosts:
        raise HTTPException(status_code=403, detail="loopback_only")

    if _os.environ.get("SUNDAY_3D_VISUAL_CRITIQUE", "1").strip().lower() in {"0", "false", "no", "off"}:
        _log.info("[refine_figure3d] id=%s model=%s refined=%s reason=%s", payload.id, None, False, "disabled")
        return {"ok": True, "refined": False, "reason": "disabled"}

    m = _re.match(r"^data:image/(png|jpeg|webp);base64,([A-Za-z0-9+/=\s]+)$", (payload.data_uri or "").strip())
    if not m:
        raise HTTPException(status_code=400, detail="invalid_data_uri")
    raw_bytes = base64.b64decode(m.group(2))
    if len(raw_bytes) > 4 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="image_too_large")

    if _os.environ.get("SUNDAY_PROFILE", "").strip().lower() == "local":
        _log.info("[refine_figure3d] id=%s model=%s refined=%s reason=%s", payload.id, None, False, "vision_unavailable")
        return {"ok": True, "refined": False, "reason": "vision_unavailable"}

    gateway = runtime.get_model_gateway()
    try:
        from sunday.intelligence.modes import OfflineLock, OperatingMode

        mode, lock = gateway._get_active_modes()
        if mode == OperatingMode.LOCAL or lock != OfflineLock.UNLOCKED:
            _log.info("[refine_figure3d] id=%s model=%s refined=%s reason=%s", payload.id, None, False, "vision_unavailable")
            return {"ok": True, "refined": False, "reason": "vision_unavailable"}
    except Exception as exc:
        logger.warning("Failed to verify active modes/offline lock in refine_companion_figure3d; failing closed: %s", exc)
        return {"ok": True, "refined": False, "reason": "mode_check_failed"}

    if not hasattr(gateway, "credential_resolver") or not gateway.credential_resolver.has_api_key("gemini"):
        _log.info("[refine_figure3d] id=%s model=%s refined=%s reason=%s", payload.id, None, False, "vision_unavailable")
        return {"ok": True, "refined": False, "reason": "vision_unavailable"}

    gem_model = conversation_intent._resolve_visual_gemini_model(gateway)
    if not gem_model:
        _log.info("[refine_figure3d] id=%s model=%s refined=%s reason=%s", payload.id, None, False, "vision_unavailable")
        return {"ok": True, "refined": False, "reason": "vision_unavailable"}

    critique_prompt = (
        f"You are reviewing a rendered 3D studio model for '{payload.title or payload.id}' generated by the JS script below.\n"
        "Inspect the attached rendered PNG carefully for visual & geometric defects:\n"
        "1. Misoriented axes (e.g., coils/brackets lying flat/sideways instead of wrapping around a ring with `around: { ..., align: 'tangent' }` or `align: 'radial'`).\n"
        "2. Floating disconnected rings or empty see-through holes that need a solid dark recessed backplate/housing cup (`gunmetal`/`charcoal`) and continuous radial bridges/struts.\n"
        "3. Under-detailing (fewer than 18 parts, skinny single-loop windings instead of `for`-loop multi-turn coils, missing stepped bezels, perimeter bolts, or hub details).\n"
        "4. Weak material contrast (flat monochrome grey instead of dark `gunmetal`/`charcoal` + brushed `titanium`/`steel` + `copper`/`brass` + vivid `glow:*` + crisp `glass`).\n"
        "5. Clipping, interpenetration, or flat dead-on view (ensure `f.view({ turn: 24, tilt: 16, zoom: 1.1 })` gives clear 3/4 depth).\n\n"
        "If the render ALREADY looks detailed, properly aligned, well-proportioned, and visually faithful, reply with ONLY the single word:\n"
        "LOOKS_GOOD\n\n"
        "Otherwise, reply with ONLY the complete improved raw JavaScript `f.*` program body (NO markdown fences, NO `<<<FIGURE3D>>>` tags, NO explanation prose). "
        "Keep valid `f.beat(...)`, `f.label(...)`, `f.view(...)`, and `f.tick(...)` calls.\n\n"
        f"Current JS ({payload.node_count} nodes):\n{payload.code.strip()}"
    )

    candidates = [gem_model] + [m for m in ("gemini-3.5-flash", "gemini-3.5-flash-lite") if m != gem_model]
    raw_out = ""
    used_model = gem_model
    last_exc: Optional[Exception] = None
    for cand_model in candidates:
        try:
            result = await _asyncio.wait_for(
                gateway.generate(
                    prompt=critique_prompt,
                    model=cand_model,
                    provider="gemini",
                    temperature=0.25,
                    max_tokens=3600,
                    images=[payload.data_uri],
                    hints={"category": "vision", "has_images": True},
                    think=False,
                ),
                timeout=18.0,
            )
            raw_out = (getattr(result, "text", None) or getattr(result, "content", None) or "").strip()
            used_model = cand_model
            last_exc = None
            break
        except Exception as exc:
            last_exc = exc
            continue
    if last_exc is not None:
        reason = f"error:{type(last_exc).__name__}"
        _log.info("[refine_figure3d] id=%s model=%s refined=%s reason=%s", payload.id, used_model, False, reason)
        return {"ok": True, "refined": False, "reason": reason}
    gem_model = used_model

    if not raw_out or raw_out.upper().startswith("LOOKS_GOOD"):
        _log.info("[refine_figure3d] id=%s model=%s refined=%s reason=%s", payload.id, gem_model, False, "looks_good")
        return {"ok": True, "refined": False, "reason": "looks_good"}

    cleaned = raw_out
    if cleaned.startswith("```"):
        cleaned = _re.sub(r"^```[a-zA-Z0-9_-]*\s*\r?\n?", "", cleaned)
        cleaned = _re.sub(r"\r?\n?```\s*$", "", cleaned).strip()
    fig_match = _re.search(r"<<<FIGURE3D\b[^\n]*\r?\n(.*?)>>>", cleaned, _re.DOTALL | _re.IGNORECASE)
    if fig_match:
        cleaned = fig_match.group(1).strip()

    if cleaned.upper().startswith("LOOKS_GOOD") or len(cleaned) < 80 or "f." not in cleaned:
        _log.info("[refine_figure3d] id=%s model=%s refined=%s reason=%s", payload.id, gem_model, False, "looks_good")
        return {"ok": True, "refined": False, "reason": "looks_good"}

    _log.info("[refine_figure3d] id=%s model=%s refined=%s reason=%s", payload.id, gem_model, True, "refined")
    return {"ok": True, "refined": True, "code": cleaned, "model": gem_model}


class ScrollWatchStartRequest(BaseModel):
    hwnd: int = 0
    window_rect: Optional[List[int]] = None
    auto_continue: bool = False
    settle_delay_s: float = 0.75
    section_threshold_px: int = 110


@router.post("/canvas/scroll-watch/start")
async def start_scroll_watch(
    payload: ScrollWatchStartRequest,
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    acc = runtime._account_id(auth)
    tracker = get_scroll_and_stale_tracker()
    return tracker.start_tracking(
        hwnd=payload.hwnd,
        window_rect=payload.window_rect,
        emit_callback=lambda ev, data: _emit_canvas_ws(acc, ev, data),
        auto_continue=payload.auto_continue,
        settle_delay_s=payload.settle_delay_s,
        section_threshold_px=payload.section_threshold_px,
    )


@router.post("/canvas/scroll-watch/stop")
async def stop_scroll_watch(auth: Any = Depends(require_auth)) -> Dict[str, Any]:
    return get_scroll_and_stale_tracker().stop_tracking()


@router.get("/canvas/scroll-watch/status")
async def get_scroll_watch_status(auth: Any = Depends(require_auth)) -> Dict[str, Any]:
    return get_scroll_and_stale_tracker().status()


class WalkthroughPromptScrollRequest(BaseModel):
    prompt: str = "Scroll down and keep explaining the rest of the page?"
    activate_mic: bool = False
    listen_seconds: float = 25.0


class WalkthroughPermissionRequest(BaseModel):
    granted: bool
    auto_scroll: bool = True
    source: str = "notch"


class WalkthroughScrollNextRequest(BaseModel):
    wheel_steps: int = 10
    delta_per_step: int = -120
    settle_s: float = 0.18


@router.post("/canvas/walkthrough/prompt-scroll")
async def prompt_walkthrough_scroll_permission(
    payload: WalkthroughPromptScrollRequest,
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    acc = runtime._account_id(auth)
    tracker = get_scroll_and_stale_tracker()
    state = tracker.prompt_scroll_permission(
        payload.prompt,
        emit_callback=lambda ev, data: _emit_canvas_ws(acc, ev, data),
    )
    if payload.activate_mic:
        try:
            from sunday.desktop.fast_actor import get_host_wake_monitor

            get_host_wake_monitor().activate_listening(
                float(payload.listen_seconds),
                conversation_active=True,
            )
        except Exception as exc:
            logger.debug("Ignored error in prompt_walkthrough_scroll_permission: %s", exc)
    return {"ok": True, **state}


@router.post("/canvas/walkthrough/permission")
async def resolve_walkthrough_scroll_permission(
    payload: WalkthroughPermissionRequest,
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    acc = runtime._account_id(auth)
    tracker = get_scroll_and_stale_tracker()
    state = tracker.resolve_scroll_permission(
        granted=payload.granted,
        auto_scroll=payload.auto_scroll,
        source=payload.source,
        emit_callback=lambda ev, data: _emit_canvas_ws(acc, ev, data),
    )
    if payload.source == "notch":
        try:
            from sunday.desktop.fast_actor import get_host_wake_monitor

            get_host_wake_monitor().deactivate_listening()
        except Exception as exc:
            logger.debug("Ignored error in resolve_walkthrough_scroll_permission: %s", exc)
    return {"ok": True, **state}


@router.post("/canvas/walkthrough/scroll-next")
async def scroll_next_walkthrough_section(
    payload: WalkthroughScrollNextRequest,
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    import asyncio

    tracker = get_scroll_and_stale_tracker()
    return await asyncio.to_thread(
        tracker.perform_programmatic_scroll_down,
        wheel_steps=payload.wheel_steps,
        delta_per_step=payload.delta_per_step,
        settle_s=payload.settle_s,
    )


@router.get("/canvas/walkthrough/can-scroll")
async def can_scroll_walkthrough_target(auth: Any = Depends(require_auth)) -> Dict[str, Any]:
    import asyncio

    return await asyncio.to_thread(get_scroll_and_stale_tracker().can_scroll_down)


class GuidedStartRequest(BaseModel):
    session_id: str = "default"
    steps: List[Dict[str, Any]] = Field(default_factory=list)


class GuidedAdvanceRequest(BaseModel):
    session_id: str = "default"
    click_x: Optional[int] = None
    click_y: Optional[int] = None
    dhash_delta: int = 0


@router.post("/canvas/guided/start")
async def start_guided_walkthrough(
    payload: GuidedStartRequest,
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    acc = runtime._account_id(auth)
    ctrl = get_guided_walkthrough_controller()
    return ctrl.start_session(
        payload.session_id,
        payload.steps,
        emit_callback=lambda ev, data: _emit_canvas_ws(acc, ev, data),
    )


@router.post("/canvas/guided/advance")
async def advance_guided_walkthrough(
    payload: GuidedAdvanceRequest,
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    ctrl = get_guided_walkthrough_controller()
    if payload.click_x is not None and payload.click_y is not None:
        return ctrl.check_step_completed(
            payload.session_id,
            click_point=(payload.click_x, payload.click_y),
            dhash_delta=payload.dhash_delta,
        )
    return ctrl.advance(payload.session_id)


@router.post("/canvas/guided/cancel")
async def cancel_guided_walkthrough(
    session_id: str = "default",
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    return get_guided_walkthrough_controller().cancel(session_id)


@router.get("/canvas/guided/status")
async def get_guided_walkthrough_status(
    session_id: str = "default",
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    return get_guided_walkthrough_controller().status(session_id)


def _foreground_brief_context() -> tuple[str, str]:
    try:
        ctx = capture_fast_screen_context(include_screenshot_b64=False, include_controls=False)
        return str(ctx.get("app_name") or ""), str(ctx.get("window_title") or "")
    except Exception:
        return "", ""


@router.get("/proactive/deck")
async def get_proactive_deck(auth: Any = Depends(require_auth)) -> Dict[str, Any]:
    acc = str(runtime._account_id(auth))
    coord = get_proactive_coordinator()
    deck = coord.get_deck(acc)
    if not deck["cards"]:
        profile = get_dialectic_user_model().get_profile(acc)
        recent = get_companion_context_bridge().get_recent_turns(acc)
        fg_app, fg_title = _foreground_brief_context()
        coord.generate_morning_brief(
            acc,
            user_profile=profile,
            recent_turns=recent,
            foreground_app=fg_app,
            foreground_title=fg_title,
        )
        deck = coord.get_deck(acc)
    return deck


@router.post("/proactive/brief")
async def refresh_proactive_brief(auth: Any = Depends(require_auth)) -> Dict[str, Any]:
    acc = str(runtime._account_id(auth))
    profile = get_dialectic_user_model().get_profile(acc)
    recent = get_companion_context_bridge().get_recent_turns(acc)
    fg_app, fg_title = _foreground_brief_context()
    card = get_proactive_coordinator().generate_morning_brief(
        acc,
        user_profile=profile,
        recent_turns=recent,
        foreground_app=fg_app,
        foreground_title=fg_title,
    )
    return card.to_dict()


@router.post("/proactive/cards/{card_id}/accept")
async def accept_proactive_card(card_id: str, auth: Any = Depends(require_auth)) -> Dict[str, Any]:
    acc = str(runtime._account_id(auth))
    card = get_proactive_coordinator().accept_card(acc, card_id)
    if not card:
        raise HTTPException(status_code=404, detail="proactive_card_not_found")
    return card


@router.post("/proactive/cards/{card_id}/dismiss")
async def dismiss_proactive_card(card_id: str, auth: Any = Depends(require_auth)) -> Dict[str, Any]:
    acc = str(runtime._account_id(auth))
    ok = get_proactive_coordinator().dismiss_card(acc, card_id)
    if not ok:
        raise HTTPException(status_code=404, detail="proactive_card_not_found")
    return {"dismissed": True, "card_id": card_id}


class HowToCreateRequest(BaseModel):
    topic: str = Field(..., min_length=1, max_length=200)
    instructions: str = Field(..., min_length=1, max_length=2000)
    tags: List[str] = Field(default_factory=list)


@router.get("/memory/how-tos")
async def list_learned_howtos(auth: Any = Depends(require_auth)) -> Dict[str, Any]:
    return {"how_tos": get_learned_howtos().list_all()}


@router.post("/memory/how-tos")
async def save_learned_howto(
    payload: HowToCreateRequest,
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    return get_learned_howtos().record(payload.topic, payload.instructions, tags=payload.tags)


class ChromeCdpActionRequest(BaseModel):
    action: str = Field(..., min_length=1)  # open | snapshot | batch | close
    url: Optional[str] = None
    tab_id: Optional[str] = None
    task_id: str = "default"
    query: Optional[str] = None
    steps: List[Dict[str, Any]] = Field(default_factory=list)


@router.post("/chrome/cdp/action")
async def run_chrome_cdp_action(
    payload: ChromeCdpActionRequest,
    auth: Any = Depends(require_scope("desktop", "admin")),
) -> Dict[str, Any]:
    from sunday.browser.chrome_cdp_driver import ChromeCdpError, get_chrome_cdp_driver

    cfg = getattr(runtime, "settings", None)
    op_mode = str(getattr(cfg, "operating_mode", "local") or "local").lower()
    off_lock = system_modes._get_effective_offline_lock() if hasattr(system_modes, "_get_effective_offline_lock") else "unlocked"
    driver = get_chrome_cdp_driver()

    try:
        if payload.action == "open":
            return driver.open_task_tab(
                payload.url or "",
                task_id=payload.task_id,
                operating_mode=op_mode,
                offline_lock=off_lock,
            )
        if payload.action == "snapshot":
            return await driver.snapshot_dom_refs(
                payload.tab_id or "",
                query=payload.query,
                operating_mode=op_mode,
                offline_lock=off_lock,
            )
        if payload.action == "batch":
            return await driver.execute_batch(
                payload.tab_id or "",
                payload.steps,
                operating_mode=op_mode,
                offline_lock=off_lock,
            )
        if payload.action == "close":
            return {"closed": driver.close_task_tabs(payload.task_id)}
        raise HTTPException(status_code=400, detail=f"unsupported_cdp_action:{payload.action}")
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except (ValueError, ChromeCdpError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


class LiveSessionStartRequest(BaseModel):
    instruction: str = Field(..., min_length=1, max_length=2000)
    dry_run: bool = False
    allow_vlm: bool = False
    max_steps: int = Field(default=20, ge=1, le=100)
    frame_interval_ms: int = Field(default=60, ge=10, le=1000)


class LiveSessionSteerRequest(BaseModel):
    session_id: Optional[str] = None
    instruction: str = Field(..., min_length=1, max_length=2000)
    interrupt: bool = True


class LiveSessionStopRequest(BaseModel):
    session_id: Optional[str] = None


def _auth_account_id(auth: Any) -> str:
    if hasattr(runtime, "_account_id"):
        try:
            return str(runtime._account_id(auth))
        except Exception as exc:
            logger.debug("Ignored error in _auth_account_id: %s", exc)
    if isinstance(auth, dict):
        return str(auth.get("account_id") or auth.get("sub") or "default")
    return str(getattr(auth, "account_id", None) or getattr(auth, "sub", None) or "default")


@router.post("/companion/live/start")
async def start_companion_live_session(
    payload: LiveSessionStartRequest,
    auth: Any = Depends(require_scope("desktop", "admin")),
) -> Dict[str, Any]:
    """Start a continuous interruptible Skydive-style computer-use session."""
    from sunday.desktop.live_session import get_live_session_manager

    acc_id = _auth_account_id(auth)
    mgr = get_live_session_manager()
    sess = await mgr.start_session(
        payload.instruction,
        account_id=acc_id,
        dry_run=payload.dry_run,
        allow_vlm=payload.allow_vlm,
        max_steps=payload.max_steps,
        frame_interval_ms=payload.frame_interval_ms,
        emit_callback=lambda ev, data: _emit_canvas_ws(acc_id, ev, data),
    )
    return {"ok": True, **sess.status_dict()}


@router.post("/companion/live/steer")
async def steer_companion_live_session(
    payload: LiveSessionSteerRequest,
    auth: Any = Depends(require_scope("desktop", "admin")),
) -> Dict[str, Any]:
    """Steer or cancel the active live computer-use session mid-flight."""
    from sunday.desktop.live_session import get_live_session_manager

    acc_id = _auth_account_id(auth)
    mgr = get_live_session_manager()
    if payload.session_id:
        res = mgr.steer_session(payload.session_id, payload.instruction, interrupt=payload.interrupt)
    else:
        res = mgr.steer_active_for_account(acc_id, payload.instruction, interrupt=payload.interrupt)
        if res is None:
            raise HTTPException(status_code=404, detail="live_session_not_found")
    if not res.get("ok"):
        raise HTTPException(status_code=404 if res.get("error") == "session_not_found" else 400, detail=res.get("error"))
    return res


@router.post("/companion/live/stop")
async def stop_companion_live_session(
    payload: Optional[LiveSessionStopRequest] = None,
    auth: Any = Depends(require_scope("desktop", "admin")),
) -> Dict[str, Any]:
    """Stop the active live computer-use session immediately."""
    from sunday.desktop.live_session import get_live_session_manager

    acc_id = _auth_account_id(auth)
    mgr = get_live_session_manager()
    sid = payload.session_id if payload else None
    res = mgr.stop_session(sid, account_id=acc_id)
    if not res.get("ok"):
        raise HTTPException(status_code=404, detail=res.get("error") or "live_session_not_found")
    return res


@router.get("/companion/live/status")
async def get_companion_live_status(
    session_id: Optional[str] = None,
    auth: Any = Depends(require_auth),
) -> Dict[str, Any]:
    """Return status, recent steps, and latency/skip metrics for the live session."""
    from sunday.desktop.live_session import get_live_session_manager

    acc_id = _auth_account_id(auth)
    res = get_live_session_manager().get_status(session_id, account_id=acc_id)
    if not res.get("ok"):
        raise HTTPException(status_code=404, detail=res.get("error") or "live_session_not_found")
    return res
