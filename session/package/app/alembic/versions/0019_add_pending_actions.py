"""Add durable tenant-scoped pending action and approval state.

Revision ID: 0019
Revises: 0018
"""
from alembic import op
import sqlalchemy as sa

revision = "0019"
down_revision = "0018"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "pending_actions",
        sa.Column("action_id", sa.String(length=64), primary_key=True),
        sa.Column(
            "session_id",
            sa.String(length=64),
            sa.ForeignKey("chat_sessions.session_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("user_id", sa.String(length=64), nullable=False),
        sa.Column("tool_id", sa.String(length=200), nullable=False),
        sa.Column("args", sa.JSON(), nullable=False),
        sa.Column("payload_hash", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.Float(), nullable=False),
        sa.Column("expires_at", sa.Float(), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("status", sa.String(length=20), server_default="pending", nullable=False),
        sa.Column("resolved_entities", sa.JSON(), nullable=False),
        sa.Column("argument_provenance", sa.JSON(), nullable=False),
        sa.Column("requires_confirmation", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("updated_at", sa.Float(), nullable=False),
        sa.CheckConstraint(
            "status IN ('pending', 'approved', 'executing', 'executed', 'cancelled', 'expired', 'failed', 'unknown')",
            name="ck_pending_actions_status",
        ),
    )
    op.create_index("ix_pending_actions_session_id", "pending_actions", ["session_id"])
    op.create_index("ix_pending_actions_tenant_id", "pending_actions", ["tenant_id"])
    op.create_index("ix_pending_actions_user_id", "pending_actions", ["user_id"])
    op.create_index(
        "ix_pending_actions_scope_status",
        "pending_actions",
        ["tenant_id", "user_id", "session_id", "status"],
    )
    op.create_index("ix_pending_actions_idempotency", "pending_actions", ["idempotency_key"])
    op.create_index(
        "uq_pending_actions_active_idempotency",
        "pending_actions",
        ["idempotency_key"],
        unique=True,
        postgresql_where=sa.text("status IN ('executing', 'executed', 'unknown')"),
    )


def downgrade() -> None:
    op.drop_index("uq_pending_actions_active_idempotency", table_name="pending_actions")
    op.drop_index("ix_pending_actions_idempotency", table_name="pending_actions")
    op.drop_index("ix_pending_actions_scope_status", table_name="pending_actions")
    op.drop_index("ix_pending_actions_user_id", table_name="pending_actions")
    op.drop_index("ix_pending_actions_tenant_id", table_name="pending_actions")
    op.drop_index("ix_pending_actions_session_id", table_name="pending_actions")
    op.drop_table("pending_actions")
