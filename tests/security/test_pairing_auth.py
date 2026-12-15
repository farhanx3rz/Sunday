"""Tests for the pairing code and authentication provisioning endpoints."""

import logging
import os
import pytest
from fastapi.testclient import TestClient

from sunday.api.app import app
from sunday.core.security import pairing_manager, token_store, _pairing_rate_limiter, auth_rate_limiter

client = TestClient(app)


class TestPairingCodeProvisioning:
    """Tests for the first-time pairing code generation and redemption flow."""

    def setup_method(self):
        token_store.clear()
        _pairing_rate_limiter.clear()
        auth_rate_limiter.clear()

    def test_generate_pairing_code_success(self, caplog):
        """Loopback client can generate a pairing code without leaking plaintext over HTTP."""
        api_logger = logging.getLogger("sunday.api")
        root_sunday = logging.getLogger("sunday")
        api_logger.propagate = True
        api_logger.disabled = False
        root_sunday.disabled = False
        records: list[str] = []

        class _MemHandler(logging.Handler):
            def emit(self, record: logging.LogRecord) -> None:
                records.append(record.getMessage())

        mh = _MemHandler(level=logging.INFO)
        api_logger.addHandler(mh)
        try:
            with caplog.at_level("INFO", logger="sunday.api"):
                response = client.post(
                    "/auth/generate-pairing-code",
                    headers={"host": "127.0.0.1:8000", "origin": "http://127.0.0.1:5173"},
                )
        finally:
            api_logger.removeHandler(mh)
        assert response.status_code == 200
        data = response.json()
        assert data.get("pairing_code_printed") is True
        assert "pairing_code" not in data
        assert data["expires_in_seconds"] == 300
        assert any("SUNDAY PAIRING CODE" in msg for msg in records) or any(
            "SUNDAY PAIRING CODE" in rec.message for rec in caplog.records
        )

    def test_generate_pairing_code_rejects_foreign_origin(self):
        """DNS-rebinding protection: non-local origin is rejected with 403."""
        response = client.post(
            "/auth/generate-pairing-code",
            headers={"host": "127.0.0.1:8000", "origin": "https://evil-site.com"},
        )
        assert response.status_code == 403

    def test_redeem_pairing_code_success(self, monkeypatch):
        """Valid pairing code redemption (via IPC provisioning secret) produces a valid API token."""
        monkeypatch.setenv("SUNDAY_DESKTOP_IPC_SECRET", "test-ipc-secret-123")
        # 1. Generate code
        gen_res = client.post(
            "/auth/generate-pairing-code",
            headers={
                "host": "localhost:8000",
                "origin": "http://localhost:5173",
                "X-Sunday-Provisioning-Secret": "test-ipc-secret-123",
            },
        )
        assert gen_res.status_code == 200
        code = gen_res.json()["pairing_code"]

        # 2. Redeem code
        redeem_res = client.post(
            "/auth/redeem-pairing-code",
            json={"pairing_code": code, "device_name": "Test Laptop", "device_id": "test-uuid-123"},
            headers={"host": "localhost:8000", "origin": "http://localhost:5173"},
        )
        assert redeem_res.status_code == 200
        token_data = redeem_res.json()
        assert "token" in token_data
        token = token_data["token"]
        assert len(token) > 20

        # 3. Use token to authenticate protected endpoint
        sys_res = client.get("/system/status", headers={"Authorization": f"Bearer {token}"})
        assert sys_res.status_code == 200

    def test_pairing_code_single_use_enforcement(self, monkeypatch):
        """Pairing codes cannot be reused (consumed atomically)."""
        monkeypatch.setenv("SUNDAY_DESKTOP_IPC_SECRET", "test-ipc-secret-123")
        gen_res = client.post(
            "/auth/generate-pairing-code",
            headers={
                "host": "127.0.0.1:8000",
                "X-Sunday-Provisioning-Secret": "test-ipc-secret-123",
            },
        )
        code = gen_res.json()["pairing_code"]

        # First redemption succeeds
        res1 = client.post(
            "/auth/redeem-pairing-code",
            json={"pairing_code": code},
            headers={"host": "127.0.0.1:8000"},
        )
        assert res1.status_code == 200

        # Second redemption fails
        res2 = client.post(
            "/auth/redeem-pairing-code",
            json={"pairing_code": code},
            headers={"host": "127.0.0.1:8000"},
        )
        assert res2.status_code == 400
        assert "already been used" in res2.json()["detail"].lower()

    def test_invalid_pairing_code_rejected(self):
        """Non-existent pairing code is rejected with 400."""
        res = client.post(
            "/auth/redeem-pairing-code",
            json={"pairing_code": "nonexistent-code-0123456789abcdef012345"},
            headers={"host": "127.0.0.1:8000"},
        )
        assert res.status_code == 400
        assert "invalid" in res.json()["detail"].lower()

    def test_token_validate_endpoint_valid_and_invalid(self):
        """POST /auth/validate accurately verifies tokens."""
        # Generate a live token
        token = token_store.generate_token("validator-test")

        # Valid token
        res_valid = client.post("/auth/validate", json={"token": token})
        assert res_valid.status_code == 200
        data = res_valid.json()
        assert data["valid"] is True
        assert data["name"] == "validator-test"

        # Invalid token
        res_invalid = client.post("/auth/validate", json={"token": "garbage-token"})
        assert res_invalid.status_code == 401

    def test_token_rotation_endpoint(self):
        """POST /auth/rotate atomically rotates an authenticated token."""
        token = token_store.generate_token("rotator-device")

        # Rotate using old token
        res = client.post(
            "/auth/rotate",
            json={"device_name": "rotator-device"},
            headers={"Authorization": f"Bearer {token}"},
        )
        assert res.status_code == 200
        new_token = res.json()["token"]
        assert new_token != token

        # Old token is revoked
        old_res = client.get("/system/status", headers={"Authorization": f"Bearer {token}"})
        assert old_res.status_code == 401

        # New token works
        new_res = client.get("/system/status", headers={"Authorization": f"Bearer {new_token}"})
        assert new_res.status_code == 200

    def test_list_devices_endpoint(self):
        """GET /auth/devices lists registered devices metadata."""
        token = token_store.generate_token("test-device-list")
        res = client.get("/auth/devices", headers={"Authorization": f"Bearer {token}"})
        assert res.status_code == 200
        data = res.json()
        assert "devices" in data
        assert any(d["name"] == "test-device-list" for d in data["devices"])

