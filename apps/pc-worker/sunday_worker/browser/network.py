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
    network_log: List[dict[str, Any]] | None = None,
) -> None:
    """Attach a Playwright route handler enforcing SSRF, domain, redirect, and OFFLINE LOCK policy on all requests."""

    def _log_net(url: str, method: str, status: int | None, blocked: bool = False) -> None:
        if network_log is not None:
            network_log.append({
                "url": url[:512],
                "method": method,
                "status": status,
                "blocked": blocked,
            })
            if len(network_log) > 200:
                del network_log[:-200]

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
        method = str(getattr(request, "method", "GET") or "GET")
        # Allow internal Playwright blank subresources only for about:blank; block data:/javascript: navigations
        if url == "about:blank":
            route.continue_()
            return
        guard = guard_provider()
        try:
            guard.validate_url(url, resolve_dns=True, require_network_policy=True)
        except BrowserNetworkError as exc:
            _log_block(url, exc)
            _log_net(url, method, None, blocked=True)
            route.abort("blockedbyclient")
            return

        if url.lower().startswith(("http://", "https://")):
            try:
                resp = route.fetch(max_redirects=0)
            except Exception:
                _log_net(url, method, 0, blocked=False)
                route.abort("failed")
                return
            _log_net(url, method, int(getattr(resp, "status", 0) or 0), blocked=False)
            if resp.status in {301, 302, 303, 307, 308}:
                loc = (resp.headers or {}).get("location")
                if loc:
                    target_url = urljoin(url, str(loc))
                    try:
                        guard.validate_url(target_url, resolve_dns=True, require_network_policy=True)
                    except BrowserNetworkError as exc:
                        _log_block(target_url, exc)
                        _log_net(target_url, method, None, blocked=True)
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
