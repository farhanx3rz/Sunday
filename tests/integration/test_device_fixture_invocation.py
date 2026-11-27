"""Real TLS/WSS Cloud Core-to-PC fixture cycle.

This deliberately uses a TCP Uvicorn listener and a separate PC-worker
process. It does not substitute an in-process ASGI WebSocket transport.
"""
from __future__ import annotations

import asyncio
import importlib
import ipaddress
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
from uuid import UUID, uuid4

import pytest
import uvicorn
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from sqlalchemy import func, select

api_module = importlib.import_module("sunday.api.app")
from sunday.db.connection import get_session_factory
from sunday.db.models import DeviceDispatch, DispatchLease, DispatchReceipt, Task
from sunday.devices.repository import SqlDeviceRepository
from sunday.device_protocol.contracts import DeviceTaskEnvelope


pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="requires Windows Credential Manager worker subprocess")


def _unused_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _localhost_certificate(directory: Path) -> tuple[Path, Path]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    certificate = (
        x509.CertificateBuilder()
        .subject_name(subject).issuer_name(subject).public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        # CUA and worker processes can observe slightly different virtual
        # clocks; retain strict trust/hostname validation but avoid a flaky
        # test certificate validity boundary.
        .not_valid_before(datetime.now(timezone.utc) - timedelta(days=2))
        .not_valid_after(datetime.now(timezone.utc) + timedelta(days=2))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(x509.KeyUsage(digital_signature=True, key_encipherment=True, key_cert_sign=True, key_agreement=False, content_commitment=False, data_encipherment=False, crl_sign=True, encipher_only=False, decipher_only=False), critical=True)
        .add_extension(x509.ExtendedKeyUsage([x509.oid.ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost"), x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), critical=False)
        .sign(key, hashes.SHA256())
    )
    cert_path, key_path = directory / "localhost-cert.pem", directory / "localhost-key.pem"
    cert_path.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL, serialization.NoEncryption()))
    return cert_path, key_path


async def _wait_for(predicate, timeout: float) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if await predicate():
            return
        await asyncio.sleep(0.05)
    raise AssertionError("timed out waiting for real WSS fixture lifecycle")


@pytest.mark.asyncio
async def test_tls_wss_fixture_worker_completes_durable_lease():
    if not os.environ.get("SUNDAY_DATABASE_URL"):
        pytest.skip("requires authenticated PostgreSQL SUNDAY_DATABASE_URL")

    # The worker credential is never placed in argv, source, output, or env.
    worker_root = Path(__file__).parents[2] / "apps" / "pc-worker"
    sys.path.insert(0, str(worker_root))
    from sunday_worker.security import delete_device_credential, store_device_credential

    repository = SqlDeviceRepository(get_session_factory())
    account = uuid4()
    challenge_id, challenge_secret, _ = await repository.create_challenge(account)
    device, credential = await repository.enroll(account, challenge_id, challenge_secret, "TLS WSS fixture worker")
    device_id = UUID(str(device.id))
    credential_target = f"Sunday/Test/{uuid4()}"
    store_device_credential(credential, credential_target)

    sessions = get_session_factory()
    task_id = uuid4()
    async with sessions() as session, session.begin():
        session.add(Task(id=str(task_id), user_request="fixture transport verification", task_type="query", status="created", task_metadata="{}", version=1, cancelled=False))

    worker: subprocess.Popen[str] | None = None
    server: uvicorn.Server | None = None
    server_task: asyncio.Task[None] | None = None
    try:
        with tempfile.TemporaryDirectory(prefix="sunday-wss-") as raw_temp:
            temp = Path(raw_temp)
            cert_path, key_path = _localhost_certificate(temp)
            port = _unused_port()
            server = uvicorn.Server(uvicorn.Config(api_module.app, host="127.0.0.1", port=port, log_level="error", ssl_certfile=str(cert_path), ssl_keyfile=str(key_path)))
            server_task = asyncio.create_task(server.serve())
            await _wait_for(lambda: asyncio.sleep(0, result=server.started), 5)

            env = os.environ.copy()
            existing_path = env.get("PYTHONPATH", "")
            env.update({
                "PYTHONPATH": os.pathsep.join([str(Path(__file__).parents[2] / "backend"), str(worker_root), existing_path]),
                "SUNDAY_WORKER_CLOUD_URL": f"wss://127.0.0.1:{port}/devices/connect",
                "SUNDAY_WORKER_DEVICE_ID": str(device_id),
                "SUNDAY_WORKER_CREDENTIAL_EPOCH": "1",
                "SUNDAY_WORKER_CREDENTIAL_TARGET": credential_target,
                "SUNDAY_WORKER_TLS_CA_FILE": str(cert_path),
                # Isolate this fixture from an operator's inherited process
                # environment; the durable state file remains the real lock source.
                "SUNDAY_OFFLINE_LOCK": "unlocked",
            })
            worker = subprocess.Popen([sys.executable, "-m", "sunday_worker.main"], cwd=str(worker_root), env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

            async def hello_connected() -> bool:
                async with api_module._device_connections_lock:
                    return device_id in api_module._device_connections
            try:
                await _wait_for(hello_connected, 10)
            except AssertionError:
                if worker.poll() is None:
                    worker.terminate()
                _, stderr = worker.communicate(timeout=2)
                pytest.fail(f"worker did not reach TLS WSS hello: {stderr[-700:]}")

            envelope = await repository.create_fixture_dispatch(account, device_id, task_id, "a" * 64, uuid4())
            sent_at = datetime.utcnow()
            async with api_module._device_connections_lock:
                await api_module._device_connections[device_id].send_text(envelope.model_dump_json())

            async def acknowledged() -> bool:
                async with sessions() as session:
                    lease = await session.get(DispatchLease, str(envelope.lease_id))
                    return bool(lease and lease.acknowledged_at)
            await _wait_for(acknowledged, 2)

            async def completed() -> bool:
                async with sessions() as session:
                    dispatch = await session.get(DeviceDispatch, str(envelope.dispatch_id))
                    lease = await session.get(DispatchLease, str(envelope.lease_id))
                    return bool(dispatch and dispatch.state == "returned" and lease and lease.completed_at)
            await _wait_for(completed, 10)

            # Re-delivery exercises worker idempotency and repository receipt
            # deduplication without granting any additional tool capability.
            async with api_module._device_connections_lock:
                await api_module._device_connections[device_id].send_text(envelope.model_dump_json())
            await asyncio.sleep(0.35)
            async with sessions() as session:
                dispatch = await session.get(DeviceDispatch, str(envelope.dispatch_id))
                lease = await session.get(DispatchLease, str(envelope.lease_id))
                receipt_count = await session.scalar(select(func.count()).select_from(DispatchReceipt).where(DispatchReceipt.dispatch_id == str(envelope.dispatch_id)))
                assert dispatch and dispatch.state == "returned" and dispatch.result_metadata
                assert lease and lease.acknowledged_at and lease.completed_at
                assert receipt_count == 2  # one Ack and one Result; duplicate Result is ignored
    finally:
        if worker:
            worker.terminate()
            try:
                worker.wait(timeout=5)
            except subprocess.TimeoutExpired:
                worker.kill()
                worker.wait(timeout=5)
        if server:
            server.should_exit = True
        if server_task:
            await asyncio.wait_for(server_task, timeout=5)
        delete_device_credential(credential_target)
        # pytest creates a fresh event loop per async test on Windows.  The
        # shared asyncpg pool must not retain this test's loop-bound sockets.
        from sunday.db import connection as db_connection
        if db_connection._engine is not None:
            await db_connection._engine.dispose()
        db_connection.reset_engine()


def test_fixture_protocol_rejects_unknown_version_and_wrong_device_before_dispatch():
    """Closed protocol and lease binding reject input before fixture execution."""
    worker_root = Path(__file__).parents[2] / "apps" / "pc-worker"
    sys.path.insert(0, str(worker_root))
    from sunday_worker.security import validate_lease

    with pytest.raises(Exception):
        DeviceTaskEnvelope(correlation_id=uuid4(), account_id=uuid4(), device_id=uuid4(), dispatch_id=uuid4(), lease_id=uuid4(), task_id=uuid4(), invocation_id=uuid4(), proposal_hash="a" * 64, idempotency_key=uuid4(), credential_epoch=1, expires_at=datetime.utcnow(), cancellation_version=1, protocol_version="2.0")

    envelope = DeviceTaskEnvelope(correlation_id=uuid4(), account_id=uuid4(), device_id=uuid4(), dispatch_id=uuid4(), lease_id=uuid4(), task_id=uuid4(), invocation_id=uuid4(), proposal_hash="a" * 64, idempotency_key=uuid4(), credential_epoch=1, expires_at=datetime.now(timezone.utc) + timedelta(minutes=1), cancellation_version=1)
    with pytest.raises(ValueError, match="device binding rejected"):
        validate_lease(envelope, uuid4(), 1)
