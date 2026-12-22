"""Self-Introspection Engine for Sunday.

Answers capability, limitation, offline-readiness, permission, and change-history
questions strictly from the authoritative SelfModel, CapabilityRegistry, and
durable CapabilityEvent history. Never fabricates capabilities.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from sunday.cognition.capability_registry import CapabilityChangeRecord, CapabilityRegistry
from sunday.cognition.self_model import SelfModel
import logging
logger = logging.getLogger(__name__)


class IntrospectionEngine:
    """Evidence-based introspection over Sunday's live SelfModel and change history."""

    def __init__(self, registry: CapabilityRegistry) -> None:
        self.registry = registry

    @staticmethod
    def is_introspection_query(text: str) -> bool:
        q = (text or "").strip().lower()
        patterns = [
            r"\bwhat can you do\b",
            r"\bwhat tools do you have\b",
            r"\bwhich models can you use\b",
            r"\bcan you operate offline\b",
            r"\bcan you work offline\b",
            r"\bcan you access my files\b",
            r"\bcan you control my pc\b",
            r"\bwhy can't you\b",
            r"\bwhat permissions do you\b",
            r"\bautonomy mode\b",
            r"\bfull autonomy\b",
            r"\brestricted mode\b",
            r"\bcan you access my documents\b",
            r"\bwhat capabilities have you\b",
            r"\bwhat new capabilities\b",
            r"\bwhich services are\b",
            r"\bwhat are your limitations\b",
            r"\bfeatures working\b",
            r"\ball (of )?your features\b",
            r"\bany degraded\b",
            r"\bdegraded\b",
            r"\bfailing features\b",
            r"\bfeatures (are )?(down|broken|failing|degraded|unavailable)\b",
            r"\bstatus of (your )?features\b",
            r"\bhealth status\b",
            r"\bsystem status\b",
            r"\bcan you (browse|see my screen|control|inspect)\b",
            r"\bbrowser automation\b",
            r"\bdesktop automation\b",
            r"\bvision\b.*\bcapabilit",
            r"\b(?:is|are)\s+(?:your\s+)?memory\b",
            r"\bmemory\s+(?:functional|working|active|enabled|persistent|status)\b",
            r"\bcross[- ]session\s+memory\b",
            r"\bdo\s+you\s+(?:have|store|retain|keep)\s+(?:long[- ]term\s+|cross[- ]session\s+|persistent\s+)?(?:memory|memories)\b",
            r"\bremember\s+across\s+sessions\b",
            r"\b(?:system|machine|pc|my|this)\s+specs?\b",
            r"\bhardware\b",
            r"\bwhat\s+(?:gpu|cpu|os|graphics\s+card|processor|display|monitor)s?\b",
            r"\bhow\s+much\s+(?:ram|vram|memory|disk|storage|space)\b",
            r"\binstalled\s+(?:clis?|tools|runtimes)\b",
            r"\bcan\s+(?:my|this)\s+(?:pc|system|machine|computer)\s+run\b",
            r"\bsystem\s+info\b",
            r"\b(?:are\s+you\s+)?system\s+aware\b",
            r"\bwhat\s+features\b",
            r"\bwhat\s+else\s+can\s+you\s+do\b",
            r"\byour\s+capabilities\b",
            r"\bcan\s+you\s+draw\s+on\b",
            r"\bscreen\s+drawing\b",
            r"\bvisual\s+teaching\b",
            r"\bguided\s+walkthrough\b",
            r"\bcoding\s+orchestrator\b",
            r"\bcoding\s+cli\b",
            r"\bmorning\s+deck\b",
            r"\bproactive\b",
            r"\bmessaging\s+channels?\b",
            r"\bcan\s+you\s+(?:schedule|research)\b",
            r"\bwhat\s+skills\b",
            r"\bvoice\s+capabilit",
            r"\b(?:text\s+to\s+speech|speech\s+to\s+text)\b",
            r"\bwhat(?:'s| is)\s+(?:wrong|failing|broken)\b",
            r"\bwhat\s+(?:needs to be fixed|to fix|should i fix)\b",
            r"\bhow\s+(?:do i|to)\s+fix\b",
            r"\bself[- ]?diagnos",
            r"\bdiagnose\s+(?:yourself|sunday|system)\b",
            r"\broot\s+cause\b",
            r"\bhow\s+confident\b",
            r"\bhow\s+well\s+(?:can|could|would)\s+you\b",
            r"\bcan\s+you\s+reliably\b",
            r"\b(?:judge|rate|assess)\s+your\s+confidence\b",
            r"\bconfidence\s+(?:on|for|in|about)\b",
            r"\bhow\s+good\s+are\s+you\s+at\b",
            r"\blikelihood\s+of\s+succeeding\b",
            r"\bwhat\s+have\s+you\s+learned\b",
            r"\bpast\s+mistakes?\b",
            r"\blearned\s+from\b",
            r"\blessons\s+learned\b",
            r"\byour\s+mistakes\b",
            r"\byour\s+track\s+record\b",
            r"\bsuccess\s+rate\b",
            r"\bcalibration\b",
        ]
        return any(re.search(p, q) for p in patterns)

    def answer(
        self,
        question: str,
        *,
        self_model: SelfModel,
        history: Optional[List[CapabilityChangeRecord]] = None,
        account_id: str = "default",
        experience_store: Optional[Any] = None,
        competence_model: Optional[Any] = None,
        autonomy_ledger: Optional[Any] = None,
        event_repo: Optional[Any] = None,
    ) -> Dict[str, Any]:
        q = (question or "").strip().lower()
        op_caps = self_model.operational_capabilities()
        unavail_caps = self_model.unavailable_capabilities()
        state = self_model.operational_state

        if "offline" in q:
            offline_caps = [c for c in self_model.capabilities if c.offline_supported and c.operational]
            cloud_only = [c for c in self_model.capabilities if not c.offline_supported]
            lines = [
                f"Offline Lock is currently **{state.get('offline_lock', 'unlocked')}** (operating mode: **{state.get('operating_mode', 'local')}**).",
                f"Local models available: {', '.join(state.get('local_models', [])) or 'none'}.",
                f"Database/memory status: {state.get('memory', {}).get('status', 'unknown')}.",
                f"Operational offline capabilities ({len(offline_caps)}): " + (", ".join(c.name for c in offline_caps) or "none"),
            ]
            if cloud_only:
                lines.append("Cloud-dependent capabilities disabled when offline: " + ", ".join(c.name for c in cloud_only))
            return {"category": "offline_readiness", "answer": "\n".join(lines), "evidence": state}

        if any(k in q for k in ("gained", "changed", "new capabilities", "since the last update")):
            hist = history if history is not None else self.registry.get_change_history(limit=40)
            if not hist:
                return {"category": "change_history", "answer": "No capability changes have been recorded yet.", "evidence": []}
            lines = ["Recent capability history:"]
            for h in hist[:25]:
                lines.append(f"- `{h.event}`: **{h.capability_id}** v{h.version} (status={h.status}, source={h.source_module})")
            return {"category": "change_history", "answer": "\n".join(lines), "evidence": [h.model_dump(mode="json") for h in hist[:25]]}

        if any(k in q for k in ("permission", "permissions", "autonomy", "restricted mode", "full autonomy")):
            cur_autonomy = str(state.get("autonomy_mode", "restricted")).lower()
            cur_op = str(state.get("operating_mode", "local")).lower()
            cur_lock = str(state.get("offline_lock", "unlocked")).lower()
            approval_caps = [c.name for c in self_model.capabilities if c.requires_approval]
            if cur_autonomy == "full_autonomy":
                policy_note = "Human-in-the-loop approval pauses are bypassed while core path-safety, schema, and device-binding invariants remain enforced."
            else:
                policy_note = (
                    "Side-effecting/mutating operations require explicit human approval"
                    + (f" ({', '.join(approval_caps)})" if approval_caps else "")
                    + ", and task execution is limited to the System Orchestrator."
                )
            lines = [
                f"Current Autonomy Mode: **{cur_autonomy}** (operating_mode=**{cur_op}**, offline_lock=**{cur_lock}**).",
                policy_note,
            ]
            return {"category": "permissions", "answer": "\n".join(lines), "evidence": state}

        if any(k in q for k in ("draw", "canvas", "walkthrough", "screen teaching", "visual teaching", "companion")):
            matched = [c for c in self_model.capabilities if c.id in ("companion.screen_teaching", "vision.perception")]
            lines = ["**Companion & Visual Teaching Capabilities:**"]
            for c in matched:
                lines.append(f"- **{c.name}** (`{c.id}`): status=**{c.status}** — {c.description}")
            return {"category": "companion", "answer": "\n".join(lines), "evidence": [c.model_dump(mode="json") for c in matched]}

        if any(
            k in q
            for k in (
                "how confident",
                "how well can you",
                "how well could you",
                "how well would you",
                "can you reliably",
                "judge your confidence",
                "rate your confidence",
                "assess your confidence",
                "confidence on",
                "confidence for",
                "confidence in",
                "confidence about",
                "how good are you at",
                "likelihood of succeeding",
            )
        ):
            from sunday.cognition.task_confidence import TaskConfidenceAssessor

            exp = experience_store
            if exp is None:
                try:
                    from sunday.cognition.experience_learner import get_experience_learning_store

                    exp = get_experience_learning_store()
                except Exception:
                    exp = None
            assessment = TaskConfidenceAssessor.assess(
                question,
                self_model=self_model,
                account_id=account_id,
                experience_store=exp,
                competence_model=competence_model,
                autonomy_ledger=autonomy_ledger,
            )
            return {
                "category": "task_confidence",
                "answer": assessment.detailed_markdown(),
                "evidence": assessment.model_dump(mode="json"),
            }

        if any(
            k in q
            for k in (
                "what have you learned",
                "past mistake",
                "learned from",
                "lessons learned",
                "your mistakes",
                "track record",
                "success rate",
                "calibration",
            )
        ):
            exp = experience_store
            if exp is None:
                try:
                    from sunday.cognition.experience_learner import get_experience_learning_store

                    exp = get_experience_learning_store()
                except Exception:
                    exp = None
            lines = ["**Learned Experience & Empirical Track Record:**"]
            ev_payload: Dict[str, Any] = {}
            if exp is not None:
                summary = exp.get_summary(account_id)
                ev_payload["learning_summary"] = summary.model_dump(mode="json")
                lines.append(
                    f"- **Experience Store:** {summary.active_mistakes} active mistake(s), "
                    f"{summary.mitigated_mistakes} mitigated, {summary.resolved_mistakes} resolved, "
                    f"{summary.proven_successes} proven success pattern(s)."
                )
                if summary.recent_mistakes:
                    lines.append("- **Recent Mistakes / Watchouts:**")
                    for m in summary.recent_mistakes[:4]:
                        lines.append(f"  - [{m.status}] {m.title}: {m.guidance}")
                if summary.recent_successes:
                    lines.append("- **Proven Success Patterns:**")
                    for s in summary.recent_successes[:4]:
                        lines.append(f"  - {s.title} (x{s.reinforcement_count} verified)")
            if competence_model is not None:
                try:
                    cal = competence_model.calibration_report()
                    ev_payload["calibration"] = cal
                    lines.append(
                        f"- **Calibration (B1):** samples={cal.get('sample_size', 0)}, "
                        f"brier={cal.get('brier_score', 0.0)}, ece={cal.get('ece', 0.0)}, "
                        f"regime_change={cal.get('regime_change_detected', False)}"
                    )
                except Exception as exc:
                    logger.debug("Ignored error in answer: %s", exc)
            tested = [c for c in self_model.capabilities if c.competence.sample_count > 0]
            if tested:
                lines.append("- **Measured Capability Competence:**")
                for c in tested[:8]:
                    rate_pct = round((c.competence.success_rate or 0.0) * 100)
                    lines.append(
                        f"  - **{c.name}** (`{c.id}`): {c.competence.competence_state} "
                        f"({rate_pct}% over {c.competence.sample_count} verified runs)"
                    )
            return {"category": "learning_and_experience", "answer": "\n".join(lines), "evidence": ev_payload}

        if any(
            k in q
            for k in (
                "control my pc",
                "access my files",
                "access my documents",
                "pc worker",
                "files",
                "browse",
                "browser",
                "desktop",
                "window",
                "screen",
                "vision",
                "ocr",
            )
        ):
            target_ids = (
                "files.operations",
                "pc.automation",
                "browser.automation",
                "desktop.automation",
                "vision.perception",
            )
            matched = [c for c in self_model.capabilities if c.id in target_ids]
            worker = state.get("pc_worker", {})
            lines = [f"PC Worker status: **{worker.get('status', 'unknown')}** ({worker.get('detail', '')})."]
            for c in matched:
                approval_note = " (requires explicit human approval for mutating actions)" if c.requires_approval else ""
                lim_note = f" — Unavailable reason: {'; '.join(c.limitations)}" if not c.operational and c.limitations else ""
                lines.append(f"- **{c.name}** (`{c.id}`): status=**{c.status}**{approval_note}{lim_note}")
            if not matched:
                lines.append("No PC, browser, desktop, or vision automation capabilities are currently registered.")
            return {"category": "pc_and_files", "answer": "\n".join(lines), "evidence": [c.model_dump(mode="json") for c in matched]}

        if any(
            k in q
            for k in (
                "limitation",
                "unavailable",
                "why can't",
                "degraded",
                "failing",
                "broken",
                "down",
                "working fine",
                "all of your features",
                "what's wrong",
                "what is wrong",
                "what to fix",
                "needs to be fixed",
                "should i fix",
                "how to fix",
                "how do i fix",
                "diagnos",
                "root cause",
            )
        ):
            from sunday.cognition.self_diagnostics import SelfDiagnosticsEngine

            report = SelfDiagnosticsEngine.diagnose(
                self_model=self_model,
                event_repo=event_repo,
                account_id=account_id,
                experience_store=experience_store,
                competence_model=competence_model,
                autonomy_ledger=autonomy_ledger,
            )
            return {
                "category": "diagnostics",
                "answer": report.detailed_markdown(),
                "evidence": report.model_dump(mode="json"),
            }

        if any(k in q for k in ("memory", "memories", "cross-session", "across sessions")):
            mem = state.get("memory", {})
            mem_status = mem.get("status", "unknown")
            lines = [
                f"Persistent Cross-Session Memory status: **{mem_status}**.",
                "Sunday stores cross-session conversations, extracted memories, embeddings, and user profile preferences in its SQL database scoped strictly to your account and owner ID.",
                "Sensitive and private memories are scrubbed and automatically withheld from external/cloud models, while remaining available to local models.",
            ]
            return {"category": "memory", "answer": "\n".join(lines), "evidence": mem}

        if "model" in q and not any(k in q for k in ("specs", "hardware", "gpu", "vram", "cpu", "ram", "disk", "storage", "can my pc run", "can this machine run")):
            lines = [
                f"Active model: **{state.get('active_model', 'none')}**",
                f"Local models: {', '.join(state.get('local_models', [])) or 'none'}",
                f"Cloud models (available when online & unlocked): {', '.join(state.get('cloud_models', [])) or 'none'}",
            ]
            return {"category": "models", "answer": "\n".join(lines), "evidence": state}

        if any(
            k in q
            for k in (
                "specs",
                "spec ",
                "hardware",
                "gpu",
                "vram",
                "cpu",
                "processor",
                "ram",
                "disk",
                "storage",
                "monitor",
                "display",
                "battery",
                "installed cli",
                "installed runtime",
                "system info",
                "what os",
                "can my pc run",
                "can this machine run",
                "system aware",
            )
        ):
            sp = self_model.system_profile or {}
            detail_block = ""
            if sp:
                try:
                    from sunday.core.system_profile import HostSystemProfile

                    detail_block = HostSystemProfile.model_validate(sp).detailed_summary()
                except Exception:
                    detail_block = f"- **OS:** {sp.get('os_name', 'unknown')} {sp.get('os_release', '')}\n- **CPU:** {sp.get('cpu_name', 'unknown')}\n- **RAM:** {sp.get('ram_available_gb', '?')}/{sp.get('ram_total_gb', '?')} GB"
            else:
                detail_block = "Host hardware profile is not yet populated."

            lines = [
                "**Host System & Runtime Profile:**",
                detail_block,
                f"- **Active Model:** {state.get('active_model', 'none')} | **Local Models:** {', '.join(state.get('local_models', [])) or 'none'} | **Cloud Models:** {', '.join(state.get('cloud_models', [])) or 'none'}",
            ]
            return {"category": "system_hardware", "answer": "\n".join(lines), "evidence": sp or state}

        if any(k in q for k in ("coding orchestrator", "coding cli", "worktree")):
            matched = [c for c in self_model.capabilities if c.id == "coding.orchestrator"]
            clis = (self_model.system_profile or {}).get("installed_coding_clis") or []
            lines = ["**Multi-Agent Coding CLI Orchestrator:**"]
            for c in matched:
                lines.append(f"- **{c.name}** (`{c.id}`): status=**{c.status}** — {c.description}")
            lines.append(f"- **Detected Coding CLIs on Host:** {', '.join(clis) or 'none'}")
            return {"category": "coding", "answer": "\n".join(lines), "evidence": {"capabilities": [c.model_dump(mode="json") for c in matched], "installed_coding_clis": clis}}

        if any(k in q for k in ("channel", "telegram", "whatsapp", "discord", "slack", "messaging")):
            matched = [c for c in self_model.capabilities if c.id == "channels.messaging"]
            lines = ["**Multi-Channel Messaging Capabilities:**"]
            for c in matched:
                lim_note = f" (Unavailable: {'; '.join(c.limitations)})" if not c.operational and c.limitations else ""
                lines.append(f"- **{c.name}** (`{c.id}`): status=**{c.status}**{lim_note} — {c.description}")
            return {"category": "channels", "answer": "\n".join(lines), "evidence": [c.model_dump(mode="json") for c in matched]}

        if any(k in q for k in ("research", "schedule", "reminder", "skill", "morning deck", "proactive", "voice", "tts", "stt", "elevenlabs", "kokoro", "whistle")):
            target_ids = (
                "research.web_intelligence",
                "automation.scheduler",
                "skills.workflows",
                "proactive.morning_deck",
                "voice.stt",
                "voice.tts",
                "voice.cloud_tts",
            )
            matched = [c for c in self_model.capabilities if c.id in target_ids]
            lines = ["**Research, Automation, Proactive & Voice Capabilities:**"]
            for c in matched:
                lim_note = f" (Unavailable: {'; '.join(c.limitations)})" if not c.operational and c.limitations else ""
                lines.append(f"- **{c.name}** (`{c.id}`): status=**{c.status}**{lim_note} — {c.description}")
            return {"category": "features", "answer": "\n".join(lines), "evidence": [c.model_dump(mode="json") for c in matched]}

        # General "What can you do?" / "What tools do you have?"
        lines = [
            f"I am **{self_model.identity.get('name', 'Sunday')}** — {self_model.identity.get('purpose', '')}",
        ]
        host_compact = self_model._host_compact_text() if hasattr(self_model, "_host_compact_text") else ""
        if host_compact:
            lines.append(f"**Host System:**\n{host_compact}")
        lines.append(f"**Operational Capabilities ({len(op_caps)}):**")
        for c in op_caps:
            tools_str = f" [tools: {', '.join(c.tools[:5])}{'...' if len(c.tools) > 5 else ''}]" if c.tools else ""
            lines.append(f"- **{c.name}** (`{c.id}`): {c.description}{tools_str}")
        if unavail_caps:
            lines.append(f"\n**Currently Unavailable / Degraded ({len(unavail_caps)}):**")
            for c in unavail_caps:
                reason = "; ".join(c.limitations) if c.limitations else c.status
                lines.append(f"- **{c.name}** (`{c.id}`): {c.status} ({reason})")
        if self_model.diagnostics:
            health = self_model.diagnostics.get("overall_health", "healthy")
            score_pct = round(float(self_model.diagnostics.get("health_score", 1.0)) * 100)
            lines.append(f"\n**Self-Health:** {health.upper()} ({score_pct}%)")
            top_fixes = self_model.diagnostics.get("top_fixes") or []
            if top_fixes:
                lines.append("**Top Recommended Fixes:** " + "; ".join(top_fixes[:3]))
        return {"category": "capabilities", "answer": "\n".join(lines), "evidence": [c.model_dump(mode="json") for c in self_model.capabilities]}
