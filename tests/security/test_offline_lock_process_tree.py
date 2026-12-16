"""Real worker subprocess proof for OFFLINE LOCK WSS behavior.

This establishes application-level control-channel enforcement.  It reports
the Windows Firewall state separately: a non-elevated run cannot establish an
OS-level process-tree egress claim.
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

import psutil
import pytest
import uvicorn
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from sunday.core.network_policy import SecurityStateStore
from sunday.intelligence.modes import OfflineLock
from sunday.db.connection import get_session_factory
from sunday.devices.repository import SqlDeviceRepository


pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="requires Windows Credential Manager worker subprocess")
api_module = importlib.import_module("sunday.api.app")


def _unused_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _localhost_certificate(directory: Path) -> tuple[Path, Path]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    certificate = (
        x509.CertificateBuilder().subject_name(subject).issuer_name(subject)
        .public_key(key.public_key()).serial_number(x509.random_serial_number())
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


async def _wait_for(predicate, timeout: float, message: str) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if await predicate():
            return
        await asyncio.sleep(0.05)
    raise AssertionError(message)


def _established_connection(pid: int, port: int) -> bool:
    pids = {pid}
    try:
        pids.update(child.pid for child in psutil.Process(pid).children(recursive=True))
    except psutil.Error:
        return False
    for connection in psutil.net_connections(kind="tcp"):
        if connection.pid in pids and connection.status == psutil.CONN_ESTABLISHED and connection.raddr and connection.raddr.port == port:
            return True
    return False


@pytest.mark.asyncio
async def test_worker_disconnects_stays_alive_and_reconnects_from_durable_offline_lock(monkeypatch: pytest.MonkeyPatch) -> None:
    if not os.environ.get("SUNDAY_DATABASE_URL", "").startswith("postgresql"):
        pytest.skip("requires authenticated PostgreSQL SUNDAY_DATABASE_URL")

    worker_root = Path(__file__).parents[2] / "apps" / "pc-worker"
    sys.path.insert(0, str(worker_root))
    from sunday_worker.security import delete_device_credential, store_device_credential

    # Security async tests before this one may have used a distinct Windows
    # event loop. Never borrow a pool whose asyncpg sockets are loop-bound to
    # that closed loop.
    from sunday.db import connection as db_connection
    db_connection.reset_engine()
    repository = SqlDeviceRepository(get_session_factory())
    account = uuid4()
    challenge_id, challenge_secret, _ = await repository.create_challenge(account)
    device, credential = await repository.enroll(account, challenge_id, challenge_secret, "OFFLINE LOCK fixture worker")
    device_id = UUID(str(device.id))
    credential_target = f"Sunday/Test/{uuid4()}"
    store_device_credential(credential, credential_target)

    worker: subprocess.Popen[str] | None = None
    server: uvicorn.Server | None = None
    server_task: asyncio.Task[None] | None = None
    try:
        with tempfile.TemporaryDirectory(prefix="sunday-offline-lock-") as raw_temp:
            temp = Path(raw_temp)
            state_path = temp / "offline-lock-state.json"
            # The signal path is fixed before the subprocess starts.  Toggle
            # uses atomic durable writes, never a post-launch env mutation.
            monkeypatch.setenv("SUNDAY_SECURITY_STATE_FILE", str(state_path))
            lock_store = SecurityStateStore()
            lock_store.save(OfflineLock.UNLOCKED, reason="test initialization")
            cert_path, key_path = _localhost_certificate(temp)
            port = _unused_port()
            server = uvicorn.Server(uvicorn.Config(api_module.app, host="127.0.0.1", port=port, log_level="error", ssl_certfile=str(cert_path), ssl_keyfile=str(key_path)))
            server_task = asyncio.create_task(server.serve())
            await _wait_for(lambda: asyncio.sleep(0, result=server.started), 5, "TLS Uvicorn did not start")

            env = os.environ.copy()
            env["PYTHONPATH"] = os.pathsep.join([str(Path(__file__).parents[2] / "backend"), str(worker_root), env.get("PYTHONPATH", "")])
            env.update({
                "SUNDAY_WORKER_CLOUD_URL": f"wss://127.0.0.1:{port}/devices/connect",
                "SUNDAY_WORKER_DEVICE_ID": str(device_id),
                "SUNDAY_WORKER_CREDENTIAL_EPOCH": "1",
                "SUNDAY_WORKER_CREDENTIAL_TARGET": credential_target,
                "SUNDAY_WORKER_TLS_CA_FILE": str(cert_path),
                "SUNDAY_SECURITY_STATE_FILE": str(state_path),
            })
            worker = subprocess.Popen([sys.executable, "-m", "sunday_worker.main"], cwd=str(worker_root), env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

            async def connected() -> bool:
                async with api_module._device_connections_lock:
                    return device_id in api_module._device_connections and _established_connection(worker.pid, port)

            await _wait_for(connected, 15, "worker did not establish authenticated WSS")
            assert worker.poll() is None

            lock_store.save(OfflineLock.LOCKED, reason="real subprocess OFFLINE LOCK test")

            async def disconnected() -> bool:
                async with api_module._device_connections_lock:
                    return device_id not in api_module._device_connections and not _established_connection(worker.pid, port)

            await _wait_for(disconnected, 5, "OFFLINE LOCK did not close established worker WSS within five seconds")
            assert worker.poll() is None, "OFFLINE LOCK must not terminate the worker process"

            # Five one-second backoff windows: the worker stays alive but must
            # not reopen the cloud connection while the durable signal is locked.
            for _ in range(5):
                await asyncio.sleep(1)
                assert worker.poll() is None
                assert not await connected(), "worker reconnected while OFFLINE LOCK remained active"

            lock_store.save(OfflineLock.UNLOCKED, reason="real subprocess unlock test")
            await _wait_for(connected, 15, "worker did not reconnect after durable OFFLINE LOCK release")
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
        # pytest's Windows async tests use separate event loops; do not leave
        # this test's asyncpg sockets attached to the next test's loop.
        from sunday.db import connection as db_connection
        if db_connection._engine is not None:
            await db_connection._engine.dispose()
        db_connection.reset_engine()


@pytest.mark.asyncio
async def test_packaged_worker_exe_disconnects_and_reconnects_from_durable_offline_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify the packaged sunday-pc-worker.exe PE binary enforces OFFLINE LOCK over TLS/WSS."""
    if not os.environ.get("SUNDAY_DATABASE_URL", "").startswith("postgresql"):
        pytest.skip("requires authenticated PostgreSQL SUNDAY_DATABASE_URL")

    from sunday.core.windows_firewall import WindowsFirewallManager
    exe_path = WindowsFirewallManager.get_packaged_worker_executable()
    if not exe_path:
        pytest.skip("packaged sunday-pc-worker.exe not built")

    worker_root = Path(__file__).parents[2] / "apps" / "pc-worker"
    sys.path.insert(0, str(worker_root))
    from sunday_worker.security import delete_device_credential, store_device_credential

    from sunday.db import connection as db_connection
    db_connection.reset_engine()
    repository = SqlDeviceRepository(get_session_factory())
    account = uuid4()
    challenge_id, challenge_secret, _ = await repository.create_challenge(account)
    device, credential = await repository.enroll(account, challenge_id, challenge_secret, "Packaged Worker EXE")
    device_id = UUID(str(device.id))
    credential_target = f"Sunday/Test/{uuid4()}"
    store_device_credential(credential, credential_target)

    worker: subprocess.Popen[str] | None = None
    server: uvicorn.Server | None = None
    server_task: asyncio.Task[None] | None = None
    try:
        with tempfile.TemporaryDirectory(prefix="sunday-exe-offline-") as raw_temp:
            temp = Path(raw_temp)
            state_path = temp / "offline-lock-state.json"
            cache_path = temp / "worker-cache.enc"
            monkeypatch.setenv("SUNDAY_SECURITY_STATE_FILE", str(state_path))
            lock_store = SecurityStateStore()
            lock_store.save(OfflineLock.UNLOCKED, reason="test init")
            cert_path, key_path = _localhost_certificate(temp)
            port = _unused_port()
            server = uvicorn.Server(uvicorn.Config(api_module.app, host="127.0.0.1", port=port, log_level="error", ssl_certfile=str(cert_path), ssl_keyfile=str(key_path)))
            server_task = asyncio.create_task(server.serve())
            await _wait_for(lambda: asyncio.sleep(0, result=server.started), 5, "TLS Uvicorn did not start")

            env = os.environ.copy()
            env.update({
                "SUNDAY_WORKER_CLOUD_URL": f"wss://127.0.0.1:{port}/devices/connect",
                "SUNDAY_WORKER_DEVICE_ID": str(device_id),
                "SUNDAY_WORKER_CREDENTIAL_EPOCH": "1",
                "SUNDAY_WORKER_CREDENTIAL_TARGET": credential_target,
                "SUNDAY_WORKER_TLS_CA_FILE": str(cert_path),
                "SUNDAY_SECURITY_STATE_FILE": str(state_path),
                "SUNDAY_WORKER_CACHE_PATH": str(cache_path),
            })
            worker = subprocess.Popen([exe_path], cwd=str(worker_root), env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

            async def connected() -> bool:
                async with api_module._device_connections_lock:
                    return device_id in api_module._device_connections and _established_connection(worker.pid, port)

            await _wait_for(connected, 15, "packaged worker .exe did not establish authenticated WSS")
            assert worker.poll() is None

            lock_store.save(OfflineLock.LOCKED, reason="packaged worker OFFLINE LOCK test")

            async def disconnected() -> bool:
                async with api_module._device_connections_lock:
                    return device_id not in api_module._device_connections and not _established_connection(worker.pid, port)

            await _wait_for(disconnected, 5, "OFFLINE LOCK did not close packaged worker WSS")
            assert worker.poll() is None

            lock_store.save(OfflineLock.UNLOCKED, reason="packaged worker unlock test")
            await _wait_for(connected, 15, "packaged worker .exe did not reconnect after unlock")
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
        delete_device_credential(f"Sunday/WorkerCacheKey/{device_id}")
        from sunday.db import connection as db_connection
        if db_connection._engine is not None:
            await db_connection._engine.dispose()
        db_connection.reset_engine()
