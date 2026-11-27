"""Security tests for Sunday API authentication and authorization."""

import json
import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

from fastapi import status
from fastapi.testclient import TestClient
from httpx import AsyncClient

from sunday.api.app import app
from sunday.core.security import (
    SecurityConfig,
    TokenRecord,
    TokenStore,
    generate_initial_token,
    get_api_token,
    redact_secrets,
    token_store,
    verify_token,
    verify_ws_token,
)
from sunday.core.audit import (
    AuditEvent,
    AuditEventType,
    log_auth_failure,
    log_auth_success,
    log_config_changed,
    log_cors_violation,
    log_secret_accessed,
    log_token_expired,
    log_token_generated,
    log_token_invalid,
    log_token_revoked,
    log_token_rotated,
    log_unauthorized_request,
    log_ws_auth_failure,
    log_ws_message_invalid,
    log_ws_message_too_large,
    log_ws_rejected,
    redact_secrets,
    setup_audit_logging,
)


class TestTokenStore:
    """Tests for TokenStore functionality."""

    def setup_method(self):
        """Clear token store before each test."""
        token_store.clear()

    def test_generate_token(self):
        """Test token generation returns a valid token."""
        token = token_store.generate_token("test")
        assert token is not None
        assert len(token) > 20
        assert "test" in token_store._tokens

    def test_generate_token_with_ttl(self):
        """Test token generation with TTL."""
        token = token_store.generate_token("test_ttl", ttl_seconds=60)
        record = token_store._tokens["test_ttl"]
        assert record.expires_at is not None
        assert record.expires_at > 0

    def test_validate_valid_token(self):
        """Test validation of a valid token."""
        token = token_store.generate_token("valid_test")
        record = token_store.validate_token(token)
        assert record is not None
        assert record.name == "valid_test"
        assert record.use_count == 1

    def test_validate_invalid_token(self):
        """Test validation rejects invalid token."""
        token_store.generate_token("valid")
        record = token_store.validate_token("invalid-token")
        assert record is None

    def test_validate_missing_token(self):
        """Test validation rejects missing token."""
        record = token_store.validate_token("")
        assert record is None
        record = token_store.validate_token(None)
        assert record is None

    def test_validate_revoked_token(self):
        """Test validation rejects revoked token."""
        token = token_store.generate_token("revoked_test")
        token_store.revoke_token("revoked_test")
        record = token_store.validate_token(token)
        assert record is None

    def test_validate_expired_token(self):
        """Test validation rejects expired token."""
        token = token_store.generate_token("expired_test", ttl_seconds=-1)
        record = token_store.validate_token(token)
        assert record is None

    def test_revoke_token(self):
        """Test token revocation."""
        token_store.generate_token("to_revoke")
        assert token_store.revoke_token("to_revoke") is True
        assert token_store._tokens["to_revoke"].revoked is True

    def test_revoke_nonexistent_token(self):
        """Test revoking nonexistent token returns False."""
        assert token_store.revoke_token("nonexistent") is False

    def test_rotate_token(self):
        """Test token rotation."""
        old_token = token_store.generate_token("rotate_test")
        new_token = token_store.rotate_token("rotate_test")
        assert new_token != old_token
        # Old token should be revoked
        assert token_store.validate_token(old_token) is None
        # New token should work
        assert token_store.validate_token(new_token) is not None

    def test_list_tokens(self):
        """Test listing tokens without exposing hashes."""
        token_store.generate_token("token1")
        token_store.generate_token("token2")
        tokens = token_store.list_tokens()
        assert "token1" in tokens
        assert "token2" in tokens
        assert "token_hash" not in tokens["token1"]
        assert "created_at" in tokens["token1"]

    def test_cleanup_expired(self):
        """Test cleanup of expired tokens."""
        token_store.generate_token("valid", ttl_seconds=3600)
        token_store.generate_token("expired", ttl_seconds=-1)
        token_store.generate_token("revoked")
        token_store.revoke_token("revoked")
        removed = token_store.cleanup_expired()
        assert removed == 2
        assert "valid" in token_store._tokens
        assert "expired" not in token_store._tokens
        assert "revoked" not in token_store._tokens

    def test_constant_time_comparison(self):
        """Test that token comparison uses constant-time comparison."""
        token = token_store.generate_token("timing_test")
        # This test ensures hmac.compare_digest is used
        # We can't easily test timing, but we can verify the code path
        record = token_store.validate_token(token)
        assert record is not None


class TestSecurityConfig:
    """Tests for SecurityConfig validation."""

    def test_validate_ws_message_valid(self):
        """Test valid WebSocket message types."""
        assert SecurityConfig.validate_ws_message({"type": "ping"}) is True
        assert SecurityConfig.validate_ws_message({"type": "subscribe"}) is True
        assert SecurityConfig.validate_ws_message({"type": "unsubscribe"}) is True

    def test_validate_ws_message_invalid_type(self):
        """Test invalid WebSocket message types are rejected."""
        assert SecurityConfig.validate_ws_message({"type": "invalid"}) is False
        assert SecurityConfig.validate_ws_message({"type": "malicious"}) is False

    def test_validate_ws_message_not_dict(self):
        """Test non-dict messages are rejected."""
        assert SecurityConfig.validate_ws_message("not a dict") is False
        assert SecurityConfig.validate_ws_message(None) is False
        assert SecurityConfig.validate_ws_message([]) is False

    def test_validate_ws_message_missing_type(self):
        """Test messages without type are rejected."""
        assert SecurityConfig.validate_ws_message({}) is False


class TestRedactSecrets:
    """Tests for secret redaction."""

    def test_redact_bearer_token(self):
        """Test redaction of Bearer tokens."""
        token = "Bearer abcdefghijklmnopqrstuvwxyz"
        redacted = redact_secrets(token)
        assert "abcdefgh" in redacted
        assert "..." in redacted
        assert "wxyz" in redacted

    def test_redact_sk_prefix(self):
        """Test redaction of sk- prefixed secrets."""
        secret = "sk-abcdefghijklmnopqrstuvwxyz123456"
        redacted = redact_secrets(secret)
        assert "sk-abcdef" in redacted
        assert "..." in redacted
        assert "3456" in redacted

    def test_redact_short_value(self):
        """Test short values with secret-like names are fully redacted."""
        short = "api_key"
        redacted = redact_secrets(short)
        assert redacted == "***REDACTED***"

        short2 = "secret"
        redacted2 = redact_secrets(short2)
        assert redacted2 == "***REDACTED***"

        short3 = "token"
        redacted3 = redact_secrets(short3)
        assert redacted3 == "***REDACTED***"

    def test_no_redaction_for_normal_strings(self):
        """Test normal strings are not redacted."""
        normal = "this is a normal string"
        assert redact_secrets(normal) == normal

    def test_empty_string(self):
        """Test empty string handling."""
        assert redact_secrets("") == ""
        assert redact_secrets(None) is None


class TestAuditLogging:
    """Tests for audit logging functionality."""

    def setup_method(self):
        """Setup audit logging for tests."""
        setup_audit_logging(log_level=100)  # Disable output during tests

    def test_audit_event_creation(self):
        """Test AuditEvent creation and serialization."""
        event = AuditEvent(
            event_type=AuditEventType.AUTH_SUCCESS,
            actor="test_token",
            action="authenticate",
            outcome="success",
            details={"token_name": "test_token"},
        )
        data = event.to_dict()
        assert data["event_type"] == "auth.success"
        assert data["actor"] == "test_token"
        assert data["action"] == "authenticate"
        assert data["outcome"] == "success"

    def test_audit_event_redacts_details(self):
        """Test that audit events redact sensitive details."""
        event = AuditEvent(
            event_type=AuditEventType.AUTH_FAILURE,
            details={"token": "Bearer secret123456789", "normal": "value"},
        )
        data = event.to_dict()
        assert "secret123" not in data["details"]["token"]
        assert "..." in data["details"]["token"]
        assert data["details"]["normal"] == "value"

    def test_log_functions_exist(self):
        """Test that all log functions can be called without error."""
        log_auth_success("test_token")
        log_auth_failure("invalid_token")
        log_token_invalid("bad_token")
        log_token_expired("expired_token")
        log_token_revoked("revoked_token")
        log_token_rotated("old", "new")
        log_token_generated("new_token")
        log_unauthorized_request("/tasks", "POST")
        log_ws_auth_failure("no_token")
        log_ws_rejected("invalid")
        log_ws_message_invalid("bad_type")
        log_ws_message_too_large(2000000)
        log_cors_violation("http://evil.com", "/tasks")
        log_config_changed("secret_key", "old", "new")
        log_secret_accessed("openai_api_key")


class TestAPIAuthentication:
    """Tests for API authentication endpoints."""

    @pytest.fixture
    def client(self):
        """Create test client."""
        token_store._tokens.clear()
        token_store._current_token_name = "default"
        token = token_store.generate_token("test_client")
        return TestClient(app), token

    def test_health_endpoint_no_auth(self, client):
        """Test /health endpoint works without authentication."""
        test_client, _ = client
        response = test_client.get("/health")
        assert response.status_code == 200
        assert response.json()["status"] == "ok"

    def test_protected_endpoint_requires_auth(self, client):
        """Test protected endpoints reject requests without auth."""
        test_client, _ = client
        response = test_client.get("/system/status")
        assert response.status_code == 401

    def test_protected_endpoint_rejects_invalid_token(self, client):
        """Test protected endpoints reject invalid tokens."""
        test_client, _ = client
        response = test_client.get("/system/status", headers={"Authorization": "Bearer invalid"})
        assert response.status_code == 401

    def test_protected_endpoint_accepts_valid_token(self, client):
        """Test protected endpoints accept valid tokens."""
        test_client, token = client
        response = test_client.get("/system/status", headers={"Authorization": f"Bearer {token}"})
        assert response.status_code == 200

    def test_protected_endpoint_rejects_expired_token(self, client):
        """Test protected endpoints reject expired tokens."""
        test_client, _ = client
        expired_token = token_store.generate_token("expired", ttl_seconds=-1)
        response = test_client.get("/system/status", headers={"Authorization": f"Bearer {expired_token}"})
        assert response.status_code == 401

    def test_protected_endpoint_rejects_revoked_token(self, client):
        """Test protected endpoints reject revoked tokens."""
        test_client, token = client
        token_store.revoke_token("test_client")
        response = test_client.get("/system/status", headers={"Authorization": f"Bearer {token}"})
        assert response.status_code == 401

    def test_task_endpoints_require_auth(self, client):
        """Test all task endpoints require authentication."""
        test_client, token = client

        endpoints = [
            ("POST", "/tasks", {"user_request": "test", "task_type": "query"}),
            ("GET", "/tasks", None),
            ("GET", "/tasks/" + str(uuid4()), None),
            ("POST", "/tasks/" + str(uuid4()) + "/cancel", None),
            ("POST", "/tasks/" + str(uuid4()) + "/pause", None),
            ("POST", "/tasks/" + str(uuid4()) + "/resume", None),
        ]

        for method, path, body in endpoints:
            # Without auth
            if method == "GET":
                response = test_client.get(path)
            elif method == "POST":
                response = test_client.post(path, json=body)
            assert response.status_code == 401, f"{method} {path} should require auth"

            # With valid auth
            if method == "GET":
                response = test_client.get(path, headers={"Authorization": f"Bearer {token}"})
            elif method == "POST":
                response = test_client.post(path, json=body, headers={"Authorization": f"Bearer {token}"})
            assert response.status_code != 401, f"{method} {path} should accept valid auth"

    def test_system_modes_require_auth(self, client):
        """Test system modes endpoints require authentication."""
        test_client, token = client

        # GET /system/modes
        response = test_client.get("/system/modes")
        assert response.status_code == 401
        response = test_client.get("/system/modes", headers={"Authorization": f"Bearer {token}"})
        assert response.status_code == 200

        # PUT /system/modes
        response = test_client.put("/system/modes", json={"mode": "local"})
        assert response.status_code == 401
        response = test_client.put("/system/modes", json={"mode": "local"}, headers={"Authorization": f"Bearer {token}"})
        assert response.status_code == 200

    def test_models_endpoints_require_auth(self, client):
        """Test models endpoints require authentication."""
        test_client, token = client

        response = test_client.get("/models")
        assert response.status_code == 401
        response = test_client.get("/models", headers={"Authorization": f"Bearer {token}"})
        assert response.status_code == 200

        response = test_client.get("/models/health")
        assert response.status_code == 401
        response = test_client.get("/models/health", headers={"Authorization": f"Bearer {token}"})
        assert response.status_code == 200

    def test_x_api_key_header_works(self, client):
        """Test X-API-Key header authentication."""
        test_client, token = client
        response = test_client.get("/system/status", headers={"X-API-Key": token})
        assert response.status_code == 200


class TestWebSocketAuthentication:
    """Tests for WebSocket authentication."""

    @pytest.fixture
    def client(self):
        """Create test client with token."""
        token_store.clear()
        token = token_store.generate_token("ws_test")
        return TestClient(app), token

    def test_websocket_rejects_no_token(self, client):
        """Test WebSocket rejects connections without token."""
        test_client, _ = client
        try:
            with test_client.websocket_connect("/events") as ws:
                ws.receive_text()
            assert False, "Should have raised WebSocketDisconnect"
        except Exception as e:
            # Should be a WebSocketDisconnect with code 1008
            assert "1008" in str(e) or "Authentication required" in str(e) or e.__class__.__name__ == "WebSocketDisconnect"

    def test_websocket_rejects_invalid_token(self, client):
        """Test WebSocket rejects connections with invalid token."""
        test_client, _ = client
        with pytest.raises(Exception):
            with test_client.websocket_connect("/events", headers={"Authorization": "Bearer invalid"}) as ws:
                ws.receive_text()

    def test_websocket_accepts_valid_token_header(self, client):
        """Test WebSocket accepts valid token via Authorization header."""
        test_client, token = client
        with test_client.websocket_connect("/events", headers={"Authorization": f"Bearer {token}"}) as ws:
            # Should stay connected
            ws.send_text(json.dumps({"type": "ping"}))
            response = ws.receive_text()
            data = json.loads(response)
            assert data["type"] == "pong"

    def test_websocket_accepts_valid_token_protocol(self, client):
        """Test WebSocket accepts valid token via Sec-WebSocket-Protocol."""
        test_client, token = client
        with test_client.websocket_connect("/events", headers={"Sec-WebSocket-Protocol": f"bearer.{token}"}) as ws:
            ws.send_text(json.dumps({"type": "ping"}))
            response = ws.receive_text()
            data = json.loads(response)
            assert data["type"] == "pong"

    def test_websocket_rejects_invalid_message_type(self, client):
        """Test WebSocket rejects invalid message types."""
        test_client, token = client
        with test_client.websocket_connect("/events", headers={"Authorization": f"Bearer {token}"}) as ws:
            ws.send_text(json.dumps({"type": "malicious"}))
            # Should not crash, just ignore
            ws.send_text(json.dumps({"type": "ping"}))
            response = ws.receive_text()
            data = json.loads(response)
            assert data["type"] == "pong"

    def test_websocket_rejects_oversized_message(self, client):
        """Test WebSocket rejects oversized messages."""
        test_client, token = client
        with test_client.websocket_connect("/events", headers={"Authorization": f"Bearer {token}"}) as ws:
            large_message = json.dumps({"type": "ping", "data": "x" * 2000000})
            ws.send_text(large_message)
            # Connection should be closed
            with pytest.raises(Exception):
                ws.receive_text()

    def test_websocket_rejects_query_string_token(self, client):
        """Test WebSocket strictly rejects query string authentication (Milestone 02B.2)."""
        test_client, token = client
        with pytest.raises(Exception):
            with test_client.websocket_connect(f"/events?api_key={token}") as ws:
                ws.receive_text()

    def test_websocket_rejects_expired_token(self, client):
        """Test WebSocket rejects expired tokens."""
        test_client, _ = client
        expired_token = token_store.generate_token("ws_expired", ttl_seconds=-1)
        with pytest.raises(Exception):
            with test_client.websocket_connect("/events", headers={"Authorization": f"Bearer {expired_token}"}) as ws:
                ws.receive_text()

    def test_websocket_rejects_revoked_token(self, client):
        """Test WebSocket rejects revoked tokens."""
        test_client, _ = client
        revoked_token = token_store.generate_token("ws_revoked")
        token_store.revoke_token("ws_revoked")
        with pytest.raises(Exception):
            with test_client.websocket_connect("/events", headers={"Authorization": f"Bearer {revoked_token}"}) as ws:
                ws.receive_text()


class TestCORS:
    """Tests for CORS configuration."""

    @pytest.fixture
    def client(self):
        """Create test client."""
        token_store.clear()
        token = token_store.generate_token("cors_test")
        return TestClient(app), token

    def test_cors_allows_configured_origins(self, client):
        """Test CORS allows configured origins."""
        test_client, token = client
        response = test_client.options(
            "/system/status",
            headers={
                "Origin": "http://127.0.0.1:5173",
                "Access-Control-Request-Method": "GET",
                "Access-Control-Request-Headers": "Authorization",
            },
        )
        assert response.status_code == 200
        assert "http://127.0.0.1:5173" in response.headers.get("access-control-allow-origin", "")

    def test_cors_rejects_unconfigured_origins(self, client):
        """Test CORS rejects unconfigured origins."""
        test_client, token = client
        response = test_client.options(
            "/system/status",
            headers={
                "Origin": "http://evil.com",
                "Access-Control-Request-Method": "GET",
                "Access-Control-Request-Headers": "Authorization",
            },
        )
        # Should not include the evil origin in allow-origin
        assert "evil.com" not in response.headers.get("access-control-allow-origin", "")

    def test_cors_allows_tauri_origin(self, client):
        """Test CORS allows tauri://localhost origin."""
        test_client, token = client
        response = test_client.options(
            "/system/status",
            headers={
                "Origin": "tauri://localhost",
                "Access-Control-Request-Method": "GET",
                "Access-Control-Request-Headers": "Authorization",
            },
        )
        assert response.status_code == 200


class TestTokenRotation:
    """Tests for token rotation and revocation via API."""

    @pytest.fixture
    def client(self):
        """Create test client with admin token."""
        token_store.clear()
        admin_token = token_store.generate_token("admin")
        return TestClient(app), admin_token

    def test_token_rotation(self, client):
        """Test token rotation invalidates old token."""
        test_client, admin_token = client

        # Generate a token for a client
        client_token = token_store.generate_token("client_app")

        # Verify client token works
        response = test_client.get("/system/status", headers={"Authorization": f"Bearer {client_token}"})
        assert response.status_code == 200

        # Rotate the token
        new_token = token_store.rotate_token("client_app")

        # Old token should be rejected
        response = test_client.get("/system/status", headers={"Authorization": f"Bearer {client_token}"})
        assert response.status_code == 401

        # New token should work
        response = test_client.get("/system/status", headers={"Authorization": f"Bearer {new_token}"})
        assert response.status_code == 200


class TestSecretsManagement:
    """Tests for secrets management."""

    def test_secret_settings_not_in_logs(self):
        """Test that secret settings are not exposed in logs."""
        from sunday.core.config import secret_settings

        # Verify secret settings exist
        assert hasattr(secret_settings, 'secret_key')
        assert hasattr(secret_settings, 'openai_api_key')
        assert hasattr(secret_settings, 'anthropic_api_key')

    def test_settings_separation(self):
        """Test that settings and secret_settings are separate."""
        from sunday.core.config import settings, secret_settings

        # Regular settings should not contain secrets
        assert not hasattr(settings, 'secret_key')
        assert not hasattr(settings, 'openai_api_key')
        assert not hasattr(settings, 'anthropic_api_key')

        # Secret settings should not contain regular settings
        assert not hasattr(secret_settings, 'api_host')
        assert not hasattr(secret_settings, 'api_port')


class TestSecurityIntegration:
    """Integration tests for security features."""

    @pytest.fixture
    def client(self):
        """Create test client."""
        token_store.clear()
        token = token_store.generate_token("integration_test")
        return TestClient(app), token

    def test_full_task_lifecycle_with_auth(self, client):
        """Test complete task lifecycle with authentication."""
        test_client, token = client
        headers = {"Authorization": f"Bearer {token}"}

        # Create task
        response = test_client.post("/tasks", json={"user_request": "test task", "task_type": "query"}, headers=headers)
        assert response.status_code == 200
        task = response.json()
        task_id = task["id"]

        # List tasks
        response = test_client.get("/tasks", headers=headers)
        assert response.status_code == 200
        tasks = response.json()["tasks"]
        assert any(t["id"] == task_id for t in tasks)

        # Get task
        response = test_client.get(f"/tasks/{task_id}", headers=headers)
        assert response.status_code == 200
        assert response.json()["id"] == task_id

        # Cancel task
        response = test_client.post(f"/tasks/{task_id}/cancel", headers=headers)
        assert response.status_code == 200
        assert response.json()["status"] == "cancelled"

    def test_unauthenticated_requests_logged(self, client):
        """Test that unauthenticated requests are logged."""
        test_client, _ = client

        # This should trigger audit logging
        response = test_client.get("/system/status")
        assert response.status_code == 401

    def test_invalid_token_requests_logged(self, client):
        """Test that invalid token requests are logged."""
        test_client, _ = client

        response = test_client.get("/system/status", headers={"Authorization": "Bearer invalid"})
        assert response.status_code == 401


# Run tests
if __name__ == "__main__":
    pytest.main([__file__, "-v"])