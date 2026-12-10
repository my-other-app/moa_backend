"""When applicants hear back (batch 15; the website's "Needs approval" card).

- events.decide_by (timestamptz, nullable): set by the club on the event's
  create/update form; the public event payloads send it as `decide_by`
  ("You'll hear by Mon 25 Jan"). Nullable with no default, so adding it is a
  catalogue change only: no table rewrite, no backfill.

Revision ID: b15_event_decide_by
Revises: b14_ticket_transfer
"""
from alembic import op

revision = "b15_event_decide_by"
down_revision = "b14_ticket_transfer"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.execute("ALTER TABLE events ADD COLUMN IF NOT EXISTS decide_by timestamptz")


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.execute("ALTER TABLE events DROP COLUMN IF EXISTS decide_by")
