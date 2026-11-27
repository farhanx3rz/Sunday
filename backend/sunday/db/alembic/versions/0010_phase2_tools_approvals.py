"""Phase 2 (Milestone 02E): Hash-bound tool approvals and persisted invocations.

Revision ID: 0010_phase2_tools_approvals
Revises: 0009_embedding_compatibility
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0010_phase2_tools_approvals"
down_revision = "0009_embedding_compatibility"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "tool_approvals",
        sa.Column("id", postgresql.UUID(as_uuid=False), primary_key=True),
        sa.Column("task_id", postgresql.UUID(as_uuid=False), nullable=False),
        sa.Column("step_id", sa.String(128), nullable=False),
        sa.Column("account_id", sa.String(64), nullable=False),
        sa.Column("owner_id", sa.String(64), nullable=False),
        sa.Column("tool_id", sa.String(128), nullable=False),
        sa.Column("tool_version", sa.String(32), nullable=False, server_default="1"),
        sa.Column("arguments_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("target_binding", sa.String(255), nullable=True),
        sa.Column("proposal_hash", sa.String(64), nullable=False),
        sa.Column("bound_hash", sa.String(64), nullable=False),
        sa.Column("status", sa.String(32), nullable=False, server_default="pending"),
        sa.Column("reason", sa.Text(), nullable=False, server_default=""),
        sa.Column("approved_by", sa.String(255), nullable=True),
        sa.Column("approved_from_client", sa.String(255), nullable=True),
        sa.Column("approval_receipt", sa.String(255), nullable=True),
        sa.Column("one_time_use", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.Column("decided_at", sa.DateTime(), nullable=True),
        sa.Column("consumed_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_tool_approvals_task_id", "tool_approvals", ["task_id"])
    op.create_index("ix_tool_approvals_status", "tool_approvals", ["status"])
    op.create_index("ix_tool_approvals_bound_hash", "tool_approvals", ["bound_hash"])

    op.create_table(
        "tool_invocations",
        sa.Column("id", postgresql.UUID(as_uuid=False), primary_key=True),
        sa.Column("task_id", postgresql.UUID(as_uuid=False), nullable=False),
        sa.Column("step_id", sa.String(128), nullable=False),
        sa.Column("account_id", sa.String(64), nullable=False),
        sa.Column("owner_id", sa.String(64), nullable=False),
        sa.Column("tool_id", sa.String(128), nullable=False),
        sa.Column("tool_version", sa.String(32), nullable=False, server_default="1"),
        sa.Column("execution_location", sa.String(32), nullable=False, server_default="cloud"),
        sa.Column("proposal_hash", sa.String(64), nullable=False),
        sa.Column("idempotency_key", sa.String(64), nullable=True),
        sa.Column("approval_id", postgresql.UUID(as_uuid=False), nullable=True),
        sa.Column("device_id", postgresql.UUID(as_uuid=False), nullable=True),
        sa.Column("dispatch_id", postgresql.UUID(as_uuid=False), nullable=True),
        sa.Column("lease_id", postgresql.UUID(as_uuid=False), nullable=True),
        sa.Column("state", sa.String(32), nullable=False, server_default="queued"),
        sa.Column("arguments_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("result_json", sa.Text(), nullable=True),
        sa.Column("summary", sa.Text(), nullable=False, server_default=""),
        sa.Column("exit_code", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("duration_ms", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("retry_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("verified", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("error_code", sa.String(64), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("task_id", "step_id", "idempotency_key", name="uq_tool_invocation_idempotency"),
    )
    op.create_index("ix_tool_invocations_task_id", "tool_invocations", ["task_id"])
    op.create_index("ix_tool_invocations_tool_id", "tool_invocations", ["tool_id"])
    op.create_index("ix_tool_invocations_state", "tool_invocations", ["state"])


def downgrade() -> None:
    op.drop_table("tool_invocations")
    op.drop_table("tool_approvals")
