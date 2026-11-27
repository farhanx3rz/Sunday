"""Unit test suite for Sunday cognitive memory ORM models.

Tests schema definitions, field defaults, nullability, UUID coercion,
bidirectional relationship traversal, SQLite foreign key cascade deletion,
optimistic concurrency control versioning, unique constraints, and Base
metadata registration.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
import pytest
from sqlalchemy import create_engine, event, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from sunday.db.connection import Base
from sunday.db.models import (
    MemoryAccessEvent,
    MemoryEmbedding,
    MemoryItem,
    MemoryRelation,
    MemoryStatus,
    MemoryType,
    VectorType,
)


@pytest.fixture
def sqlite_engine():
    """In-memory SQLite engine configured with foreign key enforcement."""
    engine = create_engine("sqlite:///:memory:", echo=False)

    @event.listens_for(engine, "connect")
    def enable_sqlite_fk(dbapi_connection, connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(engine)
    yield engine
    Base.metadata.drop_all(engine)
    engine.dispose()


@pytest.fixture
def db_session(sqlite_engine):
    """Database session for test execution."""
    with Session(sqlite_engine) as session:
        yield session


def test_base_metadata_registration():
    """Verify that all 4 memory tables are registered on shared Base metadata."""
    tables = Base.metadata.tables
    assert "memory_items" in tables
    assert "memory_embeddings" in tables
    assert "memory_relations" in tables
    assert "memory_access_events" in tables

    # Verify compound index on memory_items
    item_table = tables["memory_items"]
    index_names = {idx.name for idx in item_table.indexes}
    assert "ix_memory_items_account_owner" in index_names

    compound_idx = next(idx for idx in item_table.indexes if idx.name == "ix_memory_items_account_owner")
    column_names = [col.name for col in compound_idx.columns]
    assert column_names == ["account_id", "owner_id"]


def test_memory_type_and_status_enums():
    """Verify enum members and string representations."""
    assert MemoryType.WORKING == "working"
    assert MemoryType.EPISODIC == "episodic"
    assert MemoryType.SEMANTIC == "semantic"
    assert MemoryType.PREFERENCE == "preference"

    assert MemoryStatus.ACTIVE == "active"
    assert MemoryStatus.ARCHIVED == "archived"
    assert MemoryStatus.DELETED == "deleted"


def test_memory_item_defaults_and_timestamps(db_session: Session):
    """Verify default field values, optimistic concurrency version, and timestamps."""
    account_id = str(uuid.uuid4())
    owner_id = str(uuid.uuid4())

    item = MemoryItem(
        account_id=account_id,
        owner_id=owner_id,
        memory_type=MemoryType.EPISODIC.value,
        content="The user mentioned they live in Seattle.",
    )
    db_session.add(item)
    db_session.commit()
    db_session.refresh(item)

    assert item.id is not None
    assert len(item.id) == 36
    assert item.confidence == 1.0
    assert item.importance == 0.5
    assert item.sensitivity == "internal"
    assert item.source_type == "task_result"
    assert item.source_id is None
    assert item.version == 1
    assert item.status == "active"
    assert item.normalized_content is None
    assert item.expires_at is None
    assert isinstance(item.created_at, datetime)
    assert isinstance(item.updated_at, datetime)


def test_memory_item_nullable_and_custom_fields(db_session: Session):
    """Verify explicit assignment of optional and nullable fields."""
    account_id = str(uuid.uuid4())
    owner_id = str(uuid.uuid4())
    expiry = datetime.utcnow() + timedelta(days=30)

    item = MemoryItem(
        account_id=account_id,
        owner_id=owner_id,
        memory_type=MemoryType.PREFERENCE.value,
        content="Prefers dark theme in all IDE applications.",
        normalized_content="prefers dark theme ide",
        confidence=0.95,
        importance=0.8,
        sensitivity="confidential",
        source_type="user_preference",
        source_id="pref_cfg_001",
        version=2,
        status=MemoryStatus.ACTIVE.value,
        expires_at=expiry,
    )
    db_session.add(item)
    db_session.commit()
    db_session.refresh(item)

    assert item.normalized_content == "prefers dark theme ide"
    assert item.confidence == 0.95
    assert item.importance == 0.8
    assert item.sensitivity == "confidential"
    assert item.source_type == "user_preference"
    assert item.source_id == "pref_cfg_001"
    assert item.version == 2
    assert item.expires_at == expiry


def test_uuid_coercion_from_python_uuid_objects(db_session: Session):
    """Verify that UUID fields accept python uuid.UUID instances without SQLite errors."""
    account_uuid = uuid.uuid4()
    owner_uuid = uuid.uuid4()
    item_uuid = uuid.uuid4()
    source_uuid = uuid.uuid4()

    item = MemoryItem(
        id=item_uuid,
        account_id=account_uuid,
        owner_id=owner_uuid,
        memory_type=MemoryType.WORKING.value,
        content="Active scratchpad context",
        source_id=source_uuid,
    )
    db_session.add(item)
    db_session.commit()

    assert item.id == str(item_uuid)
    assert item.account_id == str(account_uuid)
    assert item.owner_id == str(owner_uuid)
    assert item.source_id == str(source_uuid)

    # Embedding with uuid.UUID
    emb_uuid = uuid.uuid4()
    embedding = MemoryEmbedding(
        id=emb_uuid,
        memory_id=item_uuid,
        embedding_model="text-embedding-3-small",
        dimension=4,
        embedding=[0.1, 0.2, 0.3, 0.4],
    )
    db_session.add(embedding)
    db_session.commit()
    assert embedding.id == str(emb_uuid)
    assert embedding.memory_id == str(item_uuid)

    # Access event with uuid.UUID task_id
    task_uuid = uuid.uuid4()
    event_uuid = uuid.uuid4()
    access_event = MemoryAccessEvent(
        id=event_uuid,
        memory_id=item_uuid,
        task_id=task_uuid,
        access_purpose="task_enrichment",
    )
    db_session.add(access_event)
    db_session.commit()
    assert access_event.id == str(event_uuid)
    assert access_event.task_id == str(task_uuid)


def test_vector_type_roundtrip_serialization(db_session: Session):
    """Verify VectorType roundtripping of lists of floats."""
    account_id = str(uuid.uuid4())
    owner_id = str(uuid.uuid4())

    item = MemoryItem(
        account_id=account_id,
        owner_id=owner_id,
        memory_type=MemoryType.SEMANTIC.value,
        content="Vector embedding test content",
    )
    db_session.add(item)
    db_session.commit()

    test_vectors = [
        [0.05, -0.12, 0.88, 0.0],
        [0.1] * 1536,
        [],
    ]

    for vec in test_vectors:
        emb = MemoryEmbedding(
            memory_id=item.id,
            embedding_model="openai-3-small",
            dimension=len(vec),
            embedding=vec,
        )
        db_session.add(emb)
        db_session.commit()
        db_session.refresh(emb)

        assert emb.embedding == [float(x) for x in vec]


def test_relationship_traversal(db_session: Session):
    """Verify bidirectional navigation between MemoryItem and child records."""
    account_id = str(uuid.uuid4())
    owner_id = str(uuid.uuid4())

    source_item = MemoryItem(
        account_id=account_id,
        owner_id=owner_id,
        memory_type=MemoryType.EPISODIC.value,
        content="Source memory",
    )
    target_item = MemoryItem(
        account_id=account_id,
        owner_id=owner_id,
        memory_type=MemoryType.SEMANTIC.value,
        content="Target concept memory",
    )
    db_session.add_all([source_item, target_item])
    db_session.commit()

    # Add child entities
    embedding = MemoryEmbedding(
        memory_id=source_item.id,
        embedding_model="text-embedding-3-small",
        dimension=3,
        embedding=[0.1, 0.2, 0.3],
    )
    relation = MemoryRelation(
        source_memory_id=source_item.id,
        relation_type="associated_with",
        target_memory_id=target_item.id,
        confidence=0.9,
    )
    access_event = MemoryAccessEvent(
        memory_id=source_item.id,
        task_id=str(uuid.uuid4()),
        access_purpose="relevance_lookup",
    )
    db_session.add_all([embedding, relation, access_event])
    db_session.commit()

    # Traverse from source
    db_session.expire_all()
    loaded_source = db_session.get(MemoryItem, source_item.id)
    assert len(loaded_source.embeddings) == 1
    assert loaded_source.embeddings[0].id == embedding.id
    assert loaded_source.embeddings[0].memory_item.id == source_item.id

    assert len(loaded_source.outgoing_relations) == 1
    assert loaded_source.outgoing_relations[0].target_memory.id == target_item.id

    assert len(loaded_source.access_events) == 1
    assert loaded_source.access_events[0].id == access_event.id
    assert loaded_source.access_events[0].memory_item.id == source_item.id

    # Traverse from target
    loaded_target = db_session.get(MemoryItem, target_item.id)
    assert len(loaded_target.incoming_relations) == 1
    assert loaded_target.incoming_relations[0].source_memory.id == source_item.id


def test_foreign_key_cascade_deletion(db_session: Session):
    """Verify that deleting a MemoryItem purges embeddings, relations, and access events."""
    account_id = str(uuid.uuid4())
    owner_id = str(uuid.uuid4())

    item_a = MemoryItem(account_id=account_id, owner_id=owner_id, memory_type=MemoryType.EPISODIC.value, content="Item A")
    item_b = MemoryItem(account_id=account_id, owner_id=owner_id, memory_type=MemoryType.EPISODIC.value, content="Item B")
    db_session.add_all([item_a, item_b])
    db_session.commit()

    emb_id = str(uuid.uuid4())
    emb = MemoryEmbedding(id=emb_id, memory_id=item_a.id, embedding_model="m", dimension=2, embedding=[0.1, 0.2])

    rel_ab_id = str(uuid.uuid4())
    rel_ab = MemoryRelation(id=rel_ab_id, source_memory_id=item_a.id, relation_type="links_to", target_memory_id=item_b.id)

    rel_ba_id = str(uuid.uuid4())
    rel_ba = MemoryRelation(id=rel_ba_id, source_memory_id=item_b.id, relation_type="backlinked_by", target_memory_id=item_a.id)

    acc_id = str(uuid.uuid4())
    acc = MemoryAccessEvent(id=acc_id, memory_id=item_a.id, access_purpose="test_audit")

    db_session.add_all([emb, rel_ab, rel_ba, acc])
    db_session.commit()

    # Delete parent item_a
    db_session.delete(item_a)
    db_session.commit()

    assert db_session.get(MemoryItem, item_a.id) is None
    assert db_session.get(MemoryEmbedding, emb_id) is None
    assert db_session.get(MemoryRelation, rel_ab_id) is None
    assert db_session.get(MemoryRelation, rel_ba_id) is None
    assert db_session.get(MemoryAccessEvent, acc_id) is None

    # item_b should remain
    assert db_session.get(MemoryItem, item_b.id) is not None


def test_memory_relation_unique_constraint(db_session: Session):
    """Verify that duplicate (source_memory_id, relation_type, target_memory_id) violates uniqueness."""
    account_id = str(uuid.uuid4())
    owner_id = str(uuid.uuid4())

    item_1 = MemoryItem(account_id=account_id, owner_id=owner_id, memory_type=MemoryType.SEMANTIC.value, content="Node 1")
    item_2 = MemoryItem(account_id=account_id, owner_id=owner_id, memory_type=MemoryType.SEMANTIC.value, content="Node 2")
    db_session.add_all([item_1, item_2])
    db_session.commit()

    rel1 = MemoryRelation(source_memory_id=item_1.id, relation_type="similar_to", target_memory_id=item_2.id)
    db_session.add(rel1)
    db_session.commit()

    rel2 = MemoryRelation(source_memory_id=item_1.id, relation_type="similar_to", target_memory_id=item_2.id)
    db_session.add(rel2)
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()


def test_optimistic_concurrency_control_versioning(db_session: Session):
    """Verify optimistic concurrency control version incrementing."""
    account_id = str(uuid.uuid4())
    owner_id = str(uuid.uuid4())

    item = MemoryItem(
        account_id=account_id,
        owner_id=owner_id,
        memory_type=MemoryType.WORKING.value,
        content="Initial revision",
    )
    db_session.add(item)
    db_session.commit()
    assert item.version == 1

    # Simulate OCC update
    item.content = "Second revision"
    item.version += 1
    db_session.commit()
    db_session.refresh(item)

    assert item.content == "Second revision"
    assert item.version == 2
