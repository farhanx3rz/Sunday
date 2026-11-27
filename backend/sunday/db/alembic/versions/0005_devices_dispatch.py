"""Add canonical Phase 0.5 device and dispatch records.

Revision ID: 0005_devices_dispatch
Revises: 0004_pairing_codes
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0005_devices_dispatch"
down_revision = "0004_pairing_codes"
branch_labels = None
depends_on = None


def upgrade() -> None:
    uuid = postgresql.UUID(as_uuid=False)
    op.create_table("devices",
        sa.Column("id", uuid, primary_key=True), sa.Column("account_id", sa.String(64), nullable=False),
        sa.Column("name", sa.String(255), nullable=False), sa.Column("credential_hash", sa.String(64), nullable=False),
        sa.Column("credential_epoch", sa.Integer, nullable=False, server_default="1"), sa.Column("credential_expires_at", sa.DateTime),
        sa.Column("revoked", sa.Boolean, nullable=False, server_default=sa.text("false")), sa.Column("revoked_at", sa.DateTime),
        sa.Column("last_seen_at", sa.DateTime), sa.Column("created_at", sa.DateTime, nullable=False), sa.Column("updated_at", sa.DateTime, nullable=False))
    op.create_index("ix_devices_account_id", "devices", ["account_id"])
    op.create_table("device_capabilities",
        sa.Column("id", uuid, primary_key=True), sa.Column("device_id", uuid, sa.ForeignKey("devices.id", ondelete="CASCADE"), nullable=False),
        sa.Column("capability_id", sa.String(128), nullable=False), sa.Column("healthy", sa.Boolean, nullable=False, server_default=sa.text("false")),
        sa.Column("created_at", sa.DateTime, nullable=False), sa.Column("updated_at", sa.DateTime, nullable=False),
        sa.UniqueConstraint("device_id", "capability_id", name="uq_device_capability"))
    op.create_index("ix_device_capabilities_device_id", "device_capabilities", ["device_id"])
    op.create_table("device_dispatches",
        sa.Column("id", uuid, primary_key=True), sa.Column("account_id", sa.String(64), nullable=False),
        sa.Column("device_id", uuid, sa.ForeignKey("devices.id"), nullable=False), sa.Column("task_id", uuid, sa.ForeignKey("tasks.id"), nullable=False),
        sa.Column("invocation_id", uuid, nullable=False, unique=True), sa.Column("lease_id", uuid, nullable=False, unique=True),
        sa.Column("proposal_hash", sa.String(64), nullable=False), sa.Column("idempotency_key", uuid, nullable=False),
        sa.Column("state", sa.String(32), nullable=False, server_default="queued"), sa.Column("expires_at", sa.DateTime, nullable=False),
        sa.Column("cancellation_version", sa.Integer, nullable=False, server_default="1"), sa.Column("result_metadata", sa.Text),
        sa.Column("created_at", sa.DateTime, nullable=False), sa.Column("updated_at", sa.DateTime, nullable=False),
        sa.UniqueConstraint("device_id", "idempotency_key", name="uq_device_dispatch_idempotency"))
    op.create_index("ix_device_dispatches_account_id", "device_dispatches", ["account_id"])
    op.create_index("ix_device_dispatches_device_id", "device_dispatches", ["device_id"])
    op.create_index("ix_device_dispatches_task_id", "device_dispatches", ["task_id"])
    op.create_index("ix_device_dispatches_state", "device_dispatches", ["state"])


def downgrade() -> None:
    op.drop_table("device_dispatches")
    op.drop_table("device_capabilities")
    op.drop_table("devices")
