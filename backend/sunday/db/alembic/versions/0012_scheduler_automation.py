"""Phase 10 Scheduler & Proactive Tasks schema.

Revision ID: 0012_scheduler_automation
Revises: 0011_personal_self_awareness
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0012_scheduler_automation"
down_revision = "0011_personal_self_awareness"
branch_labels = None
depends_on = None


def upgrade() -> None:
    uuid = postgresql.UUID(as_uuid=False)

    op.create_table(
        "schedules",
        sa.Column("id", uuid, primary_key=True, nullable=False),
        sa.Column("account_id", sa.String(64), nullable=False),
        sa.Column("owner_id", sa.String(64), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("schedule_kind", sa.String(32), nullable=False, server_default="once"),
        sa.Column("user_request", sa.Text(), nullable=False),
        sa.Column("task_type", sa.String(64), nullable=False, server_default="automation"),
        sa.Column("skill_id", sa.String(128), nullable=True),
        sa.Column("target_device_id", uuid, nullable=True),
        sa.Column("timezone", sa.String(128), nullable=False, server_default="UTC"),
        sa.Column("schedule_rule", sa.String(255), nullable=False, server_default=""),
        sa.Column("recurrence_rule", sa.String(255), nullable=True),
        sa.Column("trigger_event_type", sa.String(128), nullable=True),
        sa.Column("trigger_filter_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("depends_on_task_id", uuid, nullable=True),
        sa.Column("depends_on_schedule_id", uuid, nullable=True),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("status", sa.String(32), nullable=False, server_default="active"),
        sa.Column("next_run_at", sa.DateTime(), nullable=True),
        sa.Column("last_run_at", sa.DateTime(), nullable=True),
        sa.Column("last_outcome", sa.String(64), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("retry_policy_json", sa.Text(), nullable=False, server_default='{"max_retries":2,"backoff_seconds":60}'),
        sa.Column("misfire_policy", sa.String(32), nullable=False, server_default="skip"),
        sa.Column("offline_device_policy", sa.String(32), nullable=False, server_default="defer"),
        sa.Column("permission_policy_ref", sa.String(128), nullable=False, server_default="restricted"),
        sa.Column("approval_expires_at", sa.DateTime(), nullable=True),
        sa.Column("proposal_hash", sa.String(64), nullable=False, server_default=""),
        sa.Column("consecutive_failures", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("metadata_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
    )
    op.create_index("ix_schedules_account_id", "schedules", ["account_id"])
    op.create_index("ix_schedules_owner_id", "schedules", ["owner_id"])
    op.create_index("ix_schedules_target_device_id", "schedules", ["target_device_id"])
    op.create_index("ix_schedules_trigger_event_type", "schedules", ["trigger_event_type"])
    op.create_index("ix_schedules_depends_on_task_id", "schedules", ["depends_on_task_id"])
    op.create_index("ix_schedules_depends_on_schedule_id", "schedules", ["depends_on_schedule_id"])
    op.create_index("ix_schedules_enabled", "schedules", ["enabled"])
    op.create_index("ix_schedules_status", "schedules", ["status"])
    op.create_index("ix_schedules_next_run_at", "schedules", ["next_run_at"])

    op.create_table(
        "schedule_runs",
        sa.Column("id", uuid, primary_key=True, nullable=False),
        sa.Column(
            "schedule_id",
            uuid,
            sa.ForeignKey("schedules.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("account_id", sa.String(64), nullable=False),
        sa.Column("idempotency_key", sa.String(128), nullable=False),
        sa.Column("scheduled_for", sa.DateTime(), nullable=False),
        sa.Column("attempt", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("status", sa.String(32), nullable=False, server_default="claimed"),
        sa.Column("task_id", uuid, nullable=True),
        sa.Column("outcome", sa.String(64), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(), nullable=True),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.UniqueConstraint("idempotency_key", name="uq_schedule_runs_idempotency_key"),
    )
    op.create_index("ix_schedule_runs_schedule_id", "schedule_runs", ["schedule_id"])
    op.create_index("ix_schedule_runs_account_id", "schedule_runs", ["account_id"])
    op.create_index("ix_schedule_runs_status", "schedule_runs", ["status"])
    op.create_index("ix_schedule_runs_task_id", "schedule_runs", ["task_id"])


def downgrade() -> None:
    op.drop_index("ix_schedule_runs_task_id", table_name="schedule_runs")
    op.drop_index("ix_schedule_runs_status", table_name="schedule_runs")
    op.drop_index("ix_schedule_runs_account_id", table_name="schedule_runs")
    op.drop_index("ix_schedule_runs_schedule_id", table_name="schedule_runs")
    op.drop_table("schedule_runs")

    op.drop_index("ix_schedules_next_run_at", table_name="schedules")
    op.drop_index("ix_schedules_status", table_name="schedules")
    op.drop_index("ix_schedules_enabled", table_name="schedules")
    op.drop_index("ix_schedules_depends_on_schedule_id", table_name="schedules")
    op.drop_index("ix_schedules_depends_on_task_id", table_name="schedules")
    op.drop_index("ix_schedules_trigger_event_type", table_name="schedules")
    op.drop_index("ix_schedules_target_device_id", table_name="schedules")
    op.drop_index("ix_schedules_owner_id", table_name="schedules")
    op.drop_index("ix_schedules_account_id", table_name="schedules")
    op.drop_table("schedules")
