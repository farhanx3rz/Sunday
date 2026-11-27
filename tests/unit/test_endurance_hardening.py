"""Targeted unit tests for endurance & chaos remediation fixes."""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import patch
import uuid

import pytest

from sunday.cognition.cycle import AdaptiveCycleController, FusedPlanningOutput
from sunday.core.network_policy import SecurityStateStore
from sunday.intelligence.modes import OfflineLock
from sunday.intelligence.routing_state import RuntimeRoutingState, RuntimeRoutingStateStore
from sunday.tools import ToolExecutor, create_default_tool_registry
from sunday_worker.config import WorkerConfig


def test_security_state_store_retries_permission_error(tmp_path: Path) -> None:
    """SecurityStateStore.save and load tolerate transient Windows PermissionError."""
    state_file = tmp_path / "sec.json"
    store = SecurityStateStore(state_file_path=str(state_file))

    orig_replace = os.replace
    attempts = {"count": 0}

    def flaky_replace(src: str, dst: str) -> None:
        attempts["count"] += 1
        if attempts["count"] <= 2:
            raise PermissionError(5, "Access is denied")
        orig_replace(src, dst)

    with patch("sunday.core.network_policy.os.replace", side_effect=flaky_replace):
        saved = store.save(OfflineLock.LOCKED, reason="retry_test")
    assert saved.offline_lock == OfflineLock.LOCKED
    assert attempts["count"] == 3
    assert store.load().offline_lock == OfflineLock.LOCKED


def test_routing_state_store_retries_permission_error(tmp_path: Path) -> None:
    """RuntimeRoutingStateStore.save tolerates transient Windows PermissionError."""
    state_file = tmp_path / "routing.json"
    store = RuntimeRoutingStateStore(state_file_path=str(state_file))

    orig_replace = os.replace
    attempts = {"count": 0}

    def flaky_replace(src: str, dst: str) -> None:
        attempts["count"] += 1
        if attempts["count"] <= 2:
            raise PermissionError(5, "Access is denied")
        orig_replace(src, dst)

    with patch("sunday.intelligence.routing_state.os.replace", side_effect=flaky_replace):
        saved_path = store.save(RuntimeRoutingState(operating_mode="auto", autonomy_mode="full_autonomy"))
    assert saved_path == str(state_file)
    assert attempts["count"] == 3


def test_cycle_deterministic_echo_and_filepath_read_inference() -> None:
    """AdaptiveCycleController infers system.echo and files.read_text for explicit paths."""
    ctrl = AdaptiveCycleController(
        tool_executor=ToolExecutor(registry=create_default_tool_registry()),
    )

    assert ctrl._infer_live_tool_id_from_text(r"Read C:\tmp\endurance_seed.txt and report seed.") == "files.read_text"

    echo_steps = ctrl._infer_live_steps_from_request("Echo CONC_1_2.")
    assert len(echo_steps) == 1
    assert echo_steps[0].tool_id == "system.echo"

    read_steps = ctrl._infer_live_steps_from_request(r"Read C:\tmp\endurance_seed.txt and report seed.")
    assert len(read_steps) == 1
    assert read_steps[0].tool_id == "files.read_text"


@pytest.mark.asyncio
async def test_cycle_fast_echo_skips_llm_planner() -> None:
    """Simple 'Echo <token>' executes deterministically without invoking model_gateway."""
    class FailingGateway:
        async def generate(self, *args, **kwargs):  # pragma: no cover - must not be called
            raise AssertionError("model_gateway.generate should not be called for simple Echo requests")

    ctrl = AdaptiveCycleController(
        model_gateway=FailingGateway(),
        tool_executor=ToolExecutor(registry=create_default_tool_registry()),
    )
    res = await ctrl.execute_cycle(
        task_id=uuid.uuid4(),
        user_request="Echo CONC_FAST_OK.",
        context={"operating_mode": "auto", "autonomy_mode": "full_autonomy", "offline_lock": "unlocked"},
    )
    assert res.final_status_recommendation == "completed"
    assert res.total_model_calls == 0


def test_worker_default_execution_timeout() -> None:
    """WorkerConfig defaults execution_timeout_seconds to 30.0s."""
    cfg = WorkerConfig(cloud_url="ws://127.0.0.1:8000/devices/connect", device_id="dev-1", credential_epoch=1)
    assert cfg.execution_timeout_seconds == 30.0


@pytest.mark.asyncio
async def test_sqlite_engine_enables_wal_and_busy_timeout(tmp_path: Path) -> None:
    """SQLite connections receive WAL journal mode and 30000ms busy_timeout."""
    from sqlalchemy import text
    from sunday.db import connection as db_conn

    db_file = tmp_path / "wal_check.db"
    db_conn.reset_engine()
    try:
        db_conn.init_engine(f"sqlite+aiosqlite:///{db_file.as_posix()}")
        factory = db_conn.get_session_factory()
        async with factory() as session:
            mode = (await session.execute(text("PRAGMA journal_mode"))).scalar()
            busy = (await session.execute(text("PRAGMA busy_timeout"))).scalar()
        assert str(mode).lower() == "wal"
        assert int(busy) == 30000
    finally:
        db_conn.reset_engine()


def test_smart_timer_detects_complex_project_build() -> None:
    """Smart timer expands budget for multi-component project builds, not simple prompts."""
    assert AdaptiveCycleController._is_complex_project_build_request(
        "Build a project-management web app with SQLite database, FastAPI auth, HTML UI, and pytest tests."
    ) is True
    assert AdaptiveCycleController._is_complex_project_build_request("Echo hello world") is False


def test_project_build_plan_requires_pytest_execution_step() -> None:
    """_validate_and_normalize_plan rejects partial project-build plans that omit pytest execution."""
    from sunday.cognition.cycle import FusedStep

    ctrl = AdaptiveCycleController(tool_executor=ToolExecutor(registry=create_default_tool_registry()))
    partial_plan = FusedPlanningOutput(
        is_direct_answer=False,
        goal="Build app",
        steps=[FusedStep(step_id="1", description="Write db.py", tool_id="files.write", arguments={"path": "db.py", "content": ""})],
    )
    _, errors = ctrl._validate_and_normalize_plan(
        partial_plan,
        "Build a project-management web app with SQLite database, FastAPI auth, HTML UI, and pytest tests, then run pytest.",
    )
    assert any("system.run_command" in e for e in errors)
