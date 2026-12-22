# Sunday

[![CI](https://github.com/farhanx3rz/Sunday/actions/workflows/ci.yml/badge.svg)](https://github.com/farhanx3rz/Sunday/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](./LICENSE)

Most AI desktop assistants force a bad trade-off: either ship every prompt, screen, and file to a cloud black box, or hand an autonomous loop unrestricted shell access to your workstation. **Sunday** solves that by separating **reasoning and policy authority** (a FastAPI control plane bound to `127.0.0.1:8000` in `Restricted` mode by default) from **local OS execution** (an out-of-process Windows PC worker that only executes policy-checked, SHA-256 hash-bound leases).

---

## Demo

![Sunday Demo — HoloCore, SHA-256 Approvals, Memory Graph, Mode Routing & 3D Studio Canvas](./docs/assets/features-tour.gif)

<details>
<summary>More screenshots (Desktop Studio, Approvals, Routing & Mobile Companion)</summary>

| Desktop Studio & 3D HoloCore | Tasks & SHA-256 Approvals |
|---|---|
| ![Desktop Studio & 3D HoloCore](./docs/assets/dashboard-holocore.png) | ![Tasks & SHA-256 Approvals](./docs/assets/tasks-approvals.png) |

| Models & Multi-Provider Routing | Mobile Companion (Android) |
|---|---|
| ![Models & Multi-Provider Routing](./docs/assets/models-routing.png) | ![Mobile Companion](./docs/assets/mobile-companion.png) |

</details>

---

## Three Things That Work Reliably

1. **Local-first model routing & strict Offline Lock**
   - Discovers installed local `Ollama` models on startup and switches cleanly between `Local` (zero external egress), `Auto`, and `Online` (`Grok`, `DeepSeek`, `Gemini`, `NVIDIA NIM`).
   - Engaging **Offline Lock** blocks cloud model calls and outbound browser/network requests at both application policy level (`CentralizedNetworkPolicy`) and Windows Firewall level (`Sunday_Offline_Lock_Block_Egress`).

2. **Policy-gated PC execution with SHA-256 approvals**
   - Starts in `Restricted` mode: sensitive actions require explicit human approval bound to the proposal's SHA-256 hash before the out-of-process PC worker runs them.
   - File writes stage in `.sunday_staging` with atomic commit/rollback and `PathSafetyGuard` protection; browser actions run through Playwright behind `BrowserNetworkGuard` (SSRF/DNS-rebinding protection and explicit CAPTCHA/2FA handoff).

3. **Cross-device desktop + mobile sync with durable memory**
   - A `Tauri v2 + React` desktop studio and `Capacitor Android` mobile companion stay synced over authenticated REST, SSE, and WebSocket `/events` (`127.0.0.1:8000` default bind, password + 8-digit Quick PIN auth, optional Caddy HTTPS or WireGuard/Tailscale for mobile).
   - Hybrid `BM25 + pgvector` (PostgreSQL) / SQLite WAL memory filters private/sensitive entries out of cloud-routed prompts automatically.

---

## Architecture & Repository Layout

```text
User / Clients (Tauri Desktop · Dynamic Notch & Canvas · Capacitor Android)
        │  REST · SSE · WebSocket /events  (127.0.0.1:8000 · Bearer + Password/8-digit PIN)
        ▼
Sunday Core (backend/sunday/)
  ├── api/             # Core FastAPI app + modular routers (auth, conversation_stream, devices, models_routing, system_modes, voice, companion, ...)
  ├── cognition/       # 9-stage adaptive cycle, context paging, replanning, OutcomeVerifier
  ├── intelligence/    # ModelGateway, Ollama discovery, per-mode routing, cooldowns & calibration
  ├── autonomy/        # A1-B2 trust ledger, execution chain ledger, Brier calibration, shadow dry-runs
  ├── memory/          # Hybrid BM25 + pgvector / SQLite WAL store, Hermes working-memory blocks
  └── security/        # OfflineLock, PermissionBroker, SHA-256 ApprovalStore, PathSafetyGuard
        │  Authenticated WSS /devices/connect (bounded task leases)
        ▼
Paired PC Worker (apps/pc-worker/) — Filesystem staging, Playwright browser, Windows UIA, RapidOCR
```

See [docs/ARCHITECTURE.md](./docs/ARCHITECTURE.md) and [docs/SECURITY.md](./docs/SECURITY.md) for the full design and threat model.

---

## Quick Install & Running from Source

- **Pre-built releases:** Download `Sunday.exe` and `Sunday-Mobile.apk` with `SHA256SUMS.txt` from [GitHub Releases (`v1.0.0`)](https://github.com/farhanx3rz/Sunday/releases/tag/v1.0.0).
- **Backend (Python 3.12+):**
  ```bash
  pip install -r backend/requirements.txt
  cd backend
  python -m uvicorn sunday.api.app:app --host 127.0.0.1 --port 8000
  ```
  Or on Windows: `.\start-sunday.ps1` (binds `127.0.0.1:8000`; use `-AllowLan` only behind TLS/VPN).
- **Desktop (`apps/desktop`):** `npm install && npm run dev` (or `npx tauri build --no-bundle`)
- **Mobile (`apps/mobile`):** `npm install && npm run build && npx cap sync android`

---

## Testing & CI

[.github/workflows/ci.yml](./.github/workflows/ci.yml) runs **12 CI jobs plus the `rsi-release-gate` release gate** (13 jobs total) across Ubuntu and Windows runners:
- Backend security, prompt-injection, cognition, routing, persistence, memory, gauntlet, and full discovery suites
- Live `PostgreSQL + pgvector` Alembic upgrade/downgrade verification
- Live Docker coding-sandbox isolation tests
- PC worker boundary/protocol tests, Windows host security/desktop/voice tests
- Desktop `TypeScript + Vitest + Vite` build, Windows Rust `cargo check`, and Mobile `Vitest + Vite + Android Gradle` compile

---

## License & Third-Party Notices

Licensed under the [MIT License](./LICENSE). Third-party attributions and provenance are tracked in [THIRD_PARTY_NOTICES.md](./THIRD_PARTY_NOTICES.md) (`third_party/licenses/` and `third_party/manifests/sources.yaml`).
