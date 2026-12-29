"""Authoritative Self-Model Generator for Sunday.

Synthesizes Sunday's identity, registered capabilities, current operational state,
permissions, limitations, and supporting evidence from authoritative runtime sources.
Never relies on the LLM as the source of truth for what Sunday can do.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import math
import platform
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field

from sunday.cognition.capability_registry import CapabilityRegistry, CapabilitySpec, CapabilityStatus
from sunday.core.health_monitor import SystemHealthMonitor


class EmpiricalCompetenceSummary(BaseModel):
    """Empirical performance layer separated from availability/health."""

    competence_state: str = "untested"  # "untested" | "verified" | "unreliable" | "stale"
    sample_count: int = 0
    verified_successes: int = 0
    verified_failures: int = 0
    not_verified_count: int = 0
    success_rate: Optional[float] = None
    confidence_lower: Optional[float] = None
    confidence_upper: Optional[float] = None
    failure_categories: Dict[str, int] = Field(default_factory=dict)
    avg_duration_ms: Optional[float] = None
    last_verified_at: Optional[datetime] = None
    stale: bool = False
    window_days: int = 30
    evidence_references: List[str] = Field(default_factory=list)


class CapabilityStateSummary(BaseModel):
    """Distinguishes registered, configured, available, operational, authorized, verified, and empirical competence."""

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
    competence: EmpiricalCompetenceSummary = Field(default_factory=EmpiricalCompetenceSummary)


class SelfModel(BaseModel):
    """Authoritative runtime self-model of Sunday."""

    identity: Dict[str, Any] = Field(default_factory=dict)
    capabilities: List[CapabilityStateSummary] = Field(default_factory=list)
    operational_state: Dict[str, Any] = Field(default_factory=dict)
    system_profile: Dict[str, Any] = Field(default_factory=dict)
    limitations: List[str] = Field(default_factory=list)
    diagnostics: Optional[Dict[str, Any]] = Field(default=None)
    learning_summary: Optional[Dict[str, Any]] = Field(default=None)
    generated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

    def operational_capabilities(self) -> List[CapabilityStateSummary]:
        return [c for c in self.capabilities if c.operational]

    def unavailable_capabilities(self) -> List[CapabilityStateSummary]:
        return [c for c in self.capabilities if not c.operational]

    def _host_compact_text(self) -> str:
        if not self.system_profile:
            return ""
        try:
            from sunday.core.system_profile import HostSystemProfile

            return HostSystemProfile.model_validate(self.system_profile).compact_summary()
        except Exception:
            os_name = self.system_profile.get("os_name", "")
            cpu_name = self.system_profile.get("cpu_name", "")
            ram_total = self.system_profile.get("ram_total_gb", "")
            return f"Host: {os_name} | CPU: {cpu_name} | RAM: {ram_total} GB".strip()

    def compact_awareness_block(self) -> str:
        """Concise, token-bounded summary of host system, runtime state, and feature status."""
        lines: List[str] = []
        host_txt = self._host_compact_text()
        if host_txt:
            lines.append(host_txt)

        op_mode = self.operational_state.get("operating_mode", "local")
        aut_mode = self.operational_state.get("autonomy_mode", "restricted")
        off_lock = self.operational_state.get("offline_lock", "unlocked")
        active_model = self.operational_state.get("active_model", "none")
        local_cnt = len(self.operational_state.get("local_models") or [])
        cloud_cnt = len(self.operational_state.get("cloud_models") or [])
        worker_st = (self.operational_state.get("pc_worker") or {}).get("status", "unknown")
        mem_st = (self.operational_state.get("memory") or {}).get("status", "unknown")
        lines.append(
            f"Runtime: mode={op_mode}, autonomy={aut_mode}, offline_lock={off_lock}, "
            f"active_model={active_model} (local={local_cnt}, cloud={cloud_cnt}), "
            f"pc_worker={worker_st}, memory={mem_st}"
        )

        op_caps = [c.name for c in self.operational_capabilities()]
        if op_caps:
            lines.append(f"Operational features ({len(op_caps)}): {', '.join(op_caps)}")
        unavail = [f"{c.name} ({c.status})" for c in self.unavailable_capabilities()]
        if unavail:
            lines.append(f"Unavailable/degraded ({len(unavail)}): {', '.join(unavail[:8])}")
        unreliable = [
            f"{c.name} ({round((c.competence.success_rate or 0.0) * 100)}%/{c.competence.sample_count}r)"
            for c in self.operational_capabilities()
            if c.competence.competence_state == "unreliable"
        ]
        if unreliable:
            lines.append(f"Unreliable capabilities ({len(unreliable)}): {', '.join(unreliable[:6])}")
        if self.diagnostics:
            health = self.diagnostics.get("overall_health", "healthy")
            score_pct = round(float(self.diagnostics.get("health_score", 1.0)) * 100)
            top_fixes = self.diagnostics.get("top_fixes") or []
            fix_note = f" | Top fix: {top_fixes[0]}" if top_fixes else ""
            lines.append(f"Self-Health: {health} ({score_pct}%){fix_note}")
        if self.learning_summary and int(self.learning_summary.get("total_lessons", 0)) > 0:
            lines.append(
                f"Learned experience: {self.learning_summary.get('active_mistakes', 0)} active mistake(s), "
                f"{self.learning_summary.get('resolved_mistakes', 0)} resolved, "
                f"{self.learning_summary.get('proven_successes', 0)} proven pattern(s)"
            )
        return "\n".join(lines)

    def relevant_context_for(self, query: str, max_items: int = 6) -> str:
        """Return a bounded summary of only the capabilities relevant to the query."""
        q_low = (query or "").lower()
        q_words = {w.strip(".,?!:;").lower() for w in q_low.split() if len(w) > 2}
        host_keywords = {
            "system", "hardware", "spec", "specs", "gpu", "vram", "cpu", "ram",
            "disk", "storage", "display", "monitor", "machine", "computer", "pc",
            "model", "models", "cli", "runtime", "environment", "os", "windows",
        }
        include_host = bool(q_words & host_keywords)
        scored: List[tuple[int, CapabilityStateSummary]] = []
        for cap in self.capabilities:
            haystack = f"{cap.id} {cap.name} {cap.description} {cap.category} {' '.join(cap.tools)}".lower()
            score = sum(1 for w in q_words if w in haystack)
            if score > 0:
                scored.append((score, cap))
        scored.sort(key=lambda pair: pair[0], reverse=True)
        selected = [c for _, c in scored[:max_items]]
        if not selected:
            # Provide ultra-compact high-level summary
            op_names = [c.name for c in self.operational_capabilities()[:8]]
            unavail = [f"{c.name} ({c.status})" for c in self.unavailable_capabilities()[:4]]
            lines = []
            host_txt = self._host_compact_text()
            if host_txt:
                lines.append(host_txt)
            lines.extend([
                f"Operating mode: {self.operational_state.get('operating_mode', 'local')}, autonomy_mode={self.operational_state.get('autonomy_mode', 'restricted')}, offline_lock={self.operational_state.get('offline_lock', 'unlocked')}",
                f"Operational capabilities: {', '.join(op_names) if op_names else 'none'}",
            ])
            if unavail:
                lines.append(f"Unavailable/degraded: {', '.join(unavail)}")
            return "\n".join(lines)

        lines = []
        if include_host:
            host_txt = self._host_compact_text()
            if host_txt:
                lines.append(host_txt)
        for c in selected:
            lim = f" | Limitations: {'; '.join(c.limitations)}" if c.limitations else ""
            appr = " | Requires approval" if c.requires_approval else ""
            comp_str = ""
            if c.competence.sample_count > 0 and c.competence.success_rate is not None:
                comp_str = (
                    f" | competence={c.competence.competence_state} "
                    f"({round(c.competence.success_rate * 100)}% over {c.competence.sample_count} runs)"
                )
                if c.competence.competence_state == "unreliable" and c.competence.failure_categories:
                    top_fc = ", ".join(f"{k}({v})" for k, v in list(c.competence.failure_categories.items())[:2])
                    comp_str += f" [failures: {top_fc}]"
            lines.append(
                f"- {c.name} (`{c.id}` v{c.version}): status={c.status}, offline_supported={c.offline_supported}{appr}{comp_str}{lim}"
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

    @staticmethod
    def _wilson_interval(successes: int, total: int, z: float = 1.96) -> tuple[Optional[float], Optional[float]]:
        if total <= 0:
            return None, None
        p = successes / total
        denom = 1.0 + (z * z) / total
        center = (p + (z * z) / (2.0 * total)) / denom
        margin = (z * math.sqrt((p * (1.0 - p) + (z * z) / (4.0 * total)) / total)) / denom
        return round(max(0.0, center - margin), 4), round(min(1.0, center + margin), 4)

    @classmethod
    def _compute_competence(
        cls,
        events: List[Any],
        *,
        window_days: int = 30,
        stale_after_days: int = 14,
    ) -> EmpiricalCompetenceSummary:
        if not events:
            return EmpiricalCompetenceSummary(competence_state="untested", window_days=window_days)

        verified_succ = 0
        verified_fail = 0
        not_ver = 0
        fail_cats: Dict[str, int] = {}
        durations: List[float] = []
        last_ver_at: Optional[datetime] = None
        ev_refs: List[str] = []

        for ev in events:
            ver_st = getattr(getattr(ev, "verification_status", None), "value", str(getattr(ev, "verification_status", "not_verified"))).lower()
            ex_st = getattr(getattr(ev, "execution_status", None), "value", str(getattr(ev, "execution_status", "failed"))).lower()
            fc = getattr(getattr(ev, "failure_category", None), "value", str(getattr(ev, "failure_category", "none"))).lower()
            dur = float(getattr(ev, "duration_ms", 0.0) or 0.0)
            if dur > 0:
                durations.append(dur)
            comp_at = getattr(ev, "completed_at", None)
            if ver_st == "passed" and ex_st == "completed":
                verified_succ += 1
                if comp_at is not None and (last_ver_at is None or comp_at > last_ver_at):
                    last_ver_at = comp_at
            elif ver_st == "failed" or ex_st in {"failed", "blocked"}:
                verified_fail += 1
                if fc and fc != "none":
                    fail_cats[fc] = fail_cats.get(fc, 0) + 1
                if comp_at is not None and (last_ver_at is None or comp_at > last_ver_at):
                    last_ver_at = comp_at
            else:
                not_ver += 1
            for r in (getattr(ev, "evidence_references", None) or [])[:2]:
                if r not in ev_refs and len(ev_refs) < 10:
                    ev_refs.append(str(r))

        sample_count = verified_succ + verified_fail
        if sample_count == 0:
            return EmpiricalCompetenceSummary(
                competence_state="untested",
                sample_count=0,
                not_verified_count=not_ver,
                failure_categories=fail_cats,
                avg_duration_ms=round(sum(durations) / len(durations), 2) if durations else None,
                window_days=window_days,
                evidence_references=ev_refs,
            )

        rate = round(verified_succ / sample_count, 4)
        lo, hi = cls._wilson_interval(verified_succ, sample_count)
        now = datetime.now(timezone.utc)
        is_stale = False
        if last_ver_at is not None:
            ref_dt = last_ver_at if last_ver_at.tzinfo is not None else last_ver_at.replace(tzinfo=timezone.utc)
            is_stale = (now - ref_dt) > timedelta(days=stale_after_days)

        if is_stale:
            state = "stale"
        elif sample_count >= 3 and rate < 0.7:
            state = "unreliable"
        else:
            state = "verified"

        return EmpiricalCompetenceSummary(
            competence_state=state,
            sample_count=sample_count,
            verified_successes=verified_succ,
            verified_failures=verified_fail,
            not_verified_count=not_ver,
            success_rate=rate,
            confidence_lower=lo,
            confidence_upper=hi,
            failure_categories=fail_cats,
            avg_duration_ms=round(sum(durations) / len(durations), 2) if durations else None,
            last_verified_at=last_ver_at,
            stale=is_stale,
            window_days=window_days,
            evidence_references=ev_refs,
        )

    def generate(
        self,
        *,
        model_gateway: Optional[Any] = None,
        operating_mode: str = "local",
        offline_lock: str = "unlocked",
        autonomy_mode: str = "restricted",
        active_model: Optional[str] = None,
        system_profile: Optional[Dict[str, Any]] = None,
        device_environments: Optional[Dict[str, Any]] = None,
        account_id: Optional[str] = None,
        event_repo: Optional[Any] = None,
        include_diagnostics: bool = True,
        experience_store: Optional[Any] = None,
        competence_model: Optional[Any] = None,
        autonomy_ledger: Optional[Any] = None,
    ) -> SelfModel:
        dep_snapshot = self.health_monitor.get_snapshot()
        self.health_monitor.sync_registry(self.registry)

        resolved_system_profile: Dict[str, Any] = dict(system_profile) if system_profile is not None else {}
        host_summary = ""
        if system_profile is None:
            try:
                from sunday.core.system_profile import get_system_profiler

                prof = get_system_profiler().get_profile(device_environments=device_environments)
                resolved_system_profile = prof.model_dump(mode="json")
                host_summary = prof.compact_summary()
            except Exception:
                resolved_system_profile = {}
        elif resolved_system_profile:
            try:
                from sunday.core.system_profile import HostSystemProfile

                host_summary = HostSystemProfile.model_validate(resolved_system_profile).compact_summary()
            except Exception:
                host_summary = ""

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

        resolved_event_repo = event_repo
        events_by_cap: Dict[str, List[Any]] = {}
        if account_id is not None or event_repo is not None:
            try:
                from sunday.core.execution_events import get_execution_event_repository

                resolved_event_repo = event_repo or get_execution_event_repository()
                since_dt = datetime.now(timezone.utc) - timedelta(days=30)
                scoped_events = resolved_event_repo.query(
                    account_id=str(account_id) if account_id is not None else "default",
                    since=since_dt,
                    limit=500,
                )
                for ev in scoped_events:
                    cid = getattr(ev, "capability_id", None)
                    if cid:
                        events_by_cap.setdefault(str(cid), []).append(ev)
            except Exception:
                events_by_cap = {}

        for cap in self.registry.list_all():
            is_offline_blocked = offline_lock.lower() == "locked" and not cap.offline_supported
            effective_status = CapabilityStatus.UNAVAILABLE if is_offline_blocked else cap.status
            cap_limitations = list(cap.limitations)
            if is_offline_blocked and "Blocked by Offline Lock" not in cap_limitations:
                cap_limitations.append("Blocked by Offline Lock")

            available = effective_status in {CapabilityStatus.AVAILABLE, CapabilityStatus.OPERATIONAL}
            operational = effective_status == CapabilityStatus.OPERATIONAL
            comp = self._compute_competence(events_by_cap.get(cap.id, []))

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
                    verified=bool(cap.verified or comp.verified_successes > 0),
                    status=effective_status.value,
                    limitations=cap_limitations,
                    evidence=list(cap.evidence),
                    competence=comp,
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
            "voice_cloud_tts": dep_snapshot.get("voice_cloud_tts", {"status": "unknown", "healthy": False}),
            "host_summary": host_summary,
        }

        identity = {
            "name": "Sunday",
            "purpose": "Personalized, local-first autonomous desktop AI companion and governed task orchestrator.",
            "architecture": "FastAPI Core + Adaptive Cognitive Brain + PostgreSQL/pgvector Memory + Paired PC Worker",
            "environment": platform.system(),
            "os": f"{resolved_system_profile.get('os_name', platform.system())} {resolved_system_profile.get('os_release', '')}".strip(),
            "architecture_machine": resolved_system_profile.get("architecture") or platform.machine(),
            "hostname": resolved_system_profile.get("hostname") or platform.node(),
            "local_first": True,
        }

        model_obj = SelfModel(
            identity=identity,
            capabilities=caps_out,
            operational_state=op_state,
            system_profile=resolved_system_profile,
            limitations=limitations,
        )

        acct_key = str(account_id) if account_id is not None else "default"
        resolved_exp = experience_store
        if resolved_exp is None and account_id is not None:
            try:
                from sunday.cognition.experience_learner import get_experience_learning_store

                resolved_exp = get_experience_learning_store()
            except Exception:
                resolved_exp = None

        if resolved_exp is not None:
            try:
                model_obj.learning_summary = resolved_exp.get_summary(acct_key).model_dump(mode="json")
            except Exception:
                model_obj.learning_summary = None

        if include_diagnostics:
            try:
                from sunday.cognition.self_diagnostics import SelfDiagnosticsEngine

                diag = SelfDiagnosticsEngine.diagnose(
                    self_model=model_obj,
                    event_repo=resolved_event_repo,
                    account_id=acct_key,
                    experience_store=resolved_exp,
                    competence_model=competence_model,
                    autonomy_ledger=autonomy_ledger,
                )
                model_obj.diagnostics = diag.model_dump(mode="json")
            except Exception:
                model_obj.diagnostics = None

        return model_obj
