"""Authoritative Self-Model Generator for Sunday.

Synthesizes Sunday's identity, registered capabilities, current operational state,
permissions, limitations, and supporting evidence from authoritative runtime sources.
Never relies on the LLM as the source of truth for what Sunday can do.
"""

from __future__ import annotations

from datetime import datetime, timezone
import platform
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field

from sunday.cognition.capability_registry import CapabilityRegistry, CapabilitySpec, CapabilityStatus
from sunday.core.health_monitor import SystemHealthMonitor


class CapabilityStateSummary(BaseModel):
    """Distinguishes registered, configured, available, operational, authorized, and verified."""

    id: str
    name: str
    description: str
    category: str
    version: str
    provider: str
    tools: List[str] = Field(default_factory=list)
    dependencies: List[str] = Field(default_factory=list)
    permissions: List[str] = Field(default_factory=list)
    requires_approval: bool = False
    offline_supported: bool = True

    registered: bool = True
    configured: bool = True
    available: bool = False
    operational: bool = False
    authorized: bool = True
    verified: bool = False
    status: str = CapabilityStatus.UNKNOWN.value
    limitations: List[str] = Field(default_factory=list)
    evidence: List[str] = Field(default_factory=list)


class SelfModel(BaseModel):
    """Authoritative runtime self-model of Sunday."""

    identity: Dict[str, Any] = Field(default_factory=dict)
    capabilities: List[CapabilityStateSummary] = Field(default_factory=list)
    operational_state: Dict[str, Any] = Field(default_factory=dict)
    limitations: List[str] = Field(default_factory=list)
    generated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

    def operational_capabilities(self) -> List[CapabilityStateSummary]:
        return [c for c in self.capabilities if c.operational]

    def unavailable_capabilities(self) -> List[CapabilityStateSummary]:
        return [c for c in self.capabilities if not c.operational]

    def relevant_context_for(self, query: str, max_items: int = 5) -> str:
        """Return a bounded summary of only the capabilities relevant to the query."""
        q_words = {w.strip(".,?!:;").lower() for w in (query or "").split() if len(w) > 2}
        scored: List[tuple[int, CapabilityStateSummary]] = []
        for cap in self.capabilities:
            haystack = f"{cap.id} {cap.name} {cap.description} {cap.category} {' '.join(cap.tools)}".lower()
            score = sum(1 for w in q_words if w in haystack)
            if not cap.operational:
                score += 0  # still include if relevant so Sunday knows its limitations
            if score > 0:
                scored.append((score, cap))
        scored.sort(key=lambda pair: pair[0], reverse=True)
        selected = [c for _, c in scored[:max_items]]
        if not selected:
            # Provide ultra-compact high-level summary
            op_names = [c.name for c in self.operational_capabilities()[:6]]
            unavail = [f"{c.name} ({c.status})" for c in self.unavailable_capabilities()[:4]]
            lines = [
                f"Operating mode: {self.operational_state.get('operating_mode', 'local')}, autonomy_mode={self.operational_state.get('autonomy_mode', 'restricted')}, offline_lock={self.operational_state.get('offline_lock', 'unlocked')}",
                f"Operational capabilities: {', '.join(op_names) if op_names else 'none'}",
            ]
            if unavail:
                lines.append(f"Unavailable/degraded: {', '.join(unavail)}")
            return "\n".join(lines)

        lines = []
        for c in selected:
            lim = f" | Limitations: {'; '.join(c.limitations)}" if c.limitations else ""
            appr = " | Requires approval" if c.requires_approval else ""
            lines.append(
                f"- {c.name} (`{c.id}` v{c.version}): status={c.status}, offline_supported={c.offline_supported}{appr}{lim}"
            )
        return "\n".join(lines)


class SelfModelGenerator:
    """Generates SelfModel from CapabilityRegistry, SystemHealthMonitor, ModelGateway, and policy."""

    def __init__(
        self,
        registry: CapabilityRegistry,
        health_monitor: SystemHealthMonitor,
    ) -> None:
        self.registry = registry
        self.health_monitor = health_monitor

    def generate(
        self,
        *,
        model_gateway: Optional[Any] = None,
        operating_mode: str = "local",
        offline_lock: str = "unlocked",
        autonomy_mode: str = "restricted",
        active_model: Optional[str] = None,
    ) -> SelfModel:
        dep_snapshot = self.health_monitor.get_snapshot()
        self.health_monitor.sync_registry(self.registry)

        local_models: List[str] = []
        preferred_local_models: List[str] = []
        cloud_models: List[str] = []
        if model_gateway is not None and hasattr(model_gateway, "catalog"):
            from sunday.intelligence.model_catalog import ModelCapability
            from sunday.intelligence.modes import is_local_provider

            for m in model_gateway.catalog.list():
                if not getattr(m, "enabled", True) or m.id == "ollama:default":
                    continue
                if is_local_provider(m.provider) or getattr(m, "is_local", False):
                    local_models.append(m.name)
                    caps = getattr(m, "capabilities", []) or []
                    meta = getattr(m, "metadata", {}) or {}
                    if ModelCapability.TEXT_GENERATION in caps and not meta.get("gui_grounding"):
                        preferred_local_models.append(m.name)
                else:
                    cloud_models.append(f"{m.provider}/{m.name}")

        caps_out: List[CapabilityStateSummary] = []
        limitations: List[str] = []

        for cap in self.registry.list_all():
            is_offline_blocked = offline_lock.lower() == "locked" and not cap.offline_supported
            effective_status = CapabilityStatus.UNAVAILABLE if is_offline_blocked else cap.status
            cap_limitations = list(cap.limitations)
            if is_offline_blocked and "Blocked by Offline Lock" not in cap_limitations:
                cap_limitations.append("Blocked by Offline Lock")

            available = effective_status in {CapabilityStatus.AVAILABLE, CapabilityStatus.OPERATIONAL}
            operational = effective_status == CapabilityStatus.OPERATIONAL

            caps_out.append(
                CapabilityStateSummary(
                    id=cap.id,
                    name=cap.name,
                    description=cap.description,
                    category=cap.category,
                    version=cap.version,
                    provider=cap.provider,
                    tools=list(cap.tools),
                    dependencies=list(cap.dependencies),
                    permissions=list(cap.permissions),
                    requires_approval=cap.requires_approval,
                    offline_supported=cap.offline_supported,
                    registered=True,
                    configured=cap.configured,
                    available=available,
                    operational=operational,
                    authorized=cap.authorized,
                    verified=cap.verified,
                    status=effective_status.value,
                    limitations=cap_limitations,
                    evidence=list(cap.evidence),
                )
            )
            if not operational:
                reason = "; ".join(cap_limitations) if cap_limitations else effective_status.value
                limitations.append(f"{cap.name}: {reason}")

        op_state = {
            "operating_mode": operating_mode,
            "autonomy_mode": autonomy_mode,
            "offline_lock": offline_lock,
            "active_model": active_model
            or (
                preferred_local_models[0]
                if preferred_local_models
                else (local_models[0] if local_models else "none")
            ),
            "local_models": local_models,
            "cloud_models": cloud_models if offline_lock.lower() != "locked" else [],
            "database": dep_snapshot.get("postgresql", {"status": "unknown", "healthy": False}),
            "pgvector": dep_snapshot.get("pgvector", {"status": "unknown", "healthy": False}),
            "memory": dep_snapshot.get("memory", {"status": "unknown", "healthy": False}),
            "pc_worker": dep_snapshot.get("pc_worker", {"status": "unknown", "healthy": False}),
            "voice_stt": dep_snapshot.get("voice_stt", {"status": "unknown", "healthy": False}),
            "voice_tts": dep_snapshot.get("voice_tts", {"status": "unknown", "healthy": False}),
        }

        identity = {
            "name": "Sunday",
            "purpose": "Personalized, local-first autonomous desktop AI companion and governed task orchestrator.",
            "architecture": "FastAPI Core + Adaptive Cognitive Brain + PostgreSQL/pgvector Memory + Paired PC Worker",
            "environment": platform.system(),
            "local_first": True,
        }

        return SelfModel(
            identity=identity,
            capabilities=caps_out,
            operational_state=op_state,
            limitations=limitations,
        )
