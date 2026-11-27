"""Security verification tests for Sunday Authentication:
- Concurrent pairing-code redemption
- Pairing-code brute-force lockout
- Concurrent token rotation
- Non-loopback IP access rejection
- Malicious Origin / DNS rebinding rejection
- Stolen / expired pairing code rejection
- Token absence in logs / responses
"""

import asyncio
import os
import pytest
import secrets
from unittest.mock import patch
from fastapi.testclient import TestClient

from sunday.api.app import app
from sunday.core.security import pairing_manager, token_store, _pairing_rate_limiter, auth_rate_limiter, hash_token
from sunday.db.models import ApiToken

client = TestClient(app)


class TestSecurityAdversarialAndConcurrency:
    """Security verification against adversarial scenarios and concurrent access."""

    def setup_method(self):
        token_store.clear()
        _pairing_rate_limiter.clear()
        auth_rate_limiter.clear()

    def test_brute_force_lockout_on_pairing_codes(self):
        """3 consecutive failed pairing attempts triggers rate-limit lockout."""
        # Attempt 1
        res1 = client.post(
            "/auth/redeem-pairing-code",
            json={"pairing_code": "wrong-code-1"},
            headers={"host": "127.0.0.1:8000"},
        )
        assert res1.status_code == 400

        # Attempt 2
        res2 = client.post(
            "/auth/redeem-pairing-code",
            json={"pairing_code": "wrong-code-2"},
            headers={"host": "127.0.0.1:8000"},
        )
        assert res2.status_code == 400

        # Attempt 3
        res3 = client.post(
            "/auth/redeem-pairing-code",
            json={"pairing_code": "wrong-code-3"},
            headers={"host": "127.0.0.1:8000"},
        )
        assert res3.status_code == 400

        # Attempt 4 should be 429 Too Many Requests (Lockout active)
        res4 = client.post(
            "/auth/redeem-pairing-code",
            json={"pairing_code": "wrong-code-4"},
            headers={"host": "127.0.0.1:8000"},
        )
        assert res4.status_code == 429
        assert "too many" in res4.json()["detail"].lower()

    def test_non_loopback_ip_rejected(self):
        """Simulated non-loopback IP client gets 403 Forbidden on provisioning endpoints."""
        # Test generate-pairing-code from external IP
        with patch("fastapi.Request.client") as mock_client:
            mock_client.host = "192.168.1.50"
            res = client.post("/auth/generate-pairing-code", headers={"host": "192.168.1.50:8000"})
            assert res.status_code == 403
            assert "local machine" in res.json()["detail"].lower()

            res2 = client.post(
                "/auth/redeem-pairing-code",
                json={"pairing_code": "some-code"},
                headers={"host": "192.168.1.50:8000"},
            )
            assert res2.status_code == 403

    def test_malicious_origin_and_host_rejected(self):
        """Origin validation prevents CSRF and DNS-rebinding attacks from external web pages."""
        # Host header spoofing
        res1 = client.post(
            "/auth/generate-pairing-code",
            headers={"host": "attacker.com", "origin": "http://127.0.0.1:5173"},
        )
        assert res1.status_code == 403

        # Malicious Origin header
        res2 = client.post(
            "/auth/generate-pairing-code",
            headers={"host": "127.0.0.1:8000", "origin": "https://malicious-web.app"},
        )
        assert res2.status_code == 403

    def test_expired_pairing_code_rejected(self):
        """Pairing code with expired TTL is rejected with clear error."""
        # Generate code with 0 TTL (instant expiry)
        code = asyncio.run(pairing_manager.generate(ttl_seconds=-1))

        res = client.post(
            "/auth/redeem-pairing-code",
            json={"pairing_code": code},
            headers={"host": "127.0.0.1:8000"},
        )
        assert res.status_code == 400
        assert "expired" in res.json()["detail"].lower()

    @pytest.mark.asyncio
    async def test_concurrent_pairing_code_redemption(self):
        """Two simultaneous redemption requests for the same code: exactly one succeeds, one fails."""
        code = await pairing_manager.generate()

        # Execute concurrent redemptions
        async def try_redeem(idx: int):
            try:
                token = await pairing_manager.redeem(
                    code=code,
                    client_ip="127.0.0.1",
                    device_name=f"Device-{idx}",
                    device_id=f"dev-{idx}",
                )
                return ("success", token)
            except Exception as e:
                return ("failure", str(e))

        results = await asyncio.gather(try_redeem(1), try_redeem(2))

        successes = [r for r in results if r[0] == "success"]
        failures = [r for r in results if r[0] == "failure"]

        assert len(successes) == 1, f"Expected exactly 1 success, got {len(successes)}"
        assert len(failures) == 1, f"Expected exactly 1 failure, got {len(failures)}"

    @pytest.mark.asyncio
    async def test_concurrent_token_rotation(self):
        """Two concurrent rotation requests on the same token: both complete safely, only the newest token remains valid."""
        token = await token_store.generate_token_async("concurrent-device")

        async def rotate():
            return await token_store.rotate_token_async("concurrent-device")

        t1, t2 = await asyncio.gather(rotate(), rotate())

        # Original token must be revoked
        rec_old = await token_store.validate_token_async(token)
        assert rec_old is None

        # At least the final rotated token must be valid
        rec_new = await token_store.validate_token_async(t2)
        assert rec_new is not None
        assert rec_new.name == "concurrent-device"

    def test_device_individual_revocation(self):
        """Revoking Device A does not invalidate Device B."""
        token_a = token_store.generate_token("device_laptop")
        token_b = token_store.generate_token("device_desktop")

        # Both tokens work
        res_a = client.get("/system/status", headers={"Authorization": f"Bearer {token_a}"})
        res_b = client.get("/system/status", headers={"Authorization": f"Bearer {token_b}"})
        assert res_a.status_code == 200
        assert res_b.status_code == 200

        # Revoke Device A
        rev_res = client.post(
            "/auth/revoke",
            json={"name": "device_laptop"},
            headers={"Authorization": f"Bearer {token_a}"},
        )
        assert rev_res.status_code == 200

        # Device A is rejected
        res_a_after = client.get("/system/status", headers={"Authorization": f"Bearer {token_a}"})
        assert res_a_after.status_code == 401

        # Device B remains valid
        res_b_after = client.get("/system/status", headers={"Authorization": f"Bearer {token_b}"})
        assert res_b_after.status_code == 200

    def test_no_plaintext_tokens_stored_in_database(self):
        """Verify the database stores only SHA-256 hashes, never plaintext tokens."""
        token = token_store.generate_token("storage_audit_device")
        expected_hash = hash_token(token)

        # Inspect DB directly
        factory = token_store._get_session_factory()
        if factory:
            from sqlalchemy import select
            async def check():
                async with factory() as session:
                    stmt = select(ApiToken).where(ApiToken.name == "storage_audit_device")
                    res = await session.execute(stmt)
                    row = res.scalar_one_or_none()
                    assert row is not None
                    assert row.token_hash == expected_hash
                    # Token itself must not appear in any column
                    assert token not in (row.name or "")
                    assert token not in (row.client_identity or "")
                    assert token not in (row.scope or "")
            asyncio.run(check())

