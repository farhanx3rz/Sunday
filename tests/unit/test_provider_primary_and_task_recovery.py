"""Tests for primary provider switching, model editing, ConcurrencyError healing, and orphaned task reconciliation."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from sunday.api import runtime
from sunday.api.app import app
from sunday.core.orchestrator import Orchestrator
from sunday.core.persistence import AsyncTaskManager, InMemoryTaskStore
from sunday.core.security import TokenRecord, verify_token
from sunday.core.task_models import TaskCreate, TaskStatus
from sunday.intelligence.credentials import CredentialResolver, EncryptedCredentialStore


@pytest.fixture()
def isolated_provider_env(tmp_path, monkeypatch):
    old_mode = runtime.settings.operating_mode
    old_lock = runtime.settings.offline_lock

    monkeypatch.setenv("SUNDAY_CREDENTIALS_FILE", str(tmp_path / "creds.enc"))
    monkeypatch.setenv("SUNDAY_SECURITY_STATE_FILE", str(tmp_path / "security_state.json"))
    monkeypatch.setenv("SUNDAY_VAULT_KEY", "unit-test-vault-master-key-1234567890")
    EncryptedCredentialStore._payload_cache = None

    from sunday.intelligence.model_gateway import ModelGateway
    gw = ModelGateway()
    monkeypatch.setattr(runtime, "_model_gateway", gw)
    runtime.settings.operating_mode = "online"
    runtime.settings.offline_lock = "unlocked"
    monkeypatch.setattr(runtime, "_save_runtime_routing_state", lambda _gw: None)

    app.dependency_overrides[verify_token] = lambda: TokenRecord(
        token_hash="test", name="desktop", scope="desktop"
    )
    try:
        yield
    finally:
        app.dependency_overrides.clear()
        runtime.settings.operating_mode = old_mode
        runtime.settings.offline_lock = old_lock
        EncryptedCredentialStore._payload_cache = None


def test_switch_primary_provider_and_edit_primary_model(isolated_provider_env):
    CredentialResolver.set_api_key("deepseek", "sk-deepseek-test-123456")
    CredentialResolver.set_api_key("my_gpu", "mgpu-test-key-123456")
    CredentialResolver.set_base_url("my_gpu", "https://fake-gpu.modal.run")
    CredentialResolver.set_cached_models("my_gpu", ["brutal-ai/qwen3.8-27b-abliterated:q4km"])
    CredentialResolver.set_api_key("grok", "xai-test-key-123456")

    gw = runtime.get_model_gateway()
    gw.sync_deepseek_models(selected_model="deepseek-chat")
    gw.sync_my_gpu_models(selected_model="brutal-ai/qwen3.8-27b-abliterated:q4km")
    gw.sync_grok_models()

    # Simulate stale state where deepseek was pinned as online_preferred_provider/model
    gw.preferences.preferred_provider = "deepseek"
    gw.preferences.preferred_model = "deepseek-chat"
    gw.preferences.online_preferred_provider = "deepseek"
    gw.preferences.online_preferred_model = "deepseek-chat"
    gw.preferences.auto_preferred_provider = "grok"
    gw.preferences.auto_preferred_model = "grok:grok-2-latest"
    gw.preferences.provider_priority = ["deepseek", "my_gpu", "grok"]

    with TestClient(app) as client:
        # 1. Switch primary from deepseek -> my_gpu
        resp = client.put(
            "/models/providers/config/my_gpu/primary",
            json={
                "preferred_model": "brutal-ai/qwen3.8-27b-abliterated:q4km",
                "activate_online": True,
            },
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["active_provider"] == "my_gpu"
        assert data["active_model"] == "brutal-ai/qwen3.8-27b-abliterated:q4km"
        assert gw.preferences.online_preferred_provider == "my_gpu"
        assert gw.preferences.online_preferred_model == "brutal-ai/qwen3.8-27b-abliterated:q4km"
        assert gw.preferences.auto_preferred_provider == "my_gpu"

        # 2. Switch primary to deepseek and edit primary model deepseek-chat -> deepseek-reasoner
        resp2 = client.put(
            "/models/providers/config/deepseek/primary",
            json={"preferred_model": "deepseek-reasoner", "activate_online": True},
        )
        assert resp2.status_code == 200
        data2 = resp2.json()
        assert data2["active_provider"] == "deepseek"
        assert data2["active_model"] == "deepseek-reasoner"

        # 3. Verify GET /system/status reflects the edited primary provider & model
        status_resp = client.get("/system/status")
        assert status_resp.status_code == 200
        status_data = status_resp.json()
        assert status_data["active_provider"] == "deepseek"
        assert status_data["active_model"] == "deepseek-reasoner"


@pytest.mark.asyncio
async def test_async_task_manager_heals_concurrency_error_on_cancel():
    store = InMemoryTaskStore()
    tm = AsyncTaskManager(store=store)
    oc = Orchestrator(task_manager=tm, store=store)

    task = await oc.submit(TaskCreate(user_request="shutdown my pc", task_type="system"))
    await tm.update_status(task.id, TaskStatus.RUNNING)

    # Simulate external/concurrent DB mutation that bumped store version and cancelled the task
    external = await store.get(task.id)
    assert external is not None
    external.status = TaskStatus.CANCELLED
    external.cancelled = True
    await store.save(external)
    external2 = await store.get(task.id)
    assert external2 is not None
    await store.save(external2)

    # In-memory cache is now stale (RUNNING, lower version), yet oc.cancel() heals cleanly
    healed = await oc.cancel(task.id)
    assert healed.status == TaskStatus.CANCELLED


@pytest.mark.asyncio
async def test_reconcile_orphaned_running_shutdown_and_generic_tasks():
    store = InMemoryTaskStore()
    tm = AsyncTaskManager(store=store)
    oc = Orchestrator(task_manager=tm, store=store)

    shutdown_task = await oc.submit(TaskCreate(user_request="shutdown my pc", task_type="system"))
    await tm.update_status(shutdown_task.id, TaskStatus.RUNNING)

    generic_task = await oc.submit(TaskCreate(user_request="analyze logs", task_type="query"))
    await tm.update_status(generic_task.id, TaskStatus.RUNNING)

    # Age both tasks past the grace period with no active worker._running entry
    old_ts = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(seconds=60)
    for t in (await tm.list()):
        t.updated_at = old_ts

    reconciled = await oc.reconcile_orphaned_tasks(grace_seconds=15.0)
    assert reconciled == 2

    s_final = await oc.get(shutdown_task.id)
    g_final = await oc.get(generic_task.id)
    assert s_final is not None and s_final.status == TaskStatus.COMPLETED
    assert g_final is not None and g_final.status == TaskStatus.INTERRUPTED
