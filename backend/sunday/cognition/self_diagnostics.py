"""Self-Diagnostics & Remediation Engine for Sunday.

Synthesizes runtime dependency health, unavailable/degraded capabilities,
empirical unreliability/staleness, recurring failure clusters, calibration drift,
and autonomy L0 demotions into structured root causes and prioritized fixes.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field

from sunday.core.audit import redact_secrets
import logging
logger = logging.getLogger(__name__)

_DEPENDENCY_PLAYBOOK: Dict[str, Dict[str, Any]] = {
    "postgresql": {
        "severity": "critical",
        "root_cause": "PostgreSQL database is unreachable or not configured.",
        "fixes": [
            "Start PostgreSQL service and verify SUNDAY_DATABASE_URL connectivity.",
            "Run pending Alembic migrations if schema tables are missing.",
        ],
        "auto_recoverable": False,
    },
    "pgvector": {
        "severity": "low",
        "root_cause": "pgvector extension is unavailable; cosine ranking falls back to Python.",
        "fixes": ["Install/enable the pgvector extension (`CREATE EXTENSION vector`) in PostgreSQL."],
        "auto_recoverable": False,
    },
    "memory": {
        "severity": "high",
        "root_cause": "Persistent SQL memory backend is unavailable.",
        "fixes": ["Restore PostgreSQL connectivity so cross-session memory can persist and retrieve facts."],
        "auto_recoverable": False,
    },
    "local_inference": {
        "severity": "critical",
        "root_cause": "No local Ollama/inference models are discovered or reachable.",
        "fixes": [
            "Start the Ollama service and verify at least one local model is pulled (e.g. `ollama pull qwen3.5-9b:latest`).",
            "Refresh local model discovery via `/models` or restart Sunday.",
        ],
        "auto_recoverable": True,
    },
    "cloud_inference": {
        "severity": "low",
        "root_cause": "No cloud LLM API credentials are configured.",
        "fixes": ["Configure a cloud provider API key in Settings -> Models & Routing if cloud escalation is desired."],
        "auto_recoverable": False,
    },
    "pc_worker": {
        "severity": "high",
        "root_cause": "No paired PC worker is currently connected or reporting heartbeat.",
        "fixes": [
            "Start `sunday-pc-worker` on the target machine and verify it is paired to this account.",
            "Check WebSocket connectivity and local firewall rules if the worker is running.",
        ],
        "auto_recoverable": True,
    },
    "file_operations": {
        "severity": "high",
        "root_cause": "Local file operations require an online paired PC worker.",
        "fixes": ["Connect the paired PC worker and ensure approved workspace roots are configured."],
        "auto_recoverable": True,
    },
    "browser_runtime": {
        "severity": "medium",
        "root_cause": "Browser automation runtime (Playwright) is unavailable on the paired PC worker.",
        "fixes": ["Ensure the paired PC worker is online with Playwright/Chromium installed."],
        "auto_recoverable": True,
    },
    "windows_uia": {
        "severity": "medium",
        "root_cause": "Windows UIA desktop automation requires an interactive Windows PC worker session.",
        "fixes": ["Run the paired PC worker inside the active interactive Windows desktop session."],
        "auto_recoverable": True,
    },
    "vision_runtime": {
        "severity": "medium",
        "root_cause": "Visual perception (screen capture / RapidOCR) requires an online paired PC worker.",
        "fixes": ["Connect the paired PC worker in an interactive display session."],
        "auto_recoverable": True,
    },
    "voice_stt": {
        "severity": "low",
        "root_cause": "Local speech-to-text (Whistle / Faster-Whisper) is unavailable.",
        "fixes": ["Install or initialize Faster-Whisper / Silero VAD dependencies for local voice input."],
        "auto_recoverable": False,
    },
    "voice_tts": {
        "severity": "low",
        "root_cause": "Local neural TTS (Kokoro ONNX) is unavailable.",
        "fixes": ["Verify Kokoro ONNX model weights and audio output dependencies are present."],
        "auto_recoverable": False,
    },
    "voice_cloud_tts": {
        "severity": "low",
        "root_cause": "ElevenLabs cloud TTS API key is not configured; using local Kokoro fallback.",
        "fixes": ["Configure ELEVENLABS_API_KEY if cloud neural voice synthesis is desired."],
        "auto_recoverable": False,
    },
}

_FAILURE_FIX_MAP: Dict[str, List[str]] = {
    "timeout": [
        "Split large operations into smaller bounded steps or increase step timeout.",
        "Check whether the target process, network endpoint, or model inference is stalled.",
    ],
    "validation_error": [
        "Validate tool argument names, required fields, and path/schema constraints before dispatch.",
    ],
    "permission_denied": [
        "Verify approved filesystem roots, permission grants, and Offline Lock state.",
    ],
    "verification_failed": [
        "Inspect expected output files, test exit codes, or post-conditions on disk before completing.",
    ],
    "non_zero_exit": [
        "Inspect command stderr/exit code and adjust parameters instead of retrying the identical command.",
    ],
    "sandbox_unavailable": [
        "Start Docker or verify coding sandbox configuration before dispatching isolated tasks.",
    ],
    "tool_error": [
        "Check underlying tool dependencies and error logs before retrying with modified inputs.",
    ],
    "invalid_recommendation": [
        "Ensure cognitive cycle returns a canonical TaskRecommendation value.",
    ],
}

_SEVERITY_RANK = {"critical": 4, "high": 3, "medium": 2, "low": 1}
_SEVERITY_PENALTY = {"critical": 0.30, "high": 0.16, "medium": 0.08, "low": 0.03}


class DiagnosticIssue(BaseModel):
    """One diagnosed problem with affected capabilities, root cause, and actionable fixes."""

    issue_id: str
    severity: str = "medium"  # "critical" | "high" | "medium" | "low"
    category: str = "dependency"  # "dependency" | "reliability" | "failure_cluster" | "calibration" | "autonomy" | "offline_lock"
    component: str
    affected_capabilities: List[str] = Field(default_factory=list)
    symptom: str
    root_cause: str
    recommended_fixes: List[str] = Field(default_factory=list)
    auto_recoverable: bool = False
    evidence: List[str] = Field(default_factory=list)


class SelfDiagnosticsReport(BaseModel):
    """Comprehensive self-diagnostics report for Sunday."""

    overall_health: str = "healthy"  # "healthy" | "degraded" | "impaired"
    health_score: float = Field(default=1.0, ge=0.0, le=1.0)
    operational_count: int = 0
    degraded_count: int = 0
    unavailable_count: int = 0
    unreliable_count: int = 0
    issues: List[DiagnosticIssue] = Field(default_factory=list)
    top_fixes: List[str] = Field(default_factory=list)
    failure_clusters: List[Dict[str, Any]] = Field(default_factory=list)
    calibration_status: Dict[str, Any] = Field(default_factory=dict)
    generated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

    def compact_summary(self) -> str:
        pct = round(self.health_score * 100)
        base = (
            f"Self-Health: {self.overall_health} ({pct}%, "
            f"operational={self.operational_count}, degraded={self.degraded_count}, "
            f"unavailable={self.unavailable_count}, unreliable={self.unreliable_count})"
        )
        if self.top_fixes:
            return f"{base} | Top fix: {self.top_fixes[0]}"
        return base

    def detailed_markdown(self) -> str:
        pct = round(self.health_score * 100)
        if not self.issues:
            return (
                f"**Self-Diagnostics: {self.overall_health.upper()} ({pct}%)**\n"
                f"All registered capabilities ({self.operational_count}) are currently operational. "
                "There are no degraded, failing, or unreliable features detected."
            )
        lines = [
            f"**Self-Diagnostics: {self.overall_health.upper()} ({pct}%)**",
            (
                f"- Capabilities: **{self.operational_count}** operational, **{self.degraded_count}** degraded, "
                f"**{self.unavailable_count}** unavailable, **{self.unreliable_count}** empirically unreliable"
            ),
            "",
            f"**Detected Issues ({len(self.issues)}):**",
        ]
        for iss in self.issues[:10]:
            caps_str = f" (affects: {', '.join(iss.affected_capabilities[:5])})" if iss.affected_capabilities else ""
            lines.append(f"- **[{iss.severity.upper()}] {iss.component}**{caps_str}: {iss.symptom}")
            lines.append(f"  - Root cause: {iss.root_cause}")
            if iss.recommended_fixes:
                lines.append(f"  - Fix: {iss.recommended_fixes[0]}")
        if self.top_fixes:
            lines.append("")
            lines.append("**Recommended Fixes (Prioritized):**")
            for idx, fix in enumerate(self.top_fixes[:6], start=1):
                lines.append(f"{idx}. {fix}")
        return "\n".join(lines)


class SelfDiagnosticsEngine:
    """Synthesizes runtime health, empirical competence, failure clusters, calibration, and autonomy."""

    @classmethod
    def fixes_for_capability(cls, cap: Any, *, offline_lock: str = "unlocked") -> List[str]:
        fixes: List[str] = []
        if str(offline_lock).lower() == "locked" and not getattr(cap, "offline_supported", True):
            fixes.append("Unlock Offline Lock if cloud/internet access is intended for this capability.")
        for dep in getattr(cap, "dependencies", []) or []:
            pb = _DEPENDENCY_PLAYBOOK.get(str(dep))
            if pb:
                for fx in pb["fixes"]:
                    if fx not in fixes:
                        fixes.append(fx)
        comp = getattr(cap, "competence", None)
        if comp is not None:
            for fc in (getattr(comp, "failure_categories", None) or {}).keys():
                for fx in _FAILURE_FIX_MAP.get(str(fc), []):
                    if fx not in fixes:
                        fixes.append(fx)
        if not fixes:
            fixes.append(f"Inspect dependencies and logs for '{getattr(cap, 'id', 'capability')}'.")
        return fixes

    @classmethod
    def diagnose(
        cls,
        *,
        self_model: Any,
        event_repo: Optional[Any] = None,
        account_id: str = "default",
        experience_store: Optional[Any] = None,
        competence_model: Optional[Any] = None,
        autonomy_ledger: Optional[Any] = None,
        window_days: int = 14,
    ) -> SelfDiagnosticsReport:
        issues: List[DiagnosticIssue] = []
        caps = list(getattr(self_model, "capabilities", []) or [])
        op_state = dict(getattr(self_model, "operational_state", {}) or {})
        offline_lock = str(op_state.get("offline_lock", "unlocked")).lower()

        operational_count = sum(1 for c in caps if getattr(c, "operational", False))
        degraded_count = sum(1 for c in caps if str(getattr(c, "status", "")).lower() == "degraded")
        unavailable_count = sum(
            1
            for c in caps
            if str(getattr(c, "status", "")).lower() in {"unavailable", "unauthorized", "disabled"}
        )
        unreliable_caps = [
            c for c in caps
            if getattr(getattr(c, "competence", None), "competence_state", "") == "unreliable"
        ]
        stale_caps = [
            c for c in caps
            if getattr(getattr(c, "competence", None), "competence_state", "") == "stale"
        ]

        # 1. Group unhealthy dependencies -> affected capabilities
        unhealthy_deps: Dict[str, List[str]] = {}
        dep_details: Dict[str, str] = {}
        for cap in caps:
            if getattr(cap, "operational", False):
                continue
            if offline_lock == "locked" and not getattr(cap, "offline_supported", True):
                continue
            for dep in getattr(cap, "dependencies", []) or []:
                dep_id = str(dep)
                ev_match = next((e for e in (getattr(cap, "evidence", []) or []) if str(e).startswith(f"{dep_id}:")), "")
                if ev_match and ("unavailable" in ev_match.lower() or "not " in ev_match.lower() or "no " in ev_match.lower() or "unknown" in ev_match.lower() or "offline" in ev_match.lower() or "requires" in ev_match.lower() or "fallback" in ev_match.lower()):
                    unhealthy_deps.setdefault(dep_id, []).append(cap.id)
                    dep_details[dep_id] = ev_match

        for key in ("database", "pgvector", "memory", "pc_worker", "voice_stt", "voice_tts", "voice_cloud_tts"):
            st = op_state.get(key)
            dep_name = "postgresql" if key == "database" else key
            if isinstance(st, dict) and st.get("healthy") is False and st.get("status") not in (None, "unknown"):
                unhealthy_deps.setdefault(dep_name, [])
                if dep_name not in dep_details:
                    dep_details[dep_name] = str(st.get("detail") or st.get("status") or "unhealthy")

        for dep_id, affected in sorted(unhealthy_deps.items()):
            pb = _DEPENDENCY_PLAYBOOK.get(dep_id, {})
            sev = str(pb.get("severity") or ("high" if affected else "medium"))
            issues.append(
                DiagnosticIssue(
                    issue_id=f"dep:{dep_id}",
                    severity=sev,
                    category="dependency",
                    component=dep_id,
                    affected_capabilities=sorted(set(affected)),
                    symptom=dep_details.get(dep_id, f"Dependency '{dep_id}' is unhealthy."),
                    root_cause=str(pb.get("root_cause") or f"Runtime dependency '{dep_id}' is not operational."),
                    recommended_fixes=list(pb.get("fixes") or [f"Restore '{dep_id}' runtime health."]),
                    auto_recoverable=bool(pb.get("auto_recoverable", False)),
                    evidence=[dep_details[dep_id]] if dep_id in dep_details else [],
                )
            )

        # Offline Lock informational issue if blocking cloud-only capabilities
        if offline_lock == "locked":
            blocked_cloud = [c.id for c in caps if not getattr(c, "offline_supported", True)]
            if blocked_cloud:
                issues.append(
                    DiagnosticIssue(
                        issue_id="policy:offline_lock",
                        severity="low",
                        category="offline_lock",
                        component="offline_lock",
                        affected_capabilities=sorted(blocked_cloud),
                        symptom=f"Offline Lock is active, blocking {len(blocked_cloud)} cloud-dependent capability(ies).",
                        root_cause="Security policy Offline Lock is engaged.",
                        recommended_fixes=["Unlock Offline Lock in Settings if cloud/web capabilities are required."],
                        auto_recoverable=False,
                        evidence=["offline_lock=locked"],
                    )
                )

        # 2. Empirically unreliable or stale capabilities
        for cap in unreliable_caps:
            comp = cap.competence
            rate_pct = round((comp.success_rate or 0.0) * 100)
            dom_cats = ", ".join(f"{k}({v})" for k, v in sorted(comp.failure_categories.items(), key=lambda kv: kv[1], reverse=True)[:3])
            fixes = cls.fixes_for_capability(cap, offline_lock=offline_lock)
            issues.append(
                DiagnosticIssue(
                    issue_id=f"reliability:{cap.id}",
                    severity="high",
                    category="reliability",
                    component=cap.id,
                    affected_capabilities=[cap.id],
                    symptom=f"Empirical reliability is low ({rate_pct}% over {comp.sample_count} verified runs).",
                    root_cause=f"Recurring failures detected: {dom_cats or 'mixed errors'}.",
                    recommended_fixes=fixes,
                    auto_recoverable=False,
                    evidence=list(comp.evidence_references[:4]),
                )
            )

        for cap in stale_caps:
            issues.append(
                DiagnosticIssue(
                    issue_id=f"stale:{cap.id}",
                    severity="low",
                    category="reliability",
                    component=cap.id,
                    affected_capabilities=[cap.id],
                    symptom=f"Empirical verification is stale (no verified runs in >14 days).",
                    root_cause="Capability has not been exercised and verified recently.",
                    recommended_fixes=[f"Run a bounded smoke check on '{cap.id}' to refresh empirical confidence."],
                    auto_recoverable=True,
                    evidence=[],
                )
            )

        # 3. Recent failure clusters from ExecutionEventRepository
        failure_clusters: List[Dict[str, Any]] = []
        if event_repo is not None:
            try:
                since_dt = datetime.now(timezone.utc) - timedelta(days=max(1, int(window_days)))
                events = event_repo.query(account_id=str(account_id or "default"), since=since_dt, limit=300)
                clusters: Dict[tuple[str, str, str], Dict[str, Any]] = {}
                totals_by_cap: Dict[str, int] = {}
                for ev in events:
                    cid = str(getattr(ev, "capability_id", None) or "general")
                    tid = str(getattr(ev, "tool_id", None) or "*")
                    totals_by_cap[cid] = totals_by_cap.get(cid, 0) + 1
                    ex_st = getattr(getattr(ev, "execution_status", None), "value", str(getattr(ev, "execution_status", ""))).lower()
                    ver_st = getattr(getattr(ev, "verification_status", None), "value", str(getattr(ev, "verification_status", ""))).lower()
                    fc = getattr(getattr(ev, "failure_category", None), "value", str(getattr(ev, "failure_category", "none"))).lower()
                    if fc == "approval_required" or ex_st in {"waiting_approval", "cancelled", "interrupted"}:
                        continue
                    if ver_st == "failed" or ex_st in {"failed", "blocked"}:
                        eff_fc = fc if fc and fc != "none" else "tool_error"
                        key = (cid, tid, eff_fc)
                        entry = clusters.setdefault(
                            key,
                            {"capability_id": cid, "tool_id": tid, "failure_category": eff_fc, "count": 0, "evidence": []},
                        )
                        entry["count"] += 1
                        for r in (getattr(ev, "evidence_references", None) or [])[:2]:
                            clean_r = str(redact_secrets(str(r)) or "")[:160]
                            if clean_r and clean_r not in entry["evidence"] and len(entry["evidence"]) < 4:
                                entry["evidence"].append(clean_r)

                for (_, _, _), cl in sorted(clusters.items(), key=lambda kv: kv[1]["count"], reverse=True):
                    cnt = int(cl["count"])
                    cap_tot = max(1, totals_by_cap.get(cl["capability_id"], cnt))
                    if cnt >= 2 or (cnt / cap_tot >= 0.5 and cap_tot >= 2):
                        failure_clusters.append(cl)
                        fixes = list(_FAILURE_FIX_MAP.get(cl["failure_category"], ["Inspect recent error logs and adjust inputs."]))
                        if experience_store is not None:
                            try:
                                rel_lessons = experience_store.get_relevant_lessons(
                                    account_id=str(account_id or "default"),
                                    capability_ids=[cl["capability_id"]],
                                    tool_ids=[] if cl["tool_id"] == "*" else [cl["tool_id"]],
                                    limit=2,
                                )
                                for l in rel_lessons:
                                    if l.lesson_type == "mistake" and l.guidance not in fixes:
                                        fixes.insert(0, l.guidance)
                            except Exception as exc:
                                logger.debug("Ignored error in diagnose: %s", exc)
                        issues.append(
                            DiagnosticIssue(
                                issue_id=f"cluster:{cl['capability_id']}:{cl['tool_id']}:{cl['failure_category']}",
                                severity="high" if cnt >= 4 else "medium",
                                category="failure_cluster",
                                component=cl["tool_id"] if cl["tool_id"] != "*" else cl["capability_id"],
                                affected_capabilities=[cl["capability_id"]],
                                symptom=f"Recurring {cl['failure_category']} failures ({cnt}x in last {window_days}d).",
                                root_cause=f"Repeated '{cl['failure_category']}' outcomes on {cl['tool_id']}.",
                                recommended_fixes=fixes[:4],
                                auto_recoverable=False,
                                evidence=cl["evidence"],
                            )
                        )
            except Exception as exc:
                logger.debug("Ignored error in diagnose: %s", exc)

        # 4. Calibration drift / regime change
        calibration_status: Dict[str, Any] = {}
        if competence_model is not None:
            try:
                cal = competence_model.calibration_report()
                calibration_status = {
                    "sample_size": cal.get("sample_size", 0),
                    "brier_score": cal.get("brier_score", 0.0),
                    "ece": cal.get("ece", 0.0),
                    "regime_change_detected": bool(cal.get("regime_change_detected", False)),
                    "beats_baseline": bool(cal.get("beats_baseline", False)),
                }
                if cal.get("regime_change_detected"):
                    issues.append(
                        DiagnosticIssue(
                            issue_id="calibration:regime_change",
                            severity="medium",
                            category="calibration",
                            component="calibrated_competence",
                            affected_capabilities=[],
                            symptom=f"Calibration drift detected (recent Brier={cal.get('recent_brier')} vs historical={cal.get('historical_brier')}).",
                            root_cause="Recent local task success rates diverged from historical calibration.",
                            recommended_fixes=["Review recent task failures and prefer cloud escalation for affected task classes until recalibrated."],
                            auto_recoverable=True,
                            evidence=[],
                        )
                    )
                elif int(cal.get("sample_size", 0)) >= 10 and float(cal.get("ece", 0.0)) > 0.20:
                    issues.append(
                        DiagnosticIssue(
                            issue_id="calibration:high_ece",
                            severity="medium",
                            category="calibration",
                            component="calibrated_competence",
                            affected_capabilities=[],
                            symptom=f"Expected Calibration Error is elevated (ECE={cal.get('ece')}).",
                            root_cause="Predicted confidence diverges from observed empirical success rates.",
                            recommended_fixes=["Continue collecting verified outcomes to recalibrate Beta-Binomial priors."],
                            auto_recoverable=True,
                            evidence=[],
                        )
                    )
            except Exception:
                calibration_status = {}

        # 5. Earned Autonomy L0 demotions / kill switch
        if autonomy_ledger is not None:
            try:
                dash = autonomy_ledger.get_dashboard(ledger_limit=10)
                for card in dash.get("cards", []) or []:
                    if int(card.get("level", 1)) == 0:
                        reason = str(card.get("last_transition_reason") or "demoted_to_L0")
                        is_ks = "kill_switch" in reason.lower()
                        cat = str(card.get("category") or "general")
                        issues.append(
                            DiagnosticIssue(
                                issue_id=f"autonomy:demoted:{cat}",
                                severity="high" if is_ks else "medium",
                                category="autonomy",
                                component=f"autonomy.{cat}",
                                affected_capabilities=[],
                                symptom=f"Autonomy category '{cat}' is demoted to L0 ({reason}).",
                                root_cause=f"Trust ledger restricted '{cat}' due to {reason}.",
                                recommended_fixes=[
                                    f"Achieve 5 consecutive clean verified outcomes in '{cat}' (or reset to L1 after fixing the underlying issue)."
                                ],
                                auto_recoverable=False,
                                evidence=[f"level=0, reason={reason}"],
                            )
                        )
            except Exception as exc:
                logger.debug("Ignored error in diagnose: %s", exc)

        # Sort issues by severity & compute health score
        issues.sort(key=lambda i: (_SEVERITY_RANK.get(i.severity, 0), len(i.affected_capabilities)), reverse=True)
        deduction = sum(_SEVERITY_PENALTY.get(i.severity, 0.05) for i in issues)
        health_score = round(max(0.0, min(1.0, 1.0 - deduction)), 3)

        has_critical = any(i.severity == "critical" for i in issues)
        has_high = any(i.severity == "high" for i in issues)
        if has_critical or health_score < 0.55:
            overall_health = "impaired"
        elif has_high or health_score < 0.85:
            overall_health = "degraded"
        else:
            overall_health = "healthy"

        top_fixes: List[str] = []
        for iss in issues:
            for fx in iss.recommended_fixes:
                if fx not in top_fixes:
                    top_fixes.append(fx)
                if len(top_fixes) >= 6:
                    break
            if len(top_fixes) >= 6:
                break

        return SelfDiagnosticsReport(
            overall_health=overall_health,
            health_score=health_score,
            operational_count=operational_count,
            degraded_count=degraded_count,
            unavailable_count=unavailable_count,
            unreliable_count=len(unreliable_caps),
            issues=issues,
            top_fixes=top_fixes,
            failure_clusters=failure_clusters[:10],
            calibration_status=calibration_status,
        )
