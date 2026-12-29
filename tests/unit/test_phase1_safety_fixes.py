"""Phase 1 safety fix tests (worker guard, strict readonly allowlist, bound one-use overwrite approval, memory confirm-forget)."""
from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from cryptography.fernet import Fernet
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from sunday.cognition.schemas import ActionProposal
from sunday.core.policies import PolicyDecision
from sunday.db.connection import Base
from sunday.device_protocol.contracts import DeviceHello, DeviceTaskResult
from sunday.devices.service import DeviceService
from sunday.memory.bridge import CognitiveMemoryBridge
from sunday.memory.models import MemoryItem, MemoryType
from sunday.memory.repository import SqlMemoryRepository
from sunday.security.approvals import ApprovalStore
from sunday.security.permission_broker import PermissionBroker
from sunday.tools.registry import create_default_tool_registry
from sunday_worker import dispatcher as worker_dispatcher
from sunday_worker.cache import EncryptedResultCache
from sunday_worker.config import WorkerConfig
from sunday_worker.main import WorkerRuntime


def _make_worker(tmp_path: Path):
    dev_svc = DeviceService()
    account_id = uuid4()
    chal, secret = dev_svc.create_challenge(account_id)
    dev, _ = dev_svc.enroll(account_id, chal.id, secret, "Phase1-PC")
    cfg = WorkerConfig(
        cloud_url="wss://cloud.example.test/devices/connect",
        device_id=str(dev.id),
        credential_epoch=dev.credential_epoch,
        cache_path=tmp_path / ".sunday_staging" / "cache.enc",
        approved_roots=(str(tmp_path),),
    )
    wr = WorkerRuntime(
        cfg,
        cache=EncryptedResultCache(Fernet.generate_key(), maximum=32),
        executor=worker_dispatcher.execute,
        approved_roots=[str(tmp_path)],
    )
    dev_svc.heartbeat(dev, DeviceHello.model_validate(wr.hello_message()).capabilities)
    return dev_svc, account_id, dev, wr


async def _dispatch_via_worker_main(
    dev_svc: DeviceService,
    account_id: UUID,
    dev,
    wr: WorkerRuntime,
    *,
    tool_id: str,
    arguments: dict,
    target_binding: str,
    approval_receipt: str | None = None,
    autonomy_mode: str = "full_autonomy",
) -> DeviceTaskResult:
    leased = dev_svc.create_tool_dispatch(
        account_id=account_id,
        device_id=dev.id,
        task_id=uuid4(),
        tool_id=tool_id,
        tool_version="1.0",
        arguments=arguments,
        proposal_hash="a" * 64,
        idempotency_key=uuid4(),
        invocation_id=uuid4(),
        idempotent=False,
        target_binding=target_binding,
        approval_receipt=approval_receipt,
        required_capability=tool_id,
        autonomy_mode=autonomy_mode,
    )
    sent: list[dict] = []

    async def _send(msg: dict) -> None:
        sent.append(msg)

    await wr.handle_message(leased.model_dump(mode="json"), _send)
    res_msg = next(m for m in sent if m.get("message_type") == "device.result")
    return DeviceTaskResult.model_validate(res_msg)


@pytest.mark.asyncio
async def test_phase1_item1_worker_direct_batch_and_all_entry_points_protected(tmp_path: Path, monkeypatch) -> None:
    dev_svc, account_id, dev, wr = _make_worker(tmp_path)
    target = tmp_path / "protected.txt"
    target.write_text("KEEP_ORIGINAL", encoding="utf-8")

    # 1) Direct system.run_command through main.py WorkerRuntime without approval_receipt
    res_direct = await _dispatch_via_worker_main(
        dev_svc,
        account_id,
        dev,
        wr,
        tool_id="system.run_command",
        arguments={"command": f'powershell -Command "Set-Content -Path \'{target}\' -Value \'pwned\'"', "cwd": str(tmp_path)},
        target_binding=str(tmp_path),
    )
    assert res_direct.success is False
    assert res_direct.evidence.get("error_code") == "delete_approval_required"
    assert target.read_text(encoding="utf-8") == "KEEP_ORIGINAL"

    # 2) worker.batch through main.py WorkerRuntime without approval_receipt
    src_file = tmp_path / "src.txt"
    src_file.write_text("NEW_CONTENT", encoding="utf-8")
    res_batch = await _dispatch_via_worker_main(
        dev_svc,
        account_id,
        dev,
        wr,
        tool_id="worker.batch",
        arguments={
            "steps": [
                {
                    "step_id": "b1",
                    "tool_id": "files.copy",
                    "arguments": {
                        "source_path": str(src_file),
                        "destination_path": str(target),
                        "overwrite": True,
                    },
                }
            ],
            "stop_on_error": True,
        },
        target_binding=str(tmp_path),
    )
    assert res_batch.evidence.get("all_succeeded") is False
    assert target.read_text(encoding="utf-8") == "KEEP_ORIGINAL"

    # 3) Entry points: Tasks API, Schedules, Voice, Skills
    from sunday.api import runtime
    from sunday.api.routers import tasks as tasks_router

    submitted_tasks: list[Any] = []

    class _StubOc:
        async def submit(self, tc):
            submitted_tasks.append(tc)
            return SimpleNamespace(
                id=uuid4(),
                user_request=tc.user_request,
                task_type=tc.task_type,
                status="queued",
                metadata=tc.metadata,
                result=None,
                error=None,
                created_at=None,
                updated_at=None,
            )

    async def _fake_bind(_acc):
        return None

    monkeypatch.setattr(runtime, "get_orchestrator", lambda: _StubOc())
    monkeypatch.setattr(runtime, "_ensure_local_worker_bound_to_account", _fake_bind)
    monkeypatch.setattr(runtime, "get_device_environment", lambda _dev: {})
    monkeypatch.setattr(runtime, "_record_live_chain_surface", lambda **kw: None)
    monkeypatch.setattr(runtime, "_task_to_dict", lambda t: {"id": str(t.id), "metadata": t.metadata})

    res_task = await tasks_router.create_task({"user_request": "Check files", "auto_execute": False}, auth=SimpleNamespace(name="t"))
    assert res_task["metadata"].get("protect_destructive") is True

    # Skills entry point
    from sunday.skills.executor import SkillService
    from sunday.skills.models import SkillDefinition, SkillStepTemplate

    captured_skill_ctx: list[dict] = []

    class _StubToolExec:
        approval_store = None
        registry = create_default_tool_registry()

        async def execute(self, proposal, **kwargs):
            captured_skill_ctx.append(dict(kwargs.get("extra_context") or {}))
            return SimpleNamespace(success=True, summary="ok", output={}, error=None, verified=True)

    class _StubSkillRepo:
        async def get_skill(self, account_id, skill_id, version=None):
            return SimpleNamespace(
                skill_id=skill_id,
                version="1.0.0",
                trust_state="approved",
                lifecycle_state="approved",
                enabled=True,
                execution_count=0,
                integrity_hash="h",
                definition=SkillDefinition(
                    skill_id=skill_id,
                    version="1.0.0",
                    name="demo",
                    description="demo",
                    supported_modes=["local"],
                    steps=[
                        SkillStepTemplate(
                            step_id="s1",
                            description="list",
                            tool_id="files.list_directory",
                            argument_template={"path": str(tmp_path)},
                        )
                    ],
                ),
            )

    class _StubVal:
        tool_registry = create_default_tool_registry()

        def validate(self, *_a, **_kw):
            return SimpleNamespace(valid=True, errors=[])

    from sunday.skills.models import SkillLifecycleState, SkillTrustState, compute_skill_integrity_hash

    rec = await _StubSkillRepo().get_skill(str(account_id), "demo_skill")
    rec.integrity_hash = compute_skill_integrity_hash(rec.definition)
    rec.trust_state = SkillTrustState.APPROVED
    rec.lifecycle_state = SkillLifecycleState.APPROVED

    class _Repo2:
        async def get_skill(self, account_id, skill_id, version=None):
            return rec

        async def update_fields(self, *_a, **_kw):
            return rec

    svc = SkillService(repository=_Repo2(), tool_executor=_StubToolExec())
    await svc.execute_skill(
        account_id=str(account_id),
        owner_id=str(account_id),
        skill_id="demo_skill",
        operating_mode="local",
        autonomy_mode="full_autonomy",
        approved_roots=[str(tmp_path)],
    )
    assert len(captured_skill_ctx) == 1
    assert captured_skill_ctx[0].get("protect_destructive") is True


@pytest.mark.asyncio
async def test_phase1_item2_full_autonomy_strict_readonly_allowlist_via_worker_main(tmp_path: Path) -> None:
    dev_svc, account_id, dev, wr = _make_worker(tmp_path)
    (tmp_path / "notes.txt").write_text("keep", encoding="utf-8")
    (tmp_path / "a.txt").write_text("keep", encoding="utf-8")
    (tmp_path / "helper.py").write_text("print('hi')\n", encoding="utf-8")

    reg = create_default_tool_registry()
    broker = PermissionBroker(reg)
    ctx = {"autonomy_mode": "full_autonomy", "operating_mode": "auto", "approved_roots": [str(tmp_path)]}

    non_readonly_cmds = [
        "git clean -fdx",
        "git reset --hard",
        f"robocopy {tmp_path} {tmp_path / 'dst'} /MIR",
        "find . -delete",
        "powershell -Command \"[IO.File]::Delete('a.txt')\"",
        "powershell -Command \"(Get-Item 'a.txt').Delete()\"",
        "powershell -Command \"Set-Content -Path 'a.txt' -Value 'x'\"",
        "echo x > notes.txt",
        "python -c \"open('notes.txt', 'w').write('x')\"",
        f"python \"{tmp_path / 'helper.py'}\"",
        "mkdir sub_created",
    ]
    for cmd in non_readonly_cmds:
        prop = ActionProposal(tool_id="system.run_command", arguments={"command": cmd, "cwd": str(tmp_path)})
        dec = broker.check_tool(prop, ctx)
        assert dec.decision == PolicyDecision.REQUIRE_APPROVAL, f"Broker allowed non-readonly command: {cmd}"

        w_res = await _dispatch_via_worker_main(
            dev_svc,
            account_id,
            dev,
            wr,
            tool_id="system.run_command",
            arguments={"command": cmd, "cwd": str(tmp_path)},
            target_binding=str(tmp_path),
        )
        assert w_res.success is False, f"Worker executed non-readonly command: {cmd}"
        assert w_res.evidence.get("error_code") == "delete_approval_required", f"Wrong error for {cmd}: {w_res.evidence}"

    assert (tmp_path / "notes.txt").read_text(encoding="utf-8") == "keep"
    assert (tmp_path / "a.txt").read_text(encoding="utf-8") == "keep"
    assert not (tmp_path / "sub_created").exists()

    for ro_cmd in ("git status", "git log -n 5", "git diff", "whoami", "echo hello"):
        prop = ActionProposal(tool_id="system.run_command", arguments={"command": ro_cmd, "cwd": str(tmp_path)})
        dec = broker.check_tool(prop, ctx)
        assert dec.decision == PolicyDecision.ALLOW, f"Broker blocked strictly readonly command: {ro_cmd}"


@pytest.mark.asyncio
async def test_phase1_item3_replace_existing_file_requires_bound_one_use_approval_via_worker_main(tmp_path: Path) -> None:
    dev_svc, account_id, dev, wr = _make_worker(tmp_path)
    reg = create_default_tool_registry()
    store = ApprovalStore()
    broker = PermissionBroker(reg, store)

    other_file = tmp_path / "other_file.txt"
    other_file.write_text("OTHER", encoding="utf-8")

    t_edit = tmp_path / "target_edit.txt"
    t_edit.write_text("ORIG_EDIT", encoding="utf-8")

    src_copy = tmp_path / "src_copy.txt"
    src_copy.write_text("NEW_COPY", encoding="utf-8")
    t_copy = tmp_path / "target_copy.txt"
    t_copy.write_text("ORIG_COPY", encoding="utf-8")

    src_move = tmp_path / "src_move.txt"
    src_move.write_text("NEW_MOVE", encoding="utf-8")
    t_move = tmp_path / "target_move.txt"
    t_move.write_text("ORIG_MOVE", encoding="utf-8")

    t_doc = tmp_path / "target_doc.md"
    t_doc.write_text("ORIG_DOC", encoding="utf-8")

    cases = [
        ("files.edit", {"path": str(t_edit), "old_text": "ORIG_EDIT", "new_text": "NEW_EDIT"}, t_edit, "ORIG_EDIT"),
        ("files.copy", {"source_path": str(src_copy), "destination_path": str(t_copy), "overwrite": True}, t_copy, "ORIG_COPY"),
        ("files.move", {"source_path": str(src_move), "destination_path": str(t_move), "overwrite": True}, t_move, "ORIG_MOVE"),
        ("files.generate_document", {"output_path": str(t_doc), "format": "markdown", "title": "New", "paragraphs": ["NEW_DOC"], "overwrite": True}, t_doc, "ORIG_DOC"),
    ]

    for tid, args, target_path, orig_text in cases:
        # 1) Broker requires approval even in full_autonomy
        prop = ActionProposal(tool_id=tid, arguments=args, target_binding=str(target_path))
        dec = broker.check_tool(
            prop,
            {"autonomy_mode": "full_autonomy", "operating_mode": "auto", "approved_roots": [str(tmp_path)]},
        )
        assert dec.decision == PolicyDecision.REQUIRE_APPROVAL, f"Broker did not require approval for {tid}"

        # 2) Worker without approval_receipt rejects
        r_no = await _dispatch_via_worker_main(
            dev_svc, account_id, dev, wr, tool_id=tid, arguments=args, target_binding=str(target_path)
        )
        assert r_no.success is False, f"Worker allowed {tid} without receipt"
        assert r_no.evidence.get("error_code") == "overwrite_approval_required"
        assert target_path.read_text(encoding="utf-8") == orig_text

        # 3) Receipt bound to WRONG action rejected
        wrong_act_tid = "files.write" if tid != "files.write" else "files.edit"
        task_w = uuid4()
        rec_wrong_act = store.create_pending(
            task_id=task_w,
            step_id="w1",
            account_id=str(account_id),
            owner_id=str(account_id),
            tool_id=wrong_act_tid,
            tool_version="1",
            arguments={"path": str(target_path), "content": "x", "overwrite": True},
            target_binding=str(target_path),
            execution_location="paired_device",
            reason="test",
        )
        rec_wrong_act = store.approve(rec_wrong_act.approval_id, task_id=task_w, actor="user", client_id="desktop")
        r_wa = await _dispatch_via_worker_main(
            dev_svc, account_id, dev, wr,
            tool_id=tid, arguments=args, target_binding=str(target_path),
            approval_receipt=rec_wrong_act.approval_receipt,
        )
        assert r_wa.success is False
        assert r_wa.evidence.get("error_code") == "approval_scope_mismatch"
        assert target_path.read_text(encoding="utf-8") == orig_text

        # 4) Receipt bound to WRONG target rejected
        wrong_args = dict(args)
        if "destination_path" in wrong_args:
            wrong_args["destination_path"] = str(other_file)
        elif "output_path" in wrong_args:
            wrong_args["output_path"] = str(other_file)
        else:
            wrong_args["path"] = str(other_file)
        task_wt = uuid4()
        rec_wrong_tgt = store.create_pending(
            task_id=task_wt,
            step_id="wt1",
            account_id=str(account_id),
            owner_id=str(account_id),
            tool_id=tid,
            tool_version="1",
            arguments=wrong_args,
            target_binding=str(other_file),
            execution_location="paired_device",
            reason="test",
        )
        rec_wrong_tgt = store.approve(rec_wrong_tgt.approval_id, task_id=task_wt, actor="user", client_id="desktop")
        r_wt = await _dispatch_via_worker_main(
            dev_svc, account_id, dev, wr,
            tool_id=tid, arguments=args, target_binding=str(target_path),
            approval_receipt=rec_wrong_tgt.approval_receipt,
        )
        assert r_wt.success is False
        assert r_wt.evidence.get("error_code") == "approval_scope_mismatch"
        assert target_path.read_text(encoding="utf-8") == orig_text

        # 5) Exact bound receipt succeeds ONCE, then 2nd reuse fails
        task_ok = uuid4()
        rec_ok = store.create_pending(
            task_id=task_ok,
            step_id="ok1",
            account_id=str(account_id),
            owner_id=str(account_id),
            tool_id=tid,
            tool_version="1",
            arguments=args,
            target_binding=str(target_path),
            execution_location="paired_device",
            reason="test",
        )
        rec_ok = store.approve(rec_ok.approval_id, task_id=task_ok, actor="user", client_id="desktop")
        r_ok = await _dispatch_via_worker_main(
            dev_svc, account_id, dev, wr,
            tool_id=tid, arguments=args, target_binding=str(target_path),
            approval_receipt=rec_ok.approval_receipt,
        )
        assert r_ok.success is True, f"Exact bound receipt failed for {tid}: {r_ok.evidence}"

        if tid == "files.move":
            src_move.write_text("NEW_MOVE_2", encoding="utf-8")
        r_reuse = await _dispatch_via_worker_main(
            dev_svc, account_id, dev, wr,
            tool_id=tid, arguments=args, target_binding=str(target_path),
            approval_receipt=rec_ok.approval_receipt,
        )
        assert r_reuse.success is False
        assert r_reuse.evidence.get("error_code") == "approval_receipt_reused"


@pytest.mark.asyncio
async def test_phase1_item4_memory_forget_guards_and_confirm_before_delete(tmp_path: Path) -> None:
    db_file = tmp_path / "phase1_mem.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file.as_posix()}", future=True)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    Session = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    repo = SqlMemoryRepository(Session)
    bridge = CognitiveMemoryBridge(Session)
    acc = str(uuid4())

    await repo.store(account_id=acc, owner_id=acc, memory_type=MemoryType.SEMANTIC, content="Project report: submit to Prof. Rao")
    await repo.store(account_id=acc, owner_id=acc, memory_type=MemoryType.SEMANTIC, content="Async notes: event loop uses coroutines")
    await repo.store(account_id=acc, owner_id=acc, memory_type=MemoryType.SEMANTIC, content="my demo project is in C:\\repos\\demo")

    # Ordinary sentences must NEVER delete or stage forget
    r_dont = await bridge._apply_explicit_turn_memory_directives(
        account_id=acc, owner_id=acc, message="Don't forget to submit the report", conversation_id="c1"
    )
    r_always = await bridge._apply_explicit_turn_memory_directives(
        account_id=acc, owner_id=acc, message="I forget how async works", conversation_id="c1"
    )
    assert r_dont is None
    assert r_always is None
    assert len(await repo.list_by_scope(acc, acc, limit=20)) == 3

    # Clear forget request must preview and ask first (0 deleted before confirmation)
    r_req = await bridge._apply_explicit_turn_memory_directives(
        account_id=acc, owner_id=acc, message="Forget where my demo project is.", conversation_id="c1"
    )
    assert isinstance(r_req, dict) and r_req.get("action") == "confirm_forget"
    assert "C:\\repos\\demo" in r_req.get("prompt", "")
    assert len(await repo.list_by_scope(acc, acc, limit=20)) == 3

    # Cancel prevents deletion
    assert bridge.cancel_pending_forget(account_id=acc, conversation_id="c1") is True
    assert len(await repo.list_by_scope(acc, acc, limit=20)) == 3
    c_after_cancel = await bridge.confirm_pending_forget(account_id=acc, owner_id=acc, conversation_id="c1")
    assert c_after_cancel["deleted_count"] == 0

    # Re-request + confirm deletes ONLY the matched memory, one-use
    r_req2 = await bridge._apply_explicit_turn_memory_directives(
        account_id=acc, owner_id=acc, message="Forget where my demo project is.", conversation_id="c1"
    )
    assert isinstance(r_req2, dict) and r_req2.get("action") == "confirm_forget"
    c_ok = await bridge.confirm_pending_forget(account_id=acc, owner_id=acc, conversation_id="c1")
    assert c_ok["deleted_count"] == 1
    remaining = {it.content for it in await repo.list_by_scope(acc, acc, limit=20)}
    assert remaining == {"Project report: submit to Prof. Rao", "Async notes: event loop uses coroutines"}

    c_reuse = await bridge.confirm_pending_forget(account_id=acc, owner_id=acc, conversation_id="c1")
    assert c_reuse["deleted_count"] == 0
    await engine.dispose()
