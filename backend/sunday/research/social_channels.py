"""Cloud-native GitHub & Reddit channel adapters (Agent-Reach style).

Provides structured search/read access to GitHub (via api.github.com) and
Reddit (via Arctic Shift public JSON API, which works cleanly from cloud VMs),
all gated through CentralizedNetworkPolicy so Offline Lock strictly blocks egress.
"""

from __future__ import annotations

import logging
import os
import re
from typing import Any, Dict, List, Optional
from urllib.parse import quote, urlparse

import httpx

from sunday.core.network_policy import network_policy

logger = logging.getLogger("sunday.research.social")

_GITHUB_API_BASE = "https://api.github.com"
_ARCTIC_SHIFT_BASE = "https://arctic-shift.photon-reddit.com/api"
_DEFAULT_TIMEOUT = 15.0

_GITHUB_URL_RE = re.compile(
    r"^https?://(?:www\.)?github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)(?:/(.*))?$",
    re.IGNORECASE,
)
_REDDIT_POST_URL_RE = re.compile(
    r"^https?://(?:www\.|old\.|new\.|m\.)?reddit\.com/r/([A-Za-z0-9_]+)/comments/([a-z0-9]+)(?:/.*)?$",
    re.IGNORECASE,
)
_REDDIT_SUB_URL_RE = re.compile(
    r"^https?://(?:www\.|old\.|new\.|m\.)?reddit\.com/r/([A-Za-z0-9_]+)/?(?:\?.*)?$",
    re.IGNORECASE,
)
_SUBREDDIT_MENTION_RE = re.compile(r"(?<![A-Za-z0-9_/])r/([A-Za-z0-9_]{2,30})\b")
_GH_SEARCH_RE = re.compile(
    r"(?:search\s+github(?:\s+for)?|github\s+search(?:\s+for)?)\s+([^\n?!.]{2,140})",
    re.IGNORECASE,
)
_REDDIT_SEARCH_RE = re.compile(
    r"(?:search\s+reddit(?:\s+for)?|reddit\s+search(?:\s+for)?)\s+([^\n?!.]{2,140})",
    re.IGNORECASE,
)


def _check_egress(url: str) -> None:
    """Enforce CentralizedNetworkPolicy and SSRF checks (Offline Lock blocks all external egress)."""
    from sunday.browser.network_guard import BrowserNetworkGuard

    network_policy.validate_outbound_call(url, component="browser")
    BrowserNetworkGuard().validate_url(url, resolve_dns=False, require_network_policy=True)


def _github_headers(*, raw: bool = False) -> Dict[str, str]:
    headers = {
        "User-Agent": "Sunday-Agent/1.0",
        "Accept": "application/vnd.github.raw+json" if raw else "application/vnd.github+json",
    }
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _reddit_headers() -> Dict[str, str]:
    return {
        "User-Agent": "Sunday-Agent/1.0 (personal assistant)",
        "Accept": "application/json",
    }


async def _http_get_json(
    url: str,
    *,
    headers: Dict[str, str],
    params: Optional[Dict[str, Any]] = None,
    retry_422_429: bool = False,
) -> Any:
    import asyncio as _asyncio
    from urllib.parse import urljoin, urlparse

    current_url = url
    current_params = params
    current_headers = dict(headers)
    origin_host = (urlparse(url).hostname or "").lower()
    async with httpx.AsyncClient(timeout=_DEFAULT_TIMEOUT, follow_redirects=False) as client:
        for _hop in range(5):
            _check_egress(current_url)
            for attempt in range(2 if retry_422_429 else 1):
                resp = await client.get(current_url, headers=current_headers, params=current_params)
                if retry_422_429 and attempt == 0 and resp.status_code in {422, 429}:
                    await _asyncio.sleep(0.9)
                    continue
                if 300 <= resp.status_code < 400 and resp.headers.get("Location"):
                    next_url = urljoin(current_url, resp.headers["Location"])
                    if (urlparse(next_url).hostname or "").lower() != origin_host:
                        current_headers = {k: v for k, v in current_headers.items() if k.lower() != "authorization"}
                    current_url = next_url
                    current_params = None
                    break
                resp.raise_for_status()
                return resp.json()
            else:
                continue
            continue
    raise RuntimeError(f"Too many redirects fetching '{url}'")


async def _http_get_text(url: str, *, headers: Dict[str, str], params: Optional[Dict[str, Any]] = None) -> str:
    from urllib.parse import urljoin, urlparse

    current_url = url
    current_params = params
    current_headers = dict(headers)
    origin_host = (urlparse(url).hostname or "").lower()
    async with httpx.AsyncClient(timeout=_DEFAULT_TIMEOUT, follow_redirects=False) as client:
        for _hop in range(5):
            _check_egress(current_url)
            resp = await client.get(current_url, headers=current_headers, params=current_params)
            if 300 <= resp.status_code < 400 and resp.headers.get("Location"):
                next_url = urljoin(current_url, resp.headers["Location"])
                if (urlparse(next_url).hostname or "").lower() != origin_host:
                    current_headers = {k: v for k, v in current_headers.items() if k.lower() != "authorization"}
                current_url = next_url
                current_params = None
                continue
            resp.raise_for_status()
            return resp.text
    raise RuntimeError(f"Too many redirects fetching '{url}'")


async def github_search(query: str, *, kind: str = "repositories", limit: int = 6) -> Dict[str, Any]:
    """Search GitHub repositories or issues via GitHub REST API."""
    clean_query = (query or "").strip()
    if len(clean_query) < 2:
        raise ValueError("query must be at least 2 characters")
    clean_kind = (kind or "repositories").strip().lower()
    if clean_kind not in {"repositories", "issues"}:
        raise ValueError("kind must be 'repositories' or 'issues'")
    bounded_limit = max(1, min(int(limit), 15))

    url = f"{_GITHUB_API_BASE}/search/{clean_kind}"
    data = await _http_get_json(
        url,
        headers=_github_headers(),
        params={"q": clean_query, "per_page": bounded_limit},
    )
    raw_items = data.get("items") or []
    items: List[Dict[str, Any]] = []
    lines: List[str] = [f"### GitHub {clean_kind} search: `{clean_query}` ({data.get('total_count', len(raw_items))} total)"]

    for item in raw_items[:bounded_limit]:
        if clean_kind == "repositories":
            lic_obj = item.get("license") or {}
            lic_name = (lic_obj.get("spdx_id") or lic_obj.get("name") or "Unknown") if isinstance(lic_obj, dict) else "Unknown"
            entry = {
                "full_name": item.get("full_name") or "",
                "url": item.get("html_url") or "",
                "description": (item.get("description") or "").strip(),
                "stars": int(item.get("stargazers_count") or 0),
                "open_issues": int(item.get("open_issues_count") or 0),
                "license": lic_name,
                "language": item.get("language") or "",
                "pushed_at": item.get("pushed_at") or "",
                "updated_at": item.get("updated_at") or "",
            }
            lines.append(
                f"- **{entry['full_name']}** ({entry['stars']} stars, {entry['open_issues']} open issues, "
                f"license: {entry['license']}, pushed: {entry['pushed_at'] or entry['updated_at']}, "
                f"{entry['language'] or 'n/a'}) — {entry['url']}\n"
                f"  {entry['description'][:220]}"
            )
        else:
            entry = {
                "title": item.get("title") or "",
                "url": item.get("html_url") or "",
                "state": item.get("state") or "",
                "comments": int(item.get("comments") or 0),
                "updated_at": item.get("updated_at") or "",
                "body_preview": ((item.get("body") or "").strip())[:240],
            }
            lines.append(
                f"- [{entry['state']}] **{entry['title']}** ({entry['comments']} comments) — {entry['url']}\n"
                f"  {entry['body_preview']}"
            )
        items.append(entry)

    return {
        "kind": clean_kind,
        "query": clean_query,
        "total_count": int(data.get("total_count") or len(items)),
        "items": items,
        "markdown": "\n".join(lines),
    }


def _parse_github_target(target: str, explicit_path: Optional[str] = None) -> Dict[str, Any]:
    clean = (target or "").strip().rstrip("/")
    if not clean:
        raise ValueError("GitHub target (owner/repo or URL) is required")

    rest = ""
    m = _GITHUB_URL_RE.match(clean)
    if m:
        owner, repo, rest = m.group(1), m.group(2), (m.group(3) or "").strip("/")
    elif "/" in clean and not clean.startswith("http"):
        parts = [p for p in clean.split("/") if p]
        if len(parts) < 2:
            raise ValueError(f"Invalid GitHub target '{target}'")
        owner, repo = parts[0], parts[1]
        rest = "/".join(parts[2:])
    else:
        raise ValueError(f"Invalid GitHub target '{target}'")

    if repo.endswith(".git"):
        repo = repo[:-4]

    if explicit_path and explicit_path.strip():
        return {"type": "file", "owner": owner, "repo": repo, "path": explicit_path.strip().lstrip("/"), "ref": None}

    if rest:
        issue_m = re.match(r"^(?:issues|pull)/(\d+)$", rest, re.IGNORECASE)
        if issue_m:
            return {"type": "issue", "owner": owner, "repo": repo, "number": int(issue_m.group(1))}
        blob_m = re.match(r"^(?:blob|raw)/([^/]+)/(.+)$", rest, re.IGNORECASE)
        if blob_m:
            return {"type": "file", "owner": owner, "repo": repo, "ref": blob_m.group(1), "path": blob_m.group(2)}

    return {"type": "repo", "owner": owner, "repo": repo}


async def github_read(target: str, *, path: Optional[str] = None, max_chars: int = 6000) -> Dict[str, Any]:
    """Read a GitHub repository (metadata + README), file, issue, or pull request."""
    parsed = _parse_github_target(target, explicit_path=path)
    owner, repo = parsed["owner"], parsed["repo"]
    bounded_chars = max(500, min(int(max_chars), 16000))
    kind = parsed["type"]

    if kind == "file":
        file_path = parsed["path"]
        url = f"{_GITHUB_API_BASE}/repos/{quote(owner)}/{quote(repo)}/contents/{quote(file_path, safe='/')}"
        params = {"ref": parsed["ref"]} if parsed.get("ref") else None
        raw_text = await _http_get_text(url, headers=_github_headers(raw=True), params=params)
        clipped = raw_text[:bounded_chars]
        return {
            "kind": "file",
            "owner": owner,
            "repo": repo,
            "path": file_path,
            "url": f"https://github.com/{owner}/{repo}/blob/{parsed.get('ref') or 'HEAD'}/{file_path}",
            "content": clipped,
            "markdown": f"### GitHub File `{owner}/{repo}/{file_path}`\n\n```\n{clipped}\n```",
        }

    if kind == "issue":
        num = parsed["number"]
        issue_url = f"{_GITHUB_API_BASE}/repos/{quote(owner)}/{quote(repo)}/issues/{num}"
        issue = await _http_get_json(issue_url, headers=_github_headers())
        comments: List[Dict[str, Any]] = []
        try:
            raw_comments = await _http_get_json(
                f"{issue_url}/comments", headers=_github_headers(), params={"per_page": 8}
            )
            if isinstance(raw_comments, list):
                comments = raw_comments
        except Exception as exc:
            logger.debug("Ignored error in github_read: %s", exc)

        lines = [
            f"### GitHub #{num}: {issue.get('title', '')}",
            f"- Repo: `{owner}/{repo}` | State: `{issue.get('state', '')}` | Author: `{(issue.get('user') or {}).get('login', '')}`",
            f"- URL: {issue.get('html_url', '')}",
            "",
            (issue.get("body") or "").strip()[: bounded_chars // 2],
        ]
        if comments:
            lines.append("\n#### Comments")
            for c in comments[:8]:
                author = (c.get("user") or {}).get("login", "unknown")
                body = (c.get("body") or "").strip().replace("\n", " ")[:400]
                lines.append(f"- **@{author}**: {body}")
        md = "\n".join(lines)[:bounded_chars]
        return {
            "kind": "issue",
            "owner": owner,
            "repo": repo,
            "number": num,
            "title": issue.get("title") or "",
            "state": issue.get("state") or "",
            "url": issue.get("html_url") or "",
            "markdown": md,
        }

    # Repo metadata + README
    meta = await _http_get_json(f"{_GITHUB_API_BASE}/repos/{quote(owner)}/{quote(repo)}", headers=_github_headers())
    readme_text = ""
    try:
        readme_text = await _http_get_text(
            f"{_GITHUB_API_BASE}/repos/{quote(owner)}/{quote(repo)}/readme",
            headers=_github_headers(raw=True),
        )
    except Exception:
        readme_text = ""

    lic_obj = meta.get("license") or {}
    lic_name = (lic_obj.get("spdx_id") or lic_obj.get("name") or "Unknown") if isinstance(lic_obj, dict) else "Unknown"
    open_issues_val = int(meta.get("open_issues_count") or 0)
    pushed_at_val = meta.get("pushed_at") or meta.get("updated_at") or ""

    header_md = "\n".join(
        [
            f"### GitHub Repository `{meta.get('full_name', f'{owner}/{repo}')}`",
            f"- URL: {meta.get('html_url', f'https://github.com/{owner}/{repo}')}",
            f"- Stars: {meta.get('stargazers_count', 0)} | Forks: {meta.get('forks_count', 0)} | Open Issues: {open_issues_val} | License: {lic_name} | Language: {meta.get('language') or 'n/a'}",
            f"- Description: {(meta.get('description') or '').strip()}",
            f"- Last Commit (pushed_at): {pushed_at_val}",
        ]
    )
    remaining = max(400, bounded_chars - len(header_md) - 32)
    readme_clipped = readme_text.strip()[:remaining]
    md = f"{header_md}\n\n#### README\n{readme_clipped}" if readme_clipped else header_md
    return {
        "kind": "repo",
        "owner": owner,
        "repo": repo,
        "full_name": meta.get("full_name") or f"{owner}/{repo}",
        "url": meta.get("html_url") or f"https://github.com/{owner}/{repo}",
        "description": (meta.get("description") or "").strip(),
        "stars": int(meta.get("stargazers_count") or 0),
        "forks": int(meta.get("forks_count") or 0),
        "open_issues": open_issues_val,
        "license": lic_name,
        "pushed_at": pushed_at_val,
        "language": meta.get("language") or "",
        "markdown": md[:bounded_chars],
    }


def _normalize_subreddit(raw: Optional[str]) -> Optional[str]:
    if not raw:
        return None
    sub = raw.strip().lstrip("/")
    if sub.lower().startswith("r/"):
        sub = sub[2:]
    sub = sub.strip("/")
    return sub or None


async def reddit_search(
    *,
    subreddit: Optional[str] = None,
    query: Optional[str] = None,
    limit: int = 8,
) -> Dict[str, Any]:
    """Search Reddit posts by subreddit and/or title keywords via Arctic Shift."""
    sub = _normalize_subreddit(subreddit)
    q = (query or "").strip() or None
    if not sub and not q:
        raise ValueError("Provide at least one of 'subreddit' or 'query'")
    bounded_limit = max(1, min(int(limit), 20))

    raw_posts: List[Dict[str, Any]] = []
    search_url = f"{_ARCTIC_SHIFT_BASE}/posts/search"
    params: Dict[str, Any] = {"limit": bounded_limit, "sort": "desc", "after": "30d"}
    if sub:
        params["subreddit"] = sub
    if q:
        params["title"] = q

    try:
        res = await _http_get_json(search_url, headers=_reddit_headers(), params=params, retry_422_429=True)
        raw_posts = res.get("data") or []
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 422 and sub and q:
            logger.debug("Arctic Shift filtered query timed out for r/%s; falling back to local keyword filter", sub)
            raw_posts = []
        else:
            raise

    # Local fallback if subreddit + query timed out or returned empty
    if sub and q and not raw_posts:
        fb = await _http_get_json(
            search_url,
            headers=_reddit_headers(),
            params={"subreddit": sub, "limit": 25, "sort": "desc", "after": "30d"},
            retry_422_429=True,
        )
        candidates = fb.get("data") or []
        tokens = [t.lower() for t in re.findall(r"[A-Za-z0-9_+-]{2,}", q)]
        raw_posts = [
            p
            for p in candidates
            if all(t in f"{p.get('title', '')} {p.get('selftext', '')}".lower() for t in tokens[:3])
        ][:bounded_limit]
        if not raw_posts:
            raw_posts = candidates[:bounded_limit]

    posts: List[Dict[str, Any]] = []
    title_label = f"r/{sub}" if sub else "Reddit"
    if q:
        title_label += f" query=`{q}`"
    lines = [f"### {title_label} (latest {min(len(raw_posts), bounded_limit)} posts)"]

    for p in raw_posts[:bounded_limit]:
        pid = str(p.get("id") or "")
        psub = str(p.get("subreddit") or sub or "")
        permalink = p.get("permalink") or (f"/r/{psub}/comments/{pid}/" if psub and pid else "")
        full_permalink = f"https://www.reddit.com{permalink}" if permalink.startswith("/") else permalink
        preview = (p.get("selftext") or "").strip().replace("\n", " ")[:220]
        entry = {
            "id": pid,
            "subreddit": psub,
            "title": (p.get("title") or "").strip(),
            "author": p.get("author") or "[deleted]",
            "score": int(p.get("score") or 0),
            "num_comments": int(p.get("num_comments") or 0),
            "created_utc": p.get("created_utc"),
            "url": p.get("url") or full_permalink,
            "permalink": full_permalink,
            "selftext_preview": preview,
        }
        posts.append(entry)
        lines.append(
            f"- **{entry['title']}** (r/{psub}, {entry['score']} pts, {entry['num_comments']} comments) — {full_permalink}"
            + (f"\n  {preview}" if preview else "")
        )

    return {
        "subreddit": sub,
        "query": q,
        "count": len(posts),
        "posts": posts,
        "markdown": "\n".join(lines),
    }


def _extract_reddit_post_id(target: str) -> str:
    clean = (target or "").strip()
    if not clean:
        raise ValueError("Reddit post URL or ID is required")
    m = _REDDIT_POST_URL_RE.match(clean)
    if m:
        return m.group(2)
    bare = re.sub(r"^t3_", "", clean, flags=re.IGNORECASE)
    if re.fullmatch(r"[a-z0-9]{4,12}", bare, re.IGNORECASE):
        return bare.lower()
    raise ValueError(f"Could not extract Reddit post ID from '{target}'")


async def reddit_thread(target: str, *, max_comments: int = 12, max_chars: int = 6000) -> Dict[str, Any]:
    """Read a Reddit post and its top comments via Arctic Shift."""
    post_id = _extract_reddit_post_id(target)
    bounded_comments = max(1, min(int(max_comments), 25))
    bounded_chars = max(500, min(int(max_chars), 16000))

    post_res = await _http_get_json(
        f"{_ARCTIC_SHIFT_BASE}/posts/ids",
        headers=_reddit_headers(),
        params={"ids": post_id},
        retry_422_429=True,
    )
    post_list = post_res.get("data") or []
    post = post_list[0] if post_list else {}

    comments_res = await _http_get_json(
        f"{_ARCTIC_SHIFT_BASE}/comments/search",
        headers=_reddit_headers(),
        params={"link_id": f"t3_{post_id}", "limit": bounded_comments, "sort": "desc"},
        retry_422_429=True,
    )
    raw_comments = comments_res.get("data") or []

    sub = post.get("subreddit") or ""
    permalink = post.get("permalink") or (f"/r/{sub}/comments/{post_id}/" if sub else "")
    full_permalink = f"https://www.reddit.com{permalink}" if permalink.startswith("/") else permalink

    comments: List[Dict[str, Any]] = []
    lines = [
        f"### Reddit Thread: {(post.get('title') or post_id).strip()}",
        f"- Subreddit: `r/{sub or 'unknown'}` | Author: `u/{post.get('author') or '[deleted]'}` | Score: {post.get('score', 0)}",
        f"- URL: {full_permalink}",
        "",
        (post.get("selftext") or post.get("url") or "").strip()[: bounded_chars // 2],
        "",
        "#### Comments",
    ]
    for c in raw_comments[:bounded_comments]:
        body = (c.get("body") or "").strip()
        if not body or body in {"[deleted]", "[removed]"}:
            continue
        author = c.get("author") or "[deleted]"
        score = int(c.get("score") or 0)
        comments.append({"id": c.get("id"), "author": author, "score": score, "body": body[:600]})
        lines.append(f"- **u/{author}** ({score} pts): {body.replace(chr(10), ' ')[:450]}")

    return {
        "id": post_id,
        "subreddit": sub,
        "title": (post.get("title") or "").strip(),
        "author": post.get("author") or "[deleted]",
        "score": int(post.get("score") or 0),
        "url": full_permalink,
        "comments": comments,
        "markdown": "\n".join(lines)[:bounded_chars],
    }


def is_social_channel_url(url: str) -> bool:
    """Return True if URL belongs to GitHub or Reddit and is handled natively."""
    host = (urlparse(url).hostname or "").lower()
    return host in {"github.com", "www.github.com"} or host.endswith("reddit.com")


async def extract_social_context_for_chat(message: str, *, offline_lock: str) -> List[Dict[str, str]]:
    """Extract live GitHub & Reddit context for Sunday Chat when referenced in user prompt."""
    if (offline_lock or "").lower() == "locked":
        return []
    text = (message or "").strip()
    if not text:
        return []

    docs: List[Dict[str, str]] = []
    seen: set[str] = set()
    urls = re.findall(r"https?://[^\s'\"<>]+", text, flags=re.IGNORECASE)

    for raw_url in urls:
        clean_url = raw_url.rstrip(".,;:)]}")
        if not clean_url or clean_url in seen or not is_social_channel_url(clean_url):
            continue
        seen.add(clean_url)
        try:
            host = (urlparse(clean_url).hostname or "").lower()
            if "github.com" in host:
                res = await github_read(clean_url, max_chars=5500)
                docs.append({"url": clean_url, "content": res["markdown"]})
            elif _REDDIT_POST_URL_RE.match(clean_url):
                res = await reddit_thread(clean_url, max_comments=10, max_chars=5500)
                docs.append({"url": clean_url, "content": res["markdown"]})
            else:
                m_sub = _REDDIT_SUB_URL_RE.match(clean_url)
                if m_sub:
                    res = await reddit_search(subreddit=m_sub.group(1), limit=6)
                    docs.append({"url": clean_url, "content": res["markdown"]})
        except Exception as exc:
            logger.debug("Social URL extraction skipped for '%s': %s", clean_url, exc)
        if len(docs) >= 2:
            return docs

    if len(docs) < 2:
        for m_sub in _SUBREDDIT_MENTION_RE.finditer(text):
            sub = m_sub.group(1)
            key = f"reddit:r/{sub.lower()}"
            if key in seen or any(f"/r/{sub.lower()}" in u.lower() for u in seen):
                continue
            seen.add(key)
            try:
                res = await reddit_search(subreddit=sub, limit=6)
                docs.append({"url": f"https://www.reddit.com/r/{sub}/", "content": res["markdown"]})
            except Exception as exc:
                logger.debug("Subreddit extraction skipped for r/%s: %s", sub, exc)
            if len(docs) >= 2:
                return docs

    if len(docs) < 2:
        m_gh = _GH_SEARCH_RE.search(text)
        if m_gh:
            q = m_gh.group(1).strip()
            try:
                res = await github_search(q, limit=5)
                docs.append({"url": f"https://github.com/search?q={quote(q)}", "content": res["markdown"]})
            except Exception as exc:
                logger.debug("GitHub search chat context skipped for '%s': %s", q, exc)

    if len(docs) < 2:
        m_rd = _REDDIT_SEARCH_RE.search(text)
        if m_rd:
            q = m_rd.group(1).strip()
            try:
                res = await reddit_search(query=q, limit=5)
                docs.append({"url": f"https://www.reddit.com/search/?q={quote(q)}", "content": res["markdown"]})
            except Exception as exc:
                logger.debug("Reddit search chat context skipped for '%s': %s", q, exc)

    return docs[:2]
