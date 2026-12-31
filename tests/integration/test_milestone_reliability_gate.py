"""Milestone Gate: Reliability, Privacy, Planning, Verification & Hybrid Routing Tests.

Proves all 7 completion criteria for the Reliability & Privacy Milestone before
re-running the 4+1 live evaluation scenarios:
1. Zero false-positive completed tasks.
2. Zero cloud egress for sensitive/private tasks across every routing & Team Mode path.
3. Invalid or truncated plans cannot execute.
4. Worker dispatch succeeds with real DeviceService + WorkerRuntime + ToolExecutor interface.
5. Failed tasks retain plan_checkpoint state and recover safely without repeating completed work.
6. Deliverables are independently verified on disk/runtime rather than assumed.
7. AUTO routing works across local + online providers, including response_format JSON & browser chaining.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List
from uuid import uuid4

import pytest

from sunday.cognition.brain import DefaultCognitiveBrain
from sunday.cognition.budgets import ExecutionBudget
from sunday.cognition.cycle import AdaptiveCycleController
from sunday.cognition.outcome_verifier import OutcomeVerifier
from sunday.cognition.planning import PlanGraph
from sunday.cognition.schemas import ActionProposal, PlanStep, StepObservation, StepStatus
from sunday.core.orchestrator import Orchestrator
from sunday.core.persistence import AsyncTaskManager, InMemoryTaskStore
from sunday.core.task_models import TaskCreate, TaskStatus, TaskType
from sunday.intelligence.credentials import CredentialResolver
from sunday.intelligence.model_catalog import HealthStatus, ModelCapability, ModelEntry, ModelHealth
from sunday.intelligence.model_gateway import ModelGateway
from sunday.intelligence.providers.base import GenerationResult, ProviderError
from sunday.intelligence.router import PrivacyPolicyViolationError
from sunday.security.approvals import ApprovalStore
from sunday.security.permission_broker import PermissionBroker
from sunday.tools import ToolExecutor, create_default_tool_registry
from sunday.tools.contracts import ExecutionLocation, ToolResult


# ---------------------------------------------------------------------------
# Criterion 1 & 3: Truncated / invalid plans rejected with 0 tool executions
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_gate_truncated_length_finish_reason_rejected_with_zero_tool_calls():
    reg = create_default_tool_registry()
    store = ApprovalStore()
    broker = PermissionBroker(reg, store)
    executor = ToolExecutor(registry=reg, broker=broker, approval_store=store)
    dispatched: List[str] = []

    async def _never_exec(proposal: ActionProposal, **kwargs):
        dispatched.append(proposal.tool_id)
        raise AssertionError("Tools must never execute for truncated plan")

    executor.execute = _never_exec  # type: ignore[method-assign]

    class _TruncatingLengthGw:
        async def generate(self, prompt: str, **kwargs):
            return GenerationResult(
                text=json.dumps({
                    "is_direct_answer": False,
                    "goal": "Partial truncated plan",
                    "steps": [{"step_id": "1", "description": "Read", "tool_id": "files.read_text", "arguments": {"path": "a.txt"}, "depends_on": []}],
                }),
                model="mock",
                provider="deepseek",
                usage={"total_tokens": 120},
                metadata={"finish_reason": "length"},
            )

    brain = DefaultCognitiveBrain(model_gateway=_TruncatingLengthGw(), execution_policy=broker, tool_executor=executor)
    res = await brain.process_task(
        uuid4(),
        "Read a.txt and write summary.md",
        context={"operating_mode": "auto", "autonomy_mode": "full_autonomy"},
    )
    assert res.final_status_recommendation == "failed"
    assert dispatched == []
    assert res.verification_evidence.get("plan_parse_failed") is True


@pytest.mark.asyncio
async def test_gate_hallucinated_tool_and_cyclic_dag_rejected_before_execution():
    reg = create_default_tool_registry()
    store = ApprovalStore()
    broker = PermissionBroker(reg, store)
    executor = ToolExecutor(registry=reg, broker=broker, approval_store=store)
    dispatched: List[str] = []

    async def _never_exec(proposal: ActionProposal, **kwargs):
        dispatched.append(proposal.tool_id)
        raise AssertionError("Tools must never execute for invalid plan")

    executor.execute = _never_exec  # type: ignore[method-assign]

    class _BadToolGw:
        async def generate(self, prompt: str, **kwargs):
            return GenerationResult(
                text=json.dumps({
                    "is_direct_answer": False,
                    "goal": "Run unknown tool",
                    "steps": [{"step_id": "1", "description": "Hack", "tool_id": "magic.hallucinated_tool", "arguments": {}, "depends_on": []}],
                }),
                model="mock",
                provider="deepseek",
                usage={"total_tokens": 50},
            )

    brain_bad_tool = DefaultCognitiveBrain(model_gateway=_BadToolGw(), execution_policy=broker, tool_executor=executor)
    res_bad = await brain_bad_tool.process_task(
        uuid4(),
        "Run magic tool on data",
        context={"operating_mode": "auto", "autonomy_mode": "full_autonomy"},
    )
    assert res_bad.final_status_recommendation == "failed"
    assert dispatched == []
    assert res_bad.verification_evidence.get("plan_validation_failed") is True
    assert any("magic.hallucinated_tool" in e for e in res_bad.verification_evidence.get("plan_validation_errors", []))

    class _CycleGw:
        async def generate(self, prompt: str, **kwargs):
            return GenerationResult(
                text=json.dumps({
                    "is_direct_answer": False,
                    "goal": "Cycle",
                    "steps": [
                        {"step_id": "1", "description": "Clock", "tool_id": "system.clock", "arguments": {}, "depends_on": ["2"]},
                        {"step_id": "2", "description": "Diag", "tool_id": "worker.diagnostics", "arguments": {}, "depends_on": ["1"]},
                    ],
                }),
                model="mock",
                provider="deepseek",
                usage={"total_tokens": 50},
            )

    brain_cycle = DefaultCognitiveBrain(model_gateway=_CycleGw(), execution_policy=broker, tool_executor=executor)
    res_cycle = await brain_cycle.process_task(
        uuid4(),
        "Check clock and diagnostics",
        context={"operating_mode": "auto", "autonomy_mode": "full_autonomy"},
    )
    assert res_cycle.final_status_recommendation == "failed"
    assert dispatched == []
    assert res_cycle.verification_evidence.get("plan_validation_failed") is True
    assert any("circular" in e.lower() for e in res_cycle.verification_evidence.get("plan_validation_errors", []))


# ---------------------------------------------------------------------------
# Criterion 2: Shared-boundary zero cloud egress for sensitive/private tasks
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_gate_zero_cloud_egress_across_auto_fallback_escalation_and_stack(monkeypatch):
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
    monkeypatch.setattr(CredentialResolver, "has_api_key", classmethod(lambda cls, p: p in {"deepseek", "grok"}))
    gw.sync_deepseek_models("flash")
    gw.sync_grok_models()
    gw.preferences.allow_cloud_for_sensitive = False
    gw.preferences.allow_cloud_fallback = True
    gw.preferences.enable_collaborative_stacking = True

    cloud_calls = 0

    async def _forbid_cloud(*args, **kwargs):
        nonlocal cloud_calls
        cloud_calls += 1
        raise AssertionError("Cloud provider must NEVER be invoked for PRIVATE/SENSITIVE tasks")

    monkeypatch.setattr(gw.registry.get("deepseek"), "generate", _forbid_cloud)
    monkeypatch.setattr(gw.registry.get("grok"), "generate", _forbid_cloud)

    sensitive_prompt = "Audit my private bank_transactions.csv and monthly_expenses.csv for password=Secret123!"

    # 1. Explicit cloud provider raises PrivacyPolicyViolationError
    with pytest.raises(PrivacyPolicyViolationError):
        await gw.generate(
            prompt=sensitive_prompt,
            provider="deepseek",
            model="deepseek-chat",
            operating_mode="auto",
            offline_lock="unlocked",
        )

    # 2. Local failure during AUTO + allow_cloud_fallback=True must NEVER fail over to cloud
    async def _fail_local(*args, **kwargs):
        raise ProviderError("local busy", "ollama")

    monkeypatch.setattr(gw.registry.get("ollama"), "generate", _fail_local)
    with pytest.raises(ProviderError):
        await gw.generate(
            prompt=sensitive_prompt,
            provider="auto",
            operating_mode="auto",
            offline_lock="unlocked",
            hints={"allow_collaborative_stack": True, "require_json": True},
        )

    # 3. Collaborative stack must decline (return None)
    collab = await gw.stack_orchestrator.run_collaborative_stack(
        gateway=gw,
        prompt=sensitive_prompt,
        hints={"force_collaborative_stack": True},
        mode=gw._get_active_modes("auto", "unlocked")[0],
        lock=gw._get_active_modes("auto", "unlocked")[1],
    )
    assert collab is None

    # 4. Objective escalation must not fire toward cloud when local output is invalid JSON
    async def _bad_json_local(*args, **kwargs):
        return GenerationResult(text="not json", model="qwen3.5-9b:latest", provider="ollama")

    monkeypatch.setattr(gw.registry.get("ollama"), "generate", _bad_json_local)
    res = await gw.generate(
        prompt=sensitive_prompt,
        provider="auto",
        operating_mode="auto",
        offline_lock="unlocked",
        hints={"require_json": True},
    )
    assert res.provider == "ollama"
    assert cloud_calls == 0


# ---------------------------------------------------------------------------
# Criterion 1 & 6: Independent deliverable & runtime outcome verification
# ---------------------------------------------------------------------------


def test_gate_outcome_verifier_enforces_disk_csv_xlsx_browser_and_tests(tmp_path: Path):
    import openpyxl

    # 1. Missing deliverable file fails even if tool reported verified=True
    s1 = PlanStep(
        step_id="1",
        description="Write missing md",
        tool="files.write",
        arguments={"path": str(tmp_path / "missing.md")},
        status=StepStatus.COMPLETED,
        success_criteria=["ok"],
    )
    o1 = StepObservation(step_id="1", success=True, output={"path": str(tmp_path / "missing.md"), "verified": True}, status="completed", exit_code=0, action="files.write")
    rep_missing = OutcomeVerifier.verify("Save report to missing.md", PlanGraph([s1]), [o1], has_live_tool_executor=True)
    assert rep_missing.passed is False
    assert any("missing on disk" in f.lower() for f in rep_missing.failures)

    # 2. Invalid 1-row CSV fails, valid >=2x2 CSV passes
    bad_csv = tmp_path / "bad.csv"
    bad_csv.write_text("col1\nval1\n", encoding="utf-8")
    s_bad_csv = PlanStep(step_id="1", description="Write bad csv", tool="files.write", arguments={"path": str(bad_csv)}, status=StepStatus.COMPLETED, success_criteria=["ok"])
    o_bad_csv = StepObservation(step_id="1", success=True, output={"path": str(bad_csv)}, status="completed", exit_code=0, action="files.write")
    assert OutcomeVerifier.verify("Export bad.csv", PlanGraph([s_bad_csv]), [o_bad_csv], has_live_tool_executor=True).passed is False

    good_csv = tmp_path / "good.csv"
    good_csv.write_text("item,price\nLaptop A,1299\nLaptop B,1499\n", encoding="utf-8")
    s_good_csv = PlanStep(step_id="1", description="Write good csv", tool="files.write", arguments={"path": str(good_csv)}, status=StepStatus.COMPLETED, success_criteria=["ok"])
    o_good_csv = StepObservation(step_id="1", success=True, output={"path": str(good_csv)}, status="completed", exit_code=0, action="files.write")
    assert OutcomeVerifier.verify("Export good.csv", PlanGraph([s_good_csv]), [o_good_csv], has_live_tool_executor=True).passed is True

    # 3. Valid XLSX inspected via openpyxl passes
    xlsx_path = tmp_path / "report.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Task", "Status"])
    ws.append(["ATLAS-101", "In Progress"])
    wb.save(xlsx_path)
    wb.close()
    s_xlsx = PlanStep(step_id="1", description="Gen xlsx", tool="files.generate_document", arguments={"output_path": str(xlsx_path)}, status=StepStatus.COMPLETED, success_criteria=["ok"])
    o_xlsx = StepObservation(step_id="1", success=True, output={"output_path": str(xlsx_path)}, status="completed", exit_code=0, action="files.generate_document")
    assert OutcomeVerifier.verify("Generate report.xlsx", PlanGraph([s_xlsx]), [o_xlsx], has_live_tool_executor=True).passed is True

    # 4. Browser research without valid extraction fails (Access Denied)
    s_nav = PlanStep(step_id="1", description="Open Dell", tool="browser.open_url", arguments={"url": "https://dell.com"}, status=StepStatus.COMPLETED, success_criteria=["ok"])
    s_ext = PlanStep(step_id="2", description="Extract", tool="browser.extract_structured_data", arguments={"session_id": "default"}, status=StepStatus.COMPLETED, success_criteria=["ok"])
    o_nav = StepObservation(step_id="1", success=True, output={"state": {"title": "Access Denied"}}, status="completed", exit_code=0, action="browser.open_url")
    o_ext = StepObservation(step_id="2", success=True, output={"state": {"title": "Access Denied"}, "text": ""}, status="completed", exit_code=0, action="browser.extract_structured_data")
    assert OutcomeVerifier.verify("Research and compare laptop specs", PlanGraph([s_nav, s_ext]), [o_nav, o_ext], has_live_tool_executor=True).passed is False

    # 5. Failing pytest exit code or code edited after test run fails
    s_code = PlanStep(step_id="1", description="Edit app.py", tool="files.write", arguments={"path": str(tmp_path / "app.py")}, status=StepStatus.COMPLETED, success_criteria=["ok"])
    (tmp_path / "app.py").write_text("x = 1\n", encoding="utf-8")
    s_test = PlanStep(step_id="2", description="Run pytest", tool="system.run_command", arguments={"command": "python -m pytest -q"}, status=StepStatus.COMPLETED, success_criteria=["ok"])
    o_code = StepObservation(step_id="1", success=True, output={"path": str(tmp_path / "app.py")}, status="completed", exit_code=0, action="files.write")
    o_test_fail = StepObservation(step_id="2", success=True, output={"command": "python -m pytest -q", "return_code": 1}, status="completed", exit_code=0, action="system.run_command")
    assert OutcomeVerifier.verify("Fix bug and run pytest", PlanGraph([s_code, s_test]), [o_code, o_test_fail], has_live_tool_executor=True).passed is False


# ---------------------------------------------------------------------------
# Criterion 4: Real DeviceService + WorkerRuntime + ToolExecutor dispatch
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_gate_worker_dispatch_real_runtime_interface_full_autonomy(tmp_path: Path):
    from cryptography.fernet import Fernet
    from sunday.device_protocol.contracts import DeviceHello, DeviceTaskResult
    from sunday.devices.service import DeviceService
    from sunday_worker.cache import EncryptedResultCache
    from sunday_worker.config import WorkerConfig
    from sunday_worker.dispatcher import execute as worker_execute, reset_worker_adapters
    from sunday_worker.main import WorkerRuntime

    reset_worker_adapters()
    approved = tmp_path / "workspace"
    staging = tmp_path / "staging"
    approved.mkdir()
    staging.mkdir()
    target_md = approved / "GateReport.md"

    reg = create_default_tool_registry()
    store = ApprovalStore()
    broker = PermissionBroker(reg, store)
    dev_svc = DeviceService()
    account_id = uuid4()
    chal, secret = dev_svc.create_challenge(account_id)
    device, _cred = dev_svc.enroll(account_id, chal.id, secret, "gate-pc")

    cfg = WorkerConfig(
        cloud_url="wss://cloud.example.test/devices/connect",
        device_id=str(device.id),
        credential_epoch=device.credential_epoch,
        cache_path=staging / "worker_cache.enc",
        approved_roots=(str(approved),),
    )

    def _worker_exec(tool_id, worker_id, protocol_version, arguments=None, *, approved_roots=None, autonomy_mode="restricted"):
        return worker_execute(
            tool_id,
            worker_id,
            protocol_version,
            arguments,
            approved_roots=approved_roots,
            staging_dir=staging,
            autonomy_mode=autonomy_mode,
        )

    runtime = WorkerRuntime(
        cfg,
        cache=EncryptedResultCache(Fernet.generate_key(), maximum=64),
        executor=_worker_exec,
        approved_roots=[str(approved)],
    )
    hello = DeviceHello.model_validate(runtime.hello_message())
    dev_svc.heartbeat(device, hello.capabilities)

    async def _append_async(lst: list, item: dict) -> None:
        lst.append(item)

    async def _dispatch(envelope, contract):
        leased = dev_svc.create_tool_dispatch(
            account_id=account_id,
            device_id=device.id,
            task_id=envelope.task_id,
            tool_id=envelope.tool_id,
            tool_version=envelope.tool_version,
            arguments=envelope.arguments,
            proposal_hash=envelope.proposal_hash,
            idempotency_key=envelope.idempotency_key,
            invocation_id=envelope.invocation_id,
            idempotent=envelope.idempotent,
            target_binding=envelope.target_binding,
            approval_receipt=envelope.approval_receipt,
            required_capability=envelope.required_capability,
            autonomy_mode=envelope.autonomy_mode,
        )
        msgs: List[dict] = []
        await runtime.handle_message(leased.model_dump(mode="json"), lambda m: _append_async(msgs, m))
        res_msg = next(m for m in msgs if m.get("message_type") == "device.result")
        parsed = DeviceTaskResult.model_validate(res_msg)
        dev_svc.accept_result(device, parsed)
        return parsed

    executor = ToolExecutor(registry=reg, broker=broker, approval_store=store, device_dispatcher=_dispatch)

    class _WorkerPlanGw:
        async def generate(self, prompt: str, **kwargs):
            return GenerationResult(
                text=json.dumps({
                    "is_direct_answer": False,
                    "goal": "List workspace and write GateReport.md",
                    "steps": [
                        {"step_id": "1", "description": "List", "tool_id": "files.list_directory", "arguments": {"path": str(approved)}, "depends_on": []},
                        {"step_id": "2", "description": "Write", "tool_id": "files.write", "arguments": {"path": str(target_md), "content": "# Gate Report\n\nVerified.", "overwrite": True}, "depends_on": ["1"]},
                    ],
                }),
                model="qwen3.5-9b:latest",
                provider="ollama",
                usage={"total_tokens": 90},
            )

    brain = DefaultCognitiveBrain(model_gateway=_WorkerPlanGw(), execution_policy=broker, tool_executor=executor)
    res = await brain.process_task(
        uuid4(),
        f"List {approved} and write {target_md}",
        context={
            "account_id": account_id,
            "owner_id": account_id,
            "device_id": str(device.id),
            "autonomy_mode": "full_autonomy",
            "protect_destructive": False,
            "operating_mode": "local",
            "approved_roots": [str(approved)],
            "staging_dir": str(staging),
        },
    )
    assert res.final_status_recommendation == "completed"
    assert res.verification_evidence["outcome_verification"]["passed"] is True
    assert target_md.is_file()
    reset_worker_adapters()


# ---------------------------------------------------------------------------
# Criterion 5: Failed tasks retain state checkpoint & recover without duplicate work
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_gate_failed_task_retains_plan_checkpoint_and_recovers_safely(tmp_path: Path):
    reg = create_default_tool_registry()
    store = ApprovalStore()
    broker = PermissionBroker(reg, store)
    executor = ToolExecutor(registry=reg, broker=broker, approval_store=store)
    out_file = tmp_path / "recovered.md"
    calls: List[str] = []
    fail_once = {"flag": True}

    async def _exec(proposal: ActionProposal, **kwargs):
        calls.append(proposal.tool_id)
        if proposal.tool_id == "files.list_directory":
            return ToolResult(
                invocation_id=uuid4(),
                task_id=kwargs.get("task_id") or uuid4(),
                step_id=kwargs.get("step_id") or "1",
                tool_id="files.list_directory",
                tool_version="1",
                execution_location=ExecutionLocation.PAIRED_DEVICE,
                success=True,
                output={"entries": [{"name": "seed.txt"}]},
                summary="Listed",
                exit_code=0,
            )
        if proposal.tool_id == "files.write":
            if fail_once["flag"]:
                return ToolResult(
                    invocation_id=uuid4(),
                    task_id=kwargs.get("task_id") or uuid4(),
                    step_id=kwargs.get("step_id") or "2",
                    tool_id="files.write",
                    tool_version="1",
                    execution_location=ExecutionLocation.PAIRED_DEVICE,
                    success=False,
                    error={"code": "transient_io", "message": "Transient disk lock", "retryable": True},
                    summary="Disk lock",
                    exit_code=1,
                )
            out_file.write_text("# Recovered\n\nComplete.", encoding="utf-8")
            return ToolResult(
                invocation_id=uuid4(),
                task_id=kwargs.get("task_id") or uuid4(),
                step_id=kwargs.get("step_id") or "2",
                tool_id="files.write",
                tool_version="1",
                execution_location=ExecutionLocation.PAIRED_DEVICE,
                success=True,
                output={"path": str(out_file), "verified": True},
                summary="Wrote recovered.md",
                exit_code=0,
            )
        raise AssertionError(f"Unexpected tool {proposal.tool_id}")

    executor.execute = _exec  # type: ignore[method-assign]

    class _RecoveryGw:
        async def generate(self, prompt: str, **kwargs):
            if "Recovery Rules (CRITICAL):" in prompt:
                return GenerationResult(
                    text=json.dumps({
                        "steps": [{
                            "step_id": "2_retry",
                            "description": "Retry write",
                            "tool_id": "files.write",
                            "arguments": {"path": str(out_file), "content": "# Recovered\n\nComplete.", "overwrite": True},
                            "depends_on": [],
                        }]
                    }),
                    model="mock",
                    provider="ollama",
                )
            return GenerationResult(
                text=json.dumps({
                    "is_direct_answer": False,
                    "goal": "List then write",
                    "steps": [
                        {"step_id": "1", "description": "List", "tool_id": "files.list_directory", "arguments": {"path": str(tmp_path)}, "depends_on": []},
                        {"step_id": "2", "description": "Write", "tool_id": "files.write", "arguments": {"path": str(out_file), "content": "# Recovered\n\nComplete.", "overwrite": True}, "depends_on": ["1"]},
                    ],
                }),
                model="mock",
                provider="ollama",
            )

    ctrl = AdaptiveCycleController(
        model_gateway=_RecoveryGw(),
        execution_policy=broker,
        tool_executor=executor,
        budget=ExecutionBudget(max_replans=0, max_tokens=16000, max_model_calls=10),
    )
    tid = uuid4()
    failed_res = await ctrl.execute_cycle(
        task_id=tid,
        user_request=f"List {tmp_path} and write {out_file}",
        context={"operating_mode": "local", "autonomy_mode": "full_autonomy", "protect_destructive": False},
    )
    assert failed_res.final_status_recommendation == "failed"
    ckpt = failed_res.verification_evidence.get("plan_checkpoint")
    assert isinstance(ckpt, dict)
    assert len(ckpt["steps"]) == 2
    assert ckpt["steps"][0]["status"] == "completed"
    assert calls == ["files.list_directory", "files.write"]

    # Recover from retained checkpoint after clearing transient failure: step 1 must NOT re-run
    fail_once["flag"] = False
    recovered_res = await ctrl.execute_cycle(
        task_id=tid,
        user_request=f"List {tmp_path} and write {out_file}",
        context={
            "operating_mode": "local",
            "autonomy_mode": "full_autonomy",
            "protect_destructive": False,
            "verification_evidence": failed_res.verification_evidence,
        },
    )
    assert recovered_res.final_status_recommendation == "completed"
    assert calls == ["files.list_directory", "files.write", "files.write"]
    assert "plan_checkpoint" not in recovered_res.verification_evidence


# ---------------------------------------------------------------------------
# Criterion 7: AUTO routing + OpenAI response_format JSON + sequential browser chaining
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_gate_auto_routing_response_format_and_single_tab_browser_chaining(monkeypatch):
    # 1. Verify ModelGateway converts format="json" -> response_format for DeepSeek/Grok in AUTO mode
    gw = ModelGateway()
    gw.clear_provider_models("ollama")
    gw.register_model(
        ModelEntry(
            id="ollama:qwen3.5-9b:latest",
            name="qwen3.5-9b:latest",
            provider="ollama",
            capabilities=[ModelCapability.TEXT_GENERATION, ModelCapability.STRUCTURED_OUTPUT, ModelCapability.TOOL_CALLING],
            is_local=True,
            health=ModelHealth.HEALTHY,
            health_status=HealthStatus.AVAILABLE,
        )
    )
    monkeypatch.setattr(CredentialResolver, "has_api_key", classmethod(lambda cls, p: p in {"deepseek", "grok"}))
    gw.sync_deepseek_models("flash")
    gw.sync_grok_models()

    seen_deepseek_kwargs: Dict[str, Any] = {}

    async def _cap_deepseek(prompt: str, model: str, **kwargs):
        seen_deepseek_kwargs.update(kwargs)
        return GenerationResult(text='{"ok": true}', model=model, provider="deepseek")

    monkeypatch.setattr(gw.registry.get("deepseek"), "generate", _cap_deepseek)
    res = await gw.generate(
        prompt="Debug Python architecture bug and return strict JSON plan.",
        provider="auto",
        operating_mode="auto",
        offline_lock="unlocked",
        format="json",
        hints={"cognitive_stage": "PLAN", "category": "coding", "require_json": True},
    )
    assert res.provider == "deepseek"
    assert seen_deepseek_kwargs.get("response_format") == {"type": "json_object"}
    assert "format" not in seen_deepseek_kwargs

    # 2. Verify sequential single-tab browser chaining prevents ActionLoopDetectedError in _normalize_live_executor_steps
    reg = create_default_tool_registry()
    broker = PermissionBroker(reg, ApprovalStore())
    executor = ToolExecutor(registry=reg, broker=broker)
    ctrl = AdaptiveCycleController(model_gateway=gw, execution_policy=broker, tool_executor=executor)

    from sunday.cognition.cycle import FusedPlanningOutput, FusedStep

    raw_plan = FusedPlanningOutput(
        is_direct_answer=False,
        goal="Compare 3 laptops",
        steps=[
            FusedStep(step_id="step1", description="Open Apple", tool_id="browser.open_url", arguments={"url": "https://www.apple.com", "session_id": "default"}, depends_on=[]),
            FusedStep(step_id="step2", description="Extract Apple", tool_id="browser.extract_structured_data", arguments={"session_id": "default", "mode": "text"}, depends_on=["step1"]),
            FusedStep(step_id="step3", description="Open Dell", tool_id="browser.open_url", arguments={"url": "https://www.dell.com", "session_id": "default"}, depends_on=[]),
            FusedStep(step_id="step4", description="Extract Dell", tool_id="browser.extract_structured_data", arguments={"session_id": "default", "mode": "text"}, depends_on=["step3"]),
            FusedStep(step_id="step5", description="Open Lenovo", tool_id="browser.open_url", arguments={"url": "https://www.lenovo.com", "session_id": "default"}, depends_on=[]),
            FusedStep(step_id="step6", description="Extract Lenovo", tool_id="browser.extract_structured_data", arguments={"session_id": "default", "mode": "text"}, depends_on=["step5"]),
        ],
    )
    norm_plan, errs = ctrl._validate_and_normalize_plan(ctrl._normalize_fused_output("Compare Apple Dell Lenovo laptops", raw_plan), "Compare Apple Dell Lenovo laptops")
    assert errs == []
    by_id = {s.step_id: s for s in norm_plan.steps}
    assert "step2" in by_id["step3"].depends_on
    assert "step4" in by_id["step5"].depends_on
