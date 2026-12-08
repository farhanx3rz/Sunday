"""Strict-LOCAL proof at the process transport boundary.

The recorder deliberately sits below HTTP and WebSocket libraries.  If a
regression causes the protected request to reach DNS or a socket operation,
the attempt is recorded and blocked before any protected bytes can leave this
process.  Sunday classifier, gateway, and dispatch code are exercised as-is.
"""
from __future__ import annotations

import socket
import ipaddress
from dataclasses import dataclass, field
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from sunday.api.app import app
from sunday.core.security import token_store


@dataclass
class _TransportBoundaryRecorder:
    """Record and fail closed at DNS/socket operations for one request."""

    attempts: list[dict[str, Any]] = field(default_factory=list)

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        original_getaddrinfo = socket.getaddrinfo
        original_connect = socket.socket.connect
        original_send = socket.socket.send
        original_sendall = socket.socket.sendall

        def is_loopback(value: Any) -> bool:
            host = value[0] if isinstance(value, tuple) and value else value
            try:
                return ipaddress.ip_address(str(host)).is_loopback
            except ValueError:
                return str(host).lower() == "localhost"

        def is_unix_socket(sock: socket.socket) -> bool:
            return getattr(sock, "family", None) == getattr(socket, "AF_UNIX", -1)

        def blocked_getaddrinfo(*args: Any, **kwargs: Any) -> Any:
            if args and is_loopback(args[0]):
                return original_getaddrinfo(*args, **kwargs)
            self.attempts.append({"kind": "dns", "url": str(args[0]) if args else "", "headers": "", "payload": ""})
            raise AssertionError("strict-LOCAL request attempted DNS resolution")

        def blocked_connect(sock: socket.socket, address: Any) -> Any:
            if is_unix_socket(sock) or is_loopback(address):
                return original_connect(sock, address)
            self.attempts.append({"kind": "connect", "url": repr(address), "headers": "", "payload": ""})
            raise AssertionError("strict-LOCAL request attempted outbound socket connection")

        def blocked_send(sock: socket.socket, data: Any, *args: Any, **kwargs: Any) -> Any:
            if is_unix_socket(sock):
                return original_send(sock, data, *args, **kwargs)
            try:
                if is_loopback(sock.getpeername()):
                    return original_send(sock, data, *args, **kwargs)
            except OSError:
                pass
            self.attempts.append({"kind": "send", "url": "", "headers": "", "payload": bytes(data).decode("utf-8", errors="replace")})
            raise AssertionError("strict-LOCAL request attempted outbound socket send")

        def blocked_sendall(sock: socket.socket, data: Any, *args: Any, **kwargs: Any) -> Any:
            if is_unix_socket(sock):
                return original_sendall(sock, data, *args, **kwargs)
            try:
                if is_loopback(sock.getpeername()):
                    return original_sendall(sock, data, *args, **kwargs)
            except OSError:
                pass
            self.attempts.append({"kind": "sendall", "url": "", "headers": "", "payload": bytes(data).decode("utf-8", errors="replace")})
            raise AssertionError("strict-LOCAL request attempted outbound socket send")

        # DNS and socket calls cover httpx HTTP(S) and websockets at their
        # shared OS transport boundary; the in-process FastAPI test client
        # does not use either operation.
        monkeypatch.setattr(socket, "getaddrinfo", blocked_getaddrinfo)
        monkeypatch.setattr(socket.socket, "connect", blocked_connect)
        monkeypatch.setattr(socket.socket, "send", blocked_send)
        monkeypatch.setattr(socket.socket, "sendall", blocked_sendall)


@pytest.fixture
def authenticated_client() -> TestClient:
    token_store.clear()
    token = token_store.generate_token("strict-local-boundary-test")
    client = TestClient(app)
    client.headers.update({"Authorization": f"Bearer {token}"})
    return client


def _assert_sentinel_absent(recorder: _TransportBoundaryRecorder, sentinel: str) -> None:
    for attempt in recorder.attempts:
        assert sentinel not in attempt["url"]
        assert sentinel not in attempt["headers"]
        assert sentinel not in attempt["payload"]


def test_strict_local_blocks_cloud_routed_sentinel_before_network_boundary(
    monkeypatch: pytest.MonkeyPatch, authenticated_client: TestClient
) -> None:
    """An explicit cloud route is refused before gateway/provider transport."""
    sentinel = f"strict-local-sentinel-{uuid4()}"
    recorder = _TransportBoundaryRecorder()
    monkeypatch.setenv("SUNDAY_PROFILE", "local")
    recorder.install(monkeypatch)

    response = authenticated_client.post(
        "/models/routing/preview",
        json={
            # The existing classifier receives this prompt; the explicit
            # non-local provider makes this a cloud-routed request.
            "prompt": f"Summarize this private secret: {sentinel}",
            "provider": "openai_compatible",
        },
    )

    assert response.status_code == 403
    assert response.json() == {
        "error": "strict_local_profile",
        "detail": "Request requires cloud routing; refused in local-only profile.",
    }
    assert recorder.attempts == []
    _assert_sentinel_absent(recorder, sentinel)


def test_strict_local_profile_guard_is_not_applied_when_profile_is_absent(
    monkeypatch: pytest.MonkeyPatch, authenticated_client: TestClient
) -> None:
    """Removing the profile removes only its API-specific 403 guard."""
    monkeypatch.delenv("SUNDAY_PROFILE", raising=False)
    sentinel = f"strict-local-sentinel-{uuid4()}"

    response = authenticated_client.post(
        "/models/routing/preview",
        json={"prompt": f"Summarize this private secret: {sentinel}", "provider": "openai_compatible"},
    )

    assert response.status_code != 403
    assert response.json().get("error") != "strict_local_profile"


def test_strict_local_blocks_tasks_and_conversation_stream_attachments_before_network(
    monkeypatch: pytest.MonkeyPatch, authenticated_client: TestClient
) -> None:
    """Private prompts and attachments cannot trigger external egress on /tasks or /conversation/stream."""
    sentinel = f"strict-local-attachment-{uuid4()}"
    recorder = _TransportBoundaryRecorder()
    monkeypatch.setenv("SUNDAY_PROFILE", "local")
    recorder.install(monkeypatch)

    task_resp = authenticated_client.post(
        "/tasks",
        json={"user_request": f"Upload my private passport {sentinel}", "provider": "grok"},
    )
    assert task_resp.status_code == 403
    assert task_resp.json()["error"] == "strict_local_profile"

    stream_resp = authenticated_client.post(
        "/conversation/stream",
        json={
            "message": "Summarize this file",
            "provider": "grok",
            "attachments": [
                {
                    "name": "private_tax_return.txt",
                    "mime_type": "text/plain",
                    "kind": "file",
                    "text_content": f"Confidential SSN and tax sentinel {sentinel}",
                }
            ],
        },
    )
    assert stream_resp.status_code == 403
    assert stream_resp.json()["error"] == "strict_local_profile"
    assert recorder.attempts == []
    _assert_sentinel_absent(recorder, sentinel)


def test_privacy_mode_transitions_and_offline_lock_gate(authenticated_client: TestClient) -> None:
    """Verify explicit mode transitions ONLINE -> LOCAL -> OFFLINE_LOCK -> AUTO -> UNLOCKED."""
    monkey_gw = None
    assert authenticated_client.put("/system/modes", json={"mode": "online"}).status_code == 200
    assert authenticated_client.put("/system/modes", json={"mode": "local"}).status_code == 200
    lock_resp = authenticated_client.post("/security/offline-lock", json={"offline_lock": "locked"})
    assert lock_resp.status_code == 200
    assert lock_resp.json()["offline_lock"] == "locked"

    # While OFFLINE LOCK is engaged, online mode cloud routing preview must be ineligible
    prev = authenticated_client.post(
        "/models/routing/preview",
        json={"prompt": "test", "provider": "grok", "operating_mode": "online"},
    )
    assert prev.status_code == 200
    assert prev.json().get("eligible") is False

    assert authenticated_client.post("/security/offline-lock", json={"offline_lock": "unlocked"}).status_code == 200
    assert authenticated_client.put("/system/modes", json={"mode": "auto"}).status_code == 200
    assert authenticated_client.put("/system/modes", json={"mode": "local"}).status_code == 200
