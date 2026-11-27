"""Page summary, local screenshot capture, and provenance-preserving structured extraction."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
from pathlib import Path
from typing import Any, Dict, List
from uuid import uuid4

from PIL import Image

from sunday.browser.contracts import BrowserLocator
from sunday.tools.contracts import ToolError

from .actions import resolve_playwright_locator
from .dom import inspect_dom_snapshot, scan_untrusted_web_text
from .sessions import BrowserSessionManager

_EXTRACT_STRUCTURED_SNIPPET = """
(args) => {
  const mode = (args && args.mode) || 'all';
  const maxItems = (args && args.maxItems) || 100;
  const fieldSelectors = (args && args.fieldSelectors) || {};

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
      links.push({
        text: (a.innerText || a.getAttribute('aria-label') || '').trim().slice(0, 200),
        href: a.href || a.getAttribute('href') || ''
      });
    });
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
    fields: fields
  };
}
"""


def get_page_summary(sessions: BrowserSessionManager, args: Dict[str, Any]) -> Dict[str, Any]:
    session = sessions.get_session(str(args.get("session_id") or "default"))
    tab_id, page = sessions.resolve_tab(session, args.get("tab_id"))
    state, visible_text, headings, elements, hidden_warnings = inspect_dom_snapshot(
        page,
        session_id=session.session_id,
        tab_id=tab_id,
        max_text_chars=int(args.get("max_text_chars") or 8000),
        max_elements=int(args.get("max_elements") or 80),
    )
    session.last_states[tab_id] = state
    return {
        "state": state.model_dump(mode="json"),
        "visible_text": visible_text,
        "headings": headings,
        "interactive_elements": [e.model_dump(mode="json") for e in elements],
        "hidden_injection_warnings": hidden_warnings,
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
    session = sessions.get_session(str(args.get("session_id") or "default"))
    tab_id, page = sessions.resolve_tab(session, args.get("tab_id"))
    raw = page.evaluate(
        _EXTRACT_STRUCTURED_SNIPPET,
        {
            "mode": str(args.get("mode") or "all"),
            "maxItems": int(args.get("max_items") or 100),
            "fieldSelectors": dict(args.get("field_selectors") or {}),
        },
    )
    state, visible_text, _hd, _els, hidden_warnings = inspect_dom_snapshot(
        page, session_id=session.session_id, tab_id=tab_id
    )
    session.last_states[tab_id] = state
    field_warnings = scan_untrusted_web_text(*list((raw.get("fields") or {}).values()), visible_text)
    warnings = list(dict.fromkeys([*hidden_warnings, *field_warnings]))
    return {
        "state": state.model_dump(mode="json"),
        "source_url": str(raw.get("source_url") or state.url),
        "extracted_at": datetime.now(timezone.utc).isoformat(),
        "tables": list(raw.get("tables") or []),
        "links": list(raw.get("links") or []),
        "headings": list(raw.get("headings") or []),
        "fields": dict(raw.get("fields") or {}),
        "trust_level": "untrusted_web_content",
        "is_authority": False,
        "untrusted_warnings": warnings,
    }
