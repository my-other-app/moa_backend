"""Delivery health: when the club was told its webhook is failing (batch 4 F).

- webhook_endpoints.club_told_at timestamptz NULL. Catalogue-only add.

Revision ID: b4_tell_club
Revises: b4_announce_reports
"""
import sqlalchemy as sa
from alembic import op

revision = "b4_tell_club"
down_revision = "b4_announce_reports"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.add_column("webhook_endpoints", sa.Column("club_told_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.drop_column("webhook_endpoints", "club_told_at")
