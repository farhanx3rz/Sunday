"""Hybrid escalation trigger evaluation and target selection mixin."""

import json
import re
from typing import Any, Dict, List, Optional

from .model_catalog import ModelCapability, ModelEntry
from .modes import OfflineLock, OperatingMode, is_local_provider
from .providers.base import ProviderAdapter, ProviderUnavailableError
from .router import EscalationStateEnvelope, OfflineLockBlockedError, PrivacyPolicyViolationError
from .task_classifier import PrivacyLevel, TaskClassifier, TaskRequirement
from .types import GenerationResult


class ModelGatewayEscalationMixin:
    """Local-to-frontier escalation helpers for ModelGateway."""

    def _evaluate_escalation_triggers(
        self,
        result: GenerationResult,
        hints: Optional[Dict[str, Any]] = None,
        require_json: bool = False,
    ) -> Optional[tuple[str, str]]:
        """Evaluate objective escalation triggers (never empty chain-of-thought tags)."""
        hints = hints or {}
        text = result.text or ""
        stripped = text.strip()

        if not stripped:
            return ("empty_response", "Model returned empty output")

        if "[ESCALATE_SPECIALIST]" in text or "@sensenova_escalate" in text.lower():
            return ("specialist_requested", "Model explicitly requested specialist assistance")

        if require_json or hints.get("require_json"):
            candidate = stripped
            if candidate.startswith("```"):
                lines = candidate.splitlines()
                if lines and lines[0].startswith("```"):
                    lines = lines[1:]
                if lines and lines[-1].strip() == "```":
                    lines = lines[:-1]
                candidate = "\n".join(lines).strip()
            try:
                json.loads(candidate)
            except Exception as exc:
                return ("invalid_structured_response", f"Structured JSON validation failed: {exc}")

        required_constraints = hints.get("required_constraints")
        if required_constraints:
            if isinstance(required_constraints, str):
                required_constraints = [required_constraints]
            lower_text = text.lower()
            for constraint in required_constraints:
                c_str = str(constraint)
                matched = False
                if c_str.startswith("regex:"):
                    try:
                        matched = bool(re.search(c_str[6:], text, re.IGNORECASE))
                    except re.error:
                        matched = False
                else:
                    matched = c_str.lower() in lower_text
                    if not matched and any(ch in c_str for ch in r"\^$*+?[]{}|()"):
                        try:
                            matched = bool(re.search(c_str, text, re.IGNORECASE))
                        except re.error:
                            matched = False
                if not matched:
                    return ("unsatisfied_constraint", f"Required constraint unsatisfied: {c_str}")

        validator = hints.get("validator")
        if callable(validator):
            try:
                verdict = validator(text)
            except Exception as exc:
                return ("validation_error", f"Independent validation raised error: {exc}")
            if isinstance(verdict, tuple):
                ok = bool(verdict[0])
                reason = str(verdict[1]) if len(verdict) > 1 and verdict[1] else "Independent validation failed"
                if not ok:
                    return ("validation_error", reason)
            elif not bool(verdict):
                return ("validation_error", "Independent validation failed")

        return None

    def _build_escalation_prompt(
        self,
        prompt: str,
        trigger: str,
        failure_reason: str,
        hints: Optional[Dict[str, Any]] = None,
        failed_output: Optional[str] = None,
    ) -> str:
        """Build a state-preserving prompt when escalating between models."""
        hints = hints or {}
        raw_state = hints.get("escalation_state")
        if isinstance(raw_state, EscalationStateEnvelope):
            env = EscalationStateEnvelope(
                task_id=raw_state.task_id,
                original_prompt=raw_state.original_prompt or prompt,
                constraints=list(raw_state.constraints),
                completed_steps=list(raw_state.completed_steps),
                failed_step=dict(raw_state.failed_step) if raw_state.failed_step else None,
                remaining_steps=list(raw_state.remaining_steps),
                failure_reason=raw_state.failure_reason or failure_reason,
                escalation_trigger=raw_state.escalation_trigger or trigger,
            )
            if failed_output:
                if env.failed_step is None:
                    env.failed_step = {"attempted_output": failed_output[:1500], "failure_reason": failure_reason}
                elif "attempted_output" not in env.failed_step:
                    env.failed_step["attempted_output"] = failed_output[:1500]
            return env.build_recovery_prompt()

        if isinstance(raw_state, dict):
            valid_fields = {
                "task_id",
                "original_prompt",
                "constraints",
                "completed_steps",
                "failed_step",
                "remaining_steps",
                "failure_reason",
                "escalation_trigger",
            }
            filtered = {k: v for k, v in raw_state.items() if k in valid_fields}
            filtered.setdefault("original_prompt", prompt)
            filtered.setdefault("failure_reason", failure_reason)
            filtered.setdefault("escalation_trigger", trigger)
            env = EscalationStateEnvelope(**filtered)
            if failed_output and env.failed_step is None:
                env.failed_step = {"attempted_output": failed_output[:1500], "failure_reason": failure_reason}
            return env.build_recovery_prompt()

        if (
            trigger in {"invalid_structured_response", "unsatisfied_constraint", "validation_error", "specialist_requested"}
            and failed_output
        ):
            env = EscalationStateEnvelope(
                original_prompt=prompt,
                constraints=[str(c) for c in (hints.get("required_constraints") or [])],
                failed_step={"attempted_output": failed_output[:1500], "failure_reason": failure_reason},
                failure_reason=failure_reason,
                escalation_trigger=trigger,
            )
            return env.build_recovery_prompt()

        return prompt

    def _select_escalation_target(
        self,
        failed_provider: str,
        failed_model: str,
        prompt: str,
        hints: Optional[Dict[str, Any]],
        mode: OperatingMode,
        lock: OfflineLock,
        fallback_providers: Optional[List[str]] = None,
    ) -> Optional[tuple[str, str, ProviderAdapter]]:
        """Select a policy-compliant specialist or recovery target for objective escalation."""
        req = TaskClassifier.classify(prompt, hints)
        privacy_pinned = (
            req.privacy_level in {PrivacyLevel.PRIVATE, PrivacyLevel.SENSITIVE}
            and not self.router.preferences.allow_cloud_for_sensitive
        )
        failed_prov_lower = failed_provider.lower()
        failed_prov_inst = self.registry.get(failed_provider)
        failed_is_local = bool(failed_prov_inst and failed_prov_inst.is_local)

        def _allowed(cand_prov: str, cand_model: str, cand_inst: ProviderAdapter) -> bool:
            if privacy_pinned and not (cand_inst.is_local or is_local_provider(cand_prov)):
                return False
            try:
                self._validate_provider_access(
                    cand_prov,
                    cand_inst,
                    mode,
                    lock,
                    model_name=cand_model,
                    prompt=prompt,
                    hints=hints,
                )
                return True
            except (OfflineLockBlockedError, PrivacyPolicyViolationError):
                return False

        if self.catalog.list():
            filtered, _ = self.router.filter_candidates(
                req=req,
                operating_mode=mode,
                offline_lock=lock,
            )
            alternatives = [m for m in filtered if m.provider.lower() != failed_prov_lower]

            if privacy_pinned or (
                failed_is_local and mode != OperatingMode.ONLINE and not self.router.preferences.allow_cloud_fallback
            ):
                alternatives = [m for m in alternatives if m.is_local]

            if failed_prov_lower == "ollama":
                sn_candidates = [m for m in alternatives if m.provider.lower() == "sensenova"]
                if sn_candidates:
                    sn_inst = self.registry.get("sensenova")
                    if sn_inst is not None and _allowed(sn_candidates[0].provider, sn_candidates[0].name, sn_inst):
                        return (sn_candidates[0].provider, sn_candidates[0].name, sn_inst)

            if failed_prov_lower == "sensenova":
                ol_candidates = [m for m in alternatives if m.provider.lower() == "ollama"]
                if ol_candidates:
                    preferred_ol = next(
                        (m for m in ol_candidates if "qwen" in m.name.lower()),
                        next((m for m in ol_candidates if m.name != "default"), ol_candidates[0]),
                    )
                    ol_inst = self.registry.get("ollama")
                    if ol_inst is not None and _allowed(preferred_ol.provider, preferred_ol.name, ol_inst):
                        return (preferred_ol.provider, preferred_ol.name, ol_inst)

            if alternatives:
                ranked = self.router.rank_candidates(alternatives, req, mode)
                for best, _, _ in ranked:
                    inst = self.registry.get(best.provider)
                    if inst is not None and _allowed(best.provider, best.name, inst):
                        return (best.provider, best.name, inst)

        if fallback_providers:
            for fb_provider in fallback_providers:
                if fb_provider.lower() == failed_prov_lower:
                    continue
                fb_inst = self.registry.get(fb_provider)
                if not fb_inst:
                    continue
                if _allowed(fb_provider, failed_model, fb_inst):
                    return (fb_provider, failed_model, fb_inst)

        return None
