"""Walk-ups on the guest list (batch 6, E4).

- event_registrations_link.walk_up boolean NOT NULL DEFAULT false: a
  constant default, so a catalogue-only add (no rewrite) on PG 11+.
  Older walk-ups keep being found by their placeholder address; no backfill.

Revision ID: b6_walk_up
Revises: b6_registration_utm
"""
import sqlalchemy as sa
from alembic import op

revision = "b6_walk_up"
down_revision = "b6_registration_utm"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.add_column("event_registrations_link", sa.Column("walk_up", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.drop_column("event_registrations_link", "walk_up")
