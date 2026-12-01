"""Closed skill-learning loop and agentskills.io SKILL.md import/export."""

from __future__ import annotations

import re
import threading
from typing import Any, Dict, List, Optional

from sunday.skills.models import (
    SkillDefinition,
    SkillProvenance,
    SkillSource,
    SkillStepTemplate,
)


def _bump_patch_version(version: str) -> str:
    parts = [p for p in (version or "1.0.0").strip().split(".") if p.isdigit()]
    while len(parts) < 3:
        parts.append("0")
    parts[2] = str(int(parts[2]) + 1)
    return ".".join(parts[:3])


class SkillLearningLoop:
    """Tracks skill execution telemetry, refines skills on failure/feedback, and supports SKILL.md."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._stats: Dict[str, Dict[str, Any]] = {}

    def record_execution(
        self,
        skill_id: str,
        *,
        success: bool,
        latency_ms: float = 0.0,
        error_summary: Optional[str] = None,
        user_feedback: Optional[str] = None,
    ) -> Dict[str, Any]:
        sid = str(skill_id or "").strip()
        with self._lock:
            rec = self._stats.setdefault(
                sid,
                {
                    "skill_id": sid,
                    "runs": 0,
                    "successes": 0,
                    "failures": 0,
                    "total_latency_ms": 0.0,
                    "avg_latency_ms": 0.0,
                    "success_rate": 1.0,
                    "recent_errors": [],
                    "feedback_notes": [],
                },
            )
            rec["runs"] += 1
            if success:
                rec["successes"] += 1
            else:
                rec["failures"] += 1
            rec["total_latency_ms"] += max(0.0, float(latency_ms))
            rec["avg_latency_ms"] = round(rec["total_latency_ms"] / rec["runs"], 2)
            rec["success_rate"] = round(rec["successes"] / rec["runs"], 4)
            if error_summary and error_summary.strip():
                rec["recent_errors"].append(error_summary.strip()[:240])
                rec["recent_errors"] = rec["recent_errors"][-10:]
            if user_feedback and user_feedback.strip():
                rec["feedback_notes"].append(user_feedback.strip()[:240])
                rec["feedback_notes"] = rec["feedback_notes"][-10:]
            return dict(rec)

    def get_stats(self, skill_id: str) -> Dict[str, Any]:
        with self._lock:
            return dict(
                self._stats.get(
                    skill_id,
                    {
                        "skill_id": skill_id,
                        "runs": 0,
                        "successes": 0,
                        "failures": 0,
                        "avg_latency_ms": 0.0,
                        "success_rate": 1.0,
                        "recent_errors": [],
                        "feedback_notes": [],
                    },
                )
            )

    def refine_skill_definition(
        self,
        skill_def: SkillDefinition,
        *,
        failure_reason: Optional[str] = None,
        user_feedback: Optional[str] = None,
    ) -> SkillDefinition:
        data = skill_def.model_dump()
        data["version"] = _bump_patch_version(skill_def.version)
        checks = list(data.get("verification_checks") or [])
        preconditions = list(data.get("preconditions") or [])
        if failure_reason and failure_reason.strip():
            note = f"Guard against: {failure_reason.strip()[:160]}"
            if note not in preconditions:
                preconditions.append(note)
        if user_feedback and user_feedback.strip():
            fb_check = f"Feedback check: {user_feedback.strip()[:160]}"
            if fb_check not in checks:
                checks.append(fb_check)
        data["preconditions"] = preconditions[:20]
        data["verification_checks"] = checks[:20]
        prov = dict(data.get("provenance") or {})
        prov["origin"] = f"{prov.get('origin', 'learned')}:refined@{data['version']}"
        data["provenance"] = prov
        return SkillDefinition.model_validate(data)

    @staticmethod
    def export_agentskills_md(skill_def: SkillDefinition) -> str:
        """Export a SkillDefinition into an agentskills.io-compatible SKILL.md document."""
        tools_str = ", ".join(skill_def.required_tool_ids)
        lines: List[str] = [
            "---",
            f"name: {skill_def.name}",
            f"skill_id: {skill_def.skill_id}",
            f"description: {skill_def.description}",
            f"version: {skill_def.version}",
            f"allowed-tools: [{tools_str}]",
            "license: Apache-2.0",
            "---",
            "",
            f"# {skill_def.name}",
            "",
            skill_def.description,
            "",
            "## Preconditions",
        ]
        for pre in skill_def.preconditions or ["Required tools are authorized"]:
            lines.append(f"- {pre}")
        lines.append("")
        lines.append("## Steps")
        for idx, step in enumerate(skill_def.steps, start=1):
            lines.append(f"{idx}. **{step.step_id}** (`{step.tool_id}`): {step.description}")
            if step.argument_template:
                lines.append(f"   - args: `{json.dumps(step.argument_template, sort_keys=True)}`")
        lines.append("")
        lines.append("## Verification")
        for chk in skill_def.verification_checks or ["Verify all steps succeed cleanly"]:
            lines.append(f"- {chk}")
        lines.append("")
        return "\n".join(lines)

    @staticmethod
    def import_agentskills_md(markdown_text: str, *, skill_id: Optional[str] = None) -> SkillDefinition:
        """Parse an agentskills.io SKILL.md document into a validated SkillDefinition."""
        text = (markdown_text or "").strip()
        frontmatter: Dict[str, str] = {}
        body = text
        fm_match = re.match(r"^---\s*\n(.*?)\n---\s*\n?(.*)$", text, re.DOTALL)
        if fm_match:
            fm_raw, body = fm_match.group(1), fm_match.group(2)
            for line in fm_raw.splitlines():
                if ":" in line:
                    k, v = line.split(":", 1)
                    frontmatter[k.strip().lower()] = v.strip()

        name = (frontmatter.get("name") or "Imported AgentSkill").strip()
        if len(name) < 2:
            name = f"Skill {name}".strip()
        raw_sid = skill_id or frontmatter.get("skill_id") or f"imported.{re.sub(r'[^a-z0-9]+', '_', name.lower()).strip('_') or 'skill'}"
        if len(raw_sid) < 3:
            raw_sid = f"skill.{raw_sid}"
        desc = frontmatter.get("description") or f"Imported skill {name}"
        if len(desc) < 4:
            desc = f"Skill: {desc}"
        version = frontmatter.get("version") or "1.0.0"

        allowed_raw = frontmatter.get("allowed-tools", "").strip("[] ")
        tools = [t.strip() for t in allowed_raw.split(",") if t.strip()]

        steps: List[SkillStepTemplate] = []
        step_re = re.compile(r"^\d+\.\s+\*\*([^*]+)\*\*\s+\(`([^`]+)`\):\s*(.+)$")
        args_re = re.compile(r"^-\s+args:\s*`(\{.*\})`\s*$")
        for line in body.splitlines():
            stripped = line.strip()
            m = step_re.match(stripped)
            if m:
                steps.append(
                    SkillStepTemplate(
                        step_id=m.group(1).strip()[:64],
                        tool_id=m.group(2).strip()[:128],
                        description=m.group(3).strip()[:500],
                    )
                )
            else:
                ma = args_re.match(stripped)
                if ma and steps:
                    try:
                        parsed_args = json.loads(ma.group(1))
                        if isinstance(parsed_args, dict):
                            steps[-1].argument_template = parsed_args
                    except Exception:
                        pass
        if not steps:
            fallback_tool = tools[0] if tools else "files.list_dir"
            steps.append(
                SkillStepTemplate(
                    step_id="step-1",
                    tool_id=fallback_tool,
                    description=desc[:500],
                )
            )
        if not tools:
            tools = list(dict.fromkeys(s.tool_id for s in steps))

        return SkillDefinition(
            skill_id=raw_sid[:128],
            name=name[:200],
            description=desc[:1000],
            version=version[:32],
            source=SkillSource.THIRD_PARTY,
            required_tool_ids=tools[:20],
            steps=steps[:20],
            provenance=SkillProvenance(author="agentskills.io", origin="imported:skill.md"),
        )


_loop_singleton: Optional[SkillLearningLoop] = None
_loop_lock = threading.Lock()


def get_skill_learning_loop() -> SkillLearningLoop:
    global _loop_singleton
    with _loop_lock:
        if _loop_singleton is None:
            _loop_singleton = SkillLearningLoop()
        return _loop_singleton
