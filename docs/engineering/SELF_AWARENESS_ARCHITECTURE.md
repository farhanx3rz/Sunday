# Sunday Self-Awareness Architecture

## 1. Core Design Principle
Sunday separates **Personal Memory** (what it knows about the user), **Host System Profile** (real-time hardware, OS, display, storage, runtime, and coding CLI awareness), **Capability Registry** (what Sunday is designed to do), **System Health Monitor** (runtime operational evidence), **Self-Model** (authoritative interpretation of current state), and **Introspection** (answering capability/hardware/limitation questions from reality, never LLM guesswork).

## 2. Subsystems
1. **`backend/sunday/core/system_profile.py` (`SystemProfiler` / `HostSystemProfile`)**:
   - Collects OS, architecture, hostname, Python version, CPU model/core counts/load, RAM, GPU/VRAM (via `nvidia-smi` with Windows CIM fallback), storage disks, display resolutions (`mss`), battery state, installed runtimes (`git`, `node`, `npm`, `docker`, `ollama`, `ffmpeg`, `python`, `pwsh`), detected coding CLIs, and connected `DeviceEnvironment` manifests.
   - Uses thread-safe dual-tier caching (`300s` static, `15s` dynamic) and strict subprocess timeouts so profiling never blocks chat or planning.
2. **`backend/sunday/cognition/capability_registry.py` (`CapabilityRegistry`)**:
   - Validates `CapabilitySpec` schemas, prevents duplicate registrations, supports versioned updates and removal, and records `CapabilityChangeRecord` events to `capability_events` in PostgreSQL.
   - `discover_builtin_capabilities()` registers all core Sunday subsystems (`conversation.core`, `reasoning.cognitive_brain`, `memory.long_term`, `intelligence.model_routing`, `voice.stt`, `voice.tts`, `voice.cloud_tts`, `system.host_awareness`, `companion.screen_teaching`, `coding.orchestrator`, `channels.messaging`, `proactive.morning_deck`, `autonomy.governance`) plus all dynamically discovered `ToolRegistry` contracts (`system.core_tools`, `files.operations`, `pc.automation`, `terminal.sessions`, `process.management`, `windows.administration`, `browser.automation`, `desktop.automation`, `vision.perception`, `research.web_intelligence`, `automation.scheduler`, `skills.workflows`).
   - `resolve_capability_for_tool()` maps any tool ID to its owning `CapabilitySpec.id` for `ToolExecutor` and `Orchestrator`.
3. **`backend/sunday/core/health_monitor.py` (`SystemHealthMonitor`)**:
   - Runs bounded, cached health checks across `postgresql`, `pgvector`, `memory`, `local_inference`, `cloud_inference`, `pc_worker`, `voice_stt`, `voice_tts`, `voice_cloud_tts`, `file_operations`, `browser_runtime`, `windows_uia`, and `vision_runtime`.
   - Accepts passive failure/recovery signals (`record_passive_signal`).
4. **`backend/sunday/cognition/self_model.py` (`SelfModelGenerator` / `SelfModel`)**:
   - Produces `SelfModel` combining `identity`, `capabilities` (distinguishing `registered`, `configured`, `available`, `operational`, `authorized`, `verified`, and `competence`), `operational_state`, `system_profile`, `limitations`, `diagnostics`, and `learning_summary`.
   - Provides `SelfModel.compact_awareness_block()` for always-on compact awareness in `/conversation/stream` and `SelfModel.relevant_context_for(query)` for `AdaptiveCycleController` cognitive planning.
5. **`backend/sunday/cognition/experience_learner.py` (`ExperienceLearningStore` & `wire_self_awareness_consumers`)**:
   - Subscribes `ExperienceLearningStore`, `CalibratedCompetenceModel`, and `EarnedAutonomyLedger` to `AuthoritativeOutcomePublisher` at startup.
   - Tracks mistake lifecycles (`active` -> `mitigated` -> `resolved`, re-activating on regression) and reinforces verified successes while strictly excluding `not_verified` outcomes.
6. **`backend/sunday/cognition/self_diagnostics.py` (`SelfDiagnosticsEngine`)**:
   - Synthesizes dependency health, unavailable/degraded capabilities, empirical unreliability/staleness, recurring failure clusters, calibration drift, and autonomy L0 demotions into structured root causes and prioritized fixes (`GET /system/intelligence/diagnostics`).
7. **`backend/sunday/cognition/task_confidence.py` (`TaskConfidenceAssessor`)**:
   - Evaluates pre-task readiness, hard blockers, empirical competence, Beta-Binomial calibration, earned autonomy, and relevant past lessons (`POST /system/intelligence/assess-task` and `AdaptiveCycleController` pre-flight).
8. **`backend/sunday/cognition/introspection.py` (`IntrospectionEngine`)**:
   - Grounded responder for capability, host hardware/spec, offline-readiness, PC/file/browser/desktop/vision control, companion teaching, coding orchestrator, messaging channels, research/scheduler/skills/proactive/voice, diagnostics/fixes, task confidence, learned experience, and change-history queries (`GET /system/intelligence/introspect`).
