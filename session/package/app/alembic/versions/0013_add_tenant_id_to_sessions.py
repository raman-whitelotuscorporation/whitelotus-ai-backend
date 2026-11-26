"""Add tenant isolation to chat sessions.

Revision ID: 0013
down_revision: 0012
"""
from alembic import op
import sqlalchemy as sa

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    columns = {column["name"] for column in inspector.get_columns("chat_sessions")}
    if "tenant_id" not in columns:
        op.add_column(
            "chat_sessions",
            sa.Column("tenant_id", sa.String(64), nullable=False, server_default="default"),
        )
        if bind.dialect.name == "sqlite":
            with op.batch_alter_table("chat_sessions") as batch:
                batch.alter_column("tenant_id", existing_type=sa.String(64), server_default=None)
        else:
            op.alter_column("chat_sessions", "tenant_id", server_default=None)
    if not any(index["name"] == "ix_chat_sessions_tenant_id" for index in sa.inspect(bind).get_indexes("chat_sessions")):
        op.create_index("ix_chat_sessions_tenant_id", "chat_sessions", ["tenant_id"])


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if inspector.has_table("chat_sessions"):
        if any(index["name"] == "ix_chat_sessions_tenant_id" for index in inspector.get_indexes("chat_sessions")):
            op.drop_index("ix_chat_sessions_tenant_id", table_name="chat_sessions")
        if any(column["name"] == "tenant_id" for column in sa.inspect(bind).get_columns("chat_sessions")):
            if bind.dialect.name == "sqlite":
                with op.batch_alter_table("chat_sessions") as batch:
                    batch.drop_column("tenant_id")
            else:
                op.drop_column("chat_sessions", "tenant_id")
