"""Browser auth/CAPTCHA handoff detection, SPA/site adapters, and upload validation."""

from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path
import re
from typing import Any, Dict, Iterable, List, Optional, Tuple
from urllib.parse import urlparse


@dataclass(frozen=True)
class SiteAdapter:
    """Site-specific adapter metadata for SPAs, auth flows, and read-only guardrails."""

    adapter_id: str
    domains: Tuple[str, ...]
    spa_framework: str = "generic"
    readiness_selectors: Tuple[str, ...] = ()
    isolate_cookies_per_task: bool = True
    read_only_default: bool = False
    notes: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "adapter_id": self.adapter_id,
            "domains": list(self.domains),
            "spa_framework": self.spa_framework,
            "readiness_selectors": list(self.readiness_selectors),
            "isolate_cookies_per_task": self.isolate_cookies_per_task,
            "read_only_default": self.read_only_default,
            "notes": self.notes,
        }


SITE_ADAPTERS: Tuple[SiteAdapter, ...] = (
    SiteAdapter(
        adapter_id="github",
        domains=("github.com", "gist.github.com"),
        spa_framework="turbo_react",
        readiness_selectors=("main", "#js-repo-pjax-container", "[data-turbo-body]"),
        isolate_cookies_per_task=True,
        notes="GitHub SPA/Turbo hydration adapter with strict repo/auth session isolation.",
    ),
    SiteAdapter(
        adapter_id="webmail",
        domains=("mail.google.com", "outlook.live.com", "outlook.office.com"),
        spa_framework="react_spa",
        readiness_selectors=("[role='main']", "[role='navigation']"),
        isolate_cookies_per_task=True,
        notes="Webmail SPA readiness wait; MFA/2FA and external send always pause for human/approval.",
    ),
    SiteAdapter(
        adapter_id="banking_readonly",
        domains=("onlinebanking", "chase.com", "bankofamerica.com", "wellsfargo.com"),
        spa_framework="spa_protected",
        readiness_selectors=("main", "#app", "#root"),
        isolate_cookies_per_task=True,
        read_only_default=True,
        notes="Financial sites default to read-only inspection; auth/2FA pauses for human handoff.",
    ),
)


def resolve_site_adapter(url: str) -> SiteAdapter:
    """Resolve matching site adapter by URL host, falling back to generic SPA adapter."""
    host = (urlparse(url or "").hostname or "").lower()
    for adapter in SITE_ADAPTERS:
        if any(host == d or host.endswith(f".{d}") or d in host for d in adapter.domains):
            return adapter
    return SiteAdapter(
        adapter_id="generic_spa",
        domains=(host,) if host else (),
        spa_framework="generic",
        readiness_selectors=("main", "#app", "#root"),
        isolate_cookies_per_task=True,
        notes="Default isolated SPA adapter.",
    )


_CAPTCHA_PATTERNS = (
    re.compile(r"\brecaptcha\b", re.IGNORECASE),
    re.compile(r"\bhcaptcha\b", re.IGNORECASE),
    re.compile(r"cloudflare\s+turnstile", re.IGNORECASE),
    re.compile(r"verify\s+you\s+are\s+(?:a\s+)?human", re.IGNORECASE),
    re.compile(r"i\s+am\s+not\s+a\s+robot", re.IGNORECASE),
)
_MFA_PATTERNS = (
    re.compile(r"\b(?:2fa|mfa|two-factor|one-time\s+passcode|verification\s+code|authenticator\s+app)\b", re.IGNORECASE),
    re.compile(r"\benter\s+(?:the\s+)?(?:6-digit|otp)\s+code\b", re.IGNORECASE),
)
_OAUTH_PATTERNS = (
    re.compile(r"\b(?:authorize\s+application|oauth\s+consent|grant\s+access\s+to\s+your\s+account)\b", re.IGNORECASE),
)


def detect_auth_or_challenge_gate(url: str, title: str = "", visible_text: str = "") -> Dict[str, Any]:
    """Detect CAPTCHA, 2FA/MFA, or OAuth gates so execution pauses for human handoff."""
    combined = f"{url}\n{title}\n{visible_text[:4000]}"
    for pat in _CAPTCHA_PATTERNS:
        if pat.search(combined):
            return {
                "requires_human_handoff": True,
                "gate_type": "captcha",
                "reason": "CAPTCHA / anti-bot challenge detected; pausing cleanly for human completion (no bypass).",
            }
    for pat in _MFA_PATTERNS:
        if pat.search(combined):
            return {
                "requires_human_handoff": True,
                "gate_type": "mfa_2fa",
                "reason": "2FA / MFA authentication challenge detected; pausing cleanly for human entry.",
            }
    for pat in _OAUTH_PATTERNS:
        if pat.search(combined):
            return {
                "requires_human_handoff": True,
                "gate_type": "oauth_consent",
                "reason": "OAuth consent prompt detected; pausing cleanly for human confirmation.",
            }
    return {"requires_human_handoff": False, "gate_type": None, "reason": None}


def validate_upload_file(
    path: str | Path,
    *,
    allowed_extensions: Optional[Iterable[str]] = None,
    max_bytes: int = 50_000_000,
) -> Dict[str, Any]:
    """Validate an upload candidate exists, is non-empty, bounded in size, and matches allowlisted extensions."""
    p = Path(path)
    if not p.exists() or not p.is_file():
        return {"valid": False, "error": f"Upload file does not exist: {p}"}
    size = p.stat().st_size
    if size <= 0:
        return {"valid": False, "error": f"Upload file is empty: {p}"}
    if size > max_bytes:
        return {"valid": False, "error": f"Upload file exceeds max size ({size} > {max_bytes} bytes)"}
    ext = os.path.splitext(p.name)[1].lower()
    if allowed_extensions is not None:
        norm = {e.lower() if e.startswith(".") else f".{e.lower()}" for e in allowed_extensions}
        if ext not in norm:
            return {"valid": False, "error": f"Extension '{ext}' is not allowlisted for upload"}
    return {"valid": True, "path": str(p), "size_bytes": size, "extension": ext}
