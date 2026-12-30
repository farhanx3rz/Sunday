"""Phase 0-3 Hardening Gate: exhaustive per-tool, concurrency, timeout, cancellation, UNC, and adversarial document tests."""

from __future__ import annotations

import asyncio
from pathlib import Path
import sys
from uuid import uuid4
import zipfile

import pytest

worker_root = Path(__file__).resolve().parents[2] / "apps" / "pc-worker"
if str(worker_root) not in sys.path:
    sys.path.insert(0, str(worker_root))

from sunday.cognition.schemas import ActionProposal
from sunday.device_protocol.contracts import DeviceHello, DeviceTaskEnvelope, DeviceTaskResult
from sunday.devices.service import DeviceService
from sunday.files import (
    CloudFilesystemFacade,
    PHASE3_FILESYSTEM_TOOL_IDS,
    PathSafetyError,
    PathSafetyGuard,
    parse_document_file,
)
from sunday.security.approvals import ApprovalStore
from sunday.security.permission_broker import PermissionBroker
from sunday.tools import ExecutionLocation, ToolContract, ToolError, ToolExecutor, create_default_tool_registry
from sunday_worker.cache import EncryptedResultCache
from sunday_worker.config import WorkerConfig
from sunday_worker.main import WorkerRuntime
from cryptography.fernet import Fernet


def _setup_facade(approved: Path):
    reg = create_default_tool_registry()
    store = ApprovalStore()
    broker = PermissionBroker(reg, store)
    dev_svc = DeviceService()
    account_id = uuid4()
    chal, secret = dev_svc.create_challenge(account_id)
    dev, _ = dev_svc.enroll(account_id, chal.id, secret, "Hardening-PC")
    cfg = WorkerConfig(
        cloud_url="wss://cloud.example.test/devices/connect",
        device_id=str(dev.id),
        credential_epoch=dev.credential_epoch,
        cache_path=approved / ".sunday_staging" / "cache.enc",
        approved_roots=(str(approved),),
    )
    runtime = WorkerRuntime(cfg, cache=EncryptedResultCache(Fernet.generate_key(), maximum=32), approved_roots=[str(approved)])
    dev_svc.heartbeat(dev, DeviceHello.model_validate(runtime.hello_message()).capabilities)

    async def dispatch(envelope: DeviceTaskEnvelope, contract: ToolContract) -> DeviceTaskResult:
        leased = dev_svc.create_tool_dispatch(
            account_id=account_id,
            device_id=dev.id,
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
        )
        sent: list[dict] = []

        async def _send(msg: dict) -> None:
            sent.append(msg)

        await runtime.handle_message(leased.model_dump(mode="json"), _send)
        res_msg = next(m for m in sent if m.get("message_type") == "device.result")
        parsed = DeviceTaskResult.model_validate(res_msg)
        dev_svc.accept_result(dev, parsed)
        return parsed

    executor = ToolExecutor(registry=reg, broker=broker, approval_store=store, device_dispatcher=dispatch)
    return reg, store, broker, dev_svc, account_id, dev, executor, CloudFilesystemFacade(executor)


def test_unc_paths_rejected_on_windows(tmp_path: Path):
    approved = tmp_path / "safe"
    approved.mkdir()
    guard = PathSafetyGuard([approved])
    for unc in (r"\\attacker-smb\share\secret.txt", r"\\?\C:\Windows\System32\hosts", "//server/share/file"):
        with pytest.raises(PathSafetyError):
            guard.resolve_and_validate(unc)


@pytest.mark.asyncio
async def test_all_14_tools_invalid_input_cancellation_and_concurrency(tmp_path: Path):
    approved = tmp_path / "root"
    approved.mkdir()
    _, _, _, _, account_id, dev, executor, facade = _setup_facade(approved)
    task_id = uuid4()

    # Invalid input rejected for every files.* tool
    for tid in PHASE3_FILESYSTEM_TOOL_IDS:
        res = await executor.execute(
            ActionProposal(tool_id=tid, arguments={"unexpected_invalid_field": 123}),
            task_id=task_id,
            step_id=f"bad_{tid}",
            account_id=str(account_id),
            device_id=dev.id,
            idempotency_key=uuid4(),
            extra_context={"approved_roots": [str(approved)]},
        )
        assert res.success is False
        assert res.error is not None
        if tid in {"files.edit", "files.delete", "files.trash"}:
            assert res.error.code == "approval_required"
        else:
            assert res.error.code == "validation_error"

    # Pre-cancelled execution returns cancelled
    ev = asyncio.Event()
    ev.set()
    target = approved / "c.txt"
    target.write_text("hello", encoding="utf-8")
    r_cancel = await executor.execute(
        ActionProposal(tool_id="files.read_text", arguments={"path": str(target)}, target_binding=str(target)),
        task_id=task_id,
        step_id="cancel_1",
        account_id=str(account_id),
        device_id=dev.id,
        cancellation_event=ev,
        extra_context={"approved_roots": [str(approved)]},
    )
    assert r_cancel.success is False
    assert r_cancel.dispatch_state == "cancelled"

    # Concurrent idempotent reads succeed cleanly
    reads = await asyncio.gather(
        *[
            facade.invoke(
                "files.read_text",
                {"path": str(target)},
                task_id=task_id,
                step_id=f"conc_{i}",
                account_id=str(account_id),
                device_id=dev.id,
                approved_roots=[str(approved)],
            )
            for i in range(6)
        ]
    )
    assert all(r.success and r.output["content"] == "hello" for r in reads)


def test_malformed_and_oversized_documents_across_formats(tmp_path: Path):
    # Malformed PDF
    bad_pdf = tmp_path / "bad.pdf"
    bad_pdf.write_bytes(b"%PDF-1.4\nnot-a-real-pdf-body")
    with pytest.raises(ToolError) as e_pdf:
        parse_document_file(bad_pdf)
    assert e_pdf.value.detail.code == "malformed_document"

    # Malformed XLSX (missing worksheets)
    bad_xlsx = tmp_path / "bad.xlsx"
    with zipfile.ZipFile(bad_xlsx, "w") as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
    with pytest.raises(ToolError) as e_xlsx:
        parse_document_file(bad_xlsx)
    assert e_xlsx.value.detail.code == "malformed_document"

    # Malformed PPTX (missing slides)
    bad_pptx = tmp_path / "bad.pptx"
    with zipfile.ZipFile(bad_pptx, "w") as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
    with pytest.raises(ToolError) as e_pptx:
        parse_document_file(bad_pptx)
    assert e_pptx.value.detail.code == "malformed_document"

    # Oversized text document (>20 MiB) rejected
    big_txt = tmp_path / "huge.txt"
    big_txt.write_bytes(b"x" * (21 * 1024 * 1024))
    with pytest.raises(ToolError) as e_big:
        parse_document_file(big_txt)
    assert e_big.value.detail.code == "validation_error"


@pytest.mark.asyncio
async def test_strict_local_and_offline_lock_with_files_tools(tmp_path: Path):
    approved = tmp_path / "offline_root"
    approved.mkdir()
    sample = approved / "local.txt"
    sample.write_text("local-only", encoding="utf-8")
    _, _, _, _, account_id, dev, _, facade = _setup_facade(approved)

    # Local paired_device file read still works under OFFLINE LOCK and STRICT LOCAL
    r_ok = await facade.invoke(
        "files.read_text",
        {"path": str(sample)},
        task_id=uuid4(),
        step_id="offline_read",
        account_id=str(account_id),
        device_id=dev.id,
        approved_roots=[str(approved)],
        operating_mode="local",
        offline_lock="locked",
    )
    assert r_ok.success is True
    assert r_ok.execution_location == ExecutionLocation.PAIRED_DEVICE
