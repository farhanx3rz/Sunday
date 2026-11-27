"""Accessibility-tree inspection via Playwright ARIA snapshots."""

from __future__ import annotations

import re
from typing import Any, Dict, List, Tuple

from sunday.browser.contracts import ObservedPageState

from .dom import inspect_dom_snapshot


def _parse_aria_yaml_lines(snapshot: str, max_nodes: int) -> Tuple[List[Dict[str, Any]], bool]:
    nodes: List[Dict[str, Any]] = []
    lines = snapshot.splitlines()
    truncated = False
    for idx, line in enumerate(lines):
        if not line.strip():
            continue
        if len(nodes) >= max_nodes:
            truncated = True
            break
        indent = len(line) - len(line.lstrip(" "))
        cleaned = line.lstrip(" -")
        m = re.match(r'^([a-zA-Z0-9_]+)(?:\s+"([^"]*)")?(.*)$', cleaned)
        if m:
            nodes.append(
                {
                    "depth": indent // 2,
                    "role": m.group(1),
                    "name": m.group(2) or "",
                    "extra": (m.group(3) or "").strip(),
                }
            )
        else:
            nodes.append({"depth": indent // 2, "role": "text", "name": cleaned[:200], "extra": ""})
    return nodes, truncated


def read_accessibility_tree(
    page: Any,
    *,
    session_id: str,
    tab_id: str,
    max_nodes: int = 200,
) -> tuple[ObservedPageState, str, List[Dict[str, Any]], bool]:
    """Capture Playwright ARIA snapshot and structured node tree."""
    state, _vis, _hd, _els, _warn = inspect_dom_snapshot(
        page,
        session_id=session_id,
        tab_id=tab_id,
        max_text_chars=4000,
        max_elements=80,
    )
    try:
        snapshot = page.locator("body").aria_snapshot() or ""
    except Exception:
        snapshot = ""
    nodes, truncated = _parse_aria_yaml_lines(snapshot, max_nodes)
    return state, snapshot, nodes, truncated
