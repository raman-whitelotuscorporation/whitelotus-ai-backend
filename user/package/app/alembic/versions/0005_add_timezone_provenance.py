"""Distinguish explicitly confirmed profile timezones from legacy UTC defaults."""
from alembic import op
import sqlalchemy as sa

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    columns = {item["name"] for item in inspector.get_columns("users")}
    if "timezone_source" not in columns:
        op.add_column(
            "users",
            sa.Column("timezone_source", sa.String(30), nullable=False, server_default="unknown"),
        )
    if "timezone_confirmed" not in columns:
        op.add_column(
            "users",
            sa.Column("timezone_confirmed", sa.Boolean(), nullable=False, server_default=sa.false()),
        )
    # Existing timezone values came from a silent UTC default; do not treat them
    # as the user's confirmed local timezone.
    op.execute(sa.text(
        "UPDATE users SET timezone_source = 'unknown', timezone_confirmed = false "
        "WHERE timezone_source IS NULL OR timezone_source = ''"
    ))
    op.alter_column("users", "timezone_source", server_default=None)
    op.alter_column("users", "timezone_confirmed", server_default=None)


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table("users"):
        return
    columns = {item["name"] for item in inspector.get_columns("users")}
    if "timezone_confirmed" in columns:
        op.drop_column("users", "timezone_confirmed")
    if "timezone_source" in columns:
        op.drop_column("users", "timezone_source")
