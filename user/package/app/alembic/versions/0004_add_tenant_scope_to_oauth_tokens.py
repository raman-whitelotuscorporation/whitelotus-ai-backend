"""Add tenant scoping to OAuth tokens and their uniqueness key.

Revision ID: 0004
Revises: 0003
Existing rows are backfilled from their owning user's current tenant.
"""
from alembic import op
import sqlalchemy as sa

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "oauth_tokens",
        sa.Column("tenant_id", sa.String(64), nullable=False, server_default="default"),
    )
    op.execute(
        "UPDATE oauth_tokens AS token SET tenant_id = users.tenant_id "
        "FROM users WHERE users.user_id = token.user_id"
    )
    op.create_index("ix_oauth_tokens_tenant_id", "oauth_tokens", ["tenant_id"])
    op.drop_constraint("uq_oauth_tokens_user_provider", "oauth_tokens", type_="unique")
    op.create_unique_constraint(
        "uq_oauth_tokens_tenant_user_provider",
        "oauth_tokens",
        ["tenant_id", "user_id", "provider"],
    )
    op.alter_column("oauth_tokens", "tenant_id", server_default=None)


def downgrade() -> None:
    op.drop_constraint("uq_oauth_tokens_tenant_user_provider", "oauth_tokens", type_="unique")
    op.create_unique_constraint(
        "uq_oauth_tokens_user_provider", "oauth_tokens", ["user_id", "provider"]
    )
    op.drop_index("ix_oauth_tokens_tenant_id", table_name="oauth_tokens")
    op.drop_column("oauth_tokens", "tenant_id")
