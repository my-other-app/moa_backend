"""An event moved to a new date after publishing (batch 5, item 10).

- events.rescheduled_from, rescheduled_at timestamptz: nullable,
  catalogue-only adds; read off the row, never searched.

Revision ID: b5_reschedule
Revises: b5_feed_ix
"""
import sqlalchemy as sa
from alembic import op

revision = "b5_reschedule"
down_revision = "b5_feed_ix"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.add_column("events", sa.Column("rescheduled_from", sa.DateTime(timezone=True), nullable=True))
    op.add_column("events", sa.Column("rescheduled_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.drop_column("events", "rescheduled_at")
    op.drop_column("events", "rescheduled_from")
