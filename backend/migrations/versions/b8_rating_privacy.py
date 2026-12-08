"""Ratings and feedback anonymous to clubs, with an opt-in to show a name
(batch 8, owner decision of 8 Dec).

- feedback_responses.show_name boolean NOT NULL DEFAULT false
- event_ratings_link.show_name boolean NOT NULL DEFAULT false
Constant defaults: only the catalogue changes. The rater stays stored
(registration_id / user_id) for abuse checks, read by admins only.

Revision ID: b8_rating_privacy
Revises: b8_negative_balance
"""
from alembic import op

revision = "b8_rating_privacy"
down_revision = "b8_negative_balance"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.execute("ALTER TABLE feedback_responses ADD COLUMN IF NOT EXISTS show_name boolean NOT NULL DEFAULT false")
    op.execute("ALTER TABLE event_ratings_link ADD COLUMN IF NOT EXISTS show_name boolean NOT NULL DEFAULT false")


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.execute("ALTER TABLE event_ratings_link DROP COLUMN IF EXISTS show_name")
    op.execute("ALTER TABLE feedback_responses DROP COLUMN IF EXISTS show_name")
