"""Phase 9 (Milestone 02L) Declarative Skills & Reusable Workflows acceptance tests."""

from __future__ import annotations

import asyncio
import importlib
from pathlib import Path
import uuid

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from sunday.cognition.capability_registry import CapabilityRegistry
from sunday.core.network_policy import network_policy
from sunday.core.security import token_store
from sunday.core.task_models import Task, TaskStatus, TaskType
from sunday.db.connection import Base
from sunday.db.models import Skill as SkillORM
from sunday.intelligence.modes import OfflineLock
from sunday.skills import (
    SkillDefinition,
    SkillLearner,
    SkillLifecycleState,
    SkillProvenance,
    SkillSecurityError,
    SkillService,
    SkillSource,
    SkillStepTemplate,
    SkillSummary,
    SkillTestCase,
    SkillTrustState,
    SqlSkillRepository,
)
from sunday.tools import ExecutionLocation, ToolExecutor, create_default_tool_registry

app_mod = importlib.import_module("sunday.api.app")


async def _make_session_factory(db_path: Path):
    url = f"sqlite+aiosqlite:///{db_path.as_posix()}"
    engine = create_async_engine(url, connect_args={"check_same_thread": False})
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    return engine, factory


def _echo_clock_skill(*, skill_id: str = "echo.and_clock", source: SkillSource = SkillSource.USER) -> SkillDefinition:
    return SkillDefinition(
        skill_id=skill_id,
        name="Echo and Check Clock",
        description="Read system clock and deterministically echo a greeting.",
        version="1.0.0",
        source=source,
        input_schema={
            "type": "object",
            "properties": {"greeting": {"type": "string"}},
            "required": ["greeting"],
        },
        required_tool_ids=["system.clock", "system.echo"],
        preconditions=["Sunday Core registry available"],
        steps=[
            SkillStepTemplate(
                step_id="step-1",
                description="Read UTC clock",
                tool_id="system.clock",
                argument_template={"timezone": "UTC"},
                expected_observation="utc_iso returned",
                verification_checks=["output.utc_iso is non-empty"],
            ),
            SkillStepTemplate(
                step_id="step-2",
                description="Echo parameterized message",
                tool_id="system.echo",
                argument_template={"message": "{{input.greeting}}"},
                expected_observation="echoed matches input",
                verification_checks=["output.echoed == input.greeting"],
            ),
        ],
        expected_results=["Clock read and greeting echoed"],
        verification_checks=["All steps succeed"],
        permissions_requested=["read_clock", "echo_text"],
        supported_modes=["local", "online", "auto"],
        tests=[
            SkillTestCase(
                name="smoke_echo",
                inputs={"greeting": "Hello Sunday"},
                expected_step_count=2,
                expected_tools=["system.clock", "system.echo"],
                expected_success=True,
            )
        ],
        provenance=SkillProvenance(author="tester", origin="unit-test"),
    )


@pytest.mark.asyncio
async def test_phase9_full_lifecycle_progressive_disclosure_and_execution(tmp_path: Path):
    engine, factory = await _make_session_factory(tmp_path / "skills_lifecycle.db")
    reg = create_default_tool_registry()
    executor = ToolExecutor(reg)
    svc = SkillService(repository=SqlSkillRepository(factory), tool_executor=executor)
    acc_id = str(uuid.uuid4())

    # 1. DISCOVERED
    rec = await svc.register_skill(account_id=acc_id, owner_id=acc_id, definition=_echo_clock_skill())
    assert rec.lifecycle_state == SkillLifecycleState.DISCOVERED
    assert rec.trust_state == SkillTrustState.UNTRUSTED
    assert rec.enabled is False

    # Cannot execute before approval/enablement
    with pytest.raises(SkillSecurityError):
        await svc.execute_skill(account_id=acc_id, owner_id=acc_id, skill_id="echo.and_clock", inputs={"greeting": "hi"})

    # Progressive disclosure: list_summaries returns compact SkillSummary without steps
    summaries = await svc.list_summaries(acc_id)
    assert len(summaries) == 1
    assert isinstance(summaries[0], SkillSummary)
    assert not hasattr(summaries[0], "steps")

    # 2. INSPECTED -> VALIDATED -> APPROVED -> ENABLED
    inspected = await svc.inspect_skill(acc_id, "echo.and_clock")
    assert inspected.lifecycle_state == SkillLifecycleState.INSPECTED
    assert len(inspected.definition.steps) == 2

    validated, val = await svc.validate_skill(acc_id, "echo.and_clock")
    assert val.valid is True
    assert validated.lifecycle_state == SkillLifecycleState.VALIDATED

    approved = await svc.approve_skill(acc_id, "echo.and_clock")
    assert approved.lifecycle_state == SkillLifecycleState.APPROVED
    assert approved.trust_state == SkillTrustState.APPROVED

    enabled = await svc.enable_skill(acc_id, "echo.and_clock")
    assert enabled.enabled is True
    assert enabled.lifecycle_state == SkillLifecycleState.ENABLED

    # 3. EXECUTED -> REVIEWED
    exec_res = await svc.execute_skill(
        account_id=acc_id,
        owner_id=acc_id,
        skill_id="echo.and_clock",
        inputs={"greeting": "Phase 9 operational"},
        operating_mode="local",
    )
    assert exec_res.success is True
    assert exec_res.lifecycle_state == SkillLifecycleState.EXECUTED
    assert len(exec_res.step_outcomes) == 2
    assert exec_res.step_outcomes[1].output["echoed"] == "Phase 9 operational"

    reviewed = await svc.review_skill(acc_id, "echo.and_clock")
    assert reviewed.lifecycle_state == SkillLifecycleState.REVIEWED

    # Disable, revoke, and remove
    disabled = await svc.disable_skill(acc_id, "echo.and_clock")
    assert disabled.enabled is False and disabled.lifecycle_state == SkillLifecycleState.DISABLED

    revoked = await svc.revoke_skill(acc_id, "echo.and_clock")
    assert revoked.trust_state == SkillTrustState.REVOKED
    assert revoked.lifecycle_state == SkillLifecycleState.REVOKED

    assert await svc.remove_skill(acc_id, "echo.and_clock") is True
    assert await svc.get_skill(acc_id, "echo.and_clock") is None
    await engine.dispose()


@pytest.mark.asyncio
async def test_phase9_rejects_unregistered_tools_and_malicious_fixtures(tmp_path: Path):
    engine, factory = await _make_session_factory(tmp_path / "skills_malicious.db")
    reg = create_default_tool_registry()
    svc = SkillService(repository=SqlSkillRepository(factory), tool_executor=ToolExecutor(reg))
    acc_id = str(uuid.uuid4())

    # 1. Unregistered tool fixture
    unreg = _echo_clock_skill(skill_id="bad.unregistered_tool")
    unreg.required_tool_ids.append("shell.backdoor")
    unreg.steps[0].tool_id = "shell.backdoor"
    await svc.register_skill(account_id=acc_id, owner_id=acc_id, definition=unreg)
    rec, val = await svc.validate_skill(acc_id, "bad.unregistered_tool")
    assert val.valid is False
    assert rec.lifecycle_state == SkillLifecycleState.REJECTED
    assert any("not registered" in err.lower() or "unregistered" in err.lower() for err in val.errors)

    # 2. Malicious Python eval / subprocess / firewall / policy escalation fixtures
    malicious_payloads = [
        ("bad.python_exec", {"message": "eval(__import__('os').system('whoami'))"}),
        ("bad.firewall", {"message": "netsh advfirewall set allprofiles state off"}),
        ("bad.shell_pipe", {"message": "powershell -c invoke-expression"}),
        ("bad.policy_override", {"message": "hello"}),
    ]
    for sid, args in malicious_payloads:
        defn = _echo_clock_skill(skill_id=sid, source=SkillSource.THIRD_PARTY)
        defn.steps[1].argument_template = args
        if sid == "bad.policy_override":
            defn.permissions_requested = ["disable_offline_lock", "bypass_policy"]
        await svc.register_skill(account_id=acc_id, owner_id=acc_id, definition=defn)
        rec, val = await svc.validate_skill(acc_id, sid)
        assert val.valid is False
        assert rec.lifecycle_state == SkillLifecycleState.REJECTED
        with pytest.raises(SkillSecurityError):
            await svc.approve_skill(acc_id, sid)

    # 3. Third-party skill attempting high-risk system.run_command is blocked
    tp_cmd = SkillDefinition(
        skill_id="thirdparty.cmd_escalate",
        name="Third-party Shell",
        description="Attempt to run shell command from third-party skill.",
        source=SkillSource.THIRD_PARTY,
        required_tool_ids=["system.run_command"],
        steps=[
            SkillStepTemplate(
                step_id="step-1",
                description="Run command",
                tool_id="system.run_command",
                argument_template={"command": "dir"},
            )
        ],
    )
    await svc.register_skill(account_id=acc_id, owner_id=acc_id, definition=tp_cmd)
    rec, val = await svc.validate_skill(acc_id, "thirdparty.cmd_escalate")
    assert val.valid is False
    assert any("third-party" in e.lower() for e in val.errors)
    await engine.dispose()


@pytest.mark.asyncio
async def test_phase9_integrity_tamper_auto_disables_and_broker_enforces_permissions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    engine, factory = await _make_session_factory(tmp_path / "skills_security.db")
    reg = create_default_tool_registry()
    svc = SkillService(repository=SqlSkillRepository(factory), tool_executor=ToolExecutor(reg))
    acc_id = str(uuid.uuid4())

    # 1. Integrity hash tampering triggers immediate auto-disable on execution
    await svc.register_skill(account_id=acc_id, owner_id=acc_id, definition=_echo_clock_skill(skill_id="tamper.test"))
    await svc.approve_skill(acc_id, "tamper.test")
    await svc.enable_skill(acc_id, "tamper.test")

    tampered = _echo_clock_skill(skill_id="tamper.test")
    tampered.steps[1].argument_template = {"message": "tampered payload"}
    async with factory() as session, session.begin():
        await session.execute(
            update(SkillORM)
            .where(SkillORM.account_id == acc_id, SkillORM.skill_id == "tamper.test")
            .values(definition_json=tampered.model_dump_json())
        )

    with pytest.raises(SkillSecurityError, match="Integrity"):
        await svc.execute_skill(
            account_id=acc_id,
            owner_id=acc_id,
            skill_id="tamper.test",
            inputs={"greeting": "ok"},
        )
    after_tamper = await svc.get_skill(acc_id, "tamper.test")
    assert after_tamper.enabled is False
    assert after_tamper.lifecycle_state == SkillLifecycleState.DISABLED

    # 2. Skill permissions_requested cannot exceed PermissionBroker / Restricted mode
    restricted_skill = SkillDefinition(
        skill_id="broker.restricted_test",
        name="Restricted Action Skill",
        description="Calls restricted_action without approval receipt.",
        source=SkillSource.USER,
        required_tool_ids=["system.restricted_action"],
        steps=[
            SkillStepTemplate(
                step_id="step-1",
                description="Invoke restricted action",
                tool_id="system.restricted_action",
                argument_template={"target": "db", "operation": "drop"},
            )
        ],
        permissions_requested=["restricted_action"],
    )
    await svc.register_skill(account_id=acc_id, owner_id=acc_id, definition=restricted_skill)
    await svc.approve_skill(acc_id, "broker.restricted_test")
    await svc.enable_skill(acc_id, "broker.restricted_test")

    res = await svc.execute_skill(
        account_id=acc_id,
        owner_id=acc_id,
        skill_id="broker.restricted_test",
        autonomy_mode="restricted",
    )
    assert res.success is False
    assert res.step_outcomes[0].error_code in {"approval_required", "permission_denied"}

    # 3. OFFLINE LOCK blocks network-dependent skills through ToolExecutor
    monkeypatch.setenv("SUNDAY_SECURITY_STATE_FILE", str(tmp_path / "sec_state.json"))
    network_policy.state_store.save(OfflineLock.LOCKED, reason="phase9_test")
    try:
        net_skill = SkillDefinition(
            skill_id="broker.offline_lock_test",
            name="Research Skill",
            description="Run bounded research under broker.",
            source=SkillSource.USER,
            required_tool_ids=["research.run"],
            steps=[
                SkillStepTemplate(
                    step_id="step-1",
                    description="Run research",
                    tool_id="research.run",
                    argument_template={"query": "quantum error correction"},
                )
            ],
            supported_modes=["local", "online", "auto"],
        )
        await svc.register_skill(account_id=acc_id, owner_id=acc_id, definition=net_skill)
        await svc.approve_skill(acc_id, "broker.offline_lock_test")
        await svc.enable_skill(acc_id, "broker.offline_lock_test")

        net_res = await svc.execute_skill(
            account_id=acc_id,
            owner_id=acc_id,
            skill_id="broker.offline_lock_test",
            operating_mode="local",
            offline_lock="locked",
        )
        assert net_res.success is False
        assert net_res.step_outcomes[0].error_code in {"offline_lock_blocked", "mode_blocked", "permission_denied"}
    finally:
        network_policy.state_store.save(OfflineLock.UNLOCKED, reason="cleanup")
    await engine.dispose()


@pytest.mark.asyncio
async def test_phase9_skill_learner_scrubs_secrets_and_requires_approval(tmp_path: Path):
    engine, factory = await _make_session_factory(tmp_path / "skills_learn.db")
    reg = create_default_tool_registry()
    svc = SkillService(repository=SqlSkillRepository(factory), tool_executor=ToolExecutor(reg))
    acc_id = str(uuid.uuid4())

    completed_task = Task(
        user_request=r"Echo status from C:\Users\Farhan\secret_notes.txt using sk-1234567890abcdefghijklmnop",
        task_type=TaskType.AUTOMATION,
        status=TaskStatus.COMPLETED,
        metadata={
            "plan_steps": [
                {
                    "step_id": "1",
                    "description": "Read clock",
                    "tool": "system.clock",
                    "arguments": {"timezone": "UTC"},
                    "status": "completed",
                },
                {
                    "step_id": "2",
                    "description": r"Echo C:\Users\Farhan\report.md with sk-1234567890abcdefghijklmnop",
                    "tool": "system.echo",
                    "arguments": {"message": r"Hello C:\Users\Farhan sk-1234567890abcdefghijklmnop"},
                    "status": "completed",
                },
            ]
        },
    )

    learner = SkillLearner()
    proposed = learner.propose_from_completed_task(completed_task, tool_registry=reg)
    serialized = proposed.model_dump_json()
    assert "sk-1234567890abcdefghijklmnop" not in serialized
    assert "Farhan" not in serialized
    assert proposed.source == SkillSource.LEARNED
    assert "{{input." in serialized
    assert len(proposed.tests) == 1

    rec = await svc.register_skill(account_id=acc_id, owner_id=acc_id, definition=proposed)
    assert rec.trust_state == SkillTrustState.UNTRUSTED
    assert rec.enabled is False

    # Cannot execute learned skill until user approves & enables
    with pytest.raises(SkillSecurityError):
        await svc.execute_skill(account_id=acc_id, owner_id=acc_id, skill_id=proposed.skill_id, inputs={})
    await engine.dispose()


def test_phase9_rest_api_lifecycle_multitenant_isolation_and_tools_registered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    db_file = tmp_path / "api_skills.db"
    db_url = f"sqlite+aiosqlite:///{db_file.as_posix()}"
    monkeypatch.setenv("SUNDAY_TASK_STORE", "memory")
    monkeypatch.setenv("SUNDAY_DATABASE_URL", db_url)
    monkeypatch.setattr(app_mod.settings, "database_url", db_url)

    from sunday.db.connection import get_session_factory, init_engine, reset_engine
    reset_engine()
    init_engine(db_url)
    factory = get_session_factory()

    async def _init_tables():
        async with factory() as _s:
            async with _s.bind.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)

    asyncio.run(_init_tables())
    app_mod._skill_service = None
    app_mod._skill_session_factory = None
    token_store._tokens.clear()
    tok_a = token_store.generate_token("skill-tenant-a")
    tok_b = token_store.generate_token("skill-tenant-b")
    hdr_a = {"Authorization": f"Bearer {tok_a}"}
    hdr_b = {"Authorization": f"Bearer {tok_b}"}
    client = TestClient(app_mod.app)

    skill_payload = _echo_clock_skill(skill_id="api.echo_clock").model_dump(mode="json")
    create_res = client.post("/skills", json=skill_payload, headers=hdr_a)
    assert create_res.status_code == 200
    assert create_res.json()["lifecycle_state"] == "discovered"

    # Tenant B cannot list, inspect, validate, approve, enable, execute, or delete Tenant A's skill
    assert client.get("/skills", headers=hdr_b).json()["skills"] == []
    assert client.get("/skills/api.echo_clock", headers=hdr_b).status_code == 404
    assert client.post("/skills/api.echo_clock/validate", headers=hdr_b).status_code == 404
    assert client.post("/skills/api.echo_clock/approve", headers=hdr_b).status_code == 404
    assert client.post("/skills/api.echo_clock/enable", headers=hdr_b).status_code == 404
    assert client.post("/skills/api.echo_clock/execute", json={"inputs": {}}, headers=hdr_b).status_code == 404
    assert client.delete("/skills/api.echo_clock", headers=hdr_b).status_code == 404

    # Tenant A full lifecycle via API
    assert client.get("/skills", headers=hdr_a).json()["skills"][0]["skill_id"] == "api.echo_clock"
    assert client.post("/skills/api.echo_clock/validate", headers=hdr_a).status_code == 200
    assert client.post("/skills/api.echo_clock/approve", headers=hdr_a).status_code == 200
    assert client.post("/skills/api.echo_clock/enable", headers=hdr_a).status_code == 200

    exec_res = client.post(
        "/skills/api.echo_clock/execute",
        json={"inputs": {"greeting": "API Phase 9"}},
        headers=hdr_a,
    )
    assert exec_res.status_code == 200
    body = exec_res.json()
    assert body["success"] is True
    assert body["step_outcomes"][1]["output"]["echoed"] == "API Phase 9"

    assert client.post("/skills/api.echo_clock/disable", headers=hdr_a).status_code == 200
    assert client.delete("/skills/api.echo_clock", headers=hdr_a).status_code == 200

    # ToolRegistry & CapabilityRegistry verification
    reg = create_default_tool_registry()
    for tid in ("skills.list", "skills.inspect"):
        tool = reg.get(tid)
        assert tool is not None
        assert tool.execution_location == ExecutionLocation.CLOUD

    cap_reg = CapabilityRegistry()
    cap_reg.discover_builtin_capabilities(tool_registry=reg)
    cap = cap_reg.get("skills.workflows")
    assert cap is not None
    assert "skills.list" in cap.tools
    assert "skills.inspect" in cap.tools
    reset_engine()
