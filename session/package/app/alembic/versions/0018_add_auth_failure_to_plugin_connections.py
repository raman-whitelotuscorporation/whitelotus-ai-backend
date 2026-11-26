"""Add auth failure tracking and generation counter to plugin_connections.

Revision ID: 0018
Revises: 0017
"""
from alembic import op
import sqlalchemy as sa

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "plugin_connections",
        sa.Column("auth_failure_reason", sa.String(50), nullable=True),
    )
    op.add_column(
        "plugin_connections",
        sa.Column("last_auth_failure_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "plugin_connections",
        sa.Column(
            "connection_generation",
            sa.Integer(),
            nullable=False,
            server_default="0",
        ),
    )


def downgrade() -> None:
    op.drop_column("plugin_connections", "connection_generation")
    op.drop_column("plugin_connections", "last_auth_failure_at")
    op.drop_column("plugin_connections", "auth_failure_reason")
