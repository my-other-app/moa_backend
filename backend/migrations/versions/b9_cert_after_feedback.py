"""'Certificate after feedback' (batch 9, owner decision): a per-event club
switch, off by default; on, a guest's certificate unlocks once they have sent
the event's feedback.

- events.certificate_after_feedback boolean NOT NULL DEFAULT false (a
  constant default: catalogue only, no rewrite). Every existing event is off,
  so nothing changes for them.
- event_registrations_link.feedback_submitted_at timestamptz NULL (catalogue
  only). Filled from then on when a guest sends feedback, and for an event's
  earlier answers when its club turns the switch on (one UPDATE per event).

Revision ID: b9_cert_after_feedback
Revises: b9_admin_refunds
"""
from alembic import op

revision = "b9_cert_after_feedback"
down_revision = "b9_admin_refunds"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.execute("ALTER TABLE events ADD COLUMN IF NOT EXISTS certificate_after_feedback boolean NOT NULL DEFAULT false")
    op.execute("ALTER TABLE event_registrations_link ADD COLUMN IF NOT EXISTS feedback_submitted_at timestamptz")


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.execute("ALTER TABLE event_registrations_link DROP COLUMN IF EXISTS feedback_submitted_at")
    op.execute("ALTER TABLE events DROP COLUMN IF EXISTS certificate_after_feedback")
