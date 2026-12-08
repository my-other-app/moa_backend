"""The public "Verified" tag on clubs (batch 5, item 2).

- clubs.verified_badge bool NOT NULL DEFAULT false (catalogue-only on PG 11+),
  verified_badge_at timestamptz, verified_badge_by int → users.id ON DELETE
  SET NULL (added NOT VALID, then validated: every row is NULL).

No index: the tag is read off rows already loaded (cards, pages), never
searched by.

Revision ID: b5_verified_tag
Revises: b4_credit_revenue
"""
import sqlalchemy as sa
from alembic import op

revision = "b5_verified_tag"
down_revision = "b4_credit_revenue"
branch_labels = None
depends_on = None

FK = "fk_clubs_verified_badge_by"


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.add_column("clubs", sa.Column("verified_badge", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column("clubs", sa.Column("verified_badge_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("clubs", sa.Column("verified_badge_by", sa.Integer(), nullable=True))
    op.execute(f"ALTER TABLE clubs ADD CONSTRAINT {FK} FOREIGN KEY (verified_badge_by) "
               "REFERENCES users (id) ON DELETE SET NULL NOT VALID")
    op.execute(f"ALTER TABLE clubs VALIDATE CONSTRAINT {FK}")


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.drop_constraint(FK, "clubs", type_="foreignkey")
    op.drop_column("clubs", "verified_badge_by")
    op.drop_column("clubs", "verified_badge_at")
    op.drop_column("clubs", "verified_badge")
