"""Add payload_hash and envelope_metadata to device_dispatches for idempotency integrity.

Revision ID: 0015_device_dispatch_payload
Revises: 0014_remediation_evidence
"""

from alembic import op
import sqlalchemy as sa


revision = "0015_device_dispatch_payload"
down_revision = "0014_remediation_evidence"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("device_dispatches", sa.Column("payload_hash", sa.String(64), nullable=True))
    op.add_column("device_dispatches", sa.Column("envelope_metadata", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("device_dispatches", "envelope_metadata")
    op.drop_column("device_dispatches", "payload_hash")
