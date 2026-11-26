"""Add tenant and timezone to users.

Revision ID: 0003
Revises: 0002
"""
from alembic import op
import sqlalchemy as sa

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("users", sa.Column("tenant_id", sa.String(64), nullable=False, server_default="default"))
    op.add_column("users", sa.Column("timezone", sa.String(64), nullable=False, server_default="UTC"))
    op.create_index("ix_users_tenant_id", "users", ["tenant_id"])
    op.alter_column("users", "tenant_id", server_default=None)
    op.alter_column("users", "timezone", server_default=None)


def downgrade() -> None:
    op.drop_index("ix_users_tenant_id", table_name="users")
    op.drop_column("users", "timezone")
    op.drop_column("users", "tenant_id")
