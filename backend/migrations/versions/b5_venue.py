"""The venue's address and note, and the city a club types (batch 5, items 1 and 5).

- events.venue_address varchar(300), venue_notes varchar(500), city_name
  varchar(80): nullable, catalogue-only adds. Nothing searches them (the
  breadcrumb's city is worked out per row: app/core/cities.py), so no index.

Revision ID: b5_venue
Revises: b5_event_faq
"""
import sqlalchemy as sa
from alembic import op

revision = "b5_venue"
down_revision = "b5_event_faq"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.add_column("events", sa.Column("venue_address", sa.String(300), nullable=True))
    op.add_column("events", sa.Column("venue_notes", sa.String(500), nullable=True))
    op.add_column("events", sa.Column("city_name", sa.String(80), nullable=True))


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.drop_column("events", "city_name")
    op.drop_column("events", "venue_notes")
    op.drop_column("events", "venue_address")
