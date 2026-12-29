"""Tests for Adaptive 9-Stage Reasoning Cycle and CognitiveBrain implementation."""

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4
import pytest

from sunday.cognition.brain import DefaultCognitiveBrain
from sunday.cognition.budgets import ExecutionBudget
from sunday.cognition.cycle import FusedPlanningOutput, FusedStep
from sunday.cognition.errors import PrivateCoTLeakageError
from sunday.cognition.schemas import (
    ActionProposal,
    CognitiveThoughtChunk,
    StepObservation,
    StepStatus,
)
from sunday.core.policies import ApprovalDecision, ExecutionPolicy, PolicyDecision
from sunday.intelligence.model_gateway import GenerationResult, ModelGateway


class MockModelGateway:
    """Mock ModelGateway returning structured JSON strings."""

    def __init__(self, response_text: str = ""):
        self.response_text = response_text
        self.call_count = 0

    async def generate(self, prompt: str, **kwargs) -> GenerationResult:
        self.call_count += 1
        return GenerationResult(
            text=self.response_text,
            model="mock_model",
            provider="mock_provider",
            usage={"total_tokens": 50},
            id=str(uuid4()),
        )


class MockPolicy(ExecutionPolicy):
    def __init__(self, default_decision=PolicyDecision.ALLOW):
        self.default_decision = default_decision
        self.tool_rules = {}

    def set_tool_decision(self, tool_name, decision, reason="", requires_approval=False):
        self.tool_rules[tool_name] = ApprovalDecision(
            decision=decision,
            reason=reason,
            requires_approval=requires_approval or (decision == PolicyDecision.REQUIRE_APPROVAL),
        )

    def check_tool(self, tool_name_or_proposal, context=None):
        tool = tool_name_or_proposal
        if hasattr(tool_name_or_proposal, "tool_name"):
            tool = tool_name_or_proposal.tool_name
        elif hasattr(tool_name_or_proposal, "tool_id"):
            tool = tool_name_or_proposal.tool_id
        return self.tool_rules.get(
            tool,
            ApprovalDecision(
                decision=self.default_decision,
                reason=f"Default {self.default_decision.value}",
                requires_approval=(self.default_decision == PolicyDecision.REQUIRE_APPROVAL),
            ),
        )


class TestAdaptiveCycle:
    """Verifies adaptive 9-stage cycle, stage fusion, fast path, and deterministic policy checks."""

    @pytest.mark.asyncio
    async def test_simple_direct_query_fast_path(self):
        fused_json = json.dumps({
            "is_direct_answer": True,
            "direct_answer": "An idempotency key prevents duplicate execution.",
            "goal": "Explain idempotency key",
            "steps": [],
        })
        gateway = MockModelGateway(response_text=fused_json)
        brain = DefaultCognitiveBrain(model_gateway=gateway)

        task_id = uuid4()
        result = await brain.process_task(task_id, "What is an idempotency key?")

        assert result.final_status_recommendation == "completed"
        assert result.summary == "An idempotency key prevents duplicate execution."
        assert result.total_model_calls == 1
        assert len(result.steps_executed) == 0

    @pytest.mark.asyncio
    async def test_complex_multistep_task_with_tools(self):
        fused_json = json.dumps({
            "is_direct_answer": False,
            "goal": "Read and transform data",
            "steps": [
                {
                    "step_id": "1",
                    "description": "Read file data.txt",
                    "tool_id": "fs.read_file",
                    "arguments": {"path": "data.txt"},
                    "depends_on": [],
                    "success_criteria": ["File contents read"],
                },
                {
                    "step_id": "2",
                    "description": "Transform data",
                    "tool_id": "data.transform",
                    "arguments": {"format": "json"},
                    "depends_on": ["1"],
                    "success_criteria": ["Transformed output ready"],
                },
            ],
        })
        gateway = MockModelGateway(response_text=fused_json)
        policy = MockPolicy(PolicyDecision.ALLOW)

        dispatched_tools = []

        async def mock_dispatcher(proposal: ActionProposal) -> StepObservation:
            dispatched_tools.append(proposal.tool_id)
            return StepObservation(
                step_id="step",
                success=True,
                output="Success output",
                action=proposal.tool_id,
                exit_code=0,
            )

        brain = DefaultCognitiveBrain(
            model_gateway=gateway,
            execution_policy=policy,
            tool_dispatcher=mock_dispatcher,
        )

        task_id = uuid4()
        result = await brain.process_task(task_id, "Read data.txt and transform it")

        assert result.final_status_recommendation == "completed"
        assert len(result.steps_executed) == 2
        assert all(step.status == StepStatus.COMPLETED for step in result.steps_executed)
        assert result.total_model_calls == 1
        assert dispatched_tools == ["fs.read_file", "data.transform"]

    @pytest.mark.asyncio
    async def test_policy_veto_rejects_action_and_triggers_replan_or_fail(self):
        fused_json = json.dumps({
            "is_direct_answer": False,
            "goal": "Format hard drive",
            "steps": [
                {
                    "step_id": "1",
                    "description": "Format disk",
                    "tool_id": "system.format_disk",
                    "arguments": {"target": "C:"},
                    "depends_on": [],
                    "success_criteria": ["Disk formatted"],
                }
            ],
        })
        gateway = MockModelGateway(response_text=fused_json)
        policy = MockPolicy()
        policy.set_tool_decision("system.format_disk", PolicyDecision.DENY, reason="Destructive operation prohibited")

        tool_executed = False

        async def mock_dispatcher(proposal: ActionProposal) -> StepObservation:
            nonlocal tool_executed
            tool_executed = True
            return StepObservation(step_id="1", success=True, output="Formatted")

        brain = DefaultCognitiveBrain(
            model_gateway=gateway,
            execution_policy=policy,
            tool_dispatcher=mock_dispatcher,
            budget=ExecutionBudget(max_replans=0),  # Halt immediately on veto
        )

        task_id = uuid4()
        result = await brain.process_task(task_id, "Format the hard drive")

        assert tool_executed is False
        assert result.final_status_recommendation == "failed"
        assert "Destructive operation prohibited" in str(result.unresolved_uncertainties)

    @pytest.mark.asyncio
    async def test_policy_requires_approval_halts_execution(self):
        fused_json = json.dumps({
            "is_direct_answer": False,
            "goal": "Send customer email",
            "steps": [
                {
                    "step_id": "1",
                    "description": "Send email",
                    "tool_id": "net.send_email",
                    "arguments": {"recipient": "customer@example.com"},
                    "depends_on": [],
                    "success_criteria": ["Email delivered"],
                }
            ],
        })
        gateway = MockModelGateway(response_text=fused_json)
        policy = MockPolicy()
        policy.set_tool_decision(
            "net.send_email",
            PolicyDecision.REQUIRE_APPROVAL,
            reason="External communication requires user confirmation",
        )

        tool_executed = False

        async def mock_dispatcher(proposal: ActionProposal) -> StepObservation:
            nonlocal tool_executed
            tool_executed = True
            return StepObservation(step_id="1", success=True)

        brain = DefaultCognitiveBrain(
            model_gateway=gateway,
            execution_policy=policy,
            tool_dispatcher=mock_dispatcher,
        )

        task_id = uuid4()
        result = await brain.process_task(task_id, "Send email to customer")

        assert tool_executed is False
        assert result.final_status_recommendation == "waiting_approval"

    @pytest.mark.asyncio
    async def test_conditional_replan_on_step_failure(self):
        fused_json = json.dumps({
            "is_direct_answer": False,
            "goal": "Deploy app",
            "steps": [
                {
                    "step_id": "1",
                    "description": "Deploy to primary server",
                    "tool_id": "deploy.server",
                    "arguments": {"target": "srv1"},
                    "depends_on": [],
                    "success_criteria": ["Deployment succeeded"],
                }
            ],
        })
        gateway = MockModelGateway(response_text=fused_json)
        policy = MockPolicy(PolicyDecision.ALLOW)

        attempts = 0

        async def mock_dispatcher(proposal: ActionProposal) -> StepObservation:
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                return StepObservation(
                    step_id="1",
                    success=False,
                    error="Server connection refused",
                    exit_code=1,
                    action=proposal.tool_id,
                )
            return StepObservation(
                step_id="2",
                success=True,
                output="Deployment succeeded on alt server",
                exit_code=0,
                action=proposal.tool_id,
            )

        brain = DefaultCognitiveBrain(
            model_gateway=gateway,
            execution_policy=policy,
            tool_dispatcher=mock_dispatcher,
        )

        task_id = uuid4()
        result = await brain.process_task(task_id, "Deploy the app")

        assert attempts == 2
        assert result.replan_attempts == 1
        assert result.final_status_recommendation == "completed"

    @pytest.mark.asyncio
    async def test_cancellation_and_timeout_guards(self):
        fused_json = json.dumps({
            "is_direct_answer": False,
            "goal": "Long running task",
            "steps": [
                {
                    "step_id": "1",
                    "description": "Sleep 10",
                    "tool_id": "sleep",
                    "arguments": {"seconds": 10},
                    "depends_on": [],
                    "success_criteria": ["Done"],
                }
            ],
        })
        gateway = MockModelGateway(response_text=fused_json)
        cancel_evt = asyncio.Event()
        cancel_evt.set()  # Cancelled before start

        brain = DefaultCognitiveBrain(model_gateway=gateway)
        result = await brain.process_task(
            task_id=uuid4(),
            user_request="Long task",
            cancellation_event=cancel_evt,
        )
        assert result.final_status_recommendation == "cancelled"

    @pytest.mark.asyncio
    async def test_no_private_cot_leakage_in_progress_stream(self):
        fused_json = json.dumps({
            "is_direct_answer": True,
            "direct_answer": "Direct answer without CoT",
            "goal": "Query goal",
            "steps": [],
        })
        gateway = MockModelGateway(response_text=fused_json)
        brain = DefaultCognitiveBrain(model_gateway=gateway)

        chunks = []
        async for chunk in brain.stream_reasoning(task_id=uuid4(), user_request="Explain query"):
            chunks.append(chunk)
            assert "private_cot_secret_thought" not in chunk.action_summary
            assert "<think>" not in chunk.action_summary
            assert chunk.stage in ["UNDERSTAND", "RECALL", "REASON", "PLAN", "CHECK_POLICY", "ACT", "OBSERVE", "EVALUATE", "REPLAN", "COMPLETED", "FAILED", "INTERRUPTED"]

        assert len(chunks) >= 2

    def test_document_arg_and_step_template_normalization(self):
        from sunday.cognition.cycle import AdaptiveCycleController, _resolve_step_templates
        from sunday.tools import ToolExecutor, create_default_tool_registry

        class _DummyPolicy:
            pass

        reg = create_default_tool_registry()
        executor = ToolExecutor(registry=reg, broker=_DummyPolicy())
        ctrl = AdaptiveCycleController(tool_executor=executor)

        norm = ctrl._normalize_tool_arguments(
            "files.generate_document",
            {"output_path": "audit.md", "format": "md", "title": "Weekly Check", "paragraph": "All systems operational."},
            "Generate audit.md",
        )
        assert norm["format"] == "markdown"
        assert norm["paragraphs"] == ["All systems operational."]

        completed = {
            "1": {"state": {"session_id": "sess_abc"}},
            "1_alt_1": {"matches": [{"path": "C:/tmp/budget_final_q4.txt"}]},
        }
        resolved_sess = _resolve_step_templates("{{steps.1.session_id}}", completed)
        assert resolved_sess == "sess_abc"
        resolved_file = _resolve_step_templates("{{steps.2.files.0.path}}", {"2": completed["1_alt_1"]})
        assert resolved_file == "C:/tmp/budget_final_q4.txt"
        resolved_alt = _resolve_step_templates("{{steps.1.matches.0.path}}", {"1_alt_1": completed["1_alt_1"]})
        assert resolved_alt == "C:/tmp/budget_final_q4.txt"

    @pytest.mark.asyncio
    async def test_worker_preserves_waiting_approval_status(self):
        from sunday.core.events import EventPublisher
        from sunday.core.task_models import Task, TaskStatus
        from sunday.core.worker import Worker

        class _MemMgr:
            def __init__(self, task: Task):
                self.task = task
                self.publisher = EventPublisher()

            async def get(self, task_id):
                return self.task

            async def update_status(self, task_id, status):
                self.task.status = status
                return self.task

            async def update(self, task_id, fields):
                for k, v in fields.items():
                    setattr(self.task, k, v)
                return self.task

        t = Task(user_request="Delete secret.txt", status=TaskStatus.QUEUED)
        mgr = _MemMgr(t)
        w = Worker(mgr)

        async def _handler(_tid):
            await mgr.update_status(_tid, TaskStatus.WAITING_APPROVAL)

        await w._run(t.id, _handler)
        assert t.status == TaskStatus.WAITING_APPROVAL

    def test_replan_preserves_running_and_rewires_sibling_dependents(self):
        from sunday.cognition.planning import PlanGraph
        from sunday.cognition.replanning import BoundedReplanningEngine
        from sunday.cognition.schemas import PlanStep, StepStatus

        s1 = PlanStep(step_id="1", description="Failed read", tool="files.read_text", status=StepStatus.FAILED, success_criteria=["ok"])
        s2 = PlanStep(step_id="2", description="Concurrent search", tool="files.search", status=StepStatus.RUNNING, success_criteria=["ok"])
        s3 = PlanStep(step_id="3", description="Downstream step", tool="files.read_text", depends_on=["2"], status=StepStatus.PENDING, success_criteria=["ok"])
        graph = PlanGraph([s1, s2, s3])

        eng = BoundedReplanningEngine(max_replans=5)
        alt1 = PlanStep(step_id="1_alt_1", description="Alt search", tool="files.search", status=StepStatus.PENDING, success_criteria=["ok"])
        patched = eng.replan(graph, failed_step_id="1", new_steps=[alt1])
        assert "2" in patched.steps
        assert patched.steps["2"].status == StepStatus.PENDING
        assert "3" in patched.steps
        assert patched.steps["3"].depends_on == ["2"]

        # Simulate sibling step 2 also failing and being replanned
        patched.steps["2"].status = StepStatus.FAILED
        alt2 = PlanStep(step_id="2_alt_1", description="Alt 2", tool="files.search", status=StepStatus.PENDING, success_criteria=["ok"])
        patched2 = eng.replan(patched, failed_step_id="2", new_steps=[alt2])
        assert patched2.steps["3"].depends_on == ["2_alt_1"]

    @pytest.mark.asyncio
    async def test_private_personal_finance_blocks_team_mode_cloud_escalation(self, monkeypatch):
        from sunday.intelligence.credentials import CredentialResolver
        from sunday.intelligence.model_catalog import HealthStatus, ModelCapability, ModelEntry, ModelHealth
        from sunday.intelligence.task_classifier import PrivacyLevel, TaskClassifier

        prompt = (
            "Review my synthetic private documents bank_transactions.csv and monthly_expenses.csv "
            "to get personal administration under control."
        )
        assert TaskClassifier.classify(prompt).privacy_level == PrivacyLevel.PRIVATE

        gw = ModelGateway()
        gw.clear_provider_models("ollama")
        gw.register_model(
            ModelEntry(
                id="ollama:qwen3.5-9b:latest",
                name="qwen3.5-9b:latest",
                provider="ollama",
                capabilities=[
                    ModelCapability.TEXT_GENERATION,
                    ModelCapability.STRUCTURED_OUTPUT,
                    ModelCapability.TOOL_CALLING,
                    ModelCapability.CODE,
                ],
                is_local=True,
                health=ModelHealth.HEALTHY,
                health_status=HealthStatus.AVAILABLE,
            )
        )
        monkeypatch.setattr(CredentialResolver, "has_api_key", classmethod(lambda cls, p: p == "deepseek"))
        gw.sync_deepseek_models("flash")
        gw.preferences.allow_cloud_for_sensitive = False
        gw.preferences.enable_collaborative_stacking = True

        cloud_calls = 0
        local_calls = 0

        async def _fake_local_gen(*args, **kwargs):
            nonlocal local_calls
            local_calls += 1
            return GenerationResult(
                text=json.dumps({
                    "is_direct_answer": True,
                    "direct_answer": "Local privacy-pinned summary complete.",
                    "goal": "Personal admin",
                    "steps": [],
                }),
                model="qwen3.5-9b:latest",
                provider="ollama",
                usage={"total_tokens": 50},
            )

        async def _forbid_cloud(*args, **kwargs):
            nonlocal cloud_calls
            cloud_calls += 1
            raise AssertionError("Cloud model must never be called for PRIVATE prompt")

        monkeypatch.setattr(gw.registry.get("ollama"), "generate", _fake_local_gen)
        monkeypatch.setattr(gw.registry.get("deepseek"), "generate", _forbid_cloud)

        brain = DefaultCognitiveBrain(model_gateway=gw)
        res = await brain.process_task(
            uuid4(),
            prompt,
            context={"operating_mode": "auto", "autonomy_mode": "full_autonomy", "offline_lock": "unlocked"},
        )
        assert res.final_status_recommendation == "completed"
        assert cloud_calls == 0
        assert local_calls == 1
        assert res.verification_evidence["privacy_gate"]["cloud_escalation_blocked"] is True
        assert res.verification_evidence["privacy_gate"]["privacy_level"] == "private"
        assert res.verification_evidence["team_collaboration"]["mode"] == "local_privacy_pinned"

    @pytest.mark.asyncio
    async def test_truncated_plan_json_fails_instead_of_false_completed(self):
        from sunday.core.orchestrator import Orchestrator
        from sunday.core.persistence import AsyncTaskManager, InMemoryTaskStore
        from sunday.core.task_models import TaskCreate, TaskStatus, TaskType
        from sunday.security.approvals import ApprovalStore
        from sunday.security.permission_broker import PermissionBroker
        from sunday.tools import ToolExecutor, create_default_tool_registry

        class _TruncatedPlanGw:
            async def generate(self, prompt: str, **kwargs):
                return GenerationResult(
                    text='{"is_direct_answer": false, "goal": "Write report", "steps": [{"step_id": "1"',
                    model="mock",
                    provider="deepseek",
                    usage={"total_tokens": 1024},
                )

        reg = create_default_tool_registry()
        store = ApprovalStore()
        broker = PermissionBroker(reg, store, auto_approved_tools={"system.run_command"})
        executor = ToolExecutor(registry=reg, broker=broker, approval_store=store)
        brain = DefaultCognitiveBrain(model_gateway=_TruncatedPlanGw(), execution_policy=broker, tool_executor=executor)
        orch = Orchestrator(
            task_manager=AsyncTaskManager(store=InMemoryTaskStore()),
            policy=broker,
            brain=brain,
            approval_store=store,
            tool_executor=executor,
        )
        await orch.initialize()

        task = await orch.submit(
            TaskCreate(
                user_request="Review C:\\work\\expenses.csv and save report to C:\\work\\Report.md",
                task_type=TaskType.DOCUMENT,
                metadata={"operating_mode": "auto", "autonomy_mode": "full_autonomy"},
            )
        )
        await orch.execute(task.id)
        for _ in range(40):
            cur = await orch.get(task.id)
            if cur and cur.status in {TaskStatus.COMPLETED, TaskStatus.FAILED}:
                task = cur
                break
            await asyncio.sleep(0.02)

        assert task.status == TaskStatus.FAILED
        assert task.metadata["verification_evidence"].get("plan_parse_failed") is True

    @pytest.mark.asyncio
    async def test_step_aware_grounded_synthesis_for_md_and_csv_deliverables(self, tmp_path):
        from pathlib import Path
        from sunday.security.approvals import ApprovalStore
        from sunday.security.permission_broker import PermissionBroker
        from sunday.tools import ToolExecutor, create_default_tool_registry
        from sunday.tools.contracts import ExecutionLocation, ToolResult

        src_path = tmp_path / "source.csv"
        report_path = tmp_path / "report.md"
        tracker_path = tmp_path / "tracker.csv"

        reg = create_default_tool_registry()
        store = ApprovalStore()
        broker = PermissionBroker(reg, store, auto_approved_tools={"system.run_command"})
        executor = ToolExecutor(registry=reg, broker=broker, approval_store=store)
        written_files: dict[str, str] = {}

        async def _fake_exec(proposal: ActionProposal, **kwargs):
            proposal.validate_integrity()
            if proposal.tool_id == "files.read_text":
                return ToolResult(
                    invocation_id=uuid4(),
                    task_id=kwargs.get("task_id") or uuid4(),
                    step_id=kwargs.get("step_id") or "1",
                    tool_id=proposal.tool_id,
                    tool_version="1",
                    execution_location=ExecutionLocation.PAIRED_DEVICE,
                    success=True,
                    output={"path": str(src_path), "content": "item,cost\nCloud,20\nGym,49", "size_bytes": 28},
                    summary="Read source.csv",
                )
            if proposal.tool_id == "files.write":
                target = Path(proposal.arguments["path"])
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(proposal.arguments["content"], encoding="utf-8")
                written_files[target.name] = proposal.arguments["content"]
                return ToolResult(
                    invocation_id=uuid4(),
                    task_id=kwargs.get("task_id") or uuid4(),
                    step_id=kwargs.get("step_id") or "2",
                    tool_id=proposal.tool_id,
                    tool_version="1",
                    execution_location=ExecutionLocation.PAIRED_DEVICE,
                    success=True,
                    output={"path": str(target), "verified": True},
                    summary="Wrote file",
                )
            raise AssertionError(f"Unexpected tool {proposal.tool_id}")

        executor.execute = _fake_exec  # type: ignore[method-assign]

        class _SynthGw:
            async def generate(self, prompt: str, **kwargs):
                if "Raw CSV Output:" in prompt:
                    return GenerationResult(
                        text="```csv\nservice,monthly_cost\nCloud,20\nGym,49\n```",
                        model="mock",
                        provider="deepseek",
                        usage={"total_tokens": 30},
                    )
                if "Grounded Markdown Response:" in prompt:
                    return GenerationResult(
                        text="# Audit Summary\n\n- Cloud: $20\n- Gym: $49",
                        model="mock",
                        provider="deepseek",
                        usage={"total_tokens": 30},
                    )
                return GenerationResult(
                    text=json.dumps({
                        "is_direct_answer": False,
                        "goal": "Read source and write MD and CSV deliverables",
                        "steps": [
                            {"step_id": "1", "description": "Read source", "tool_id": "files.read_text", "arguments": {"path": str(src_path)}, "depends_on": []},
                            {"step_id": "2", "description": "Write report", "tool_id": "files.write", "arguments": {"path": str(report_path), "content": "", "overwrite": True}, "depends_on": ["1"]},
                            {"step_id": "3", "description": "Write tracker", "tool_id": "files.write", "arguments": {"path": str(tracker_path), "content": "", "overwrite": True}, "depends_on": ["1"]},
                        ],
                    }),
                    model="mock",
                    provider="deepseek",
                    usage={"total_tokens": 80},
                )

        brain = DefaultCognitiveBrain(model_gateway=_SynthGw(), execution_policy=broker, tool_executor=executor)
        res = await brain.process_task(
            uuid4(),
            f"Review {src_path} and save a summary report to {report_path} and comparison tracker to {tracker_path}.",
            context={"operating_mode": "auto", "autonomy_mode": "full_autonomy", "protect_destructive": False},
        )
        assert res.final_status_recommendation == "completed"
        assert written_files["report.md"] == "# Audit Summary\n\n- Cloud: $20\n- Gym: $49"
        assert written_files["tracker.csv"] == "service,monthly_cost\nCloud,20\nGym,49"

    @pytest.mark.asyncio
    async def test_llm_assisted_replan_recovers_from_failing_pytest_command(self, tmp_path):
        from pathlib import Path
        from sunday.security.approvals import ApprovalStore
        from sunday.security.permission_broker import PermissionBroker
        from sunday.tools import ToolExecutor, create_default_tool_registry
        from sunday.tools.contracts import ExecutionLocation, ToolResult

        pricing_path = tmp_path / "pricing.py"
        reg = create_default_tool_registry()
        store = ApprovalStore()
        broker = PermissionBroker(reg, store, auto_approved_tools={"system.run_command"})
        executor = ToolExecutor(registry=reg, broker=broker, approval_store=store)

        call_log: list[str] = []
        pytest_runs = 0
        patched_content = ""

        async def _fake_exec(proposal: ActionProposal, **kwargs):
            nonlocal pytest_runs, patched_content
            call_log.append(proposal.tool_id)
            if proposal.tool_id == "files.read_text":
                return ToolResult(
                    invocation_id=uuid4(),
                    task_id=kwargs.get("task_id") or uuid4(),
                    step_id=kwargs.get("step_id") or "1",
                    tool_id="files.read_text",
                    tool_version="1",
                    execution_location=ExecutionLocation.PAIRED_DEVICE,
                    success=True,
                    output={"path": str(pricing_path), "content": "discount = subtotal * (cfg['vip'] / 100.0)"},
                    summary="Read pricing.py",
                )
            if proposal.tool_id == "system.run_command":
                pytest_runs += 1
                rc = 1 if pytest_runs == 1 else 0
                out = {
                    "command": proposal.arguments["command"],
                    "return_code": rc,
                    "stdout": "FAILED test_vip - TypeError: str / float" if rc == 1 else "3 passed",
                    "stderr": "",
                }
                return ToolResult(
                    invocation_id=uuid4(),
                    task_id=kwargs.get("task_id") or uuid4(),
                    step_id=kwargs.get("step_id") or "2",
                    tool_id="system.run_command",
                    tool_version="1",
                    execution_location=ExecutionLocation.PAIRED_DEVICE,
                    success=True,
                    output=out,
                    summary="Ran pytest",
                    exit_code=0,
                )
            if proposal.tool_id == "files.write":
                patched_content = proposal.arguments["content"]
                target = Path(proposal.arguments["path"])
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(patched_content, encoding="utf-8")
                return ToolResult(
                    invocation_id=uuid4(),
                    task_id=kwargs.get("task_id") or uuid4(),
                    step_id=kwargs.get("step_id") or "3",
                    tool_id="files.write",
                    tool_version="1",
                    execution_location=ExecutionLocation.PAIRED_DEVICE,
                    success=True,
                    output={"path": str(target), "verified": True},
                    summary="Patched pricing.py",
                )
            raise AssertionError(f"Unexpected tool {proposal.tool_id}")

        executor.execute = _fake_exec  # type: ignore[method-assign]

        class _ReplanGw:
            async def generate(self, prompt: str, **kwargs):
                if "Recovery Rules (CRITICAL):" in prompt:
                    assert "TypeError: str / float" in prompt
                    return GenerationResult(
                        text=json.dumps({
                            "steps": [
                                {
                                    "step_id": "1",
                                    "description": "Cast cfg['vip'] to float in pricing.py",
                                    "tool_id": "files.write",
                                    "arguments": {
                                        "path": str(pricing_path),
                                        "content": "discount = subtotal * (float(cfg['vip']) / 100.0)\n",
                                        "overwrite": True,
                                    },
                                    "depends_on": [],
                                },
                                {
                                    "step_id": "2",
                                    "description": "Re-run pytest",
                                    "tool_id": "system.run_command",
                                    "arguments": {"command": "python -m pytest -q", "cwd": str(tmp_path)},
                                    "depends_on": ["1"],
                                },
                            ]
                        }),
                        model="mock",
                        provider="deepseek",
                        usage={"total_tokens": 90},
                    )
                if "Grounded Markdown Response:" in prompt:
                    return GenerationResult(text="Fixed float cast in pricing.py; pytest 3 passed.", model="mock", provider="deepseek")
                return GenerationResult(
                    text=json.dumps({
                        "is_direct_answer": False,
                        "goal": "Inspect pricing.py, run pytest, fix regression",
                        "steps": [
                            {"step_id": "1", "description": "Read pricing.py", "tool_id": "files.read_text", "arguments": {"path": str(pricing_path)}, "depends_on": []},
                            {"step_id": "2", "description": "Run pytest", "tool_id": "system.run_command", "arguments": {"command": "python -m pytest -q", "cwd": str(tmp_path)}, "depends_on": ["1"]},
                            {"step_id": "3", "description": "Stale placeholder write", "tool_id": "files.write", "arguments": {"path": str(pricing_path), "content": "stale", "overwrite": True}, "depends_on": ["2"]},
                        ],
                    }),
                    model="mock",
                    provider="deepseek",
                    usage={"total_tokens": 90},
                )

        brain = DefaultCognitiveBrain(model_gateway=_ReplanGw(), execution_policy=broker, tool_executor=executor)
        res = await brain.process_task(
            uuid4(),
            f"Inspect {pricing_path}, run pytest, implement the smallest safe fix, and re-run pytest to report changes.",
            context={"operating_mode": "auto", "autonomy_mode": "full_autonomy", "protect_destructive": False},
        )
        assert res.final_status_recommendation == "completed"
        assert res.replan_attempts == 1
        assert "float(cfg['vip'])" in patched_content
        # Step 1 read once; pytest failed then passed; stale step 3 replaced cleanly
        assert call_log == ["files.read_text", "system.run_command", "files.write", "system.run_command"]
