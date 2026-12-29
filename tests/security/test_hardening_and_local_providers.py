"""Comprehensive security, multi-tenant isolation, local provider, and worker boundary tests."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
import importlib
import pytest

app_mod = importlib.import_module("sunday.api.app")
from sunday.cognition.cycle import _resolve_natural_path_alias
from sunday.core.config import reset_settings
from sunday.core.security import token_store
from sunday.device_protocol.contracts import DeviceEnvironment, DeviceHello, DeviceTaskEnvelope
from sunday.intelligence.model_catalog import HealthStatus, ModelCapability, ModelEntry, ModelHealth
from sunday.intelligence.model_gateway import ModelGateway
from sunday.intelligence.modes import LOCAL_PROVIDERS, ModeConfig, ModeEnforcer, OfflineLock, OperatingMode, is_local_provider
from sunday.intelligence.providers.base import AuthenticationError
from sunday.intelligence.providers.openai_compatible import GrokProvider, SenseNovaProvider
from sunday.intelligence.router import PrivacyPolicyViolationError
from sunday.intelligence.types import StreamChunk
from sunday.tools.registry import create_default_tool_registry

WORKER_ROOT = Path(__file__).resolve().parents[2] / "apps" / "pc-worker"
if str(WORKER_ROOT) not in sys.path:
    sys.path.insert(0, str(WORKER_ROOT))


def _client_with_two_tokens() -> tuple[TestClient, str, str]:
    token_store._tokens.clear()
    tok_a = token_store.generate_token("tenant-alpha")
    tok_b = token_store.generate_token("tenant-beta")
    return TestClient(app_mod.app), tok_a, tok_b


def test_multitenant_task_and_status_isolation(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("SUNDAY_TASK_STORE", "memory")
    app_mod.orchestrator = None
    app_mod._orchestrator_config = None
    app_mod._tool_executor = None
    app_mod._tool_executor_config = None

    client, tok_a, tok_b = _client_with_two_tokens()
    hdr_a = {"Authorization": f"Bearer {tok_a}"}
    hdr_b = {"Authorization": f"Bearer {tok_b}"}

    # Tenant A creates a task (without auto_execute, stays queued)
    create_resp = client.post("/tasks", json={"user_request": "Tenant A secret task", "task_type": "query"}, headers=hdr_a)
    assert create_resp.status_code == 200
    task_id = create_resp.json()["id"]
    assert create_resp.json()["status"] == "queued"

    # Tenant A sees the task
    assert client.get(f"/tasks/{task_id}", headers=hdr_a).status_code == 200
    assert any(t["id"] == task_id for t in client.get("/tasks", headers=hdr_a).json()["tasks"])
    assert client.get("/system/status", headers=hdr_a).json()["tasks"]["total"] >= 1

    # Tenant B cannot list, inspect, plan, step, view approvals, pause, resume, cancel, or approve/reject Tenant A's task
    assert all(t["id"] != task_id for t in client.get("/tasks", headers=hdr_b).json()["tasks"])
    assert client.get("/system/status", headers=hdr_b).json()["tasks"]["total"] == 0
    assert client.get(f"/tasks/{task_id}", headers=hdr_b).status_code == 404
    assert client.get(f"/tasks/{task_id}/plan", headers=hdr_b).status_code == 404
    assert client.get(f"/tasks/{task_id}/steps", headers=hdr_b).status_code == 404
    assert client.get(f"/tasks/{task_id}/approvals", headers=hdr_b).status_code == 404
    assert client.post(f"/tasks/{task_id}/cancel", headers=hdr_b).status_code == 404
    assert client.post(f"/tasks/{task_id}/pause", headers=hdr_b).status_code == 404
    assert client.post(f"/tasks/{task_id}/resume", headers=hdr_b).status_code == 404
    fake_appr = str(uuid4())
    assert client.post(f"/tasks/{task_id}/approvals/{fake_appr}/approve", headers=hdr_b).status_code == 404
    assert client.post(f"/tasks/{task_id}/approvals/{fake_appr}/reject", headers=hdr_b).status_code == 404

    # Tenant A can still cancel cleanly
    cancel_a = client.post(f"/tasks/{task_id}/cancel", headers=hdr_a)
    assert cancel_a.status_code == 200
    assert cancel_a.json()["status"] == "cancelled"


@pytest.mark.asyncio
async def test_websocket_broadcast_filters_by_account_id(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("SUNDAY_TASK_STORE", "memory")
    app_mod.orchestrator = None
    app_mod._orchestrator_config = None
    oc = app_mod.get_orchestrator()

    from sunday.core.events import Event, EventType
    from sunday.core.task_models import TaskCreate, TaskType

    acc_a = uuid4()
    acc_b = uuid4()
    task_a = await oc.submit(TaskCreate(user_request="Private A", task_type=TaskType.QUERY, metadata={"account_id": str(acc_a)}))

    sent_a: list[str] = []
    sent_b: list[str] = []

    class FakeWs:
        def __init__(self, sink: list[str]) -> None:
            self.sink = sink

        async def send_text(self, msg: str) -> None:
            self.sink.append(msg)

    ws_a = FakeWs(sent_a)
    ws_b = FakeWs(sent_b)
    app_mod._ws_clients.add(ws_a)
    app_mod._ws_clients.add(ws_b)
    app_mod._ws_client_accounts[ws_a] = acc_a
    app_mod._ws_client_accounts[ws_b] = acc_b
    try:
        await app_mod._broadcast(Event(type=EventType.TASK_STARTED, task_id=task_a.id, payload={"step": 1}))
        assert len(sent_a) == 1
        assert len(sent_b) == 0

        # System-wide event without task/account scope reaches both authenticated clients
        await app_mod._broadcast(Event(type=EventType.MODE_CHANGED, task_id=None, payload={"mode": "local"}))
        assert len(sent_a) == 2
        assert len(sent_b) == 1
    finally:
        app_mod._ws_clients.discard(ws_a)
        app_mod._ws_clients.discard(ws_b)
        app_mod._ws_client_accounts.pop(ws_a, None)
        app_mod._ws_client_accounts.pop(ws_b, None)


@pytest.mark.asyncio
async def test_worker_trust_boundaries_no_hijack_revoked_heal_or_fallback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
    from sunday.db import connection as db_conn
    from sunday.db import models  # noqa: F401
    from sunday.db.models import Device

    db_file = tmp_path / "worker_trust.db"
    db_url = f"sqlite+aiosqlite:///{db_file}"
    monkeypatch.setenv("SUNDAY_DATABASE_URL", db_url)
    reset_settings()
    app_mod.settings = __import__("sunday.core.config", fromlist=["settings"]).settings

    engine = create_async_engine(db_url, echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(db_conn.Base.metadata.create_all)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(db_conn, "get_session_factory", lambda: factory)

    acc_a = uuid4()
    acc_b = uuid4()
    dev_a_id = uuid4()
    dev_b_id = uuid4()

    try:
        async with factory() as session, session.begin():
            session.add(
                Device(
                    id=str(dev_a_id),
                    account_id=str(acc_a),
                    name="Sunday-Local-Worker",
                    credential_hash="h1",
                    credential_epoch=1,
                    revoked=False,
                    last_seen_at=datetime.now(timezone.utc).replace(tzinfo=None),
                )
            )
            session.add(
                Device(
                    id=str(dev_b_id),
                    account_id=str(acc_b),
                    name="Sunday-Local-Worker",
                    credential_hash="h2",
                    credential_epoch=1,
                    revoked=True,
                    revoked_at=datetime.now(timezone.utc).replace(tzinfo=None),
                )
            )

        # 1. _ensure_local_worker_bound_to_account MUST NOT reassign Tenant A's worker to Tenant B
        bound_b = await app_mod._ensure_local_worker_bound_to_account(acc_b)
        assert bound_b is None
        async with factory() as session:
            row_a = await session.get(Device, str(dev_a_id))
            assert row_a is not None and row_a.account_id == str(acc_a)

        # 2. _authenticate_or_heal_local_worker MUST fail closed on revoked device even on loopback with valid OS credential
        fake_ws = SimpleNamespace(client=SimpleNamespace(host="127.0.0.1"))
        worker_sec = __import__("sunday_worker.security", fromlist=["get_device_credential"])
        monkeypatch.setattr(worker_sec, "get_device_credential", lambda: "os-local-secret")
        with pytest.raises(ValueError, match="rejected"):
            await app_mod._authenticate_or_heal_local_worker(fake_ws, dev_b_id, "os-local-secret", 1)
        async with factory() as session:
            row_b = await session.get(Device, str(dev_b_id))
            assert row_b is not None and row_b.revoked is True

        # 3. _dispatch_tool_to_connected_device MUST fail closed when target device is offline OR belongs to another tenant
        other_ws = AsyncMock()
        app_mod._device_connections[dev_a_id] = other_ws
        offline_target = uuid4()
        env_offline = DeviceTaskEnvelope(
            correlation_id=uuid4(),
            account_id=acc_a,
            device_id=offline_target,
            dispatch_id=uuid4(),
            lease_id=uuid4(),
            task_id=uuid4(),
            invocation_id=uuid4(),
            proposal_hash="a" * 64,
            idempotency_key=uuid4(),
            credential_epoch=1,
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=2),
            cancellation_version=1,
        )
        with pytest.raises(RuntimeError, match="offline"):
            await app_mod._dispatch_tool_to_connected_device(env_offline, contract=None)

        env_cross_tenant = DeviceTaskEnvelope(
            correlation_id=uuid4(),
            account_id=acc_b,
            device_id=dev_a_id,
            dispatch_id=uuid4(),
            lease_id=uuid4(),
            task_id=uuid4(),
            invocation_id=uuid4(),
            proposal_hash="b" * 64,
            idempotency_key=uuid4(),
            credential_epoch=1,
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=2),
            cancellation_version=1,
        )
        with pytest.raises(RuntimeError, match="does not belong"):
            await app_mod._dispatch_tool_to_connected_device(env_cross_tenant, contract=None)
    finally:
        app_mod._device_connections.pop(dev_a_id, None)
        app_mod._device_connections.pop(dev_b_id, None)
        db_conn.reset_engine()
        await engine.dispose()


def test_local_providers_sensenova_in_local_mode_and_no_ollama_kwargs(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    assert {"ollama", "sensenova", "llamacpp"} <= LOCAL_PROVIDERS
    assert is_local_provider("sensenova") is True
    assert is_local_provider("llamacpp") is True
    assert is_local_provider("grok") is False

    enforcer = ModeEnforcer(ModeConfig(mode=OperatingMode.LOCAL, offline_lock=OfflineLock.LOCKED))
    assert enforcer.provider_allowed("sensenova") is True
    assert enforcer.provider_allowed("llamacpp") is True
    assert enforcer.provider_allowed("grok") is False

    monkeypatch.setenv("SUNDAY_PROFILE", "local")
    assert app_mod._strict_local_profile_rejection("Analyze code", "sensenova") is None
    assert app_mod._strict_local_profile_rejection("Analyze code", "grok").status_code == 403

    monkeypatch.setenv("SUNDAY_CREDENTIALS_FILE", str(tmp_path / "creds.enc"))
    monkeypatch.setenv("SUNDAY_SECURITY_STATE_FILE", str(tmp_path / "sec.json"))
    reset_settings()
    app_mod.settings = __import__("sunday.core.config", fromlist=["settings"]).settings
    app_mod.settings.operating_mode = "local"
    app_mod.settings.offline_lock = "unlocked"

    token_store._tokens.clear()
    tok = token_store.generate_token("local-sensenova-user")
    client = TestClient(app_mod.app)
    client.headers.update({"Authorization": f"Bearer {tok}"})

    gw = ModelGateway()
    gw.register_model(
        ModelEntry(
            id="sensenova:SenseNova-Loop-9B",
            name="SenseNova-Loop-9B",
            provider="sensenova",
            capabilities=SenseNovaProvider.infer_capabilities("SenseNova-Loop-9B"),
            is_local=True,
            health=ModelHealth.HEALTHY,
            health_status=HealthStatus.AVAILABLE,
        )
    )

    stream_kwargs_seen: list[dict] = []

    async def fake_sn_stream(self, prompt, model, temperature=0.7, max_tokens=None, **kwargs):
        stream_kwargs_seen.append(dict(kwargs))
        yield StreamChunk(text="Looped transformer result.", done=True)

    monkeypatch.setattr(SenseNovaProvider, "stream", fake_sn_stream)
    monkeypatch.setattr(app_mod, "get_model_gateway", lambda: gw)

    resp = client.post(
        "/conversation/stream",
        json={"message": "Derive complexity proof", "model": "SenseNova-Loop-9B", "provider": "sensenova"},
    )
    assert resp.status_code == 200, resp.text
    assert "Looped transformer result." in resp.text
    assert len(stream_kwargs_seen) == 1
    assert "keep_alive" not in stream_kwargs_seen[0]
    assert "think" not in stream_kwargs_seen[0]


@pytest.mark.asyncio
async def test_gateway_explicit_provider_privacy_enforcement_and_auth_no_fallback(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setenv("SUNDAY_CREDENTIALS_FILE", str(tmp_path / "creds.enc"))
    monkeypatch.setenv("SUNDAY_SECURITY_STATE_FILE", str(tmp_path / "sec.json"))
    reset_settings()
    cfg = __import__("sunday.core.config", fromlist=["settings"])
    cfg.settings.operating_mode = "online"
    cfg.settings.offline_lock = "unlocked"

    gw = ModelGateway()
    grok = GrokProvider(api_key="xai-test-key")
    grok.generate = AsyncMock()
    gw.register_provider("grok", grok)

    # Explicit cloud provider MUST block SENSITIVE prompts unless allow_cloud_for_sensitive=True
    with pytest.raises(PrivacyPolicyViolationError):
        await gw.generate("Here is my api_key=sk-live-secret-9999", provider="grok", model="grok-3-mini")
    grok.generate.assert_not_awaited()

    with pytest.raises(PrivacyPolicyViolationError):
        async for _ in gw.stream("Here is my password=hunter2", provider="grok", model="grok-3-mini"):
            pass

    # Explicit provider auth failure raises AuthenticationError immediately without silent failover
    grok.generate = AsyncMock(side_effect=AuthenticationError("bad key", "grok"))
    with pytest.raises(AuthenticationError):
        await gw.generate("Hello world", provider="grok", model="grok-3-mini")


def test_device_environment_path_resolution_and_worker_run_command(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from sunday_worker.config import WorkerConfig
    from sunday_worker.dispatcher import execute as worker_execute
    from sunday_worker.main import WorkerRuntime
    from sunday_worker.cache import EncryptedResultCache
    from cryptography.fernet import Fernet

    dev_id = uuid4()
    cfg = WorkerConfig(
        cloud_url="ws://127.0.0.1:8000/devices/connect",
        device_id=str(dev_id),
        credential_epoch=1,
        approved_roots=(str(tmp_path),),
    )
    runtime = WorkerRuntime(cfg, cache=EncryptedResultCache(Fernet.generate_key(), maximum=8), approved_roots=[str(tmp_path)])
    hello = DeviceHello.model_validate(runtime.hello_message())
    assert hello.environment is not None
    assert hello.environment.user_home
    assert "system.run_command" in hello.capabilities

    worker_env = DeviceEnvironment(
        os_name="windows",
        user_home="C:\\Users\\Alice",
        desktop="C:\\Users\\Alice\\Desktop",
        downloads="C:\\Users\\Alice\\Downloads",
        documents="C:\\Users\\Alice\\Documents",
        drives=["C:\\", "D:\\"],
    ).model_dump()

    assert _resolve_natural_path_alias("desktop", device_env=worker_env) == "C:\\Users\\Alice\\Desktop"
    assert _resolve_natural_path_alias("~/notes.txt", device_env=worker_env) == "C:\\Users\\Alice\\notes.txt"

    # In cloud profile without worker DeviceEnvironment, never expand server home '~'
    monkeypatch.setenv("SUNDAY_PROFILE", "cloud")
    assert _resolve_natural_path_alias("desktop", device_env=None) == "desktop"

    # system.run_command in registry is strictly paired_device with no Cloud Core handler
    reg = create_default_tool_registry()
    contract = reg.require("system.run_command")
    assert contract.execution_location.value == "paired_device"
    assert contract.handler is None

    # Worker dispatcher scrubs Cloud Core secrets before running subprocesses
    monkeypatch.setenv("SUNDAY_DATABASE_URL", "postgresql+asyncpg://secret")
    monkeypatch.setenv("GROK_API_KEY", "xai-secret-value")
    out = worker_execute(
        "system.run_command",
        str(dev_id),
        "1.0",
        {
            "command": f'"{sys.executable}" -c "import os; print(os.environ.get(\'SUNDAY_DATABASE_URL\', \'CLEAN\'), os.environ.get(\'GROK_API_KEY\', \'CLEAN\'))"',
            "cwd": str(tmp_path),
        },
        approved_roots=[str(tmp_path)],
        protect_destructive=False,
    )
    assert out["return_code"] == 0
    assert "CLEAN CLEAN" in out["stdout"]

    # Worker dispatcher rejects cwd outside approved_roots
    outside = tmp_path.parent
    with pytest.raises(Exception):
        worker_execute(
            "system.run_command",
            str(dev_id),
            "1.0",
            {"command": "echo hi", "cwd": str(outside)},
            approved_roots=[str(tmp_path)],
        )


def test_production_docker_and_compose_contracts():
    repo = Path(__file__).resolve().parents[2]
    dockerfile = (repo / "deploy" / "cloud" / "Dockerfile").read_text(encoding="utf-8")
    reqs = (repo / "backend" / "requirements.txt").read_text(encoding="utf-8")
    compose = (repo / "deploy" / "cloud" / "docker-compose.production.yml").read_text(encoding="utf-8")
    assert "requirements.txt" in dockerfile
    for pkg in ("psycopg2-binary", "asyncpg", "pgvector", "alembic", "python-multipart"):
        assert pkg in reqs, f"Missing {pkg} in backend/requirements.txt"
    assert "condition: service_healthy" in compose
    assert "pg_isready" in compose


def test_auth_devices_scoped_to_caller_token():
    client, tok_a, tok_b = _client_with_two_tokens()
    res_a = client.get("/auth/devices", headers={"Authorization": f"Bearer {tok_a}"})
    assert res_a.status_code == 200
    names_a = [d["name"] for d in res_a.json()["devices"]]
    assert names_a == ["tenant-alpha"]

    res_b = client.get("/auth/devices", headers={"Authorization": f"Bearer {tok_b}"})
    assert res_b.status_code == 200
    names_b = [d["name"] for d in res_b.json()["devices"]]
    assert names_b == ["tenant-beta"]


@pytest.mark.asyncio
async def test_envelope_autonomy_mode_and_device_env_roots_propagation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from cryptography.fernet import Fernet
    from sunday.cognition.schemas import ActionProposal
    from sunday.intelligence.modes import get_all_system_roots
    from sunday.security.permission_broker import PermissionBroker, PolicyDecision
    from sunday.tools.registry import create_default_tool_registry
    from sunday_worker.cache import EncryptedResultCache
    from sunday_worker.config import WorkerConfig
    from sunday_worker.dispatcher import execute as worker_execute
    from sunday_worker.main import WorkerRuntime

    restricted_root = tmp_path / "restricted"
    outside_dir = tmp_path / "outside"
    restricted_root.mkdir()
    outside_dir.mkdir()
    (outside_dir / "note.txt").write_text("ok", encoding="utf-8")

    # Worker env is explicitly restricted; DeviceTaskEnvelope.autonomy_mode drives per-dispatch scope
    monkeypatch.setenv("SUNDAY_AUTONOMY_MODE", "restricted")
    dev_id = uuid4()
    cfg = WorkerConfig(
        cloud_url="ws://127.0.0.1:8000/devices/connect",
        device_id=str(dev_id),
        credential_epoch=1,
        approved_roots=(str(restricted_root),),
    )
    runtime = WorkerRuntime(
        cfg,
        cache=EncryptedResultCache(Fernet.generate_key(), maximum=8),
        approved_roots=[str(restricted_root)],
        executor=worker_execute,
    )

    def _make_env(autonomy: str | None = None) -> DeviceTaskEnvelope:
        kwargs = dict(
            correlation_id=uuid4(),
            account_id=uuid4(),
            device_id=dev_id,
            dispatch_id=uuid4(),
            lease_id=uuid4(),
            task_id=uuid4(),
            invocation_id=uuid4(),
            tool_id="files.list_directory",
            tool_version="1.0",
            arguments={"path": str(outside_dir)},
            proposal_hash="a" * 64,
            idempotency_key=uuid4(),
            credential_epoch=1,
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=2),
            cancellation_version=1,
            target_binding=f"fs:{outside_dir}",
            required_capability="files.list_directory",
        )
        if autonomy is not None:
            kwargs["autonomy_mode"] = autonomy
        return DeviceTaskEnvelope(**kwargs)

    # Default envelope is restricted -> worker blocks outside_dir
    sent_restricted: list[dict] = []

    async def send_restricted(msg: dict) -> None:
        sent_restricted.append(msg)

    await runtime.handle_message(_make_env().model_dump(mode="json"), send_restricted)
    result_restricted = [m for m in sent_restricted if m.get("message_type") == "device.result"][0]
    assert result_restricted["success"] is False

    # Dynamic full_autonomy envelope expands worker roots cleanly via protocol envelope
    sent_full: list[dict] = []

    async def send_full(msg: dict) -> None:
        sent_full.append(msg)

    await runtime.handle_message(_make_env("full_autonomy").model_dump(mode="json"), send_full)
    result_full = [m for m in sent_full if m.get("message_type") == "device.result"][0]
    assert result_full["success"] is True

    # get_all_system_roots in cloud profile prioritizes paired device drives/home over Cloud Linux '/'
    monkeypatch.setenv("SUNDAY_PROFILE", "cloud")
    worker_env = DeviceEnvironment(
        os_name="windows",
        user_home="C:\\Users\\Alice",
        desktop="C:\\Users\\Alice\\Desktop",
        drives=["C:\\", "Z:\\"],
    ).model_dump()
    roots = get_all_system_roots("/app", device_environment=worker_env)
    assert "Z:\\" in roots
    assert "C:\\Users\\Alice" in roots
    assert "/app" not in roots

    # PermissionBroker in full_autonomy incorporates device_environment drives (e.g. Z:\)
    reg = create_default_tool_registry()
    broker = PermissionBroker(reg)
    target = "Z:\\work\\project"
    prop = ActionProposal(
        tool_id="files.list_directory",
        arguments={"path": target},
        target_binding=target,
    )
    decision = broker.check_tool(
        prop,
        {
            "account_id": str(uuid4()),
            "owner_id": str(uuid4()),
            "autonomy_mode": "full_autonomy",
            "operating_mode": "local",
            "offline_lock": "unlocked",
            "device_environment": worker_env,
        },
    )
    assert decision.decision == PolicyDecision.ALLOW
