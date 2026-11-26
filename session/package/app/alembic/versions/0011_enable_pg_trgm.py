"""Enable pg_trgm for fuzzy document/source matching.

Revision ID: 0011
Revises: 0010
"""
from alembic import op
from sqlalchemy import text

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def _table_exists(conn, name: str) -> bool:
    return conn.execute(
        text("SELECT to_regclass(:n)"), {"n": f"public.{name}"}
    ).scalar() is not None


def upgrade() -> None:
    conn = op.get_bind()
    conn.execute(text("CREATE EXTENSION IF NOT EXISTS pg_trgm"))
    if _table_exists(conn, "documents"):
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS idx_documents_source_trgm "
            "ON documents USING gin (lower(source) gin_trgm_ops)"
        ))


def downgrade() -> None:
    conn = op.get_bind()
    if _table_exists(conn, "documents"):
        conn.execute(text("DROP INDEX IF EXISTS idx_documents_source_trgm"))
    conn.execute(text("DROP EXTENSION IF EXISTS pg_trgm"))
