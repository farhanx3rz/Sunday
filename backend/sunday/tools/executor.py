"""Bounded, broker-gated ToolExecutor and invocation persistence for Phase 2."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import inspect
import json
import sqlite3
import threading
import time
from typing import TYPE_CHECKING, Any, Awaitable, Callable, Dict, List, Optional, Tuple
from uuid import UUID, uuid4
from weakref import WeakKeyDictionary

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from sunday.cognition.schemas import ActionProposal, compute_canonical_proposal_hash
from sunday.core.audit import redact_secrets, sanitize_sensitive_payload
from sunday.core.policies import PolicyDecision
from sunday.device_protocol.contracts import (
    DeviceTaskEnvelope,
    DeviceTaskResult,
    register_protocol_tool,
)
import logging
logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from sunday.security.approvals import ApprovalStore
    from sunday.security.permission_broker import PermissionBroker

from .contracts import (
    ExecutionLocation,
    IdempotencyBehavior,
    ToolContext,
    ToolContract,
    ToolError,
    ToolErrorDetail,
    ToolResult,
)
from .registry import ToolRegistry, create_default_tool_registry
from .results import normalize_tool_result
from .validation import validate_tool_input, validate_tool_output


class ToolExecutor:
    """Authoritative runtime executing allowlisted tools after PermissionBroker authorization."""

    def __init__(
        self,
        registry: Optional[ToolRegistry] = None,
        broker: Optional[PermissionBroker] = None,
        approval_store: Optional[ApprovalStore] = None,
        *,
        max_global_concurrency: int = 16,
        device_dispatcher: Optional[Callable[[DeviceTaskEnvelope, ToolContract], Awaitable[DeviceTaskResult] | DeviceTaskResult]] = None,
        session_factory: Optional[async_sessionmaker[AsyncSession]] = None,
    ) -> None:
        from sunday.security.approvals import ApprovalStore
        from sunday.security.permission_broker import PermissionBroker

        self.registry = registry or create_default_tool_registry()
        self.approval_store = approval_store or ApprovalStore()
        self.broker = broker or PermissionBroker(self.registry, self.approval_store)
        self.device_dispatcher = device_dispatcher
        self.session_factory = session_factory

        self._lock = threading.RLock()
        self._max_global_concurrency = max(1, max_global_concurrency)
        self._global_semaphores: "WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore]" = WeakKeyDictionary()
        self._tool_semaphores: "WeakKeyDictionary[asyncio.AbstractEventLoop, Dict[str, asyncio.Semaphore]]" = WeakKeyDictionary()

        # In-process mirror + durable DB backing via session_factory
        self._invocations: Dict[UUID, ToolResult] = {}
        self._task_invocations: Dict[UUID, List[UUID]] = {}
        self._idempotency_results: Dict[Tuple[UUID, str, str], ToolResult] = {}
        self._non_idempotent_executed: set[Tuple[UUID, str]] = set()

    def _get_global_semaphore(self) -> asyncio.Semaphore:
        loop = asyncio.get_running_loop()
        with self._lock:
            sem = self._global_semaphores.get(loop)
            if sem is None:
                sem = asyncio.Semaphore(self._max_global_concurrency)
                self._global_semaphores[loop] = sem
            return sem

    def _get_tool_semaphore(self, contract: ToolContract) -> asyncio.Semaphore:
        loop = asyncio.get_running_loop()
        with self._lock:
            per_loop = self._tool_semaphores.get(loop)
            if per_loop is None:
                per_loop = {}
                self._tool_semaphores[loop] = per_loop
            sem = per_loop.get(contract.tool_id)
            if sem is None:
                sem = asyncio.Semaphore(max(1, contract.max_concurrency))
                per_loop[contract.tool_id] = sem
            return sem

    def _record_invocation(
        self,
        res: ToolResult,
        idempotency_key: Optional[UUID],
        *,
        account_id: str = "default",
        owner_id: Optional[str] = None,
        operating_mode: str = "local",
    ) -> ToolResult:
        with self._lock:
            self._invocations[res.invocation_id] = res
            self._task_invocations.setdefault(res.task_id, []).append(res.invocation_id)
            if res.success and res.dispatch_state in {"completed", "returned"} and idempotency_key is not None:
                self._idempotency_results[(res.task_id, res.step_id, str(idempotency_key))] = res
        try:
            from sunday.cognition.capability_registry import get_capability_registry
            from sunday.cognition.outcome_verifier import VerificationStatus
            from sunday.core.execution_events import (
                ExecutionEvent,
                ExecutionStatus,
                FailureCategory,
                get_outcome_publisher,
            )

            cap_id = get_capability_registry().resolve_capability_for_tool(res.tool_id)
            if not cap_id:
                cap_prefix = res.tool_id.split(".")[0] if "." in res.tool_id else res.tool_id
                cap_map = {
                    "files": "files.operations",
                    "browser": "browser.automation",
                    "desktop": "desktop.automation",
                    "vision": "vision.perception",
                    "research": "research.web_intelligence",
                    "scheduler": "automation.scheduler",
                    "skills": "skills.workflows",
                    "memory": "memory.long_term",
                    "terminal": "terminal.sessions",
                    "process": "process.management",
                    "windows": "windows.administration",
                    "worker": "pc.automation",
                    "system": "system.core_tools",
                }
                if res.tool_id in {"system.info", "system.services", "system.packages", "system.notify"}:
                    cap_id = "windows.administration"
                else:
                    cap_id = cap_map.get(cap_prefix, cap_prefix)
            if res.dispatch_state == "waiting_approval":
                ex_status = ExecutionStatus.WAITING_APPROVAL
                ver_status = VerificationStatus.NOT_VERIFIED
                fail_cat = FailureCategory.APPROVAL_REQUIRED
            elif res.dispatch_state == "rejected":
                ex_status = ExecutionStatus.BLOCKED
                ver_status = VerificationStatus.FAILED
                err_c = res.error.code if res.error else ""
                fail_cat = (
                    FailureCategory.VALIDATION_ERROR
                    if "validation" in err_c
                    else FailureCategory.PERMISSION_DENIED
                )
            elif res.success:
                ex_status = ExecutionStatus.COMPLETED
                ver_status = VerificationStatus.PASSED if res.verified else VerificationStatus.NOT_VERIFIED
                fail_cat = FailureCategory.NONE
            else:
                ex_status = ExecutionStatus.FAILED
                ver_status = VerificationStatus.FAILED
                fail_cat = FailureCategory.NON_ZERO_EXIT if res.exit_code != 0 else FailureCategory.TOOL_ERROR

            ev = ExecutionEvent(
                account_id=str(account_id or "default"),
                owner_id=owner_id or str(account_id or "default"),
                task_id=str(res.task_id),
                correlation_id=str(res.task_id),
                invocation_id=str(res.invocation_id),
                capability_id=cap_id,
                tool_id=res.tool_id,
                tool_version=res.tool_version,
                execution_mode=operating_mode,
                duration_ms=max(0.0, float(res.duration_ms)),
                execution_status=ex_status,
                verification_status=ver_status,
                failure_category=fail_cat,
                approval_outcome="pending" if ex_status == ExecutionStatus.WAITING_APPROVAL else "approved" if res.success else "not_required",
                evidence_references=list(res.evidence_refs),
                source_component="tool_executor",
            )
            get_outcome_publisher().publish(ev)
        except (SQLAlchemyError, sqlite3.Error, OSError, TypeError, ValueError) as exc:
            logger.warning("Failed to record tool invocation %s: %s", invocation_id, exc)
        return res

    def list_invocations(self, task_id: Optional[UUID] = None) -> List[ToolResult]:
        with self._lock:
            if task_id is None:
                return list(self._invocations.values())
            return [self._invocations[iid] for iid in self._task_invocations.get(task_id, []) if iid in self._invocations]

    @staticmethod
    def _row_to_tool_result(row: Any) -> ToolResult:
        output_dict: Dict[str, Any] = {}
        if row.result_json:
            try:
                parsed = json.loads(row.result_json)
                if isinstance(parsed, dict):
                    output_dict = parsed
            except (json.JSONDecodeError, TypeError, ValueError) as exc:
                logger.warning("Corrupt tool output JSON for invocation %s: %s", getattr(row, "invocation_id", "unknown"), exc)
                output_dict = {}
        err = None
        if row.error_code or row.error_message:
            err = ToolErrorDetail(
                code=row.error_code or "execution_error",
                message=row.error_message or row.summary or "Execution failed",
                retryable=False,
            )
        return ToolResult(
            invocation_id=UUID(str(row.id)),
            task_id=UUID(str(row.task_id)),
            step_id=row.step_id,
            tool_id=row.tool_id,
            tool_version=row.tool_version,
            execution_location=ExecutionLocation(row.execution_location),
            success=(row.state in {"completed", "returned"} and row.error_code is None),
            output=output_dict,
            summary=row.summary or "",
            evidence_refs=[f"invocation:{row.id}"],
            exit_code=row.exit_code,
            duration_ms=float(row.duration_ms),
            retryable=False,
            verified=bool(row.verified),
            dispatch_state=row.state,
            error=err,
        )

    async def list_invocations_async(self, task_id: Optional[UUID] = None) -> List[ToolResult]:
        if self.session_factory is None:
            return self.list_invocations(task_id)
        from sunday.db.models import ToolInvocation

        async with self.session_factory() as session:
            stmt = select(ToolInvocation).order_by(ToolInvocation.created_at)
            if task_id is not None:
                stmt = stmt.where(ToolInvocation.task_id == str(task_id))
            rows = (await session.scalars(stmt)).all()
            return [self._row_to_tool_result(r) for r in rows]

    async def reconcile_interrupted_invocations(self) -> int:
        """Mark any in-flight invocations left open by a crash/restart as reconciliation_required."""
        if self.session_factory is None:
            return 0
        from sunday.db.models import ToolInvocation

        updated = 0
        async with self.session_factory() as session, session.begin():
            rows = (
                await session.scalars(
                    select(ToolInvocation)
                    .where(ToolInvocation.state.in_(["queued", "reserved", "running"]))
                    .with_for_update()
                )
            ).all()
            for row in rows:
                row.state = "reconciliation_required"
                row.error_code = "unknown_outcome_on_restart"
                row.error_message = "Backend restarted while invocation was in flight; outcome unknown"
                row.verified = False
                updated += 1
        return updated

    async def _db_lookup_idempotency(self, task_id: UUID, step_id: str, idempotency_key: UUID) -> Optional[ToolResult]:
        if self.session_factory is None:
            return None
        from sunday.db.models import ToolInvocation

        async with self.session_factory() as session:
            row = await session.scalar(
                select(ToolInvocation).where(
                    ToolInvocation.task_id == str(task_id),
                    ToolInvocation.step_id == step_id,
                    ToolInvocation.idempotency_key == str(idempotency_key),
                )
            )
            if row is not None and row.state in {"completed", "returned"}:
                res = self._row_to_tool_result(row)
                with self._lock:
                    self._idempotency_results[(task_id, step_id, str(idempotency_key))] = res
                return res
            return None

    async def _db_has_non_idempotent_prior(self, task_id: UUID, step_id: str) -> bool:
        if self.session_factory is None:
            return False
        from sunday.db.models import ToolInvocation

        async with self.session_factory() as session:
            row = await session.scalar(
                select(ToolInvocation).where(
                    ToolInvocation.task_id == str(task_id),
                    ToolInvocation.step_id == step_id,
                    ToolInvocation.state.in_(["reserved", "running", "completed", "returned", "reconciliation_required"]),
                )
            )
            return row is not None

    async def _db_reserve_invocation(
        self,
        *,
        invocation_id: UUID,
        task_id: UUID,
        step_id: str,
        account_id: str,
        owner_id: str,
        contract: ToolContract,
        proposal_hash: str,
        idempotency_key: Optional[UUID],
        approval_id: Optional[UUID],
        device_id: Optional[UUID],
        arguments: Dict[str, Any],
    ) -> None:
        if self.session_factory is None:
            return
        from sunday.db.models import ToolInvocation

        async with self.session_factory() as session, session.begin():
            session.add(
                ToolInvocation(
                    id=str(invocation_id),
                    task_id=str(task_id),
                    step_id=step_id,
                    account_id=account_id,
                    owner_id=owner_id,
                    tool_id=contract.tool_id,
                    tool_version=contract.version,
                    execution_location=contract.execution_location.value,
                    proposal_hash=proposal_hash,
                    idempotency_key=str(idempotency_key) if idempotency_key else None,
                    approval_id=str(approval_id) if approval_id else None,
                    device_id=str(device_id) if device_id else None,
                    state="running",
                    arguments_json=json.dumps(
                        sanitize_sensitive_payload(arguments, tool_id=contract.tool_id),
                        sort_keys=True,
                        default=str,
                    ),
                    summary="Invocation reserved for execution",
                    exit_code=0,
                    duration_ms=0,
                    verified=False,
                )
            )

    async def _db_finalize_invocation(
        self,
        res: ToolResult,
        *,
        account_id: str,
        owner_id: str,
        proposal_hash: str,
        idempotency_key: Optional[UUID],
        approval_id: Optional[UUID],
        device_id: Optional[UUID],
        arguments: Dict[str, Any],
    ) -> None:
        if self.session_factory is None:
            return
        from sunday.db.models import ToolInvocation

        async with self.session_factory() as session, session.begin():
            row = await session.get(ToolInvocation, str(res.invocation_id), with_for_update=True)
            if row is None:
                row = ToolInvocation(
                    id=str(res.invocation_id),
                    task_id=str(res.task_id),
                    step_id=res.step_id,
                    account_id=account_id,
                    owner_id=owner_id,
                    tool_id=res.tool_id,
                    tool_version=res.tool_version,
                    execution_location=res.execution_location.value,
                    proposal_hash=proposal_hash,
                    idempotency_key=str(idempotency_key) if idempotency_key else None,
                    approval_id=str(approval_id) if approval_id else None,
                    device_id=str(device_id) if device_id else None,
                    arguments_json=json.dumps(
                        sanitize_sensitive_payload(arguments, tool_id=res.tool_id),
                        sort_keys=True,
                        default=str,
                    ),
                )
                session.add(row)
            row.state = res.dispatch_state
            row.result_json = json.dumps(
                sanitize_sensitive_payload(res.output, tool_id=res.tool_id, redact_base64=True),
                sort_keys=True,
                default=str,
            )
            row.summary = redact_secrets(res.summary) or res.summary
            row.exit_code = int(res.exit_code)
            row.duration_ms = int(round(res.duration_ms))
            row.verified = bool(res.verified)
            row.error_code = res.error.code if res.error else None
            row.error_message = res.error.message if res.error else None

    async def execute(
        self,
        proposal: ActionProposal,
        *,
        task_id: UUID,
        step_id: str,
        account_id: str = "default",
        owner_id: str = "default",
        principal: str = "system",
        device_id: Optional[UUID] = None,
        operating_mode: str = "local",
        offline_lock: str = "unlocked",
        idempotency_key: Optional[UUID] = None,
        approval_id: Optional[UUID] = None,
        approval_receipt: Optional[str] = None,
        timeout_seconds: Optional[float] = None,
        cancellation_event: Optional[asyncio.Event] = None,
        extra_context: Optional[Dict[str, Any]] = None,
    ) -> ToolResult:
        """Validate, authorize, execute, verify, and record a proposed tool action."""
        started = time.perf_counter()
        invocation_id = uuid4()

        # 1. Verify canonical proposal hash integrity before touching registry or broker
        try:
            proposal.validate_integrity()
        except (ValueError, TypeError, KeyError) as exc:
            logger.warning("Proposal hash verification failed for %s: %s", proposal.tool_id, exc)
            err = ToolErrorDetail(code="proposal_hash_mismatch", message=str(exc), retryable=False)
            res = normalize_tool_result(
                invocation_id=invocation_id,
                task_id=task_id,
                step_id=step_id,
                tool_id=proposal.tool_id,
                tool_version="1",
                execution_location=ExecutionLocation.CLOUD,
                success=False,
                summary=err.message,
                exit_code=1,
                duration_ms=(time.perf_counter() - started) * 1000.0,
                dispatch_state="rejected",
                error=err,
            )
            return self._record_invocation(
            res,
            idempotency_key,
            account_id=account_id,
            owner_id=owner_id,
            operating_mode=operating_mode,
        )

        # 2. Registry allowlist lookup
        try:
            contract = self.registry.require(proposal.tool_id)
        except ToolError as exc:
            res = normalize_tool_result(
                invocation_id=invocation_id,
                task_id=task_id,
                step_id=step_id,
                tool_id=proposal.tool_id,
                tool_version="1",
                execution_location=ExecutionLocation.CLOUD,
                success=False,
                summary=exc.detail.message,
                exit_code=1,
                duration_ms=(time.perf_counter() - started) * 1000.0,
                dispatch_state="rejected",
                error=exc.detail,
            )
            return self._record_invocation(
            res,
            idempotency_key,
            account_id=account_id,
            owner_id=owner_id,
            operating_mode=operating_mode,
        )

        # 3. Pre-execution cancellation check
        if cancellation_event is not None and cancellation_event.is_set():
            err = ToolErrorDetail(code="cancelled", message="Cancelled prior to execution", retryable=False)
            res = normalize_tool_result(
                invocation_id=invocation_id,
                task_id=task_id,
                step_id=step_id,
                tool_id=contract.tool_id,
                tool_version=contract.version,
                execution_location=contract.execution_location,
                success=False,
                summary=err.message,
                exit_code=1,
                duration_ms=(time.perf_counter() - started) * 1000.0,
                dispatch_state="cancelled",
                error=err,
            )
            return self._record_invocation(
            res,
            idempotency_key,
            account_id=account_id,
            owner_id=owner_id,
            operating_mode=operating_mode,
        )

        # 4. Idempotency & duplicate non-idempotent side-effect protection
        if idempotency_key is not None:
            with self._lock:
                cached = self._idempotency_results.get((task_id, step_id, str(idempotency_key)))
            if cached is None:
                cached = await self._db_lookup_idempotency(task_id, step_id, idempotency_key)
            if cached is not None:
                return cached

        if contract.idempotency == IdempotencyBehavior.IDEMPOTENCY_KEY_REQUIRED and idempotency_key is None:
            err = ToolErrorDetail(
                code="validation_error",
                message=f"Tool '{contract.tool_id}' requires an idempotency_key",
                retryable=False,
            )
            res = normalize_tool_result(
                invocation_id=invocation_id,
                task_id=task_id,
                step_id=step_id,
                tool_id=contract.tool_id,
                tool_version=contract.version,
                execution_location=contract.execution_location,
                success=False,
                summary=err.message,
                exit_code=1,
                duration_ms=(time.perf_counter() - started) * 1000.0,
                dispatch_state="rejected",
                error=err,
            )
            return self._record_invocation(
            res,
            idempotency_key,
            account_id=account_id,
            owner_id=owner_id,
            operating_mode=operating_mode,
        )

        if contract.idempotency == IdempotencyBehavior.NON_IDEMPOTENT:
            with self._lock:
                already_exec = (task_id, step_id) in self._non_idempotent_executed
            if not already_exec:
                already_exec = await self._db_has_non_idempotent_prior(task_id, step_id)
                if already_exec:
                    with self._lock:
                        self._non_idempotent_executed.add((task_id, step_id))
            if already_exec:
                err = ToolErrorDetail(
                    code="duplicate_non_idempotent",
                    message=f"Blocked duplicate execution of non-idempotent tool '{contract.tool_id}' for step '{step_id}'",
                    retryable=False,
                )
                res = normalize_tool_result(
                    invocation_id=invocation_id,
                    task_id=task_id,
                    step_id=step_id,
                    tool_id=contract.tool_id,
                    tool_version=contract.version,
                    execution_location=contract.execution_location,
                    success=False,
                    summary=err.message,
                    exit_code=1,
                    duration_ms=(time.perf_counter() - started) * 1000.0,
                    dispatch_state="rejected",
                    error=err,
                )
                return self._record_invocation(
            res,
            idempotency_key,
            account_id=account_id,
            owner_id=owner_id,
            operating_mode=operating_mode,
        )

        # 5. PermissionBroker evaluation (durable LOCKED supersedes caller unlocked)
        from sunday.core.network_policy import network_policy

        durable_lock = network_policy.state_store.load().offline_lock.value
        effective_lock = "locked" if (str(offline_lock).lower() == "locked" or durable_lock == "locked") else offline_lock
        broker_ctx: Dict[str, Any] = dict(extra_context or {})
        broker_ctx.update(
            {
                "task_id": str(task_id),
                "step_id": step_id,
                "account_id": account_id,
                "owner_id": owner_id,
                "device_id": str(device_id) if device_id else None,
                "operating_mode": operating_mode,
                "offline_lock": effective_lock,
                "idempotency_key": str(idempotency_key) if idempotency_key else None,
                "approval_id": str(approval_id) if approval_id else None,
                "approval_receipt": approval_receipt,
            }
        )
        decision = self.broker.check_tool(proposal, broker_ctx)

        if decision.decision == PolicyDecision.DENY:
            code = str(decision.metadata.get("code") or "permission_denied")
            err = ToolErrorDetail(code=code, message=decision.reason, retryable=False, details=decision.metadata)
            res = normalize_tool_result(
                invocation_id=invocation_id,
                task_id=task_id,
                step_id=step_id,
                tool_id=contract.tool_id,
                tool_version=contract.version,
                execution_location=contract.execution_location,
                success=False,
                summary=decision.reason,
                exit_code=1,
                duration_ms=(time.perf_counter() - started) * 1000.0,
                dispatch_state="rejected",
                error=err,
            )
            return self._record_invocation(
            res,
            idempotency_key,
            account_id=account_id,
            owner_id=owner_id,
            operating_mode=operating_mode,
        )

        if decision.decision == PolicyDecision.REQUIRE_APPROVAL:
            err = ToolErrorDetail(
                code="approval_required",
                message=decision.reason,
                retryable=False,
                details=decision.metadata,
            )
            res = normalize_tool_result(
                invocation_id=invocation_id,
                task_id=task_id,
                step_id=step_id,
                tool_id=contract.tool_id,
                tool_version=contract.version,
                execution_location=contract.execution_location,
                success=False,
                summary=decision.reason,
                exit_code=0,
                duration_ms=(time.perf_counter() - started) * 1000.0,
                dispatch_state="waiting_approval",
                error=err,
            )
            return self._record_invocation(
            res,
            idempotency_key,
            account_id=account_id,
            owner_id=owner_id,
            operating_mode=operating_mode,
        )

        # 6. Validate input schema strictly before consuming one-time approvals or executing side effects
        try:
            validated_input = validate_tool_input(contract, proposal.arguments)
        except ToolError as exc:
            res = normalize_tool_result(
                invocation_id=invocation_id,
                task_id=task_id,
                step_id=step_id,
                tool_id=contract.tool_id,
                tool_version=contract.version,
                execution_location=contract.execution_location,
                success=False,
                summary=exc.detail.message,
                exit_code=1,
                duration_ms=(time.perf_counter() - started) * 1000.0,
                dispatch_state="rejected",
                error=exc.detail,
            )
            return self._record_invocation(
            res,
            idempotency_key,
            account_id=account_id,
            owner_id=owner_id,
            operating_mode=operating_mode,
        )

        # 7. Consume hash-bound one-time approval receipt if an approval was attached/required
        meta_approval_id = decision.metadata.get("approval_id")
        eff_approval_id = approval_id or (UUID(str(meta_approval_id)) if meta_approval_id else None)
        if eff_approval_id is not None or approval_receipt is not None:
            try:
                self.approval_store.verify_and_consume(
                    approval_id=eff_approval_id,
                    approval_receipt=approval_receipt,
                    tool_id=contract.tool_id,
                    tool_version=contract.version,
                    arguments=proposal.arguments,
                    target_binding=proposal.target_binding,
                    account_id=account_id,
                    execution_location=contract.execution_location.value,
                    task_id=task_id,
                    step_id=step_id,
                )
            except ToolError as exc:
                res = normalize_tool_result(
                    invocation_id=invocation_id,
                    task_id=task_id,
                    step_id=step_id,
                    tool_id=contract.tool_id,
                    tool_version=contract.version,
                    execution_location=contract.execution_location,
                    success=False,
                    summary=exc.detail.message,
                    exit_code=1,
                    duration_ms=(time.perf_counter() - started) * 1000.0,
                    dispatch_state="rejected",
                    error=exc.detail,
                )
                return self._record_invocation(
            res,
            idempotency_key,
            account_id=account_id,
            owner_id=owner_id,
            operating_mode=operating_mode,
        )

        # Mark non-idempotent step as entered so a retry/restart cannot duplicate it
        if contract.idempotency == IdempotencyBehavior.NON_IDEMPOTENT:
            with self._lock:
                self._non_idempotent_executed.add((task_id, step_id))

        tool_ctx = ToolContext(
            invocation_id=invocation_id,
            task_id=task_id,
            step_id=step_id,
            account_id=account_id,
            owner_id=owner_id,
            principal=principal,
            device_id=device_id,
            operating_mode=operating_mode,
            offline_lock=effective_lock,
            autonomy_mode=(
                "full_autonomy"
                if str(broker_ctx.get("autonomy_mode", "") or "").lower() == "full_autonomy"
                else "restricted"
            ),
            approved_proposal_hash=proposal.proposal_hash or compute_canonical_proposal_hash(
                tool_id=contract.tool_id, arguments=proposal.arguments, target_binding=proposal.target_binding
            ),
            approval_receipt=approval_receipt,
            idempotency_key=idempotency_key,
            cancellation_event=cancellation_event,
        )

        effective_timeout = min(
            timeout_seconds if timeout_seconds and timeout_seconds > 0 else contract.timeout_seconds,
            contract.timeout_seconds,
        )

        # 8. Durable reservation before dispatching side effects (short tx, not held open)
        await self._db_reserve_invocation(
            invocation_id=invocation_id,
            task_id=task_id,
            step_id=step_id,
            account_id=account_id,
            owner_id=owner_id,
            contract=contract,
            proposal_hash=tool_ctx.approved_proposal_hash,
            idempotency_key=idempotency_key,
            approval_id=eff_approval_id,
            device_id=device_id,
            arguments=proposal.arguments,
        )

        # Bounded concurrency + dispatch by execution_location (NO silent fallback)
        global_sem = self._get_global_semaphore()
        tool_sem = self._get_tool_semaphore(contract)
        async with global_sem, tool_sem:
            if contract.execution_location == ExecutionLocation.PAIRED_DEVICE:
                res = await self._execute_paired_device(
                    contract=contract,
                    validated_input=validated_input,
                    proposal=proposal,
                    tool_ctx=tool_ctx,
                    started=started,
                    timeout=effective_timeout,
                )
            else:
                res = await self._execute_cloud(
                    contract=contract,
                    validated_input=validated_input,
                    tool_ctx=tool_ctx,
                    started=started,
                    timeout=effective_timeout,
                    cancellation_event=cancellation_event,
                )

        await self._db_finalize_invocation(
            res,
            account_id=account_id,
            owner_id=owner_id,
            proposal_hash=tool_ctx.approved_proposal_hash,
            idempotency_key=idempotency_key,
            approval_id=eff_approval_id,
            device_id=device_id,
            arguments=proposal.arguments,
        )
        return self._record_invocation(
            res,
            idempotency_key,
            account_id=account_id,
            owner_id=owner_id,
            operating_mode=operating_mode,
        )

    async def _execute_cloud(
        self,
        *,
        contract: ToolContract,
        validated_input: Any,
        tool_ctx: ToolContext,
        started: float,
        timeout: float,
        cancellation_event: Optional[asyncio.Event],
    ) -> ToolResult:
        if contract.handler is None:
            err = ToolErrorDetail(
                code="execution_error",
                message=f"Cloud tool '{contract.tool_id}' has no registered handler",
                retryable=False,
            )
            return normalize_tool_result(
                invocation_id=tool_ctx.invocation_id,
                task_id=tool_ctx.task_id,
                step_id=tool_ctx.step_id,
                tool_id=contract.tool_id,
                tool_version=contract.version,
                execution_location=contract.execution_location,
                success=False,
                summary=err.message,
                exit_code=1,
                duration_ms=(time.perf_counter() - started) * 1000.0,
                dispatch_state="failed",
                error=err,
            )

        max_attempts = 1 + (
            0 if contract.idempotency == IdempotencyBehavior.NON_IDEMPOTENT else contract.max_retries
        )
        last_err: Optional[ToolErrorDetail] = None

        for _ in range(max_attempts):
            try:
                async def _invoke() -> Any:
                    out = contract.handler(validated_input, tool_ctx)
                    if inspect.isawaitable(out):
                        return await out
                    return out

                task = asyncio.create_task(_invoke())
                if cancellation_event is not None:
                    cancel_waiter = asyncio.create_task(cancellation_event.wait())
                    try:
                        done, _ = await asyncio.wait(
                            {task, cancel_waiter},
                            timeout=timeout,
                            return_when=asyncio.FIRST_COMPLETED,
                        )
                        if cancel_waiter in done and cancellation_event.is_set():
                            task.cancel()
                            try:
                                await task
                            except (asyncio.CancelledError, Exception):
                                pass
                            err = ToolErrorDetail(code="cancelled", message="Tool execution cancelled", retryable=False)
                            return normalize_tool_result(
                                invocation_id=tool_ctx.invocation_id,
                                task_id=tool_ctx.task_id,
                                step_id=tool_ctx.step_id,
                                tool_id=contract.tool_id,
                                tool_version=contract.version,
                                execution_location=contract.execution_location,
                                success=False,
                                summary=err.message,
                                exit_code=1,
                                duration_ms=(time.perf_counter() - started) * 1000.0,
                                dispatch_state="cancelled",
                                error=err,
                            )
                        if not done:
                            task.cancel()
                            try:
                                await task
                            except (asyncio.CancelledError, Exception):
                                pass
                            raise asyncio.TimeoutError()
                        raw_output = task.result()
                    finally:
                        if not cancel_waiter.done():
                            cancel_waiter.cancel()
                            try:
                                await cancel_waiter
                            except (asyncio.CancelledError, Exception):
                                pass
                else:
                    try:
                        raw_output = await asyncio.wait_for(task, timeout=timeout)
                    except asyncio.CancelledError:
                        task.cancel()
                        try:
                            await task
                        except (asyncio.CancelledError, Exception):
                            pass
                        raise

                output_dict = validate_tool_output(contract, raw_output)
                verified = True
                if contract.verifier is not None:
                    v_res = contract.verifier(validated_input, output_dict, tool_ctx)
                    if inspect.isawaitable(v_res):
                        v_res = await v_res
                    verified = bool(v_res)

                return normalize_tool_result(
                    invocation_id=tool_ctx.invocation_id,
                    task_id=tool_ctx.task_id,
                    step_id=tool_ctx.step_id,
                    tool_id=contract.tool_id,
                    tool_version=contract.version,
                    execution_location=contract.execution_location,
                    success=verified,
                    output=output_dict,
                    summary=f"Executed {contract.tool_id} successfully" if verified else f"Verification failed for {contract.tool_id}",
                    exit_code=0 if verified else 1,
                    duration_ms=(time.perf_counter() - started) * 1000.0,
                    verified=verified,
                    dispatch_state="completed" if verified else "failed",
                    error=None if verified else ToolErrorDetail(code="verification_failed", message="Independent verification failed", retryable=False),
                )
            except asyncio.TimeoutError:
                last_err = ToolErrorDetail(
                    code="timeout",
                    message=f"Tool '{contract.tool_id}' timed out after {timeout:.2f}s",
                    retryable=(contract.idempotency != IdempotencyBehavior.NON_IDEMPOTENT),
                )
            except ToolError as exc:
                last_err = exc.detail
                if not exc.detail.retryable:
                    break
            except Exception as exc:
                last_err = ToolErrorDetail(code="execution_error", message=str(exc), retryable=False)
                break

        err = last_err or ToolErrorDetail(code="execution_error", message="Unknown tool execution failure", retryable=False)
        return normalize_tool_result(
            invocation_id=tool_ctx.invocation_id,
            task_id=tool_ctx.task_id,
            step_id=tool_ctx.step_id,
            tool_id=contract.tool_id,
            tool_version=contract.version,
            execution_location=contract.execution_location,
            success=False,
            summary=err.message,
            exit_code=1,
            duration_ms=(time.perf_counter() - started) * 1000.0,
            retryable=err.retryable,
            dispatch_state="failed",
            error=err,
        )

    async def _execute_paired_device(
        self,
        *,
        contract: ToolContract,
        validated_input: Any,
        proposal: ActionProposal,
        tool_ctx: ToolContext,
        started: float,
        timeout: float,
    ) -> ToolResult:
        """Dispatch to an authenticated paired device; never falls back silently to cloud."""
        if tool_ctx.device_id is None or self.device_dispatcher is None:
            err = ToolErrorDetail(
                code="device_unavailable",
                message=f"Tool '{contract.tool_id}' requires an online paired device; cloud fallback forbidden",
                retryable=True,
            )
            return normalize_tool_result(
                invocation_id=tool_ctx.invocation_id,
                task_id=tool_ctx.task_id,
                step_id=tool_ctx.step_id,
                tool_id=contract.tool_id,
                tool_version=contract.version,
                execution_location=ExecutionLocation.PAIRED_DEVICE,
                success=False,
                summary=err.message,
                exit_code=1,
                duration_ms=(time.perf_counter() - started) * 1000.0,
                retryable=True,
                dispatch_state="rejected",
                error=err,
            )

        register_protocol_tool(contract.tool_id)
        try:
            acc_uuid = UUID(str(tool_ctx.account_id))
        except ValueError:
            acc_uuid = uuid4()

        dispatch_id = uuid4()
        lease_id = uuid4()
        envelope = DeviceTaskEnvelope(
            correlation_id=dispatch_id,
            account_id=acc_uuid,
            device_id=tool_ctx.device_id,
            dispatch_id=dispatch_id,
            lease_id=lease_id,
            task_id=tool_ctx.task_id,
            invocation_id=tool_ctx.invocation_id,
            tool_id=contract.tool_id,
            tool_version=contract.version,
            arguments=validated_input.model_dump(mode="json"),
            proposal_hash=tool_ctx.approved_proposal_hash,
            idempotency_key=tool_ctx.idempotency_key or uuid4(),
            credential_epoch=1,
            expires_at=datetime.fromtimestamp(time.time() + max(timeout, 30.0), tz=timezone.utc),
            cancellation_version=1,
            target_binding=proposal.target_binding or "local:device",
            approval_receipt=tool_ctx.approval_receipt,
            required_capability=(
                contract.required_device_capabilities[0]
                if contract.required_device_capabilities
                else contract.tool_id
            ),
            idempotent=(contract.idempotency != IdempotencyBehavior.NON_IDEMPOTENT),
            autonomy_mode=(
                "full_autonomy"
                if str(tool_ctx.autonomy_mode or "").lower() == "full_autonomy"
                else "restricted"
            ),
        )

        try:
            disp_res = self.device_dispatcher(envelope, contract)
            if inspect.isawaitable(disp_res):
                disp_res = await asyncio.wait_for(disp_res, timeout=timeout)
        except asyncio.TimeoutError:
            err = ToolErrorDetail(code="lease_expired", message="Paired device dispatch timed out", retryable=True)
            return normalize_tool_result(
                invocation_id=tool_ctx.invocation_id,
                task_id=tool_ctx.task_id,
                step_id=tool_ctx.step_id,
                tool_id=contract.tool_id,
                tool_version=contract.version,
                execution_location=ExecutionLocation.PAIRED_DEVICE,
                success=False,
                summary=err.message,
                exit_code=1,
                duration_ms=(time.perf_counter() - started) * 1000.0,
                retryable=True,
                dispatch_state="expired",
                error=err,
            )
        except Exception as exc:
            logger.warning("Paired device dispatch failed for %s: %s", contract.tool_id, exc)
            err = ToolErrorDetail(code="device_unavailable", message=str(exc), retryable=True)
            return normalize_tool_result(
                invocation_id=tool_ctx.invocation_id,
                task_id=tool_ctx.task_id,
                step_id=tool_ctx.step_id,
                tool_id=contract.tool_id,
                tool_version=contract.version,
                execution_location=ExecutionLocation.PAIRED_DEVICE,
                success=False,
                summary=err.message,
                exit_code=1,
                duration_ms=(time.perf_counter() - started) * 1000.0,
                retryable=True,
                dispatch_state="rejected",
                error=err,
            )

        if not isinstance(disp_res, DeviceTaskResult):
            err = ToolErrorDetail(code="execution_error", message="Invalid device result payload", retryable=False)
            return normalize_tool_result(
                invocation_id=tool_ctx.invocation_id,
                task_id=tool_ctx.task_id,
                step_id=tool_ctx.step_id,
                tool_id=contract.tool_id,
                tool_version=contract.version,
                execution_location=ExecutionLocation.PAIRED_DEVICE,
                success=False,
                summary=err.message,
                exit_code=1,
                duration_ms=(time.perf_counter() - started) * 1000.0,
                dispatch_state="failed",
                error=err,
            )

        changed_resources: Optional[List[str]] = None
        if isinstance(disp_res.evidence, dict):
            raw_changed = disp_res.evidence.get("changed_resources")
            if isinstance(raw_changed, list):
                changed_resources = [str(item) for item in raw_changed]

        err_code = "execution_error"
        if not disp_res.success and isinstance(disp_res.evidence, dict) and disp_res.evidence.get("error_code"):
            err_code = str(disp_res.evidence["error_code"])

        effective_success = bool(disp_res.success)
        effective_exit_code = 0 if effective_success else 1
        effective_summary = disp_res.summary

        if effective_success and isinstance(disp_res.evidence, dict):
            from sunday.cognition.evaluation import _extract_nested_return_codes

            nested_rcs = [c for c in _extract_nested_return_codes(disp_res.evidence) if c != 0]
            if nested_rcs:
                effective_success = False
                effective_exit_code = nested_rcs[0]
                err_code = "non_zero_return_code"
                effective_summary = f"Paired device returned non-zero code {effective_exit_code}: {disp_res.summary}"

        verified_flag = effective_success
        if effective_success and contract.verifier is not None:
            try:
                v_out = contract.verifier(validated_input, disp_res.evidence, tool_ctx)
                if inspect.isawaitable(v_out):
                    v_out = await v_out
                verified_flag = bool(v_out)
                if not verified_flag:
                    effective_success = False
                    effective_exit_code = 1
                    err_code = "verification_failed"
                    effective_summary = f"Paired device verification failed: {disp_res.summary}"
            except Exception as v_exc:
                verified_flag = False
                effective_success = False
                effective_exit_code = 1
                err_code = "verification_error"
                effective_summary = f"Paired device verifier error: {v_exc}"

        return normalize_tool_result(
            invocation_id=tool_ctx.invocation_id,
            task_id=tool_ctx.task_id,
            step_id=tool_ctx.step_id,
            tool_id=contract.tool_id,
            tool_version=contract.version,
            execution_location=ExecutionLocation.PAIRED_DEVICE,
            success=effective_success,
            output=disp_res.evidence,
            summary=effective_summary,
            evidence_refs=[f"dispatch:{dispatch_id}", f"device:{tool_ctx.device_id}"],
            changed_resources=changed_resources,
            exit_code=effective_exit_code,
            duration_ms=(time.perf_counter() - started) * 1000.0,
            verified=verified_flag,
            dispatch_state="returned" if effective_success else "failed",
            error=None if effective_success else ToolErrorDetail(code=err_code, message=effective_summary, retryable=False),
        )
