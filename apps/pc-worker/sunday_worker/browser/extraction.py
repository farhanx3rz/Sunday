"""Page summary, local screenshot capture, and provenance-preserving structured extraction."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
from pathlib import Path
from typing import Any, Dict, List
from uuid import uuid4

from PIL import Image

from sunday.browser.contracts import BrowserLocator
from sunday.browser.site_adapters import detect_auth_or_challenge_gate
from sunday.tools.contracts import ToolError

from .actions import resolve_playwright_locator
from .dom import format_compact_elements, inspect_dom_snapshot, scan_untrusted_web_text
from .sessions import BrowserSessionManager

_EXTRACT_STRUCTURED_SNIPPET = """
(args) => {
  const rawMode = (args && args.mode) || 'all';
  const maxItems = (args && args.maxItems) || 100;
  const fieldSelectors = (args && args.fieldSelectors) || {};
  const mode = (rawMode === 'fields' && Object.keys(fieldSelectors).length === 0) ? 'all' : rawMode;

  const tables = [];
  if (mode === 'all' || mode === 'tables') {
    document.querySelectorAll('table').forEach((tbl) => {
      if (tables.length >= 20) return;
      const rows = [];
      tbl.querySelectorAll('tr').forEach((tr) => {
        if (rows.length >= maxItems) return;
        const cells = [];
        tr.querySelectorAll('th, td').forEach((c) => {
          cells.push((c.innerText || '').trim().slice(0, 500));
        });
        if (cells.length > 0) rows.push(cells);
      });
      if (rows.length > 0) tables.push(rows);
    });
  }

  const links = [];
  if (mode === 'all' || mode === 'links') {
    document.querySelectorAll('a[href]').forEach((a) => {
      if (links.length >= maxItems) return;
      const st = window.getComputedStyle(a);
      if (st && (st.display === 'none' || st.visibility === 'hidden')) return;
      const rawInner = (a.innerText || a.getAttribute('aria-label') || '').trim();
      const titleAttr = (a.getAttribute('title') || '').trim();
      const linkText = (titleAttr.length > rawInner.length ? titleAttr : rawInner);
      links.push({
        text: linkText.slice(0, 200),
        href: a.href || a.getAttribute('href') || ''
      });
    });
  }

  const items = [];
  if (mode === 'all' || mode === 'fields') {
    const ratingWords = { one: 1, two: 2, three: 3, four: 4, five: 5 };
    const cardSelectors = 'article, .product_pod, [class*="product-card"], [data-testid*="card"], ol.row > li';
    const seenCardKeys = new Set();
    document.querySelectorAll(cardSelectors).forEach((card) => {
      if (items.length >= maxItems) return;
      if (card.querySelector('article, .product_pod, [class*="product-card"], [data-testid*="card"]')) return;
      const st = window.getComputedStyle(card);
      if (st && (st.display === 'none' || st.visibility === 'hidden')) return;
      const a = card.querySelector('a[title], h1 a, h2 a, h3 a, h4 a, a[href]');
      const h = card.querySelector('h1, h2, h3, h4');
      const title = ((a && (a.getAttribute('title') || a.innerText)) || (h && h.innerText) || '').trim().slice(0, 200);
      const url = a ? (a.href || a.getAttribute('href') || '') : '';
      const priceEl = card.querySelector('[class*="price"]');
      let price = priceEl ? (priceEl.innerText || '').trim() : '';
      const cardText = (card.innerText || '').trim();
      if (!price) {
        const pm = cardText.match(/[£$€₹]\\s?\\d[\\d,]*(?:\\.\\d{1,2})?/);
        if (pm) price = pm[0];
      }
      let rating = '';
      const rateEl = card.querySelector('[class*="star-rating"], [class*="rating"], [aria-label*="star" i], [data-rating]');
      if (rateEl) {
        const cls = (rateEl.className || '').toString().toLowerCase();
        for (const [w, num] of Object.entries(ratingWords)) {
          if (new RegExp('\\\\b' + w + '\\\\b').test(cls)) {
            rating = num + '/5 (' + w.charAt(0).toUpperCase() + w.slice(1) + ')';
            break;
          }
        }
        if (!rating) {
          rating = (rateEl.getAttribute('data-rating') || rateEl.getAttribute('aria-label') || rateEl.innerText || '').trim().slice(0, 60);
        }
      }
      if (title || price || url) {
        const cardKey = title + '||' + price + '||' + url;
        if (seenCardKeys.has(cardKey)) return;
        seenCardKeys.add(cardKey);
        items.push({
          title: title,
          price: price.slice(0, 40),
          rating: rating,
          url: url,
          text: cardText.replace(/\\s+/g, ' ').slice(0, 200)
        });
      }
    });
  }

  let pagination = null;
  const pagerCur = document.querySelector('.pager .current, [class*="pagination"] .active, [aria-current="page"]');
  const nextA = document.querySelector('a[rel="next"], li.next a, .pager .next a, a[aria-label*="next" i]');
  const curTxt = pagerCur ? (pagerCur.innerText || '').trim() : '';
  const pm = curTxt.match(/page\\s+(\\d+)\\s+of\\s+(\\d+)/i);
  if (pagerCur || nextA) {
    pagination = {
      current_page: pm ? parseInt(pm[1], 10) : null,
      total_pages: pm ? parseInt(pm[2], 10) : null,
      next_url: nextA ? (nextA.href || nextA.getAttribute('href') || '') : '',
      text: curTxt.slice(0, 100)
    };
  }

  const headings = [];
  if (mode === 'all' || mode === 'headings') {
    document.querySelectorAll('h1, h2, h3, h4').forEach((h) => {
      if (headings.length >= maxItems) return;
      const st = window.getComputedStyle(h);
      if (st && (st.display === 'none' || st.visibility === 'hidden')) return;
      const txt = (h.innerText || '').trim();
      if (txt) headings.push({ level: h.tagName.toLowerCase(), text: txt.slice(0, 300) });
    });
  }

  const fields = {};
  if (mode === 'all' || mode === 'fields') {
    for (const [key, sel] of Object.entries(fieldSelectors)) {
      try {
        const el = document.querySelector(sel);
        if (el) {
          const itype = (el.getAttribute('type') || '').toLowerCase();
          fields[key] = itype === 'password' ? '***' : (el.innerText || el.value || '').trim().slice(0, 1000);
        }
      } catch (e) {}
    }
  }

  return {
    source_url: window.location.href || 'about:blank',
    tables: tables,
    links: links,
    headings: headings,
    fields: fields,
    items: items,
    pagination: pagination
  };
}
"""


def get_page_summary(sessions: BrowserSessionManager, args: Dict[str, Any]) -> Dict[str, Any]:
    session = sessions.get_session(str(args.get("session_id") or "default"))
    tab_id, page = sessions.resolve_tab(session, args.get("tab_id"))
    max_els = int(args.get("max_elements") or 80)
    state, visible_text, headings, elements, hidden_warnings = inspect_dom_snapshot(
        page,
        session_id=session.session_id,
        tab_id=tab_id,
        max_text_chars=int(args.get("max_text_chars") or 8000),
        max_elements=max_els,
    )
    session.last_states[tab_id] = state
    handoff = detect_auth_or_challenge_gate(str(state.url or ""), str(state.title or ""), str(visible_text or ""))
    return {
        "state": state.model_dump(mode="json"),
        "visible_text": visible_text,
        "headings": headings,
        "interactive_elements": [e.model_dump(mode="json") for e in elements],
        "compact_elements": format_compact_elements(elements, max_items=max_els),
        "hidden_injection_warnings": hidden_warnings,
        "handoff": handoff,
        "trust_level": "untrusted_web_content",
        "is_authority": False,
    }


def _prune_oldest_pngs(shots_dir: Path, *, max_files: int = 64) -> None:
    pngs = sorted(shots_dir.glob("*.png"), key=lambda p: p.stat().st_mtime, reverse=True)
    for stale in pngs[max_files:]:
        stale.unlink(missing_ok=True)


def capture_screenshot(sessions: BrowserSessionManager, args: Dict[str, Any], *, staging_dir: Path) -> Dict[str, Any]:
    session = sessions.get_session(str(args.get("session_id") or "default"))
    tab_id, page = sessions.resolve_tab(session, args.get("tab_id"))

    shots_dir = staging_dir / "browser_screenshots"
    shots_dir.mkdir(parents=True, exist_ok=True)
    shot_id = f"bshot_{uuid4().hex[:12]}"
    out_path = shots_dir / f"{shot_id}.png"

    if args.get("locator"):
        loc_model = BrowserLocator.model_validate(args["locator"])
        pw_loc, _ = resolve_playwright_locator(page, loc_model)
        if pw_loc is None:
            raise ToolError("validation_error", "Screenshot locator cannot use raw coordinates")
        pw_loc.screenshot(path=str(out_path))
    else:
        page.screenshot(path=str(out_path), full_page=bool(args.get("full_page", False)))

    _prune_oldest_pngs(shots_dir, max_files=64)

    img_bytes = out_path.read_bytes()
    sha256 = hashlib.sha256(img_bytes).hexdigest()
    with Image.open(out_path) as im:
        width, height = im.size
    dpr = float(page.evaluate("() => window.devicePixelRatio || 1.0") or 1.0)

    state, _vis, _hd, _els, _warn = inspect_dom_snapshot(page, session_id=session.session_id, tab_id=tab_id)
    session.last_states[tab_id] = state
    return {
        "screenshot_id": shot_id,
        "local_path": str(out_path.resolve()),
        "width": int(width),
        "height": int(height),
        "device_pixel_ratio": dpr,
        "image_sha256": sha256,
        "captured_at": datetime.now(timezone.utc).isoformat(),
        "state": state.model_dump(mode="json"),
    }


def extract_structured_data(sessions: BrowserSessionManager, args: Dict[str, Any]) -> Dict[str, Any]:
    from urllib.parse import urlparse

    session = sessions.get_session(str(args.get("session_id") or "default"))
    tab_id, page = sessions.resolve_tab(session, args.get("tab_id"))
    max_pages = max(1, min(int(args.get("max_pages") or 1), 60))
    raw_max_items = args.get("max_items")
    max_items = int(raw_max_items) if raw_max_items is not None else (2000 if max_pages > 1 else 100)
    if max_pages > 1 and max_items < 1000:
        max_items = 2000
    mode = str(args.get("mode") or "all")
    field_selectors = dict(args.get("field_selectors") or {})

    raw = page.evaluate(
        _EXTRACT_STRUCTURED_SNIPPET,
        {
            "mode": mode,
            "maxItems": max_items,
            "fieldSelectors": field_selectors,
        },
    )
    all_tables = list(raw.get("tables") or [])
    all_links = list(raw.get("links") or [])
    all_headings = list(raw.get("headings") or [])
    all_fields = dict(raw.get("fields") or {})
    all_items = list(raw.get("items") or [])
    first_source_url = str(raw.get("source_url") or page.url or "about:blank")
    last_pagination = raw.get("pagination")
    pages_crawled = 1

    if max_pages > 1 and isinstance(last_pagination, dict) and last_pagination.get("next_url"):
        start_parsed = urlparse(first_source_url)
        visited_urls = {first_source_url.rstrip("/")}
        guard = sessions.build_network_guard(session)
        while pages_crawled < max_pages and len(all_items) < max_items:
            next_url = str((last_pagination or {}).get("next_url") or "").strip()
            if not next_url or next_url.rstrip("/") in visited_urls:
                break
            next_parsed = urlparse(next_url)
            if (next_parsed.scheme, next_parsed.netloc) != (start_parsed.scheme, start_parsed.netloc):
                break
            guard.validate_url(next_url, resolve_dns=True, require_network_policy=True)
            visited_urls.add(next_url.rstrip("/"))
            page.goto(next_url, wait_until="domcontentloaded", timeout=15000)
            page_raw = page.evaluate(
                _EXTRACT_STRUCTURED_SNIPPET,
                {
                    "mode": mode,
                    "maxItems": max(1, max_items - len(all_items)),
                    "fieldSelectors": field_selectors,
                },
            )
            pages_crawled += 1
            all_items.extend(list(page_raw.get("items") or []))
            last_pagination = page_raw.get("pagination")
            if not isinstance(last_pagination, dict) or not last_pagination.get("next_url"):
                break
        if isinstance(last_pagination, dict):
            last_pagination = {**last_pagination, "pages_crawled": pages_crawled}

    state, visible_text, _hd, _els, hidden_warnings = inspect_dom_snapshot(
        page, session_id=session.session_id, tab_id=tab_id
    )
    session.last_states[tab_id] = state
    field_warnings = scan_untrusted_web_text(*list(all_fields.values()), visible_text)
    warnings = list(dict.fromkeys([*hidden_warnings, *field_warnings]))
    return {
        "state": state.model_dump(mode="json"),
        "source_url": first_source_url,
        "extracted_at": datetime.now(timezone.utc).isoformat(),
        "tables": all_tables,
        "links": all_links,
        "headings": all_headings,
        "fields": all_fields,
        "items": all_items[:max_items],
        "pagination": last_pagination,
        "pages_crawled": pages_crawled,
        "trust_level": "untrusted_web_content",
        "is_authority": False,
        "untrusted_warnings": warnings,
    }
