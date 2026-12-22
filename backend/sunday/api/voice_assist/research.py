"""Real-time DuckDuckGo and Wikipedia research fetcher for voice_fast_assist."""
from __future__ import annotations

import asyncio
import logging
import re
import urllib.parse
from typing import Any, Dict, List

import httpx

logger = logging.getLogger("sunday.api.voice_assist.research")


async def fetch_realtime_research(topic: str) -> Dict[str, Any]:
    """Fetch bounded DuckDuckGo and Wikipedia extracts unless Offline Lock is active."""
    from sunday.browser.network_guard import BrowserNetworkGuard

    clean_topic = re.sub(r"\s+", " ", (topic or "").strip())
    if not clean_topic:
        return {"offline_locked": False, "sources": []}
    if BrowserNetworkGuard.is_offline_locked():
        return {"offline_locked": True, "sources": []}

    headers = {"User-Agent": "SundayAssistant/1.0 (https://github.com/sunday-local; desktop-voice-assistant)"}
    sources: List[Dict[str, str]] = []
    async with httpx.AsyncClient(timeout=5.0, headers=headers, follow_redirects=True) as client:
        ddg_task = client.get(
            "https://api.duckduckgo.com/",
            params={"q": clean_topic, "format": "json", "no_html": 1, "skip_disambig": 1},
        )
        wiki_task = client.get(
            "https://en.wikipedia.org/w/api.php",
            params={"action": "query", "list": "search", "srsearch": clean_topic, "srlimit": 2, "format": "json"},
        )
        ddg_resp, wiki_resp = await asyncio.gather(ddg_task, wiki_task, return_exceptions=True)

        if not isinstance(ddg_resp, Exception) and ddg_resp.status_code == 200:
            try:
                ddg_data = ddg_resp.json()
                abstract = str(ddg_data.get("AbstractText") or "").strip()
                if abstract:
                    sources.append({
                        "title": str(ddg_data.get("Heading") or clean_topic),
                        "source": str(ddg_data.get("AbstractSource") or "DuckDuckGo"),
                        "url": str(ddg_data.get("AbstractURL") or ""),
                        "summary": abstract[:1200],
                    })
                for item in (ddg_data.get("RelatedTopics") or [])[:3]:
                    if isinstance(item, dict) and item.get("Text"):
                        sources.append({
                            "title": clean_topic,
                            "source": "DuckDuckGo Related",
                            "url": str(item.get("FirstURL") or ""),
                            "summary": str(item.get("Text"))[:500],
                        })
                        if len(sources) >= 2:
                            break
            except (ValueError, KeyError, TypeError) as exc:
                logger.debug("DuckDuckGo JSON parse skipped: %s", exc)

        if not isinstance(wiki_resp, Exception) and wiki_resp.status_code == 200:
            try:
                hits = (wiki_resp.json().get("query") or {}).get("search") or []
                summary_tasks = []
                for h in hits[:2]:
                    t_name = str(h.get("title") or "").strip()
                    if t_name:
                        slug = urllib.parse.quote(t_name.replace(" ", "_"), safe="")
                        summary_tasks.append(client.get(f"https://en.wikipedia.org/api/rest_v1/page/summary/{slug}"))
                if summary_tasks:
                    sum_resps = await asyncio.gather(*summary_tasks, return_exceptions=True)
                    for sr in sum_resps:
                        if not isinstance(sr, Exception) and sr.status_code == 200:
                            sdata = sr.json()
                            extract = str(sdata.get("extract") or "").strip()
                            if extract:
                                page_url = str(((sdata.get("content_urls") or {}).get("desktop") or {}).get("page") or "")
                                sources.append({
                                    "title": str(sdata.get("title") or clean_topic),
                                    "source": "Wikipedia",
                                    "url": page_url,
                                    "summary": extract[:1400],
                                })
            except (ValueError, KeyError, TypeError) as exc:
                logger.debug("Wikipedia summary parse skipped: %s", exc)

    deduped: List[Dict[str, str]] = []
    seen_keys: set[str] = set()
    for src in sources:
        key = (src.get("url") or src.get("title") or "").strip().lower()
        if key and key in seen_keys:
            continue
        if key:
            seen_keys.add(key)
        deduped.append(src)
        if len(deduped) >= 4:
            break

    return {"offline_locked": False, "sources": deduped}
