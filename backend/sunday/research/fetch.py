"""Bounded, SSRF- and redirect-safe content fetcher for web & local documents (Phase 7)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urljoin, urlparse

import httpx

from sunday.browser.network_guard import BrowserNetworkError, BrowserNetworkGuard
from sunday.files.path_safety import PathSafetyError, PathSafetyGuard
from sunday.files.untrusted import enforce_file_size_limit
from sunday.research.planner import ResearchBudget
from sunday.research.source_registry import compute_content_hash


@dataclass
class FetchResult:
    """Bounded fetched payload with full redirect and timing provenance."""

    url_or_doc_id: str
    final_url: str
    source_type: str  # "web" | "local_document"
    status_code: int
    content_type: str
    raw_bytes: bytes
    text: str
    retrieved_at: str
    content_hash: str
    redirect_chain: List[str] = field(default_factory=list)
    truncated: bool = False
    headers: Dict[str, str] = field(default_factory=dict)


class ResearchFetcher:
    """Fetches public URLs (and explicitly authorized local docs) within strict security & byte bounds."""

    def __init__(
        self,
        *,
        network_guard: Optional[BrowserNetworkGuard] = None,
        resolve_dns: bool = True,
        require_network_policy: bool = True,
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ) -> None:
        self.network_guard = network_guard or BrowserNetworkGuard()
        self.resolve_dns = resolve_dns
        self.require_network_policy = require_network_policy
        self._transport = transport

    async def fetch(
        self,
        url_or_path: str,
        *,
        budget: Optional[ResearchBudget] = None,
    ) -> FetchResult:
        active_budget = budget or ResearchBudget()
        raw = (url_or_path or "").strip()
        if not raw:
            raise BrowserNetworkError("validation_error", "Fetch target cannot be empty")

        parsed = urlparse(raw)
        scheme = (parsed.scheme or "").lower()

        if scheme == "file" or (not scheme and self._looks_like_local_path(raw)):
            return self._fetch_local_document(raw, budget=active_budget)

        return await self._fetch_http(raw, budget=active_budget)

    @staticmethod
    def _looks_like_local_path(target: str) -> bool:
        return target.startswith(("/", "\\", ".")) or (len(target) >= 2 and target[1] == ":")

    def _fetch_local_document(self, target: str, *, budget: ResearchBudget) -> FetchResult:
        if not self.network_guard.allow_local_files or not self.network_guard.approved_roots:
            raise BrowserNetworkError(
                "permission_denied",
                "Local document access requires allow_local_files=True and approved_roots",
            )
        if target.lower().startswith("file://"):
            normalized_uri, _ = self.network_guard.validate_url(
                target, resolve_dns=False, require_network_policy=False
            )
            path = self.network_guard.file_url_to_path(normalized_uri)
        else:
            guard = PathSafetyGuard(self.network_guard.approved_roots)
            try:
                path = guard.resolve_and_validate(Path(target), must_exist=True)
            except PathSafetyError as exc:
                raise BrowserNetworkError("permission_denied", exc.detail.message) from exc

        enforce_file_size_limit(path, max_bytes=budget.max_bytes_per_source)
        raw_bytes = path.read_bytes()[: budget.max_bytes_per_source]
        text = raw_bytes.decode("utf-8", errors="replace")
        ext = path.suffix.lower()
        content_type = (
            "text/html"
            if ext in {".html", ".htm"}
            else "text/markdown"
            if ext in {".md", ".markdown"}
            else "text/plain"
        )
        return FetchResult(
            url_or_doc_id=str(path),
            final_url=str(path),
            source_type="local_document",
            status_code=200,
            content_type=content_type,
            raw_bytes=raw_bytes,
            text=text,
            retrieved_at=datetime.now(timezone.utc).isoformat(),
            content_hash=compute_content_hash(raw_bytes),
        )

    @staticmethod
    def _build_pinned_request(
        url: str,
        resolved_ips: List[str],
        *,
        use_pinning: bool,
    ) -> tuple[str, Dict[str, str], Optional[Dict[str, Any]]]:
        headers: Dict[str, str] = {"User-Agent": "SundayResearchBot/1.0 (+local-verified)"}
        if not use_pinning or not resolved_ips:
            return url, headers, None
        parsed = urlparse(url)
        orig_host = parsed.hostname or ""
        if not orig_host:
            return url, headers, None
        ip_str = str(resolved_ips[0]).strip()
        ip_host = f"[{ip_str}]" if (":" in ip_str and not ip_str.startswith("[")) else ip_str
        port = parsed.port
        netloc = f"{ip_host}:{port}" if port else ip_host
        pinned_url = parsed._replace(netloc=netloc).geturl()
        headers["Host"] = f"{orig_host}:{port}" if port else orig_host
        extensions: Optional[Dict[str, Any]] = None
        if (parsed.scheme or "").lower() == "https":
            extensions = {"sni_hostname": orig_host.encode("ascii")}
        return pinned_url, headers, extensions

    async def _fetch_http(self, url: str, *, budget: ResearchBudget) -> FetchResult:
        current_url, resolved_ips = self.network_guard.validate_url(
            url,
            resolve_dns=self.resolve_dns,
            require_network_policy=self.require_network_policy,
        )
        redirect_chain: List[str] = []

        client_kwargs: Dict[str, Any] = {
            "follow_redirects": False,
            "timeout": budget.timeout_seconds,
        }
        if self._transport is not None:
            client_kwargs["transport"] = self._transport

        use_pinning = self._transport is None
        async with httpx.AsyncClient(**client_kwargs) as client:
            for hop in range(budget.max_redirects + 1):
                req_url, req_headers, req_extensions = self._build_pinned_request(
                    current_url, resolved_ips, use_pinning=use_pinning
                )
                stream_kwargs: Dict[str, Any] = {"headers": req_headers}
                if req_extensions is not None:
                    stream_kwargs["extensions"] = req_extensions
                async with client.stream("GET", req_url, **stream_kwargs) as resp:
                    if 300 <= resp.status_code < 400:
                        location = resp.headers.get("location")
                        if not location:
                            raise BrowserNetworkError(
                                "redirect_error",
                                f"Redirect status {resp.status_code} missing Location header",
                            )
                        if hop >= budget.max_redirects:
                            raise BrowserNetworkError(
                                "redirect_limit_exceeded",
                                f"Exceeded maximum {budget.max_redirects} redirects for '{url}'",
                            )
                        next_url = urljoin(current_url, location.strip())
                        # Critical SSRF check: validate every redirect target before connecting
                        validated_next, resolved_ips = self.network_guard.validate_url(
                            next_url,
                            resolve_dns=self.resolve_dns,
                            require_network_policy=self.require_network_policy,
                        )
                        redirect_chain.append(current_url)
                        current_url = validated_next
                        continue

                    resp.raise_for_status()
                    chunks: List[bytes] = []
                    total = 0
                    truncated = False
                    async for chunk in resp.aiter_bytes():
                        if not chunk:
                            continue
                        remaining = budget.max_bytes_per_source - total
                        if remaining <= 0:
                            truncated = True
                            break
                        if len(chunk) > remaining:
                            chunks.append(chunk[:remaining])
                            total += remaining
                            truncated = True
                            break
                        chunks.append(chunk)
                        total += len(chunk)

                    raw_bytes = b"".join(chunks)
                    content_type = resp.headers.get("content-type", "text/plain").split(";")[0].strip().lower()
                    encoding = resp.encoding or "utf-8"
                    text = raw_bytes.decode(encoding, errors="replace")
                    return FetchResult(
                        url_or_doc_id=url,
                        final_url=current_url,
                        source_type="web",
                        status_code=resp.status_code,
                        content_type=content_type,
                        raw_bytes=raw_bytes,
                        text=text,
                        retrieved_at=datetime.now(timezone.utc).isoformat(),
                        content_hash=compute_content_hash(raw_bytes),
                        redirect_chain=redirect_chain,
                        truncated=truncated,
                        headers={k.lower(): v for k, v in resp.headers.items()},
                    )

        raise BrowserNetworkError("redirect_limit_exceeded", f"Exceeded maximum {budget.max_redirects} redirects")
