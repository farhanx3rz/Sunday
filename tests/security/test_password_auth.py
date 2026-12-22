"""Tests for Sunday password, 8-digit Quick PIN authentication, and private-LAN CORS."""

from fastapi.testclient import TestClient

from sunday.api.app import app
from sunday.core.security import (
    auth_rate_limiter,
    password_auth_manager,
    pin_rate_limiter,
    token_store,
)

client = TestClient(app)


class TestPasswordAndQuickPinAuth:
    def setup_method(self):
        token_store.clear()
        auth_rate_limiter.clear()
        pin_rate_limiter.clear()
        password_auth_manager.reset()

    def teardown_method(self):
        token_store.clear()
        auth_rate_limiter.clear()
        pin_rate_limiter.clear()
        password_auth_manager.reset()

    def test_first_time_password_setup_and_login_flow(self):
        status_res = client.get("/auth/password-status")
        assert status_res.status_code == 200
        status_data = status_res.json()
        assert status_data["password_configured"] is False
        assert status_data["quick_pin_active"] is False
        assert any("10.0.2.2" in u for u in status_data["lan_urls"])

        login_res = client.post(
            "/auth/login",
            json={
                "password": "my-sunday-pass",
                "device_name": "Farhan Phone",
                "create_if_unset": True,
            },
        )
        assert login_res.status_code == 200
        login_data = login_res.json()
        assert login_data["valid"] is True
        assert login_data["auth_method"] == "password_setup"
        assert login_data["created_initial_password"] is True
        assert len(login_data["token"]) > 20

        sys_res = client.get(
            "/system/status",
            headers={"Authorization": f"Bearer {login_data['token']}"},
        )
        assert sys_res.status_code == 200

        # Subsequent login with the configured password mints a fresh token
        login2 = client.post(
            "/auth/login",
            json={"password": "my-sunday-pass", "device_name": "Second Phone"},
        )
        assert login2.status_code == 200
        assert login2.json()["auth_method"] == "password"
        assert login2.json()["token"] != login_data["token"]

    def test_change_password_and_single_use_quick_pin(self):
        seed_token = token_store.generate_token("desktop", scope="desktop")

        bad_pw = client.post(
            "/auth/password",
            json={"new_password": "ab"},
            headers={"Authorization": f"Bearer {seed_token}"},
        )
        assert bad_pw.status_code == 400

        ok_pw = client.post(
            "/auth/password",
            json={"new_password": "updated-password-99"},
            headers={"Authorization": f"Bearer {seed_token}"},
        )
        assert ok_pw.status_code == 200
        assert ok_pw.json()["password_configured"] is True

        pin_res = client.post(
            "/auth/quick-pin",
            headers={"Authorization": f"Bearer {seed_token}"},
        )
        assert pin_res.status_code == 200
        pin = pin_res.json()["pin"]
        assert len(pin) == 8
        assert pin.isdigit()

        st = client.get("/auth/password-status").json()
        assert st["quick_pin_active"] is True

        # Hyphenated entry also works cleanly on mobile
        pin_login = client.post(
            "/auth/login",
            json={"password": f"{pin[:4]}-{pin[4:]}", "device_name": "Pixel 9"},
        )
        assert pin_login.status_code == 200
        assert pin_login.json()["auth_method"] == "quick_pin"

        # Single-use enforcement: replay fails with 8-digit PIN error message
        replay = client.post("/auth/login", json={"password": pin})
        assert replay.status_code == 401
        replay_detail = replay.json().get("detail", "")
        assert "8-digit PIN" in replay_detail
        assert "6-digit PIN" not in replay_detail

        # 3 failed PIN attempts invalidate the active PIN
        pin_rate_limiter.clear()
        auth_rate_limiter.clear()
        pin_res2 = client.post(
            "/auth/quick-pin",
            headers={"Authorization": f"Bearer {seed_token}"},
        )
        assert pin_res2.status_code == 200
        pin2 = pin_res2.json()["pin"]
        for _ in range(3):
            bad_pin = client.post("/auth/login", json={"password": "00000000"})
            assert bad_pin.status_code in {401, 429}
        auth_rate_limiter.clear()
        pin_rate_limiter.clear()
        invalidated = client.post("/auth/login", json={"password": pin2})
        assert invalidated.status_code == 401

    def test_token_fallback_and_rate_limiting_and_lan_cors(self):
        api_token = token_store.generate_token("desktop", scope="desktop")

        # Direct API token passed through /auth/login works even before password is set
        tok_login = client.post(
            "/auth/login",
            json={"password": api_token, "create_if_unset": True},
        )
        assert tok_login.status_code == 200
        assert tok_login.json()["auth_method"] == "token"
        assert tok_login.json()["token"] == api_token
        assert password_auth_manager.is_password_configured() is False

        # Private LAN CORS origin & remote origin are both blocked by default (explicit allowlist only)
        lan_cors = client.options(
            "/auth/password-status",
            headers={
                "Origin": "http://192.168.1.42:5174",
                "Access-Control-Request-Method": "GET",
            },
        )
        assert "access-control-allow-origin" not in {
            k.lower(): v for k, v in lan_cors.headers.items()
        }

        evil_cors = client.options(
            "/auth/password-status",
            headers={
                "Origin": "https://evil.example",
                "Access-Control-Request-Method": "GET",
            },
        )
        assert "access-control-allow-origin" not in {
            k.lower(): v for k, v in evil_cors.headers.items()
        }

        # Repeated wrong passwords trigger lockout
        password_auth_manager.set_password("correct-secret")
        for _ in range(auth_rate_limiter.max_failures):
            resp = client.post("/auth/login", json={"password": "wrong-password"})
            assert resp.status_code == 401
        locked = client.post("/auth/login", json={"password": "correct-secret"})
        assert locked.status_code == 429

    def test_pairing_code_redeem_sets_password_and_validate_accepts_password(self, monkeypatch):
        monkeypatch.setenv("SUNDAY_DESKTOP_IPC_SECRET", "test-ipc-secret-123")
        gen_res = client.post(
            "/auth/generate-pairing-code",
            headers={
                "host": "127.0.0.1:8000",
                "origin": "http://127.0.0.1:5173",
                "X-Sunday-Provisioning-Secret": "test-ipc-secret-123",
            },
        )
        assert gen_res.status_code == 200
        code = gen_res.json()["pairing_code"]

        # Reject short password before consuming the pairing code
        short_res = client.post(
            "/auth/redeem-pairing-code",
            json={"pairing_code": code, "password": "abc"},
            headers={"host": "127.0.0.1:8000", "origin": "http://127.0.0.1:5173"},
        )
        assert short_res.status_code == 400

        # Valid password during one-time pairing stores password + issues initial token
        redeem_res = client.post(
            "/auth/redeem-pairing-code",
            json={
                "pairing_code": code,
                "device_name": "Sunday Desktop",
                "password": "desktop-startup-pass",
            },
            headers={"host": "127.0.0.1:8000", "origin": "http://127.0.0.1:5173"},
        )
        assert redeem_res.status_code == 200
        redeem_data = redeem_res.json()
        assert redeem_data["password_configured"] is True
        assert len(redeem_data["token"]) > 20

        # Subsequent desktop startup validates the password on /auth/validate and mints a fresh session token
        val_res = client.post(
            "/auth/validate",
            json={"token": "desktop-startup-pass"},
        )
        assert val_res.status_code == 200
        val_data = val_res.json()
        assert val_data["valid"] is True
        assert val_data["auth_method"] == "password"
        assert val_data["scope"] == "desktop"
        assert len(val_data["token"]) > 20

        # Issued session token authenticates protected endpoints
        sys_res = client.get(
            "/system/status",
            headers={"Authorization": f"Bearer {val_data['token']}"},
        )
        assert sys_res.status_code == 200

    def test_change_password_endpoint_and_lockout_clear(self, monkeypatch):
        monkeypatch.setenv("SUNDAY_DESKTOP_IPC_SECRET", "test-ipc-secret-123")
        password_auth_manager.set_password("initial-pass-1")

        # Trigger 429 lockout via repeated wrong login attempts
        for _ in range(auth_rate_limiter.max_failures):
            bad = client.post("/auth/validate", json={"token": "wrong-pass"})
            assert bad.status_code == 401
        locked = client.post("/auth/validate", json={"token": "initial-pass-1"})
        assert locked.status_code == 429

        # Reset limiter, verify wrong current_password is rejected (401)
        auth_rate_limiter.clear()
        wrong_change = client.post(
            "/auth/change-password",
            json={"current_password": "not-the-password", "new_password": "new-pass-2"},
        )
        assert wrong_change.status_code == 401

        # Trigger lockout via wrong logins, then set password via pairing code redeem (as user did on Get Token)
        for _ in range(auth_rate_limiter.max_failures):
            client.post("/auth/validate", json={"token": "wrong-pass"})
        assert client.post("/auth/validate", json={"token": "initial-pass-1"}).status_code == 429

        gen_res = client.post(
            "/auth/generate-pairing-code",
            headers={
                "host": "127.0.0.1:8000",
                "origin": "http://127.0.0.1:5173",
                "X-Sunday-Provisioning-Secret": "test-ipc-secret-123",
            },
        )
        assert gen_res.status_code == 200
        pair_res = client.post(
            "/auth/redeem-pairing-code",
            json={"pairing_code": gen_res.json()["pairing_code"], "password": "reset-pass-2"},
            headers={"host": "127.0.0.1:8000", "origin": "http://127.0.0.1:5173"},
        )
        assert pair_res.status_code == 200

        # Lockout is cleared immediately after setting password via pairing, so change-password succeeds right away
        change_res = client.post(
            "/auth/change-password",
            json={"current_password": "reset-pass-2", "new_password": "final-pass-3"},
        )
        assert change_res.status_code == 200
        assert change_res.json()["updated"] is True

        # New password succeeds on /auth/validate while old password fails
        val_res = client.post("/auth/validate", json={"token": "final-pass-3"})
        assert val_res.status_code == 200
        assert val_res.json()["auth_method"] == "password"
        old_res = client.post("/auth/validate", json={"token": "reset-pass-2"})
        assert old_res.status_code == 401
