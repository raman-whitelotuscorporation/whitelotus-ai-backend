"""improve documents

Revision ID: 0002
Revises: 0001
Create Date: 2026-01-02 00:00:00.000000

"""
from alembic import op
import sqlalchemy as sa

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    documentstatus = sa.Enum(
        "PENDING", "PROCESSING", "COMPLETED", "FAILED",
        name="documentstatus",
    )
    documentstatus.create(op.get_bind(), checkfirst=True)

    op.add_column("documents", sa.Column(
        "status",
        sa.Enum("PENDING", "PROCESSING", "COMPLETED", "FAILED", name="documentstatus", create_type=False),
        nullable=False,
        server_default="COMPLETED",
    ))
    op.add_column("documents", sa.Column("file_type", sa.String(50), nullable=True))
    op.add_column("documents", sa.Column("mime_type", sa.String(100), nullable=True))
    op.add_column("documents", sa.Column("file_size", sa.BigInteger(), nullable=True))
    op.add_column("documents", sa.Column("content_hash", sa.String(64), nullable=True))
    op.add_column("documents", sa.Column(
        "updated_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.text("now()"),
    ))
    op.add_column("documents", sa.Column("error_message", sa.Text(), nullable=True))
    op.create_index("ix_documents_content_hash", "documents", ["content_hash"])


def downgrade() -> None:
    op.drop_index("ix_documents_content_hash", table_name="documents")
    op.drop_column("documents", "error_message")
    op.drop_column("documents", "updated_at")
    op.drop_column("documents", "content_hash")
    op.drop_column("documents", "file_size")
    op.drop_column("documents", "mime_type")
    op.drop_column("documents", "file_type")
    op.drop_column("documents", "status")
    sa.Enum(name="documentstatus").drop(op.get_bind(), checkfirst=True)
