"""Governed web search adapters and bounded SearchService (Phase 7)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional, Protocol
from urllib.parse import parse_qs, quote, quote_plus, unquote, urlparse
import xml.etree.ElementTree as ET

from bs4 import BeautifulSoup
import httpx

from sunday.browser.network_guard import BrowserNetworkError, BrowserNetworkGuard
from sunday.research.planner import ResearchBudget, ResearchSecurityError, sanitize_search_query
import logging
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class SearchResult:
    """Single candidate result returned by a search provider."""

    title: str
    url: str
    snippet: str
    provider: str
    rank: int
    published_at: Optional[str] = None


class SearchProvider(Protocol):
    """Pluggable search backend contract."""

    name: str

    async def search(self, query: str, *, max_results: int = 5) -> List[SearchResult]:
        ...


class StaticSearchProvider:
    """Deterministic search provider for offline evaluation, fixtures, and unit tests."""

    name = "static_fixture"

    def __init__(self, entries: Optional[List[SearchResult]] = None) -> None:
        self._entries: List[SearchResult] = list(entries or [])

    async def search(self, query: str, *, max_results: int = 5) -> List[SearchResult]:
        q_tokens = {tok for tok in query.lower().split() if len(tok) >= 2}
        scored: List[tuple[int, SearchResult]] = []
        for idx, entry in enumerate(self._entries):
            hay = f"{entry.title} {entry.snippet} {entry.url}".lower()
            overlap = sum(1 for tok in q_tokens if tok in hay)
            scored.append((overlap, entry))
        scored.sort(key=lambda pair: (-pair[0], pair[1].rank))
        positive = [item for score, item in scored if score > 0]
        chosen = positive if positive else [item for _s, item in scored]
        return chosen[:max_results]


class DuckDuckGoHtmlSearchProvider:
    """Public DuckDuckGo HTML search client strictly gated by BrowserNetworkGuard."""

    name = "duckduckgo_html"
    SEARCH_URL = "https://html.duckduckgo.com/html/"

    def __init__(
        self,
        *,
        network_guard: Optional[BrowserNetworkGuard] = None,
        timeout_seconds: float = 12.0,
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ) -> None:
        self.network_guard = network_guard or BrowserNetworkGuard()
        self.timeout_seconds = timeout_seconds
        self._transport = transport

    @staticmethod
    def _unwrap_ddg_url(href: str) -> str:
        raw = (href or "").strip()
        if raw.startswith("//"):
            raw = "https:" + raw
        parsed = urlparse(raw)
        if "duckduckgo.com" in (parsed.hostname or "") and parsed.path.startswith("/l/"):
            qs = parse_qs(parsed.query)
            if qs.get("uddg"):
                return unquote(qs["uddg"][0])
        return raw

    async def search(self, query: str, *, max_results: int = 5) -> List[SearchResult]:
        safe_query = sanitize_search_query(query)
        self.network_guard.validate_url(self.SEARCH_URL, resolve_dns=False, require_network_policy=True)

        client_kwargs: Dict[str, object] = {
            "follow_redirects": False,
            "timeout": self.timeout_seconds,
        }
        if self._transport is not None:
            client_kwargs["transport"] = self._transport

        async with httpx.AsyncClient(**client_kwargs) as client:
            resp = await client.post(
                self.SEARCH_URL,
                data={"q": safe_query},
                headers={"User-Agent": "SundayResearchBot/1.0 (+local-verified)"},
            )
            resp.raise_for_status()
            html = resp.text

        soup = BeautifulSoup(html, "html.parser")
        results: List[SearchResult] = []
        for idx, anchor in enumerate(soup.select("a.result__a"), start=1):
            raw_href = str(anchor.get("href") or "").strip()
            candidate_url = self._unwrap_ddg_url(raw_href)
            if not candidate_url:
                continue
            try:
                norm_url, _ips = self.network_guard.validate_url(
                    candidate_url, resolve_dns=False, require_network_policy=True
                )
            except BrowserNetworkError:
                continue
            snippet_el = anchor.find_parent(class_="result")
            snippet_txt = ""
            if snippet_el is not None:
                snip = snippet_el.select_one(".result__snippet")
                if snip is not None:
                    snippet_txt = " ".join(snip.get_text(" ", strip=True).split())
            results.append(
                SearchResult(
                    title=" ".join(anchor.get_text(" ", strip=True).split()) or norm_url,
                    url=norm_url,
                    snippet=snippet_txt,
                    provider=self.name,
                    rank=idx,
                )
            )
            if len(results) >= max_results:
                break
        return results


class GoogleNewsRssSearchProvider:
    """Google News RSS search provider (cloud-safe, zero-auth, gated by BrowserNetworkGuard)."""

    name = "google_news_rss"
    SEARCH_URL = "https://news.google.com/rss/search"

    def __init__(
        self,
        *,
        network_guard: Optional[BrowserNetworkGuard] = None,
        timeout_seconds: float = 12.0,
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ) -> None:
        self.network_guard = network_guard or BrowserNetworkGuard()
        self.timeout_seconds = timeout_seconds
        self._transport = transport

    async def search(self, query: str, *, max_results: int = 5) -> List[SearchResult]:
        safe_query = sanitize_search_query(query)
        target_url = f"{self.SEARCH_URL}?q={quote_plus(safe_query)}&hl=en-IN&gl=IN&ceid=IN:en"
        self.network_guard.validate_url(target_url, resolve_dns=False, require_network_policy=True)

        client_kwargs: Dict[str, object] = {
            "follow_redirects": False,
            "timeout": self.timeout_seconds,
        }
        if self._transport is not None:
            client_kwargs["transport"] = self._transport

        async with httpx.AsyncClient(**client_kwargs) as client:
            resp = await client.get(
                target_url,
                headers={"User-Agent": "Mozilla/5.0 (compatible; SundayResearchBot/1.0)"},
            )
            resp.raise_for_status()
            xml_bytes = resp.content

        from sunday.files.untrusted import enforce_xml_safety

        enforce_xml_safety(xml_bytes)
        root = ET.fromstring(xml_bytes)
        results: List[SearchResult] = []
        for idx, item in enumerate(root.findall(".//item"), start=1):
            title = " ".join((item.findtext("title") or "").split())
            link = (item.findtext("link") or "").strip()
            pub_date = (item.findtext("pubDate") or "").strip() or None
            source_name = " ".join((item.findtext("source") or "").split())
            raw_desc = item.findtext("description") or ""
            desc_text = " ".join(BeautifulSoup(raw_desc, "html.parser").get_text(" ", strip=True).split())
            if not link or not title:
                continue
            try:
                norm_url, _ips = self.network_guard.validate_url(
                    link, resolve_dns=False, require_network_policy=True
                )
            except BrowserNetworkError:
                continue
            snippet = f"[{source_name}] {desc_text}" if source_name and source_name not in desc_text else desc_text
            results.append(
                SearchResult(
                    title=title,
                    url=norm_url,
                    snippet=snippet[:360],
                    provider=self.name,
                    rank=idx,
                    published_at=pub_date,
                )
            )
            if len(results) >= max_results:
                break
        return results


class WikipediaSearchProvider:
    """Wikipedia MediaWiki API search fallback gated by BrowserNetworkGuard."""

    name = "wikipedia"
    SEARCH_URL = "https://en.wikipedia.org/w/api.php"

    def __init__(
        self,
        *,
        network_guard: Optional[BrowserNetworkGuard] = None,
        timeout_seconds: float = 10.0,
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ) -> None:
        self.network_guard = network_guard or BrowserNetworkGuard()
        self.timeout_seconds = timeout_seconds
        self._transport = transport

    async def search(self, query: str, *, max_results: int = 5) -> List[SearchResult]:
        safe_query = sanitize_search_query(query)
        target_url = (
            f"{self.SEARCH_URL}?action=query&list=search&srsearch={quote_plus(safe_query)}"
            f"&format=json&srlimit={max(1, min(int(max_results), 10))}"
        )
        self.network_guard.validate_url(target_url, resolve_dns=False, require_network_policy=True)

        client_kwargs: Dict[str, object] = {
            "follow_redirects": False,
            "timeout": self.timeout_seconds,
        }
        if self._transport is not None:
            client_kwargs["transport"] = self._transport

        async with httpx.AsyncClient(**client_kwargs) as client:
            resp = await client.get(
                target_url,
                headers={"User-Agent": "SundayResearch/1.0 (https://github.com/sunday-assistant; local-research)"},
            )
            resp.raise_for_status()
            data = resp.json()

        results: List[SearchResult] = []
        for idx, entry in enumerate((data.get("query") or {}).get("search") or [], start=1):
            title = str(entry.get("title") or "").strip()
            if not title:
                continue
            page_url = f"https://en.wikipedia.org/wiki/{quote(title.replace(' ', '_'))}"
            snippet = " ".join(BeautifulSoup(str(entry.get("snippet") or ""), "html.parser").get_text(" ", strip=True).split())
            results.append(
                SearchResult(
                    title=f"{title} - Wikipedia",
                    url=page_url,
                    snippet=snippet[:360],
                    provider=self.name,
                    rank=idx,
                )
            )
            if len(results) >= max_results:
                break
        return results


class HybridWebSearchProvider:
    """Multi-backend search provider: tries DuckDuckGo HTML, then Google News RSS, then Wikipedia."""

    name = "hybrid_web_search"

    def __init__(
        self,
        *,
        network_guard: Optional[BrowserNetworkGuard] = None,
        timeout_seconds: float = 12.0,
    ) -> None:
        self.network_guard = network_guard or BrowserNetworkGuard()
        self.ddg = DuckDuckGoHtmlSearchProvider(network_guard=self.network_guard, timeout_seconds=timeout_seconds)
        self.gnews = GoogleNewsRssSearchProvider(network_guard=self.network_guard, timeout_seconds=timeout_seconds)
        self.wiki = WikipediaSearchProvider(network_guard=self.network_guard, timeout_seconds=timeout_seconds)

    async def search(self, query: str, *, max_results: int = 5) -> List[SearchResult]:
        collected: List[SearchResult] = []
        seen_urls: set[str] = set()

        def _add(items: List[SearchResult]) -> None:
            for item in items:
                if item.url in seen_urls:
                    continue
                seen_urls.add(item.url)
                collected.append(item)
                if len(collected) >= max_results:
                    return

        for provider in (self.ddg, self.gnews):
            if len(collected) >= max_results:
                break
            try:
                res = await provider.search(query, max_results=max_results)
                _add(res)
            except ResearchSecurityError:
                raise
            except Exception:
                continue

        if not collected:
            try:
                _add(await self.wiki.search(query, max_results=max_results))
            except ResearchSecurityError:
                raise
            except Exception as exc:
                logger.debug("Ignored error in search: %s", exc)

        return collected[:max_results]


class SearchService:
    """Bounded, policy-enforcing search coordinator."""

    def __init__(
        self,
        provider: Optional[SearchProvider] = None,
        *,
        network_guard: Optional[BrowserNetworkGuard] = None,
    ) -> None:
        self.network_guard = network_guard or BrowserNetworkGuard()
        self.provider: SearchProvider = provider or HybridWebSearchProvider(
            network_guard=self.network_guard
        )

    async def execute_queries(
        self,
        queries: List[str],
        *,
        budget: Optional[ResearchBudget] = None,
        per_query_limit: int = 5,
    ) -> List[SearchResult]:
        active_budget = budget or ResearchBudget()
        deduped: Dict[str, SearchResult] = {}

        for raw_query in queries[: active_budget.max_queries]:
            safe_query = sanitize_search_query(raw_query)
            # Fail closed on OFFLINE LOCK / network policy for remote providers
            if not isinstance(self.provider, StaticSearchProvider):
                if self.network_guard.is_offline_locked():
                    raise ResearchSecurityError(
                        "OFFLINE LOCK blocks remote search provider queries"
                    )
            candidates = await self.provider.search(safe_query, max_results=per_query_limit)
            for item in candidates:
                # Never trust search engine returned URLs blindly; validate every candidate
                try:
                    norm_url, _ = self.network_guard.validate_url(
                        item.url,
                        resolve_dns=not isinstance(self.provider, StaticSearchProvider),
                        require_network_policy=not isinstance(self.provider, StaticSearchProvider),
                    )
                except BrowserNetworkError:
                    continue
                if norm_url not in deduped:
                    deduped[norm_url] = SearchResult(
                        title=item.title,
                        url=norm_url,
                        snippet=item.snippet,
                        provider=item.provider,
                        rank=item.rank,
                        published_at=item.published_at,
                    )
                if len(deduped) >= active_budget.max_sources:
                    return list(deduped.values())
        return list(deduped.values())
