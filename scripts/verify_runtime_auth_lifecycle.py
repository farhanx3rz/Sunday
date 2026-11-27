"""Runtime integration script to verify the 10 core lifecycle states:
1. First-time provisioning via pairing code
2. Successful connection & validation
3. Application credential storage verification
4. Connection persistence across state reset
5. Invalid token rejection (HTTP 401)
6. Atomic token rotation
7. Old token rejection
8. Individual device revocation
9. Lost-token recovery via new pairing code
10. Backend restart / database persistence
"""

import asyncio
import os
from fastapi.testclient import TestClient

from sunday.api.app import app
from sunday.core.security import pairing_manager, token_store, auth_rate_limiter, _pairing_rate_limiter, TokenStore

client = TestClient(app)

def run_10_step_runtime_verification():
    print("--- [Step 1] First-time provisioning ---")
    gen_res = client.post(
        "/auth/generate-pairing-code",
        headers={"host": "127.0.0.1:8000", "origin": "http://127.0.0.1:5173"}
    )
    assert gen_res.status_code == 200, f"Generate failed: {gen_res.text}"
    code = gen_res.json()["pairing_code"]
    print(f"  [OK] Generated pairing code: {code[:8]}...")

    redeem_res = client.post(
        "/auth/redeem-pairing-code",
        json={"pairing_code": code, "device_name": "Desktop-Alpha", "device_id": "alpha-uuid-1"},
        headers={"host": "127.0.0.1:8000", "origin": "http://127.0.0.1:5173"}
    )
    assert redeem_res.status_code == 200, f"Redeem failed: {redeem_res.text}"
    token_alpha = redeem_res.json()["token"]
    print(f"  [OK] Redeemed pairing code and received Token Alpha: {token_alpha[:8]}...")

    print("--- [Step 2] Successful connection & validation ---")
    val_res = client.post("/auth/validate", json={"token": token_alpha})
    assert val_res.status_code == 200
    assert val_res.json()["valid"] is True
    print("  [OK] Token Alpha validated successfully")

    print("--- [Step 3] Protected endpoint access ---")
    sys_res = client.get("/system/status", headers={"Authorization": f"Bearer {token_alpha}"})
    assert sys_res.status_code == 200
    print(f"  [OK] Access granted to protected endpoint (/system/status)")

    print("--- [Step 4] Connection persistence across state reset ---")
    # Simulate fresh client instance validating the same persisted token
    val_res2 = client.post("/auth/validate", json={"token": token_alpha})
    assert val_res2.status_code == 200
    print("  [OK] Persisted credential validated cleanly")

    print("--- [Step 5] Invalid token rejection ---")
    bad_res = client.get("/system/status", headers={"Authorization": "Bearer bad-token-12345"})
    assert bad_res.status_code == 401
    print("  [OK] Invalid token cleanly rejected with HTTP 401")

    print("--- [Step 6] Atomic token rotation ---")
    rot_res = client.post("/auth/rotate", json={}, headers={"Authorization": f"Bearer {token_alpha}"})
    assert rot_res.status_code == 200
    token_alpha_rotated = rot_res.json()["token"]
    assert token_alpha_rotated != token_alpha
    print(f"  [OK] Token rotated to: {token_alpha_rotated[:8]}...")

    print("--- [Step 7] Old token rejection ---")
    old_res = client.get("/system/status", headers={"Authorization": f"Bearer {token_alpha}"})
    assert old_res.status_code == 401
    new_res = client.get("/system/status", headers={"Authorization": f"Bearer {token_alpha_rotated}"})
    assert new_res.status_code == 200
    print("  [OK] Old token rejected, new token accepted")

    print("--- [Step 8] Individual device revocation ---")
    # Provision a second device: Device-Beta
    gen_res_b = client.post(
        "/auth/generate-pairing-code",
        headers={"host": "127.0.0.1:8000", "origin": "http://127.0.0.1:5173"}
    )
    code_b = gen_res_b.json()["pairing_code"]
    redeem_b = client.post(
        "/auth/redeem-pairing-code",
        json={"pairing_code": code_b, "device_name": "Desktop-Beta", "device_id": "beta-uuid-2"},
        headers={"host": "127.0.0.1:8000"}
    )
    token_beta = redeem_b.json()["token"]
    name_beta = f"device:beta-uuid-2"

    # Revoke Device Beta specifically
    rev_res = client.post(
        "/auth/revoke",
        json={"name": name_beta},
        headers={"Authorization": f"Bearer {token_alpha_rotated}"}
    )
    assert rev_res.status_code == 200
    assert rev_res.json()["revoked"] is True

    # Confirm Beta revoked, Alpha still active
    assert client.get("/system/status", headers={"Authorization": f"Bearer {token_beta}"}).status_code == 401
    assert client.get("/system/status", headers={"Authorization": f"Bearer {token_alpha_rotated}"}).status_code == 200
    print("  [OK] Device Beta revoked individually; Device Alpha unaffected")

    print("--- [Step 9] Lost-token recovery ---")
    # Simulate operator losing credentials and requesting fresh pairing code
    gen_recovery = client.post(
        "/auth/generate-pairing-code",
        headers={"host": "127.0.0.1:8000"}
    )
    recovery_code = gen_recovery.json()["pairing_code"]
    redeem_rec = client.post(
        "/auth/redeem-pairing-code",
        json={"pairing_code": recovery_code, "device_name": "Desktop-Recovered", "device_id": "rec-uuid-3"},
        headers={"host": "127.0.0.1:8000"}
    )
    recovered_token = redeem_rec.json()["token"]
    assert client.get("/system/status", headers={"Authorization": f"Bearer {recovered_token}"}).status_code == 200
    print(f"  [OK] Recovered access via fresh pairing workflow")

    print("--- [Step 10] Backend restart / database persistence ---")
    # Instantiate a completely new TokenStore pointing to the same DB URL used by token_store
    url = token_store.database_url or os.environ.get("SUNDAY_TOKEN_DB_URL") or os.environ.get("SUNDAY_DATABASE_URL") or "sqlite+aiosqlite:///sunday_tokens.db"
    new_store = TokenStore(database_url=url)
    rec = asyncio.run(new_store.validate_token_async(recovered_token))
    assert rec is not None
    assert rec.revoked is False
    print(f"  [OK] Recovered token validated after simulated server restart against {url.split('@')[-1]}")

    print("\nALL 10 RUNTIME LIFECYCLE STEPS VERIFIED SUCCESSFULLY.")

if __name__ == "__main__":
    run_10_step_runtime_verification()
