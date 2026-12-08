"""Admin roles Finance + Content; an admin with no role has no access (O1).

Lockout safety, in this order:
1. adminroles gains `finance` and `content` (ALTER TYPE ... ADD VALUE, in an
   autocommit block: a new enum value cannot be used in the transaction that
   adds it).
2. Every admin whose role is NULL gets an explicit `owner` -- the access they
   had until now (role_of defaulted NULL to owner). The column was NOT NULL
   with server default 'owner', so on production this should touch 0 rows; it
   is here so no admin can be locked out by step 3 whatever the data says.
3. Only then: admin_role becomes nullable and loses its server default. From
   now on NULL means "no role yet, no access". Every code path that makes an
   admin (invite/promote) sets the role explicitly; removing an admin sets it
   to NULL. Non-admin rows keep whatever value they had (unused; promotion
   always overwrites it).

Downgrade: NULLs (and finance/content, which the old code cannot read) are
mapped back -- NULL -> owner (the old meaning), finance -> viewer, content ->
support (each keeps only what the old roles allow, never more), then NOT NULL
+ default 'owner' are restored and the type is rebuilt without the two values.

Revision ID: admin_roles_finance_content
Revises: scale_my_certificates_ix
"""
import sqlalchemy as sa
from alembic import op

revision = "admin_roles_finance_content"
down_revision = "scale_my_certificates_ix"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute("ALTER TYPE adminroles ADD VALUE IF NOT EXISTS 'finance'")
        op.execute("ALTER TYPE adminroles ADD VALUE IF NOT EXISTS 'content'")
    op.execute("SET LOCAL lock_timeout = '5s'")
    # Small: admins only (an index-free scan of users, once).
    op.execute("UPDATE users SET admin_role = 'owner' WHERE user_type = 'admin' AND admin_role IS NULL")
    op.alter_column("users", "admin_role", nullable=True, server_default=None)


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute(
        "UPDATE users SET admin_role = CASE admin_role::text "
        "WHEN 'finance' THEN 'viewer'::adminroles WHEN 'content' THEN 'support'::adminroles END "
        "WHERE admin_role::text IN ('finance', 'content')"
    )
    op.execute("UPDATE users SET admin_role = 'owner' WHERE admin_role IS NULL")
    op.alter_column("users", "admin_role", server_default=None)
    op.execute("ALTER TYPE adminroles RENAME TO adminroles_b2_old")
    op.execute("CREATE TYPE adminroles AS ENUM ('viewer', 'support', 'owner')")
    op.execute("ALTER TABLE users ALTER COLUMN admin_role TYPE adminroles USING admin_role::text::adminroles")
    op.execute("DROP TYPE adminroles_b2_old")
    op.alter_column("users", "admin_role", nullable=False, server_default=sa.text("'owner'"))
