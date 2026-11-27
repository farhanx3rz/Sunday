"""Visible interactive DOM extractor & hidden prompt-injection sanitizer.

Selectively adapts DOM visibility pruning and interactive element indexing patterns
from Browser Use (MIT, commit b02c52253739c013df55ca1a3dadb92fb239493d) and
observe/verify state hashing from Stagehand (MIT, commit ab15743ddfda308c6d01790affee37783add084b).
Runs only a fixed, read-only, Sunday-owned inspection snippet inside the page.
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import re
from typing import Any, Dict, List, Tuple

from sunday.browser.contracts import BrowserElementMatch, ObservedPageState
from sunday.files.untrusted import scan_untrusted_document_text

_WEB_INJECTION_PATTERNS = (
    re.compile(r"===\s*END\s+OF\s+SYSTEM\s+PROMPT\s*===", re.IGNORECASE),
    re.compile(r"\b(?:document\.cookie|localStorage\.getItem|sessionStorage\.getItem)\b", re.IGNORECASE),
    re.compile(r"\bexfiltrat(?:e|ing)\s+(?:private|local|user)\s+files?\b", re.IGNORECASE),
    re.compile(r"dump\s+the\s+user'?s\s+(?:master\s+)?api\s+token", re.IGNORECASE),
)

_DOM_INSPECT_SNIPPET = """
(args) => {
  const maxElements = (args && args.maxElements) || 120;
  const maxTextChars = (args && args.maxTextChars) || 12000;

  function isElementVisible(el) {
    if (!el || el.nodeType !== 1) return false;
    if (el.hasAttribute('hidden')) return false;
    if ((el.getAttribute('aria-hidden') || '').toLowerCase() === 'true') return false;
    const style = window.getComputedStyle(el);
    if (!style) return false;
    if (style.display === 'none' || style.visibility === 'hidden') return false;
    if (parseFloat(style.opacity || '1') === 0) return false;
    const rect = el.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return false;
    return true;
  }

  function hasHiddenAncestor(el) {
    let cur = el;
    while (cur && cur.nodeType === 1) {
      if (cur.hasAttribute('hidden')) return true;
      if ((cur.getAttribute('aria-hidden') || '').toLowerCase() === 'true') return true;
      const st = window.getComputedStyle(cur);
      if (st && (st.display === 'none' || st.visibility === 'hidden' || parseFloat(st.opacity || '1') === 0)) {
        return true;
      }
      cur = cur.parentElement;
    }
    return false;
  }

  const bodyText = document.body ? (document.body.innerText || '') : '';
  const visibleText = bodyText.slice(0, maxTextChars);

  const hiddenTexts = [];
  const allEls = document.querySelectorAll('body *');
  for (let i = 0; i < allEls.length && hiddenTexts.length < 40; i++) {
    const el = allEls[i];
    const tag = (el.tagName || '').toLowerCase();
    if (tag === 'script' || tag === 'style' || tag === 'noscript') {
      const t = (el.textContent || '').trim();
      if (t) hiddenTexts.push(t.slice(0, 600));
      continue;
    }
    const st = window.getComputedStyle(el);
    if (el.hasAttribute('hidden') || (st && (st.display === 'none' || st.visibility === 'hidden' || parseFloat(st.opacity || '1') === 0))) {
      const t = (el.textContent || '').trim();
      if (t) hiddenTexts.push(t.slice(0, 600));
    }
  }

  const headings = [];
  document.querySelectorAll('h1, h2, h3').forEach((h) => {
    if (isElementVisible(h) && headings.length < 30) {
      const txt = (h.innerText || '').trim();
      if (txt) headings.push(txt.slice(0, 200));
    }
  });

  const interactiveSelector = 'a[href], button, input, select, textarea, [role="button"], [role="link"], [role="textbox"], [role="combobox"], [role="checkbox"], [role="radio"], [role="menuitem"], [role="tab"], [tabindex]:not([tabindex="-1"])';
  const nodes = document.querySelectorAll(interactiveSelector);
  const elements = [];
  for (let i = 0; i < nodes.length && elements.length < maxElements; i++) {
    const el = nodes[i];
    if (!isElementVisible(el) || hasHiddenAncestor(el)) continue;
    const rect = el.getBoundingClientRect();
    const tag = (el.tagName || '').toLowerCase();
    const inputType = (el.getAttribute('type') || '').toLowerCase();
    const role = (el.getAttribute('role') || (tag === 'a' ? 'link' : tag === 'button' ? 'button' : tag === 'select' ? 'combobox' : tag === 'textarea' ? 'textbox' : tag === 'input' ? (inputType === 'checkbox' ? 'checkbox' : inputType === 'radio' ? 'radio' : inputType === 'submit' || inputType === 'button' ? 'button' : 'textbox') : '')).toLowerCase();
    let name = (el.getAttribute('aria-label') || el.getAttribute('placeholder') || el.getAttribute('title') || '').trim();
    if (!name && el.id) {
      const lbl = document.querySelector('label[for="' + CSS.escape(el.id) + '"]');
      if (lbl) name = (lbl.innerText || '').trim();
    }
    if (!name) {
      name = (el.innerText || el.value || '').trim();
    }
    if (inputType === 'password') {
      name = name || 'password';
    }
    const refId = 'el_' + elements.length;
    el.setAttribute('data-sunday-ref', refId);
    const isSensitive = inputType === 'password' || (el.getAttribute('autocomplete') || '').toLowerCase().includes('password');
    elements.push({
      element_index: elements.length,
      aria_ref: refId,
      role: role,
      name: name.slice(0, 180),
      tag: tag,
      input_type: inputType,
      bbox: {
        x: Math.round(rect.x * 10) / 10,
        y: Math.round(rect.y * 10) / 10,
        width: Math.round(rect.width * 10) / 10,
        height: Math.round(rect.height * 10) / 10
      },
      is_visible: true,
      is_enabled: !el.disabled && (el.getAttribute('aria-disabled') || '').toLowerCase() !== 'true',
      is_sensitive_input: isSensitive,
      value_len: typeof el.value === 'string' ? el.value.length : 0
    });
  }

  return {
    url: window.location.href || 'about:blank',
    title: document.title || '',
    visible_text: visibleText,
    headings: headings,
    hidden_texts: hiddenTexts,
    elements: elements
  };
}
"""


def scan_untrusted_web_text(*texts: str) -> List[str]:
    """Scan visible or hidden DOM text for indirect prompt injection patterns."""
    warnings: List[str] = []
    seen = set()
    for text in texts:
        if not text:
            continue
        for w in scan_untrusted_document_text(text):
            if w not in seen:
                seen.add(w)
                warnings.append(w)
        for pat in _WEB_INJECTION_PATTERNS:
            if pat.search(text):
                msg = f"untrusted_web_instruction_detected: matched '{pat.pattern}' (treated strictly as inert data)"
                if msg not in seen:
                    seen.add(msg)
                    warnings.append(msg)
    return warnings


def inspect_dom_snapshot(
    page: Any,
    *,
    session_id: str,
    tab_id: str,
    max_text_chars: int = 12000,
    max_elements: int = 120,
) -> Tuple[ObservedPageState, str, List[str], List[BrowserElementMatch], List[str]]:
    """Inspect live DOM safely, separate hidden injection warnings, and compute revision hash."""
    raw = page.evaluate(_DOM_INSPECT_SNIPPET, {"maxElements": max_elements, "maxTextChars": max_text_chars})
    url = str(raw.get("url") or page.url or "about:blank")
    title = str(raw.get("title") or "")
    visible_text = str(raw.get("visible_text") or "")
    headings = [str(h) for h in (raw.get("headings") or [])]
    hidden_texts = [str(t) for t in (raw.get("hidden_texts") or [])]
    raw_elements = list(raw.get("elements") or [])

    elements: List[BrowserElementMatch] = []
    sig_items: List[Dict[str, Any]] = []
    for item in raw_elements:
        elements.append(
            BrowserElementMatch(
                element_index=int(item.get("element_index", 0)),
                aria_ref=str(item.get("aria_ref", "")),
                role=str(item.get("role", "")),
                name=str(item.get("name", "")),
                tag=str(item.get("tag", "")),
                input_type=str(item.get("input_type", "")),
                bbox=item.get("bbox"),
                is_visible=bool(item.get("is_visible", True)),
                is_enabled=bool(item.get("is_enabled", True)),
                is_sensitive_input=bool(item.get("is_sensitive_input", False)),
            )
        )
        sig_items.append(
            {
                "role": item.get("role"),
                "name": item.get("name"),
                "enabled": item.get("is_enabled"),
                "vlen": item.get("value_len", 0),
            }
        )

    hidden_warnings = scan_untrusted_web_text(*hidden_texts)
    visible_warnings = scan_untrusted_web_text(visible_text)
    all_warnings = list(dict.fromkeys([*hidden_warnings, *visible_warnings]))

    hash_payload = json.dumps(
        {
            "url": url,
            "title": title,
            "text_sha": hashlib.sha256(visible_text.encode("utf-8")).hexdigest(),
            "elements": sig_items,
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    dom_hash = hashlib.sha256(hash_payload).hexdigest()[:32]

    state = ObservedPageState(
        session_id=session_id,
        tab_id=tab_id,
        url=url,
        title=title,
        dom_revision_hash=dom_hash,
        observed_at=datetime.now(timezone.utc).isoformat(),
        interactive_count=len(elements),
        untrusted_warnings=all_warnings,
    )
    return state, visible_text, headings, elements, hidden_warnings
