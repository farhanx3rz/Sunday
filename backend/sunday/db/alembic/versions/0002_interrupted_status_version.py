"""Add version column for optimistic locking and INTERRUPTED status support.

The INTERRUPTED status is stored as a string in the status column — no schema
change is needed for that. This migration adds the `version` integer column to
the `tasks` table for optimistic locking.

Revision ID: 0002_interrupted_status_version
Revises: 0001_initial
"""

from alembic import op
import sqlalchemy as sa

revision = "0002_interrupted_status_version"
down_revision = "0001_initial"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Add optimistic locking version column to tasks
    op.add_column(
        "tasks",
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
    )


def downgrade() -> None:
    op.drop_column("tasks", "version")

