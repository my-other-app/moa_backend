"""Per ticket type "Sell at the door" (batch 13, club F8.4).

- ticket_types.sell_at_door boolean NOT NULL DEFAULT false: a constant
  default, so the catalogue only. Off on every type: walk-ups get the
  event's default type, as before, until a club turns one on.

Revision ID: b13_door_tickets
Revises: b13_gate_devices
"""
from alembic import op

revision = "b13_door_tickets"
down_revision = "b13_gate_devices"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.execute("ALTER TABLE ticket_types ADD COLUMN IF NOT EXISTS sell_at_door boolean NOT NULL DEFAULT false")


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.execute("ALTER TABLE ticket_types DROP COLUMN IF EXISTS sell_at_door")
