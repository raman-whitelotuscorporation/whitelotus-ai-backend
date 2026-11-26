"""add tenant isolation to documents

Revision ID: 0012
down_revision: 0011
"""
from alembic import op
import sqlalchemy as sa

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "documents",
        sa.Column("tenant_id", sa.String(64), nullable=False, server_default="default"),
    )
    op.create_index("ix_documents_tenant_id", "documents", ["tenant_id"])
    op.alter_column("documents", "tenant_id", server_default=None)
    op.execute("DROP INDEX IF EXISTS uq_documents_user_content_hash")
    op.create_index(
        "uq_documents_tenant_user_content_hash",
        "documents",
        ["tenant_id", "user_id", "content_hash"],
        unique=True,
        postgresql_where=sa.text("content_hash IS NOT NULL AND status <> 'FAILED'"),
    )


def downgrade() -> None:
    op.drop_index("uq_documents_tenant_user_content_hash", table_name="documents")
    op.drop_index("ix_documents_tenant_id", table_name="documents")
    op.drop_column("documents", "tenant_id")
