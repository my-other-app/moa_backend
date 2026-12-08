"""UTM tags on registrations and requests (batch 6, E3).

- event_registrations_link.utm json and registration_requests.utm json:
  nullable, catalogue-only adds. Only written when no tracking link matched.

Revision ID: b6_registration_utm
Revises: b6_review_team_note
"""
import sqlalchemy as sa
from alembic import op

revision = "b6_registration_utm"
down_revision = "b6_review_team_note"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.add_column("event_registrations_link", sa.Column("utm", sa.JSON(), nullable=True))
    op.add_column("registration_requests", sa.Column("utm", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.drop_column("registration_requests", "utm")
    op.drop_column("event_registrations_link", "utm")
