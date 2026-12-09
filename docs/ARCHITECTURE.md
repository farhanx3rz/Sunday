# Sunday Architecture

Sunday separates **control-plane reasoning and policy** from **local OS execution**:

> **Model proposes → Policy authorizes (`PermissionBroker` + SHA-256 approvals) → Core dispatches (`DeviceTaskEnvelope`) → PC Worker executes bounded lease → `OutcomeVerifier` checks evidence.**

## Recommended Starting Vertical Slice

If you are deploying or extending Sunday for reliability first, start with this single vertical slice before enabling broader surfaces (voice orb, 3D atlas, background schedules):

1. **Auth & Localhost Core (`127.0.0.1:8000`):** Start FastAPI Core with local Ollama auto-detected (`GET /system/status`, `POST /auth/validate`).
2. **Chat → Restricted Plan:** Send a task in chat (`POST /tasks` with `autonomy_mode="restricted"`).
3. **Cryptographic Approval:** Inspect the SHA-256 proposal hash and approve (`POST /tasks/{id}/approvals/{aid}/approve`).
4. **One Safe File Action:** Execute a staged `files.write_file` / `files.read_text` through `LocalFilesystemWorkerAdapter` and `.sunday_staging`.
5. **Post-Execution Verification:** Confirm `OutcomeVerifier` verifies the artifact on disk and records the execution chain.

Only once that vertical slice passes end to end should you enable **Full Autonomy**, Playwright browser automation, or background schedules.

## Repository Layout

- `backend/sunday/api/` — FastAPI HTTP + SSE + WebSocket control plane (`routers/` + `app.py`)
- `backend/sunday/cognition/` — Modular 9-stage adaptive cycle (`cycle.py`, `cycle_helpers.py`, `cycle_planning.py`, `cycle_replanning.py`, `cycle_synthesis.py`), context window paging, bounded replanning, `OutcomeVerifier`, and `DockerCodingSandbox`
- `backend/sunday/intelligence/` — Multi-provider `ModelGateway` (`model_gateway.py`, `embeddings.py`, `provider_sync.py`, `policy_access.py`, `escalation.py`), Ollama auto-detection & routing
- `backend/sunday/autonomy/` — `L0–L3` Earned Autonomy trust ledger (`A1`), verified chain (`A2`), Brier calibration (`B1`), shadow runs (`B2`)
- `backend/sunday/memory/` — Hybrid BM25 + dense vector (`pgvector` / SQLite WAL) memory + Hermes blocks
- `backend/sunday/research/` — Web, GitHub, and Reddit research pipeline with strict citation grounding
- `apps/desktop/` — Modular Tauri v2 Rust shell (`src-tauri/src/{main,state,supervisor,auth,backend_api,overlays,win32}.rs`) + React 18 + Base UI + Geist Variable + Three.js HoloCore UI
- `apps/mobile/` — React 18 + Base UI + Capacitor Android + PWA companion
- `apps/pc-worker/` — Isolated out-of-process Windows device worker
- `deploy/cloud/` — Dockerfiles, production compose, and Caddy HTTPS reverse proxy
