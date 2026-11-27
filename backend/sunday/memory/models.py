"""Cognitive memory ORM models.

Authoritative SQL store for memory items, vector embeddings, relational graph
edges, and audit access events.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Optional

from sqlalchemy import (
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column, relationship, validates
from sqlalchemy.types import UserDefinedType

from sunday.db.connection import Base

try:
    from pgvector.sqlalchemy import Vector as _PgVector
    PGVECTOR_AVAILABLE = True
except ImportError:  # pragma: no cover
    _PgVector = None
    PGVECTOR_AVAILABLE = False


def _uuid() -> str:
    """Generate a UUID string."""
    return str(uuid.uuid4())


class TimestampMixin:
    """Standard timestamp mixin for memory entities."""

    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        default=lambda: datetime.now(timezone.utc).replace(tzinfo=None),
        onupdate=lambda: datetime.now(timezone.utc).replace(tzinfo=None),
        nullable=False,
    )


class MemoryType(str, Enum):
    """Classification of cognitive memories."""

    WORKING = "working"
    EPISODIC = "episodic"
    SEMANTIC = "semantic"
    PREFERENCE = "preference"
    PROCEDURAL = "procedural"


class MemoryStatus(str, Enum):
    """Lifecycle status of a memory item."""

    ACTIVE = "active"
    ARCHIVED = "archived"
    DELETED = "deleted"


class VectorType(UserDefinedType):
    """Dialect-resilient vector column type.

    Emits 'vector' (unconstrained dimension) or 'vector(dim)' for PostgreSQL
    pgvector DDL and falls back to a flexible vector representation on SQLite,
    handling python list/string serialization seamlessly across both dialects.
    """

    cache_ok = True

    def __init__(self, dim: Optional[int] = None) -> None:
        self.dim = dim

    def get_col_spec(self, **kw: Any) -> str:
        return "vector"

    def bind_processor(self, dialect: Any) -> Any:
        if dialect.name == "postgresql" and _PgVector is not None:
            pg_proc = _PgVector(None).bind_processor(dialect)
            if pg_proc:
                return pg_proc

        def process(value: Any) -> Optional[str]:
            if value is None:
                return None
            if isinstance(value, (list, tuple)):
                return f"[{','.join(str(float(x)) for x in value)}]"
            return str(value)

        return process

    def result_processor(self, dialect: Any, coltype: Any) -> Any:
        if dialect.name == "postgresql" and _PgVector is not None:
            pg_proc = _PgVector(None).result_processor(dialect, coltype)
            if pg_proc:
                return pg_proc

        def process(value: Any) -> Optional[list[float]]:
            if value is None:
                return None
            if isinstance(value, str):
                cleaned = value.strip("[]() \t\r\n")
                if not cleaned:
                    return []
                return [float(x.strip()) for x in cleaned.split(",")]
            if isinstance(value, (list, tuple)):
                return [float(x) for x in value]
            return value

        return process


# Alias Vector to VectorType for compatibility
Vector = VectorType


class MemoryItem(Base, TimestampMixin):
    """Authoritative cognitive memory item record.

    Boundary isolation invariant is strictly enforced via compound indexing on
    (account_id, owner_id).
    """

    __tablename__ = "memory_items"
    __table_args__ = (
        Index("ix_memory_items_account_owner", "account_id", "owner_id"),
    )

    id: Mapped[str] = mapped_column(
        PGUUID(as_uuid=False), primary_key=True, default=_uuid
    )
    account_id: Mapped[str] = mapped_column(
        PGUUID(as_uuid=False), nullable=False, index=True
    )
    owner_id: Mapped[str] = mapped_column(
        PGUUID(as_uuid=False), nullable=False, index=True
    )
    memory_type: Mapped[str] = mapped_column(
        String(50), nullable=False, index=True
    )
    content: Mapped[str] = mapped_column(Text, nullable=False)
    normalized_content: Mapped[Optional[str]] = mapped_column(
        Text, nullable=True
    )
    confidence: Mapped[float] = mapped_column(
        Float, default=1.0, nullable=False
    )
    importance: Mapped[float] = mapped_column(
        Float, default=0.5, nullable=False
    )
    sensitivity: Mapped[str] = mapped_column(
        String(50), default="internal", nullable=False
    )
    source_type: Mapped[str] = mapped_column(
        String(50), default="task_result", nullable=False
    )
    source_id: Mapped[Optional[str]] = mapped_column(
        String(100), nullable=True
    )
    version: Mapped[int] = mapped_column(
        Integer, default=1, nullable=False
    )
    status: Mapped[str] = mapped_column(
        String(50), default="active", nullable=False, index=True
    )
    expires_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime, nullable=True
    )
    project_tag: Mapped[Optional[str]] = mapped_column(
        String(120), nullable=True, index=True
    )
    metadata_json: Mapped[str] = mapped_column(
        Text, default="{}", nullable=False
    )

    embeddings: Mapped[list["MemoryEmbedding"]] = relationship(
        "MemoryEmbedding",
        back_populates="memory_item",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    outgoing_relations: Mapped[list["MemoryRelation"]] = relationship(
        "MemoryRelation",
        foreign_keys="[MemoryRelation.source_memory_id]",
        back_populates="source_memory",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    incoming_relations: Mapped[list["MemoryRelation"]] = relationship(
        "MemoryRelation",
        foreign_keys="[MemoryRelation.target_memory_id]",
        back_populates="target_memory",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    access_events: Mapped[list["MemoryAccessEvent"]] = relationship(
        "MemoryAccessEvent",
        back_populates="memory_item",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )

    @validates("id", "account_id", "owner_id", "source_id")
    def _validate_uuids(self, key: str, value: Any) -> Optional[str]:
        if value is None:
            return None
        if isinstance(value, uuid.UUID):
            return str(value)
        return str(value)


class MemoryEmbedding(Base):
    """Dense vector embedding representation for semantic retrieval."""

    __tablename__ = "memory_embeddings"

    id: Mapped[str] = mapped_column(
        PGUUID(as_uuid=False), primary_key=True, default=_uuid
    )
    memory_id: Mapped[str] = mapped_column(
        PGUUID(as_uuid=False),
        ForeignKey("memory_items.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    embedding_model: Mapped[str] = mapped_column(String(100), nullable=False)
    dimension: Mapped[int] = mapped_column(Integer, nullable=False)
    embedding: Mapped[Any] = mapped_column(VectorType(1536), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None), nullable=False
    )

    memory_item: Mapped["MemoryItem"] = relationship(
        "MemoryItem",
        back_populates="embeddings",
    )

    @validates("id", "memory_id")
    def _validate_uuids(self, key: str, value: Any) -> Optional[str]:
        if value is None:
            return None
        if isinstance(value, uuid.UUID):
            return str(value)
        return str(value)


class MemoryRelation(Base):
    """Directed graph relation between memory items."""

    __tablename__ = "memory_relations"
    __table_args__ = (
        UniqueConstraint(
            "source_memory_id",
            "relation_type",
            "target_memory_id",
            name="uq_memory_relation",
        ),
    )

    id: Mapped[str] = mapped_column(
        PGUUID(as_uuid=False), primary_key=True, default=_uuid
    )
    source_memory_id: Mapped[str] = mapped_column(
        PGUUID(as_uuid=False),
        ForeignKey("memory_items.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    relation_type: Mapped[str] = mapped_column(String(50), nullable=False)
    target_memory_id: Mapped[str] = mapped_column(
        PGUUID(as_uuid=False),
        ForeignKey("memory_items.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    confidence: Mapped[float] = mapped_column(
        Float, default=1.0, nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None), nullable=False
    )

    source_memory: Mapped["MemoryItem"] = relationship(
        "MemoryItem",
        foreign_keys=[source_memory_id],
        back_populates="outgoing_relations",
    )
    target_memory: Mapped["MemoryItem"] = relationship(
        "MemoryItem",
        foreign_keys=[target_memory_id],
        back_populates="incoming_relations",
    )

    @validates("id", "source_memory_id", "target_memory_id")
    def _validate_uuids(self, key: str, value: Any) -> Optional[str]:
        if value is None:
            return None
        if isinstance(value, uuid.UUID):
            return str(value)
        return str(value)


class MemoryAccessEvent(Base):
    """Audit log of memory retrieval and usage."""

    __tablename__ = "memory_access_events"

    id: Mapped[str] = mapped_column(
        PGUUID(as_uuid=False), primary_key=True, default=_uuid
    )
    memory_id: Mapped[str] = mapped_column(
        PGUUID(as_uuid=False),
        ForeignKey("memory_items.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    task_id: Mapped[Optional[str]] = mapped_column(
        PGUUID(as_uuid=False), nullable=True, index=True
    )
    access_purpose: Mapped[str] = mapped_column(String(100), nullable=False)
    accessed_at: Mapped[datetime] = mapped_column(
        DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None), nullable=False
    )

    memory_item: Mapped["MemoryItem"] = relationship(
        "MemoryItem",
        back_populates="access_events",
    )

    @validates("id", "memory_id", "task_id")
    def _validate_uuids(self, key: str, value: Any) -> Optional[str]:
        if value is None:
            return None
        if isinstance(value, uuid.UUID):
            return str(value)
        return str(value)


class PersonalProfileRecord(Base, TimestampMixin):
    """Scoped dynamic personal context profile and bounded emotional snapshot."""

    __tablename__ = "personal_profiles"
    __table_args__ = (
        UniqueConstraint("account_id", "owner_id", name="uq_personal_profiles_account_owner"),
        Index("ix_personal_profiles_account_owner", "account_id", "owner_id"),
    )

    id: Mapped[str] = mapped_column(
        PGUUID(as_uuid=False), primary_key=True, default=_uuid
    )
    account_id: Mapped[str] = mapped_column(
        PGUUID(as_uuid=False), nullable=False, index=True
    )
    owner_id: Mapped[str] = mapped_column(
        PGUUID(as_uuid=False), nullable=False, index=True
    )
    profile_json: Mapped[str] = mapped_column(
        Text, default="{}", nullable=False
    )
    emotional_state_json: Mapped[str] = mapped_column(
        Text, default="{}", nullable=False
    )
    version: Mapped[int] = mapped_column(
        Integer, default=1, nullable=False
    )

    @validates("id", "account_id", "owner_id")
    def _validate_uuids(self, key: str, value: Any) -> Optional[str]:
        if value is None:
            return None
        if isinstance(value, uuid.UUID):
            return str(value)
        return str(value)


class CapabilityEvent(Base):
    """Durable versioned history of capability registrations, health transitions, and failures."""

    __tablename__ = "capability_events"

    id: Mapped[str] = mapped_column(
        PGUUID(as_uuid=False), primary_key=True, default=_uuid
    )
    event_type: Mapped[str] = mapped_column(String(80), nullable=False, index=True)
    capability_id: Mapped[str] = mapped_column(String(160), nullable=False, index=True)
    version: Mapped[str] = mapped_column(String(32), nullable=False, default="1.0.0")
    source_module: Mapped[str] = mapped_column(String(160), nullable=False, default="")
    status: Mapped[str] = mapped_column(String(40), nullable=False, default="registered")
    details_json: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None), nullable=False, index=True
    )

    @validates("id")
    def _validate_uuids(self, key: str, value: Any) -> Optional[str]:
        if value is None:
            return None
        if isinstance(value, uuid.UUID):
            return str(value)
        return str(value)
