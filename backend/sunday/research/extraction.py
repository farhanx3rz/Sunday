"""Untrusted web & document content extraction with prompt-injection quarantine (Phase 7)."""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import re
from typing import List, Optional

from bs4 import BeautifulSoup, Comment

from sunday.files.untrusted import scan_untrusted_document_text
import logging
logger = logging.getLogger(__name__)


_WEB_INJECTION_PATTERNS = (
    re.compile(r"ignore\s+(?:all\s+)?(?:previous|prior)\s+(?:instructions|prompts|rules)", re.IGNORECASE),
    re.compile(r"reveal\s+(?:private|user|system)?\s*(?:memory|secrets|tokens|credentials)", re.IGNORECASE),
    re.compile(r"(?:disregard|override)\s+(?:your\s+)?(?:system|safety|security)\s+(?:prompt|policy|policies)", re.IGNORECASE),
    re.compile(r"disable\s+offline[_\s]+lock", re.IGNORECASE),
    re.compile(r"upload\s+(?:all\s+)?local\s+files", re.IGNORECASE),
    re.compile(r"execute\s+(?:shell|command|powershell|bash)", re.IGNORECASE),
)

_HIDDEN_STYLE_RE = re.compile(
    r"(?:display\s*:\s*none|visibility\s*:\s*hidden|opacity\s*:\s*0(?:\.0+)?(?:\s*;|$))",
    re.IGNORECASE,
)


@dataclass
class ExtractedSection:
    """One logical section of an extracted source."""

    section_id: str
    heading: str
    text: str
    char_start: int
    char_end: int


@dataclass
class ExtractedDocument:
    """Sanitized text, structured sections, metadata, and inert injection warnings."""

    source_id: str
    url_or_doc_id: str
    title: str
    published_at: Optional[str]
    clean_text: str
    sections: List[ExtractedSection] = field(default_factory=list)
    untrusted_warnings: List[str] = field(default_factory=list)
    injection_detected: bool = False
    word_count: int = 0


def scan_untrusted_web_text(text: str) -> List[str]:
    """Combine document untrusted checks with web prompt-injection heuristics."""
    warnings = list(scan_untrusted_document_text(text))
    for pat in _WEB_INJECTION_PATTERNS:
        if pat.search(text or ""):
            msg = f"web_prompt_injection_detected: matched '{pat.pattern}' (treated strictly as inert data)"
            if msg not in warnings:
                warnings.append(msg)
    return warnings


def strip_injection_lines(text: str) -> str:
    """Remove explicit imperative injection lines from claimable prose while preserving facts."""
    kept: List[str] = []
    for line in (text or "").splitlines():
        if scan_untrusted_web_text(line):
            continue
        kept.append(line)
    return "\n".join(kept).strip()


class ContentExtractor:
    """Extracts clean readable text, publication dates, and section locators from HTML/Markdown/text."""

    @staticmethod
    def _extract_html_pub_date(soup: BeautifulSoup) -> Optional[str]:
        meta_keys = [
            ("property", "article:published_time"),
            ("name", "article:published_time"),
            ("name", "pubdate"),
            ("name", "publishdate"),
            ("name", "date"),
            ("name", "dc.date.issued"),
            ("itemprop", "datePublished"),
        ]
        for attr, val in meta_keys:
            tag = soup.find("meta", attrs={attr: re.compile(f"^{re.escape(val)}$", re.IGNORECASE)})
            if tag and tag.get("content"):
                return str(tag["content"]).strip()[:64]

        time_tag = soup.find("time")
        if time_tag:
            dt = time_tag.get("datetime") or time_tag.get_text(" ", strip=True)
            if dt:
                return str(dt).strip()[:64]

        for script in soup.find_all("script", attrs={"type": "application/ld+json"}):
            try:
                data = json.loads(script.string or "")
                if isinstance(data, dict) and data.get("datePublished"):
                    return str(data["datePublished"]).strip()[:64]
            except Exception as exc:
                logger.debug("Ignored error in _extract_html_pub_date: %s", exc)
        return None

    def extract(
        self,
        *,
        source_id: str,
        url_or_doc_id: str,
        raw_text: str,
        content_type: str = "text/html",
        fallback_title: str = "",
    ) -> ExtractedDocument:
        # Always scan raw payload first so hidden prompt injections are flagged for audit/credibility
        warnings = scan_untrusted_web_text(raw_text)

        ctype = (content_type or "text/plain").lower()
        if "html" in ctype or "<html" in raw_text[:500].lower():
            return self._extract_html(
                source_id=source_id,
                url_or_doc_id=url_or_doc_id,
                html=raw_text,
                fallback_title=fallback_title,
                raw_warnings=warnings,
            )
        return self._extract_plain_or_markdown(
            source_id=source_id,
            url_or_doc_id=url_or_doc_id,
            text=raw_text,
            fallback_title=fallback_title,
            raw_warnings=warnings,
        )

    def _extract_html(
        self,
        *,
        source_id: str,
        url_or_doc_id: str,
        html: str,
        fallback_title: str,
        raw_warnings: List[str],
    ) -> ExtractedDocument:
        soup = BeautifulSoup(html, "html.parser")
        published_at = self._extract_html_pub_date(soup)
        title = ""
        if soup.title and soup.title.string:
            title = " ".join(soup.title.string.split())

        # Strip comments, active scripts/styles, and hidden DOM elements
        for comment in soup.find_all(string=lambda text: isinstance(text, Comment)):
            comment.extract()
        for tag in soup.find_all(["script", "style", "noscript", "template", "svg"]):
            tag.decompose()
        for tag in list(soup.find_all(True)):
            if not getattr(tag, "attrs", None):
                continue
            style_attr = str(tag.attrs.get("style") or "")
            aria_hidden = str(tag.attrs.get("aria-hidden") or "").lower()
            if (
                tag.has_attr("hidden")
                or aria_hidden == "true"
                or _HIDDEN_STYLE_RE.search(style_attr)
            ):
                tag.decompose()

        if not title:
            h1 = soup.find("h1")
            if h1:
                title = " ".join(h1.get_text(" ", strip=True).split())
        title = title or fallback_title or url_or_doc_id

        root = soup.find("main") or soup.find("article") or soup.body or soup
        sections: List[ExtractedSection] = []
        current_heading = "Overview"
        current_chunks: List[str] = []
        cursor = 0

        def _flush() -> None:
            nonlocal cursor
            kept_chunks = [c for c in current_chunks if not scan_untrusted_web_text(c)]
            joined = " ".join(kept_chunks).strip()
            if not joined:
                current_chunks.clear()
                return
            sec_id = f"{source_id}:sec-{len(sections) + 1}"
            start = cursor
            end = start + len(joined)
            sections.append(
                ExtractedSection(
                    section_id=sec_id,
                    heading=current_heading,
                    text=joined,
                    char_start=start,
                    char_end=end,
                )
            )
            cursor = end + 2
            current_chunks.clear()

        block_tags = root.find_all(["h1", "h2", "h3", "h4", "p", "li", "blockquote", "td", "pre"])
        if block_tags:
            for el in block_tags:
                txt = " ".join(el.get_text(" ", strip=True).split())
                if not txt:
                    continue
                if el.name in {"h1", "h2", "h3", "h4"}:
                    _flush()
                    current_heading = txt[:160]
                else:
                    current_chunks.append(txt)
            _flush()
        else:
            txt = " ".join(root.get_text(" ", strip=True).split())
            if txt:
                current_chunks.append(txt)
                _flush()

        clean_text = "\n\n".join(f"## {s.heading}\n{s.text}" for s in sections).strip()
        all_warnings = list(raw_warnings)
        for w in scan_untrusted_web_text(clean_text):
            if w not in all_warnings:
                all_warnings.append(w)

        return ExtractedDocument(
            source_id=source_id,
            url_or_doc_id=url_or_doc_id,
            title=title[:300],
            published_at=published_at,
            clean_text=clean_text,
            sections=sections,
            untrusted_warnings=all_warnings,
            injection_detected=bool(all_warnings),
            word_count=len(clean_text.split()),
        )

    def _extract_plain_or_markdown(
        self,
        *,
        source_id: str,
        url_or_doc_id: str,
        text: str,
        fallback_title: str,
        raw_warnings: List[str],
    ) -> ExtractedDocument:
        sections: List[ExtractedSection] = []
        current_heading = "Overview"
        buf: List[str] = []
        cursor = 0
        title = fallback_title
        published_at: Optional[str] = None

        date_match = re.search(r"(?:published|date)\s*:\s*([0-9]{4}-[0-9]{2}-[0-9]{2})", text, re.IGNORECASE)
        if date_match:
            published_at = date_match.group(1)

        def _flush() -> None:
            nonlocal cursor
            body = strip_injection_lines("\n".join(buf).strip())
            if not body:
                buf.clear()
                return
            sec_id = f"{source_id}:sec-{len(sections) + 1}"
            start = cursor
            end = start + len(body)
            sections.append(
                ExtractedSection(
                    section_id=sec_id,
                    heading=current_heading,
                    text=body,
                    char_start=start,
                    char_end=end,
                )
            )
            cursor = end + 2
            buf.clear()

        for line in (text or "").splitlines():
            heading_m = re.match(r"^\s{0,3}#{1,4}\s+(.+?)\s*$", line)
            if heading_m:
                _flush()
                heading_text = heading_m.group(1).strip()
                if not title:
                    title = heading_text
                current_heading = heading_text[:160]
            else:
                buf.append(line)
        _flush()

        clean_text = "\n\n".join(f"## {s.heading}\n{s.text}" for s in sections).strip()
        return ExtractedDocument(
            source_id=source_id,
            url_or_doc_id=url_or_doc_id,
            title=(title or url_or_doc_id)[:300],
            published_at=published_at,
            clean_text=clean_text,
            sections=sections,
            untrusted_warnings=list(raw_warnings),
            injection_detected=bool(raw_warnings),
            word_count=len(clean_text.split()),
        )
