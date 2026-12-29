"""Enforcement-layer security, autonomy, tenant isolation, and OFFLINE LOCK gates (Item F)."""

from __future__ import annotations

import os
import socket
import uuid
from pathlib import Path
import pytest

from sunday.browser.network_guard import BrowserNetworkError, BrowserNetworkGuard
from sunday.cognition.schemas import ActionProposal
from sunday.core.network_policy import NetworkEgressBlockedError, network_policy
from sunday.core.windows_firewall import SocketInterceptor
from sunday.devices.repository import SqlDeviceRepository
from sunday.files.path_safety import PathSafetyError, PathSafetyGuard
from sunday.intelligence.modes import OfflineLock
from sunday.security.permission_broker import ApprovalDecision, PermissionBroker, PolicyDecision
from sunday.tools import create_default_tool_registry


@pytest.mark.asyncio
async def test_cross_tenant_isolation_and_revoked_device_rejection(tmp_path: Path):
    """Verify multi-tenant device ownership strictly isolates Tenant A vs Tenant B and rejects revoked credentials."""
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from sunday.db.models import Base

    db_url = f"sqlite+aiosqlite:///{(tmp_path / 'isolation.db').as_posix()}"
    engine = create_async_engine(db_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)

    repo = SqlDeviceRepository(factory)
    tenant_a = uuid.uuid4()
    tenant_b = uuid.uuid4()

    ch_id, ch_sec, _ = await repo.create_challenge(tenant_a)
    dev_a, cred_a = await repo.enroll(tenant_a, ch_id, ch_sec, "TenantA-PC")

    # Tenant A sees its device; Tenant B does NOT
    devs_a = await repo.list_devices_detailed(tenant_a)
    devs_b = await repo.list_devices_detailed(tenant_b)
    assert len(devs_a) == 1 and devs_a[0]["id"] == str(dev_a.id)
    assert len(devs_b) == 0

    # Valid auth works
    authed = await repo.authenticate(uuid.UUID(str(dev_a.id)), cred_a, dev_a.credential_epoch)
    assert str(authed.account_id) == str(tenant_a)

    # Revoke and confirm immediate authentication rejection
    await repo.revoke(tenant_a, uuid.UUID(str(dev_a.id)))
    with pytest.raises(ValueError, match="rejected"):
        await repo.authenticate(uuid.UUID(str(dev_a.id)), cred_a, dev_a.credential_epoch)

    await engine.dispose()


def test_paired_restricted_vs_full_autonomy_on_identical_target(tmp_path: Path):
    """Compare RESTRICTED vs FULL_AUTONOMY using the identical mutating target, plus proposal tamper rejection."""
    approved_root = tmp_path / "workspace"
    approved_root.mkdir()
    target_file = approved_root / "artifact.txt"
    target_file.write_text("initial", encoding="utf-8")

    broker = PermissionBroker(create_default_tool_registry())
    task_id = uuid.uuid4()
    proposal = ActionProposal(
        tool_id="files.write",
        arguments={"path": str(target_file), "content": "updated", "overwrite": True},
        target_binding=str(target_file),
        risk_category="medium",
        side_effect=True,
        rationale="Overwrite existing artifact in approved workspace",
    )

    # 1. RESTRICTED: overwriting an existing file must require human approval (never auto-allowed)
    dec_restricted: ApprovalDecision = broker.check_tool(
        proposal,
        context={
            "operating_mode": "local",
            "autonomy_mode": "restricted",
            "device_id": "local-pc",
            "task_id": str(task_id),
            "target_exists": True,
        },
    )
    assert dec_restricted.decision == PolicyDecision.REQUIRE_APPROVAL
    approval_id = uuid.UUID(dec_restricted.metadata["approval_id"])
    approved_rec = broker.approval_store.approve(approval_id)

    # 2. FULL_AUTONOMY: overwriting an existing file also requires bound explicit approval (Phase 1)
    dec_full: ApprovalDecision = broker.check_tool(
        proposal,
        context={"operating_mode": "local", "autonomy_mode": "full_autonomy", "device_id": "local-pc"},
    )
    assert dec_full.decision == PolicyDecision.REQUIRE_APPROVAL

    # 3. Tamper test: using the approved receipt after mutating arguments must be DENIED by PermissionBroker
    mutated = proposal.model_copy(update={"arguments": {"path": str(target_file), "content": "TAMPERED_PAYLOAD", "overwrite": True}})
    dec_tampered = broker.check_tool(
        mutated,
        context={
            "operating_mode": "local",
            "autonomy_mode": "restricted",
            "device_id": "local-pc",
            "task_id": str(task_id),
            "approval_id": str(approval_id),
            "approval_receipt": approved_rec.approval_receipt,
            "target_exists": True,
        },
    )
    assert dec_tampered.decision == PolicyDecision.DENY
    assert dec_tampered.metadata.get("code") == "proposal_hash_mismatch"

    # 4. Structural path boundary still blocks protected OS / outside-root traversal even in FULL_AUTONOMY
    guard = PathSafetyGuard(approved_roots=[approved_root])
    with pytest.raises(PathSafetyError):
        guard.resolve_and_validate(str(approved_root / ".." / "escape.txt"), must_exist=False)
    protected_os_path = r"C:\Windows\System32\drivers\etc\hosts" if os.name == "nt" else "/etc/passwd"
    with pytest.raises(PathSafetyError):
        guard.resolve_and_validate(protected_os_path, must_exist=False)


def test_offline_lock_enforcement_layer_blocks_real_socket_and_browser_guard(tmp_path: Path, monkeypatch):
    """Prove OFFLINE LOCK blocks real TCP socket egress via SocketInterceptor and URL validation."""
    monkeypatch.setenv("SUNDAY_SECURITY_STATE_FILE", str(tmp_path / "sec_lock.json"))
    network_policy.state_store.save(OfflineLock.LOCKED, reason="remediation_test_lock")
    SocketInterceptor.set_active(True)
    try:
        # 1. Real OS socket wrapper must fail closed without touching internet
        with pytest.raises((NetworkEgressBlockedError, socket.gaierror)):
            socket.create_connection(("1.1.1.1", 443), timeout=1.0)

        # 2. BrowserNetworkGuard must also refuse external HTTPS while OFFLINE LOCKED
        guard = BrowserNetworkGuard(dns_resolver=lambda h, p=80: ["93.184.216.34"])
        with pytest.raises((BrowserNetworkError, NetworkEgressBlockedError)):
            guard.validate_url("https://example.org/test")
    finally:
        SocketInterceptor.set_active(False)
        network_policy.state_store.save(OfflineLock.UNLOCKED, reason="remediation_test_cleanup")
