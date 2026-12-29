"""SSRF, DNS-rebinding, domain policy, and OFFLINE LOCK network guard for Phase 4 Browser."""

from __future__ import annotations

import ipaddress
import os
from pathlib import Path
import re
import socket
from typing import Callable, Iterable, List, Optional, Sequence, Set, Tuple
from urllib.parse import urlparse

from sunday.core.network_policy import NetworkEgressBlockedError, network_policy
from sunday.files.path_safety import PathSafetyError, PathSafetyGuard
from sunday.tools.contracts import ToolError

BLOCKED_METADATA_HOSTS: Set[str] = {
    "metadata.google.internal",
    "metadata.goog",
    "metadata",
    "instance-data",
    "169.254.169.254",
    "169.254.170.2",
    "fd00:ec2::254",
}

FORBIDDEN_URL_SCHEMES: Set[str] = {
    "javascript",
    "data",
    "vbscript",
    "ftp",
    "ftps",
    "chrome",
    "chrome-extension",
    "edge",
    "about",
    "blob",
    "filesystem",
    "view-source",
}

DNSResolverFn = Callable[[str, int], List[str]]


def default_dns_resolver(hostname: str, port: int = 80) -> List[str]:
    """Resolve hostname to unique IP address strings."""
    ips: List[str] = []
    infos = socket.getaddrinfo(hostname, port or None, proto=socket.IPPROTO_TCP)
    for _fam, _type, _proto, _canon, sockaddr in infos:
        ip = str(sockaddr[0]).split("%", 1)[0]
        if ip not in ips:
            ips.append(ip)
    return ips


def _is_forbidden_ip(ip_str: str) -> Optional[str]:
    """Return block reason if IP is loopback, private, link-local, CGNAT, multicast, or reserved."""
    try:
        ip = ipaddress.ip_address(ip_str.split("%", 1)[0])
    except ValueError:
        return f"invalid IP address '{ip_str}'"

    if ip.is_loopback:
        return "loopback address blocked"
    if ip.is_private:
        return "private network address blocked"
    if ip.is_link_local:
        return "link-local / cloud metadata address blocked"
    if ip.is_multicast:
        return "multicast address blocked"
    if ip.is_reserved:
        return "reserved address blocked"
    if ip.is_unspecified:
        return "unspecified address blocked"
    if isinstance(ip, ipaddress.IPv4Address) and ip in ipaddress.ip_network("100.64.0.0/10"):
        return "carrier-grade NAT address blocked"
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return _is_forbidden_ip(str(ip.ipv4_mapped))
    return None


def _host_matches_domain_allowlist(hostname: str, allowed_domains: Sequence[str]) -> bool:
    host = hostname.strip().lower().rstrip(".")
    for raw in allowed_domains:
        dom = raw.strip().lower().lstrip(".").rstrip(".")
        if not dom:
            continue
        if host == dom or host.endswith(f".{dom}"):
            return True
    return False


_PLACEHOLDER_URL_RE = re.compile(r"<[^>]{1,80}>|%3C[^%]{1,80}%3E|\{\{[^}]+\}\}", re.IGNORECASE)


class BrowserNetworkError(ToolError):
    """Structured error raised when a browser navigation/request violates SSRF or OFFLINE LOCK policy."""


class BrowserNetworkGuard:
    """Validates URL schemes, domains, DNS resolutions, redirect chains, and OFFLINE LOCK."""

    def __init__(
        self,
        *,
        allowed_domains: Optional[Sequence[str]] = None,
        allowed_internal_hosts: Optional[Sequence[str]] = None,
        allow_local_files: bool = False,
        approved_roots: Optional[Sequence[str | Path]] = None,
        dns_resolver: Optional[DNSResolverFn] = None,
    ) -> None:
        self.allowed_domains: List[str] = [d.strip().lower() for d in (allowed_domains or []) if d.strip()]
        self.allowed_internal_hosts: Set[str] = {
            h.strip().lower() for h in (allowed_internal_hosts or []) if h.strip()
        }
        self.allow_local_files = allow_local_files
        self.approved_roots: List[str] = [str(r) for r in (approved_roots or []) if str(r).strip()]
        self.dns_resolver: DNSResolverFn = dns_resolver or default_dns_resolver

    @staticmethod
    def is_offline_locked() -> bool:
        try:
            state = network_policy.state_store.load()
            if state.offline_lock.value == "locked":
                return True
        except Exception:
            return True
        return os.environ.get("SUNDAY_OFFLINE_LOCK", "").lower() in {"1", "true", "on"}

    @staticmethod
    def file_url_to_path(url: str) -> Path:
        parsed = urlparse(url)
        raw_path = parsed.path or ""
        if parsed.netloc and parsed.netloc.lower() not in {"", "localhost"}:
            raise BrowserNetworkError(
                "ssrf_blocked",
                f"Remote UNC/host file URL '{parsed.netloc}' is forbidden",
            )
        if len(raw_path) >= 3 and raw_path[0] == "/" and raw_path[2] == ":":
            raw_path = raw_path[1:]
        elif not raw_path and parsed.netloc:
            raw_path = parsed.netloc
        from urllib.request import url2pathname

        if raw_path and not Path(raw_path).is_absolute() and ":" not in raw_path:
            return Path(raw_path)
        return Path(url2pathname(raw_path))

    def validate_url(
        self,
        url: str,
        *,
        resolve_dns: bool = True,
        require_network_policy: bool = True,
    ) -> Tuple[str, List[str]]:
        """Validate a URL against scheme, OFFLINE LOCK, domain allowlist, and SSRF/DNS rules.

        Returns `(normalized_url, resolved_ips)`.
        """
        raw = (url or "").strip()
        if not raw:
            raise BrowserNetworkError("validation_error", "Browser URL cannot be empty")
        if _PLACEHOLDER_URL_RE.search(raw):
            raise BrowserNetworkError(
                "validation_error",
                f"URL contains unexpanded placeholder token: '{raw[:200]}'",
                details={"url": raw[:256]},
            )
        if any(ord(ch) < 32 for ch in raw):
            raise BrowserNetworkError("validation_error", "Browser URL contains control characters")
        if raw.lower() == "about:blank":
            return "about:blank", []

        parsed = urlparse(raw)
        scheme = (parsed.scheme or "").lower()

        if scheme in FORBIDDEN_URL_SCHEMES or scheme not in {"http", "https", "file"}:
            raise BrowserNetworkError(
                "ssrf_blocked",
                f"URL scheme '{scheme or 'missing'}' is forbidden in Sunday browser",
                details={"url": raw[:256], "scheme": scheme},
            )

        if scheme == "file":
            if not self.allow_local_files:
                raise BrowserNetworkError(
                    "permission_denied",
                    "Local file:// navigation is disabled unless explicitly authorized",
                    details={"url": raw[:256]},
                )
            if not self.approved_roots:
                raise BrowserNetworkError(
                    "permission_denied",
                    "file:// navigation requires explicit approved_roots scope",
                )
            target_path = self.file_url_to_path(raw)
            guard = PathSafetyGuard(self.approved_roots)
            try:
                resolved = guard.resolve_and_validate(target_path, must_exist=True)
            except PathSafetyError as exc:
                raise BrowserNetworkError("permission_denied", exc.detail.message) from exc
            return resolved.as_uri(), []

        hostname = (parsed.hostname or "").strip().lower().rstrip(".")
        if not hostname:
            raise BrowserNetworkError("validation_error", f"URL '{raw}' is missing a valid hostname")

        if self.allowed_domains and not _host_matches_domain_allowlist(hostname, self.allowed_domains):
            raise BrowserNetworkError(
                "domain_blocked",
                f"Hostname '{hostname}' is outside allowed_domains policy {self.allowed_domains}",
                details={"hostname": hostname, "allowed_domains": self.allowed_domains},
            )

        is_explicit_internal = hostname in self.allowed_internal_hosts

        # Metadata endpoints are ALWAYS blocked unconditionally regardless of allowed_internal_hosts
        if hostname in BLOCKED_METADATA_HOSTS:
            raise BrowserNetworkError(
                "ssrf_blocked",
                f"Access to cloud metadata/internal host '{hostname}' is blocked",
                details={"hostname": hostname},
            )

        if require_network_policy:
            if self.is_offline_locked() and not (is_explicit_internal and network_policy.is_loopback(hostname)):
                raise BrowserNetworkError(
                    "offline_lock_blocked",
                    f"OFFLINE LOCK blocks browser navigation to '{hostname}'",
                    details={"hostname": hostname},
                )
            if not is_explicit_internal:
                try:
                    network_policy.validate_outbound_call(raw, component="browser")
                except NetworkEgressBlockedError as exc:
                    code = "offline_lock_blocked" if exc.reason == "OFFLINE_LOCK" else "mode_blocked"
                    raise BrowserNetworkError(code, str(exc), details={"hostname": hostname}) from exc

        try:
            literal_ip = ipaddress.ip_address(hostname.strip("[]"))
        except ValueError:
            literal_ip = None
            # Catch non-standard IPv4 notations (decimal 2130706433, shorthand 127.1, hex 0x7f000001, octal 0177.0.0.1)
            if hostname.isdigit():
                try:
                    literal_ip = ipaddress.IPv4Address(int(hostname))
                except ValueError:
                    raise BrowserNetworkError(
                        "ssrf_blocked",
                        f"SSRF blocked for numeric IP host '{hostname}'",
                        details={"hostname": hostname},
                    )
            elif all(part.startswith("0x") or part.isdigit() for part in hostname.split(".") if part) and "." in hostname:
                try:
                    packed = socket.inet_aton(hostname)
                    literal_ip = ipaddress.IPv4Address(packed)
                except OSError:
                    pass
            elif hostname.lower().startswith("0x"):
                try:
                    literal_ip = ipaddress.IPv4Address(int(hostname, 16))
                except ValueError:
                    pass

        if literal_ip is not None:
            if not is_explicit_internal or literal_ip.is_link_local:
                reason = _is_forbidden_ip(str(literal_ip))
                if reason:
                    raise BrowserNetworkError(
                        "ssrf_blocked",
                        f"SSRF blocked for IP '{literal_ip}': {reason}",
                        details={"hostname": hostname, "ip": str(literal_ip)},
                    )
            return raw, [str(literal_ip)]

        if hostname in {"localhost", "ip6-localhost", "localhost.localdomain"} and not is_explicit_internal:
            raise BrowserNetworkError(
                "ssrf_blocked",
                f"SSRF blocked for loopback hostname '{hostname}'",
                details={"hostname": hostname},
            )

        resolved_ips: List[str] = []
        if resolve_dns and not is_explicit_internal:
            try:
                port = parsed.port or (443 if scheme == "https" else 80)
            except ValueError as exc:
                raise BrowserNetworkError(
                    "validation_error",
                    f"URL '{raw}' has invalid port: {exc}",
                    details={"url": raw[:256]},
                ) from exc
            try:
                resolved_ips = self.dns_resolver(hostname, port)
            except OSError as exc:
                raise BrowserNetworkError(
                    "dns_resolution_failed",
                    f"DNS resolution failed for '{hostname}': {exc}",
                    retryable=True,
                    details={"hostname": hostname},
                ) from exc
            if not resolved_ips:
                raise BrowserNetworkError(
                    "dns_resolution_failed",
                    f"No DNS records returned for '{hostname}'",
                    details={"hostname": hostname},
                )
            for ip_str in resolved_ips:
                reason = _is_forbidden_ip(ip_str)
                if reason:
                    raise BrowserNetworkError(
                        "ssrf_blocked",
                        f"SSRF / DNS rebinding blocked for '{hostname}' -> {ip_str}: {reason}",
                        details={"hostname": hostname, "resolved_ip": ip_str},
                    )

        return raw, resolved_ips

    def validate_redirect_chain(self, urls: Iterable[str], *, resolve_dns: bool = True) -> List[str]:
        """Validate every URL hop in a redirect chain and re-check final DNS resolution."""
        validated: List[str] = []
        for hop in urls:
            norm, _ = self.validate_url(hop, resolve_dns=resolve_dns, require_network_policy=True)
            validated.append(norm)
        return validated

    @classmethod
    def validate_url_static(
        cls,
        url: str,
        *,
        allowed_domains: Optional[Sequence[str]] = None,
        allowed_internal_hosts: Optional[Sequence[str]] = None,
        allow_local_files: bool = False,
        approved_roots: Optional[Sequence[str | Path]] = None,
    ) -> str:
        """Perform pre-dispatch broker validation without performing external DNS traffic."""
        guard = cls(
            allowed_domains=allowed_domains,
            allowed_internal_hosts=allowed_internal_hosts,
            allow_local_files=allow_local_files,
            approved_roots=approved_roots,
        )
        norm, _ = guard.validate_url(url, resolve_dns=False, require_network_policy=False)
        return norm
