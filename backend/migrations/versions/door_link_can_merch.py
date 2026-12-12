"""Whether a door's gate link may hand out merchandise.

- doors.link_can_merch (boolean, not null, default false): a gate link gives
  its holder check-in always and walk-up when link_can_walkup; handing out
  swag was out of reach of a link, so only a signed-in volunteer could do it
  (app/api/checkins/gate_auth.actor_for). This is the same switch as
  link_can_walkup, for merch.

False for every existing row, so no link gains anything until the organiser
turns it on. A boolean with a constant default: a catalogue change only, no
table rewrite. lock_timeout bounds the wait for the lock. Idempotent.

Downgrade drops the column.

Revision ID: door_link_can_merch
Revises: platform_wa_inbox
"""
from alembic import op

revision = "door_link_can_merch"
down_revision = "platform_wa_inbox"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("ALTER TABLE doors ADD COLUMN IF NOT EXISTS link_can_merch BOOLEAN NOT NULL DEFAULT FALSE")


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("ALTER TABLE doors DROP COLUMN IF EXISTS link_can_merch")
