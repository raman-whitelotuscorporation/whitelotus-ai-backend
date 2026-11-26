"""Persist rolling per-session conversation summaries and working-state snapshots.

Revision ID: 0016
Revises: 0015
"""
from alembic import op
import sqlalchemy as sa

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "conversation_summaries",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("session_id", sa.String(length=64), nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("user_id", sa.String(length=64), nullable=False),
        sa.Column("summary", sa.JSON(), server_default=sa.text("'{}'::json"), nullable=False),
        sa.Column("covers_through", sa.JSON(), nullable=True),
        sa.Column("memory_snapshot", sa.JSON(), server_default=sa.text("'{}'::json"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["session_id"], ["chat_sessions.session_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("session_id", "tenant_id", "user_id", name="uq_conversation_summary_scope"),
    )
    op.create_index("ix_conversation_summaries_session_id", "conversation_summaries", ["session_id"])
    op.create_index("ix_conversation_summaries_tenant_id", "conversation_summaries", ["tenant_id"])
    op.create_index("ix_conversation_summaries_user_id", "conversation_summaries", ["user_id"])
    op.create_index("ix_conversation_summaries_tenant_user", "conversation_summaries", ["tenant_id", "user_id"])


def downgrade() -> None:
    op.drop_index("ix_conversation_summaries_tenant_user", table_name="conversation_summaries")
    op.drop_index("ix_conversation_summaries_user_id", table_name="conversation_summaries")
    op.drop_index("ix_conversation_summaries_tenant_id", table_name="conversation_summaries")
    op.drop_index("ix_conversation_summaries_session_id", table_name="conversation_summaries")
    op.drop_table("conversation_summaries")
