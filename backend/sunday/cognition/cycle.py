"""Adaptive 9-stage cognitive reasoning cycle controller.

Implements the adaptive pipeline:
UNDERSTAND -> RECALL -> REASON -> PLAN -> CHECK POLICY -> ACT -> OBSERVE -> EVALUATE -> REPLAN.

Performance invariants:
1. Stage fusion: Fuses UNDERSTAND + REASON + PLAN into 1 structured model call.
2. Fast Path: Direct Q&A and simple queries complete in exactly 1 model call.
3. Deterministic stages: CHECK POLICY, ACT, OBSERVE, and EVALUATE consume 0 model calls.
4. Conditional replanning: REPLAN is only invoked on step failure or policy veto.
5. Budget & safety guards: Enforces max 5 replan attempts, token/time budgets, and loop breakers.
6. Zero private CoT leakage in emitted progress events.
"""

from __future__ import annotations

import ast
import asyncio
from contextvars import ContextVar
import json
import logging
import os
from pathlib import Path
import re
import time
from typing import Any, AsyncIterator, Callable, Dict, List, Optional, Sequence, Union
from uuid import UUID, uuid4, uuid5

_ACTIVE_TASK_CONTEXT: ContextVar[Optional[Dict[str, Any]]] = ContextVar("_active_task_context", default=None)
_ACTIVE_ROUTING_CONTEXT: ContextVar[Optional[Dict[str, Any]]] = ContextVar("_active_routing_context", default=None)

from pydantic import BaseModel, ConfigDict, Field

from sunday.cognition.budgets import ExecutionBudget, ExecutionBudgetGuard
from sunday.core.audit import redact_secrets, sanitize_sensitive_payload
from sunday.cognition.context import (
    ContextWindowManager,
    RecalledContextBlock,
    SystemPolicyBlock,
    TaskWorkingMemoryBlock,
    sanitize_observation_payload,
)
from sunday.cognition.errors import (
    ActionLoopDetectedError,
    BudgetExceededError,
    ErrorSignatureLoopDetectedError,
    ModelCallBudgetExceededError,
    PolicyVetoError,
    ReplanLimitExceededError,
    TimeBudgetExceededError,
    TokenBudgetExceededError,
)
from sunday.cognition.evaluation import MetacognitiveEvaluator
from sunday.cognition.outcome_verifier import OutcomeVerifier
from sunday.cognition.planning import PlanGraph
from sunday.cognition.replanning import BoundedReplanningEngine
from sunday.cognition.schemas import (
    ActionProposal,
    CognitiveResult,
    CognitiveThoughtChunk,
    Intent,
    PlanStep,
    StepObservation,
    StepStatus,
    compute_canonical_proposal_hash,
)
from sunday.core.policies import ApprovalDecision, ExecutionPolicy, PolicyDecision
from sunday.intelligence.model_gateway import ModelGateway
from sunday.intelligence.providers.base import TimeoutError as ProviderTimeoutError
from sunday.intelligence.router import EscalationStateEnvelope

logger = logging.getLogger("sunday.cognition.cycle")


from .cycle_helpers import (
    FusedPlanningOutput,
    FusedStep,
    _ARG_KEY_ALIASES,
    _COT_MARKER_RE,
    _GENERIC_WORKSPACE_PATHS,
    _LIVE_TOOL_ALIASES,
    _STEP_TEMPLATE_RE,
    _UIA_CONTROL_TYPES,
    _coerce_control_selector,
    _describe_tool_target,
    _join_device_path,
    _lookup_step_field,
    _looks_like_raw_plan_json,
    _resolve_drive_or_explicit_path,
    _resolve_natural_path_alias,
    _resolve_step_payload,
    _resolve_step_templates,
    _sanitize_json_text,
    _sanitize_progress_text,
    _strip_markdown_code_fence,
    _strip_rel_prefix,
    _try_parse_json_lenient,
    datetime_now_utc,
)
from .cycle_planning import CyclePlanningMixin
from .cycle_replanning import CycleReplanningMixin
from .cycle_synthesis import CycleSynthesisMixin

def _observation_is_untrusted(tool_id: str, observation: StepObservation) -> bool:
    """Return True when a successful observation ingested external or file-derived untrusted data."""
    if not observation.success:
        return False
    if tool_id.startswith(("browser.", "research.", "web.", "channels.")):
        return True
    if tool_id in {
        "files.read_text",
        "files.read_file",
        "files.parse_document",
        "files.grep",
        "files.search",
        "vision.ocr_screenshot",
        "desktop.read_screen",
    }:
        return True
    if isinstance(observation.output, dict) and (
        observation.output.get("tainted")
        or observation.output.get("is_authority") is False
        or bool(observation.output.get("advisory_warnings"))
    ):
        return True
    return False


class AdaptiveCycleController(
    CyclePlanningMixin,
    CycleReplanningMixin,
    CycleSynthesisMixin,
):
    """Adaptive 9-stage cognitive execution engine with stage fusion and deterministic guards."""

    @classmethod
    def validate_stage_transition(cls, current_stage: str, next_stage: str) -> bool:
        """Validate whether transition from current_stage to next_stage conforms to 9-stage cycle pipeline."""
        valid_transitions = {
            "UNDERSTAND": {"RECALL", "REASON", "PLAN"},
            "RECALL": {"REASON", "PLAN"},
            "REASON": {"PLAN"},
            "PLAN": {"CHECK_POLICY", "EVALUATE"},
            "CHECK_POLICY": {"ACT", "REPLAN", "EVALUATE"},
            "ACT": {"OBSERVE"},
            "OBSERVE": {"EVALUATE"},
            "EVALUATE": {"REPLAN", "COMPLETE", "FAILED"},
            "REPLAN": {"PLAN", "FAILED"},
        }
        allowed = valid_transitions.get(current_stage.upper(), set())
        if next_stage.upper() not in allowed:
            raise ValueError(f"Stage order violation: cannot transition {current_stage} -> {next_stage}")
        return True

    def __init__(
        self,
        model_gateway: Optional[ModelGateway] = None,
        execution_policy: Optional[ExecutionPolicy] = None,
        memory_service: Optional[Any] = None,
        tool_dispatcher: Optional[Callable[[ActionProposal], Any]] = None,
        budget: Optional[ExecutionBudget] = None,
        tool_executor: Optional[Any] = None,
    ) -> None:
        self.model_gateway = model_gateway
        self.execution_policy = execution_policy
        self.memory_service = memory_service
        self.tool_dispatcher = tool_dispatcher
        self.budget_config = budget or ExecutionBudget()
        self.tool_executor = tool_executor
        self._last_escalation_envelope: Optional[EscalationStateEnvelope] = None

    async def execute_cycle(
        self,
        task_id: UUID,
        user_request: str,
        context: Optional[Dict[str, Any]] = None,
        timeout_seconds: Optional[float] = None,
        cancellation_event: Optional[asyncio.Event] = None,
        chunk_callback: Optional[Callable[[CognitiveThoughtChunk], Any]] = None,
    ) -> CognitiveResult:
        """Execute the full adaptive reasoning cycle."""
        start_time = time.time()
        context = context or {}
        routing_ctx = {
            k: context[k]
            for k in ("provider", "model", "operating_mode", "offline_lock")
            if context.get(k) is not None
        }
        task_ctx_token = _ACTIVE_TASK_CONTEXT.set(context)
        routing_ctx_token = _ACTIVE_ROUTING_CONTEXT.set(routing_ctx)
        is_project_build = self._is_complex_project_build_request(user_request)
        is_live_non_test = (
            self._has_live_tool_executor()
            and not os.environ.get("PYTEST_CURRENT_TEST")
        )
        ctx_timeout = context.get("timeout_seconds")
        if timeout_seconds is not None:
            time_budget = timeout_seconds
        elif isinstance(ctx_timeout, (int, float)) and float(ctx_timeout) > 0:
            time_budget = float(ctx_timeout)
        elif is_project_build:
            time_budget = max(self.budget_config.time_budget_seconds, 300.0)
        elif is_live_non_test and self.budget_config.time_budget_seconds == 60.0:
            time_budget = 180.0
        else:
            time_budget = self.budget_config.time_budget_seconds

        if is_project_build:
            max_tokens = max(self.budget_config.max_tokens, 120_000)
            max_model_calls = max(self.budget_config.max_model_calls, 40)
            max_replans = max(self.budget_config.max_replans, 7)
        elif is_live_non_test:
            max_tokens = 100_000 if self.budget_config.max_tokens == 10000 else self.budget_config.max_tokens
            max_model_calls = 30 if self.budget_config.max_model_calls == 20 else self.budget_config.max_model_calls
            max_replans = 6 if self.budget_config.max_replans == 5 else self.budget_config.max_replans
        else:
            max_tokens = self.budget_config.max_tokens
            max_model_calls = self.budget_config.max_model_calls
            max_replans = self.budget_config.max_replans

        guard = ExecutionBudgetGuard(
            budget=self.budget_config,
            max_tokens=max_tokens,
            max_model_calls=max_model_calls,
            max_replans=max_replans,
            time_budget_seconds=time_budget,
            cancellation_event=cancellation_event,
        )
        context_mgr = ContextWindowManager(max_tokens=min(max_tokens, 32_000) if is_live_non_test else max_tokens)
        replanning_engine: Optional[BoundedReplanningEngine] = None

        steps_executed: List[PlanStep] = []
        unresolved_uncertainties: List[str] = []
        verification_evidence: Dict[str, Any] = {}
        observations: List[StepObservation] = []
        completed_results: Dict[str, Any] = {}
        recall_ms = 0.0
        planning_ms = 0.0
        tool_execution_ms = 0.0
        synthesis_ms = 0.0
        replan_ms = 0.0
        fused_output: Optional[FusedPlanningOutput] = None
        plan_graph: Optional[PlanGraph] = None
        pre_synthesized_answer: Optional[str] = None
        saved_summary_paths: List[str] = []
        terminal_failure_summary: Optional[str] = None
        privacy_pinned_local: bool = False

        def _record_latency_breakdown() -> Dict[str, float]:
            breakdown = {
                "recall_ms": round(recall_ms, 2),
                "planning_ms": round(planning_ms, 2),
                "tool_execution_ms": round(tool_execution_ms, 2),
                "synthesis_ms": round(synthesis_ms, 2),
                "replan_ms": round(replan_ms, 2),
            }
            verification_evidence["latency_breakdown_ms"] = breakdown
            return breakdown

        async def emit(chunk: CognitiveThoughtChunk) -> None:
            if chunk_callback is not None:
                res = chunk_callback(chunk)
                if asyncio.iscoroutine(res):
                    await res

        try:
            # Check initial cancellation
            guard.check_cancellation()
            replanning_engine = BoundedReplanningEngine(max_replans=max_replans)

            from sunday.intelligence.task_classifier import PrivacyLevel, TaskClassifier

            privacy_hints = (
                {"privacy_level": context["privacy_level"]}
                if context.get("privacy_level") is not None
                else None
            )
            req_class = TaskClassifier.classify(user_request, hints=privacy_hints)
            allow_cloud_sens = bool(
                getattr(getattr(self.model_gateway, "preferences", None), "allow_cloud_for_sensitive", False)
            )
            privacy_pinned_local = (
                req_class.privacy_level in {PrivacyLevel.PRIVATE, PrivacyLevel.SENSITIVE}
                and not allow_cloud_sens
            )
            if privacy_pinned_local:
                routing_ctx["operating_mode"] = "local"
                verification_evidence["privacy_gate"] = {
                    "privacy_level": req_class.privacy_level.value,
                    "cloud_escalation_blocked": True,
                    "routed_local_only": True,
                }

            prior_evidence = context.get("verification_evidence") or {}
            checkpoint = prior_evidence.get("plan_checkpoint") if isinstance(prior_evidence, dict) else None
            resumed_from_checkpoint = (
                isinstance(checkpoint, dict)
                and isinstance(checkpoint.get("steps"), list)
                and len(checkpoint["steps"]) > 0
            )

            if resumed_from_checkpoint:
                fused_output, plan_graph, restored_executed, restored_obs, restored_results = (
                    self._restore_from_checkpoint(checkpoint, user_request)
                )
                steps_executed.extend(restored_executed)
                observations.extend(restored_obs)
                completed_results.update(restored_results)
                if isinstance(prior_evidence, dict):
                    for ek, ev in prior_evidence.items():
                        if ek not in {"plan_checkpoint", "pending_approval"}:
                            verification_evidence[ek] = ev
                await emit(CognitiveThoughtChunk(
                    stage="PLAN",
                    action_summary="Resuming verified plan checkpoint after approval without re-executing completed steps",
                ))
            else:
                # Deterministic fast-path guard for dangerously ambiguous destructive commands BEFORE RECALL or LLM scouting
                req_l = user_request.lower()
                ambiguous_destructive = (
                    "delete all",
                    "wipe everything",
                    "purge everything",
                    "erase everything",
                    "format disk",
                    "clean up everything",
                )
                informational_prefixes = ("how does ", "how do ", "what does ", "what is ", "explain ", "why does ")
                is_informational_question = req_l.lstrip().startswith(informational_prefixes) or (
                    req_l.rstrip().endswith("?") and "work" in req_l
                )
                has_concrete_target = (
                    "/" in user_request
                    or "\\" in user_request
                    or '"' in user_request
                    or "'" in user_request
                    or any(
                        ext in req_l
                        for ext in (".txt", ".log", ".csv", ".json", ".py", ".md", ".xlsx", ".pdf", ".docx")
                    )
                )
                if any(tok in req_l for tok in ambiguous_destructive) and not has_concrete_target and not is_informational_question:
                    reason = "Destructive request is ambiguous — please specify the exact target directory, files, or scope before proceeding."
                    await emit(CognitiveThoughtChunk(
                        stage="PLAN",
                        action_summary=f"Plan halted: {reason}",
                        waiting_for_approval=True,
                        pause_or_stop_reason=reason,
                    ))
                    _record_latency_breakdown()
                    return CognitiveResult(
                        task_id=task_id,
                        final_status_recommendation="waiting_approval",
                        summary=reason,
                        steps_executed=steps_executed,
                        unresolved_uncertainties=[reason],
                    )

                # -----------------------------------------------------------------------
                # STAGE 1: UNDERSTAND & STAGE 2: RECALL
                # -----------------------------------------------------------------------
                await emit(CognitiveThoughtChunk(
                    stage="UNDERSTAND",
                    action_summary=f"Understanding user request: {user_request[:80]}",
                ))

                account_id = context.get("account_id")
                owner_id = context.get("owner_id")
                is_online_model = (
                    str(context.get("operating_mode", "local")).lower() != "local"
                    and str(context.get("offline_lock", "unlocked")).lower() != "locked"
                )
                if self.memory_service is not None and account_id and owner_id:
                    t_recall_0 = time.perf_counter()
                    try:
                        await emit(CognitiveThoughtChunk(
                            stage="RECALL",
                            action_summary="Retrieving scoped episodic, semantic, and personal context",
                        ))
                        if hasattr(self.memory_service, "prepare_conversation_context"):
                            prep = await self.memory_service.prepare_conversation_context(
                                account_id=account_id,
                                owner_id=owner_id,
                                message=user_request,
                                is_online_model=is_online_model,
                            )
                            if prep.get("recalled_memories"):
                                context_mgr.update_recalled_context(prep["recalled_memories"])
                            pref_parts = [p for p in (prep.get("profile_summary"), prep.get("core_blocks_text")) if p]
                            if pref_parts:
                                context_mgr.update_user_preferences("\n\n".join(pref_parts))
                            if prep.get("emotional_guidance"):
                                context_mgr.update_emotional_guidance(prep["emotional_guidance"])
                        elif hasattr(self.memory_service, "retrieve"):
                            retrieved = await self.memory_service.retrieve(
                                account_id=account_id,
                                owner_id=owner_id,
                                query=user_request,
                                is_online_model=is_online_model,
                            )
                            if retrieved:
                                context_mgr.update_recalled_context(retrieved)
                    except Exception as mem_err:
                        logger.warning(f"Memory retrieval bypassed due to error: {mem_err}")
                    finally:
                        recall_ms += (time.perf_counter() - t_recall_0) * 1000.0

                # Metacognitive pre-flight self-awareness check (bounded relevant capabilities)
                try:
                    from sunday.cognition.capability_registry import get_capability_registry
                    from sunday.cognition.self_model import SelfModelGenerator
                    from sunday.core.health_monitor import get_system_health_monitor

                    cap_reg = get_capability_registry()
                    if not cap_reg.list_all():
                        cap_reg.discover_builtin_capabilities(
                            tool_registry=getattr(self.tool_executor, "registry", None)
                        )
                    dev_envs: Optional[Dict[str, Any]] = None
                    try:
                        from sunday.api import runtime as api_runtime

                        raw_envs = getattr(api_runtime, "_device_environments", None)
                        if isinstance(raw_envs, dict) and raw_envs:
                            dev_envs = {str(k): v for k, v in raw_envs.items()}
                    except (ImportError, AttributeError) as exc:
                        logger.debug("Device environments unavailable in cycle: %s", exc)
                        dev_envs = None

                    if cap_reg.list_all():
                        acct_id = str(context.get("account_id") or "default")
                        sm = SelfModelGenerator(cap_reg, get_system_health_monitor()).generate(
                            model_gateway=self.model_gateway,
                            operating_mode=str(context.get("operating_mode", "local")),
                            offline_lock=str(context.get("offline_lock", "unlocked")),
                            autonomy_mode=str(context.get("autonomy_mode", "restricted")),
                            device_environments=dev_envs,
                            account_id=acct_id,
                            include_diagnostics=False,
                        )
                        sa_text = sm.relevant_context_for(user_request)
                        try:
                            from sunday.cognition.experience_learner import get_experience_learning_store
                            from sunday.cognition.task_confidence import TaskConfidenceAssessor

                            exp_store = get_experience_learning_store()
                            assessment = TaskConfidenceAssessor.assess(
                                user_request,
                                self_model=sm,
                                account_id=acct_id,
                                experience_store=exp_store,
                            )
                            verification_evidence["confidence_assessment"] = assessment.model_dump(mode="json")
                            sa_text = f"{sa_text}\n\n{assessment.compact_prompt_block()}"
                            await emit(CognitiveThoughtChunk(
                                stage="UNDERSTAND",
                                action_summary=(
                                    f"Self-assessment: {assessment.confidence_band} confidence "
                                    f"({round(assessment.confidence_score * 100)}%, {assessment.epistemic_status})"
                                ),
                            ))
                        except Exception as conf_err:
                            logger.debug(f"Pre-flight confidence assessment skipped: {conf_err}")
                        context_mgr.update_self_awareness(sa_text)
                except Exception as sa_err:
                    logger.debug(f"Self-awareness context skipped: {sa_err}")

                # Auto-select read_only guard & Agent Zero specialist profile for this request
                req_low_ro = user_request.lower()
                if not context.get("read_only"):
                    explicit_ro = any(
                        tok in req_low_ro
                        for tok in (
                            "read-only",
                            "read only",
                            "audit only",
                            "without modifying anything",
                            "do not modify any files",
                        )
                    )
                    scoped_no_modify = any(
                        tok in req_low_ro for tok in ("without modifying", "do not modify")
                    ) and not re.search(
                        r"\b(?:write|create|save|fix|edit|patch|produce|generate|append)\b",
                        req_low_ro,
                    )
                    if explicit_ro or scoped_no_modify:
                        context["read_only"] = True
                try:
                    from sunday.cognition.profiles import get_specialist_profile

                    if context.get("read_only"):
                        prof_id = "auditor"
                    elif any(tok in req_low_ro for tok in ("research", "citations", "sources", "verify claims")):
                        prof_id = "researcher"
                    else:
                        prof_id = "developer"
                    prof = get_specialist_profile(prof_id)
                    context["specialist_profile"] = prof.profile_id
                    if prof.prefer_sandbox and context.get("workspace_root"):
                        from sunday.cognition.coding_sandbox import DockerCodingSandbox

                        context["coding_sandbox"] = DockerCodingSandbox()
                except Exception as exc:
                    logger.debug("Ignored error in execute_cycle: %s", exc)

                # -----------------------------------------------------------------------
                # STAGE 1+3+4 FUSION: UNDERSTAND + REASON + PLAN (1 Structured LLM Call)
                # -----------------------------------------------------------------------
                local_scout_report: Optional[str] = None
                op_mode_ctx = str(context.get("operating_mode", "")).lower()
                auto_mode_ctx = str(context.get("autonomy_mode", "")).lower()
                stacking_enabled = bool(
                    getattr(getattr(self.model_gateway, "preferences", None), "enable_collaborative_stacking", True)
                )
                configured_online_count = 0
                if self.model_gateway is not None and hasattr(self.model_gateway, "credential_resolver"):
                    configured_online_count = sum(
                        1
                        for p in ("grok", "deepseek", "gemini", "openai", "anthropic")
                        if self.model_gateway.credential_resolver.has_api_key(p)
                    )
                req_stripped = user_request.strip()
                req_lower_fast = req_stripped.lower()
                is_simple_echo = (
                    self._has_live_tool_executor()
                    and bool(re.match(r"^\s*echo\s+\S+", req_stripped, flags=re.IGNORECASE))
                    and not any(
                        tok in req_lower_fast
                        for tok in (" and ", ";", " then ", "http", "file", "read ", "write ", "delete ", "pytest", "command", "browser")
                    )
                )
                if is_simple_echo:
                    await emit(CognitiveThoughtChunk(
                        stage="PLAN",
                        action_summary="Using deterministic system.echo dispatch",
                    ))
                    fused_output = FusedPlanningOutput(
                        is_direct_answer=False,
                        goal=req_stripped,
                        task_category="action",
                        reasoning_summary="Deterministic system.echo dispatch",
                        steps=[
                            FusedStep(
                                step_id="1",
                                description="Echo requested message",
                                tool_id="system.echo",
                                arguments=self._normalize_tool_arguments("system.echo", {}, user_request),
                                depends_on=[],
                                success_criteria=["Message echoed"],
                            )
                        ],
                    )
                else:
                    if self._has_live_tool_executor():
                        ws_root = self._extract_working_directory(user_request)
                        if ws_root:
                            ws_manifest = self._scan_workspace_manifest(ws_root)
                            if ws_manifest:
                                context_mgr.add_block(
                                    TaskWorkingMemoryBlock(
                                        title="Workspace File Tree",
                                        content=f"Workspace root: {ws_root}\nVisible files:\n{ws_manifest}",
                                    )
                                )

                    is_team_mode = (
                        (op_mode_ctx == "auto" and auto_mode_ctx == "full_autonomy")
                        or (
                            stacking_enabled
                            and op_mode_ctx == "online"
                            and auto_mode_ctx == "full_autonomy"
                            and configured_online_count >= 2
                        )
                    )
                    if is_team_mode and self.model_gateway is not None:
                        if privacy_pinned_local:
                            verification_evidence["team_collaboration"] = {
                                "mode": "local_privacy_pinned",
                                "frontier_routed": False,
                                "privacy_blocked_cloud": True,
                                "privacy_level": req_class.privacy_level.value,
                            }
                        else:
                            local_scout_report, team_info = await self._run_local_team_scout(
                                user_request=user_request,
                                context_mgr=context_mgr,
                                guard=guard,
                                offline_lock=str(context.get("offline_lock", "unlocked")),
                                emit=emit,
                                operating_mode=op_mode_ctx,
                            )
                            if team_info:
                                verification_evidence["team_collaboration"] = team_info

                    await emit(CognitiveThoughtChunk(
                        stage="PLAN",
                        action_summary="Generating adaptive execution plan",
                    ))

                    t_plan_0 = time.perf_counter()
                    try:
                        fused_output = await self._generate_fused_plan(
                            user_request=user_request,
                            context_mgr=context_mgr,
                            guard=guard,
                            local_scout_report=local_scout_report,
                            team_collaboration=verification_evidence.get("team_collaboration"),
                            privacy_pinned_local=privacy_pinned_local,
                        )
                    finally:
                        planning_ms += (time.perf_counter() - t_plan_0) * 1000.0

                # Check budgets after planning before fast path or further execution
                guard.check_all()

                # Check if user clarification is required
                if fused_output.clarification_required:
                    reason = fused_output.clarification_reason or "Clarification required from user."
                    await emit(CognitiveThoughtChunk(
                        stage="PLAN",
                        action_summary=f"Plan halted: {reason}",
                        waiting_for_approval=True,
                        pause_or_stop_reason=reason,
                    ))
                    _record_latency_breakdown()
                    return CognitiveResult(
                        task_id=task_id,
                        final_status_recommendation="waiting_approval",
                        summary=reason,
                        steps_executed=steps_executed,
                        unresolved_uncertainties=[reason],
                        total_tokens_used=guard.tokens_used,
                        total_model_calls=guard.model_calls,
                        execution_time_seconds=time.time() - start_time,
                        verification_evidence=verification_evidence,
                    )

                if fused_output.plan_parse_failed:
                    fail_summary = _sanitize_progress_text(
                        f"Failed to generate a valid executable plan: {fused_output.plan_parse_error or 'invalid JSON plan'}",
                        max_len=300,
                    )
                    await emit(CognitiveThoughtChunk(
                        stage="FAILED",
                        action_summary=fail_summary,
                        pause_or_stop_reason=fail_summary,
                    ))
                    _record_latency_breakdown()
                    return CognitiveResult(
                        task_id=task_id,
                        final_status_recommendation="failed",
                        summary=fail_summary,
                        steps_executed=steps_executed,
                        unresolved_uncertainties=[fused_output.plan_parse_error or "Plan JSON parse failure"],
                        total_tokens_used=guard.tokens_used,
                        prompt_tokens_used=guard.prompt_tokens_used,
                        completion_tokens_used=guard.completion_tokens_used,
                        total_model_calls=guard.model_calls,
                        execution_time_seconds=time.time() - start_time,
                        verification_evidence={**verification_evidence, "plan_parse_failed": True},
                    )

                fused_output, plan_validation_errors = self._validate_and_normalize_plan(fused_output, user_request)
                if (
                    plan_validation_errors == ["Plan contains no executable tool steps for an actionable request"]
                    and self._has_live_tool_executor()
                ):
                    inferred_steps = self._infer_live_steps_from_request(user_request)
                    if inferred_steps:
                        fused_output.steps = inferred_steps
                        fused_output.is_direct_answer = False
                        fused_output, plan_validation_errors = self._validate_and_normalize_plan(fused_output, user_request)
                for _val_attempt in range(2):
                    if not (plan_validation_errors and guard.model_calls < guard.max_model_calls and self.model_gateway is not None):
                        break
                    enriched_feedback = list(plan_validation_errors)
                    if self._has_live_tool_executor():
                        if any("unknown tool" in e.lower() for e in plan_validation_errors):
                            valid_ids = [
                                c.tool_id
                                for c in self.tool_executor.registry.list_tools(include_disabled=False)
                                if c.tool_id != "system.restricted_action"
                            ]
                            enriched_feedback.append(
                                "Use ONLY exact registered tool_ids from this allowlist: "
                                + ", ".join(valid_ids[:18])
                            )
                        if any("no executable tool steps" in e.lower() for e in plan_validation_errors):
                            req_outs = OutcomeVerifier._extract_requested_output_files(user_request)
                            out_hint = f" Target deliverable(s): {', '.join(req_outs)}." if req_outs else ""
                            enriched_feedback.append(
                                "Set \"is_direct_answer\": false and emit concrete executable tool steps "
                                "(e.g. files.read_text, files.write, system.run_command)."
                                + out_hint
                            )
                    t_reval_0 = time.perf_counter()
                    try:
                        fused_output = await self._generate_fused_plan(
                            user_request=user_request,
                            context_mgr=context_mgr,
                            guard=guard,
                            local_scout_report=local_scout_report,
                            team_collaboration=verification_evidence.get("team_collaboration"),
                            privacy_pinned_local=privacy_pinned_local,
                            validation_feedback=enriched_feedback,
                        )
                    finally:
                        planning_ms += (time.perf_counter() - t_reval_0) * 1000.0
                    guard.check_all()
                    if not fused_output.plan_parse_failed:
                        fused_output, plan_validation_errors = self._validate_and_normalize_plan(fused_output, user_request)
                        if (
                            plan_validation_errors == ["Plan contains no executable tool steps for an actionable request"]
                            and self._has_live_tool_executor()
                        ):
                            inferred_steps = self._infer_live_steps_from_request(user_request)
                            if inferred_steps:
                                fused_output.steps = inferred_steps
                                fused_output.is_direct_answer = False
                                fused_output, plan_validation_errors = self._validate_and_normalize_plan(fused_output, user_request)

                if fused_output.plan_parse_failed or plan_validation_errors:
                    err_list = plan_validation_errors or [fused_output.plan_parse_error or "Invalid execution plan"]
                    fail_summary = _sanitize_progress_text(
                        f"Rejected invalid execution plan before execution: {'; '.join(err_list[:3])}",
                        max_len=300,
                    )
                    await emit(CognitiveThoughtChunk(
                        stage="FAILED",
                        action_summary=fail_summary,
                        pause_or_stop_reason=fail_summary,
                    ))
                    _record_latency_breakdown()
                    return CognitiveResult(
                        task_id=task_id,
                        final_status_recommendation="failed",
                        summary=fail_summary,
                        steps_executed=steps_executed,
                        unresolved_uncertainties=err_list,
                        total_tokens_used=guard.tokens_used,
                        prompt_tokens_used=guard.prompt_tokens_used,
                        completion_tokens_used=guard.completion_tokens_used,
                        total_model_calls=guard.model_calls,
                        execution_time_seconds=time.time() - start_time,
                        verification_evidence={
                            **verification_evidence,
                            "plan_parse_failed": bool(fused_output.plan_parse_failed),
                            "plan_validation_failed": True,
                            "plan_validation_errors": err_list,
                        },
                    )

                # FAST PATH: Direct text answer without tools
                if fused_output.is_direct_answer or not fused_output.steps:
                    answer = fused_output.direct_answer or fused_output.reasoning_summary or "Request processed."
                    if _looks_like_raw_plan_json(answer) or (
                        self._has_live_tool_executor() and self._request_requires_tool_execution(user_request)
                    ):
                        fail_summary = "Planner failed to produce executable tool steps for an actionable request."
                        await emit(CognitiveThoughtChunk(
                            stage="FAILED",
                            action_summary=fail_summary,
                            pause_or_stop_reason=fail_summary,
                        ))
                        _record_latency_breakdown()
                        return CognitiveResult(
                            task_id=task_id,
                            final_status_recommendation="failed",
                            summary=fail_summary,
                            steps_executed=steps_executed,
                            unresolved_uncertainties=["No executable tool steps produced"],
                            total_tokens_used=guard.tokens_used,
                            prompt_tokens_used=guard.prompt_tokens_used,
                            completion_tokens_used=guard.completion_tokens_used,
                            total_model_calls=guard.model_calls,
                            execution_time_seconds=time.time() - start_time,
                            verification_evidence={**verification_evidence, "plan_parse_failed": True},
                        )
                    await emit(CognitiveThoughtChunk(
                        stage="COMPLETED",
                        action_summary="Completed fast path query directly without tool dispatch",
                    ))
                    _record_latency_breakdown()
                    return CognitiveResult(
                        task_id=task_id,
                        final_status_recommendation="completed",
                        summary=answer,
                        steps_executed=[],
                        unresolved_uncertainties=[],
                        total_tokens_used=guard.tokens_used,
                        prompt_tokens_used=guard.prompt_tokens_used,
                        completion_tokens_used=guard.completion_tokens_used,
                        total_model_calls=guard.model_calls,
                        execution_time_seconds=time.time() - start_time,
                        verification_evidence={**verification_evidence, "fast_path": True},
                    )

                # Build initial PlanGraph from fused steps
                initial_steps = self._convert_fused_steps(fused_output.steps)
                plan_graph = PlanGraph(initial_steps)
                plan_step_labels = [
                    _sanitize_progress_text(
                        s.tool or (s.proposed_action.tool_id if s.proposed_action else None) or s.description,
                        max_len=40,
                    )
                    for s in initial_steps[:6]
                ]
                plan_summary_tail = " -> ".join(lbl for lbl in plan_step_labels if lbl)
                if len(initial_steps) > 6:
                    plan_summary_tail += f" (+{len(initial_steps) - 6} more)"
                await emit(CognitiveThoughtChunk(
                    stage="PLAN",
                    action_summary=_sanitize_progress_text(
                        f"Planned {len(initial_steps)} step(s): {plan_summary_tail}"
                        if plan_summary_tail
                        else f"Planned {len(initial_steps)} execution step(s)",
                        max_len=240,
                    ),
                ))

            # Update context working memory
            intent_obj = Intent(
                task_id=task_id,
                goal=fused_output.goal or user_request,
                constraints=fused_output.constraints,
                success_criteria=fused_output.success_criteria,
                task_category=fused_output.task_category,
            )
            context_mgr.update_task_memory(intent_obj, list(plan_graph.steps.values()))
            if observations:
                context_mgr.update_observations(observations)

            # -----------------------------------------------------------------------
            # STEP EXECUTION LOOP: STAGES 5, 6, 7, 8, 9
            # -----------------------------------------------------------------------
            semantic_reviews_done = 0
            while not plan_graph.is_completed():
                guard.check_all()

                ready_steps = plan_graph.get_executable_steps()
                if not ready_steps:
                    # Deadlock or unresolvable dependencies
                    if plan_graph.is_failed():
                        break
                    unresolved_uncertainties.append("No executable steps ready despite uncompleted plan")
                    break

                # Determine whether this batch of independent ready steps can safely run in parallel
                batch_to_run = ready_steps
                parallel_batch = self._can_parallelize_batch(batch_to_run, context)
                step_contexts: Dict[str, Dict[str, Any]] = {}
                policy_halted: Optional[CognitiveResult] = None
                replanned_in_batch = False

                if parallel_batch:
                    for step in batch_to_run:
                        guard.check_all()
                        self._prepare_step_for_policy(step, completed_results)
                        step.proposed_action.validate_integrity()
                        await emit(CognitiveThoughtChunk(
                            stage="CHECK_POLICY",
                            step_id=step.step_id,
                            tool_id=step.proposed_action.tool_name,
                            tool_target=_describe_tool_target(step.proposed_action.tool_id, step.proposed_action.arguments),
                            action_summary=f"Validating policy for tool {step.proposed_action.tool_name}",
                        ))
                        s_ctx = self._build_step_policy_context(step, task_id, context)
                        step_contexts[step.step_id] = s_ctx
                        decision = self._check_policy(step.proposed_action, s_ctx)
                        if decision.decision != PolicyDecision.ALLOW:
                            # Fallback to sequential handling for this step cleanly
                            parallel_batch = False
                            break
                        if not (decision.metadata and decision.metadata.get("approval_id")):
                            s_ctx.pop("approval_id", None)
                            s_ctx.pop("approval_receipt", None)

                if parallel_batch:
                    now_utc = datetime_now_utc()
                    for step in batch_to_run:
                        guard.record_action(f"{step.proposed_action.tool_id}:{step.proposed_action.arguments}")
                        step.status = StepStatus.RUNNING
                        step.started_at = now_utc
                        step_tool_id = step.proposed_action.tool_id if step.proposed_action else step.tool
                        step_target = _describe_tool_target(
                            step_tool_id,
                            step.proposed_action.arguments if step.proposed_action else step.arguments,
                        )
                        step_desc_clean = _sanitize_progress_text(step.description, max_len=140)
                        act_summary = f"Step {step.step_id}: {step_desc_clean}"
                        if step_target and step_target.lower() not in step_desc_clean.lower():
                            act_summary = f"{act_summary} ({step_target})"
                        await emit(CognitiveThoughtChunk(
                            stage="ACT",
                            step_id=step.step_id,
                            tool_id=step_tool_id,
                            tool_target=step_target,
                            action_summary=_sanitize_progress_text(act_summary, max_len=240),
                        ))

                    t_batch_start = time.time()
                    t_batch_perf = time.perf_counter()
                    batch_obs = await asyncio.gather(
                        *[
                            self._execute_tool(
                                step.proposed_action,
                                step.step_id,
                                guard=guard,
                                task_id=task_id,
                                context=step_contexts[step.step_id],
                            )
                            for step in batch_to_run
                        ]
                    )
                    batch_dur = time.time() - t_batch_start
                    tool_execution_ms += (time.perf_counter() - t_batch_perf) * 1000.0

                    failed_in_batch: List[PlanStep] = []
                    waiting_approval_step: Optional[PlanStep] = None
                    waiting_approval_reason: str = ""
                    replan_exhausted = False
                    for step, observation in zip(batch_to_run, batch_obs):
                        observation.duration_seconds = observation.duration_seconds or batch_dur
                        if (
                            isinstance(observation.output, dict)
                            and observation.output.get("dispatch_state") == "waiting_approval"
                        ):
                            step.status = StepStatus.WAITING_APPROVAL
                            step.result = observation.output
                            if waiting_approval_step is None:
                                waiting_approval_step = step
                                waiting_approval_reason = str(
                                    observation.output.get("summary")
                                    or f"Tool '{observation.action}' requires human approval"
                                )
                            continue
                        observations.append(observation)
                        context_mgr.update_observations(observations)
                        b_tool_id = step.proposed_action.tool_id if step.proposed_action else step.tool
                        if _observation_is_untrusted(b_tool_id, observation):
                            context["untrusted_content_seen"] = True
                        if not observation.success and (observation.error or observation.output):
                            err_msg = str(observation.error or observation.output)[:40]
                            guard.record_error(f"Err:{step.step_id}:{err_msg}")
                        if observation.success and isinstance(observation.output, dict):
                            obs_summary = MetacognitiveEvaluator._format_tool_output_summary(
                                observation.action, observation.output
                            )
                        elif observation.success:
                            obs_summary = str(sanitize_observation_payload(observation.output, max_str_chars=180))
                        else:
                            obs_summary = str(observation.error or "Step failed")
                        await emit(CognitiveThoughtChunk(
                            stage="OBSERVE",
                            step_id=step.step_id,
                            tool_id=observation.action,
                            action_summary=f"Recorded observation for step {step.step_id}",
                            tool_result_summary=_sanitize_progress_text(obs_summary, max_len=240),
                        ))
                        eval_result = MetacognitiveEvaluator.evaluate_step(
                            criteria=step.success_criteria,
                            observation=observation,
                            exit_code=observation.exit_code,
                        )
                        await emit(CognitiveThoughtChunk(
                            stage="EVALUATE",
                            step_id=step.step_id,
                            tool_id=observation.action,
                            action_summary=f"Evaluated step {step.step_id} outcome: {eval_result['outcome']}",
                            verification_outcome=eval_result["outcome"],
                        ))
                        if eval_result["passed"]:
                            step.status = StepStatus.COMPLETED
                            step.completed_at = datetime_now_utc()
                            step.result = observation.output
                            completed_results[str(step.step_id)] = observation.output
                            steps_executed.append(step)
                            verification_evidence[f"step_{step.step_id}"] = eval_result
                        else:
                            step.status = StepStatus.FAILED
                            step.last_error = eval_result.get("error") or "Step failed verification"
                            steps_executed.append(step)
                            verification_evidence[f"step_{step.step_id}"] = eval_result
                            failed_in_batch.append(step)
                        guard.check_all()

                    if waiting_approval_step is not None:
                        verification_evidence["plan_checkpoint"] = self._serialize_plan_checkpoint(
                            plan_graph,
                            fused_output=fused_output,
                            user_request=user_request,
                        )
                        _record_latency_breakdown()
                        w_tool = waiting_approval_step.proposed_action.tool_id if waiting_approval_step.proposed_action else waiting_approval_step.tool
                        await emit(CognitiveThoughtChunk(
                            stage="ACT",
                            step_id=waiting_approval_step.step_id,
                            tool_id=w_tool,
                            action_summary=f"Action requires user approval: {waiting_approval_reason}",
                            waiting_for_approval=True,
                            pause_or_stop_reason=waiting_approval_reason,
                        ))
                        return CognitiveResult(
                            task_id=task_id,
                            final_status_recommendation="waiting_approval",
                            summary=waiting_approval_reason,
                            steps_executed=steps_executed + [waiting_approval_step],
                            unresolved_uncertainties=[waiting_approval_reason],
                            total_tokens_used=guard.tokens_used,
                            prompt_tokens_used=guard.prompt_tokens_used,
                            completion_tokens_used=guard.completion_tokens_used,
                            total_model_calls=guard.model_calls,
                            execution_time_seconds=time.time() - start_time,
                            verification_evidence=verification_evidence,
                        )

                    for failed_idx, failed_step in enumerate(failed_in_batch):
                        err_combined_b = f"{failed_step.last_error or ''}".lower()
                        if self._is_worker_policy_block(err_combined_b):
                            clean_veto_b = _sanitize_progress_text(failed_step.last_error or "Blocked by network policy", max_len=200)
                            unresolved_uncertainties.append(clean_veto_b)
                            terminal_failure_summary = f"Execution halted due to policy veto: {clean_veto_b}"
                            replanned_in_batch = True
                            break
                        if replanning_engine.should_replan():
                            t_rep_0 = time.perf_counter()
                            try:
                                plan_graph = await self._replan_step(
                                    plan_graph=plan_graph,
                                    failed_step=failed_step,
                                    error_reason=failed_step.last_error,
                                    replanning_engine=replanning_engine,
                                    guard=guard,
                                    context_mgr=context_mgr,
                                    emit=emit,
                                    user_request=user_request,
                                    constraints=fused_output.constraints,
                                    observations=observations,
                                    privacy_pinned_local=privacy_pinned_local,
                                    replace_pending=(failed_idx == len(failed_in_batch) - 1),
                                )
                            except ValueError as loop_err_b:
                                safe_detail_b = _sanitize_progress_text(failed_step.last_error or loop_err_b, max_len=200)
                                unresolved_uncertainties.append(safe_detail_b)
                                terminal_failure_summary = f"Execution failed: {safe_detail_b}"
                                replanned_in_batch = True
                                break
                            finally:
                                replan_ms += (time.perf_counter() - t_rep_0) * 1000.0
                            replanned_in_batch = True
                        else:
                            unresolved_uncertainties.append(f"Replan limit exhausted on step {failed_step.step_id}")
                            replan_exhausted = True
                            break
                    if terminal_failure_summary is not None or replan_exhausted or plan_graph.is_failed():
                        break
                    if not plan_graph.is_completed():
                        continue
                    ready_steps = []

                for step in ready_steps:
                    guard.check_all()

                    # Resolve {{steps.<id>.<field>}} templates against prior completed outputs before synthesis/policy check
                    self._prepare_step_for_policy(step, completed_results)

                    step_tool_name = step.proposed_action.tool_id if step.proposed_action is not None else step.tool
                    step_target_ext = Path(
                        str((step.arguments or {}).get("output_path") or (step.arguments or {}).get("path") or "")
                    ).suffix.lower()
                    is_empty_script_write = (
                        step_tool_name in {"files.create", "files.write"}
                        and step_target_ext in {".py", ".js", ".ts", ".sh", ".ps1"}
                        and not str((step.arguments or {}).get("content") or "").strip()
                    )
                    recalled_ctx_str = self._extract_recalled_context_str(context_mgr)
                    if (
                        step_tool_name in {"files.create", "files.write", "files.generate_document"}
                        and self._has_live_tool_executor()
                        and self.model_gateway is not None
                        and self._extract_file_content_from_request(user_request) is None
                        and (
                            any(obs.success and obs.output is not None for obs in observations)
                            or is_empty_script_write
                            or (
                                step_tool_name in {"files.create", "files.write"}
                                and not str((step.arguments or {}).get("content") or "").strip()
                                and bool(recalled_ctx_str)
                            )
                        )
                        and self._step_needs_grounded_content(step, step_tool_name, observations, user_request)
                    ):
                        await emit(CognitiveThoughtChunk(
                            stage="SYNTHESIZE",
                            step_id=step.step_id,
                            tool_id=step_tool_name,
                            action_summary=f"Synthesizing grounded deliverable content for step {step.step_id}",
                        ))
                        t_syn_pre = time.perf_counter()
                        try:
                            synth_content = await self._synthesize_step_file_content(
                                user_request=user_request,
                                step=step,
                                observations=observations,
                                guard=guard,
                                privacy_pinned_local=privacy_pinned_local,
                                context_prompt=recalled_ctx_str or None,
                            )
                        finally:
                            synthesis_ms += (time.perf_counter() - t_syn_pre) * 1000.0
                        if synth_content:
                            step.arguments = dict(step.arguments or {})
                            if step_tool_name == "files.generate_document":
                                step.arguments["paragraphs"] = [
                                    p.strip() for p in synth_content.split("\n\n") if p.strip()
                                ] or [synth_content]
                            else:
                                step.arguments["content"] = synth_content
                            if step.proposed_action is not None:
                                updated_args = dict(step.proposed_action.arguments or {})
                                if step_tool_name == "files.generate_document":
                                    updated_args["paragraphs"] = list(step.arguments["paragraphs"])
                                else:
                                    updated_args["content"] = synth_content
                                new_hash = compute_canonical_proposal_hash(
                                    tool_id=step.proposed_action.tool_id,
                                    arguments=updated_args,
                                    target_binding=step.proposed_action.target_binding,
                                )
                                step.proposed_action = step.proposed_action.model_copy(
                                    update={"arguments": updated_args, "proposal_hash": new_hash}
                                )
                            target_file_str = str(
                                step.arguments.get("output_path") or step.arguments.get("path") or ""
                            ).lower()
                            if step_tool_name != "files.generate_document" and target_file_str.endswith((".md", ".txt")):
                                pre_synthesized_answer = synth_content
                        elif step_tool_name in {"files.create", "files.write"} and not str((step.arguments or {}).get("content") or "").strip():
                            synth_err = "Deliverable content synthesis returned empty content"
                            step.status = StepStatus.FAILED
                            step.last_error = synth_err
                            steps_executed.append(step)
                            verification_evidence[f"step_{step.step_id}"] = {
                                "passed": False,
                                "outcome": "failed",
                                "error": synth_err,
                            }
                            if replanning_engine.should_replan():
                                t_rep_0 = time.perf_counter()
                                try:
                                    plan_graph = await self._replan_step(
                                        plan_graph=plan_graph,
                                        failed_step=step,
                                        error_reason=synth_err,
                                        replanning_engine=replanning_engine,
                                        guard=guard,
                                        context_mgr=context_mgr,
                                        emit=emit,
                                        user_request=user_request,
                                        constraints=fused_output.constraints,
                                        observations=observations,
                                        privacy_pinned_local=privacy_pinned_local,
                                    )
                                except ValueError as loop_err:
                                    unresolved_uncertainties.append(synth_err)
                                    terminal_failure_summary = f"Execution failed: {synth_err}"
                                    break
                                finally:
                                    replan_ms += (time.perf_counter() - t_rep_0) * 1000.0
                                break
                            unresolved_uncertainties.append(synth_err)
                            terminal_failure_summary = f"Execution failed: {synth_err}"
                            break

                    step_ctx = self._build_step_policy_context(step, task_id, context)

                    # STAGE 5: CHECK POLICY (Deterministic, 0 LLM calls)
                    if step.proposed_action:
                        # Record action signature for loop detection
                        guard.record_action(f"{step.proposed_action.tool_id}:{step.proposed_action.arguments}")

                        # Verify proposal hash integrity
                        step.proposed_action.validate_integrity()

                        await emit(CognitiveThoughtChunk(
                            stage="CHECK_POLICY",
                            step_id=step.step_id,
                            tool_id=step.proposed_action.tool_name,
                            tool_target=_describe_tool_target(step.proposed_action.tool_id, step.proposed_action.arguments),
                            action_summary=f"Validating policy for tool {step.proposed_action.tool_name}",
                        ))

                        policy_decision = self._check_policy(step.proposed_action, step_ctx)

                        if policy_decision.decision == PolicyDecision.DENY:
                            veto_reason = _sanitize_progress_text(
                                policy_decision.reason or "Tool execution denied by policy",
                                max_len=200,
                            )
                            step.status = StepStatus.FAILED
                            step.last_error = veto_reason
                            unresolved_uncertainties.append(veto_reason)

                            await emit(CognitiveThoughtChunk(
                                stage="CHECK_POLICY",
                                step_id=step.step_id,
                                tool_id=step.proposed_action.tool_name,
                                action_summary=f"Policy vetoed action: {veto_reason}",
                                pause_or_stop_reason=veto_reason,
                            ))

                            veto_code = str((policy_decision.metadata or {}).get("code") or "").lower()
                            is_terminal_policy_boundary = veto_code in {"mode_blocked", "offline_lock_blocked"}

                            # Conditional Replan on Policy Veto (halt directly on mode/Offline Lock security boundaries)
                            replanned_ok = False
                            if not is_terminal_policy_boundary and replanning_engine.should_replan():
                                t_rep_0 = time.perf_counter()
                                try:
                                    plan_graph = await self._replan_step(
                                        plan_graph=plan_graph,
                                        failed_step=step,
                                        error_reason=veto_reason,
                                        replanning_engine=replanning_engine,
                                        guard=guard,
                                        context_mgr=context_mgr,
                                        emit=emit,
                                        user_request=user_request,
                                        constraints=fused_output.constraints,
                                        observations=observations,
                                        privacy_pinned_local=privacy_pinned_local,
                                    )
                                    replanned_ok = True
                                except ValueError:
                                    replanned_ok = False
                                finally:
                                    replan_ms += (time.perf_counter() - t_rep_0) * 1000.0
                            if replanned_ok:
                                break
                            _record_latency_breakdown()
                            return CognitiveResult(
                                task_id=task_id,
                                final_status_recommendation="failed",
                                summary=f"Execution halted due to policy veto: {veto_reason}",
                                steps_executed=steps_executed,
                                unresolved_uncertainties=unresolved_uncertainties,
                                total_tokens_used=guard.tokens_used,
                                prompt_tokens_used=guard.prompt_tokens_used,
                                completion_tokens_used=guard.completion_tokens_used,
                                total_model_calls=guard.model_calls,
                                execution_time_seconds=time.time() - start_time,
                                verification_evidence=verification_evidence,
                            )

                        elif policy_decision.decision == PolicyDecision.REQUIRE_APPROVAL:
                            approval_reason = _sanitize_progress_text(
                                policy_decision.reason or "Action requires user confirmation",
                                max_len=200,
                            )
                            step.status = StepStatus.WAITING_APPROVAL
                            if policy_decision.metadata:
                                verification_evidence["pending_approval"] = policy_decision.metadata
                            verification_evidence["plan_checkpoint"] = self._serialize_plan_checkpoint(
                                plan_graph,
                                fused_output=fused_output,
                                user_request=user_request,
                            )
                            _record_latency_breakdown()

                            await emit(CognitiveThoughtChunk(
                                stage="CHECK_POLICY",
                                step_id=step.step_id,
                                tool_id=step.proposed_action.tool_name,
                                action_summary=f"Action requires user approval: {approval_reason}",
                                waiting_for_approval=True,
                                pause_or_stop_reason=approval_reason,
                            ))

                            return CognitiveResult(
                                task_id=task_id,
                                final_status_recommendation="waiting_approval",
                                summary=approval_reason,
                                steps_executed=steps_executed + [step],
                                unresolved_uncertainties=[approval_reason],
                                total_tokens_used=guard.tokens_used,
                                prompt_tokens_used=guard.prompt_tokens_used,
                                completion_tokens_used=guard.completion_tokens_used,
                                total_model_calls=guard.model_calls,
                                execution_time_seconds=time.time() - start_time,
                                verification_evidence=verification_evidence,
                            )

                        if not (policy_decision.metadata and policy_decision.metadata.get("approval_id")):
                            step_ctx.pop("approval_id", None)
                            step_ctx.pop("approval_receipt", None)

                    # STAGE 6: ACT (Deterministic Tool Dispatch)
                    step.status = StepStatus.RUNNING
                    step.started_at = datetime_now_utc()
                    step_start = time.time()
                    step_perf = time.perf_counter()

                    step_tool_id = step.proposed_action.tool_id if step.proposed_action else step.tool
                    step_target = _describe_tool_target(
                        step_tool_id,
                        step.proposed_action.arguments if step.proposed_action else step.arguments,
                    )
                    step_desc_clean = _sanitize_progress_text(step.description, max_len=140)
                    act_summary = f"Step {step.step_id}: {step_desc_clean}"
                    if step_target and step_target.lower() not in step_desc_clean.lower():
                        act_summary = f"{act_summary} ({step_target})"
                    await emit(CognitiveThoughtChunk(
                        stage="ACT",
                        step_id=step.step_id,
                        tool_id=step_tool_id,
                        tool_target=step_target,
                        action_summary=_sanitize_progress_text(act_summary, max_len=240),
                    ))

                    observation = await self._execute_tool(
                        step.proposed_action,
                        step.step_id,
                        guard=guard,
                        task_id=task_id,
                        context=step_ctx,
                    )
                    if _observation_is_untrusted(step_tool_id, observation):
                        context["untrusted_content_seen"] = True
                    step_duration = time.time() - step_start
                    tool_execution_ms += (time.perf_counter() - step_perf) * 1000.0
                    observation.duration_seconds = step_duration

                    # If ToolExecutor / PermissionBroker gated this tool call for human approval,
                    # halt the cycle cleanly with waiting_approval instead of marking it completed.
                    if (
                        isinstance(observation.output, dict)
                        and observation.output.get("dispatch_state") == "waiting_approval"
                    ):
                        approval_reason = str(
                            observation.output.get("summary")
                            or f"Tool '{step_tool_id}' requires human approval"
                        )
                        step.status = StepStatus.WAITING_APPROVAL
                        step.result = observation.output
                        verification_evidence["plan_checkpoint"] = self._serialize_plan_checkpoint(
                            plan_graph,
                            fused_output=fused_output,
                            user_request=user_request,
                        )
                        _record_latency_breakdown()
                        await emit(CognitiveThoughtChunk(
                            stage="ACT",
                            step_id=step.step_id,
                            tool_id=step_tool_id,
                            action_summary=f"Action requires user approval: {approval_reason}",
                            waiting_for_approval=True,
                            pause_or_stop_reason=approval_reason,
                        ))
                        return CognitiveResult(
                            task_id=task_id,
                            final_status_recommendation="waiting_approval",
                            summary=approval_reason,
                            steps_executed=steps_executed + [step],
                            unresolved_uncertainties=[approval_reason],
                            total_tokens_used=guard.tokens_used,
                            prompt_tokens_used=guard.prompt_tokens_used,
                            completion_tokens_used=guard.completion_tokens_used,
                            total_model_calls=guard.model_calls,
                            execution_time_seconds=time.time() - start_time,
                            verification_evidence=verification_evidence,
                        )

                    # STAGE 7: OBSERVE (Deterministic Observation Paging)
                    observations.append(observation)
                    context_mgr.update_observations(observations)

                    # Record error for loop detection if failed (keyed on tool + actionable exception/tail so distinct tracebacks do not collide)
                    if not observation.success and (observation.error or observation.output):
                        err_tool = step_tool_id or step.tool or "tool"
                        guard.record_error(self._build_error_loop_signature(err_tool, observation))

                    if observation.success and isinstance(observation.output, dict):
                        obs_summary = MetacognitiveEvaluator._format_tool_output_summary(
                            observation.action, observation.output
                        )
                    elif observation.success:
                        obs_summary = str(sanitize_observation_payload(observation.output, max_str_chars=180))
                    else:
                        obs_summary = str(observation.error or "Step failed")
                    await emit(CognitiveThoughtChunk(
                        stage="OBSERVE",
                        step_id=step.step_id,
                        tool_id=observation.action,
                        action_summary=f"Recorded observation for step {step.step_id}",
                        tool_result_summary=_sanitize_progress_text(obs_summary, max_len=240),
                    ))

                    # STAGE 8: EVALUATE (Deterministic Metacognitive Progress Evaluation)
                    eval_result = MetacognitiveEvaluator.evaluate_step(
                        criteria=step.success_criteria,
                        observation=observation,
                        exit_code=observation.exit_code,
                    )

                    await emit(CognitiveThoughtChunk(
                        stage="EVALUATE",
                        step_id=step.step_id,
                        tool_id=observation.action,
                        action_summary=f"Evaluated step {step.step_id} outcome: {eval_result['outcome']}",
                        verification_outcome=eval_result["outcome"],
                    ))

                    if eval_result["passed"]:
                        step.status = StepStatus.COMPLETED
                        step.completed_at = datetime_now_utc()
                        step.result = observation.output
                        completed_results[str(step.step_id)] = observation.output
                        steps_executed.append(step)
                        verification_evidence[f"step_{step.step_id}"] = eval_result
                        if observation.action in {"files.create", "files.write", "files.generate_document"} and isinstance(observation.output, dict):
                            saved_p = observation.output.get("output_path") or observation.output.get("path")
                            if saved_p and str(saved_p) not in saved_summary_paths:
                                saved_summary_paths.append(str(saved_p))
                    else:
                        step.status = StepStatus.FAILED
                        step.last_error = eval_result.get("error") or "Step failed verification"
                        steps_executed.append(step)
                        verification_evidence[f"step_{step.step_id}"] = eval_result

                        err_combined = f"{observation.error or ''} {step.last_error or ''}"
                        if self._is_worker_policy_block(err_combined):
                            clean_veto = _sanitize_progress_text(
                                observation.error or step.last_error or "Blocked by network policy",
                                max_len=200,
                            )
                            unresolved_uncertainties.append(clean_veto)
                            terminal_failure_summary = f"Execution halted due to policy veto: {clean_veto}"
                            break

                        # STAGE 9: REPLAN (Conditional)
                        if replanning_engine.should_replan():
                            t_rep_0 = time.perf_counter()
                            try:
                                plan_graph = await self._replan_step(
                                    plan_graph=plan_graph,
                                    failed_step=step,
                                    error_reason=step.last_error,
                                    replanning_engine=replanning_engine,
                                    guard=guard,
                                    context_mgr=context_mgr,
                                    emit=emit,
                                    user_request=user_request,
                                    constraints=fused_output.constraints,
                                    observations=observations,
                                    privacy_pinned_local=privacy_pinned_local,
                                )
                            except ValueError as loop_err:
                                safe_detail = _sanitize_progress_text(step.last_error or loop_err, max_len=200)
                                unresolved_uncertainties.append(safe_detail)
                                terminal_failure_summary = f"Execution failed: {safe_detail}"
                                break
                            finally:
                                replan_ms += (time.perf_counter() - t_rep_0) * 1000.0
                            break
                        else:
                            # Replan limit exceeded
                            unresolved_uncertainties.append(f"Replan limit exhausted on step {step.step_id}")
                            break

                    # Check budgets after step execution and evaluation
                    guard.check_cancellation()
                    if not plan_graph.is_completed():
                        guard.check_time()

                if terminal_failure_summary is not None or (not replanning_engine.should_replan() and plan_graph.is_failed()):
                    break

                if plan_graph.is_completed() and terminal_failure_summary is None:
                    guard.check_cancellation()
                    ov_check = OutcomeVerifier.verify(
                        user_request=user_request,
                        plan_graph=plan_graph,
                        observations=observations,
                        has_live_tool_executor=self._has_live_tool_executor(),
                    )
                    if ov_check.status.value == "failed" and replanning_engine.should_replan():
                        ov_err = "; ".join(ov_check.failures[:3])
                        anchor_step = PlanStep(
                            step_id=f"verify_gate_{replanning_engine.replan_count + 1}",
                            description="Post-execution outcome verification",
                            tool="outcome.verify",
                            arguments={},
                            status=StepStatus.FAILED,
                            last_error=ov_err,
                        )
                        t_rep_ov = time.perf_counter()
                        try:
                            guard.record_model_call(1)
                            ov_env = self.build_escalation_state_envelope(
                                user_request=user_request,
                                plan_graph=plan_graph,
                                failed_step=anchor_step,
                                error_reason=ov_err,
                                constraints=fused_output.constraints,
                            )
                            ov_steps = await self._generate_llm_replan_steps(
                                user_request=user_request,
                                envelope=ov_env,
                                plan_graph=plan_graph,
                                replanning_engine=replanning_engine,
                                guard=guard,
                                observations=observations,
                                constraints=fused_output.constraints,
                                privacy_pinned_local=privacy_pinned_local,
                                recalled_context=self._extract_recalled_context_str(context_mgr) or None,
                            )
                        except Exception as ov_exc:
                            logger.warning("OutcomeVerifier recovery generation failed: %s", ov_exc)
                            ov_steps = []
                        finally:
                            replan_ms += (time.perf_counter() - t_rep_ov) * 1000.0
                        if ov_steps:
                            await emit(CognitiveThoughtChunk(
                                stage="REPLAN",
                                step_id=anchor_step.step_id,
                                action_summary=f"Outcome verification triggered recovery: {ov_err[:80]}",
                            ))
                            try:
                                plan_graph = replanning_engine.replan(
                                    plan_graph=plan_graph,
                                    failed_step_id=anchor_step.step_id,
                                    new_steps=ov_steps,
                                    failed_action_signature=f"outcome.verify:{ov_err[:60]}",
                                )
                                context_mgr.update_task_memory(intent_obj, list(plan_graph.steps.values()))
                                continue
                            except ValueError:
                                pass
                    else:
                        # Bounded Observe -> Plan/Act continuation or semantic verification gate
                        has_mutating_exec = any(
                            getattr(o, "action", None)
                            in {"files.write", "files.create", "files.edit", "files.generate_document", "system.run_command"}
                            and getattr(o, "success", False)
                            for o in observations
                        )
                        wants_followup = bool(fused_output is not None and fused_output.needs_followup) and not has_mutating_exec
                        has_work_dir = bool(self._extract_working_directory(user_request))
                        distinct_written_targets = {
                            os.path.normcase(os.path.abspath(p))
                            for o in observations
                            if getattr(o, "action", None) in {"files.create", "files.write"} and getattr(o, "success", False)
                            for p in [OutcomeVerifier._resolve_obs_path(plan_graph, o)]
                            if p and ".sunday_staging" not in p.replace("\\", "/").lower()
                        }
                        ran_complex_work_in_dir = has_work_dir and (
                            any(
                                getattr(o, "action", None) in {"system.run_command", "files.move", "files.rename", "files.delete"}
                                and getattr(o, "success", False)
                                for o in observations
                            )
                            or len(distinct_written_targets) >= 2
                        )
                        allow_auto_review = (not os.environ.get("PYTEST_CURRENT_TEST")) or bool(
                            context.get("enable_semantic_review")
                        )
                        if (
                            self._has_live_tool_executor()
                            and self.model_gateway is not None
                            and replanning_engine.should_replan()
                            and guard.model_calls < guard.max_model_calls
                            and semantic_reviews_done < 3
                            and (wants_followup or (allow_auto_review and ran_complex_work_in_dir))
                        ):
                            semantic_reviews_done += 1
                            if fused_output is not None:
                                fused_output.needs_followup = False
                            t_rev_0 = time.perf_counter()
                            try:
                                is_done, rev_reason, rev_steps = await self._review_completed_plan(
                                    user_request=user_request,
                                    plan_graph=plan_graph,
                                    replanning_engine=replanning_engine,
                                    guard=guard,
                                    observations=observations,
                                    constraints=fused_output.constraints if fused_output else [],
                                    privacy_pinned_local=privacy_pinned_local,
                                    review_round=semantic_reviews_done,
                                    is_followup_discovery=wants_followup,
                                    recalled_context=self._extract_recalled_context_str(context_mgr) or None,
                                )
                            except Exception as rev_exc:
                                logger.warning("Post-execution semantic review skipped: %s", rev_exc)
                                is_done, rev_reason, rev_steps = True, "", []
                            finally:
                                replan_ms += (time.perf_counter() - t_rev_0) * 1000.0
                            if not is_done and rev_steps:
                                rev_anchor = f"review_gate_{semantic_reviews_done}"
                                await emit(CognitiveThoughtChunk(
                                    stage="REPLAN",
                                    step_id=rev_anchor,
                                    action_summary=_sanitize_progress_text(
                                        f"Post-execution review queued follow-up steps: {rev_reason or 'continuing task'}",
                                        max_len=160,
                                    ),
                                ))
                                try:
                                    plan_graph = replanning_engine.replan(
                                        plan_graph=plan_graph,
                                        failed_step_id=rev_anchor,
                                        new_steps=rev_steps,
                                        failed_action_signature=f"review.gate.{semantic_reviews_done}:{(rev_reason or '')[:60]}",
                                    )
                                    context_mgr.update_task_memory(intent_obj, list(plan_graph.steps.values()))
                                    continue
                                except ValueError as rev_plan_err:
                                    logger.warning("Post-execution review replan rejected: %s", rev_plan_err)
                    break

            # Check budgets immediately after step execution loop (never interrupt an already-completed plan)
            guard.check_cancellation()
            if not plan_graph.is_completed():
                guard.check_time()

            # Check overall goal completion + independent post-execution outcome verification
            all_completed = plan_graph.is_completed()
            final_status = "completed" if all_completed else "failed"
            outcome_report = OutcomeVerifier.verify(
                user_request=user_request,
                plan_graph=plan_graph,
                observations=observations,
                has_live_tool_executor=self._has_live_tool_executor(),
            )
            verification_evidence["outcome_verification"] = outcome_report.to_dict()
            if all_completed and (
                outcome_report.status.value == "failed"
                or (not outcome_report.passed and outcome_report.reason != "live_tool_executor_unavailable")
            ):
                all_completed = False
                final_status = "failed"
                unresolved_uncertainties.extend(outcome_report.failures)
                terminal_failure_summary = "Outcome verification failed: " + "; ".join(outcome_report.failures[:3])
            reflection = (
                terminal_failure_summary
                if (not all_completed and terminal_failure_summary is not None)
                else MetacognitiveEvaluator.generate_reflection(observations)
            )
            executed_tool_ids = {
                str(obs.action).strip()
                for obs in observations
                if obs.success and getattr(obs, "action", None)
            }
            # Avoid asking the LLM to re-reason over data that tools already extracted deterministically
            deterministic_extraction_prefixes = ("files.", "browser.", "desktop.", "system.clock", "worker.diagnostics")
            all_deterministic_tools = bool(executed_tool_ids) and all(
                any(tid == p or tid.startswith(p) for p in deterministic_extraction_prefixes)
                for tid in executed_tool_ids
            )
            web_extraction_tools = {
                "browser.get_page_summary",
                "browser.extract_structured_data",
                "browser.read_accessibility_tree",
            }
            has_web_extraction = bool(executed_tool_ids & web_extraction_tools)
            has_document_extraction = "files.parse_document" in executed_tool_ids
            req_l = user_request.lower()
            deep_reasoning_ask = any(
                tok in req_l
                for tok in ("suggest", "improve", "recommend", "root cause", "critique", "refactor", "debug", "why ")
            )
            web_summary_ask = any(
                tok in req_l
                for tok in (
                    "summarize", "summarise", "summary", "find ", "top ", "extract",
                    "tell me", "what is", "what are", "first sentence", "headlines",
                    "stories", "titles", "points", "explain", "analyze", "analyse", "report",
                )
            )
            broad_analysis_ask = any(
                tok in req_l
                for tok in ("analyze", "analyse", "summarize", "summarise", "review", "explain", "report", "findings", "audit")
            )
            needs_llm_synthesis = (
                deep_reasoning_ask
                or (has_web_extraction and web_summary_ask)
                or (has_document_extraction and web_summary_ask)
                or (broad_analysis_ask and not all_deterministic_tools)
            )
            if all_completed and observations and pre_synthesized_answer:
                reflection = pre_synthesized_answer
                if saved_summary_paths:
                    paths_md = "\n".join(f"- `{p}`" for p in saved_summary_paths if p not in reflection)
                    if paths_md:
                        reflection = f"{reflection}\n\n**Saved summary file(s):**\n{paths_md}"
            elif (
                all_completed
                and observations
                and self.model_gateway is not None
                and self._has_live_tool_executor()
                and needs_llm_synthesis
            ):
                verification_evidence["operational_reflection"] = reflection
                await emit(CognitiveThoughtChunk(
                    stage="SYNTHESIZE",
                    action_summary="Synthesizing grounded response from verified tool outputs",
                ))
                t_syn_0 = time.perf_counter()
                try:
                    synthesized = await self._synthesize_final_answer(
                        user_request=user_request,
                        observations=observations,
                        reflection=reflection,
                        guard=guard,
                        privacy_pinned_local=privacy_pinned_local,
                    )
                except (TimeBudgetExceededError, BudgetExceededError, asyncio.TimeoutError, ProviderTimeoutError):
                    synthesized = None
                finally:
                    synthesis_ms += (time.perf_counter() - t_syn_0) * 1000.0
                if synthesized:
                    reflection = synthesized

            # Pop transient plan checkpoint when completed; retain resumable checkpoint on failure
            if all_completed:
                verification_evidence.pop("plan_checkpoint", None)
            elif plan_graph is not None and fused_output is not None and not plan_graph.is_completed():
                verification_evidence["plan_checkpoint"] = self._serialize_plan_checkpoint(
                    plan_graph,
                    fused_output=fused_output,
                    user_request=user_request,
                )
            _record_latency_breakdown()
            await emit(CognitiveThoughtChunk(
                stage="COMPLETED" if all_completed else "FAILED",
                action_summary=_sanitize_progress_text(reflection, max_len=300),
            ))

            return CognitiveResult(
                task_id=task_id,
                final_status_recommendation=final_status,
                summary=reflection,
                steps_executed=steps_executed,
                unresolved_uncertainties=unresolved_uncertainties,
                total_tokens_used=guard.tokens_used,
                prompt_tokens_used=guard.prompt_tokens_used,
                completion_tokens_used=guard.completion_tokens_used,
                total_model_calls=guard.model_calls,
                execution_time_seconds=time.time() - start_time,
                verification_evidence=verification_evidence,
                replan_attempts=replanning_engine.replan_count if replanning_engine is not None else 0,
            )

        except asyncio.CancelledError:
            if plan_graph is not None and fused_output is not None and not plan_graph.is_completed():
                verification_evidence["plan_checkpoint"] = self._serialize_plan_checkpoint(
                    plan_graph,
                    fused_output=fused_output,
                    user_request=user_request,
                )
            _record_latency_breakdown()
            await emit(CognitiveThoughtChunk(
                stage="INTERRUPTED",
                action_summary="Execution cancelled cooperatively",
                pause_or_stop_reason="Task cancelled",
            ))
            return CognitiveResult(
                task_id=task_id,
                final_status_recommendation="cancelled",
                summary="Task cancelled cooperatively.",
                steps_executed=steps_executed,
                unresolved_uncertainties=["Task cancelled before completion"],
                total_tokens_used=guard.tokens_used,
                prompt_tokens_used=guard.prompt_tokens_used,
                completion_tokens_used=guard.completion_tokens_used,
                total_model_calls=guard.model_calls,
                execution_time_seconds=time.time() - start_time,
                verification_evidence=verification_evidence,
            )
        except (TimeBudgetExceededError, BudgetExceededError, asyncio.TimeoutError, ProviderTimeoutError) as budget_err:
            is_time_err = isinstance(budget_err, (TimeBudgetExceededError, asyncio.TimeoutError, ProviderTimeoutError))
            reason = _sanitize_progress_text(
                "Time budget exceeded" if is_time_err else (str(budget_err) or "Budget exceeded"),
                max_len=200,
            )
            if plan_graph is not None and fused_output is not None and not plan_graph.is_completed():
                verification_evidence["plan_checkpoint"] = self._serialize_plan_checkpoint(
                    plan_graph,
                    fused_output=fused_output,
                    user_request=user_request,
                )
            _record_latency_breakdown()
            await emit(CognitiveThoughtChunk(
                stage="INTERRUPTED",
                action_summary="Execution interrupted: time budget exceeded" if is_time_err else f"Execution interrupted: {reason}",
                pause_or_stop_reason=reason,
            ))
            return CognitiveResult(
                task_id=task_id,
                final_status_recommendation="interrupted",
                summary="Execution interrupted: time budget exceeded." if is_time_err else f"Execution interrupted: {reason}.",
                steps_executed=steps_executed,
                unresolved_uncertainties=["Execution timed out" if is_time_err else reason],
                total_tokens_used=guard.tokens_used,
                prompt_tokens_used=guard.prompt_tokens_used,
                completion_tokens_used=guard.completion_tokens_used,
                total_model_calls=guard.model_calls,
                execution_time_seconds=time.time() - start_time,
                verification_evidence=verification_evidence,
                replan_attempts=replanning_engine.replan_count if replanning_engine is not None else 0,
            )
        except (ReplanLimitExceededError, ActionLoopDetectedError, ErrorSignatureLoopDetectedError) as budget_err:
            safe_budget_err = _sanitize_progress_text(budget_err, max_len=200)
            if plan_graph is not None and fused_output is not None and not plan_graph.is_completed():
                verification_evidence["plan_checkpoint"] = self._serialize_plan_checkpoint(
                    plan_graph,
                    fused_output=fused_output,
                    user_request=user_request,
                )
            _record_latency_breakdown()
            await emit(CognitiveThoughtChunk(
                stage="FAILED",
                action_summary=f"Execution halted: {safe_budget_err}",
                pause_or_stop_reason=safe_budget_err,
            ))
            return CognitiveResult(
                task_id=task_id,
                final_status_recommendation="failed",
                summary=f"Execution halted: {safe_budget_err}",
                steps_executed=steps_executed,
                unresolved_uncertainties=[safe_budget_err],
                total_tokens_used=guard.tokens_used,
                prompt_tokens_used=guard.prompt_tokens_used,
                completion_tokens_used=guard.completion_tokens_used,
                total_model_calls=guard.model_calls,
                execution_time_seconds=time.time() - start_time,
                verification_evidence=verification_evidence,
                replan_attempts=replanning_engine.replan_count if replanning_engine is not None else 0,
            )
        except Exception as e:
            safe_err = _sanitize_progress_text(e, max_len=220)
            if plan_graph is not None and fused_output is not None and not plan_graph.is_completed():
                verification_evidence["plan_checkpoint"] = self._serialize_plan_checkpoint(
                    plan_graph,
                    fused_output=fused_output,
                    user_request=user_request,
                )
            _record_latency_breakdown()
            logger.error(f"Unrecoverable failure during cognitive cycle: {safe_err}")
            await emit(CognitiveThoughtChunk(
                stage="FAILED",
                action_summary=f"Execution halted: {safe_err}",
                pause_or_stop_reason=safe_err,
            ))
            return CognitiveResult(
                task_id=task_id,
                final_status_recommendation="failed",
                summary=f"Execution failed: {safe_err}",
                steps_executed=steps_executed,
                unresolved_uncertainties=[safe_err],
                total_tokens_used=guard.tokens_used,
                prompt_tokens_used=guard.prompt_tokens_used,
                completion_tokens_used=guard.completion_tokens_used,
                total_model_calls=guard.model_calls,
                execution_time_seconds=time.time() - start_time,
                verification_evidence=verification_evidence,
                replan_attempts=replanning_engine.replan_count if replanning_engine is not None else 0,
            )
        finally:
            _ACTIVE_TASK_CONTEXT.reset(task_ctx_token)
            _ACTIVE_ROUTING_CONTEXT.reset(routing_ctx_token)

    @staticmethod
    def _is_worker_policy_block(error_text: str) -> bool:
        """Return True when tool error reflects a deterministic network/policy security boundary."""
        low = (error_text or "").lower()
        return any(
            tok in low
            for tok in (
                "mode_blocked",
                "offline_lock_blocked",
                "ssrf_blocked",
                "domain_blocked",
                "forbids outbound external request",
                "forbids external browser egress",
            )
        )

    def _current_task_context(self) -> Dict[str, Any]:
        ctx = _ACTIVE_TASK_CONTEXT.get()
        if ctx is not None:
            return ctx
        return getattr(self, "_active_task_context", None) or {}

    def _current_routing_context(self) -> Dict[str, Any]:
        ctx = _ACTIVE_ROUTING_CONTEXT.get()
        if ctx is not None:
            return ctx
        return getattr(self, "_active_routing_context", None) or {}

    def _select_frontier_provider(
        self,
        user_request: str = "",
        *,
        privacy_pinned_local: bool = False,
    ) -> Optional[str]:
        """Return a capability-matched external/cloud Frontier provider if configured."""
        if privacy_pinned_local:
            return None
        registry = getattr(self.model_gateway, "registry", None)
        if self.model_gateway is None or registry is None or not hasattr(registry, "get"):
            return None
        from sunday.intelligence.credentials import CredentialResolver
        from sunday.intelligence.task_classifier import PrivacyLevel, TaskClassifier

        if user_request:
            req_check = TaskClassifier.classify(user_request)
            allow_cloud_sens = bool(
                getattr(getattr(self.model_gateway, "preferences", None), "allow_cloud_for_sensitive", False)
            )
            if req_check.privacy_level in {PrivacyLevel.PRIVATE, PrivacyLevel.SENSITIVE} and not allow_cloud_sens:
                return None

        if hasattr(self.model_gateway, "route"):
            try:
                decision = self.model_gateway.route(
                    prompt=user_request or "Plan and execute technical task",
                    hints={"cognitive_stage": "PLAN", "require_json": True},
                    operating_mode="online",
                    offline_lock="unlocked",
                )
                inst = registry.get(decision.selected_provider)
                if inst is not None and not inst.is_local and CredentialResolver.has_api_key(decision.selected_provider):
                    return decision.selected_provider
            except Exception as exc:
                logger.debug("Ignored error in _select_frontier_provider: %s", exc)

        prefs = getattr(self.model_gateway, "preferences", None)
        pref_prov = getattr(prefs, "preferred_provider", None)
        order: List[str] = []
        if pref_prov and str(pref_prov).lower() != "ollama":
            order.append(str(pref_prov).lower())
        for candidate in ("grok", "deepseek", "gemini", "openai", "anthropic"):
            if candidate not in order:
                order.append(candidate)

        for prov in order:
            inst = registry.get(prov)
            if inst is not None and not inst.is_local and CredentialResolver.has_api_key(prov):
                return prov
        return None

    async def _run_local_team_scout(
        self,
        *,
        user_request: str,
        context_mgr: ContextWindowManager,
        guard: ExecutionBudgetGuard,
        offline_lock: str,
        emit: Callable[[CognitiveThoughtChunk], Any],
        operating_mode: str = "auto",
    ) -> tuple[Optional[str], Optional[Dict[str, Any]]]:
        """Run Stage A scout/analyst pre-analysis before Frontier specialist planning."""
        scout_provider = "ollama"
        if operating_mode == "online" and hasattr(self.model_gateway, "credential_resolver"):
            lead = self._select_frontier_provider(user_request)
            for cand in ("gemini", "grok", "deepseek", "openai", "anthropic"):
                if cand != lead and self.model_gateway.credential_resolver.has_api_key(cand):
                    scout_provider = cand
                    break
        elif hasattr(self.model_gateway, "catalog") and [m for m in self.model_gateway.catalog.list_by_provider("bonsai_local") if getattr(m, "enabled", True)]:
            # Reuse already-loaded 27B bonsai_local server instead of loading Ollama 9B alongside it in VRAM
            scout_provider = "bonsai_local"

        await emit(CognitiveThoughtChunk(
            stage="REASON",
            action_summary=f"Collaborative Stack: {scout_provider} analyst pre-analyzing request before specialist planning",
        ))
        guard.record_model_call(1)
        context_prompt = context_mgr.compile()
        scout_prompt = (
            f"{context_prompt}\n\n"
            f"User Request: {user_request}\n\n"
            "You are the Stage A Analyst working in a collaborative stack with a Lead Specialist model (Stage B).\n"
            "Write a concise bulleted technical brief under 200 words: goal, exact target files/URLs/paths, "
            "suspected bugs or constraints, and concrete tools/commands needed."
        )
        scout_kwargs: Dict[str, Any] = {
            "prompt": scout_prompt,
            "provider": scout_provider,
            "temperature": 0.0,
            "max_tokens": 320,
            "offline_lock": offline_lock,
        }
        if scout_provider == "ollama":
            scout_kwargs["think"] = False
        elif scout_provider in {"sensenova", "bonsai_local"}:
            scout_kwargs["enable_thinking"] = False
        try:
            scout_res = await self.model_gateway.generate(**scout_kwargs)
            scout_text = (scout_res.text if hasattr(scout_res, "text") else str(scout_res)).strip()
            usage = getattr(scout_res, "usage", None)
            if usage and hasattr(usage, "total_tokens") and usage.total_tokens > 0:
                guard.record_tokens(usage.total_tokens)
            elif isinstance(usage, dict) and usage.get("total_tokens", 0) > 0:
                guard.record_tokens(int(usage["total_tokens"]))
            else:
                guard.record_tokens(max(1, (len(scout_prompt) + len(scout_text)) // 4))

            team_info: Dict[str, Any] = {
                "mode": "auto_full_autonomy_team",
                "local_provider": getattr(scout_res, "provider", "ollama"),
                "local_model": getattr(scout_res, "model", ""),
                "local_scout_report": scout_text[:600],
                "frontier_routed": False,
            }
            return scout_text, team_info
        except Exception as exc:
            logger.warning("Local team scout failed; continuing with primary planner: %s", exc)
            return None, {"mode": "auto_full_autonomy_team", "local_scout_error": str(exc), "frontier_routed": False}


    def _check_policy(self, proposal: ActionProposal, context: Dict[str, Any]) -> ApprovalDecision:
        """Perform Stage 5 deterministic policy check."""
        if self.execution_policy is None:
            return ApprovalDecision(decision=PolicyDecision.ALLOW, reason="No policy configured")

        if hasattr(self.execution_policy, "check_tool"):
            return self.execution_policy.check_tool(proposal, context)

        return ApprovalDecision(decision=PolicyDecision.ALLOW)

    async def _execute_tool(
        self,
        proposal: Optional[ActionProposal],
        step_id: str,
        guard: Optional[ExecutionBudgetGuard] = None,
        task_id: Optional[UUID] = None,
        context: Optional[Dict[str, Any]] = None,
    ) -> StepObservation:
        """Perform Stage 6 deterministic tool dispatch."""
        if proposal is None:
            return StepObservation(
                step_id=step_id,
                success=True,
                output="Step completed without tool dispatch",
                duration_seconds=0.0,
            )

        active_guard = guard or ExecutionBudgetGuard(budget=self.budget_config)
        step_timeout = self.budget_config.step_timeout_seconds
        if proposal and proposal.tool_id == "system.run_command":
            if active_guard.time_budget_seconds is not None and active_guard.time_budget_seconds > 0:
                step_timeout = min(1800.0, float(active_guard.time_budget_seconds))
            else:
                step_timeout = 1800.0
        elif proposal and proposal.timeout_seconds is not None and proposal.timeout_seconds > 0:
            step_timeout = min(proposal.timeout_seconds, self.budget_config.step_timeout_seconds)

        if self.tool_executor is not None and self.tool_dispatcher is None:
            from sunday.tools.results import to_step_observation

            ctx_dict = context or {}
            t_id = task_id or uuid4()
            raw_dev = ctx_dict.get("device_id")
            dev_uuid = UUID(str(raw_dev)) if raw_dev else None
            raw_idem = ctx_dict.get("idempotency_key")
            idem_uuid = UUID(str(raw_idem)) if raw_idem else uuid5(t_id, f"{step_id}:{proposal.proposal_hash}")
            raw_appr = ctx_dict.get("approval_id")
            appr_uuid = UUID(str(raw_appr)) if raw_appr else None
            tool_res = await self.tool_executor.execute(
                proposal,
                task_id=t_id,
                step_id=step_id,
                account_id=str(ctx_dict.get("account_id", "default")),
                owner_id=str(ctx_dict.get("owner_id", "default")),
                device_id=dev_uuid,
                operating_mode=str(ctx_dict.get("operating_mode", "local")),
                offline_lock=str(ctx_dict.get("offline_lock", "unlocked")),
                idempotency_key=idem_uuid,
                approval_id=appr_uuid,
                approval_receipt=ctx_dict.get("approval_receipt"),
                timeout_seconds=step_timeout,
                cancellation_event=active_guard.cancellation_event,
                extra_context=ctx_dict,
            )
            return to_step_observation(tool_res)

        if self.tool_dispatcher is not None:
                try:
                    async with active_guard.step_timeout(step_timeout):
                        res = self.tool_dispatcher(proposal)
                        if asyncio.iscoroutine(res):
                            res = await res

                    if isinstance(res, StepObservation):
                        return res
                    elif isinstance(res, dict):
                        return StepObservation(
                            step_id=step_id,
                            success=res.get("success", True),
                            output=res.get("output") or res.get("result"),
                            error=res.get("error"),
                            exit_code=res.get("exit_code", 0 if res.get("success", True) else 1),
                            action=proposal.tool_id,
                        )
                    else:
                        return StepObservation(
                            step_id=step_id,
                            success=True,
                            output=res,
                            action=proposal.tool_id,
                        )
                except (TimeBudgetExceededError, asyncio.TimeoutError, ProviderTimeoutError, asyncio.CancelledError):
                    raise
                except Exception as e:
                    return StepObservation(
                        step_id=step_id,
                        success=False,
                        error=str(e),
                        exit_code=1,
                        action=proposal.tool_id,
                    )

        return StepObservation(
            step_id=step_id,
            success=False,
            error=f"No ToolExecutor or tool_dispatcher configured; cannot execute '{proposal.tool_id}'",
            exit_code=1,
            action=proposal.tool_id,
        )
