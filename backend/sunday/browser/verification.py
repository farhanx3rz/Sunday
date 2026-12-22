"""Cloud-side evidence verification and secret-leak sanitization for Phase 4 Browser results."""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Tuple

from sunday.core.audit import redact_secrets
import logging
logger = logging.getLogger(__name__)

_COOKIE_LEAK_RE = re.compile(
    r"(?:document\.cookie|set-cookie\s*:|cookie\s*:\s*[^\n]{8,}|session[_-]?id\s*=\s*[A-Za-z0-9._\-]{12,})",
    re.IGNORECASE,
)


def sanitize_browser_evidence(payload: Dict[str, Any]) -> Tuple[Dict[str, Any], List[str]]:
    """Redact any accidental credential/cookie strings from browser evidence returned to Core."""
    serialized = json.dumps(payload, ensure_ascii=False)
    warnings: List[str] = []
    if _COOKIE_LEAK_RE.search(serialized):
        warnings.append("browser_credential_or_cookie_pattern_redacted")
        serialized = _COOKIE_LEAK_RE.sub("[REDACTED_SESSION_CREDENTIAL]", serialized)
    serialized = redact_secrets(serialized)
    try:
        cleaned = json.loads(serialized)
        if isinstance(cleaned, dict):
            return cleaned, warnings
    except Exception as exc:
        logger.debug("Ignored error in sanitize_browser_evidence: %s", exc)
    return payload, warnings


class BrowserActionVerifier:
    """Verifies that browser tool claims are backed by observed page state and untrusted labeling."""

    @staticmethod
    def verify_result(tool_id: str, output: Dict[str, Any]) -> Tuple[bool, List[str]]:
        issues: List[str] = []
        state = output.get("state")
        if not isinstance(state, dict) or not state.get("url") or not state.get("dom_revision_hash"):
            issues.append(f"{tool_id}: missing observed page state (url / dom_revision_hash)")

        if tool_id in {"browser.open_url", "browser.navigate", "browser.get_page_summary", "browser.read_accessibility_tree", "browser.extract_structured_data"}:
            if output.get("is_authority", True):
                issues.append(f"{tool_id}: web content must set is_authority=False")

        if tool_id == "browser.fill":
            if output.get("masked") and output.get("redacted_value") not in {"***", "[REDACTED]"}:
                issues.append("browser.fill: sensitive field value was not masked")
            if not output.get("value_matches", False):
                issues.append("browser.fill: post-fill field value verification failed")

        if tool_id == "browser.click":
            if not output.get("verified", False):
                issues.append(f"browser.click: {output.get('verification_details') or 'post-click verification failed'}")

        if tool_id == "browser.download":
            dl = output.get("download")
            if not isinstance(dl, dict) or not dl.get("sha256") or not dl.get("staging_path"):
                issues.append("browser.download: missing quarantined download SHA-256 or staging path")

        if tool_id == "browser.upload":
            if not output.get("verified", False) or not output.get("uploaded_filename"):
                issues.append("browser.upload: missing post-upload file reflection")

        return len(issues) == 0, issues
