"""add user_id to documents and document_chunks, page_number to document_chunks
 
Revision ID: 0008
Revises: 0007
Create Date: 2025-01-01 00:00:00.000000
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy import text
 
revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None
 
def _table_exists(conn, name: str) -> bool:
    return conn.execute(
        text("SELECT to_regclass(:n)"), {"n": f"public.{name}"}
    ).scalar() is not None
 
def upgrade() -> None:
    conn = op.get_bind()
 
    # ── documents: add user_id ──
    exists = conn.execute(text("""
        SELECT 1 FROM information_schema.columns
        WHERE table_name='documents' AND column_name='user_id'
    """)).fetchone()
    if not exists:
        op.add_column("documents", sa.Column("user_id", sa.String(64), nullable=True))
        op.create_index("idx_documents_user_id", "documents", ["user_id"])
 
    # document_chunks is created by the rag service; skip if rag hasn't started yet
    if not _table_exists(conn, "document_chunks"):
        return
 
    exists = conn.execute(text("""
        SELECT 1 FROM information_schema.columns
        WHERE table_name='document_chunks' AND column_name='user_id'
    """)).fetchone()
    if not exists:
        op.add_column("document_chunks", sa.Column("user_id", sa.Text(), nullable=True))
        op.create_index("idx_document_chunks_user_id", "document_chunks", ["user_id"])
 
    exists = conn.execute(text("""
        SELECT 1 FROM information_schema.columns
        WHERE table_name='document_chunks' AND column_name='page_number'
    """)).fetchone()
    if not exists:
        op.add_column("document_chunks", sa.Column("page_number", sa.Integer(), nullable=True))
 
 
def downgrade() -> None:
    conn = op.get_bind()
 
    # Remove page_number from document_chunks
    exists = conn.execute(
        text("""
            SELECT 1 FROM information_schema.columns
            WHERE table_name='document_chunks' AND column_name='page_number'
        """)
    ).fetchone()
    if exists:
        op.drop_column("document_chunks", "page_number")
 
    # Remove user_id from document_chunks
    exists = conn.execute(
        text("""
            SELECT 1 FROM information_schema.columns
            WHERE table_name='document_chunks' AND column_name='user_id'
        """)
    ).fetchone()
    if exists:
        op.drop_index("idx_document_chunks_user_id", table_name="document_chunks")
        op.drop_column("document_chunks", "user_id")
 
    # Remove user_id from documents
    exists = conn.execute(
        text("""
            SELECT 1 FROM information_schema.columns
            WHERE table_name='documents' AND column_name='user_id'
        """)
    ).fetchone()
    if exists:
        op.drop_index("idx_documents_user_id", table_name="documents")
        op.drop_column("documents", "user_id")
 