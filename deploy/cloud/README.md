# Sunday Cloud Core & PC Worker Deployment, Pairing, and Recovery Guide

## Architecture Summary

- **Cloud Core (`backend/sunday/`)** is the canonical authority for accounts, tasks, plans, approvals, model routing, and device leases.
- **PostgreSQL** (`0015_device_dispatch_payload` head, `pgvector 0.5.1`) stores all canonical task, memory, personal profile, capability, approval, device, lease, and deduplicated receipt records.
- **Desktop (`apps/desktop/`)** is a thin authenticated UI client (Tauri + React) connecting over HTTPS/WSS in production or loopback HTTP/WS in local development.
- **PC Worker (`apps/pc-worker/`)** is a least-privilege Windows agent (`sunday-pc-worker.exe`) connecting **outbound** over TLS/WSS (`/devices/connect`). It exposes 48 registered capabilities (`15` Filesystem, `14` Browser, `13` Desktop UIA, `4` Vision + `worker.diagnostics` & `system.run_command`), opens no inbound ports, stores no provider secrets (stripping Core secrets via `_scrubbed_worker_env()`), and maintains a bounded Fernet/DPAPI-encrypted disk cache (`worker_cache_<device_id>.enc`) for crash recovery.

## Cloud Core Deployment

1. Configure environment secrets (PostgreSQL credentials, `SUNDAY_SECRET_KEY` >= 32 chars, `SUNDAY_ALLOWED_ORIGINS` without `*`). Never bake secrets into images or desktop bundles.
2. Run database migrations before trafficcutover:
   ```bash
   PYTHONPATH=/app/backend SUNDAY_DATABASE_URL="postgresql+asyncpg://user:pass@host:5432/sunday" \
     python -m alembic -c backend/sunday/db/alembic/alembic.ini upgrade head
   ```
3. Launch production stack behind a TLS-terminating reverse proxy:
   ```bash
   docker compose -f deploy/cloud/docker-compose.production.yml up -d --build
   ```
4. Verify readiness and health:
   ```bash
   curl -fsS http://127.0.0.1:8000/health
   curl -fsS http://127.0.0.1:8000/health/ready
   ```

## Owner-Approved Device Pairing & Credential Management

1. From an authenticated desktop session (Security panel -> **Paired PC Worker Devices** -> **Generate Pairing Code**), or via `POST /devices/pairing-challenges`, generate a one-time challenge ID and 5-minute secret.
2. Enroll the PC worker via `POST /devices/enroll` (`{"challenge_id": ..., "challenge": ..., "name": "My Workstation"}`), receiving `device_id`, `credential_epoch=1`, and one-time `credential`.
3. Store the worker credential in Windows Credential Manager (never plaintext disk files or CLI args):
   ```python
   from sunday_worker.security import store_device_credential
   store_device_credential(credential)
   ```
4. Rotate credentials via **Rotate Key** (`POST /devices/{device_id}/rotate-credential`) or immediately revoke via **Revoke** (`POST /devices/{device_id}/revoke`), which increments `credential_epoch`, closes active WebSockets, and cancels pending leases.

## PC Worker Packaging & Startup

Build the standalone 64-bit Windows executable (`apps/pc-worker/dist/sunday-pc-worker.exe`):
```powershell
python scripts/build_pc_worker_exe.py
.\apps\pc-worker\dist\sunday-pc-worker.exe --version
.\apps\pc-worker\dist\sunday-pc-worker.exe --health-check
```

Start the worker against Cloud Core (must run inside an interactive user session when interactive capabilities are added; Session 0 is blocked for interactive tools):
```powershell
$env:SUNDAY_WORKER_CLOUD_URL = "wss://cloud.example.com/devices/connect"
$env:SUNDAY_WORKER_DEVICE_ID = "<enrolled-device-uuid>"
$env:SUNDAY_WORKER_CREDENTIAL_EPOCH = "1"
.\apps\pc-worker\dist\sunday-pc-worker.exe
```

## Crash Recovery & Idempotency Behaviour

- Worker persists `pre_execution` atomically before tool execution and `completed_pending_upload` atomically before sending `device.result` over WSS, encrypted with a per-device key in Windows Credential Manager (`Sunday/WorkerCacheKey/<device_id>`).
- **Crash before execution**: Cloud Core reconciles and re-delivers valid unacknowledged leases on `DeviceHello`.
- **Crash during execution (`idempotent=False`)**: Worker recovers `pre_execution` -> `interrupted_unknown_outcome`, reports `success=false` (`crash_recovery_outcome_unknown_non_idempotent`) on reconnect, and **never** re-executes.
- **Crash during execution (`idempotent=True`)**: Worker recovers to `interrupted_safe_to_retry` for safe lease retry.
- **Crash after execution / before ack**: Worker flushes the persisted `DeviceTaskResult` (`message_id` preserved) on reconnect without re-executing; Cloud Core deduplicates via `dispatch_receipts`.

## Windows OFFLINE LOCK Elevated Verification

Run from an Administrator PowerShell prompt to verify both AppContainer containment and Windows Defender Firewall `ENFORCED` / tamper-detection (`FAILED`) states against `sunday-pc-worker.exe`:
```powershell
.\scripts\verify_offline_lock_elevated.ps1
```
