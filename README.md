# Sunday

[![CI](https://github.com/farhanx3rz/Sunday/actions/workflows/ci.yml/badge.svg)](https://github.com/farhanx3rz/Sunday/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](./LICENSE)

Most AI desktop assistants force a bad trade-off: either ship every prompt, screen, and file to a cloud black box, or hand an autonomous loop unrestricted shell access to your workstation. **Sunday** solves that by separating **reasoning and policy authority** (a FastAPI control plane bound to `127.0.0.1:8000` in `Restricted` mode by default) from **local OS execution** (an out-of-process Windows PC worker that only executes policy-checked, SHA-256 hash-bound leases).

---

## Demo

![Sunday Feature Tour — Dashboard, Tasks & Approvals, Memory Graph, Models & Routing, Security, and 3D Canvas](./docs/assets/features-tour.gif)

---

## Three Strongest Verified Features

### 1. Local-First Model Routing & Application-Level Offline Lock

Sunday discovers installed local `Ollama` models on startup and routes across `Local` (no cloud model egress), `Auto`, and `Online` (`Grok`, `DeepSeek`, `Gemini`, `NVIDIA NIM`, `OpenAI`, `Anthropic` via OpenAI-compatible/provider adapters). Engaging **Offline Lock** enforces `CentralizedNetworkPolicy` and `SocketInterceptor` to block outbound external connections, and `PUT /system/modes` rejects switching to `online` or `auto` with HTTP `409` while locked.

![Switching between Local, Online, and Auto operating modes in the 3D HoloCore dashboard](./docs/assets/mode-change.gif)

| Desktop Dashboard & 3D HoloCore | Models & Multi-Provider Routing |
|---|---|
| ![Desktop Dashboard with 3D HoloCore visualizer, Operating Mode, Autonomy Mode, Model Gateway, Task Orchestrator, and Offline Lock toggle](./docs/assets/dashboard-holocore.png) | ![Models and Routing view showing deterministic ModelGateway routing preview, routing preferences, Ollama health, and discovered model catalog](./docs/assets/models-routing.png) |

### 2. Policy-Gated PC Execution with SHA-256 Approvals

Sunday starts in `Restricted` mode. Actions are evaluated by `PermissionBroker` and require explicit human approval bound to the proposal's SHA-256 hash before the out-of-process PC worker executes them. File writes stage inside `.sunday_staging` with `PathSafetyGuard` checks (caller-supplied `base_dir` cannot widen explicit `restricted_roots`), and batch approval decisions reject any unrecognized action instead of defaulting to approve.

| Tasks & Command Queue | System Security & Paired PC Worker |
|---|---|
| ![Tasks and Command view with chat composer, quick action pills, live activity queue, and waiting_approval task status](./docs/assets/tasks-approvals.png) | ![System and Security view showing localhost endpoint, WebSocket /events status, paired PC worker device controls, and credential vault](./docs/assets/security-autonomy.png) |

### 3. Durable Memory & Cross-Device Sync

Hybrid `BM25` + dense vector retrieval (SQLite WAL locally; `pgvector` support in schema) stores conversation history, graph entities, and editable working-memory blocks while filtering private entries out of cloud-routed prompts. The `Tauri v2 + React` desktop studio and `Capacitor Android` mobile web client stay synchronized over authenticated REST, SSE, and account-scoped WebSocket `/events`.

| Memory Graph Atlas | Mobile Companion (React + Capacitor Android) |
|---|---|
| ![Memory Graph Atlas view showing sunburst breakdown, domain balance radar, memory composition chart, Hermes working memory, and node inspector](./docs/assets/memory-atlas.jpg) | ![Mobile Companion showing Home and CoreSphere, Live Chat and Voice, and Active Tasks and Approvals screens](./docs/assets/mobile-companion.png) |

---

## Other Verified Features

- **Dynamic Top-Screen Notch & Quick Approvals:** Always-on-top desktop pill (`apps/desktop/src/notch/`) surfacing inline `files.write` approve/reject controls, screen summary actions, and `Alt+S` push-to-talk.
- **Floating 2D/3D Canvas Overlay:** Transparent overlay (`apps/desktop/src/canvas/`) driven by `<<<DRAW>>>` and a zero-`eval` `<<<FIGURE3D>>>` interpreter (`figure3dInterpreter.ts`) for interactive 3D diagrams and 2D flowcharts.
- **9-Stage Cognitive Cycle & Earned Autonomy:** Context window paging, checkpointed task resumption, bounded replanning, `OutcomeVerifier`, and the `A1–B2` trust ledger (`backend/sunday/cognition/`, `backend/sunday/autonomy/`).
- **Document Parsing & Browser Safety Guards:** Extraction for PDF, DOCX, XLSX, PPTX, CSV, and HTML (`MarkItDown` pipeline); `BrowserNetworkGuard` SSRF/DNS-rebinding checks and prompt-injection sanitization for untrusted web/document content (`tests/security/test_prompt_injection_guards.py`).
- **Declarative Skills, Scheduler & Messaging Gateway:** Phase 9 reusable skills, Phase 10 scheduler, and `24` messaging channel adapter schemas with DM pairing and hash-bound approval parsing (tested in-memory).
- **Desktop & Mobile Frontends + Rust Shell:** React 18, TypeScript, Vite, `@base-ui/react`, Three.js, and Tauri v2 (`6` desktop windows: `main`, `orb`, `ring`, `notch`, `canvas`, `dock`).

| Dynamic Top-Screen Notch | Floating 2D/3D Canvas Overlay |
|---|---|
| ![Dynamic Top-Screen Notch showing inline files.write Approve/Reject prompt, Summarize screen, Draw diagram, Explain highlight, and Alt+S voice composer](./docs/assets/notch-companion.png) | ![Floating 2D/3D Canvas overlay rendering a 3D ring model alongside a 2D 9-Stage Cognitive Pipeline whiteboard diagram](./docs/assets/canvas-3d-studio.png) |

---

## Experimental (Implemented, Not Live-Tested in Local Audit)

These components exist in the repository and pass unit/mocked checks where applicable, but were **not** executed live against real external services or privileged host resources during the audit:

- **Elevated Windows Firewall OS enforcement** (`Sunday_Offline_Lock_Block_Egress` rule creation/removal via `netsh`).
- **Live PostgreSQL + `pgvector`** migrations and vector queries (SQLite Alembic upgrade/downgrade is verified locally; live PostgreSQL runs in CI).
- **Live Docker coding-sandbox isolation** (unit-tested locally; live container escape tests run in CI).
- **Live paid cloud LLM API calls** (`Grok`, `DeepSeek`, `OpenAI`, `Anthropic`, `Gemini`, `NVIDIA NIM`).
- **Live hardware mic/speaker audio** (`Faster-Whisper` STT and `Kokoro` ONNX TTS).
- **Live messaging bot/webhook delivery** (Telegram, Discord, Slack, WhatsApp, etc.).
- **Native Android APK build & `AndroidKeyStore`** (web UI Vitest suite runs locally; Gradle compile runs in CI).
- **Production deployment stack** (`deploy/cloud/Caddyfile`, `docker-compose.production.yml`).

---

## Tech Stack

| Layer | Technologies |
|---|---|
| **Backend & API** | Python 3.12, FastAPI, Uvicorn, Pydantic v2, SQLAlchemy (Async), Alembic (`186` HTTP paths / `205` operations + WebSockets) |
| **AI & Retrieval** | Ollama (local discovery), OpenAI-compatible provider adapters, Hybrid RAG (`BM25` + dense embeddings), Tool Registry (`96` tools: `78` paired-device, `18` cloud) |
| **Security** | Bearer token auth, PBKDF2 password hashing, 8-digit single-use Quick PIN, SHA-256 hash-bound approvals, `PermissionBroker`, `PathSafetyGuard`, `CentralizedNetworkPolicy`, `BrowserNetworkGuard` |
| **Desktop & Native** | React 18, TypeScript, Vite, Tailwind CSS, `@base-ui/react`, Three.js, Rust, Tauri v2 (`apps/desktop/src-tauri`, `crates/sunday_native`) |
| **Mobile** | React 18, TypeScript, Vite, `@base-ui/react`, Capacitor Android (`apps/mobile`) |
| **PC Worker** | Separate Python process (`apps/pc-worker`), WebSocket lease protocol, Playwright, `pywinauto` (Windows UIA), `mss` / `PrintWindow`, `RapidOCR` |
| **Data & DevOps** | SQLite WAL, PostgreSQL + `pgvector`, Docker, Docker Compose, Caddy, GitHub Actions (`13` CI jobs) |

---

## Architecture

```text
Clients (Tauri Desktop · Notch · 2D/3D Canvas · Arc Dock · Capacitor Android)
        │  REST · SSE · WebSocket /events  (127.0.0.1:8000 · Bearer + Password/8-digit PIN)
        ▼
Sunday Core (backend/sunday/)
  ├── api/             # FastAPI app, leaf runtime module, and modular routers
  ├── cognition/       # 9-stage cycle, context paging, replanning, OutcomeVerifier
  ├── intelligence/    # ModelGateway, Ollama discovery, routing modes & calibration
  ├── autonomy/        # A1–B2 trust ledger, execution chains, Brier calibration
  ├── memory/          # Hybrid BM25 + vector retrieval, privacy filtering, working memory
  └── security/        # OfflineLock policy, PermissionBroker, SHA-256 ApprovalStore
        │  Authenticated WSS /devices/connect (bounded task leases)
        ▼
Paired PC Worker (apps/pc-worker/) — Filesystem staging, Playwright, Windows UIA, RapidOCR
```

See [docs/ARCHITECTURE.md](./docs/ARCHITECTURE.md) and [docs/SECURITY.md](./docs/SECURITY.md) for details.

---

## Quick Install & Running from Source

- **Pre-built releases:** Download `Sunday.exe` and `Sunday-Mobile.apk` with `SHA256SUMS.txt` from [GitHub Releases (`v1.0.0`)](https://github.com/farhanx3rz/Sunday/releases/tag/v1.0.0).
- **Backend (Python 3.12+):**
  ```bash
  pip install -r backend/requirements.txt
  cd backend
  python -m uvicorn sunday.api.app:app --host 127.0.0.1 --port 8000
  ```
  On Windows: `.\start-sunday.ps1` (binds `127.0.0.1:8000`; use `-AllowLan` only behind TLS/VPN such as [deploy/cloud/Caddyfile](./deploy/cloud/Caddyfile)).
- **Desktop (`apps/desktop`):** `npm install && npm run dev` (or `npx tauri build --no-bundle`)
- **Mobile (`apps/mobile`):** `npm install && npm run build && npx cap sync android`

---

## Testing & CI

[.github/workflows/ci.yml](./.github/workflows/ci.yml) runs **12 CI jobs plus the `rsi-release-gate` release gate** (13 jobs total):
- Backend security, prompt-injection, cognition, routing, persistence, memory, gauntlet, and full discovery suites
- Live `PostgreSQL + pgvector` Alembic upgrade/downgrade verification
- Live Docker coding-sandbox isolation tests
- PC worker boundary and protocol tests
- Windows host security, desktop, and voice tests
- Desktop `TypeScript + Vitest + Vite` build, Windows Rust `cargo check`, and Mobile `Vitest + Vite + Android Gradle` compile

Local verification example:
```bash
PYTHONPATH="backend;apps/pc-worker" pytest tests/unit/test_code_hygiene.py tests/unit/test_conversation_intent.py tests/security tests/phase2 tests/cognition -q
cd apps/desktop && npm test
cd ../mobile && npm test
```

---

## Known Limitations

- Local safe audits did not exercise live elevated Windows Firewall rules, live cloud LLM APIs, physical microphone/speaker hardware, live messaging bots, or live PostgreSQL/Docker servers (listed under **Experimental** above).
- Non-loopback deployments require an HTTPS reverse proxy (e.g., Caddy) or VPN tunnel (WireGuard/Tailscale); do not expose plain HTTP on `0.0.0.0`.
- `Sunday` is primarily developed and verified on Windows; macOS/Linux desktop automation parity is limited.

---

## Design Decisions

_(To be added.)_

---

## License & Third-Party Notices

Licensed under the [MIT License](./LICENSE). Third-party attributions and provenance are tracked in [THIRD_PARTY_NOTICES.md](./THIRD_PARTY_NOTICES.md) (`third_party/licenses/` and `third_party/manifests/sources.yaml`).
