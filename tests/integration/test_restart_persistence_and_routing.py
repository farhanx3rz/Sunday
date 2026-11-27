"""Real multi-process restart persistence, offline lock, and routing fallback integration tests."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
import uuid

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from sunday.core.security import PersistentTokenStore
from sunday.db.connection import Base
from sunday.intelligence.credentials import EncryptedCredentialStore
from sunday.intelligence.model_gateway import ModelGateway
from sunday.intelligence.providers.base import ProviderAdapter, ProviderHealth, TimeoutError
from sunday.intelligence.types import GenerationResult, StreamChunk
from sunday.memory.models import MemoryType
from sunday.memory.repository import SqlMemoryRepository

REPO_ROOT = Path(__file__).resolve().parents[2]


def _unused_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _spawn_sunday_server(port: int, extra_env: dict[str, str]) -> subprocess.Popen[str]:
    env = os.environ.copy()
    env.pop("PYTEST_CURRENT_TEST", None)
    env.pop("SUNDAY_TEST_HERMETIC", None)
    env["PYTHONPATH"] = os.pathsep.join([str(REPO_ROOT / "backend"), str(REPO_ROOT / "apps" / "pc-worker")])
    env.update(extra_env)
    return subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "sunday.api.app:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--log-level",
            "warning",
        ],
        cwd=str(REPO_ROOT),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def _stop_process(proc: subprocess.Popen[str]) -> tuple[str, str]:
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=8)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
    out, err = proc.communicate(timeout=5)
    return out, err


async def _wait_for_health(base_url: str, proc: subprocess.Popen[str], timeout: float = 20.0) -> None:
    deadline = time.monotonic() + timeout
    async with httpx.AsyncClient(timeout=2.0) as client:
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                out, err = proc.communicate()
                raise RuntimeError(f"uvicorn exited prematurely ({proc.returncode}):\nSTDOUT:\n{out}\nSTDERR:\n{err}")
            try:
                resp = await client.get(f"{base_url}/health")
                if resp.status_code == 200:
                    return
            except Exception:
                pass
            await asyncio.sleep(0.25)
    raise TimeoutError("Timed out waiting for uvicorn /health", "uvicorn")


def _account_uuid_for_record(record_id: str | None, name: str) -> uuid.UUID:
    key = record_id or name
    return uuid.uuid5(uuid.NAMESPACE_URL, f"sunday-account:{key}")


@pytest.mark.asyncio
async def test_restart_persists_sql_tasks_memory_modes_disabled_models_and_offline_lock(tmp_path: Path) -> None:
    db_url = os.environ.get("SUNDAY_DATABASE_URL", "")
    is_pg = db_url.startswith("postgresql")
    if not is_pg:
        db_file = tmp_path / "restart_state.db"
        db_url = f"sqlite+aiosqlite:///{db_file}"

    sec_file = tmp_path / "security_state.json"
    routing_file = tmp_path / "routing_state.json"
    cred_file = tmp_path / "provider_credentials.enc"
    disabled_file = tmp_path / "disabled_models.json"

    engine = create_async_engine(db_url, poolclass=NullPool, echo=False)
    if not is_pg:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    tok_store = PersistentTokenStore(database_url=db_url)
    await tok_store.init_db()
    tok_name = f"restart-test-{uuid.uuid4().hex[:8]}"
    token = await tok_store.generate_token_async(name=tok_name, scope="desktop")
    tok_record = await tok_store.validate_token_async(token)
    assert tok_record is not None
    acc_uuid = _account_uuid_for_record(tok_record.id, tok_name)

    mem_repo = SqlMemoryRepository(factory)
    mem_marker = f"Persistent marker {uuid.uuid4().hex[:8]}"
    stored_mem = await mem_repo.store(
        account_id=acc_uuid,
        owner_id=acc_uuid,
        memory_type=MemoryType.SEMANTIC,
        content=mem_marker,
        sensitivity="internal",
        source_type="test",
    )

    # Pre-seed an encrypted Grok credential so we can verify OFFLINE LOCK blocks cloud after restart
    old_cred_env = os.environ.get("SUNDAY_CREDENTIALS_FILE")
    os.environ["SUNDAY_CREDENTIALS_FILE"] = str(cred_file)
    try:
        EncryptedCredentialStore.set_key("grok", "xai-test-restart-dummy-key")
    finally:
        if old_cred_env is None:
            os.environ.pop("SUNDAY_CREDENTIALS_FILE", None)
        else:
            os.environ["SUNDAY_CREDENTIALS_FILE"] = old_cred_env

    shared_env = {
        "SUNDAY_DATABASE_URL": db_url,
        "SUNDAY_TOKEN_DB_URL": db_url,
        "SUNDAY_TASK_STORE": "sql",
        "SUNDAY_OPERATING_MODE": "local",
        "SUNDAY_AUTONOMY_MODE": "restricted",
        "SUNDAY_OFFLINE_LOCK": "unlocked",
        "SUNDAY_SECURITY_STATE_FILE": str(sec_file),
        "SUNDAY_ROUTING_STATE_FILE": str(routing_file),
        "SUNDAY_CREDENTIALS_FILE": str(cred_file),
        "SUNDAY_DISABLED_MODELS_FILE": str(disabled_file),
        "SUNDAY_SENSENOVA_BASE_URL": "http://127.0.0.1:8008/v1",
        "SUNDAY_SENSENOVA_ENABLED": "1",
        "SUNDAY_SHARED_PERSONAL_ACCOUNT": "false",
    }
    headers = {"Authorization": f"Bearer {token}"}

    created_task_id: str | None = None
    toggled_model_id: str | None = None

    # --- Process 1 ---
    p1_port = _unused_port()
    p1_url = f"http://127.0.0.1:{p1_port}"
    proc1 = _spawn_sunday_server(p1_port, shared_env)
    try:
        await _wait_for_health(p1_url, proc1)
        async with httpx.AsyncClient(base_url=p1_url, headers=headers, timeout=10.0) as client:
            task_resp = await client.post(
                "/tasks",
                json={"user_request": f"Restart durability task {uuid.uuid4().hex[:6]}", "auto_execute": False},
            )
            assert task_resp.status_code == 200, task_resp.text
            created_task_id = task_resp.json()["id"]

            mode_resp = await client.put("/system/modes", json={"mode": "auto", "autonomy_mode": "full_autonomy"})
            assert mode_resp.status_code == 200, mode_resp.text
            assert mode_resp.json()["mode"] == "auto"
            assert mode_resp.json()["autonomy_mode"] == "full_autonomy"

            models_resp = await client.get("/models")
            assert models_resp.status_code == 200
            local_models = [m for m in models_resp.json()["models"] if m["is_local"] and m["id"] != "ollama:default"]
            if len(local_models) >= 2:
                toggled_model_id = local_models[-1]["id"]
                tog_resp = await client.put(
                    "/models/catalog/toggle",
                    json={"model_id": toggled_model_id, "enabled": False},
                )
                assert tog_resp.status_code == 200, tog_resp.text

            lock_resp = await client.post(
                "/security/offline-lock",
                json={"offline_lock": "locked", "reason": "Restart persistence audit"},
            )
            assert lock_resp.status_code == 200, lock_resp.text
            assert lock_resp.json()["offline_lock"] == "locked"
    finally:
        _stop_process(proc1)

    assert created_task_id is not None
    assert routing_file.exists()
    assert sec_file.exists()

    # --- Process 2 (fresh OS restart on new port) ---
    p2_port = _unused_port()
    p2_url = f"http://127.0.0.1:{p2_port}"
    proc2 = _spawn_sunday_server(p2_port, shared_env)
    try:
        await _wait_for_health(p2_url, proc2)
        async with httpx.AsyncClient(base_url=p2_url, headers=headers, timeout=10.0) as client:
            # 1. Task & Memory survived in SQL / PostgreSQL
            got_task = await client.get(f"/tasks/{created_task_id}")
            assert got_task.status_code == 200, got_task.text
            assert got_task.json()["id"] == created_task_id

            mem_list = await client.get("/memory/items", params={"q": mem_marker})
            assert mem_list.status_code == 200, mem_list.text
            assert any(item["id"] == str(stored_mem.id) for item in mem_list.json()["items"])

            # 2. Modes & Offline Lock survived process restart
            modes_after = await client.get("/system/modes")
            assert modes_after.status_code == 200
            m_data = modes_after.json()
            assert m_data["mode"] == "auto"
            assert m_data["autonomy_mode"] == "full_autonomy"
            assert m_data["offline_lock"] == "locked"

            lock_after = await client.get("/security/offline-lock")
            assert lock_after.status_code == 200
            assert lock_after.json()["offline_lock"] == "locked"

            # 3. Disabled catalog entry survived process restart
            if toggled_model_id:
                models_after = await client.get("/models")
                assert models_after.status_code == 200
                matched = [m for m in models_after.json()["models"] if m["id"] == toggled_model_id]
                assert matched and matched[0]["enabled"] is False

            # 4. Cloud routing still blocked by Offline Lock after restart, while local routing works
            cloud_preview = await client.post(
                "/models/routing/preview",
                json={"prompt": "Summarize status", "provider": "grok"},
            )
            assert cloud_preview.status_code == 200
            assert cloud_preview.json()["eligible"] is False

            cloud_stream = await client.post(
                "/conversation/stream",
                json={"message": "hello", "model": "grok-3-mini", "provider": "grok"},
            )
            assert cloud_stream.status_code == 403

            local_preview = await client.post(
                "/models/routing/preview",
                json={"prompt": "Summarize status"},
            )
            assert local_preview.status_code == 200
            assert local_preview.json()["eligible"] is True
            assert local_preview.json()["is_local"] is True

            # 5. Cleanly unlock and verify
            unlock_resp = await client.post(
                "/security/offline-lock",
                json={"offline_lock": "unlocked", "reason": "Restart check complete"},
            )
            assert unlock_resp.status_code == 200
            assert unlock_resp.json()["offline_lock"] == "unlocked"
    finally:
        _stop_process(proc2)
        await tok_store.revoke_token_async(tok_name)
        await mem_repo.delete(acc_uuid, acc_uuid, stored_mem.id, soft=False)
        await engine.dispose()


@pytest.mark.asyncio
async def test_live_failover_to_sensenova_and_gateway_fallback_after_restart(tmp_path: Path) -> None:
    # Verify SenseNova daemon is running before live streaming failover check
    sense_up = False
    try:
        async with httpx.AsyncClient(timeout=2.0) as client:
            r = await client.get("http://127.0.0.1:8008/v1/models")
            sense_up = r.status_code == 200
    except Exception:
        sense_up = False

    if not sense_up:
        pytest.skip("Live SenseNova daemon on 127.0.0.1:8008 not running")

    db_url = os.environ.get("SUNDAY_DATABASE_URL", "")
    is_pg = db_url.startswith("postgresql")
    if not is_pg:
        db_url = f"sqlite+aiosqlite:///{tmp_path / 'failover.db'}"
        engine = create_async_engine(db_url, poolclass=NullPool, echo=False)
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        await engine.dispose()

    tok_store = PersistentTokenStore(database_url=db_url)
    await tok_store.init_db()
    tok_name = f"failover-test-{uuid.uuid4().hex[:8]}"
    token = await tok_store.generate_token_async(name=tok_name, scope="desktop")

    # Spawn fresh process with dead Ollama endpoint and live SenseNova endpoint
    port = _unused_port()
    base_url = f"http://127.0.0.1:{port}"
    env_override = {
        "SUNDAY_DATABASE_URL": db_url,
        "SUNDAY_TOKEN_DB_URL": db_url,
        "SUNDAY_TASK_STORE": "sql",
        "SUNDAY_OPERATING_MODE": "auto",
        "SUNDAY_OFFLINE_LOCK": "unlocked",
        "SUNDAY_OLLAMA_BASE_URL": "http://127.0.0.1:1",
        "SUNDAY_SENSENOVA_BASE_URL": "http://127.0.0.1:8008/v1",
        "SUNDAY_SENSENOVA_ENABLED": "1",
        "SUNDAY_SECURITY_STATE_FILE": str(tmp_path / "sec.json"),
        "SUNDAY_ROUTING_STATE_FILE": str(tmp_path / "route.json"),
        "SUNDAY_DISABLED_MODELS_FILE": str(tmp_path / "disabled.json"),
    }
    proc = _spawn_sunday_server(port, env_override)
    headers = {"Authorization": f"Bearer {token}"}
    try:
        await _wait_for_health(base_url, proc)
        async with httpx.AsyncClient(base_url=base_url, headers=headers, timeout=45.0) as client:
            models_resp = await client.get("/models")
            assert models_resp.status_code == 200
            ids = [m["id"] for m in models_resp.json()["models"]]
            assert "sensenova:SenseNova-Loop-9B" in ids

            preview = await client.post("/models/routing/preview", json={"prompt": "Say OK concisely"})
            assert preview.status_code == 200
            assert preview.json()["eligible"] is True
            assert preview.json()["selected_provider"] == "sensenova"

            # Stream real chat turn against SenseNova while Ollama is unreachable
            events: list[dict] = []
            async with client.stream(
                "POST",
                "/conversation/stream",
                json={"message": "Reply with ONLY the word OK.", "model": "auto"},
            ) as stream_resp:
                assert stream_resp.status_code == 200
                async for line in stream_resp.aiter_lines():
                    if line.startswith("data: "):
                        try:
                            events.append(json.loads(line[6:]))
                        except json.JSONDecodeError:
                            pass

            route_ev = next((e for e in events if e.get("type") == "route"), None)
            assert route_ev is not None
            assert route_ev["provider"] == "sensenova"
            assert route_ev["model"] == "SenseNova-Loop-9B"
            deltas = "".join(e.get("text", "") for e in events if e.get("type") == "delta")
            assert deltas.strip(), f"Expected streamed text from SenseNova, got events={events}"
            assert any(e.get("type") == "done" for e in events)
    finally:
        _stop_process(proc)
        await tok_store.revoke_token_async(tok_name)

    # Also verify ModelGateway fallback across fresh gateway recreation
    class _DeadLocal(ProviderAdapter):
        def __init__(self) -> None:
            super().__init__(name="dead_local", display_name="dead_local", base_url="http://127.0.0.1:1", is_local=True)

        async def generate(self, prompt: str, model: str, **kwargs):
            raise TimeoutError("dead_local timeout", self.name)

        async def stream(self, prompt: str, model: str, **kwargs):
            raise TimeoutError("dead_local timeout", self.name)
            yield  # pragma: no cover

        async def health(self, model=None):
            return ProviderHealth(healthy=False, message="down")

        async def list_models(self):
            return []

    class _AliveFallback(ProviderAdapter):
        def __init__(self) -> None:
            super().__init__(name="alive_local", display_name="alive_local", base_url="http://127.0.0.1:8008/v1", is_local=True)

        async def generate(self, prompt: str, model: str, **kwargs):
            return GenerationResult(text="FALLBACK_OK", model=model, provider=self.name)

        async def stream(self, prompt: str, model: str, **kwargs):
            yield StreamChunk(text="FALLBACK_OK", done=True)

        async def health(self, model=None):
            return ProviderHealth(healthy=True, message="ok")

        async def list_models(self):
            return ["alive-model"]

    gw = ModelGateway()
    gw.register_provider("dead_local", _DeadLocal())
    gw.register_provider("alive_local", _AliveFallback())
    res = await gw.generate(
        prompt="fallback ping",
        model="alive-model",
        provider="dead_local",
        fallback_providers=["alive_local"],
        operating_mode="local",
        offline_lock="unlocked",
    )
    assert res.provider == "alive_local"
    assert res.text == "FALLBACK_OK"
