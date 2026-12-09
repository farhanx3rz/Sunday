# Sunday Desktop Authentication & Token Management

**Version:** Milestone 02C / Authentication UI  
**Target:** Sunday Desktop Client & Core Backend  
**Security Level:** High / Local Loopback & Protected API  

---

## 1. Overview & Architecture

Sunday implements a single, durable, cryptographic token authentication system. Sunday Core remains the sole authority for identity, task orchestration, and model routing. Plaintext tokens are never stored in the database or logged in plain text.

### Key Components

1. **Persistent Token Registry:**
   - Stored in the durable database (`api_tokens` table) with SHA-256 cryptographic hashes.
   - Survived backend restarts without losing valid sessions.
   - Tracks client identity, device ID, device name, creation timestamp, last used timestamp, and use counts.

2. **One-Time Pairing Code Provisioning (First-Time Setup):**
   - Resolves the issue where a backend on startup generates an initial token that cannot be safely handed to the frontend.
   - Generates a cryptographically secure 20-byte (40-character hex) pairing code (`/auth/generate-pairing-code`).
   - Short TTL (5 minutes), single-use only, atomically consumed (`/auth/redeem-pairing-code`).
   - Protected by loopback checks, Host/Origin headers (DNS rebinding prevention), and brute-force rate limiters (3 failures / 5 min window $\rightarrow$ 10 min lockout).
   - Generates and returns a permanent API token directly to the frontend exactly once.

3. **Secure Desktop Credential Storage:**
   - Desktop frontend leverages the native OS Credential Manager (Windows Credential Manager via Tauri `keyring`).
   - Tokens survive app restarts and page reloads safely without leaking into localStorage.

4. **Token Validation & Rotation:**
   - Connect tab validates existing tokens via `/auth/validate` before updating desktop credentials.
   - Authenticated sessions can rotate credentials atomically via `/auth/rotate`, immediately invalidating old tokens.

---

## 2. Setup & Workflows

### 2.1 First-Time Device Setup (Get Token Tab)

1. Launch the Sunday Backend.
2. Launch the Sunday Desktop application.
3. On the login screen, select the **Get Token** tab.
4. Click **Generate Pairing Code** (or view the code output on the backend console on startup).
5. Confirm the device name and click **Redeem & Connect**.
6. The backend issues a unique API token for this device, persists its hash, and securely stores the credential in Windows Credential Manager.
7. Save the revealed token in a secure password manager as a backup, then click **Continue to Sunday**.

### 2.2 Standard Connection (Connect Tab)

1. Launch Sunday Desktop.
2. Enter your existing API Token into the **API Token** field.
3. Click **Connect**.
4. The token is validated against `/auth/validate` and saved in Windows Credential Manager.

### 2.3 Token Rotation

1. From the **Connect** tab (or Settings within Sunday), click **Rotate Token**.
2. A confirmation dialog explains that the previous token will immediately stop working.
3. Upon confirmation, `/auth/rotate` revokes the old token hash and issues a fresh one.
4. The new token is displayed masked with reveal and copy controls.

### 2.4 Lost-Token Recovery

If a user loses their token and is locked out:
1. Access the host running the Sunday backend.
2. Trigger pairing code generation locally via curl or startup logs:
   ```bash
   curl -X POST http://127.0.0.1:8000/auth/generate-pairing-code
   ```
3. Use the newly issued pairing code in the **Get Token** tab to issue a new credential for the desktop.

---

## 3. Threat Model & Security Controls

| Threat | Defense / Mitigation |
| :--- | :--- |
| **Who can provision a device?** | Only users on the local machine loopback (`127.0.0.1`, `localhost`). Non-local IP addresses receive HTTP 403 Forbidden. |
| **DNS Rebinding & Remote Scripts** | The provisioning endpoint enforces loopback `Host` and allowed `Origin` headers (Tauri or localhost). Arbitrary web origins are rejected. |
| **Stolen Pairing Code** | Pairing codes have a strict 5-minute expiry, are single-use only, and cannot be redeemed from external networks. Rate limiting locks out brute-force attempts. |
| **Stolen Token** | Individual tokens can be immediately revoked via `/auth/revoke` or rotated via `/auth/rotate` without affecting other devices. |
| **Database Compromise** | Database contains only SHA-256 token hashes. Plaintext tokens cannot be derived from stored hashes. |
| **Backend Restart** | Valid tokens remain valid; revoked tokens remain revoked. |
| **Database Failure** | Token verification fails securely (HTTP 500) rather than silently falling back to insecure in-memory credentials. |

---

## 4. Endpoints Summary

- `POST /auth/generate-pairing-code`: Generate short-lived pairing code (loopback only).
- `POST /auth/redeem-pairing-code`: Atomically redeem pairing code and issue API token (loopback only).
- `POST /auth/validate`: Verify if an existing token is valid.
- `POST /auth/rotate`: Revoke active token and issue new token (authenticated).
- `POST /auth/revoke`: Revoke token (authenticated).
- `GET /auth/devices`: List registered devices and token metadata (authenticated).

