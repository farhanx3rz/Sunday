"""Central authority responsible for task lifecycle.

PLAN → AUTHORIZE → EXECUTE → OBSERVE → VERIFY → PERSIST

Sunday Core owns orchestration. This responsibility is never delegated
to an external agent framework.
"""

from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional, Union
from uuid import UUID, uuid4

from sunday.core.audit import redact_secrets, sanitize_sensitive_payload

from .events import EventPublisher, EventType
from .planner import DeterministicPlanner, Plan, Planner, PlanStep as PlannerStep
from .policies import ApprovalDecision, ExecutionPolicy, PolicyDecision
from .persistence import AsyncTaskManager, InMemoryTaskStore, TaskStore, can_safely_resume_action
from .task_models import Task, TaskCreate, TaskStatus, TaskType
from .worker import Worker
import logging
import re
logger = logging.getLogger(__name__)

_POWER_COMMAND_RE = re.compile(
    r"\b(?:shut\s*down|shutdown|shuttdown|power\s*off|restart|reboot|hibernate)\b",
    re.IGNORECASE,
)

if TYPE_CHECKING:
    from sunday.cognition.brain import CognitiveBrain
    from sunday.cognition.schemas import CognitiveResult


class Orchestrator:
    """Sunday's central orchestration authority."""

    def __init__(
        self,
        task_manager: Optional[AsyncTaskManager] = None,
        planner: Optional[Planner] = None,
        policy: Optional[ExecutionPolicy] = None,
        worker: Optional[Worker] = None,
        publisher: Optional[EventPublisher] = None,
        execution_handler: Optional[Callable[[UUID], Any]] = None,
        store: Optional[TaskStore] = None,
        brain: Optional["CognitiveBrain"] = None,
        approval_store: Optional[Any] = None,
        tool_executor: Optional[Any] = None,
        require_cognitive_brain: bool = False,
    ) -> None:
        self.publisher = publisher or EventPublisher()
        self.store = store or InMemoryTaskStore()
        self.task_manager = task_manager or AsyncTaskManager(
            store=self.store, publisher=self.publisher
        )
        self.planner = planner or DeterministicPlanner()
        self.policy = policy
        self.worker = worker or Worker(task_manager=self.task_manager, publisher=self.publisher)
        self._execution_handler = execution_handler
        self.brain = brain
        self.approval_store = approval_store
        self.tool_executor = tool_executor
        self.require_cognitive_brain = require_cognitive_brain
        if self.brain is not None and getattr(self.brain, "event_publisher", None) is None:
            try:
                self.brain.event_publisher = self.publisher
            except (AttributeError, TypeError):
                pass
        self._plans: Dict[UUID, Plan] = {}
        self.session_id: str = str(uuid4())
        self.session_started_at: datetime = datetime.now(timezone.utc)

    async def initialize(self) -> None:
        """Initialize the orchestrator and restore task state.

        Recovery policy:
        - QUEUED tasks (never started): remain queued, safe to retry.
        - WAITING_APPROVAL tasks: remain WAITING_APPROVAL.
        - Terminal tasks (COMPLETED, FAILED, CANCELLED): remain unchanged.
        - RUNNING/VERIFYING tasks (may have had external side effects):
          moved to INTERRUPTED. They require human review or explicit resume.
          Blindly retrying risks duplicate/non-idempotent external actions.
        - Marks all restored tasks in-memory with metadata["prior_session"] = True.
        - Restores persisted plans into self._plans.
        """
        await self.task_manager.restore()
        if self.tool_executor is not None and hasattr(self.tool_executor, "reconcile_interrupted_invocations"):
            await self.tool_executor.reconcile_interrupted_invocations()
        tasks = await self.task_manager.list()
        for task in tasks:
            if task.status in {TaskStatus.RUNNING, TaskStatus.VERIFYING}:
                # Cannot safely auto-retry: may have had external side effects.
                await self.task_manager.update_status(task.id, TaskStatus.INTERRUPTED)
            if isinstance(getattr(task, "metadata", None), dict):
                task.metadata["prior_session"] = True

            # Restore plan from task metadata if present
            plan_data = task.metadata.get("plan")
            plan_steps = task.metadata.get("plan_steps") or task.metadata.get("steps")
            if plan_data and isinstance(plan_data, dict):
                steps = [
                    PlannerStep(
                        id=str(s.get("id") or s.get("step_id") or i),
                        description=s.get("description", ""),
                        tool=s.get("tool") or s.get("tool_name"),
                        depends_on=s.get("depends_on", []),
                        status=s.get("status", "pending"),
                        result=s.get("result"),
                        error=s.get("error"),
                    )
                    for i, s in enumerate(plan_data.get("steps", []))
                ]
                self._plans[task.id] = Plan(
                    task_id=task.id,
                    goal=plan_data.get("goal", task.user_request),
                    steps=steps,
                )
            elif plan_steps and isinstance(plan_steps, list):
                steps = [
                    PlannerStep(
                        id=str(s.get("step_id") or s.get("id") or i) if isinstance(s, dict) else str(getattr(s, "step_id", getattr(s, "id", i))),
                        description=s.get("description", "") if isinstance(s, dict) else getattr(s, "description", ""),
                        tool=s.get("tool") or s.get("tool_name") if isinstance(s, dict) else getattr(s, "tool", None),
                        depends_on=s.get("depends_on", []) if isinstance(s, dict) else getattr(s, "depends_on", []),
                        status=s.get("status", "pending") if isinstance(s, dict) else str(getattr(s, "status", "pending")),
                        result=s.get("result") if isinstance(s, dict) else getattr(s, "result", None),
                        error=s.get("error") if isinstance(s, dict) else getattr(s, "error", None),
                    )
                    for i, s in enumerate(plan_steps)
                ]
                self._plans[task.id] = Plan(
                    task_id=task.id,
                    goal=task.user_request,
                    steps=steps,
                )

    async def submit(self, task_create: TaskCreate) -> Task:
        """Create and plan a new task. PLAN → AUTHORIZE → QUEUED."""
        task = await self.task_manager.create(task_create)
        task.metadata["session_id"] = self.session_id
        task.metadata["prior_session"] = False

        plan = self.planner.create_plan(task.id, task_create.user_request, task_create.metadata)
        self._plans[task.id] = plan
        plan_dict = plan.to_dict()
        task.metadata.setdefault("plan", plan_dict)
        task.metadata.setdefault("plan_steps", plan_dict.get("steps", []))

        decision: ApprovalDecision
        if self.policy is not None:
            decision = self.policy.check_task(task_create.task_type, task_create.metadata)
        else:
            decision = ApprovalDecision(decision=PolicyDecision.ALLOW)

        if decision.decision == PolicyDecision.DENY:
            await self.task_manager.update_status(task.id, TaskStatus.FAILED)
            self.publisher.emit(
                EventType.TASK_FAILED,
                task_id=task.id,
                payload={"reason": decision.reason},
            )
            return task

        if decision.decision == PolicyDecision.REQUIRE_APPROVAL:
            await self.task_manager.update_status(task.id, TaskStatus.WAITING_APPROVAL)
            self.publisher.emit(
                EventType.TASK_APPROVAL_REQUESTED,
                task_id=task.id,
                payload={"reason": decision.reason},
            )
            return task

        await self.task_manager.update_status(task.id, TaskStatus.QUEUED)
        return task

    async def approve(self, task_id: UUID) -> Task:
        """Move a waiting-approval task to queued."""
        task = await self.task_manager.get(task_id)
        if task is None:
            raise KeyError(f"Task {task_id} not found")
        if task.status != TaskStatus.WAITING_APPROVAL:
            raise ValueError(f"Task {task_id} is not awaiting approval")
        await self.task_manager.update_status(task_id, TaskStatus.QUEUED)
        return task

    async def execute(self, task_id: UUID) -> bool:
        """Execute a queued task. EXECUTE → OBSERVE → VERIFY → PERSIST."""
        task = await self.task_manager.get(task_id)
        if task is None:
            return False
        if task.status != TaskStatus.QUEUED:
            return False

        if self._execution_handler is not None:
            handler = self._execution_handler
        elif self.brain is not None:
            handler = self._cognitive_execution_handler
        elif self.require_cognitive_brain:
            await self.task_manager.update(task_id, {"error": "CognitiveBrain is required for production execution"})
            await self.task_manager.update_status(task_id, TaskStatus.FAILED)
            return False
        else:
            handler = self._default_handler

        return await self.worker.execute(task_id, handler)

    async def _cognitive_execution_handler(self, task_id: UUID) -> None:
        """Cognitive execution seam handler.

        Invokes CognitiveBrain, checkpoints plan execution, and translates recommendations
        into authoritative TaskStatus transitions owned solely by Sunday Core.
        """
        task = await self.task_manager.get(task_id)
        if task is None:
            raise KeyError(f"Task {task_id} not found")

        # Build execution context from task metadata
        context = dict(task.metadata) if task.metadata else {}
        if "account_id" not in context and hasattr(task, "account_id"):
            context["account_id"] = getattr(task, "account_id")
        if "owner_id" not in context and hasattr(task, "owner_id"):
            context["owner_id"] = getattr(task, "owner_id")

        if getattr(self.brain, "event_publisher", None) is None:
            try:
                self.brain.event_publisher = self.publisher
            except (AttributeError, TypeError):
                pass

        # Execute cognitive reasoning cycle
        result = await self.brain.process_task(
            task_id=task.id,
            user_request=task.user_request,
            context=context,
        )

        raw_rec = (
            getattr(result, "final_status_recommendation", "")
            or getattr(result, "status_recommendation", "")
            or ""
        ).strip().lower()
        from sunday.cognition.schemas import TaskRecommendation

        try:
            rec_enum: Optional[TaskRecommendation] = TaskRecommendation(raw_rec)
        except ValueError:
            rec_enum = None
        rec = rec_enum.value if rec_enum is not None else "invalid"

        # Checkpoint plan steps and execution evidence into metadata
        updated_metadata = dict(task.metadata or {})
        steps_executed = getattr(result, "steps_executed", None)
        if steps_executed:
            raw_steps = [
                s.model_dump(mode="json") if hasattr(s, "model_dump") else (s.to_dict() if hasattr(s, "to_dict") else s)
                for s in steps_executed
            ]
            updated_metadata["plan_steps"] = sanitize_sensitive_payload(raw_steps, redact_base64=True)
        verification_evidence = getattr(result, "verification_evidence", None)
        if verification_evidence:
            updated_metadata["verification_evidence"] = sanitize_sensitive_payload(
                verification_evidence,
                redact_base64=(rec != "waiting_approval"),
            )
        if getattr(result, "total_tokens_used", None) is not None:
            updated_metadata["total_tokens_used"] = int(updated_metadata.get("total_tokens_used") or 0) + int(result.total_tokens_used)
        if getattr(result, "total_model_calls", None) is not None:
            updated_metadata["total_model_calls"] = int(updated_metadata.get("total_model_calls") or 0) + int(result.total_model_calls)
        if getattr(result, "replan_attempts", None) is not None:
            updated_metadata["replan_attempts"] = int(updated_metadata.get("replan_attempts") or 0) + int(result.replan_attempts)
        if getattr(result, "execution_time_seconds", None) is not None:
            updated_metadata["execution_time_seconds"] = round(
                float(updated_metadata.get("execution_time_seconds") or 0.0) + float(result.execution_time_seconds),
                4,
            )

        summary = redact_secrets(getattr(result, "summary", "") or "") or ""

        if not steps_executed and rec == "completed":
            if isinstance(verification_evidence, dict) and verification_evidence.get("plan_parse_failed"):
                rec = "failed"
            elif isinstance(verification_evidence, dict) and verification_evidence.get("fast_path") is True:
                updated_metadata["plan_steps"] = []
            else:
                existing_steps = updated_metadata.get("plan_steps") or []
                is_unexecuted_placeholder = bool(existing_steps) and all(
                    isinstance(s, dict)
                    and str(s.get("tool") or "").strip().lower() in {"analyze", "execute", "verify", ""}
                    and str(s.get("status") or "pending").strip().lower() == "pending"
                    for s in existing_steps
                )
                if is_unexecuted_placeholder and self.tool_executor is not None:
                    rec = "failed"
                    if not summary:
                        summary = (
                            "No executable plan steps were run; "
                            "refusing to mark unexecuted placeholder plan as completed."
                        )

        if rec == "completed":
            # Sole authority lifecycle: RUNNING -> VERIFYING -> COMPLETED
            await self.task_manager.update(task_id, {"result": summary, "metadata": updated_metadata})
            await self.task_manager.update_status(task_id, TaskStatus.VERIFYING)
            await self.task_manager.update_status(task_id, TaskStatus.COMPLETED)
        elif rec == "failed":
            err_msg = summary or "Cognitive cycle failed"
            await self.task_manager.update(task_id, {"error": err_msg, "result": summary, "metadata": updated_metadata})
            await self.task_manager.update_status(task_id, TaskStatus.FAILED)
        elif rec == "waiting_approval":
            await self.task_manager.update(task_id, {"result": summary, "metadata": updated_metadata})
            await self.task_manager.update_status(task_id, TaskStatus.WAITING_APPROVAL)
        elif rec == "interrupted":
            await self.task_manager.update(task_id, {"result": summary, "metadata": updated_metadata})
            await self.task_manager.update_status(task_id, TaskStatus.INTERRUPTED)
        elif rec == "cancelled":
            await self.task_manager.update(task_id, {"cancelled": True, "result": summary, "metadata": updated_metadata})
            await self.task_manager.update_status(task_id, TaskStatus.CANCELLED)
        else:
            # Fail closed on unknown, empty, or malformed cognitive recommendations
            updated_metadata["invalid_recommendation"] = raw_rec
            err_msg = f"Invalid cognitive recommendation: {raw_rec!r}"
            await self.task_manager.update(task_id, {"error": err_msg, "result": summary, "metadata": updated_metadata})
            await self.task_manager.update_status(task_id, TaskStatus.FAILED)

        # Authoritative server-side canonical execution event + episodic memory outcome recording
        try:
            from sunday.cognition.capability_registry import get_capability_registry
            from sunday.cognition.outcome_verifier import VerificationStatus
            from sunday.core.execution_events import (
                ExecutionEvent,
                ExecutionStatus,
                FailureCategory,
                get_outcome_publisher,
            )

            ov_raw = verification_evidence.get("outcome_verification") if isinstance(verification_evidence, dict) else None
            ver_status_str = str(ov_raw.get("status") or "").lower() if isinstance(ov_raw, dict) else ""
            if ver_status_str in {"passed", "failed", "not_verified"}:
                ver_status = VerificationStatus(ver_status_str)
            elif isinstance(ov_raw, dict) and ov_raw.get("passed") is False:
                ver_status = VerificationStatus.FAILED
            else:
                ver_status = VerificationStatus.NOT_VERIFIED

            exec_status_map = {
                "completed": ExecutionStatus.COMPLETED,
                "failed": ExecutionStatus.FAILED,
                "waiting_approval": ExecutionStatus.WAITING_APPROVAL,
                "interrupted": ExecutionStatus.INTERRUPTED,
                "cancelled": ExecutionStatus.CANCELLED,
            }
            exec_status = exec_status_map.get(rec, ExecutionStatus.FAILED)
            fail_cat = FailureCategory.NONE
            if rec == "invalid":
                fail_cat = FailureCategory.INVALID_RECOMMENDATION
            elif exec_status == ExecutionStatus.CANCELLED:
                fail_cat = FailureCategory.CANCELLED
            elif exec_status == ExecutionStatus.INTERRUPTED:
                fail_cat = FailureCategory.INTERRUPTED
            elif ver_status == VerificationStatus.FAILED:
                fail_cat = FailureCategory.VERIFICATION_FAILED
            elif exec_status == ExecutionStatus.FAILED:
                fail_cat = FailureCategory.TOOL_ERROR

            cap_reg = get_capability_registry()
            tools_used = [
                str(getattr(s, "tool", None) or (getattr(getattr(s, "proposed_action", None), "tool_id", None) or "")).strip()
                for s in (steps_executed or [])
            ]
            tools_used = [t for t in tools_used if t]
            resolved_caps = [
                cid for cid in (cap_reg.resolve_capability_for_tool(t) for t in tools_used) if cid
            ]
            primary_cap = resolved_caps[0] if resolved_caps else "reasoning.cognitive_brain"

            ev_refs: List[str] = []
            if isinstance(ov_raw, dict):
                for f_item in (ov_raw.get("failures") or [])[:3]:
                    ev_refs.append(str(f_item)[:200])
            for unc in (getattr(result, "unresolved_uncertainties", None) or [])[:2]:
                ev_refs.append(str(unc)[:200])

            acc_for_ev = str(context.get("account_id") or getattr(task, "account_id", None) or "default")
            own_for_ev = str(context.get("owner_id") or getattr(task, "owner_id", None) or acc_for_ev)
            dur_ms = float(getattr(result, "execution_time_seconds", 0.0) or 0.0) * 1000.0
            ev = ExecutionEvent(
                account_id=acc_for_ev,
                owner_id=own_for_ev,
                task_id=str(task_id),
                correlation_id=str(updated_metadata.get("correlation_id") or task_id),
                capability_id=primary_cap,
                tool_id=tools_used[0] if tools_used else None,
                execution_mode=str(context.get("operating_mode") or "local"),
                duration_ms=max(0.0, dur_ms),
                execution_status=exec_status,
                verification_status=ver_status,
                failure_category=fail_cat,
                retry_count=int(getattr(result, "replan_attempts", 0) or 0),
                approval_outcome="pending" if exec_status == ExecutionStatus.WAITING_APPROVAL else "not_required",
                evidence_references=ev_refs,
                source_component="orchestrator.cognitive_handler",
            )

            conf_raw = verification_evidence.get("confidence_assessment") if isinstance(verification_evidence, dict) else None
            if isinstance(conf_raw, dict) and conf_raw.get("confidence_score") is not None and ver_status != VerificationStatus.NOT_VERIFIED:
                try:
                    from sunday.autonomy.calibration import get_competence_model

                    get_competence_model().ingest_canonical_event(
                        ev,
                        predicted_local_prob=float(conf_raw["confidence_score"]),
                    )
                except Exception as exc:
                    logger.debug("Ignored error in _cognitive_execution_handler: %s", exc)

            get_outcome_publisher().publish(ev)

            if rec in {"completed", "failed"}:
                try:
                    from sunday.cognition.experience_learner import get_experience_learning_store

                    fail_reason = None
                    if rec == "failed":
                        fail_reason = (ev_refs[0] if ev_refs else None) or summary[:200]
                    get_experience_learning_store().record_task_reflection(
                        account_id=acc_for_ev,
                        task_id=str(task_id),
                        user_request=task.user_request,
                        capability_ids=resolved_caps or [primary_cap],
                        tools_used=tools_used,
                        success=(rec == "completed"),
                        verification_status=ver_status.value,
                        failure_reason=fail_reason,
                        replan_count=int(getattr(result, "replan_attempts", 0) or 0),
                        duration_ms=max(0.0, dur_ms),
                    )
                except Exception as exc:
                    logger.debug("Ignored error in _cognitive_execution_handler: %s", exc)
        except Exception as exc:
            logger.debug("Ignored error in _cognitive_execution_handler: %s", exc)

        mem_svc = getattr(self.brain, "memory_service", None)
        if mem_svc is not None and hasattr(mem_svc, "record_task_outcome") and rec in {
            "completed",
            "failed",
            "interrupted",
            "cancelled",
            "invalid",
        }:
            acc_id = str(context.get("account_id") or getattr(task, "account_id", None) or "00000000-0000-4000-8000-000000000001")
            own_id = str(context.get("owner_id") or getattr(task, "owner_id", None) or "00000000-0000-4000-8000-000000000001")
            try:
                await mem_svc.record_task_outcome(
                    account_id=acc_id,
                    owner_id=own_id,
                    task_id=task_id,
                    user_request=task.user_request,
                    summary=summary or f"Task {rec}",
                    success=(rec == "completed"),
                )
            except Exception as exc:
                logger.debug("Ignored error in _cognitive_execution_handler: %s", exc)

    async def _default_handler(self, task_id: UUID) -> None:
        plan = self._plans.get(task_id)
        if plan is None:
            raise RuntimeError(f"No plan found for task {task_id}")

        await self.task_manager.update(task_id, {"status": TaskStatus.VERIFYING})

        for step in plan.steps:
            step.status = "completed"
            step.result = f"Executed {step.description} deterministically"

        plan_dict = plan.to_dict()
        await self.task_manager.update(
            task_id,
            {
                "status": TaskStatus.COMPLETED,
                "metadata": {
                    "plan": plan_dict,
                    "plan_steps": plan_dict.get("steps", []),
                    "execution_mode": "placeholder_unexecuted",
                    "verification_status": "not_verified",
                },
            },
        )

    async def resume_interrupted(self, task_id: UUID, force: bool = False) -> Task:
        """Safely transition an INTERRUPTED task to QUEUED per task recovery policy.

        Ensures:
        1. Task exists and current status is INTERRUPTED.
        2. Safe resumption check: if an interrupted step has side_effect=True,
           ensure it has a verified precondition or idempotency key before re-queuing
           (unless force=True).
        3. Completed steps are preserved.
        4. Transitions status from INTERRUPTED -> QUEUED.
        """
        task = await self.task_manager.get(task_id)
        if task is None:
            raise KeyError(f"Task {task_id} not found")
        if task.status != TaskStatus.INTERRUPTED:
            raise ValueError(f"Task {task_id} is not interrupted (current status: {task.status})")

        # Check non-idempotent steps before resuming
        plan_steps = task.metadata.get("plan_steps") or task.metadata.get("steps") or []
        for step in plan_steps:
            status = step.get("status") if isinstance(step, dict) else getattr(step, "status", None)
            if str(status).lower() not in {"completed", "stepstatus.completed"}:
                # First non-completed step
                action = step.get("proposed_action") if isinstance(step, dict) else getattr(step, "proposed_action", None)
                if action:
                    precondition_verified = (
                        action.get("precondition_verified", False)
                        if isinstance(action, dict)
                        else getattr(action, "precondition_verified", False)
                    )
                    if not precondition_verified and isinstance(step, dict):
                        precondition_verified = step.get("precondition_verified", False)

                    action_to_check = action
                    if isinstance(action, dict):
                        if "idempotency_key" not in action and isinstance(step, dict) and step.get("idempotency_key"):
                            action_to_check = {**action, "idempotency_key": step.get("idempotency_key")}

                    can_resume, reason = can_safely_resume_action(action_to_check, precondition_verified=precondition_verified)
                    if not can_resume and not force:
                        raise ValueError(
                            f"Cannot safely resume task {task_id}: interrupted step contains non-idempotent action "
                            f"with side_effect=True without verified precondition or idempotency key. {reason}"
                        )
                break

        return await self.task_manager.update_status(task_id, TaskStatus.QUEUED)

    async def reconcile_orphaned_tasks(
        self,
        *,
        grace_seconds: float = 15.0,
        max_running_seconds: float = 2700.0,
    ) -> int:
        """Heal DB-ahead-of-memory cache drift and settle orphaned RUNNING/VERIFYING tasks."""
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        reconciled = 0
        tasks = await self.task_manager.list()
        for task in tasks:
            if task.status not in {TaskStatus.RUNNING, TaskStatus.VERIFYING}:
                continue
            worker_running = getattr(getattr(self, "worker", None), "_running", None)
            worker_task = worker_running.get(task.id) if isinstance(worker_running, dict) else None
            if worker_task is not None and not worker_task.done():
                ref_dt = getattr(task, "updated_at", None) or getattr(task, "created_at", None)
                if ref_dt is not None:
                    ref_naive = ref_dt.astimezone(timezone.utc).replace(tzinfo=None) if ref_dt.tzinfo else ref_dt
                    if (now - ref_naive).total_seconds() > max_running_seconds:
                        worker_task.cancel()
                continue

            ref_dt = getattr(task, "updated_at", None) or getattr(task, "created_at", None)
            if ref_dt is not None:
                ref_naive = ref_dt.astimezone(timezone.utc).replace(tzinfo=None) if ref_dt.tzinfo else ref_dt
                if (now - ref_naive).total_seconds() < grace_seconds:
                    continue

            fresh = task
            if hasattr(self.task_manager, "sync_from_store"):
                synced = await self.task_manager.sync_from_store(task.id)
                if synced is not None:
                    fresh = synced
            if fresh.status not in {TaskStatus.RUNNING, TaskStatus.VERIFYING}:
                reconciled += 1
                continue

            try:
                if _POWER_COMMAND_RE.search(fresh.user_request or ""):
                    await self.task_manager.update(
                        fresh.id,
                        {"result": fresh.result or "PC power command dispatched; connection ended as expected."},
                    )
                    if fresh.status == TaskStatus.RUNNING:
                        await self.task_manager.update_status(fresh.id, TaskStatus.VERIFYING)
                    await self.task_manager.update_status(fresh.id, TaskStatus.COMPLETED)
                else:
                    await self.task_manager.update_status(fresh.id, TaskStatus.INTERRUPTED)
                    if isinstance(getattr(fresh, "metadata", None), dict):
                        fresh.metadata["prior_session"] = True
                reconciled += 1
            except Exception as exc:
                logger.debug("Failed to reconcile orphaned task %s: %s", fresh.id, exc)
        return reconciled

    async def cancel(self, task_id: UUID) -> Task:
        await self.worker.cancel(task_id)
        try:
            await self.task_manager.update(task_id, {"cancelled": True})
        except Exception as exc:
            logger.debug("Ignored error in cancel: %s", exc)
        try:
            return await self.task_manager.cancel(task_id)
        except ValueError:
            if hasattr(self.task_manager, "sync_from_store"):
                fresh = await self.task_manager.sync_from_store(task_id)
                if fresh is not None and fresh.status in {
                    TaskStatus.COMPLETED,
                    TaskStatus.FAILED,
                    TaskStatus.CANCELLED,
                }:
                    return fresh
            raise

    async def pause(self, task_id: UUID) -> Task:
        return await self.task_manager.pause(task_id)

    async def resume(self, task_id: UUID) -> Task:
        return await self.task_manager.resume(task_id)

    async def get(self, task_id: UUID) -> Optional[Task]:
        return await self.task_manager.get(task_id)

    async def list(self):
        return await self.task_manager.list()

    async def delete(self, task_id: UUID) -> bool:
        self._plans.pop(task_id, None)
        if hasattr(self.task_manager, "delete"):
            res = self.task_manager.delete(task_id)
            if hasattr(res, "__await__"):
                return bool(await res)
            return bool(res)
        with self.task_manager._lock:  # type: ignore[attr-defined]
            return self.task_manager._tasks.pop(task_id, None) is not None  # type: ignore[attr-defined]

    async def delete_many(self, task_ids: List[UUID]) -> int:
        for tid in task_ids:
            self._plans.pop(tid, None)
        if hasattr(self.task_manager, "delete_many"):
            res = self.task_manager.delete_many(task_ids)
            if hasattr(res, "__await__"):
                return int(await res)
            return int(res)
        deleted = 0
        for tid in task_ids:
            if await self.delete(tid):
                deleted += 1
        return deleted

    def get_plan(self, task_id: UUID) -> Optional[Plan]:
        return self._plans.get(task_id)

    async def approve_proposal(
        self,
        task_id: UUID,
        approval_id: UUID,
        *,
        actor: str = "operator",
        client_id: str = "api",
    ) -> tuple[Task, Any]:
        """Approve a exact hash-bound proposal and enqueue task resume."""
        task = await self.task_manager.get(task_id)
        if task is None:
            raise KeyError(f"Task {task_id} not found")
        if self.approval_store is None:
            raise RuntimeError("ApprovalStore is not configured on Orchestrator")

        rec = self.approval_store.approve(approval_id, task_id=task_id, actor=actor, client_id=client_id)
        meta = dict(task.metadata or {})
        meta["approval_id"] = str(rec.approval_id)
        meta["approval_receipt"] = rec.approval_receipt
        meta["approved_proposal_hash"] = rec.proposal_hash
        meta["approved_bound_hash"] = rec.bound_hash
        await self.task_manager.update(task_id, {"metadata": meta})
        if task.status == TaskStatus.WAITING_APPROVAL:
            task = await self.task_manager.update_status(task_id, TaskStatus.QUEUED)
        self.publisher.emit(
            EventType.TASK_PROGRESS,
            task_id=task_id,
            payload={
                "approval_id": str(rec.approval_id),
                "status": rec.status.value,
                "approved_by": actor,
                "client_id": client_id,
            },
            source="sunday.core.orchestrator",
        )
        return task, rec

    async def reject_proposal(
        self,
        task_id: UUID,
        approval_id: UUID,
        *,
        actor: str = "operator",
        reason: str = "Rejected by operator",
        replan: bool = False,
    ) -> tuple[Task, Any]:
        """Reject a hash-bound proposal and terminate or queue replanning without mutating prior proposal."""
        task = await self.task_manager.get(task_id)
        if task is None:
            raise KeyError(f"Task {task_id} not found")
        if self.approval_store is None:
            raise RuntimeError("ApprovalStore is not configured on Orchestrator")

        rec = self.approval_store.reject(approval_id, task_id=task_id, actor=actor, reason=reason)
        if task.status == TaskStatus.WAITING_APPROVAL:
            if replan:
                task = await self.task_manager.update_status(task_id, TaskStatus.QUEUED)
            else:
                await self.task_manager.update(task_id, {"error": f"Proposal rejected: {reason}"})
                task = await self.task_manager.update_status(task_id, TaskStatus.FAILED)
        return task, rec

    @property
    def running_count(self) -> int:
        return self.worker.running_count
