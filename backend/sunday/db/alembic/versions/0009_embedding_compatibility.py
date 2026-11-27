"""Enforce embedding-vector metadata compatibility.

Revision ID: 0009_embedding_compatibility
Revises: 0008_cognitive_memory

This intentionally leaves 0008 untouched. Existing databases may already
have applied it, so compatibility belongs in a forward migration.
"""

from alembic import op


revision = "0009_embedding_compatibility"
down_revision = "0008_cognitive_memory"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.create_check_constraint(
            "ck_memory_embeddings_dimension_matches_vector",
            "memory_embeddings",
            "dimension = vector_dims(embedding)",
        )
        op.create_index(
            "ix_memory_embeddings_model_dimension",
            "memory_embeddings",
            ["embedding_model", "dimension"],
        )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.drop_index("ix_memory_embeddings_model_dimension", table_name="memory_embeddings")
        op.drop_constraint(
            "ck_memory_embeddings_dimension_matches_vector",
            "memory_embeddings",
            type_="check",
        )
