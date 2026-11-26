"""create users table

Revision ID: 0001
Revises:
Create Date: 2025-01-01 00:00:00.000000

"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy import text
from sqlalchemy.dialects import postgresql

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

# Define enum once — create_type=False prevents SQLAlchemy auto-emitting CREATE TYPE
userrole_enum = postgresql.ENUM(
    "ADMIN", "MEMBER", "VIEWER",
    name="userrole",
    create_type=False,
)


def upgrade() -> None:
    conn = op.get_bind()

    # Only create the type if it doesn't already exist
    exists = conn.execute(
        text("SELECT 1 FROM pg_type WHERE typname = 'userrole'")
    ).fetchone()
    if not exists:
        op.execute("CREATE TYPE userrole AS ENUM ('ADMIN', 'MEMBER', 'VIEWER')")

    op.create_table(
        "users",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("user_id", sa.String(length=64), nullable=False),
        sa.Column("email", sa.String(length=255), nullable=False),
        sa.Column("display_name", sa.String(length=100), nullable=False),
        sa.Column("hashed_password", sa.String(length=255), nullable=False),
        sa.Column("role", userrole_enum, nullable=False, server_default="MEMBER"),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default="true"),
        sa.Column("avatar_url", sa.String(length=500), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id"),
        sa.UniqueConstraint("email"),
    )
    op.create_index("ix_users_user_id", "users", ["user_id"])
    op.create_index("ix_users_email", "users", ["email"])


def downgrade() -> None:
    op.drop_index("ix_users_email", table_name="users")
    op.drop_index("ix_users_user_id", table_name="users")
    op.drop_table("users")
    op.execute("DROP TYPE IF EXISTS userrole")
