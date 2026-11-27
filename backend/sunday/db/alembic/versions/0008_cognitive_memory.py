"""Cognitive memory schema migration.

Creates: memory_items, memory_embeddings, memory_relations, memory_access_events.
Includes pgvector extension initialization on PostgreSQL, cascading foreign keys,
and compound boundary isolation index on (account_id, owner_id).

Revision ID: 0008_cognitive_memory
Revises: 0007_phase_0_5_completion
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from sunday.memory.models import VectorType

revision = "0008_cognitive_memory"
down_revision = "0007_phase_0_5_completion"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute("CREATE EXTENSION IF NOT EXISTS vector")

    uuid = postgresql.UUID(as_uuid=False)

    # 1. memory_items
    op.create_table(
        "memory_items",
        sa.Column("id", uuid, primary_key=True, nullable=False),
        sa.Column("account_id", uuid, nullable=False),
        sa.Column("owner_id", uuid, nullable=False),
        sa.Column("memory_type", sa.String(50), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("normalized_content", sa.Text(), nullable=True),
        sa.Column("confidence", sa.Float(), nullable=False, server_default="1.0"),
        sa.Column("importance", sa.Float(), nullable=False, server_default="0.5"),
        sa.Column("sensitivity", sa.String(50), nullable=False, server_default="internal"),
        sa.Column("source_type", sa.String(50), nullable=False, server_default="task_result"),
        sa.Column("source_id", sa.String(100), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("status", sa.String(50), nullable=False, server_default="active"),
        sa.Column("expires_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
    )
    op.create_index("ix_memory_items_account_id", "memory_items", ["account_id"])
    op.create_index("ix_memory_items_owner_id", "memory_items", ["owner_id"])
    op.create_index("ix_memory_items_memory_type", "memory_items", ["memory_type"])
    op.create_index("ix_memory_items_status", "memory_items", ["status"])
    op.create_index("ix_memory_items_account_owner", "memory_items", ["account_id", "owner_id"])

    # 2. memory_embeddings
    op.create_table(
        "memory_embeddings",
        sa.Column("id", uuid, primary_key=True, nullable=False),
        sa.Column(
            "memory_id",
            uuid,
            sa.ForeignKey("memory_items.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("embedding_model", sa.String(100), nullable=False),
        sa.Column("dimension", sa.Integer(), nullable=False),
        sa.Column("embedding", VectorType(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
    )
    op.create_index("ix_memory_embeddings_memory_id", "memory_embeddings", ["memory_id"])

    # 3. memory_relations
    op.create_table(
        "memory_relations",
        sa.Column("id", uuid, primary_key=True, nullable=False),
        sa.Column(
            "source_memory_id",
            uuid,
            sa.ForeignKey("memory_items.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("relation_type", sa.String(50), nullable=False),
        sa.Column(
            "target_memory_id",
            uuid,
            sa.ForeignKey("memory_items.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("confidence", sa.Float(), nullable=False, server_default="1.0"),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.UniqueConstraint(
            "source_memory_id",
            "relation_type",
            "target_memory_id",
            name="uq_memory_relation",
        ),
    )
    op.create_index("ix_memory_relations_source_memory_id", "memory_relations", ["source_memory_id"])
    op.create_index("ix_memory_relations_target_memory_id", "memory_relations", ["target_memory_id"])

    # 4. memory_access_events
    op.create_table(
        "memory_access_events",
        sa.Column("id", uuid, primary_key=True, nullable=False),
        sa.Column(
            "memory_id",
            uuid,
            sa.ForeignKey("memory_items.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("task_id", uuid, nullable=True),
        sa.Column("access_purpose", sa.String(100), nullable=False),
        sa.Column("accessed_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
    )
    op.create_index("ix_memory_access_events_memory_id", "memory_access_events", ["memory_id"])
    op.create_index("ix_memory_access_events_task_id", "memory_access_events", ["task_id"])


def downgrade() -> None:
    op.drop_table("memory_access_events")
    op.drop_table("memory_relations")
    op.drop_table("memory_embeddings")
    op.drop_table("memory_items")
