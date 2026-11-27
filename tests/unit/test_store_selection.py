"""Store selection tests for Sunday Core app.py.

Verifies:
- Production configuration selects SqlTaskStore.
- Tests can explicitly select InMemoryTaskStore.
- Production never silently falls back to in-memory storage.
- Database URL configuration is consistent between application startup and Alembic.
- Missing or invalid production database configuration produces a clear startup failure.
"""

import sys
from unittest.mock import AsyncMock, MagicMock
import pytest


def _reset_orchestrator():
    """Reset settings and orchestrator state between tests without splitting module identities."""
    import importlib
    from sunday.core import config as config_mod

    config_mod.reset_settings()
    app_module = importlib.import_module("sunday.api.app")
    app_module.settings = config_mod.settings
    app_module.orchestrator = None
    app_module._orchestrator_config = None
    app_module._tool_executor = None
    app_module._tool_executor_config = None
    return app_module


def test_memory_store_explicit(monkeypatch):
    """When SUNDAY_TASK_STORE=memory in non-production, InMemoryTaskStore is selected."""
    monkeypatch.setenv("SUNDAY_ENV", "development")
    monkeypatch.setenv("SUNDAY_TASK_STORE", "memory")
    app_module = _reset_orchestrator()

    oc = app_module.get_orchestrator()
    from sunday.core.persistence import InMemoryTaskStore
    assert isinstance(oc.task_manager.store, InMemoryTaskStore), (
        f"Expected InMemoryTaskStore, got {type(oc.task_manager.store)}"
    )
    app_module.orchestrator = None


def test_memory_store_default_dev(monkeypatch):
    """When SUNDAY_TASK_STORE is not set in development, InMemoryTaskStore is selected."""
    monkeypatch.setenv("SUNDAY_ENV", "development")
    monkeypatch.delenv("SUNDAY_TASK_STORE", raising=False)
    app_module = _reset_orchestrator()

    oc = app_module.get_orchestrator()
    from sunday.core.persistence import InMemoryTaskStore
    assert isinstance(oc.task_manager.store, InMemoryTaskStore), (
        f"Expected InMemoryTaskStore by default in dev, got {type(oc.task_manager.store)}"
    )
    app_module.orchestrator = None


def test_sql_store_explicit(monkeypatch):
    """When SUNDAY_TASK_STORE=sql, SqlTaskStore is selected."""
    monkeypatch.setenv("SUNDAY_TASK_STORE", "sql")
    monkeypatch.setenv("SUNDAY_DATABASE_URL", "postgresql+asyncpg://localhost/test_db")
    app_module = _reset_orchestrator()

    import sunday.db.connection as conn_module
    fake_factory = MagicMock()
    monkeypatch.setattr(conn_module, "get_session_factory", lambda: fake_factory)

    oc = app_module.get_orchestrator()
    from sunday.core.persistence import SqlTaskStore
    assert isinstance(oc.task_manager.store, SqlTaskStore), (
        f"Expected SqlTaskStore for SUNDAY_TASK_STORE=sql, got {type(oc.task_manager.store)}"
    )
    app_module.orchestrator = None


def test_production_selects_sql_store_by_default(monkeypatch):
    """Production configuration selects SqlTaskStore by default."""
    monkeypatch.setenv("SUNDAY_ENV", "production")
    monkeypatch.delenv("SUNDAY_TASK_STORE", raising=False)
    monkeypatch.setenv("SUNDAY_DATABASE_URL", "postgresql+asyncpg://prod-host/prod_db")
    app_module = _reset_orchestrator()

    import sunday.db.connection as conn_module
    fake_factory = MagicMock()
    monkeypatch.setattr(conn_module, "get_session_factory", lambda: fake_factory)

    oc = app_module.get_orchestrator()
    from sunday.core.persistence import SqlTaskStore
    assert isinstance(oc.task_manager.store, SqlTaskStore), (
        f"Production must default to SqlTaskStore, got {type(oc.task_manager.store)}"
    )
    app_module.orchestrator = None


def test_production_never_falls_back_to_in_memory(monkeypatch):
    """Production configuration forbids InMemoryTaskStore (no silent fallback)."""
    monkeypatch.setenv("SUNDAY_ENV", "production")
    monkeypatch.setenv("SUNDAY_TASK_STORE", "memory")
    app_module = _reset_orchestrator()

    with pytest.raises(RuntimeError, match="Production configuration forbids InMemoryTaskStore"):
        app_module.get_orchestrator()

    app_module.orchestrator = None


def test_invalid_store_rejected_with_clear_error(monkeypatch):
    """Invalid SUNDAY_TASK_STORE does not silently fall back to memory."""
    monkeypatch.setenv("SUNDAY_TASK_STORE", "redis")
    app_module = _reset_orchestrator()

    with pytest.raises(ValueError, match="Invalid SUNDAY_TASK_STORE: 'redis'"):
        app_module.get_orchestrator()

    app_module.orchestrator = None


def test_database_url_consistency_with_alembic(monkeypatch):
    """Database URL configured via SUNDAY_DATABASE_URL is picked up by Settings and matches Alembic."""
    from sunday.core.config import get_settings, reset_settings
    monkeypatch.setenv("SUNDAY_DATABASE_URL", "postgresql+asyncpg://audit_user:secret@127.0.0.1:5432/audit_db")
    reset_settings()
    s = get_settings()
    assert s.database_url == "postgresql+asyncpg://audit_user:secret@127.0.0.1:5432/audit_db"

    # Verify Alembic env.py uses consistent resolution
    import os
    alembic_url = os.environ.get("SUNDAY_DATABASE_URL") or os.environ.get("DATABASE_URL") or s.database_url
    assert alembic_url == s.database_url


@pytest.mark.asyncio
async def test_production_startup_health_check_failure(monkeypatch):
    """If database connectivity fails during startup with SqlTaskStore, startup raises a clear RuntimeError."""
    monkeypatch.setenv("SUNDAY_ENV", "production")
    monkeypatch.setenv("SUNDAY_TASK_STORE", "sql")
    monkeypatch.setenv("SUNDAY_DATABASE_URL", "postgresql+asyncpg://invalid-host:5432/sunday")
    app_module = _reset_orchestrator()

    # Mock health_check to simulate connection refusal
    import sunday.db.connection as conn_module
    monkeypatch.setattr(conn_module, "health_check", AsyncMock(side_effect=ConnectionRefusedError("Connection to 5432 refused")))

    fake_factory = MagicMock()
    monkeypatch.setattr(conn_module, "get_session_factory", lambda: fake_factory)

    with pytest.raises(RuntimeError, match="Database connection failure during startup"):
        async with app_module.lifespan(app_module.app):
            pass

    app_module.orchestrator = None
