"""Lifecycle governance, declarative test runner, and broker-gated skill execution (Phase 9)."""

from __future__ import annotations

from datetime import datetime, timezone
import re
from typing import Any, Callable, Dict, List, Optional
import uuid

from sunday.cognition.schemas import ActionProposal
from sunday.core.events import EventType
from sunday.skills.models import (
    SkillDefinition,
    SkillExecutionResult,
    SkillLifecycleState,
    SkillRecord,
    SkillStepOutcome,
    SkillSummary,
    SkillTrustState,
    compute_skill_integrity_hash,
)
from sunday.skills.repository import SqlSkillRepository
from sunday.skills.validator import SkillValidationResult, SkillValidator


class SkillSecurityError(PermissionError):
    """Raised when a skill fails provenance, integrity, or permission boundary enforcement."""


_PLACEHOLDER_RE = re.compile(r"\{\{\s*input\.([a-zA-Z0-9_]+)\s*\}\}")
_EXACT_PLACEHOLDER_RE = re.compile(r"^\{\{\s*input\.([a-zA-Z0-9_]+)\s*\}\}$")


def render_skill_template(template: Any, inputs: Dict[str, Any]) -> Any:
    """Safely substitute {{input.<key>}} placeholders without eval or attribute traversal."""
    if isinstance(template, str):
        exact = _EXACT_PLACEHOLDER_RE.match(template.strip())
        if exact:
            key = exact.group(1)
            if key not in inputs:
                raise ValueError(f"Missing required skill input '{key}'")
            return inputs[key]

        def _replace(match: re.Match[str]) -> str:
            key = match.group(1)
            if key not in inputs:
                raise ValueError(f"Missing required skill input '{key}'")
            return str(inputs[key])

        return _PLACEHOLDER_RE.sub(_replace, template)
    if isinstance(template, dict):
        return {k: render_skill_template(v, inputs) for k, v in template.items()}
    if isinstance(template, list):
        return [render_skill_template(item, inputs) for item in template]
    return template


def run_declarative_skill_tests(
    definition: SkillDefinition,
    validator: SkillValidator,
) -> SkillValidationResult:
    """Validate declarative test cases and template input rendering for a skill."""
    base = validator.validate(definition)
    errors = list(base.errors)
    warnings = list(base.warnings)

    for tc in definition.tests:
        try:
            for step in definition.steps:
                render_skill_template(step.argument_template, tc.inputs)
        except ValueError as exc:
            errors.append(f"Skill test '{tc.name}' failed template substitution: {exc}")
        if tc.expected_tools:
            actual_tools = [s.tool_id for s in definition.steps]
            for req_tool in tc.expected_tools:
                if req_tool not in actual_tools:
                    errors.append(f"Skill test '{tc.name}' expected tool '{req_tool}' not used in steps")

    return SkillValidationResult(valid=len(errors) == 0, errors=errors, warnings=warnings)


class SkillService:
    """Authoritative Cloud Core service managing Phase 9 declarative skill lifecycle and execution."""

    def __init__(
        self,
        *,
        repository: SqlSkillRepository,
        tool_executor: Any,
        event_publisher: Optional[Any] = None,
        notification_emitter: Optional[Callable[[str, str, Optional[str], Dict[str, Any]], None]] = None,
    ) -> None:
        self.repo = repository
        self.tool_executor = tool_executor
        self.validator = SkillValidator(tool_executor.registry)
        self._publisher = event_publisher
        self._notify = notification_emitter

    def _emit(
        self,
        event_type: EventType,
        *,
        account_id: str,
        skill_id: str,
        task_id: Optional[uuid.UUID] = None,
        payload: Optional[Dict[str, Any]] = None,
    ) -> None:
        body = {"account_id": str(account_id), "skill_id": skill_id, **(payload or {})}
        if self._publisher is not None:
            try:
                self._publisher.emit(event_type, task_id=task_id, payload=body, source="sunday.skills")
            except Exception:
                pass
        if self._notify is not None:
            try:
                self._notify(str(account_id), event_type.value, str(task_id) if task_id else None, body)
            except Exception:
                pass

    async def register_skill(
        self,
        *,
        account_id: str,
        owner_id: str,
        definition: SkillDefinition,
    ) -> SkillRecord:
        integrity_hash = compute_skill_integrity_hash(definition)
        rec = await self.repo.create_skill(
            account_id=str(account_id),
            owner_id=str(owner_id),
            definition=definition,
            integrity_hash=integrity_hash,
            trust_state=SkillTrustState.UNTRUSTED,
            lifecycle_state=SkillLifecycleState.DISCOVERED,
            enabled=False,
        )
        self._emit(
            EventType.SKILL_REGISTERED,
            account_id=str(account_id),
            skill_id=rec.skill_id,
            payload={"version": rec.version, "source": rec.source.value},
        )
        return rec

    async def list_summaries(
        self,
        account_id: str,
        *,
        enabled_only: bool = False,
        lifecycle_state: Optional[str] = None,
    ) -> List[SkillSummary]:
        return await self.repo.list_summaries(
            str(account_id),
            enabled_only=enabled_only,
            lifecycle_state=lifecycle_state,
        )

    async def get_skill(
        self,
        account_id: str,
        skill_id: str,
        *,
        version: Optional[str] = None,
    ) -> Optional[SkillRecord]:
        return await self.repo.get_skill(str(account_id), skill_id, version=version)

    async def inspect_skill(self, account_id: str, skill_id: str, *, version: Optional[str] = None) -> Optional[SkillRecord]:
        rec = await self.repo.get_skill(str(account_id), skill_id, version=version)
        if rec is None:
            return None
        if rec.lifecycle_state == SkillLifecycleState.REVOKED:
            return rec
        return await self.repo.update_fields(
            str(account_id),
            skill_id,
            version=rec.version,
            fields={
                "lifecycle_state": SkillLifecycleState.INSPECTED.value
                if rec.lifecycle_state == SkillLifecycleState.DISCOVERED
                else rec.lifecycle_state.value,
                "trust_state": SkillTrustState.INSPECTED.value
                if rec.trust_state == SkillTrustState.UNTRUSTED
                else rec.trust_state.value,
            },
        )

    async def validate_skill(
        self,
        account_id: str,
        skill_id: str,
        *,
        version: Optional[str] = None,
    ) -> tuple[Optional[SkillRecord], SkillValidationResult]:
        rec = await self.repo.get_skill(str(account_id), skill_id, version=version)
        if rec is None:
            return None, SkillValidationResult(valid=False, errors=["Skill not found"])
        if rec.lifecycle_state == SkillLifecycleState.REVOKED:
            return rec, SkillValidationResult(valid=False, errors=["Skill has been revoked"])

        val = run_declarative_skill_tests(rec.definition, self.validator)
        hash_check = self.validator.validate(rec.definition, expected_integrity_hash=rec.integrity_hash)
        all_errors = list(dict.fromkeys(val.errors + hash_check.errors))
        if all_errors:
            updated = await self.repo.update_fields(
                str(account_id),
                skill_id,
                version=rec.version,
                fields={
                    "lifecycle_state": SkillLifecycleState.REJECTED.value,
                    "enabled": False,
                    "last_error": "; ".join(all_errors),
                },
            )
            return updated, SkillValidationResult(valid=False, errors=all_errors, warnings=val.warnings)

        updated = await self.repo.update_fields(
            str(account_id),
            skill_id,
            version=rec.version,
            fields={
                "lifecycle_state": SkillLifecycleState.VALIDATED.value,
                "trust_state": SkillTrustState.VERIFIED.value
                if rec.trust_state != SkillTrustState.APPROVED
                else SkillTrustState.APPROVED.value,
                "last_error": None,
            },
        )
        return updated, SkillValidationResult(valid=True, errors=[], warnings=val.warnings)

    async def approve_skill(
        self,
        account_id: str,
        skill_id: str,
        *,
        version: Optional[str] = None,
    ) -> Optional[SkillRecord]:
        rec, val = await self.validate_skill(account_id, skill_id, version=version)
        if rec is None:
            return None
        if not val.valid:
            raise SkillSecurityError("; ".join(val.errors))
        updated = await self.repo.update_fields(
            str(account_id),
            skill_id,
            version=rec.version,
            fields={
                "lifecycle_state": SkillLifecycleState.APPROVED.value,
                "trust_state": SkillTrustState.APPROVED.value,
            },
        )
        if updated:
            self._emit(
                EventType.SKILL_APPROVED,
                account_id=str(account_id),
                skill_id=updated.skill_id,
                payload={"version": updated.version},
            )
        return updated

    async def enable_skill(
        self,
        account_id: str,
        skill_id: str,
        *,
        version: Optional[str] = None,
    ) -> Optional[SkillRecord]:
        rec = await self.repo.get_skill(str(account_id), skill_id, version=version)
        if rec is None:
            return None
        if rec.trust_state != SkillTrustState.APPROVED or rec.lifecycle_state == SkillLifecycleState.REVOKED:
            raise SkillSecurityError("Skill must be validated and approved before enabling")
        val = run_declarative_skill_tests(rec.definition, self.validator)
        hash_check = self.validator.validate(rec.definition, expected_integrity_hash=rec.integrity_hash)
        if not val.valid or not hash_check.valid:
            errs = "; ".join(dict.fromkeys(val.errors + hash_check.errors))
            await self.repo.update_fields(
                str(account_id),
                skill_id,
                version=rec.version,
                fields={
                    "enabled": False,
                    "lifecycle_state": SkillLifecycleState.DISABLED.value,
                    "last_error": errs,
                },
            )
            raise SkillSecurityError(errs)

        updated = await self.repo.update_fields(
            str(account_id),
            skill_id,
            version=rec.version,
            fields={
                "enabled": True,
                "lifecycle_state": SkillLifecycleState.ENABLED.value,
                "last_error": None,
            },
        )
        if updated:
            self._emit(
                EventType.SKILL_ENABLED,
                account_id=str(account_id),
                skill_id=updated.skill_id,
                payload={"version": updated.version},
            )
        return updated

    async def disable_skill(
        self,
        account_id: str,
        skill_id: str,
        *,
        version: Optional[str] = None,
        reason: Optional[str] = None,
    ) -> Optional[SkillRecord]:
        rec = await self.repo.update_fields(
            str(account_id),
            skill_id,
            version=version,
            fields={
                "enabled": False,
                "lifecycle_state": SkillLifecycleState.DISABLED.value,
                "last_error": reason,
            },
        )
        if rec:
            self._emit(
                EventType.SKILL_DISABLED,
                account_id=str(account_id),
                skill_id=rec.skill_id,
                payload={"version": rec.version, "reason": reason},
            )
        return rec

    async def revoke_skill(
        self,
        account_id: str,
        skill_id: str,
        *,
        version: Optional[str] = None,
        reason: str = "Revoked by owner",
    ) -> Optional[SkillRecord]:
        rec = await self.repo.update_fields(
            str(account_id),
            skill_id,
            version=version,
            fields={
                "enabled": False,
                "trust_state": SkillTrustState.REVOKED.value,
                "lifecycle_state": SkillLifecycleState.REVOKED.value,
                "last_error": reason,
            },
        )
        if rec:
            self._emit(
                EventType.SKILL_REVOKED,
                account_id=str(account_id),
                skill_id=rec.skill_id,
                payload={"version": rec.version, "reason": reason},
            )
        return rec

    async def review_skill(
        self,
        account_id: str,
        skill_id: str,
        *,
        version: Optional[str] = None,
    ) -> Optional[SkillRecord]:
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        return await self.repo.update_fields(
            str(account_id),
            skill_id,
            version=version,
            fields={
                "lifecycle_state": SkillLifecycleState.REVIEWED.value,
                "last_reviewed_at": now,
            },
        )

    async def remove_skill(
        self,
        account_id: str,
        skill_id: str,
        *,
        version: Optional[str] = None,
    ) -> bool:
        return await self.repo.delete_skill(str(account_id), skill_id, version=version)

    async def execute_skill(
        self,
        *,
        account_id: str,
        owner_id: str,
        skill_id: str,
        inputs: Optional[Dict[str, Any]] = None,
        version: Optional[str] = None,
        task_id: Optional[uuid.UUID] = None,
        operating_mode: str = "local",
        offline_lock: str = "unlocked",
        autonomy_mode: str = "restricted",
        device_id: Optional[uuid.UUID] = None,
        approved_roots: Optional[List[str]] = None,
        approval_id: Optional[uuid.UUID] = None,
        approval_receipt: Optional[str] = None,
    ) -> SkillExecutionResult:
        rec = await self.repo.get_skill(str(account_id), skill_id, version=version)
        if rec is None:
            raise KeyError(f"Skill '{skill_id}' not found")
        if rec.trust_state == SkillTrustState.REVOKED or rec.lifecycle_state == SkillLifecycleState.REVOKED:
            raise SkillSecurityError(f"Skill '{skill_id}' is revoked")
        if not rec.enabled or rec.trust_state != SkillTrustState.APPROVED:
            raise SkillSecurityError(f"Skill '{skill_id}' must be approved and enabled before execution")

        # Immediate disablement if provenance, integrity, or validation fails
        val = self.validator.validate(rec.definition, expected_integrity_hash=rec.integrity_hash)
        if not val.valid:
            reason = "Integrity or validation failure: " + "; ".join(val.errors)
            await self.disable_skill(str(account_id), skill_id, version=rec.version, reason=reason)
            raise SkillSecurityError(reason)

        norm_mode = (operating_mode or "local").lower()
        if rec.definition.supported_modes and norm_mode not in [m.lower() for m in rec.definition.supported_modes]:
            raise SkillSecurityError(
                f"Skill '{skill_id}' does not support operating mode '{norm_mode}'"
            )

        resolved_task_id = task_id or uuid.uuid4()
        step_outcomes: List[SkillStepOutcome] = []
        provided_inputs = dict(inputs or {})

        for step in rec.definition.steps:
            rendered_args = render_skill_template(step.argument_template, provided_inputs)
            proposal = ActionProposal(
                tool_id=step.tool_id,
                arguments=rendered_args,
                rationale=f"Skill {rec.skill_id} v{rec.version}: {step.description}",
            )
            extra_ctx: Dict[str, Any] = {
                "autonomy_mode": "full_autonomy" if str(autonomy_mode).lower() == "full_autonomy" else "restricted",
                "skill_id": rec.skill_id,
                "skill_version": rec.version,
            }
            if approved_roots:
                extra_ctx["approved_roots"] = list(approved_roots)

            step_idem_key = uuid.uuid5(resolved_task_id, f"{rec.skill_id}:{rec.version}:{step.step_id}")
            res = await self.tool_executor.execute(
                proposal,
                task_id=resolved_task_id,
                step_id=step.step_id,
                account_id=str(account_id),
                owner_id=str(owner_id),
                device_id=device_id,
                operating_mode=norm_mode,
                offline_lock=offline_lock,
                idempotency_key=step_idem_key,
                approval_id=approval_id,
                approval_receipt=approval_receipt,
                extra_context=extra_ctx,
            )
            step_outcomes.append(
                SkillStepOutcome(
                    step_id=step.step_id,
                    tool_id=step.tool_id,
                    success=bool(res.success),
                    summary=res.summary,
                    output=dict(res.output or {}),
                    error_code=res.error.code if res.error else None,
                    error_message=res.error.message if res.error else None,
                )
            )
            if not res.success:
                err_msg = (res.error.message if res.error else res.summary) or f"Step '{step.step_id}' failed"
                await self.repo.update_fields(
                    str(account_id),
                    rec.skill_id,
                    version=rec.version,
                    fields={"last_error": err_msg},
                )
                return SkillExecutionResult(
                    skill_id=rec.skill_id,
                    version=rec.version,
                    task_id=str(resolved_task_id),
                    success=False,
                    lifecycle_state=rec.lifecycle_state,
                    step_outcomes=step_outcomes,
                    error=err_msg,
                )

        now = datetime.now(timezone.utc).replace(tzinfo=None)
        await self.repo.update_fields(
            str(account_id),
            rec.skill_id,
            version=rec.version,
            fields={
                "lifecycle_state": SkillLifecycleState.EXECUTED.value,
                "execution_count": rec.execution_count + 1,
                "last_executed_at": now,
                "last_error": None,
            },
        )
        self._emit(
            EventType.SKILL_EXECUTED,
            account_id=str(account_id),
            skill_id=rec.skill_id,
            task_id=resolved_task_id,
            payload={"version": rec.version, "steps": len(step_outcomes)},
        )
        return SkillExecutionResult(
            skill_id=rec.skill_id,
            version=rec.version,
            task_id=str(resolved_task_id),
            success=True,
            lifecycle_state=SkillLifecycleState.EXECUTED,
            step_outcomes=step_outcomes,
        )
