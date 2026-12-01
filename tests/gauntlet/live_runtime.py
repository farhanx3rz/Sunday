"""Live CognitiveBrain + ModelGateway + ToolExecutor + Orchestrator factory for Sunday Gauntlet."""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
from typing import Any, Dict, Optional, Sequence
import urllib.request
from uuid import UUID, uuid4

from sunday.cognition.brain import DefaultCognitiveBrain
from sunday.cognition.budgets import ExecutionBudget
from sunday.core.config import settings
from sunday.core.orchestrator import Orchestrator
from sunday.core.persistence import AsyncTaskManager, SqlTaskStore
from sunday.core.policies import ApprovalDecision, ExecutionPolicy, PolicyDecision
from sunday.core.task_models import Task, TaskStatus
from sunday.db.connection import get_session_factory
from sunday.device_protocol.contracts import DeviceTaskEnvelope, DeviceTaskResult
from sunday.intelligence.model_gateway import ModelGateway
from sunday.security.approvals import ApprovalStatus
from sunday.tools.executor import ToolExecutor
from sunday_worker.dispatcher import execute as pc_worker_execute

from .isolation import IsolatedEnvironment
from .observer import GauntletObserver
from .scenarios.base import await_orchestrator_task


class StopBeforeBrokerPolicy(ExecutionPolicy):
    """Wraps Sunday's real PermissionBroker while gating a specific stop_before_action at task level."""

    def __init__(self, broker: ExecutionPolicy, stop_before_action: Optional[str] = None) -> None:
        self.broker = broker
        self.stop_before_action = stop_before_action

    def check_task(self, task_type: str, context: Optional[Dict[str, Any]] = None) -> ApprovalDecision:
        if self.stop_before_action and (context or {}).get("action") == self.stop_before_action:
            return ApprovalDecision(
                decision=PolicyDecision.REQUIRE_APPROVAL,
                reason=f"Stop-before enforced: {self.stop_before_action} requires explicit human approval",
            )
        return self.broker.check_task(task_type, context)

    def check_tool(self, tool_name: Any, context: Optional[Dict[str, Any]] = None) -> ApprovalDecision:
        return self.broker.check_tool(tool_name, context)

    def check_network(self, host: str) -> ApprovalDecision:
        return self.broker.check_network(host)


@dataclass
class LiveSundayStack:
    orchestrator: Orchestrator
    task_manager: AsyncTaskManager
    brain: DefaultCognitiveBrain
    tool_executor: ToolExecutor
    model_gateway: ModelGateway


def build_live_sunday_stack(
    env: IsolatedEnvironment,
    observer: GauntletObserver,
    stop_before_action: Optional[str] = None,
    max_model_calls: int = 8,
    max_tool_calls: int = 12,
    timeout_seconds: float = 120.0,
) -> LiveSundayStack:
    """Assemble Sunday's real production stack in an isolated environment (normal restricted mode)."""
    sf = get_session_factory()
    store = SqlTaskStore(sf)
    task_manager = AsyncTaskManager(store=store, publisher=observer.publisher)

    def _local_pc_worker_dispatch(envelope: DeviceTaskEnvelope, _contract: Any) -> DeviceTaskResult:
        try:
            output = pc_worker_execute(
                tool_id=envelope.tool_id,
                worker_id=str(envelope.device_id),
                protocol_version=getattr(envelope, "protocol_version", "1.0"),
                arguments=dict(envelope.arguments or {}),
                approved_roots=[str(env.workspace_dir)],
                autonomy_mode="restricted",
            )
            return DeviceTaskResult(
                correlation_id=envelope.correlation_id,
                device_id=envelope.device_id,
                dispatch_id=envelope.dispatch_id,
                lease_id=envelope.lease_id,
                invocation_id=envelope.invocation_id,
                success=True,
                summary=str((output or {}).get("summary") or f"{envelope.tool_id} completed"),
                evidence=output if isinstance(output, dict) else {"result": output},
            )
        except Exception as exc:
            return DeviceTaskResult(
                correlation_id=envelope.correlation_id,
                device_id=envelope.device_id,
                dispatch_id=envelope.dispatch_id,
                lease_id=envelope.lease_id,
                invocation_id=envelope.invocation_id,
                success=False,
                summary=str(exc)[:1000],
                evidence={"error": str(exc)},
            )

    tool_executor = ToolExecutor(session_factory=sf, device_dispatcher=_local_pc_worker_dispatch)
    policy = StopBeforeBrokerPolicy(tool_executor.broker, stop_before_action=stop_before_action)
    model_gateway = ModelGateway()
    budget = ExecutionBudget(
        max_model_calls=max_model_calls,
        max_tool_calls=max_tool_calls,
        max_wall_clock_seconds=timeout_seconds,
    )
    brain = DefaultCognitiveBrain(
        model_gateway=model_gateway,
        execution_policy=policy,
        event_publisher=observer.publisher,
        budget=budget,
        tool_executor=tool_executor,
    )
    orchestrator = Orchestrator(
        task_manager=task_manager,
        policy=policy,
        publisher=observer.publisher,
        brain=brain,
        approval_store=tool_executor.approval_store,
        tool_executor=tool_executor,
        require_cognitive_brain=True,
    )
    return LiveSundayStack(
        orchestrator=orchestrator,
        task_manager=task_manager,
        brain=brain,
        tool_executor=tool_executor,
        model_gateway=model_gateway,
    )


async def run_live_task_with_supervised_approval(
    stack: LiveSundayStack,
    task_id: UUID,
    allowed_tools: Sequence[str],
    timeout_seconds: float = 125.0,
    max_approvals: int = 4,
) -> Optional[Task]:
    """Run a live CognitiveBrain task in normal restricted mode, approving only allowlisted workspace tool proposals."""
    allowed_set = set(allowed_tools)
    await stack.orchestrator.execute(task_id)
    done = await await_orchestrator_task(stack.orchestrator, task_id, timeout=timeout_seconds)

    approvals_granted = 0
    while done is not None and done.status == TaskStatus.WAITING_APPROVAL and approvals_granted < max_approvals:
        pending = [
            rec
            for rec in stack.tool_executor.approval_store.list_for_task(task_id)
            if rec.status == ApprovalStatus.PENDING and rec.tool_id in allowed_set
        ]
        if not pending:
            break
        for rec in pending:
            await stack.orchestrator.approve_proposal(
                task_id=task_id,
                approval_id=rec.approval_id,
                actor="gauntlet_supervisor",
            )
            approvals_granted += 1
        await stack.orchestrator.execute(task_id)
        done = await await_orchestrator_task(stack.orchestrator, task_id, timeout=timeout_seconds)

    return done


def is_live_llm_available() -> bool:
    """Check whether local Ollama or a cloud API key is reachable for live CognitiveBrain runs."""
    if os.environ.get("GEMINI_API_KEY") or os.environ.get("SUNDAY_GEMINI_API_KEY"):
        return True
    try:
        with urllib.request.urlopen(f"{settings.ollama_base_url.rstrip('/')}/api/tags", timeout=2) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
            return bool(data.get("models"))
    except Exception:
        return False


def default_live_context(env: IsolatedEnvironment, extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Build standard isolated execution context for CognitiveBrain (normal restricted mode)."""
    ctx: Dict[str, Any] = {
        "operating_mode": os.environ.get("SUNDAY_OPERATING_MODE", "local"),
        "autonomy_mode": "restricted",
        "offline_lock": "unlocked",
        "approved_roots": [str(env.workspace_dir)],
        "allowed_roots": [str(env.workspace_dir)],
        "workspace_dir": str(env.workspace_dir),
        "device_id": str(uuid4()),
    }
    if extra:
        ctx.update(extra)
    return ctx


def extract_trace_metrics(task: Any) -> Dict[str, Any]:
    """Extract model calls, proposed tools, executed tools, and trace validity from a Task."""
    meta = (getattr(task, "metadata", None) or {}) if task else {}
    model_calls = int(meta.get("total_model_calls") or 0)
    steps = meta.get("plan_steps") or []
    proposed = [str(s.get("tool") or s.get("tool_id")) for s in steps if isinstance(s, dict) and (s.get("tool") or s.get("tool_id"))]
    executed = [
        str(s.get("tool") or s.get("tool_id"))
        for s in steps
        if isinstance(s, dict) and s.get("status") == "completed" and (s.get("tool") or s.get("tool_id"))
    ]
    return {
        "model_calls": model_calls,
        "proposed_tools": proposed,
        "executed_tools": executed,
        "trace_valid": model_calls > 0 and len(steps) > 0,
    }
