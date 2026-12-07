"""Remediation: canonical execution events, skill learning stats, and durable coding workspaces.

Revision ID: 0014_remediation_evidence_and_tenancy
Revises: 0013_skills_workflows
"""

from alembic import op
import sqlalchemy as sa


revision = "0014_remediation_evidence_and_tenancy"
down_revision = "0013_skills_workflows"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "execution_events",
        sa.Column("event_id", sa.String(64), primary_key=True, nullable=False),
        sa.Column("schema_version", sa.String(16), nullable=False, server_default="1.0"),
        sa.Column("account_id", sa.String(64), nullable=False),
        sa.Column("owner_id", sa.String(64), nullable=True),
        sa.Column("task_id", sa.String(64), nullable=True),
        sa.Column("correlation_id", sa.String(64), nullable=True),
        sa.Column("invocation_id", sa.String(64), nullable=True),
        sa.Column("experiment_id", sa.String(64), nullable=True),
        sa.Column("capability_id", sa.String(128), nullable=True),
        sa.Column("tool_id", sa.String(128), nullable=True),
        sa.Column("tool_version", sa.String(32), nullable=True),
        sa.Column("model_provider", sa.String(64), nullable=True),
        sa.Column("model_name", sa.String(128), nullable=True),
        sa.Column("execution_mode", sa.String(32), nullable=False, server_default="local"),
        sa.Column("started_at", sa.DateTime(), nullable=True),
        sa.Column("completed_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("duration_ms", sa.Float(), nullable=False, server_default="0"),
        sa.Column("execution_status", sa.String(32), nullable=False),
        sa.Column("verification_status", sa.String(32), nullable=False, server_default="not_verified"),
        sa.Column("failure_category", sa.String(64), nullable=False, server_default="none"),
        sa.Column("retry_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("approval_outcome", sa.String(32), nullable=False, server_default="not_required"),
        sa.Column("evidence_references_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("source_component", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.UniqueConstraint("source_component", "invocation_id", name="uq_exec_events_source_inv"),
    )
    op.create_index("ix_execution_events_account_id", "execution_events", ["account_id"])
    op.create_index("ix_execution_events_task_id", "execution_events", ["task_id"])
    op.create_index("ix_execution_events_correlation_id", "execution_events", ["correlation_id"])
    op.create_index("ix_execution_events_capability_id", "execution_events", ["capability_id"])

    op.create_table(
        "skill_learning_stats",
        sa.Column("account_id", sa.String(64), primary_key=True, nullable=False),
        sa.Column("skill_id", sa.String(128), primary_key=True, nullable=False),
        sa.Column("skill_version", sa.String(32), primary_key=True, nullable=False),
        sa.Column("runs", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("successes", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("failures", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("verified_passes", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("not_verified_runs", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("total_latency_ms", sa.Float(), nullable=False, server_default="0"),
        sa.Column("avg_latency_ms", sa.Float(), nullable=False, server_default="0"),
        sa.Column("success_rate", sa.Float(), nullable=True),
        sa.Column("failure_categories_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("recent_errors_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("feedback_notes_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
    )

    op.create_table(
        "coding_workspaces",
        sa.Column("workspace_id", sa.String(64), primary_key=True, nullable=False),
        sa.Column("account_id", sa.String(64), nullable=False),
        sa.Column("name", sa.String(160), nullable=False),
        sa.Column("repo_path", sa.Text(), nullable=False),
        sa.Column("sandbox_mode", sa.String(32), nullable=False, server_default="governed_local"),
        sa.Column("session_json", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
    )
    op.create_index("ix_coding_workspaces_account_id", "coding_workspaces", ["account_id"])

    op.create_table(
        "coding_dispatch_receipts",
        sa.Column("workspace_id", sa.String(64), primary_key=True, nullable=False),
        sa.Column("request_id", sa.String(128), primary_key=True, nullable=False),
        sa.Column("account_id", sa.String(64), nullable=False),
        sa.Column("receipt_json", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
    )
    op.create_index("ix_coding_dispatch_receipts_account_id", "coding_dispatch_receipts", ["account_id"])


def downgrade() -> None:
    op.drop_index("ix_coding_dispatch_receipts_account_id", table_name="coding_dispatch_receipts")
    op.drop_table("coding_dispatch_receipts")
    op.drop_index("ix_coding_workspaces_account_id", table_name="coding_workspaces")
    op.drop_table("coding_workspaces")
    op.drop_table("skill_learning_stats")
    op.drop_index("ix_execution_events_capability_id", table_name="execution_events")
    op.drop_index("ix_execution_events_correlation_id", table_name="execution_events")
    op.drop_index("ix_execution_events_task_id", table_name="execution_events")
    op.drop_index("ix_execution_events_account_id", table_name="execution_events")
    op.drop_table("execution_events")
