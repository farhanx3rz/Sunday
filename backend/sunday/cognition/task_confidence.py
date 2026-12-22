"""Pre-task Confidence & Suitability Assessor for Sunday.

Evaluates how well Sunday can perform a proposed task using:
- Capability readiness & Offline Lock / dependency blockers
- Empirical competence (success rate + Wilson lower bound)
- B1 Calibrated Beta-Binomial local confidence
- A1 Earned Autonomy levels
- Closed-loop ExperienceLearningStore active mistakes and proven successes
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Sequence
from pydantic import BaseModel, Field

from sunday.cognition.self_diagnostics import SelfDiagnosticsEngine
import logging
logger = logging.getLogger(__name__)

_DOMAIN_KEYWORD_MAP: Dict[str, tuple[str, ...]] = {
    "files.operations": ("file", "files", "folder", "directory", "document", "pdf", "docx", "xlsx", "csv", "markdown", "json", "jsonl", "read", "write", "edit", "archive"),
    "browser.automation": ("browser", "web", "website", "webpage", "url", "http", "https", "scrape", "playwright", "click", "tab", "navigate", "download"),
    "desktop.automation": ("desktop", "window", "windows", "notepad", "explorer", "uia", "clipboard", "hotkey", "dialog", "application", "app"),
    "vision.perception": ("screen", "screenshot", "ocr", "visual", "image", "capture", "gui", "button"),
    "terminal.sessions": ("terminal", "shell", "powershell", "bash", "cmd", "cli", "interactive"),
    "process.management": ("process", "processes", "daemon", "background", "pid", "logs", "kill"),
    "windows.administration": ("registry", "service", "services", "package", "packages", "winget", "pip", "scheduled", "notify", "system info"),
    "research.web_intelligence": ("research", "citations", "sources", "search", "investigate", "compare"),
    "automation.scheduler": ("schedule", "cron", "reminder", "recurring", "timer", "trigger"),
    "skills.workflows": ("skill", "skills", "workflow", "workflows"),
    "coding.orchestrator": ("code", "coding", "repo", "repository", "pytest", "test", "tests", "bug", "refactor", "patch", "worktree", "git"),
    "memory.long_term": ("memory", "memories", "remember", "recall", "profile", "preference"),
    "voice.stt": ("voice", "speech", "transcribe", "microphone", "stt", "audio"),
    "voice.tts": ("speak", "tts", "voice", "kokoro", "read aloud"),
    "channels.messaging": ("telegram", "whatsapp", "discord", "slack", "channel", "message"),
    "companion.screen_teaching": ("draw", "canvas", "walkthrough", "teach", "highlight"),
}

_CAP_TO_AUTONOMY_CATEGORY: Dict[str, str] = {
    "files.operations": "files_mutation",
    "browser.automation": "browser_actions",
    "desktop.automation": "desktop_control",
    "vision.perception": "desktop_control",
    "coding.orchestrator": "code_and_tests",
    "terminal.sessions": "system_commands",
    "process.management": "system_commands",
    "windows.administration": "system_commands",
    "pc.automation": "system_commands",
}


class CapabilityReadinessMatch(BaseModel):
    """Readiness and empirical competence assessment for one matched capability."""

    capability_id: str
    name: str
    status: str
    operational: bool
    competence_state: str = "untested"
    empirical_success_rate: Optional[float] = None
    sample_count: int = 0
    confidence_lower: Optional[float] = None
    confidence_upper: Optional[float] = None
    calibrated_local_prob: Optional[float] = None
    autonomy_level: Optional[int] = None
    requires_approval: bool = False
    blockers: List[str] = Field(default_factory=list)
    risks: List[str] = Field(default_factory=list)


class TaskConfidenceAssessment(BaseModel):
    """Honest, evidence-backed pre-task confidence and suitability assessment."""

    task_description: str
    confidence_score: float = Field(..., ge=0.0, le=1.0)
    confidence_band: str  # "high" | "moderate" | "low" | "blocked"
    expected_quality: str  # "strong" | "capable_with_caution" | "uncertain" | "cannot_complete_until_fixed"
    can_execute: bool = True
    epistemic_status: str = "untested_prior"  # "empirically_calibrated" | "partially_calibrated" | "untested_prior"
    matched_capabilities: List[CapabilityReadinessMatch] = Field(default_factory=list)
    strengths: List[str] = Field(default_factory=list)
    risks: List[str] = Field(default_factory=list)
    blockers: List[str] = Field(default_factory=list)
    recommended_fixes: List[str] = Field(default_factory=list)
    relevant_lessons: List[Dict[str, Any]] = Field(default_factory=list)
    routing_recommendation: str = "run_local"
    rationale: str = ""

    def compact_prompt_block(self, max_chars: int = 1000) -> str:
        pct = round(self.confidence_score * 100)
        lines = [
            f"Pre-Task Self-Assessment: confidence={pct}% ({self.confidence_band}, {self.epistemic_status}), "
            f"quality={self.expected_quality}, can_execute={self.can_execute}, route={self.routing_recommendation}",
        ]
        if self.blockers:
            lines.append("Blockers: " + "; ".join(self.blockers[:3]))
        if self.risks:
            lines.append("Risks: " + "; ".join(self.risks[:3]))
        if self.recommended_fixes:
            lines.append("Fixes Needed: " + "; ".join(self.recommended_fixes[:2]))
        if self.relevant_lessons:
            lesson_notes = [
                f"[{l.get('lesson_type', 'lesson')}] {l.get('guidance', l.get('title', ''))}"
                for l in self.relevant_lessons[:3]
            ]
            lines.append("Past Lessons: " + " | ".join(lesson_notes))
        return "\n".join(lines)[:max_chars]

    def detailed_markdown(self) -> str:
        pct = round(self.confidence_score * 100)
        lines = [
            f"**Task Confidence Assessment: {pct}% ({self.confidence_band.upper()})**",
            f"- **Expected Quality:** {self.expected_quality.replace('_', ' ')}",
            f"- **Epistemic Basis:** {self.epistemic_status.replace('_', ' ')}",
            f"- **Can Execute Now:** {'Yes' if self.can_execute else 'No (blocked)'}",
            f"- **Routing Recommendation:** `{self.routing_recommendation}`",
        ]
        if self.matched_capabilities:
            lines.append("")
            lines.append("**Matched Capabilities:**")
            for m in self.matched_capabilities:
                emp = (
                    f"{round((m.empirical_success_rate or 0.0) * 100)}% over {m.sample_count} runs"
                    if m.sample_count > 0 and m.empirical_success_rate is not None
                    else "untested"
                )
                lines.append(f"- **{m.name}** (`{m.capability_id}`): status=**{m.status}**, empirical={emp}")
        if self.blockers:
            lines.append("")
            lines.append("**Blockers:**")
            for b in self.blockers:
                lines.append(f"- {b}")
        if self.strengths:
            lines.append("")
            lines.append("**Strengths:**")
            for s in self.strengths[:4]:
                lines.append(f"- {s}")
        if self.risks:
            lines.append("")
            lines.append("**Risks & Uncertainties:**")
            for r in self.risks[:5]:
                lines.append(f"- {r}")
        if self.recommended_fixes:
            lines.append("")
            lines.append("**Recommended Fixes Before/During Execution:**")
            for f in self.recommended_fixes[:4]:
                lines.append(f"- {f}")
        if self.relevant_lessons:
            lines.append("")
            lines.append("**Relevant Lessons Learned:**")
            for l in self.relevant_lessons[:4]:
                lines.append(f"- [{l.get('lesson_type', 'lesson')}] {l.get('title', '')}: {l.get('guidance', '')}")
        return "\n".join(lines)


class TaskConfidenceAssessor:
    """Assesses Sunday's confidence and readiness to perform a specific task."""

    @classmethod
    def match_capabilities(
        cls,
        task_description: str,
        *,
        self_model: Any,
        planned_tools: Optional[Sequence[str]] = None,
        max_matches: int = 5,
    ) -> List[Any]:
        caps = list(getattr(self_model, "capabilities", []) or [])
        cap_by_id = {c.id: c for c in caps}
        tokens = set(re.findall(r"[a-z0-9_.\-]{2,}", (task_description or "").lower()))
        q_low = (task_description or "").lower()

        scores: Dict[str, float] = {}
        # 1. Explicit planned tools
        for tid in planned_tools or []:
            for cap in caps:
                if tid in (cap.tools or []):
                    scores[cap.id] = scores.get(cap.id, 0.0) + 10.0

        # 2. Domain keyword mapping
        for cap_id, keywords in _DOMAIN_KEYWORD_MAP.items():
            if cap_id not in cap_by_id:
                continue
            hits = sum(1 for kw in keywords if (kw in tokens or (" " in kw and kw in q_low)))
            if hits > 0:
                scores[cap_id] = scores.get(cap_id, 0.0) + 2.5 * hits

        # 3. Direct metadata overlap
        for cap in caps:
            hay = f"{cap.id} {cap.name} {cap.description} {' '.join(cap.tools or [])}".lower()
            overlap = sum(1 for tok in tokens if len(tok) >= 4 and tok in hay)
            if overlap > 0:
                scores[cap.id] = scores.get(cap.id, 0.0) + 0.8 * overlap

        # Coding requests typically also rely on file operations
        if "coding.orchestrator" in scores and "files.operations" in cap_by_id:
            scores["files.operations"] = max(scores.get("files.operations", 0.0), 2.0)

        ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)
        matched = [cap_by_id[cid] for cid, sc in ranked[:max_matches] if sc >= 2.0 and cid in cap_by_id]
        if not matched:
            for fallback_id in ("reasoning.cognitive_brain", "conversation.core"):
                if fallback_id in cap_by_id:
                    matched.append(cap_by_id[fallback_id])
        return matched

    @classmethod
    def assess(
        cls,
        task_description: str,
        *,
        self_model: Any,
        account_id: str = "default",
        planned_tools: Optional[Sequence[str]] = None,
        experience_store: Optional[Any] = None,
        competence_model: Optional[Any] = None,
        autonomy_ledger: Optional[Any] = None,
    ) -> TaskConfidenceAssessment:
        matched_caps = cls.match_capabilities(
            task_description,
            self_model=self_model,
            planned_tools=planned_tools,
        )
        op_state = dict(getattr(self_model, "operational_state", {}) or {})
        offline_lock = str(op_state.get("offline_lock", "unlocked")).lower()
        autonomy_mode = str(op_state.get("autonomy_mode", "restricted")).lower()

        autonomy_levels: Dict[str, int] = {}
        if autonomy_ledger is not None:
            try:
                dash = autonomy_ledger.get_dashboard(ledger_limit=5)
                autonomy_levels = {
                    str(c.get("category")): int(c.get("level", 1))
                    for c in (dash.get("cards") or [])
                }
            except Exception:
                autonomy_levels = {}

        cap_matches: List[CapabilityReadinessMatch] = []
        cap_scores: List[float] = []
        blockers: List[str] = []
        strengths: List[str] = []
        risks: List[str] = []
        recommended_fixes: List[str] = []
        calibrated_caps = 0
        partial_caps = 0

        for cap in matched_caps:
            comp = cap.competence
            status_low = str(cap.status).lower()
            cap_blockers: List[str] = []
            cap_risks: List[str] = []

            if status_low in {"unavailable", "unauthorized", "disabled"}:
                reason = "; ".join(cap.limitations) if cap.limitations else status_low
                b_msg = f"{cap.name} (`{cap.id}`) is {status_low}: {reason}"
                cap_blockers.append(b_msg)
                blockers.append(b_msg)
                for fx in SelfDiagnosticsEngine.fixes_for_capability(cap, offline_lock=offline_lock):
                    if fx not in recommended_fixes:
                        recommended_fixes.append(fx)
            elif status_low == "degraded":
                reason = "; ".join(cap.limitations) if cap.limitations else "degraded dependency"
                r_msg = f"{cap.name} (`{cap.id}`) is degraded: {reason}"
                cap_risks.append(r_msg)
                risks.append(r_msg)

            # Base empirical score
            if comp.sample_count >= 3 and comp.success_rate is not None:
                calibrated_caps += 1
                lo = comp.confidence_lower if comp.confidence_lower is not None else comp.success_rate
                base = 0.65 * float(comp.success_rate) + 0.35 * float(lo)
                if comp.competence_state == "unreliable":
                    r_msg = f"{cap.name} has low empirical reliability ({round(comp.success_rate * 100)}% over {comp.sample_count} runs)."
                    cap_risks.append(r_msg)
                    risks.append(r_msg)
                    for fx in SelfDiagnosticsEngine.fixes_for_capability(cap, offline_lock=offline_lock):
                        if fx not in recommended_fixes:
                            recommended_fixes.append(fx)
                elif comp.success_rate >= 0.85:
                    strengths.append(f"{cap.name} is verified at {round(comp.success_rate * 100)}% over {comp.sample_count} runs.")
            elif comp.sample_count > 0 and comp.success_rate is not None:
                partial_caps += 1
                base = 0.50 * float(comp.success_rate) + 0.50 * 0.72
            else:
                base = 0.72 if cap.operational else 0.45

            # B1 calibrated prediction blend
            cal_prob: Optional[float] = None
            if competence_model is not None:
                try:
                    pred = competence_model.predict_local_confidence(cap.id)
                    if int(pred.get("sample_size", 0)) >= 3:
                        cal_prob = float(pred["local_confidence"])
                        base = 0.70 * base + 0.30 * cal_prob
                        if int(pred.get("sample_size", 0)) >= 5 and comp.sample_count < 3:
                            calibrated_caps += 1
                except Exception:
                    cal_prob = None

            if status_low == "degraded":
                base = max(0.15, base - 0.20)

            aut_cat = _CAP_TO_AUTONOMY_CATEGORY.get(cap.id)
            aut_lvl = autonomy_levels.get(aut_cat) if aut_cat else None
            if aut_lvl == 0:
                r_msg = f"Autonomy category '{aut_cat}' is demoted to L0; explicit approval is required."
                cap_risks.append(r_msg)
                risks.append(r_msg)

            if cap.requires_approval and autonomy_mode != "full_autonomy":
                cap_risks.append("Requires human approval in Restricted mode.")

            if cap.operational and comp.sample_count == 0:
                strengths.append(f"{cap.name} is operational (no empirical failures recorded).")

            cap_scores.append(base)
            cap_matches.append(
                CapabilityReadinessMatch(
                    capability_id=cap.id,
                    name=cap.name,
                    status=cap.status,
                    operational=cap.operational,
                    competence_state=comp.competence_state,
                    empirical_success_rate=comp.success_rate,
                    sample_count=comp.sample_count,
                    confidence_lower=comp.confidence_lower,
                    confidence_upper=comp.confidence_upper,
                    calibrated_local_prob=cal_prob,
                    autonomy_level=aut_lvl,
                    requires_approval=cap.requires_approval,
                    blockers=cap_blockers,
                    risks=cap_risks,
                )
            )

        # Pull relevant lessons from ExperienceLearningStore
        relevant_lessons_dicts: List[Dict[str, Any]] = []
        mistake_penalty = 0.0
        success_boost = 0.0
        if experience_store is not None:
            try:
                lessons = experience_store.get_relevant_lessons(
                    account_id=str(account_id or "default"),
                    query=task_description,
                    capability_ids=[c.id for c in matched_caps],
                    tool_ids=list(planned_tools or []),
                    limit=6,
                )
                has_active_mistake = False
                for l in lessons:
                    relevant_lessons_dicts.append(
                        {
                            "lesson_id": l.lesson_id,
                            "lesson_type": l.lesson_type,
                            "status": l.status,
                            "capability_id": l.capability_id,
                            "title": l.title,
                            "guidance": l.guidance,
                            "occurrence_count": l.occurrence_count,
                            "reinforcement_count": l.reinforcement_count,
                        }
                    )
                    if l.lesson_type == "mistake" and l.status == "active":
                        has_active_mistake = True
                        mistake_penalty = min(0.25, mistake_penalty + min(0.12, 0.05 + 0.03 * l.consecutive_failures))
                        risks.append(f"Active past mistake ({l.title}): {l.guidance}")
                    elif l.lesson_type == "success" and l.reinforcement_count >= 2:
                        strengths.append(f"Proven workflow ({l.title}, x{l.reinforcement_count} verified).")
                        if not has_active_mistake:
                            success_boost = min(0.08, success_boost + 0.03)
            except Exception as exc:
                logger.debug("Ignored error in assess: %s", exc)

        # Epistemic status
        if matched_caps and calibrated_caps == len(matched_caps):
            epistemic_status = "empirically_calibrated"
        elif calibrated_caps > 0 or partial_caps > 0:
            epistemic_status = "partially_calibrated"
        else:
            epistemic_status = "untested_prior"
            risks.append("No verified historical runs recorded yet for matched capabilities (confidence uses structural prior).")

        can_execute = len(blockers) == 0
        if not can_execute:
            raw_score = min(0.15, max(0.02, (min(cap_scores) if cap_scores else 0.10) * 0.2))
            confidence_score = round(raw_score, 3)
            confidence_band = "blocked"
            expected_quality = "cannot_complete_until_fixed"
            routing_recommendation = "fix_blockers_first"
            rationale = f"Blocked by {len(blockers)} hard prerequisite failure(s)."
        else:
            weak_link = min(cap_scores) if cap_scores else 0.72
            mean_score = (sum(cap_scores) / len(cap_scores)) if cap_scores else 0.72
            combined = (0.70 * weak_link + 0.30 * mean_score) - mistake_penalty + success_boost
            confidence_score = round(max(0.05, min(0.97, combined)), 3)

            if confidence_score >= 0.80:
                confidence_band = "high"
                expected_quality = "strong"
            elif confidence_score >= 0.55:
                confidence_band = "moderate"
                expected_quality = "capable_with_caution"
            else:
                confidence_band = "low"
                expected_quality = "uncertain"

            needs_approval = any(m.requires_approval for m in cap_matches) and autonomy_mode != "full_autonomy"
            if needs_approval:
                routing_recommendation = "ask_user_approval"
            elif confidence_score < 0.65 and op_state.get("cloud_models") and offline_lock != "locked":
                routing_recommendation = "escalate_cloud"
            else:
                routing_recommendation = "run_local"

            rationale = (
                f"Assessed {len(cap_matches)} capability(ies) ({epistemic_status}); "
                f"confidence={round(confidence_score * 100)}% ({confidence_band})."
            )

        return TaskConfidenceAssessment(
            task_description=task_description,
            confidence_score=confidence_score,
            confidence_band=confidence_band,
            expected_quality=expected_quality,
            can_execute=can_execute,
            epistemic_status=epistemic_status,
            matched_capabilities=cap_matches,
            strengths=list(dict.fromkeys(strengths))[:6],
            risks=list(dict.fromkeys(risks))[:6],
            blockers=list(dict.fromkeys(blockers))[:6],
            recommended_fixes=list(dict.fromkeys(recommended_fixes))[:6],
            relevant_lessons=relevant_lessons_dicts[:6],
            routing_recommendation=routing_recommendation,
            rationale=rationale,
        )
