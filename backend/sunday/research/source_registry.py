"""Source metadata, provenance, and canonical deduplication registry (Phase 7)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
from typing import Any, Dict, List, Literal, Optional
from urllib.parse import urlparse


@dataclass
class SourceRecord:
    """Tracked provenance for a web page or authorized local document."""

    source_id: str
    citation_label: str
    url_or_doc_id: str
    source_type: Literal["web", "local_document"]
    domain: str
    title: str
    retrieved_at: str
    published_at: Optional[str] = None
    content_hash: str = ""
    content_type: str = "text/plain"
    status_code: int = 200
    byte_length: int = 0
    redirect_chain: List[str] = field(default_factory=list)
    untrusted_warnings: List[str] = field(default_factory=list)
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "source_id": self.source_id,
            "citation_label": self.citation_label,
            "url_or_doc_id": self.url_or_doc_id,
            "source_type": self.source_type,
            "domain": self.domain,
            "title": self.title,
            "retrieved_at": self.retrieved_at,
            "published_at": self.published_at,
            "content_hash": self.content_hash,
            "content_type": self.content_type,
            "status_code": self.status_code,
            "byte_length": self.byte_length,
            "redirect_chain": list(self.redirect_chain),
            "untrusted_warnings": list(self.untrusted_warnings),
            "metadata": dict(self.metadata),
        }


def compute_content_hash(data: bytes | str) -> str:
    raw = data.encode("utf-8", errors="replace") if isinstance(data, str) else data
    return hashlib.sha256(raw).hexdigest()


class SourceRegistry:
    """Canonical in-run provenance registry for retrieved research sources."""

    def __init__(self) -> None:
        self._sources: Dict[str, SourceRecord] = {}
        self._by_location: Dict[str, str] = {}
        self._by_label: Dict[str, str] = {}
        self._counter = 0

    def register_source(
        self,
        *,
        url_or_doc_id: str,
        source_type: Literal["web", "local_document"] = "web",
        title: str = "",
        retrieved_at: Optional[str] = None,
        published_at: Optional[str] = None,
        content_hash: str = "",
        content_type: str = "text/html",
        status_code: int = 200,
        byte_length: int = 0,
        redirect_chain: Optional[List[str]] = None,
        untrusted_warnings: Optional[List[str]] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> SourceRecord:
        canonical_loc = (url_or_doc_id or "").strip()
        if not canonical_loc:
            raise ValueError("Source url_or_doc_id cannot be empty")
        existing_id = self._by_location.get(canonical_loc)
        if existing_id is not None:
            existing = self._sources[existing_id]
            if title and not existing.title:
                existing.title = title
            if published_at and not existing.published_at:
                existing.published_at = published_at
            if untrusted_warnings:
                for w in untrusted_warnings:
                    if w not in existing.untrusted_warnings:
                        existing.untrusted_warnings.append(w)
            return existing

        self._counter += 1
        source_id = f"src-{self._counter}"
        citation_label = f"S{self._counter}"
        parsed = urlparse(canonical_loc)
        domain = (parsed.hostname or "").lower() if source_type == "web" else "local"
        record = SourceRecord(
            source_id=source_id,
            citation_label=citation_label,
            url_or_doc_id=canonical_loc,
            source_type=source_type,
            domain=domain or "unknown",
            title=(title or canonical_loc)[:300],
            retrieved_at=retrieved_at or datetime.now(timezone.utc).isoformat(),
            published_at=published_at,
            content_hash=content_hash,
            content_type=content_type,
            status_code=status_code,
            byte_length=byte_length,
            redirect_chain=list(redirect_chain or []),
            untrusted_warnings=list(untrusted_warnings or []),
            metadata=dict(metadata or {}),
        )
        self._sources[source_id] = record
        self._by_location[canonical_loc] = source_id
        self._by_label[citation_label] = source_id
        return record

    def get(self, source_id: str) -> Optional[SourceRecord]:
        return self._sources.get(source_id)

    def get_by_label(self, citation_label: str) -> Optional[SourceRecord]:
        sid = self._by_label.get(citation_label)
        return self._sources.get(sid) if sid else None

    def get_by_location(self, url_or_doc_id: str) -> Optional[SourceRecord]:
        sid = self._by_location.get((url_or_doc_id or "").strip())
        return self._sources.get(sid) if sid else None

    def list_sources(self) -> List[SourceRecord]:
        return list(self._sources.values())

    def to_list(self) -> List[Dict[str, Any]]:
        return [s.to_dict() for s in self._sources.values()]
