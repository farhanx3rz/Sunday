"""Phase 0.5 device metadata, dispatch idempotency flag, progress, and rejection columns.

Revision ID: 0007_phase_0_5_completion
Revises: 0006_device_lease_receipts
"""
from alembic import op
import sqlalchemy as sa

revision = "0007_phase_0_5_completion"
down_revision = "0006_device_lease_receipts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("devices", sa.Column("worker_version", sa.String(length=64), nullable=True))
    op.add_column("devices", sa.Column("os_version", sa.String(length=128), nullable=True))
    op.add_column("devices", sa.Column("session_id", sa.Integer(), nullable=True))
    op.add_column(
        "devices",
        sa.Column("interactive_session", sa.Boolean(), nullable=False, server_default=sa.text("true")),
    )

    op.add_column(
        "device_dispatches",
        sa.Column("idempotent", sa.Boolean(), nullable=False, server_default=sa.text("true")),
    )
    op.add_column("device_dispatches", sa.Column("rejection_reason", sa.String(length=255), nullable=True))
    op.add_column("device_dispatches", sa.Column("progress_metadata", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("device_dispatches", "progress_metadata")
    op.drop_column("device_dispatches", "rejection_reason")
    op.drop_column("device_dispatches", "idempotent")

    op.drop_column("devices", "interactive_session")
    op.drop_column("devices", "session_id")
    op.drop_column("devices", "os_version")
    op.drop_column("devices", "worker_version")
