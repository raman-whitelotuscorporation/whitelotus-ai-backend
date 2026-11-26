"""Create organization workspaces, memberships, and invitations.

Revision ID: 0007
Revises: 0006
"""
from alembic import op
import sqlalchemy as sa

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "organizations",
        sa.Column("tenant_id", sa.String(length=64), primary_key=True),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("slug", sa.String(length=160), nullable=False),
        sa.Column("owner_user_id", sa.String(length=64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["owner_user_id"], ["users.user_id"], ondelete="SET NULL"),
        sa.UniqueConstraint("slug", name="uq_organizations_slug"),
    )
    op.create_index("ix_organizations_owner_user_id", "organizations", ["owner_user_id"])

    op.create_table(
        "organization_memberships",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("user_id", sa.String(length=64), nullable=False),
        sa.Column("role", sa.String(length=20), nullable=False, server_default="MEMBER"),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("joined_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["tenant_id"], ["organizations.tenant_id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.user_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "user_id", name="uq_org_membership_tenant_user"),
        sa.UniqueConstraint("user_id", name="uq_org_membership_user"),
    )
    op.create_index("ix_organization_memberships_tenant_id", "organization_memberships", ["tenant_id"])
    op.create_index("ix_organization_memberships_user_id", "organization_memberships", ["user_id"])

    op.create_table(
        "organization_invitations",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("email", sa.String(length=255), nullable=False),
        sa.Column("role", sa.String(length=20), nullable=False, server_default="MEMBER"),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("invited_by", sa.String(length=64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["tenant_id"], ["organizations.tenant_id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["invited_by"], ["users.user_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("token_hash", name="uq_organization_invitations_token_hash"),
    )
    op.create_index("ix_organization_invitations_tenant_id", "organization_invitations", ["tenant_id"])
    op.create_index("ix_organization_invitations_email", "organization_invitations", ["email"])
    op.create_index(
        "uq_organization_invitation_pending_email",
        "organization_invitations",
        ["tenant_id", "email"],
        unique=True,
        postgresql_where=sa.text("accepted_at IS NULL"),
    )

    # Preserve every existing tenant exactly as it is. Existing tenants may
    # contain customer data that must not be silently reassigned during rollout.
    op.execute(sa.text("""
        INSERT INTO organizations (tenant_id, name, slug, owner_user_id, created_at, updated_at)
        SELECT
            tenant_id,
            CASE WHEN tenant_id = 'default' THEN 'Legacy Workspace' ELSE 'Existing Workspace' END,
            'workspace-' || md5(tenant_id),
            (
                SELECT u2.user_id FROM users u2
                WHERE u2.tenant_id = users.tenant_id AND u2.is_active = true
                ORDER BY CASE WHEN u2.role::text = 'ADMIN' THEN 0 ELSE 1 END, u2.created_at
                LIMIT 1
            ),
            CURRENT_TIMESTAMP,
            CURRENT_TIMESTAMP
        FROM (SELECT DISTINCT tenant_id FROM users) AS users
        ON CONFLICT (tenant_id) DO NOTHING
    """))
    op.execute(sa.text("""
        INSERT INTO organization_memberships
            (tenant_id, user_id, role, is_active, joined_at, updated_at)
        SELECT tenant_id, user_id, role::text, is_active, created_at, CURRENT_TIMESTAMP
        FROM users
        ON CONFLICT (user_id) DO NOTHING
    """))
    # A legacy tenant with active users but no ADMIN still needs a first
    # workspace administrator. The deterministic owner selected above is
    # promoted, and auth_version is incremented so any old MEMBER token cannot
    # retain stale claims after the migration.
    op.execute(sa.text("""
        UPDATE users u
        SET role = 'ADMIN',
            auth_version = COALESCE(u.auth_version, 0) + 1,
            updated_at = CURRENT_TIMESTAMP
        FROM organizations o
        WHERE o.owner_user_id = u.user_id
          AND o.tenant_id = u.tenant_id
          AND u.role::text <> 'ADMIN'
    """))
    op.execute(sa.text("""
        UPDATE organization_memberships m
        SET role = 'ADMIN', updated_at = CURRENT_TIMESTAMP
        FROM organizations o
        WHERE o.owner_user_id = m.user_id
          AND o.tenant_id = m.tenant_id
          AND m.role <> 'ADMIN'
    """))


def downgrade() -> None:
    op.drop_index("uq_organization_invitation_pending_email", table_name="organization_invitations")
    op.drop_index("ix_organization_invitations_email", table_name="organization_invitations")
    op.drop_index("ix_organization_invitations_tenant_id", table_name="organization_invitations")
    op.drop_table("organization_invitations")
    op.drop_index("ix_organization_memberships_user_id", table_name="organization_memberships")
    op.drop_index("ix_organization_memberships_tenant_id", table_name="organization_memberships")
    op.drop_table("organization_memberships")
    op.drop_index("ix_organizations_owner_user_id", table_name="organizations")
    op.drop_table("organizations")
