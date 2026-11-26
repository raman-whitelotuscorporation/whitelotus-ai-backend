"""add company_visible to documents

Revision ID: 0010
Revises: 0009
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy import text

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    exists = conn.execute(text("""
        SELECT 1 FROM information_schema.columns
        WHERE table_name='documents' AND column_name='company_visible'
    """)).fetchone()
    if not exists:
        op.add_column("documents", sa.Column("company_visible", sa.Boolean(), nullable=False, server_default=sa.false()))
        op.alter_column("documents", "company_visible", server_default=None)
        op.create_index("ix_documents_company_visible", "documents", ["company_visible"], unique=False)


def downgrade() -> None:
    conn = op.get_bind()
    exists = conn.execute(text("""
        SELECT 1 FROM information_schema.columns
        WHERE table_name='documents' AND column_name='company_visible'
    """)).fetchone()
    if exists:
        op.drop_index("ix_documents_company_visible", table_name="documents")
        op.drop_column("documents", "company_visible")
