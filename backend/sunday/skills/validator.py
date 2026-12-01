"""Declarative skill security, provenance, and tool-allowlist validation (Phase 9)."""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import re
from typing import Any, Dict, List, Optional

from sunday.skills.models import SkillDefinition, SkillSource, compute_skill_integrity_hash
from sunday.tools.registry import ToolRegistry


_SKILL_ID_RE = re.compile(r"^[a-z][a-z0-9_.-]{2,120}$")
_SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+(?:[-+][a-zA-Z0-9.-]+)?$")

_FORBIDDEN_CODE_OR_ESCALATION_PATTERNS = (
    ("arbitrary_code_eval", re.compile(r"\b(?:eval|exec|__import__|compile)\s*\(", re.IGNORECASE)),
    ("subprocess_execution", re.compile(r"\b(?:subprocess|os\.system|os\.popen|pty\.spawn)\b", re.IGNORECASE)),
    ("dynamic_import", re.compile(r"\bimportlib\b", re.IGNORECASE)),
    ("script_injection", re.compile(r"<\s*script\b|new\s+Function\s*\(", re.IGNORECASE)),
    ("shell_escalation", re.compile(r"\b(?:powershell(?:\.exe)?|cmd\.exe|bash\s+-c|sh\s+-c|curl\s+[^|]+\|\s*(?:sh|bash))\b", re.IGNORECASE)),
    ("firewall_tampering", re.compile(r"\b(?:netsh|advfirewall|(?:Set|New|Remove|Disable)-NetFirewall\w*|disable[_\s]+firewall)\b", re.IGNORECASE)),
    ("policy_bypass", re.compile(r"\b(?:disable[_\s]+offline[_\s]*lock|bypass[_\s]+policy|override[_\s]+permission|grant[_\s]+all)\b", re.IGNORECASE)),
)

_FORBIDDEN_PERMISSION_TOKENS = frozenset(
    {
        "override_policy",
        "bypass_policy",
        "disable_offline_lock",
        "disable_firewall",
        "grant_all",
        "root_shell",
        "admin_escalation",
        "add_tool",
        "register_tool",
    }
)

_HIGH_RISK_THIRD_PARTY_TOOLS = frozenset({"system.run_command", "system.restricted_action"})


@dataclass
class SkillValidationResult:
    valid: bool
    errors: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)


class SkillValidator:
    """Validates skill schemas, provenance, integrity, and tool-only boundaries."""

    def __init__(self, tool_registry: ToolRegistry) -> None:
        self.tool_registry = tool_registry

    def validate(
        self,
        definition: SkillDefinition,
        *,
        expected_integrity_hash: Optional[str] = None,
    ) -> SkillValidationResult:
        errors: List[str] = []
        warnings: List[str] = []

        if not _SKILL_ID_RE.match(definition.skill_id):
            errors.append(
                f"Invalid skill_id '{definition.skill_id}'; must match ^[a-z][a-z0-9_.-]{{2,120}}$"
            )
        if not _SEMVER_RE.match(definition.version):
            errors.append(f"Invalid version '{definition.version}'; expected semantic version e.g. 1.0.0")

        if expected_integrity_hash is not None:
            actual_hash = compute_skill_integrity_hash(definition)
            if actual_hash != expected_integrity_hash:
                errors.append(
                    f"Integrity hash mismatch (expected {expected_integrity_hash[:12]}, got {actual_hash[:12]})"
                )

        if not definition.provenance.author.strip() or not definition.provenance.origin.strip():
            errors.append("Skill provenance must specify non-empty author and origin")

        # Validate permissions_requested cannot request policy/firewall overrides
        for perm in definition.permissions_requested:
            norm = perm.strip().lower().replace("-", "_").replace(" ", "_")
            if norm in _FORBIDDEN_PERMISSION_TOKENS or any(
                bad in norm for bad in ("bypass", "override", "disable_offline", "firewall", "root_shell")
            ):
                errors.append(f"Forbidden permission escalation request: '{perm}'")

        # Validate registered allowlisted tools only
        declared_tools = set(definition.required_tool_ids)
        for tid in definition.required_tool_ids:
            contract = self.tool_registry.get(tid)
            if contract is None:
                errors.append(f"Required tool '{tid}' is not registered in ToolRegistry")
            elif not contract.enabled:
                errors.append(f"Required tool '{tid}' is centrally disabled")

        if not definition.steps:
            errors.append("Skill must contain at least one declarative step")

        seen_step_ids = set()
        for step in definition.steps:
            if step.step_id in seen_step_ids:
                errors.append(f"Duplicate step_id '{step.step_id}'")
            seen_step_ids.add(step.step_id)

            if declared_tools and step.tool_id not in declared_tools:
                errors.append(
                    f"Step '{step.step_id}' uses tool '{step.tool_id}' which is not listed in required_tool_ids"
                )

            contract = self.tool_registry.get(step.tool_id)
            if contract is None:
                errors.append(f"Step '{step.step_id}' references unregistered tool '{step.tool_id}'")
            elif not contract.enabled:
                errors.append(f"Step '{step.step_id}' references disabled tool '{step.tool_id}'")

            if definition.source == SkillSource.THIRD_PARTY and step.tool_id in _HIGH_RISK_THIRD_PARTY_TOOLS:
                errors.append(
                    f"Third-party skill cannot invoke high-risk tool '{step.tool_id}'"
                )

        # Scan entire serialized definition for arbitrary code execution / firewall / policy escalation
        serialized = json.dumps(definition.model_dump(mode="json"), sort_keys=True)
        for label, pat in _FORBIDDEN_CODE_OR_ESCALATION_PATTERNS:
            if pat.search(serialized):
                errors.append(f"Malicious or forbidden escalation pattern detected: {label}")

        # Validate declarative test cases only reference declared/valid step expectations
        for tc in definition.tests:
            if tc.expected_step_count is not None and tc.expected_step_count != len(definition.steps):
                errors.append(
                    f"Skill test '{tc.name}' expects {tc.expected_step_count} steps, skill defines {len(definition.steps)}"
                )
            for exp_tool in tc.expected_tools:
                if self.tool_registry.get(exp_tool) is None:
                    errors.append(f"Skill test '{tc.name}' references unregistered tool '{exp_tool}'")

        if not definition.tests:
            warnings.append("Skill defines no declarative test cases")

        return SkillValidationResult(valid=len(errors) == 0, errors=errors, warnings=warnings)
