"""Persistence tests for Alembic migration 0008_cognitive_memory.

Validates:
- Alembic revision chain linearity (0007 -> 0008).
- SQLite migration upgrade to 0008_cognitive_memory.
- Complete table, column, index, and foreign key inspection.
- Compound isolation index on memory_items(account_id, owner_id).
- Clean downgrade to 0007_phase_0_5_completion.
- Re-upgrade idempotency.
- Database-level foreign key cascade deletion on migrated schema.
- Conditional PostgreSQL execution if live database is configured.
"""

from __future__ import annotations

import concurrent.futures
import os
import tempfile
import uuid
from typing import Any, Callable

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, event, inspect, text


def _run_in_isolated_thread(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """Execute synchronous Alembic migration operations in a clean worker thread.

    Prevents 'asyncio.run() cannot be called from a running event loop' when
    alembic env.py connects to an async engine under pytest-asyncio.
    """
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(fn, *args, **kwargs)
        return future.result()


def _get_alembic_config(db_url: str) -> Config:
    """Construct an Alembic Config pointing to backend/sunday/db/alembic."""
    cfg = Config("backend/sunday/db/alembic/alembic.ini")
    cfg.set_main_option("script_location", "backend/sunday/db/alembic")
    cfg.set_main_option("sqlalchemy.url", db_url)
    return cfg


@pytest.fixture
def temp_sqlite_db():
    """Create a temporary SQLite database file and clean it up after testing."""
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
        db_path = f.name

    sync_url = f"sqlite:///{db_path}"
    async_url = f"sqlite+aiosqlite:///{db_path}"

    old_env = os.environ.get("SUNDAY_DATABASE_URL")
    os.environ["SUNDAY_DATABASE_URL"] = async_url

    yield {"path": db_path, "sync_url": sync_url, "async_url": async_url}

    if old_env is not None:
        os.environ["SUNDAY_DATABASE_URL"] = old_env
    else:
        os.environ.pop("SUNDAY_DATABASE_URL", None)

    if os.path.exists(db_path):
        try:
            os.remove(db_path)
        except OSError:
            pass


def test_migration_chain_integrity():
    """Verify the forward-only 0007 -> ... -> 0014 migration chain."""
    cfg = _get_alembic_config("sqlite:///:memory:")
    script = ScriptDirectory.from_config(cfg)

    heads = script.get_heads()
    assert heads == ["0017_srat_infinite_install_key"], f"Expected single 0017 head, got {heads}"

    rev_0017 = script.get_revision("0017_srat_infinite_install_key")
    assert rev_0017 is not None
    assert rev_0017.down_revision == "0016_srat_tables"

    rev_0016 = script.get_revision("0016_srat_tables")
    assert rev_0016 is not None
    assert rev_0016.down_revision == "0015_device_dispatch_payload"

    rev_0015 = script.get_revision("0015_device_dispatch_payload")
    assert rev_0015 is not None
    assert rev_0015.down_revision == "0014_remediation_evidence"

    rev_0014 = script.get_revision("0014_remediation_evidence")
    assert rev_0014 is not None
    assert rev_0014.down_revision == "0013_skills_workflows"

    rev_0013 = script.get_revision("0013_skills_workflows")
    assert rev_0013 is not None
    assert rev_0013.down_revision == "0012_scheduler_automation"

    rev_0012 = script.get_revision("0012_scheduler_automation")
    assert rev_0012 is not None
    assert rev_0012.down_revision == "0011_personal_self_awareness"

    rev_0011 = script.get_revision("0011_personal_self_awareness")
    assert rev_0011 is not None
    assert rev_0011.down_revision == "0010_phase2_tools_approvals"

    rev_0010 = script.get_revision("0010_phase2_tools_approvals")
    assert rev_0010 is not None
    assert rev_0010.down_revision == "0009_embedding_compatibility"

    rev_0009 = script.get_revision("0009_embedding_compatibility")
    assert rev_0009 is not None
    assert rev_0009.down_revision == "0008_cognitive_memory"

    rev_0008 = script.get_revision("0008_cognitive_memory")
    assert rev_0008 is not None
    assert rev_0008.down_revision == "0007_phase_0_5_completion"

    rev_0007 = script.get_revision("0007_phase_0_5_completion")
    assert rev_0007 is not None
    assert rev_0007.down_revision == "0006_device_lease_receipts"


def test_migration_0008_upgrade_and_inspection(temp_sqlite_db):
    """Upgrade SQLite database to 0008 and inspect schema objects."""
    cfg = _get_alembic_config(temp_sqlite_db["async_url"])

    def _upgrade():
        command.upgrade(cfg, "0008_cognitive_memory")

    _run_in_isolated_thread(_upgrade)

    engine = create_engine(temp_sqlite_db["sync_url"])
    try:
        insp = inspect(engine)
        tables = insp.get_table_names()

        # 1. Table existence
        assert "memory_items" in tables
        assert "memory_embeddings" in tables
        assert "memory_relations" in tables
        assert "memory_access_events" in tables

        # 2. memory_items columns and indexes
        item_columns = {c["name"]: c for c in insp.get_columns("memory_items")}
        expected_item_cols = [
            "id", "account_id", "owner_id", "memory_type", "content",
            "normalized_content", "confidence", "importance", "sensitivity",
            "source_type", "source_id", "version", "status", "expires_at",
            "created_at", "updated_at",
        ]
        for col_name in expected_item_cols:
            assert col_name in item_columns, f"Missing column {col_name} in memory_items"

        assert item_columns["id"]["primary_key"] == 1
        assert not item_columns["account_id"]["nullable"]
        assert not item_columns["owner_id"]["nullable"]
        assert not item_columns["content"]["nullable"]
        assert item_columns["normalized_content"]["nullable"]
        assert item_columns["source_id"]["nullable"]
        assert item_columns["expires_at"]["nullable"]

        # Check compound index
        item_indexes = insp.get_indexes("memory_items")
        compound_idx = next(
            (idx for idx in item_indexes if idx["name"] == "ix_memory_items_account_owner"),
            None,
        )
        assert compound_idx is not None, "Missing compound index 'ix_memory_items_account_owner'"
        assert compound_idx["column_names"] == ["account_id", "owner_id"]

        # 3. memory_embeddings columns
        emb_columns = {c["name"]: c for c in insp.get_columns("memory_embeddings")}
        for col_name in ["id", "memory_id", "embedding_model", "dimension", "embedding", "created_at"]:
            assert col_name in emb_columns

        # 4. memory_relations columns and unique constraint
        rel_columns = {c["name"]: c for c in insp.get_columns("memory_relations")}
        for col_name in ["id", "source_memory_id", "relation_type", "target_memory_id", "confidence", "created_at"]:
            assert col_name in rel_columns

        rel_uniques = insp.get_unique_constraints("memory_relations")
        uq_rel = next(
            (uq for uq in rel_uniques if uq["name"] == "uq_memory_relation"),
            None,
        )
        assert uq_rel is not None, "Missing unique constraint 'uq_memory_relation'"
        assert uq_rel["column_names"] == ["source_memory_id", "relation_type", "target_memory_id"]

        # 5. memory_access_events columns
        access_columns = {c["name"]: c for c in insp.get_columns("memory_access_events")}
        for col_name in ["id", "memory_id", "task_id", "access_purpose", "accessed_at"]:
            assert col_name in access_columns
        assert access_columns["task_id"]["nullable"]
        assert not access_columns["access_purpose"]["nullable"]

        # 6. Foreign key declarations
        emb_fks = insp.get_foreign_keys("memory_embeddings")
        assert any(fk["referred_table"] == "memory_items" and fk["referred_columns"] == ["id"] for fk in emb_fks)

        rel_fks = insp.get_foreign_keys("memory_relations")
        assert any(fk["referred_table"] == "memory_items" and "source_memory_id" in fk["constrained_columns"] for fk in rel_fks)
        assert any(fk["referred_table"] == "memory_items" and "target_memory_id" in fk["constrained_columns"] for fk in rel_fks)

        event_fks = insp.get_foreign_keys("memory_access_events")
        assert any(fk["referred_table"] == "memory_items" and fk["referred_columns"] == ["id"] for fk in event_fks)

    finally:
        engine.dispose()


def test_migration_0008_downgrade_and_reupgrade(temp_sqlite_db):
    """Test clean downgrade to 0007 and subsequent re-upgrade idempotency."""
    cfg = _get_alembic_config(temp_sqlite_db["async_url"])

    # 1. Upgrade to 0008
    _run_in_isolated_thread(command.upgrade, cfg, "0008_cognitive_memory")

    # 2. Downgrade to 0007
    _run_in_isolated_thread(command.downgrade, cfg, "0007_phase_0_5_completion")

    engine = create_engine(temp_sqlite_db["sync_url"])
    try:
        insp = inspect(engine)
        tables = insp.get_table_names()
        assert "memory_items" not in tables
        assert "memory_embeddings" not in tables
        assert "memory_relations" not in tables
        assert "memory_access_events" not in tables
        # Pre-0008 tables must remain intact
        assert "devices" in tables
        assert "device_dispatches" in tables
    finally:
        engine.dispose()

    # 3. Re-upgrade to 0008 (idempotency check)
    _run_in_isolated_thread(command.upgrade, cfg, "0008_cognitive_memory")

    engine2 = create_engine(temp_sqlite_db["sync_url"])
    try:
        insp2 = inspect(engine2)
        tables2 = insp2.get_table_names()
        assert "memory_items" in tables2
        assert "memory_embeddings" in tables2
        assert "memory_relations" in tables2
        assert "memory_access_events" in tables2
    finally:
        engine2.dispose()


def test_migrated_schema_database_cascade_delete(temp_sqlite_db):
    """Verify foreign key cascading delete at database layer on migrated SQLite schema."""
    cfg = _get_alembic_config(temp_sqlite_db["async_url"])
    _run_in_isolated_thread(command.upgrade, cfg, "0008_cognitive_memory")

    engine = create_engine(temp_sqlite_db["sync_url"])

    @event.listens_for(engine, "connect")
    def set_sqlite_fk(dbapi_connection, connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    try:
        with engine.begin() as conn:
            item_id = str(uuid.uuid4())
            account_id = str(uuid.uuid4())
            owner_id = str(uuid.uuid4())
            target_id = str(uuid.uuid4())

            # Insert parent item and target item
            conn.execute(
                text(
                    "INSERT INTO memory_items (id, account_id, owner_id, memory_type, content) "
                    "VALUES (:id, :account_id, :owner_id, 'episodic', 'Cascade test item')"
                ),
                {"id": item_id, "account_id": account_id, "owner_id": owner_id},
            )
            conn.execute(
                text(
                    "INSERT INTO memory_items (id, account_id, owner_id, memory_type, content) "
                    "VALUES (:id, :account_id, :owner_id, 'semantic', 'Target item')"
                ),
                {"id": target_id, "account_id": account_id, "owner_id": owner_id},
            )

            # Insert child embedding
            emb_id = str(uuid.uuid4())
            conn.execute(
                text(
                    "INSERT INTO memory_embeddings (id, memory_id, embedding_model, dimension, embedding) "
                    "VALUES (:id, :mem_id, 'model-1', 3, '[0.1,0.2,0.3]')"
                ),
                {"id": emb_id, "mem_id": item_id},
            )

            # Insert child relation
            rel_id = str(uuid.uuid4())
            conn.execute(
                text(
                    "INSERT INTO memory_relations (id, source_memory_id, relation_type, target_memory_id) "
                    "VALUES (:id, :src, 'references', :tgt)"
                ),
                {"id": rel_id, "src": item_id, "tgt": target_id},
            )

            # Insert child access event
            event_id = str(uuid.uuid4())
            conn.execute(
                text(
                    "INSERT INTO memory_access_events (id, memory_id, access_purpose) "
                    "VALUES (:id, :mem_id, 'audit_verification')"
                ),
                {"id": event_id, "mem_id": item_id},
            )

        # Delete parent item
        with engine.begin() as conn:
            conn.execute(text("DELETE FROM memory_items WHERE id = :id"), {"id": item_id})

        # Confirm child rows were cascaded
        with engine.connect() as conn:
            emb_count = conn.execute(text("SELECT COUNT(*) FROM memory_embeddings WHERE id = :id"), {"id": emb_id}).scalar()
            rel_count = conn.execute(text("SELECT COUNT(*) FROM memory_relations WHERE id = :id"), {"id": rel_id}).scalar()
            evt_count = conn.execute(text("SELECT COUNT(*) FROM memory_access_events WHERE id = :id"), {"id": event_id}).scalar()
            target_count = conn.execute(text("SELECT COUNT(*) FROM memory_items WHERE id = :id"), {"id": target_id}).scalar()

            assert emb_count == 0, "Embedding record was not cascade-deleted"
            assert rel_count == 0, "Relation record was not cascade-deleted"
            assert evt_count == 0, "Access event record was not cascade-deleted"
            assert target_count == 1, "Target item should not have been deleted"

    finally:
        engine.dispose()


def test_migration_0008_postgresql_live(monkeypatch: pytest.MonkeyPatch):
    """Verify migration 0008 on live PostgreSQL if configured in environment."""
    pg_url = os.environ.get("SUNDAY_TEST_DB_URL") or os.environ.get("SUNDAY_DATABASE_URL", "")
    if not (pg_url.startswith("postgresql://") or pg_url.startswith("postgresql+")):
        pytest.skip("Live PostgreSQL environment not configured (set SUNDAY_TEST_DB_URL)")

    monkeypatch.setenv("SUNDAY_DATABASE_URL", pg_url)
    sync_pg_url = pg_url.replace("+asyncpg", "+psycopg2")
    cfg = _get_alembic_config(pg_url)

    pre_engine = create_engine(sync_pg_url)
    try:
        pre_tables = set(inspect(pre_engine).get_table_names())
    finally:
        pre_engine.dispose()
    if "alembic_version" in pre_tables and "memory_items" not in pre_tables:
        _run_in_isolated_thread(command.stamp, cfg, "base")

    _run_in_isolated_thread(command.upgrade, cfg, "0008_cognitive_memory")

    # Connect to verify vector extension and tables
    engine = create_engine(sync_pg_url)
    try:
        insp = inspect(engine)
        tables = insp.get_table_names()
        assert "memory_items" in tables
        assert "memory_embeddings" in tables
        assert "memory_relations" in tables
        assert "memory_access_events" in tables

        with engine.connect() as conn:
            ext_exists = conn.execute(
                text("SELECT COUNT(*) FROM pg_extension WHERE extname = 'vector'")
            ).scalar()
            assert ext_exists == 1, "PostgreSQL 'vector' extension was not initialized"
    finally:
        engine.dispose()
