"""Phase 9 Skills & Reusable Workflows schema.

Revision ID: 0013_skills_workflows
Revises: 0012_scheduler_automation
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0013_skills_workflows"
down_revision = "0012_scheduler_automation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    uuid = postgresql.UUID(as_uuid=False)

    op.create_table(
        "skills",
        sa.Column("id", uuid, primary_key=True, nullable=False),
        sa.Column("account_id", sa.String(64), nullable=False),
        sa.Column("owner_id", sa.String(64), nullable=False),
        sa.Column("skill_id", sa.String(128), nullable=False),
        sa.Column("version", sa.String(32), nullable=False, server_default="1.0.0"),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("source", sa.String(32), nullable=False, server_default="user"),
        sa.Column("trust_state", sa.String(32), nullable=False, server_default="untrusted"),
        sa.Column("lifecycle_state", sa.String(32), nullable=False, server_default="discovered"),
        sa.Column("definition_json", sa.Text(), nullable=False),
        sa.Column("integrity_hash", sa.String(64), nullable=False, server_default=""),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("execution_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_executed_at", sa.DateTime(), nullable=True),
        sa.Column("last_reviewed_at", sa.DateTime(), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.UniqueConstraint("account_id", "skill_id", "version", name="uq_skills_account_skill_version"),
    )
    op.create_index("ix_skills_account_id", "skills", ["account_id"])
    op.create_index("ix_skills_owner_id", "skills", ["owner_id"])
    op.create_index("ix_skills_skill_id", "skills", ["skill_id"])
    op.create_index("ix_skills_trust_state", "skills", ["trust_state"])
    op.create_index("ix_skills_lifecycle_state", "skills", ["lifecycle_state"])
    op.create_index("ix_skills_enabled", "skills", ["enabled"])


def downgrade() -> None:
    op.drop_index("ix_skills_enabled", table_name="skills")
    op.drop_index("ix_skills_lifecycle_state", table_name="skills")
    op.drop_index("ix_skills_trust_state", table_name="skills")
    op.drop_index("ix_skills_skill_id", table_name="skills")
    op.drop_index("ix_skills_owner_id", table_name="skills")
    op.drop_index("ix_skills_account_id", table_name="skills")
    op.drop_table("skills")
