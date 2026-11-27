"""Add pairing_codes table and device identity columns to api_tokens.

Revision ID: 0004_pairing_codes
Revises: 0003_api_tokens
"""

from alembic import op
import sqlalchemy as sa

revision = "0004_pairing_codes"
down_revision = "0003_api_tokens"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Pairing codes table — single-use, short-lived provisioning codes
    op.create_table(
        "pairing_codes",
        sa.Column("id", sa.String(length=36), primary_key=True, nullable=False),
        sa.Column("code_hash", sa.String(length=64), unique=True, nullable=False, index=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.Column("consumed", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("consumed_at", sa.DateTime(), nullable=True),
        sa.Column("client_ip", sa.String(length=45), nullable=True),
    )

    # Add device identity columns to api_tokens (optional/nullable — backward compatible)
    op.add_column("api_tokens", sa.Column("device_id", sa.String(length=36), nullable=True))
    op.add_column("api_tokens", sa.Column("device_name", sa.String(length=255), nullable=True))


def downgrade() -> None:
    op.drop_column("api_tokens", "device_name")
    op.drop_column("api_tokens", "device_id")
    op.drop_table("pairing_codes")

