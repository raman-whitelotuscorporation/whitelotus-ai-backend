"""Add scoped long-term user memories and opt-out settings.

Revision ID: 0017
Revises: 0016
"""
from alembic import op
import sqlalchemy as sa

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "user_memories",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("user_id", sa.String(length=64), nullable=False),
        sa.Column("text", sa.String(length=200), nullable=False),
        sa.Column("category", sa.String(length=20), nullable=False),
        sa.Column("source", sa.String(length=10), server_default="auto", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.CheckConstraint("category IN ('preference', 'profile', 'project', 'other')", name="ck_user_memories_category"),
        sa.CheckConstraint("source IN ('auto', 'user')", name="ck_user_memories_source"),
        sa.ForeignKeyConstraint(["user_id"], ["users.user_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_user_memories_tenant_id", "user_memories", ["tenant_id"])
    op.create_index("ix_user_memories_user_id", "user_memories", ["user_id"])
    op.create_index("ix_user_memories_scope_active", "user_memories", ["tenant_id", "user_id", "is_active"])
    op.create_index("ix_user_memories_scope_recent", "user_memories", ["tenant_id", "user_id", "is_active", "last_used_at"])

    op.create_table(
        "user_memory_settings",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("user_id", sa.String(length=64), nullable=False),
        sa.Column("memory_enabled", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.user_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "user_id", name="uq_user_memory_settings_scope"),
    )
    op.create_index("ix_user_memory_settings_tenant_id", "user_memory_settings", ["tenant_id"])
    op.create_index("ix_user_memory_settings_user_id", "user_memory_settings", ["user_id"])


def downgrade() -> None:
    op.drop_index("ix_user_memory_settings_user_id", table_name="user_memory_settings")
    op.drop_index("ix_user_memory_settings_tenant_id", table_name="user_memory_settings")
    op.drop_table("user_memory_settings")
    op.drop_index("ix_user_memories_scope_recent", table_name="user_memories")
    op.drop_index("ix_user_memories_scope_active", table_name="user_memories")
    op.drop_index("ix_user_memories_user_id", table_name="user_memories")
    op.drop_index("ix_user_memories_tenant_id", table_name="user_memories")
    op.drop_table("user_memories")
