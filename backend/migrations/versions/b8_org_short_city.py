"""An organisation's short name and city, for the admin's club checks
(batch 8; Figma's copy reads "CET · Thiruvananthapuram").

- organizations.short_name varchar(30) NULL, organizations.city varchar(80)
  NULL (catalogue only). Left empty, the checks derive a short name from the
  name's initials.

Revision ID: b8_org_short_city
Revises: b8_rating_chips
"""
from alembic import op

revision = "b8_org_short_city"
down_revision = "b8_rating_chips"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.execute("ALTER TABLE organizations ADD COLUMN IF NOT EXISTS short_name varchar(30)")
    op.execute("ALTER TABLE organizations ADD COLUMN IF NOT EXISTS city varchar(80)")


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.execute("ALTER TABLE organizations DROP COLUMN IF EXISTS city")
    op.execute("ALTER TABLE organizations DROP COLUMN IF EXISTS short_name")
