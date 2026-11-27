"""Persist device pairing challenges, lease lifecycle, and duplicate receipts.

Revision ID: 0006_device_lease_receipts
Revises: 0005_devices_dispatch
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0006_device_lease_receipts"
down_revision = "0005_devices_dispatch"
branch_labels = None
depends_on = None


def upgrade() -> None:
    uuid = postgresql.UUID(as_uuid=False)
    op.create_table("device_pairing_challenges",
        sa.Column("id", uuid, primary_key=True), sa.Column("account_id", sa.String(64), nullable=False),
        sa.Column("secret_hash", sa.String(64), nullable=False), sa.Column("expires_at", sa.DateTime, nullable=False),
        sa.Column("consumed_at", sa.DateTime), sa.Column("created_at", sa.DateTime, nullable=False), sa.Column("updated_at", sa.DateTime, nullable=False))
    op.create_index("ix_device_pairing_challenges_account_id", "device_pairing_challenges", ["account_id"])
    op.create_table("dispatch_leases",
        sa.Column("id", uuid, primary_key=True), sa.Column("dispatch_id", uuid, sa.ForeignKey("device_dispatches.id", ondelete="CASCADE"), unique=True, nullable=False),
        sa.Column("device_id", uuid, sa.ForeignKey("devices.id", ondelete="CASCADE"), nullable=False), sa.Column("account_id", sa.String(64), nullable=False),
        sa.Column("expires_at", sa.DateTime, nullable=False), sa.Column("cancellation_version", sa.Integer, nullable=False, server_default="1"),
        sa.Column("acknowledged_at", sa.DateTime), sa.Column("completed_at", sa.DateTime), sa.Column("created_at", sa.DateTime, nullable=False), sa.Column("updated_at", sa.DateTime, nullable=False))
    op.create_index("ix_dispatch_leases_device_id", "dispatch_leases", ["device_id"])
    op.create_index("ix_dispatch_leases_account_id", "dispatch_leases", ["account_id"])
    op.create_table("dispatch_receipts",
        sa.Column("id", uuid, primary_key=True), sa.Column("dispatch_id", uuid, sa.ForeignKey("device_dispatches.id", ondelete="CASCADE"), nullable=False),
        sa.Column("receipt_type", sa.String(16), nullable=False), sa.Column("created_at", sa.DateTime, nullable=False), sa.Column("updated_at", sa.DateTime, nullable=False))
    op.create_index("ix_dispatch_receipts_dispatch_id", "dispatch_receipts", ["dispatch_id"])


def downgrade() -> None:
    op.drop_table("dispatch_receipts")
    op.drop_table("dispatch_leases")
    op.drop_table("device_pairing_challenges")
