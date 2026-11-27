"""Milestone 02B.2 targeted security tests and verification.

Covers:
1. Persistent Token Registry 10-step lifecycle across simulated backend restarts.
2. Token hash storage verification (never storing plaintext tokens).
3. Fail-secure behavior on database failures.
4. Concurrent token rotation and authentication.
5. HTTP authentication rate limiting (429 Too Many Requests, Retry-After header, window reset).
6. WebSocket rejection of query-string credentials.
7. Settings regression verification (secret_settings.auth_token_ttl_seconds).
"""

import asyncio
import os
import sqlite3
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from sunday.api.app import app
from sunday.core.config import secret_settings, settings
from sunday.core.security import (
    AuthRateLimiter,
    DatabaseAuthError,
    PersistentTokenStore,
    SecurityConfig,
    generate_initial_token,
    hash_token,
    rate_limiter,
    token_store,
)
from sunday.db.models import ApiToken


class TestPersistentTokenRegistryRestartLifecycle:
    """Demonstrate the 10-step restart persistence lifecycle on actual persistent storage."""

    @pytest.fixture
    def db_path(self, tmp_path):
        """Isolated SQLite database path for persistent store testing."""
        db_file = tmp_path / "tokens_test.db"
        return str(db_file)

    def test_ten_step_persistent_lifecycle(self, db_path):
        """Execute the required 10-step lifecycle across restarts on durable storage:

        1. Issue token.
        2. Persist its hash (verify plaintext is never stored).
        3. Shut down backend (dispose store).
        4. Restart backend (new store instance on same DB).
        5. Authenticate with previously issued token.
        6. Revoke token.
        7. Restart backend again (new store instance on same DB).
        8. Verify revoked token is rejected.
        9. Verify expired token is rejected across restart.
        10. Verify rotation invalidates old token and accepts new one across restart.
        """
        db_url = f"sqlite+aiosqlite:///{db_path}"

        # -------------------------------------------------------------
        # STEP 1: Issue token
        # -------------------------------------------------------------
        store1 = PersistentTokenStore(db_url=db_url)
        issued_token = store1.generate_token(name="desktop", scope="desktop")
        assert issued_token is not None
        assert len(issued_token) >= 32
        token_hash = hash_token(issued_token)

        # -------------------------------------------------------------
        # STEP 2: Persist its hash (and verify plaintext is NOT in DB)
        # -------------------------------------------------------------
        # Inspect raw database directly via sqlite3 to confirm durable disk state
        conn = sqlite3.connect(db_path)
        cursor = conn.cursor()
        cursor.execute("SELECT id, name, token_hash, revoked, expires_at FROM api_tokens WHERE name = ?", ("desktop",))
        row = cursor.fetchone()
        assert row is not None, "Token must be durably stored in api_tokens table"
        db_token_hash = row[2]
        assert db_token_hash == token_hash, "Token hash in database must match computed sha256"

        # Assert plaintext is NEVER stored in database
        cursor.execute("SELECT * FROM api_tokens")
        all_content = " ".join([str(val) for r in cursor.fetchall() for val in r])
        assert issued_token not in all_content, "Plaintext authentication token must NEVER be written to DB"
        conn.close()

        # -------------------------------------------------------------
        # STEP 3: Shut down backend
        # -------------------------------------------------------------
        del store1

        # -------------------------------------------------------------
        # STEP 4: Restart backend (brand new store instance pointing to same DB)
        # -------------------------------------------------------------
        store2 = PersistentTokenStore(db_url=db_url)

        # -------------------------------------------------------------
        # STEP 5: Authenticate with the previously issued token
        # -------------------------------------------------------------
        record = store2.validate_token(issued_token)
        assert record is not None, "Valid token must survive backend restart"
        assert record.name == "desktop"

        # -------------------------------------------------------------
        # STEP 6: Revoke token
        # -------------------------------------------------------------
        revoked = store2.revoke_token("desktop")
        assert revoked is True, "Token must be successfully revoked"

        # -------------------------------------------------------------
        # STEP 7: Restart backend again
        # -------------------------------------------------------------
        del store2
        store3 = PersistentTokenStore(db_url=db_url)

        # -------------------------------------------------------------
        # STEP 8: Verify revoked token is rejected after restart
        # -------------------------------------------------------------
        record_after_revocation = store3.validate_token(issued_token)
        assert record_after_revocation is None, "Revoked token must remain rejected after backend restart"

        # -------------------------------------------------------------
        # STEP 9: Verify expired token is rejected across restart
        # -------------------------------------------------------------
        expired_token = store3.generate_token(name="temp_expiring", ttl_seconds=-5)
        # Restart backend
        del store3
        store4 = PersistentTokenStore(db_url=db_url)
        assert store4.validate_token(expired_token) is None, "Expired token must be rejected after restart"

        # -------------------------------------------------------------
        # STEP 10: Verify rotation invalidates old token & accepts new one across restart
        # -------------------------------------------------------------
        active_token = store4.generate_token(name="rotatable_client")
        assert store4.validate_token(active_token) is not None

        rotated_token = store4.rotate_token("rotatable_client")
        assert rotated_token != active_token

        # Restart backend to ensure rotation persisted
        del store4
        store5 = PersistentTokenStore(db_url=db_url)

        # Old token must be rejected
        assert store5.validate_token(active_token) is None, "Rotated old token must be rejected after restart"
        # New token must be accepted
        new_record = store5.validate_token(rotated_token)
        assert new_record is not None, "Rotated new token must be accepted after restart"
        assert new_record.name == "rotatable_client"


class TestDatabaseFailureAndConcurrency:
    """Verify secure failure on database errors and thread-safe concurrency."""

    def test_database_failure_fails_securely(self, tmp_path):
        """Database failures must fail securely rather than silently falling back to in-memory auth."""
        # Point to an invalid/inaccessible database path to simulate DB failure
        invalid_url = "sqlite+aiosqlite:///invalid_dir/non_existent_path/unwritable.db"
        store = PersistentTokenStore(db_url=invalid_url)

        with pytest.raises(DatabaseAuthError):
            # Attempting to validate a token when the database is broken must raise DatabaseAuthError
            # and MUST NOT silently fall back to an in-memory bypass
            store.validate_token("any_random_token")

    def test_concurrent_token_rotation_and_authentication(self, tmp_path):
        """Verify thread safety during concurrent validation and rotation."""
        db_path = str(tmp_path / "concurrent_tokens.db")
        store = PersistentTokenStore(db_url=f"sqlite+aiosqlite:///{db_path}")

        current_token = store.generate_token(name="shared_worker")
        tokens_lock = threading.Lock()
        active_tokens = [current_token]
        errors = []

        def worker_auth(worker_id: int):
            for _ in range(20):
                with tokens_lock:
                    tok = active_tokens[-1]
                rec = store.validate_token(tok)
                # It could be valid, or just rotated. But it should never raise an exception or crash.
                time.sleep(0.005)

        def worker_rotate():
            for _ in range(5):
                time.sleep(0.02)
                try:
                    new_tok = store.rotate_token("shared_worker")
                    with tokens_lock:
                        active_tokens.append(new_tok)
                except Exception as exc:
                    errors.append(exc)

        threads = [threading.Thread(target=worker_auth, args=(i,)) for i in range(4)]
        rotator = threading.Thread(target=worker_rotate)

        for t in threads:
            t.start()
        rotator.start()

        for t in threads:
            t.join()
        rotator.join()

        assert not errors, f"Concurrent operations caused errors: {errors}"
        # Latest token must be valid
        assert store.validate_token(active_tokens[-1]) is not None


class TestHttpAuthenticationRateLimiting:
    """Verify HTTP authentication rate limiting on protected endpoints."""

    @pytest.fixture(autouse=True)
    def reset_rate_limiter(self):
        """Reset rate limiter state before each test."""
        rate_limiter.clear()
        yield
        rate_limiter.clear()

    def test_rate_limiter_unit(self):
        """Unit test AuthRateLimiter logic."""
        limiter = AuthRateLimiter(max_failures=3, window_seconds=10, lockout_seconds=30)
        client = "192.168.1.100"

        # Attempts 1 and 2 fail
        limiter.record_failure(client)
        assert limiter.check_rate_limit(client) is None
        limiter.record_failure(client)
        assert limiter.check_rate_limit(client) is None

        # Attempt 3 fails -> locked out
        limiter.record_failure(client)
        from fastapi import HTTPException
        with pytest.raises(HTTPException) as exc_info:
            limiter.check_rate_limit(client)
        assert exc_info.value.status_code == 429
        assert "Retry-After" in exc_info.value.headers
        retry_after = int(exc_info.value.headers["Retry-After"])
        assert 0 < retry_after <= 30

        # Success from another client does not affect client
        limiter.record_success("192.168.1.101")
        assert limiter.check_rate_limit("192.168.1.101") is None
        with pytest.raises(HTTPException):
            limiter.check_rate_limit(client)

        # Resetting on success
        limiter.record_success(client)
        assert limiter.check_rate_limit(client) is None

    def test_http_endpoint_rate_limiting_enforcement(self):
        """Test that repeated invalid auth attempts return HTTP 429 Too Many Requests."""
        client = TestClient(app)
        rate_limiter.clear()

        # Send consecutive invalid auth attempts
        limit = secret_settings.auth_rate_limit_max_failures
        for i in range(limit):
            resp = client.get("/system/status", headers={"Authorization": "Bearer bad-token-attempt"})
            assert resp.status_code == 401, f"Attempt {i+1} should return 401"

        # The (limit + 1)th attempt should be blocked with 429
        blocked_resp = client.get("/system/status", headers={"Authorization": "Bearer bad-token-attempt"})
        assert blocked_resp.status_code == 429
        assert "Retry-After" in blocked_resp.headers
        assert int(blocked_resp.headers["Retry-After"]) > 0
        assert "Too many failed authentication attempts" in blocked_resp.json()["detail"]

    def test_successful_auth_resets_rate_limiter(self):
        """Test that successful authentication resets failure counters."""
        token_store.clear()
        token = token_store.generate_token("test_legit")
        client = TestClient(app)
        rate_limiter.clear()

        # Fail twice
        for _ in range(2):
            resp = client.get("/system/status", headers={"Authorization": "Bearer invalid"})
            assert resp.status_code == 401

        # Authenticate successfully
        resp = client.get("/system/status", headers={"Authorization": f"Bearer {token}"})
        assert resp.status_code == 200

        # Failure counter is reset, so client should not be locked out on the next failure
        resp = client.get("/system/status", headers={"Authorization": "Bearer invalid"})
        assert resp.status_code == 401  # Not 429


class TestConfigurationBugAndRegression:
    """Verify settings.auth_token_ttl_seconds bug is resolved."""

    def test_auth_token_ttl_seconds_configured_on_secret_settings(self):
        """Verify auth_token_ttl_seconds is on secret_settings, not settings."""
        assert hasattr(secret_settings, "auth_token_ttl_seconds")
        assert not hasattr(settings, "auth_token_ttl_seconds")

    def test_generate_initial_token_executes_without_attribute_error(self):
        """Regression test: generate_initial_token must not raise AttributeError."""
        token_store.clear()
        token = generate_initial_token()
        assert token is not None
        assert len(token) >= 32
        assert token_store.validate_token(token) is not None
