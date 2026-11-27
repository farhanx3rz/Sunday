"""Personal Intelligence, Living Memory, and Self-Awareness schema additions.

Revision ID: 0011_personal_intelligence_and_self_awareness
Revises: 0010_phase2_tools_approvals
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0011_personal_self_awareness"
down_revision = "0010_phase2_tools_approvals"
branch_labels = None
depends_on = None


def upgrade() -> None:
    uuid = postgresql.UUID(as_uuid=False)

    op.add_column("conversations", sa.Column("account_id", uuid, nullable=True))
    op.add_column("conversations", sa.Column("owner_id", uuid, nullable=True))
    op.create_index("ix_conversations_account_id", "conversations", ["account_id"])
    op.create_index("ix_conversations_owner_id", "conversations", ["owner_id"])

    op.add_column(
        "messages",
        sa.Column("metadata_json", sa.Text(), nullable=False, server_default="{}"),
    )

    op.add_column("memory_items", sa.Column("project_tag", sa.String(120), nullable=True))
    op.add_column(
        "memory_items",
        sa.Column("metadata_json", sa.Text(), nullable=False, server_default="{}"),
    )
    op.create_index("ix_memory_items_project_tag", "memory_items", ["project_tag"])

    op.create_table(
        "personal_profiles",
        sa.Column("id", uuid, primary_key=True, nullable=False),
        sa.Column("account_id", uuid, nullable=False),
        sa.Column("owner_id", uuid, nullable=False),
        sa.Column("profile_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("emotional_state_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.UniqueConstraint("account_id", "owner_id", name="uq_personal_profiles_account_owner"),
    )
    op.create_index("ix_personal_profiles_account_id", "personal_profiles", ["account_id"])
    op.create_index("ix_personal_profiles_owner_id", "personal_profiles", ["owner_id"])
    op.create_index("ix_personal_profiles_account_owner", "personal_profiles", ["account_id", "owner_id"])

    op.create_table(
        "capability_events",
        sa.Column("id", uuid, primary_key=True, nullable=False),
        sa.Column("event_type", sa.String(80), nullable=False),
        sa.Column("capability_id", sa.String(160), nullable=False),
        sa.Column("version", sa.String(32), nullable=False, server_default="1.0.0"),
        sa.Column("source_module", sa.String(160), nullable=False, server_default=""),
        sa.Column("status", sa.String(40), nullable=False, server_default="registered"),
        sa.Column("details_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
    )
    op.create_index("ix_capability_events_event_type", "capability_events", ["event_type"])
    op.create_index("ix_capability_events_capability_id", "capability_events", ["capability_id"])
    op.create_index("ix_capability_events_created_at", "capability_events", ["created_at"])


def downgrade() -> None:
    op.drop_index("ix_capability_events_created_at", table_name="capability_events")
    op.drop_index("ix_capability_events_capability_id", table_name="capability_events")
    op.drop_index("ix_capability_events_event_type", table_name="capability_events")
    op.drop_table("capability_events")

    op.drop_index("ix_personal_profiles_account_owner", table_name="personal_profiles")
    op.drop_index("ix_personal_profiles_owner_id", table_name="personal_profiles")
    op.drop_index("ix_personal_profiles_account_id", table_name="personal_profiles")
    op.drop_table("personal_profiles")

    op.drop_index("ix_memory_items_project_tag", table_name="memory_items")
    op.drop_column("memory_items", "metadata_json")
    op.drop_column("memory_items", "project_tag")

    op.drop_column("messages", "metadata_json")

    op.drop_index("ix_conversations_owner_id", table_name="conversations")
    op.drop_index("ix_conversations_account_id", table_name="conversations")
    op.drop_column("conversations", "owner_id")
    op.drop_column("conversations", "account_id")
