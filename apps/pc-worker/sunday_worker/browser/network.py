"""Playwright network route interception enforcing BrowserNetworkGuard and OFFLINE LOCK."""

from __future__ import annotations

from typing import Any, Callable, List
from urllib.parse import urljoin

from sunday.browser.network_guard import BrowserNetworkError, BrowserNetworkGuard


def attach_network_guard(
    context: Any,
    guard_provider: Callable[[], BrowserNetworkGuard],
    *,
    blocked_log: List[dict[str, str]] | None = None,
) -> None:
    """Attach a Playwright route handler enforcing SSRF, domain, redirect, and OFFLINE LOCK policy on all requests."""

    def _log_block(url: str, exc: BrowserNetworkError) -> None:
        if blocked_log is not None:
            blocked_log.append(
                {
                    "url": url[:512],
                    "code": exc.detail.code,
                    "reason": exc.detail.message,
                }
            )

    def _on_route(route: Any, request: Any) -> None:
        url = str(getattr(request, "url", "") or "")
        # Allow internal Playwright blank subresources only for about:blank; block data:/javascript: navigations
        if url == "about:blank":
            route.continue_()
            return
        guard = guard_provider()
        try:
            guard.validate_url(url, resolve_dns=True, require_network_policy=True)
        except BrowserNetworkError as exc:
            _log_block(url, exc)
            route.abort("blockedbyclient")
            return

        if url.lower().startswith(("http://", "https://")):
            try:
                resp = route.fetch(max_redirects=0)
            except Exception:
                route.abort("failed")
                return
            if resp.status in {301, 302, 303, 307, 308}:
                loc = (resp.headers or {}).get("location")
                if loc:
                    target_url = urljoin(url, str(loc))
                    try:
                        guard.validate_url(target_url, resolve_dns=True, require_network_policy=True)
                    except BrowserNetworkError as exc:
                        _log_block(target_url, exc)
                        route.abort("blockedbyclient")
                        return
            try:
                route.fulfill(response=resp)
            except Exception:
                # Ignore Playwright disposed-response race when a tab navigates away mid-fetch.
                pass
            return

        route.continue_()

    context.route("**/*", _on_route)
