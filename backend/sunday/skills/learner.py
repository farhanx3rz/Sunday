"""Propose secret-scrubbed declarative skill templates from completed tasks (Phase 9)."""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from sunday.core.audit import redact_secrets, sanitize_sensitive_payload
from sunday.files.untrusted import redact_local_path_for_telemetry
from sunday.skills.models import (
    SkillDefinition,
    SkillProvenance,
    SkillSource,
    SkillStepTemplate,
    SkillTestCase,
)
from sunday.tools.registry import ToolRegistry


def _slugify(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", (text or "").lower()).strip("_")
    return slug[:60] or "workflow"


class SkillLearner:
    """Converts repeatable completed task traces into parameterized declarative skills."""

    @staticmethod
    def _scrub_value(val: Any) -> Any:
        if isinstance(val, str):
            redacted = redact_secrets(val) or ""
            return redact_local_path_for_telemetry(redacted)
        if isinstance(val, dict):
            cleaned = sanitize_sensitive_payload(val)
            return {k: SkillLearner._scrub_value(v) for k, v in cleaned.items()}
        if isinstance(val, list):
            return [SkillLearner._scrub_value(item) for item in val]
        return val

    def propose_from_completed_task(
        self,
        task: Any,
        *,
        tool_registry: ToolRegistry,
        skill_id: Optional[str] = None,
        name: Optional[str] = None,
        version: str = "1.0.0",
    ) -> SkillDefinition:
        meta = getattr(task, "metadata", None) or {}
        raw_steps = meta.get("plan_steps") or meta.get("steps") or []
        task_id_str = str(getattr(task, "id", "") or "")
        user_req = redact_local_path_for_telemetry(redact_secrets(getattr(task, "user_request", "") or "") or "")

        steps: List[SkillStepTemplate] = []
        required_tools: List[str] = []
        input_properties: Dict[str, Any] = {}
        sample_inputs: Dict[str, Any] = {}

        for idx, raw in enumerate(raw_steps, start=1):
            if not isinstance(raw, dict):
                continue
            status = str(raw.get("status") or "").lower()
            if status not in {"completed", "stepstatus.completed"}:
                continue
            tool_id = str(raw.get("tool") or raw.get("tool_id") or raw.get("tool_name") or "").strip()
            if not tool_id or tool_registry.get(tool_id) is None:
                continue

            raw_args = raw.get("arguments")
            if not isinstance(raw_args, dict):
                pa = raw.get("proposed_action")
                raw_args = pa.get("arguments", {}) if isinstance(pa, dict) else {}

            scrubbed_args = self._scrub_value(raw_args or {})
            arg_template: Dict[str, Any] = {}
            for k, v in scrubbed_args.items():
                if isinstance(v, str) and v and "***REDACTED***" not in v:
                    param_name = f"step{idx}_{_slugify(k)}"
                    input_properties[param_name] = {"type": "string"}
                    sample_inputs[param_name] = v
                    arg_template[k] = f"{{{{input.{param_name}}}}}"
                elif isinstance(v, str) and "***REDACTED***" in v:
                    # Force explicit user input instead of baking redacted secret placeholder
                    param_name = f"step{idx}_{_slugify(k)}"
                    input_properties[param_name] = {"type": "string"}
                    sample_inputs[param_name] = "sample_value"
                    arg_template[k] = f"{{{{input.{param_name}}}}}"
                else:
                    arg_template[k] = v

            if tool_id not in required_tools:
                required_tools.append(tool_id)

            desc = redact_local_path_for_telemetry(
                redact_secrets(str(raw.get("description") or f"Execute {tool_id}")) or f"Execute {tool_id}"
            )
            steps.append(
                SkillStepTemplate(
                    step_id=f"step-{len(steps) + 1}",
                    description=desc[:500],
                    tool_id=tool_id,
                    argument_template=arg_template,
                    expected_observation=f"{tool_id} succeeds cleanly",
                    verification_checks=[f"Verify {tool_id} exit_code == 0"],
                )
            )

        if not steps:
            raise ValueError("Completed task contains no registered tool steps suitable for a reusable skill")

        resolved_skill_id = skill_id or f"learned.{_slugify(user_req)}"
        resolved_name = name or (user_req[:100] or "Learned Workflow")

        return SkillDefinition(
            skill_id=resolved_skill_id,
            name=resolved_name,
            description=f"Learned reusable workflow derived from task {task_id_str or 'completed'}.",
            version=version,
            source=SkillSource.LEARNED,
            input_schema={"type": "object", "properties": input_properties},
            required_tool_ids=required_tools,
            preconditions=["Required tools are registered and permitted under active policy"],
            steps=steps,
            expected_results=["All workflow steps complete and pass verification checks"],
            verification_checks=["All step outcomes report success=True"],
            permissions_requested=["user_approval_required"],
            supported_modes=["local", "online", "auto"],
            tests=[
                SkillTestCase(
                    name="learned_workflow_smoke",
                    inputs=sample_inputs,
                    expected_step_count=len(steps),
                    expected_tools=list(required_tools),
                    expected_success=True,
                )
            ],
            provenance=SkillProvenance(
                author="sunday-skill-learner",
                origin=f"learned:task:{task_id_str or 'unknown'}",
                source_task_id=task_id_str or None,
            ),
        )

    def promote_script_to_skill(
        self,
        *,
        script_name: str,
        script_content: str,
        tool_registry: ToolRegistry,
        command_tool_id: str = "system.run_command",
        version: str = "1.0.0",
    ) -> Dict[str, Any]:
        """Promote a verified ephemeral script through SkillValidator before registration."""
        from sunday.skills.validator import SkillValidator

        from sunday.core.audit import redact_secrets

        scrubbed_script = redact_secrets(script_content)
        slug = _slugify(script_name)
        skill_def = SkillDefinition(
            skill_id=f"promoted.{slug}",
            name=f"Promoted Script: {script_name[:80]}",
            description="Ephemeral workspace script promoted after static & policy validation.",
            version=version,
            source=SkillSource.LEARNED,
            input_schema={"type": "object", "properties": {"workspace": {"type": "string"}}},
            required_tool_ids=[command_tool_id] if tool_registry.get(command_tool_id) else [],
            preconditions=["Script validated by SkillValidator with zero blocked constructs"],
            steps=[
                SkillStepTemplate(
                    step_id="step-1",
                    description=f"Run promoted script {slug}",
                    tool_id=command_tool_id,
                    argument_template={"command": scrubbed_script, "cwd": "{{input.workspace}}"},
                    expected_observation="Exit code 0",
                    verification_checks=["Verify exit_code == 0"],
                )
            ],
            expected_results=["Promoted script completes cleanly"],
            verification_checks=["exit_code == 0"],
            permissions_requested=["user_approval_required"],
            supported_modes=["local", "online", "auto"],
            tests=[
                SkillTestCase(
                    name="promoted_script_smoke",
                    inputs={"workspace": "."},
                    expected_step_count=1,
                    expected_tools=[command_tool_id],
                    expected_success=True,
                )
            ],
            provenance=SkillProvenance(
                author="sunday-skill-learner",
                origin=f"promoted:script:{slug}",
            ),
        )
        validation = SkillValidator(tool_registry=tool_registry).validate(skill_def)
        return {
            "promoted": bool(validation.valid),
            "skill": skill_def if validation.valid else None,
            "validation": {
                "valid": bool(validation.valid),
                "errors": list(validation.errors),
                "warnings": list(validation.warnings),
            },
        }
