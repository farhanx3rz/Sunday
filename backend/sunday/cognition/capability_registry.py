"""Dynamic Capability Registry & Standardized Discovery Contract for Sunday.

Provides:
- Validated CapabilitySpec schema for tools, subsystems, providers, and future plugins.
- Thread-safe CapabilityRegistry preventing duplicate/conflicting registrations.
- Standardized, allowlisted capability discovery (startup + runtime registration/removal).
- Durable capability change history backed by capability_events table.
"""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
import json
import logging
import re
import threading
from typing import Any, Callable, Dict, List, Optional, Sequence
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

logger = logging.getLogger("sunday.cognition.capability_registry")

_ID_PATTERN = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$")


class CapabilityStatus(str, Enum):
    REGISTERED = "registered"
    AVAILABLE = "available"
    OPERATIONAL = "operational"
    DEGRADED = "degraded"
    UNAVAILABLE = "unavailable"
    DISABLED = "disabled"
    UNAUTHORIZED = "unauthorized"
    UNKNOWN = "unknown"


class CapabilitySpec(BaseModel):
    """Structured metadata describing a Sunday capability."""

    id: str = Field(..., min_length=3, max_length=160)
    name: str = Field(..., min_length=2, max_length=160)
    description: str = Field(..., min_length=4, max_length=1000)
    category: str = Field(default="general", min_length=2, max_length=64)
    version: str = Field(default="1.0.0", min_length=1, max_length=32)
    provider: str = Field(..., min_length=2, max_length=160)
    tools: List[str] = Field(default_factory=list)
    dependencies: List[str] = Field(default_factory=list)
    permissions: List[str] = Field(default_factory=list)
    config_requirements: List[str] = Field(default_factory=list)
    health_check_id: Optional[str] = Field(default=None)
    requires_approval: bool = Field(default=False)
    offline_supported: bool = Field(default=True)
    limitations: List[str] = Field(default_factory=list)
    status: CapabilityStatus = Field(default=CapabilityStatus.REGISTERED)
    configured: bool = Field(default=True)
    authorized: bool = Field(default=True)
    verified: bool = Field(default=False)
    evidence: List[str] = Field(default_factory=list)
    registered_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    last_health_check_at: Optional[datetime] = Field(default=None)

    @field_validator("id")
    @classmethod
    def _validate_id(cls, v: str) -> str:
        clean = v.strip().lower()
        if not _ID_PATTERN.match(clean):
            raise ValueError(f"Invalid capability id '{v}'; must be dot-separated lowercase segments (e.g. 'browser.automation')")
        return clean


class CapabilityChangeRecord(BaseModel):
    """In-memory and DB-serializable capability change event."""

    event: str
    capability_id: str
    version: str
    source_module: str
    status: str
    details: Dict[str, Any] = Field(default_factory=dict)
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class CapabilityRegistry:
    """Authoritative central registry for Sunday capabilities and automatic discovery."""

    def __init__(self, session_factory: Optional[async_sessionmaker[AsyncSession]] = None) -> None:
        self._lock = threading.RLock()
        self._capabilities: Dict[str, CapabilitySpec] = {}
        self._history: List[CapabilityChangeRecord] = []
        self._session_factory = session_factory
        self._listeners: List[Callable[[CapabilityChangeRecord], None]] = []

    def set_session_factory(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        with self._lock:
            self._session_factory = session_factory

    def subscribe(self, callback: Callable[[CapabilityChangeRecord], None]) -> None:
        with self._lock:
            self._listeners.append(callback)

    def _record_event(
        self,
        *,
        event: str,
        cap: CapabilitySpec,
        details: Optional[Dict[str, Any]] = None,
    ) -> CapabilityChangeRecord:
        rec = CapabilityChangeRecord(
            event=event,
            capability_id=cap.id,
            version=cap.version,
            source_module=cap.provider,
            status=cap.status.value,
            details=details or {},
        )
        self._history.append(rec)
        if len(self._history) > 500:
            self._history = self._history[-500:]
        for cb in list(self._listeners):
            try:
                cb(rec)
            except Exception as exc:
                logger.debug("Ignored error in _record_event: %s", exc)
        return rec

    async def persist_event(self, rec: CapabilityChangeRecord) -> None:
        if self._session_factory is None:
            return
        try:
            from sunday.memory.models import CapabilityEvent

            async with self._session_factory() as session:
                session.add(
                    CapabilityEvent(
                        event_type=rec.event,
                        capability_id=rec.capability_id,
                        version=rec.version,
                        source_module=rec.source_module,
                        status=rec.status,
                        details_json=json.dumps(rec.details),
                    )
                )
                await session.commit()
        except Exception as exc:
            logger.debug("Capability event persistence skipped: %s", exc)

    def register(
        self,
        spec: CapabilitySpec | Dict[str, Any],
        *,
        allow_update: bool = False,
    ) -> CapabilitySpec:
        """Validate and register a capability. Rejects duplicates unless allow_update=True."""
        validated = spec if isinstance(spec, CapabilitySpec) else CapabilitySpec.model_validate(spec)
        with self._lock:
            existing = self._capabilities.get(validated.id)
            if existing is not None:
                if not allow_update:
                    raise ValueError(f"Capability '{validated.id}' is already registered")
                version_changed = existing.version != validated.version
                desc_changed = existing.description != validated.description
                self._capabilities[validated.id] = validated
                if version_changed or desc_changed:
                    self._record_event(
                        event="capability.updated",
                        cap=validated,
                        details={"previous_version": existing.version},
                    )
                return validated

            self._capabilities[validated.id] = validated
            self._record_event(
                event="capability.registered",
                cap=validated,
                details={"category": validated.category, "tools": validated.tools},
            )
            return validated

    def unregister(self, capability_id: str) -> bool:
        with self._lock:
            cap = self._capabilities.pop(capability_id.strip().lower(), None)
            if cap is None:
                return False
            self._record_event(event="capability.removed", cap=cap)
            return True

    def update_state(
        self,
        capability_id: str,
        *,
        status: CapabilityStatus,
        configured: Optional[bool] = None,
        authorized: Optional[bool] = None,
        verified: Optional[bool] = None,
        evidence: Optional[List[str]] = None,
        limitations: Optional[List[str]] = None,
    ) -> Optional[CapabilitySpec]:
        with self._lock:
            cap = self._capabilities.get(capability_id.strip().lower())
            if cap is None:
                return None
            prev_status = cap.status
            cap.status = status
            cap.last_health_check_at = datetime.now(timezone.utc)
            if configured is not None:
                cap.configured = configured
            if authorized is not None:
                cap.authorized = authorized
            if verified is not None:
                cap.verified = verified
            if evidence is not None:
                cap.evidence = evidence
            if limitations is not None:
                cap.limitations = limitations

            if prev_status != status:
                if status in {CapabilityStatus.DEGRADED, CapabilityStatus.UNAVAILABLE}:
                    self._record_event(
                        event="capability.degraded",
                        cap=cap,
                        details={"previous_status": prev_status.value, "evidence": cap.evidence},
                    )
                elif status == CapabilityStatus.OPERATIONAL and prev_status in {
                    CapabilityStatus.DEGRADED,
                    CapabilityStatus.UNAVAILABLE,
                }:
                    self._record_event(
                        event="capability.recovered",
                        cap=cap,
                        details={"previous_status": prev_status.value},
                    )
            return cap

    def resolve_capability_for_tool(self, tool_id: str) -> Optional[str]:
        """Resolve a tool_id to its registered CapabilitySpec.id, with standard namespace fallback."""
        tid = (tool_id or "").strip()
        if not tid:
            return None
        with self._lock:
            for cap in self._capabilities.values():
                if tid in cap.tools:
                    return cap.id

        if tid in {"system.info", "system.services", "system.packages", "system.notify"}:
            return "windows.administration"

        prefix = tid.split(".", 1)[0] if "." in tid else tid
        fallback_map = {
            "files": "files.operations",
            "browser": "browser.automation",
            "desktop": "desktop.automation",
            "vision": "vision.perception",
            "research": "research.web_intelligence",
            "scheduler": "automation.scheduler",
            "skills": "skills.workflows",
            "memory": "memory.long_term",
            "terminal": "terminal.sessions",
            "process": "process.management",
            "windows": "windows.administration",
            "worker": "pc.automation",
            "system": "system.core_tools",
        }
        return fallback_map.get(prefix)

    def get(self, capability_id: str) -> Optional[CapabilitySpec]:
        with self._lock:
            return self._capabilities.get(capability_id.strip().lower())

    def list_all(self, *, category: Optional[str] = None) -> List[CapabilitySpec]:
        with self._lock:
            items = list(self._capabilities.values())
            if category:
                items = [c for c in items if c.category.lower() == category.lower()]
            return sorted(items, key=lambda c: c.id)

    def get_change_history(self, limit: int = 50) -> List[CapabilityChangeRecord]:
        with self._lock:
            return list(reversed(self._history[-limit:]))

    async def load_persisted_history(self, limit: int = 50) -> List[CapabilityChangeRecord]:
        if self._session_factory is None:
            return self.get_change_history(limit=limit)
        try:
            from sunday.memory.models import CapabilityEvent

            async with self._session_factory() as session:
                stmt = select(CapabilityEvent).order_by(CapabilityEvent.created_at.desc()).limit(limit)
                rows = list((await session.execute(stmt)).scalars().all())
            out: List[CapabilityChangeRecord] = []
            for r in rows:
                try:
                    details = json.loads(r.details_json or "{}")
                except Exception:
                    details = {}
                out.append(
                    CapabilityChangeRecord(
                        event=r.event_type,
                        capability_id=r.capability_id,
                        version=r.version,
                        source_module=r.source_module,
                        status=r.status,
                        details=details,
                        timestamp=r.created_at,
                    )
                )
            return out if out else self.get_change_history(limit=limit)
        except Exception:
            return self.get_change_history(limit=limit)

    def discover_builtin_capabilities(
        self,
        *,
        tool_registry: Optional[Any] = None,
        extra_specs: Optional[Sequence[CapabilitySpec | Dict[str, Any]]] = None,
    ) -> List[CapabilitySpec]:
        """Discover built-in core subsystems and registered tools via trusted contracts."""
        discovered: List[CapabilitySpec] = []

        core_specs: List[Dict[str, Any]] = [
            {
                "id": "conversation.core",
                "name": "Conversational Interface",
                "description": "Multi-turn text and voice conversation with context continuity and streaming.",
                "category": "conversation",
                "version": "1.0.0",
                "provider": "sunday.api",
                "dependencies": ["local_inference"],
                "offline_supported": True,
            },
            {
                "id": "reasoning.cognitive_brain",
                "name": "Adaptive Cognitive Brain",
                "description": "9-stage bounded reasoning, planning, execution, evaluation, and replanning engine.",
                "category": "reasoning",
                "version": "1.0.0",
                "provider": "sunday.cognition",
                "dependencies": ["local_inference"],
                "offline_supported": True,
            },
            {
                "id": "memory.long_term",
                "name": "Living Personal Memory",
                "description": "PostgreSQL + pgvector hybrid memory with Cognee Knowledge Graph traversal and Hermes/MemGPT real-time working-memory self-editing.",
                "category": "memory",
                "version": "1.1.0",
                "provider": "sunday.memory",
                "tools": [
                    "memory.core_append",
                    "memory.core_replace",
                    "memory.archival_insert",
                    "memory.archival_search",
                ],
                "dependencies": ["postgresql", "memory"],
                "offline_supported": True,
            },
            {
                "id": "intelligence.model_routing",
                "name": "Dual-Mode Model Routing",
                "description": "Governed routing across local Ollama models and configured cloud providers respecting Offline Lock.",
                "category": "model_inference",
                "version": "1.0.0",
                "provider": "sunday.intelligence",
                "dependencies": ["local_inference"],
                "offline_supported": True,
            },
            {
                "id": "voice.stt",
                "name": "Local Speech-to-Text",
                "description": "Local Faster-Whisper with Silero VAD for private voice transcription.",
                "category": "voice",
                "version": "1.0.0",
                "provider": "sunday.voice.whistle",
                "dependencies": ["voice_stt"],
                "offline_supported": True,
            },
            {
                "id": "voice.tts",
                "name": "Local Neural Speech Synthesis",
                "description": "Local Kokoro ONNX neural voice output.",
                "category": "voice",
                "version": "1.0.0",
                "provider": "sunday.voice.kokoro",
                "dependencies": ["voice_tts"],
                "offline_supported": True,
            },
            {
                "id": "voice.cloud_tts",
                "name": "Cloud Neural Speech Synthesis (ElevenLabs)",
                "description": "ElevenLabs cloud TTS with automatic fallback to local Kokoro 82M CPU TTS when offline.",
                "category": "voice",
                "version": "1.0.0",
                "provider": "sunday.voice.elevenlabs",
                "dependencies": ["voice_cloud_tts"],
                "offline_supported": False,
            },
            {
                "id": "system.host_awareness",
                "name": "Host System & Hardware Awareness",
                "description": "Real-time awareness of host OS, CPU, RAM, GPU/VRAM, storage disks, displays, installed runtimes, and coding CLIs.",
                "category": "system_management",
                "version": "1.0.0",
                "provider": "sunday.core.system_profile",
                "dependencies": [],
                "offline_supported": True,
            },
            {
                "id": "companion.screen_teaching",
                "name": "Hyperaware Screen Companion & Visual Teaching",
                "description": "Active screen/selection context harvesting, positioned OCR screen maps, live on-screen Canvas DSL drawing, guided walkthroughs, and scroll tracking.",
                "category": "companion",
                "version": "1.0.0",
                "provider": "sunday.desktop",
                "dependencies": ["local_inference"],
                "offline_supported": True,
            },
            {
                "id": "coding.orchestrator",
                "name": "Multi-Agent Coding CLI Orchestrator",
                "description": "Isolated side-by-side coding CLI panes, Git worktrees, and dispatch across Antigravity, Claude Code, Codex, Gemini CLI, Aider, and OpenCode.",
                "category": "coding",
                "version": "1.0.0",
                "provider": "sunday.coding_orchestrator",
                "dependencies": [],
                "offline_supported": True,
            },
            {
                "id": "channels.messaging",
                "name": "Multi-Channel Messaging Gateway",
                "description": "24 messaging channel adapters (Telegram, WhatsApp, Discord, Slack, etc.) with DM pairing approvals, Offline Lock enforcement, and hash-bound approvals.",
                "category": "communication",
                "version": "1.0.0",
                "provider": "sunday.channels",
                "dependencies": [],
                "offline_supported": False,
            },
            {
                "id": "proactive.morning_deck",
                "name": "Proactive Companion & Morning Deck",
                "description": "Foreground app awareness, non-intrusive Morning Deck cards, and meeting/schedule countdowns.",
                "category": "proactive",
                "version": "1.0.0",
                "provider": "sunday.proactive",
                "dependencies": [],
                "offline_supported": True,
            },
            {
                "id": "autonomy.governance",
                "name": "Autonomy, Trust Ledger & Security Governance",
                "description": "Permission Broker, SHA-256 hash-bound approvals, Restricted vs Full Autonomy modes, Shadow Mode, Calibration, Offline Lock, and Kill Switch.",
                "category": "security",
                "version": "1.0.0",
                "provider": "sunday.autonomy",
                "dependencies": [],
                "offline_supported": True,
            },
        ]

        # Dynamically reflect registered tools from ToolRegistry without hardcoding each tool
        if tool_registry is not None and hasattr(tool_registry, "list_tools"):
            tools = tool_registry.list_tools(include_disabled=True)
            file_tools = [t.tool_id for t in tools if t.tool_id.startswith("files.")]
            browser_tools = [t.tool_id for t in tools if t.tool_id.startswith("browser.")]
            desktop_tools = [t.tool_id for t in tools if t.tool_id.startswith("desktop.")]
            vision_tools = [t.tool_id for t in tools if t.tool_id.startswith("vision.")]
            research_tools = [t.tool_id for t in tools if t.tool_id.startswith("research.")]
            scheduler_tools = [t.tool_id for t in tools if t.tool_id.startswith("scheduler.")]
            skill_tools = [t.tool_id for t in tools if t.tool_id.startswith("skills.")]
            terminal_tools = [t.tool_id for t in tools if t.tool_id.startswith("terminal.")]
            process_tools = [t.tool_id for t in tools if t.tool_id.startswith("process.")]
            windows_admin_ids = {"system.info", "system.services", "system.packages", "system.notify"}
            windows_admin_tools = [
                t.tool_id
                for t in tools
                if t.tool_id.startswith("windows.") or t.tool_id in windows_admin_ids
            ]
            worker_tools = [
                t.tool_id
                for t in tools
                if t.execution_location.value == "paired_device"
                and not t.tool_id.startswith(("files.", "browser.", "desktop.", "vision.", "terminal.", "process.", "windows."))
                and t.tool_id not in windows_admin_ids
            ]
            core_tools = [
                t.tool_id
                for t in tools
                if t.execution_location.value == "cloud"
                and not t.tool_id.startswith(("vision.", "research.", "scheduler.", "skills."))
            ]

            if core_tools:
                core_specs.append(
                    {
                        "id": "system.core_tools",
                        "name": "Core System Tools",
                        "description": "Built-in allowlisted diagnostic and governed core tools.",
                        "category": "system_management",
                        "version": "1.0.0",
                        "provider": "sunday.tools",
                        "tools": core_tools,
                        "dependencies": [],
                        "requires_approval": any(t.requires_explicit_approval for t in tools if t.tool_id in core_tools),
                        "offline_supported": True,
                    }
                )
            if file_tools:
                core_specs.append(
                    {
                        "id": "files.operations",
                        "name": "Local Filesystem & Document Intelligence",
                        "description": "Search, read, write, and automatically convert PDF, DOCX, PPTX, XLSX, HTML, CSV, Markdown, EPUB, and permission-gated images/audio/URLs to structured Markdown with provenance via paired PC worker.",
                        "category": "file_operations",
                        "version": "1.1.0",
                        "provider": "sunday.files",
                        "tools": file_tools,
                        "dependencies": ["pc_worker", "file_operations"],
                        "permissions": ["approved_roots", "device_pairing"],
                        "requires_approval": True,
                        "offline_supported": True,
                    }
                )
            if worker_tools:
                core_specs.append(
                    {
                        "id": "pc.automation",
                        "name": "PC Worker Automation",
                        "description": "Execute bounded diagnostics and device-local tasks on a paired PC worker.",
                        "category": "pc_automation",
                        "version": "1.0.0",
                        "provider": "sunday.devices",
                        "tools": worker_tools,
                        "dependencies": ["pc_worker"],
                        "permissions": ["device_pairing"],
                        "requires_approval": False,
                        "offline_supported": True,
                    }
                )
            if terminal_tools:
                core_specs.append(
                    {
                        "id": "terminal.sessions",
                        "name": "Persistent Terminal Sessions",
                        "description": "Open, write, read, and close persistent interactive shell sessions on a paired PC worker.",
                        "category": "pc_automation",
                        "version": "1.0.0",
                        "provider": "sunday.autonomy",
                        "tools": terminal_tools,
                        "dependencies": ["pc_worker"],
                        "permissions": ["device_pairing"],
                        "requires_approval": True,
                        "offline_supported": True,
                    }
                )
            if process_tools:
                core_specs.append(
                    {
                        "id": "process.management",
                        "name": "Background Process Management",
                        "description": "Start, monitor, stream logs from, and terminate managed background processes on a paired PC worker.",
                        "category": "pc_automation",
                        "version": "1.0.0",
                        "provider": "sunday.autonomy",
                        "tools": process_tools,
                        "dependencies": ["pc_worker"],
                        "permissions": ["device_pairing"],
                        "requires_approval": True,
                        "offline_supported": True,
                    }
                )
            if windows_admin_tools:
                core_specs.append(
                    {
                        "id": "windows.administration",
                        "name": "Windows System Administration & Diagnostics",
                        "description": "Inspect and manage Windows system info, services, packages, notifications, registry, and scheduled tasks.",
                        "category": "system_management",
                        "version": "1.0.0",
                        "provider": "sunday.autonomy",
                        "tools": windows_admin_tools,
                        "dependencies": ["pc_worker"],
                        "permissions": ["device_pairing"],
                        "requires_approval": True,
                        "offline_supported": True,
                    }
                )
            if browser_tools:
                core_specs.append(
                    {
                        "id": "browser.automation",
                        "name": "Browser Automation",
                        "description": "Navigate websites, inspect DOM/accessibility trees, and run Playwright browser workflows on a paired PC worker.",
                        "category": "automation",
                        "version": "1.0.0",
                        "provider": "sunday.browser",
                        "tools": browser_tools,
                        "dependencies": ["pc_worker", "browser_runtime"],
                        "permissions": ["browser_access", "device_pairing"],
                        "requires_approval": True,
                        "offline_supported": False,
                    }
                )
            if desktop_tools:
                core_specs.append(
                    {
                        "id": "desktop.automation",
                        "name": "Windows Desktop UI Automation",
                        "description": "Inspect and drive native Windows applications in the interactive user session via UIA/Win32.",
                        "category": "pc_automation",
                        "version": "1.0.0",
                        "provider": "sunday.desktop",
                        "tools": desktop_tools,
                        "dependencies": ["pc_worker", "windows_uia"],
                        "permissions": ["desktop_automation", "device_pairing"],
                        "requires_approval": True,
                        "offline_supported": True,
                    }
                )
            if vision_tools:
                core_specs.append(
                    {
                        "id": "vision.perception",
                        "name": "Visual Perception & Grounding",
                        "description": "Local screen capture, offline RapidOCR extraction, ModelGateway VLM grounding, and verified visual fallback.",
                        "category": "vision",
                        "version": "1.0.0",
                        "provider": "sunday.vision",
                        "tools": vision_tools,
                        "dependencies": ["pc_worker", "vision_runtime"],
                        "permissions": ["vision_perception", "device_pairing"],
                        "requires_approval": True,
                        "offline_supported": True,
                    }
                )
            if research_tools:
                core_specs.append(
                    {
                        "id": "research.web_intelligence",
                        "name": "Research & Web Intelligence",
                        "description": "Bounded multi-source research, SSRF-safe fetching, claim tracing, contradiction detection, and citation verification.",
                        "category": "research",
                        "version": "1.0.0",
                        "provider": "sunday.research",
                        "tools": research_tools,
                        "dependencies": [],
                        "permissions": ["browser_access"],
                        "requires_approval": False,
                        "offline_supported": False,
                    }
                )
            if scheduler_tools:
                core_specs.append(
                    {
                        "id": "automation.scheduler",
                        "name": "Cloud Scheduler & Proactive Tasks",
                        "description": "Persistent timezone-aware schedules, reminders, event triggers, dependencies, and bounded retries routed through Cloud Orchestrator.",
                        "category": "automation",
                        "version": "1.0.0",
                        "provider": "sunday.automation",
                        "tools": scheduler_tools,
                        "dependencies": ["postgresql"],
                        "permissions": ["scheduler_manage"],
                        "requires_approval": False,
                        "offline_supported": True,
                    }
                )
            if skill_tools:
                core_specs.append(
                    {
                        "id": "skills.workflows",
                        "name": "Declarative Skills & Reusable Workflows",
                        "description": "Versioned declarative workflows with progressive disclosure, integrity verification, and Permission Broker enforcement.",
                        "category": "automation",
                        "version": "1.0.0",
                        "provider": "sunday.skills",
                        "tools": skill_tools,
                        "dependencies": ["postgresql"],
                        "permissions": ["skills_manage"],
                        "requires_approval": True,
                        "offline_supported": True,
                    }
                )

        for raw in core_specs:
            discovered.append(self.register(raw, allow_update=True))

        for extra in extra_specs or []:
            discovered.append(self.register(extra, allow_update=True))

        return discovered


_default_registry: Optional[CapabilityRegistry] = None


def get_capability_registry() -> CapabilityRegistry:
    global _default_registry
    if _default_registry is None:
        _default_registry = CapabilityRegistry()
    return _default_registry
