"""add s3_key to documents

Revision ID: 0009
Revises: 0008
Create Date: 2025-01-01 00:00:00.000000
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy import text

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    exists = conn.execute(
        text("""
            SELECT 1 FROM information_schema.columns
            WHERE table_name='documents' AND column_name='s3_key'
        """)
    ).fetchone()
    if not exists:
        op.add_column("documents", sa.Column("s3_key", sa.String(500), nullable=True))


def downgrade() -> None:
    conn = op.get_bind()
    exists = conn.execute(
        text("""
            SELECT 1 FROM information_schema.columns
            WHERE table_name='documents' AND column_name='s3_key'
        """)
    ).fetchone()
    if exists:
        op.drop_column("documents", "s3_key")
