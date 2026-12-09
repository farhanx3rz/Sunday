# Sunday Core Integration Map & Execution Flow

**Status:** Verified Architecture  
**Date:** 2026-11-10  
**Authority:** Sunday Core  

---

## 1. Executive Summary

Sunday Core serves as the single, unbypassable authority governing all execution across the platform. Neither local models nor cloud APIs act as autonomous agents; they are strictly invoked as bounded reasoning resources under explicit policy constraints.

This document establishes the single coherent execution flow connecting user intake, authentication, task persistence, operating mode resolution, privacy classification, model routing, worker dispatch, cancellation, and event publishing.

---

## 2. End-to-End System Integration Flow

```mermaid
flowchart TD
    User([User / Desktop UI]) -->|1. Bearer Token Auth| API[FastAPI Gateway: app.py]
    API -->|2. Verify Credentials & Rate Limits| Security[Security: PersistentTokenStore & RateLimiter]
    Security -->|3. Validated Request| Intake[Request Intake /tasks]
    Intake -->|4. Submit TaskCreate| Orchestrator[Sunday Core Orchestrator]

    subgraph "Sunday Core Orchestration Authority"
        Orchestrator -->|5. Atomic Create & Recover| TaskStore[(TaskStore: SqlTaskStore / InMemory)]
        Orchestrator -->|6. Publish Event| EventBus[EventPublisher / Persistent Events]
        Orchestrator -->|7. Authorize Action| PolicyEngine[ExecutionPolicy: ALLOW / REQUIRE_APPROVAL / DENY]
        Orchestrator -->|8. Schedule Bounded Job| Worker[Worker Queue: Bounded Concurrency]
    end

    subgraph "Intelligence & Model Routing Foundation"
        Worker -->|9. Dispatch Inference| Gateway[ModelGateway: Single Inference Chokepoint]
        Gateway -->|10. Check Egress Boundary| NetPolicy[CentralizedNetworkPolicy & OFFLINE LOCK]
        Gateway -->|11. Classify Task & Privacy| Classifier[TaskClassifier: Non-Downgrade Hierarchy]
        Gateway -->|12. 9 Hard Constraints| Router[ModelRouter: Deterministic Ranking]
        Router -->|13. Select Candidate| Adapter[ProviderAdapter: Ollama / OpenAI / Anthropic]
    end

    Adapter -->|14. Local Loopback or External API| ModelEngine([Local Ollama Devstral / Cloud Model])
    ModelEngine -->|15. Stream Token Chunks| Gateway
    Gateway -->|16. Record Audit Trace| TraceRepo[(RoutingTraceRepository: Zero Prompt Storage)]
    Gateway -->|17. Return Completion| Worker
    Worker -->|18. Verify & Persist Outcome| Orchestrator
    Orchestrator -->|19. Publish Final Status| EventBus
    EventBus -->|20. WebSocket Events /events| User
```

---

## 3. Detailed Step-by-Step Lifecycle

### Step 1: Intake & Authentication
1. All client requests enter via `backend/sunday/api/app.py`.
2. `require_auth` verifies bearer tokens against `PersistentTokenStore` (`sunday_tokens.db`).
3. Failed attempts increment the IP/token sliding-window counter in `RateLimiter`. Repeated failures yield HTTP 429.

### Step 2: Task Submission & Persistence
1. `Orchestrator.submit(task_create)` generates an immutable UUID.
2. The task is persisted atomically using `AsyncTaskManager` and `TaskStore` (either `SqlTaskStore` with PostgreSQL/SQLite or `InMemoryTaskStore`).
3. An `EventType.TASK_CREATED` event is persisted before publication.

### Step 3: Policy Authorization
1. `ExecutionPolicy` evaluates task type and parameters against security rules.
2. If `REQUIRE_APPROVAL`, task transitions to `WAITING_APPROVAL` and emits an approval request.
3. If `DENY`, task transitions immediately to `FAILED`.
4. If `ALLOW`, task transitions to `QUEUED`.

### Step 4: Worker Dispatch & Task Tracking
1. `Worker` monitors the queue up to `max_concurrency` (default 4).
2. The task transitions to `RUNNING`.
3. Cancellation tokens are tracked; if cancelled by user, the worker aborts execution and marks the task `CANCELLED`.

### Step 5: Intelligence & Network Policy Enforcement
1. When inference is required, the task calls `ModelGateway`.
2. `CentralizedNetworkPolicy` inspects destination host and active `OFFLINE LOCK`. Non-loopback calls are blocked immediately if locked or in `LOCAL` mode.
3. `TaskClassifier` analyzes prompt category and enforces the **non-downgrade privacy hierarchy**. Sensitive content is prevented from routing to cloud models.
4. `ModelRouter` executes 9 hard candidate filters and ranks eligible models deterministically.
5. If the selected provider experiences a transient error, the gateway initiates policy-controlled fallback (never weakening privacy, capped at 2 retries).

### Step 6: Completion, Recovery & Audit
1. Completion tokens are yielded or returned as `GenerationResult`.
2. `RoutingTraceRecord` logs candidate scores, selected provider, latency, and tokens without storing raw prompt or completion texts.
3. Upon task completion, the orchestrator updates status to `COMPLETED` and emits `TASK_COMPLETED`.
4. If the process crashes or restarts, `Orchestrator.initialize()` identifies tasks in `RUNNING` or `VERIFYING` state and moves them safely to `INTERRUPTED`.

---

## 4. Automatic Document Intelligence & Markdown Normalization

Sunday integrates Microsoft MarkItDown natively behind `backend/sunday/files/` (`MarkItDownConversionAdapter`, `parse_document_file`, `parse_document_bytes`, `parse_document_url`) without exposing third-party converter types or requiring manual skill invocation:

1. **Automatic Source Detection:** `detect_source_type()` classifies incoming uploads, local paths, and URLs across PDF, DOCX, PPTX, XLSX, HTML, CSV, Markdown/Text, EPUB, archives, images, audio, and YouTube links.
2. **Pre-Flight Containment & Fallbacks:** Local files pass `PathSafetyGuard` (when on paired PC worker), `enforce_file_size_limit`, OOXML/ZIP bomb (`enforce_archive_bounds`) and XXE (`enforce_xml_safety`) checks, PDF active-feature inspection, and HTML hidden-DOM/script sanitization before conversion. Native Sunday adapters retain page/slide/sheet/row locators and serve as automatic fallbacks if MarkItDown fails or is unavailable.
3. **Permission-Gated Capabilities:** Network/YouTube URL conversion (`document_allow_network_conversion`), image OCR (`document_allow_ocr`, routed to local `RapidOCR`), and audio transcription (`document_allow_audio_transcription`, routed to local `Faster-Whisper`) default to `False` and are enforced by `Settings`, `PermissionBroker`, `BrowserNetworkGuard`, and `OFFLINE LOCK`. Third-party MarkItDown plugins remain disabled (`enable_plugins=False`).
4. **Downstream Consumption:** Structured `markdown_content`, `citations`, `source_sha256`, and untrusted warnings (`TrustLevel.UNTRUSTED_DOCUMENT`, `is_authority=False`) feed directly into `/conversation/stream`, `AdaptiveCycleController` summarization/Q&A synthesis, and `CognitiveMemoryBridge.ingest_parsed_document()` for hybrid retrieval and Knowledge Graph indexing.

---

## 5. Architectural Invariant Verifications

- [x] **No Circular Dependencies:** Verified via package import audits.
- [x] **No Duplicate Gateways:** Single `ModelGateway` instance managed via dependency injection.
- [x] **No Duplicate Task State Machines:** Sunday Core `Orchestrator` owns all state transitions.
- [x] **No Independent Provider Selection:** All model operations route through `ModelGateway`.
- [x] **No Hidden Cloud Fallback:** `ModelGateway` fallback revalidates 9 hard constraints.
- [x] **No Untracked Long-Running Jobs:** Handled via bounded `Worker` with task UUID mappings.
- [x] **No Unhandled Cancellation:** Explicit cancel endpoints cleanly interrupt running tasks.
- [x] **No Task Marked Successful Before Verification:** Status remains `RUNNING` until handler returns without exception.

