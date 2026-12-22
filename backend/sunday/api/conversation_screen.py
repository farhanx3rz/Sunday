"""Companion screen, highlight, and active-page context harvesting for Sunday Chat."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
import importlib
import logging
import re
import time
from typing import Any, Dict, List, Optional

from sunday.api.conversation_intent import _message_needs_screen_context
from sunday.api.conversation_prompt import ConversationRequest

logger = logging.getLogger("sunday.api.conversation_screen")


def _app_mod():
    return importlib.import_module("sunday.api.app")


@dataclass
class CompanionScreenContext:
    screen_map: Optional[str] = None
    highlighted_text: Optional[str] = None
    window_title: str = ""
    screenshot_b64: Optional[str] = None
    active_screen_ctx: Optional[Dict[str, Any]] = None
    harvest_ms: float = 0.0


async def _harvest_companion_screen_context(
    payload: ConversationRequest,
    *,
    is_loopback_client: bool,
) -> CompanionScreenContext:
    """Harvest active screen map, OCR items, calm rect, and highlighted selection when requested on loopback."""
    result = CompanionScreenContext()
    if not (is_loopback_client and (payload.include_highlight or payload.include_screen_context)):
        return result

    is_scroll_cont = bool(payload.scroll_continuation)
    t_harvest_start = time.perf_counter()
    try:
        from sunday.desktop.context_harvester import (
            get_recent_cached_highlight,
            harvest_highlighted_text,
        )
        from sunday.desktop.fast_actor import (
            _foreground_window_meta,
            capture_fast_screen_context,
            get_prewarmed_screen_context,
        )

        recent_hl = get_recent_cached_highlight(max_age_s=30.0)
        needs_screen_ctx = (
            bool(payload.scroll_continuation or payload.force_fresh_screen)
            or _message_needs_screen_context(
                payload.message,
                has_cached_highlight=bool(recent_hl),
            )
        )
        if payload.include_screen_context and needs_screen_ctx:
            from sunday.desktop.context_harvester import (
                build_structured_screen_map,
                compute_calm_rect_from_b64,
                detect_visual_highlights_and_zones,
                extract_positioned_ocr_screen_items,
                harvest_active_page_context,
            )

            force_fresh = bool(payload.force_fresh_screen or payload.scroll_continuation)
            prewarmed = (
                None
                if force_fresh
                else await asyncio.to_thread(
                    get_prewarmed_screen_context,
                    max_age_s=12.0,
                    wait_s=0.25,
                )
            )
            live_meta = (
                await asyncio.to_thread(_foreground_window_meta, include_windows=False)
                if (prewarmed and prewarmed.get("screenshot_b64"))
                else None
            )
            live_hwnd = int((live_meta or {}).get("hwnd") or 0)
            if (
                prewarmed
                and prewarmed.get("screenshot_b64")
                and (not live_hwnd or not prewarmed.get("hwnd") or int(prewarmed.get("hwnd") or 0) == live_hwnd)
            ):
                s_ctx = dict(prewarmed)
            else:
                s_ctx = await asyncio.to_thread(
                    capture_fast_screen_context,
                    include_screenshot_b64=True,
                    include_controls=not is_scroll_cont,
                )
            result.active_screen_ctx = s_ctx
            if s_ctx.get("screenshot_b64"):
                need_ocr = not s_ctx.get("ocr_items")
                need_calm = not s_ctx.get("calm_rect")
                if need_ocr and need_calm:
                    sw = int(s_ctx.get("screen_width") or 1920)
                    sh = int(s_ctx.get("screen_height") or 1080)
                    ocr_res, calm_res = await asyncio.gather(
                        asyncio.to_thread(extract_positioned_ocr_screen_items, s_ctx),
                        asyncio.to_thread(
                            compute_calm_rect_from_b64,
                            s_ctx["screenshot_b64"],
                            crop_origin=s_ctx.get("crop_origin") or (0, 0),
                            window_rect=s_ctx.get("window_rect"),
                            screen_size=(sw, sh),
                        ),
                        return_exceptions=True,
                    )
                    if not isinstance(ocr_res, Exception) and ocr_res:
                        s_ctx["ocr_items"] = ocr_res
                    if not isinstance(calm_res, Exception) and calm_res:
                        s_ctx["calm_rect"] = calm_res
                elif need_ocr:
                    try:
                        pos_ocr = await asyncio.to_thread(extract_positioned_ocr_screen_items, s_ctx)
                        if pos_ocr:
                            s_ctx["ocr_items"] = pos_ocr
                    except Exception as exc:
                        logger.debug("Positioned OCR extraction skipped: %s", exc)
                elif need_calm:
                    try:
                        sw = int(s_ctx.get("screen_width") or 1920)
                        sh = int(s_ctx.get("screen_height") or 1080)
                        calm = await asyncio.to_thread(
                            compute_calm_rect_from_b64,
                            s_ctx["screenshot_b64"],
                            crop_origin=s_ctx.get("crop_origin") or (0, 0),
                            window_rect=s_ctx.get("window_rect"),
                            screen_size=(sw, sh),
                        )
                        if calm:
                            s_ctx["calm_rect"] = calm
                    except Exception as exc:
                        logger.debug("Calm rect computation skipped: %s", exc)

            if (
                prewarmed
                and prewarmed.get("screenshot_b64")
                and (not s_ctx.get("hwnd") or prewarmed.get("hwnd") == s_ctx.get("hwnd"))
            ):
                try:
                    pre_ocr = prewarmed.get("ocr_items") or await asyncio.to_thread(
                        extract_positioned_ocr_screen_items, prewarmed
                    )
                    sw_px = int(s_ctx.get("screen_width") or 1920)
                    cur_items = list(s_ctx.get("ocr_items") or [])
                    seen_txt = {str(it.get("text") or "").strip().lower() for it in cur_items}
                    merged_top: List[Dict[str, Any]] = []
                    for p_it in pre_ocr or []:
                        ctr = p_it.get("center") or [0, 0]
                        txt_k = str(p_it.get("text") or "").strip().lower()
                        if (
                            txt_k
                            and txt_k not in seen_txt
                            and abs(int(ctr[0]) - sw_px // 2) <= 250
                            and int(ctr[1]) <= 520
                        ):
                            merged_top.append(p_it)
                            seen_txt.add(txt_k)
                    if merged_top:
                        all_items = merged_top + cur_items
                        all_items.sort(
                            key=lambda it: (
                                int((it.get("rect") or [0, 0, 0, 0])[1]) // 18,
                                int((it.get("rect") or [0, 0, 0, 0])[0]),
                            )
                        )
                        s_ctx["ocr_items"] = all_items[:65]
                except Exception as exc:
                    logger.debug("Prewarmed top-center OCR merge skipped: %s", exc)

            try:
                await asyncio.to_thread(detect_visual_highlights_and_zones, s_ctx, s_ctx.get("ocr_items") or [])
            except Exception as exc:
                logger.debug("Visual highlight detection skipped: %s", exc)

            if (
                not s_ctx.get("highlighted_text")
                and prewarmed
                and prewarmed.get("screenshot_b64")
                and (not s_ctx.get("hwnd") or prewarmed.get("hwnd") == s_ctx.get("hwnd"))
            ):
                try:
                    pre_ctx = dict(prewarmed)
                    if not pre_ctx.get("ocr_items"):
                        pre_ctx["ocr_items"] = await asyncio.to_thread(extract_positioned_ocr_screen_items, pre_ctx)
                    await asyncio.to_thread(detect_visual_highlights_and_zones, pre_ctx, pre_ctx.get("ocr_items") or [])
                    if pre_ctx.get("highlighted_text"):
                        s_ctx["highlighted_text"] = pre_ctx["highlighted_text"]
                        s_ctx["highlight_source"] = pre_ctx.get("highlight_source") or "visual_selection"
                        if pre_ctx.get("highlighted_items") and not s_ctx.get("highlighted_items"):
                            s_ctx["highlighted_items"] = pre_ctx["highlighted_items"]
                            s_ctx["highlighted_rects"] = pre_ctx.get("highlighted_rects") or []
                except Exception as exc:
                    logger.debug("Prewarmed highlight fallback skipped: %s", exc)

            result.screenshot_b64 = (
                s_ctx.get("screenshot_b64")
                or (None if force_fresh else (prewarmed or {}).get("screenshot_b64"))
            )
            if not is_scroll_cont:
                page_ctx = await asyncio.to_thread(
                    harvest_active_page_context,
                    int(s_ctx.get("hwnd") or 0),
                    window_meta=s_ctx,
                )
                if page_ctx.get("url") and not s_ctx.get("url"):
                    s_ctx["url"] = page_ctx["url"]

            ocr_snippet = " ".join(
                str(it.get("text") or "").strip() for it in (s_ctx.get("ocr_items") or []) if it.get("text")
            ).strip()[:4500]
            app_mod = _app_mod()
            if not ocr_snippet and s_ctx.get("screenshot_b64") and hasattr(app_mod, "_extract_text_from_images_ocr"):
                try:
                    raw_ocr = await app_mod._extract_text_from_images_ocr([s_ctx["screenshot_b64"]])
                    ocr_snippet = " ".join((raw_ocr or "").split())[:4500]
                except Exception as exc:
                    logger.debug("Image OCR snippet fallback skipped: %s", exc)
                    ocr_snippet = ""
            if ocr_snippet and not s_ctx.get("ocr_text"):
                s_ctx["ocr_text"] = ocr_snippet

            has_real_screen = bool(
                s_ctx.get("screenshot_b64")
                or s_ctx.get("ocr_items")
                or s_ctx.get("ocr_text")
                or s_ctx.get("highlighted_text")
                or int(s_ctx.get("hwnd") or 0) != 0
            )
            if has_real_screen:
                result.screen_map = (
                    build_structured_screen_map(s_ctx)
                    if (s_ctx.get("ocr_items") or s_ctx.get("ocr_text") or s_ctx.get("calm_rect") or not s_ctx.get("screen_map"))
                    else s_ctx.get("screen_map")
                )
            elif re.search(
                r"\b(?:my\s+screen|on\s+screen|this\s+screen|explain\s+this)\b",
                payload.message or "",
                re.IGNORECASE,
            ):
                result.screen_map = (
                    "[ACTIVE SCREEN MAP]\n"
                    "screen_capture_unavailable: No active desktop window could be captured right now. "
                    "Ask the user to click the window they want explained rather than guessing or inventing unrelated topics."
                )
            else:
                result.screen_map = None
            result.highlighted_text = s_ctx.get("highlighted_text") or ""
            if payload.include_highlight and not is_scroll_cont and not result.highlighted_text:
                hl = await asyncio.to_thread(harvest_highlighted_text, allow_clipboard_fallback=False)
                result.highlighted_text = hl.get("text") or get_recent_cached_highlight()
            result.window_title = str(s_ctx.get("window_title") or "")
        elif payload.include_highlight and needs_screen_ctx and not is_scroll_cont:
            hl = await asyncio.to_thread(harvest_highlighted_text, allow_clipboard_fallback=False)
            result.highlighted_text = hl.get("text") or recent_hl
    except Exception as ctx_exc:
        logger.debug("Companion screen/highlight harvest skipped: %s", ctx_exc)
    result.harvest_ms = round((time.perf_counter() - t_harvest_start) * 1000.0, 1)
    return result
