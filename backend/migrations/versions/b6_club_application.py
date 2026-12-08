"""A club application's "why" and team addresses (batch 6, D12).

- clubs.application_reason text, clubs.application_team json: nullable,
  catalogue-only adds (clubs that applied before have neither).

Revision ID: b6_club_application
Revises: b6_report_club_side
"""
import sqlalchemy as sa
from alembic import op

revision = "b6_club_application"
down_revision = "b6_report_club_side"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.add_column("clubs", sa.Column("application_reason", sa.Text(), nullable=True))
    op.add_column("clubs", sa.Column("application_team", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.drop_column("clubs", "application_team")
    op.drop_column("clubs", "application_reason")
