"""'What stood out?' chips on event ratings (batch 8, D11).

- event_ratings_link.tags json NULL (catalogue only): the chips the rater
  picked from their event's fixed list (app/api/events/rating_chips.py).

Revision ID: b8_rating_chips
Revises: b8_speaker_message
"""
from alembic import op

revision = "b8_rating_chips"
down_revision = "b8_speaker_message"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.execute("ALTER TABLE event_ratings_link ADD COLUMN IF NOT EXISTS tags json")


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.execute("ALTER TABLE event_ratings_link DROP COLUMN IF EXISTS tags")
