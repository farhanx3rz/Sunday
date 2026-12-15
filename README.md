# Sunday

[![CI](https://github.com/farhanx3rz/Sunday/actions/workflows/ci.yml/badge.svg)](https://github.com/farhanx3rz/Sunday/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](./LICENSE)

**A local-first, privacy-centric Agentic AI workstation & multi-device companion** powered by a **Python 3.12 / FastAPI** control plane, **LLM orchestration**, **Hybrid RAG (`BM25 + pgvector`)**, an out-of-process **Windows PC execution worker**, a **Rust / Tauri v2 + React 18 + TypeScript + Three.js** desktop studio, and a **Capacitor Android** mobile app.

> **Security Posture:** Sunday binds to **`127.0.0.1` (localhost) only** by default and starts in **`Restricted` autonomy** (SHA-256 hash-bound human approvals before sensitive actions). Pre-built installers live under **GitHub Releases** with `SHA256SUMS.txt` instead of being tracked in git history.

---

## Showcase

### 1. Full Feature Tour

![Sunday Feature Tour — HoloCore, Approvals, Memory, Routing, Security & 3D Studio Canvas](./docs/assets/features-tour.gif)

### 2. Operating Modes & 3D HoloCore Visualizer (`Local` · `Online` · `Auto`)

![Sunday Operating Modes — Local Amber, Online Blue, and Auto Tri-Color](./docs/assets/mode-change.gif)

- **Local Mode (Amber):** Runs strictly offline on local LLMs (`Ollama`, `SenseNova`, `llama.cpp`) with zero external cloud model egress.
- **Online Mode (Electric Blue):** Routes through configured cloud LLM APIs (`Grok / xAI`, `DeepSeek`, `Google Gemini`, `OpenAI`, `Anthropic`, `vLLM`, `SGLang`).
- **Auto Mode (Tri-Color Mix — Warm Orange + Electric Blue + White):** Dynamically evaluates and routes every prompt across local and frontier models using task complexity, tool-calling / structured-output / vision capabilities, privacy sensitivity, and latency telemetry.

### 3. Memory Graph, Atlas & Hermes Working Memory

![Sunday Memory Graph & Atlas](./docs/assets/memory-atlas.jpg)

### 4. Product Screenshots

| Desktop Studio & 3D HoloCore | Floating 2D/3D Studio Canvas (`<<<DRAW>>>` + `<<<FIGURE3D>>>`) |
|---|---|
| ![Desktop Studio & 3D HoloCore](./docs/assets/dashboard-holocore.png) | ![Floating 2D/3D Studio Canvas](./docs/assets/canvas-3d-studio.png) |

| Tasks & SHA-256 Approvals | Models & Multi-Provider Routing |
|---|---|
| ![Tasks & SHA-256 Approvals](./docs/assets/tasks-approvals.png) | ![Models & Multi-Provider Routing](./docs/assets/models-routing.png) |

| System Security & Paired PC Worker | Dynamic Top-Screen Notch Companion |
|---|---|
| ![System Security & Paired PC Worker](./docs/assets/security-autonomy.png) | ![Dynamic Top-Screen Notch Companion](./docs/assets/notch-companion.png) |

**Mobile Companion (`React 18` + `Capacitor Android`):**

![Sunday Mobile Companion](./docs/assets/mobile-companion.png)

---

## Tech Stack & Engineering Highlights

| Domain | Technologies & Standards |
|---|---|
| **Backend & API** | Python 3.12, FastAPI, Uvicorn, Pydantic v2, SQLAlchemy (Async), Alembic (`197` REST, SSE & WebSocket routes across `app.py` and 10 routers) |
| **Agentic AI & LLM Orchestration** | 9-stage Cognitive Execution Cycle, Context Window Paging, Multi-Provider ModelGateway, Tool Calling, Autonomous Replanning & Verification (`OutcomeVerifier`) |
| **RAG & Memory Architecture** | Hybrid Retrieval (`BM25` lexical + `pgvector` dense embeddings), PostgreSQL, SQLite WAL, Graph Entity Synthesis, Privacy-Scoped Context Filtering |
| **Security & Zero-Trust Boundaries** | SHA-256 Approval Hash Binding, `OfflineLock` Kill-Switch, Windows Firewall Rule Enforcement, PBKDF2/Fernet Encrypted Vault, Rate Limiting, `PathSafetyGuard` |
| **Browser & OS Automation** | Playwright (Headless/Headed + SSRF/DNS-Rebinding `BrowserNetworkGuard`), Windows UIA (`pywinauto`), `PrintWindow`/`mss` Screen Capture, `RapidOCR` |
| **Voice & Speech AI** | `Faster-Whisper` Local Speech-to-Text (STT), `Kokoro` ONNX Text-to-Speech (TTS), Speech-First Companion Mode, Always-On Wake Word & Hold-to-Talk (`Alt+S`) Overlay Orb |
| **Frontend & Cross-Platform** | React 18, TypeScript, Vite, Tailwind CSS, `@base-ui/react`, Geist / Geist Mono Variable, Three.js / WebGL2 (Custom GLSL Shaders, HDR Bloom & Studio 3D `FIGURE3D`), Modular Rust / Tauri v2 (`Sunday.exe` + Notch, Canvas & Arc Dock Overlays), Capacitor Android (`Sunday-Mobile.apk`) |
| **DevOps & Quality Assurance** | Docker, Docker Compose, Caddy Reverse Proxy (Auto HTTPS + OTA), GitHub REST & Reddit Ingestion, 10-Job CI Release Gate (`pytest`, live `pgvector`, live Docker sandbox, `cargo check`, `Vitest`, Android Gradle) |

---

## Architecture Overview

Sunday separates **reasoning & policy authority** from **local OS execution**:

> *The model proposes → Policy authorizes (`PermissionBroker` + SHA-256 approvals) → Core dispatches (`DeviceTaskEnvelope`) → The PC worker executes a bounded lease → The environment provides verifiable evidence.*

```mermaid
flowchart LR
    subgraph Clients["Clients (Synced via REST · SSE · WebSocket /events)"]
        Desktop["Desktop App<br/>Tauri + React + 3D HoloCore"]
        Overlay["Dynamic Notch & Canvas<br/>Notch · 2D/3D Draw DSL · Arc Dock"]
        Mobile["Mobile Companion<br/>Capacitor Android + PWA"]
        Orb["Wake Word Orb<br/>Overlay + Alt+S PTT"]
    end

    subgraph Core["Sunday Core (FastAPI Control Plane · 197 Routes)"]
        API["API & Auth<br/>Bearer + Password/PIN + CORS"]
        Cog["9-Stage Cognitive Cycle<br/>Planner · Replanner · Verifier"]
        Router["ModelGateway & Router<br/>Auto Ollama Discovery + B1 Calibration"]
        Policy["Security & Policy<br/>OfflineLock · PermissionBroker · A1 Ledger"]
        Memory["Durable Memory<br/>SQLite WAL / PostgreSQL + pgvector"]
        Research["Research & Skills & Cron<br/>GitHub · Reddit · Web · Scheduler"]
    end

    subgraph Worker["Paired Windows PC Worker (Separate Process · 48 Capabilities)"]
        WS["WSS /devices/connect<br/>Bounded Task Lease + Env Isolation"]
        Tools["Files · Playwright Browser · Windows UIA · Vision OCR"]
    end

    Clients <--> API
    API --> Cog --> Router
    Cog --> Policy --> Worker
    Cog <--> Memory
    Cog --> Research
    WS --> Tools
```

### Core Architectural Layers

| Layer | Location | Highlights |
|---|---|---|
| **Control Plane & API** | `backend/sunday/api/` | FastAPI REST, SSE & WebSocket endpoints (`/tasks`, `/conversation/stream`, `/companion/*`, `/canvas/*`, `/proactive/*`, `/memory/*`, `/models/*`, `/devices/*`, `/skills/*`, `/schedules/*`, `/system/autonomy/*`). |
| **Cognitive Engine** | `backend/sunday/cognition/` | Modular 9-stage adaptive execution cycle (`cycle.py`, `cycle_helpers.py`, `cycle_planning.py`, `cycle_replanning.py`, `cycle_synthesis.py`), context paging (`ContextWindowManager`), checkpointed resume, bounded replanning, and `OutcomeVerifier`. |
| **Intelligence & Routing** | `backend/sunday/intelligence/` | Modular `ModelGateway` (`model_gateway.py`, `embeddings.py`, `provider_sync.py`, `policy_access.py`, `escalation.py`), automatic local Ollama discovery, per-mode preferences (`local` / `online` / `auto`), cooldown tracking, and calibration feedback. |
| **Earned Autonomy (`A1–B2`)** | `backend/sunday/autonomy/` | **A1:** `L0–L3` Trust Ledger with SHA-256 hash chain & kill-switch. **A2:** Multi-surface execution chains. **B1:** Brier competence calibration. **B2:** Shadow dry-runs with auto-disablement. |
| **Paired PC Worker** | `apps/pc-worker/` | Out-of-process Windows agent communicating over authenticated `WSS` with secret-scrubbed subprocess execution (`_scrubbed_worker_env`), `PathSafetyGuard`, and **48** local OS capabilities (`15` Filesystem, `14` Browser, `13` Desktop UIA, `4` Vision + `worker.diagnostics` & `system.run_command`). |
| **Desktop Studio** | `apps/desktop/` | Modular Tauri v2 Rust shell (`src-tauri/src/{main,state,supervisor,auth,backend_api,overlays,win32}.rs`) managing **6 desktop windows** (`main`, `orb`, `ring`, `notch`, `canvas`, `dock`) + React 18 + Base UI + Geist Variable + Three.js WebGL2 HDR HoloCore, **Dynamic Top-Screen Notch**, **Floating 2D/3D Canvas Overlay**, **Arc Dock**, consolidated `components/charts/` telemetry, Wake Word Orb, and Command Palette (`Ctrl+K`). |
| **Mobile Companion** | `apps/mobile/` | React 18 + Base UI + Geist Variable + Capacitor Android companion with live WebSocket sync, shared conversations, hash-bound task approvals, Tri-Color `CoreSphere`, live host STT/TTS controls, and OTA bundle updates. |

---

## Key Features

### Intelligence, Routing & Hybrid Execution
- **Automatic Local Model Detection:** Detects installed Ollama models on startup (preferring tool-capable / coding / vision models) and creates an intelligent routing plan automatically — zero manual config needed on a fresh PC.
- **Multi-Provider Gateway:** Supports `Ollama`, `SenseNova`, `llama.cpp`, `vLLM`, `SGLang`, `Grok (xAI)`, `DeepSeek`, `OpenAI`, `Anthropic`, `Google Gemini`, and `NVIDIA NIM`.
- **Direct Chat Autonomy & Live Steps:** In `Full Autonomy`, chat prompts execute multi-step actions directly with live `PLAN` · `ACT` · `OBSERVE` · `SYNTHESIZE` cards streamed via SSE.

### Modular Tool Ecosystem
- **Cloud Tools:** `memory.*` (core append/replace, archival insert/search), `research.*` (`plan`, `run`, `verify_citations`, `github_search`, `github_read`, `reddit_search`, `reddit_thread`), `skills.*` (`list`, `inspect`), `scheduler.list_schedules`, `vision.ground_element`, and `system.*`.
- **Filesystem & Documents (`files.*`):** Safe staging (`.sunday_staging`) with atomic commits/rollback, ZIP/XML prompt-injection guards, and PDF, DOCX, XLSX, PPTX, CSV, HTML extraction.
- **Browser Automation (`browser.*`):** Headless/headed Playwright with `BrowserNetworkGuard` (SSRF, DNS-rebinding & redirect blocking), isolated profiles, quarantined downloads, and explicit CAPTCHA/2FA handoff (zero bypass).
- **Windows Desktop UI (`desktop.*`):** Detached GUI launch (`chrome`, `msedge`, `notepad`, `explorer`), `pywinauto` UIA tree inspection, `FocusGuard`, Office aliases, and `ES_PASSWORD` read blocking.
- **Visual Perception (`vision.*`):** `PrintWindow` + `mss` screen capture, automatic pixel redaction, offline `RapidOCR`, and VLM element grounding.

### Memory & Knowledge System
- **Memory Atlas & 3D Graph:** Sunburst domain breakdown, Domain Balance Radar (`Volume` vs `Confidence`), Memory Composition chart, interactive 3D/2D entity graph, and `Cognify Graph` entity/relationship synthesis.
- **Hermes Working Memory:** Editable live blocks (`Human`, `Active Goals`, `Persona`, `Scratchpad`) curated across sessions.
- **Privacy-Scoped Retrieval:** Hybrid BM25 + dense vector search (`pgvector` / SQLite WAL) that filters private/sensitive memories automatically before cloud-model calls.

### Voice & Wake Word Orb
- **Always-On Wake Word & Hold-to-Talk (`Alt+S`):** Floating transparent desktop overlay (`WakeWordOrb`) supporting 4 screen corners, live mic audio visualizer, partial transcripts, inline execution steps, screen point-ring highlights, and mid-sentence voice/button **Stop** barge-in (`POST /voice/barge-in`).
- **Offline Speech Stack:** Local `Faster-Whisper` STT + local `Kokoro` TTS + loopback live mic capture (`/voice/live/*`).

### Dynamic Notch, Floating Canvas & Studio 3D Companion
- **Dynamic Top-Screen Notch (`apps/desktop/src/notch/NotchApp.tsx`):** Compact, always-on-top desktop pill that expands for quick chat, voice companion mode, active-screen/selection context capture, visual drawing toggles, proactive Morning Deck cards, one-click approvals, and live background task status.
- **Floating Screen Canvas & Studio 3D (`apps/desktop/src/canvas/`, `backend/sunday/voice/draw_dsl.py`):** Fullscreen transparent overlay driven by the `<<<DRAW ... >>>` and `<<<FIGURE3D ... >>>` DSL. Includes a **zero-`eval` CSP-safe `<<<FIGURE3D>>>` JS sandbox interpreter** (`apps/desktop/src/canvas/figure3dInterpreter.ts`) running under Tauri's strict `script-src 'self'` CSP, live screen spotlights, rings, arrows, progressive multi-board 2D whiteboards (`board`, `graph`, `timeline`, `reference_card`), and interactive Three.js Studio 3D models (`lathe`, `extrude`, `pipe`, `gear`, `spring`, `blob` SDFs) with `f.tick` kinematics, `f.beat` voice-synced teaching, and subtle Web Audio foley (`foleyAudio.ts`).
- **Guided Screen Walkthroughs & Arc Dock (`backend/sunday/api/routers/companion.py`, `apps/desktop/src/dock/`):** Captures foreground window, OCR, and selection context (`context_harvester.py`), steps through multi-section pages with explicit user permission before auto-scrolling (`guided_walkthrough.py`, `scroll_and_stale_tracker.py`, `take_back_guard.py`), and surfaces background task handoffs in a slide-in **Arc Dock**.
- **Proactive Morning Deck & Standing Context (`backend/sunday/proactive/`, `standing_context.py`):** Foreground-aware nudges, meeting countdowns, standing context ledger, and learned how-tos (`/proactive/*`, `/memory/how-tos`).

### Coding Workspace Orchestrator & Messaging Channels
- **Multi-Pane Coding Workspace Orchestrator (`backend/sunday/coding_orchestrator/`):** Isolated Git worktree workspaces with secret redaction and optional Docker coding-sandbox isolation.
- **Messaging Channels Gateway (`backend/sunday/channels/`):** Unified inbound/outbound channel adapters for **Telegram**, **Discord**, **Slack**, **WhatsApp**, and generic webhooks.

### Security, Network & Prompt-Injection Model
- **Localhost Default + TLS for Mobile ([docs/SECURITY.md](./docs/SECURITY.md)):** Sunday Core binds to **`127.0.0.1:8000`** by default (`--host 127.0.0.1`). Never expose plain `http://` over LAN (`0.0.0.0`) because bearer tokens and passwords would travel in cleartext. CORS uses an explicit origin allowlist (no default RFC1918 LAN wildcard), passwords require 8+ characters, Quick PINs are 8-digit single-use with 3-failure invalidation, and Mobile enforces HTTPS for remote hosts (`AndroidKeyStore` encrypted token storage). For the Mobile companion, terminate HTTPS using [deploy/cloud/Caddyfile](./deploy/cloud/Caddyfile) or use an encrypted WireGuard / Tailscale / `adb reverse` tunnel.
- **Restricted by Default + Injection Guards:** Sunday defaults to **Restricted** autonomy (SHA-256 hash-bound human approvals before sensitive actions). When using **Full Autonomy**, untrusted web/browser/document content is scanned for hidden CSS/script/comment prompt injections (`ContentExtractor`, `scan_untrusted_document_text`, `sanitize_browser_evidence`), redacted of leaked cookies/tokens, marked `is_authority=False`, and verified by [`tests/security/test_prompt_injection_guards.py`](./tests/security/test_prompt_injection_guards.py).
- **Strict Offline Lock:** One-click kill switch that blocks cloud model calls and outbound browser/network egress at policy level (`CentralizedNetworkPolicy`) and Windows Firewall level (`Sunday_Offline_Lock_Block_Egress`), paired with `PathSafetyGuard` protection over OS & SSH/key directories and a PBKDF2/Fernet encrypted credential vault.

### Recommended Starter Vertical Slice ([docs/ARCHITECTURE.md](./docs/ARCHITECTURE.md))
To deploy or extend Sunday reliably, verify this core path end to end before enabling broader surfaces:
1. Start Core on `127.0.0.1:8000` with automatic local Ollama detection (`GET /system/status`).
2. Submit one task from chat in **`Restricted`** mode.
3. Review the SHA-256 proposal hash and click **Approve**.
4. Execute one staged file operation (`files.write_file` / `files.read_text` in `.sunday_staging`).
5. Confirm post-execution evidence via `OutcomeVerifier`.

---

## Quick Install (GitHub Releases — 2 Minutes)

Pre-built installers live under **[GitHub Releases (`v1.0.0`)](https://github.com/farhanx3rz/Sunday/releases/tag/v1.0.0)** alongside `SHA256SUMS.txt` so you can verify downloads before running (never checked into git history):

1. **Windows Desktop (`Sunday.exe`):** Download [`Sunday.exe`](https://github.com/farhanx3rz/Sunday/releases/download/v1.0.0/Sunday.exe) and [`SHA256SUMS.txt`](https://github.com/farhanx3rz/Sunday/releases/download/v1.0.0/SHA256SUMS.txt), verify with `certutil -hashfile Sunday.exe SHA256`, then launch.
   - Starts the local backend bound to **`127.0.0.1:8000`** with a random first-run secret and auto-detects installed Ollama models.
   - Prompts for **Your Name** and **Sunday Password** on first startup.
2. **Android Mobile (`Sunday-Mobile.apk`):** Download [`Sunday-Mobile.apk`](https://github.com/farhanx3rz/Sunday/releases/download/v1.0.0/Sunday-Mobile.apk) and verify its SHA-256 checksum.
   - Connect over **HTTPS** via [deploy/cloud/Caddyfile](./deploy/cloud/Caddyfile) in front of `127.0.0.1:8000` (with `.\start-sunday.ps1 -AllowLan` only when LAN access is explicitly needed), or tunnel securely via WireGuard / Tailscale / `adb reverse tcp:8000 tcp:8000`.

---

## Running from Source

### Prerequisites
- **Python 3.12+**
- **[Ollama](https://ollama.com/)** (recommended local model: `ollama pull qwen3.5:9b` or `ollama pull qwen2.5:7b`)
- **Node.js 22+** and **Rust** (only required when rebuilding the Desktop/Android binaries)

### 1. Backend (Localhost Default + Pinned Dependencies)
```bash
pip install -r backend/requirements.txt
# Optional local voice / STT / TTS / wake-word dependencies:
# pip install -r backend/requirements-voice.txt
cd backend
python -m uvicorn sunday.api.app:app --host 127.0.0.1 --port 8000
```

Or use the Windows single-command launcher (binds `127.0.0.1:8000` and auto-generates a random first-run `SUNDAY_SECRET_KEY`):
```powershell
.\start-sunday.ps1            # localhost-only (default)
.\start-sunday.ps1 -AllowLan  # opt-in LAN bind (pair with Caddy HTTPS)
```

### 2. Desktop App (Tauri + React)
```bash
cd apps/desktop
npm install
npm run dev                   # development
npx tauri build --no-bundle   # release Sunday.exe
```

### 3. Mobile Companion (Capacitor Android)
```bash
cd apps/mobile
npm install
npm run build
npx cap sync android
cd android && ./gradlew assembleDebug
```

---

## Repository Structure, CI & Licensing

- **CI Pipeline:** [.github/workflows/ci.yml](./.github/workflows/ci.yml) enforces a 10-job release gate on every push and PR: backend security/cognition/persistence/memory/gauntlet suites, live PostgreSQL + `pgvector` Alembic verification, live Docker coding-sandbox escape/network/FS tests, PC Worker boundary checks, full Desktop `Vitest` + `Vite` build, Windows Rust/Tauri `cargo check`, and Mobile `Vitest` + `Vite` + Capacitor Android compilation.
- **Documentation:** [docs/ARCHITECTURE.md](./docs/ARCHITECTURE.md) · [docs/SECURITY.md](./docs/SECURITY.md) · [docs/architecture/sunday-core-integration-map.md](./docs/architecture/sunday-core-integration-map.md)
- **License & Third-Party Audit:** Licensed under the [MIT License](./LICENSE). Every absorbed/evaluated project under `third_party/` uses permissive MIT, Apache-2.0, or BSD-3-Clause terms (zero GPL/AGPL) — audited in [THIRD_PARTY_NOTICES.md](./THIRD_PARTY_NOTICES.md).

```text
Sunday/
├── .github/                   # CI workflow + issue templates
├── LICENSE                    # MIT License
├── THIRD_PARTY_NOTICES.md     # Full third_party/ license & provenance audit
├── docs/                      # Architecture, Security model & visual assets
├── start-sunday.ps1 / .bat    # Local Windows launcher (127.0.0.1:8000)
├── docker-compose.yml         # Self-hosted backend + pgvector stack
├── backend/sunday/            # FastAPI core, 9-stage cognition, ModelGateway, A1-B2 autonomy,
│                              # RAG memory, proactive companion, Draw DSL, research, skills, worker adapters
├── apps/
│   ├── desktop/               # Tauri v2 + React 18 + Three.js HoloCore, Notch, Canvas & Arc Dock UI
│   ├── mobile/                # React 18 + Capacitor Android companion
│   └── pc-worker/             # Out-of-process Windows execution agent
├── deploy/cloud/              # Dockerfile, production compose & Caddyfile HTTPS proxy
└── tests/                     # Unit, security (prompt-injection), persistence & E2E suites
```
