"""Add a version counter for immediate access-token revocation.

Revision ID: 0006
Revises: 0005
"""
from alembic import op
import sqlalchemy as sa

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if inspector.has_table("users"):
        columns = {column["name"] for column in inspector.get_columns("users")}
        if "auth_version" not in columns:
            op.add_column(
                "users",
                sa.Column("auth_version", sa.Integer(), nullable=False, server_default=sa.text("0")),
            )


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if inspector.has_table("users"):
        columns = {column["name"] for column in inspector.get_columns("users")}
        if "auth_version" in columns:
            op.drop_column("users", "auth_version")
