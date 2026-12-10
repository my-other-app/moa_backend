"""The event that earned a badge (batch 16, admin B1's recent awards).

- user_badges.event_id and club_badges.event_id (integer, nullable, no
  default): a catalogue change only, no rewrite, no backfill. Set by the
  automatic awards from now on (registration, check-in, rating, placing);
  null for awards given by hand and for every award from before. No foreign
  key: an event's hard delete would otherwise walk the awards with no
  index, and a name read for an event gone is simply null.

Revision ID: b16_badge_award_event
Revises: b15_event_decide_by
"""
from alembic import op

revision = "b16_badge_award_event"
down_revision = "b15_event_decide_by"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.execute("ALTER TABLE user_badges ADD COLUMN IF NOT EXISTS event_id integer")
    op.execute("ALTER TABLE club_badges ADD COLUMN IF NOT EXISTS event_id integer")


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.execute("ALTER TABLE club_badges DROP COLUMN IF EXISTS event_id")
    op.execute("ALTER TABLE user_badges DROP COLUMN IF EXISTS event_id")
