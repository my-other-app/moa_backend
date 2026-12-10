"""Live updates: Food & breaks, "not in yet", channels, drafts (batch 13, club F4.x).

- updatekind gains 'food'; audience gains 'not_checked_in'. ALTER TYPE ...
  ADD VALUE runs outside a transaction (autocommit block); only
  live_updates uses either type.
- live_updates.status varchar(8) NOT NULL DEFAULT 'sent' (a constant default:
  no table rewrite); 'draft' rows are never shown or sent.
- live_updates.channels / reach jsonb (nullable): the channels allowed beside
  the app, and how many each was to reach.
- live_updates.email_message_id uuid -> messages(id) ON DELETE SET NULL:
  fk_live_updates_email_message added NOT VALID, then validated in its own
  transaction (the column is all NULL, so the check is instant).

Downgrade: drafts are deleted, 'food' becomes 'general' and 'not_checked_in'
becomes 'registered', the columns are dropped and both types are rebuilt
without the new values.

Revision ID: b13_live_update_channels
Revises: b13_door_tickets
"""
import sqlalchemy as sa
from alembic import op

revision = "b13_live_update_channels"
down_revision = "b13_door_tickets"
branch_labels = None
depends_on = None

FK = "fk_live_updates_email_message"


def upgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute("SET lock_timeout = '3s'")
        op.execute("ALTER TYPE updatekind ADD VALUE IF NOT EXISTS 'food'")
        op.execute("ALTER TYPE audience ADD VALUE IF NOT EXISTS 'not_checked_in'")
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.execute("ALTER TABLE live_updates ADD COLUMN IF NOT EXISTS status varchar(8) NOT NULL DEFAULT 'sent'")
    op.execute("ALTER TABLE live_updates ADD COLUMN IF NOT EXISTS channels jsonb")
    op.execute("ALTER TABLE live_updates ADD COLUMN IF NOT EXISTS reach jsonb")
    op.execute("ALTER TABLE live_updates ADD COLUMN IF NOT EXISTS email_message_id uuid")
    exists = op.get_bind().execute(sa.text(
        "SELECT 1 FROM pg_constraint WHERE conname = :n AND conrelid = 'live_updates'::regclass"), {"n": FK}).scalar()
    if not exists:
        op.execute(f"ALTER TABLE live_updates ADD CONSTRAINT {FK} FOREIGN KEY (email_message_id) REFERENCES messages (id) ON DELETE SET NULL NOT VALID")
    with op.get_context().autocommit_block():
        op.execute("SET lock_timeout = '3s'")
        op.execute(f"ALTER TABLE live_updates VALIDATE CONSTRAINT {FK}")


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.execute("DELETE FROM live_updates WHERE status = 'draft'")
    op.execute(f"ALTER TABLE live_updates DROP CONSTRAINT IF EXISTS {FK}")
    for col in ("email_message_id", "reach", "channels", "status"):
        op.execute(f"ALTER TABLE live_updates DROP COLUMN IF EXISTS {col}")
    # migration-check: ok full-table-update -- live_updates is small (a few lines an event)
    op.execute("UPDATE live_updates SET kind = 'general' WHERE kind::text = 'food'")
    # migration-check: ok full-table-update -- live_updates is small (a few lines an event)
    op.execute("UPDATE live_updates SET audience = 'registered' WHERE audience::text = 'not_checked_in'")
    for typ, col, values, default in (
        ("updatekind", "kind", "'schedule', 'room', 'general'", "general"),
        ("audience", "audience", "'checked_in', 'registered'", "checked_in"),
    ):
        op.execute(f"ALTER TABLE live_updates ALTER COLUMN {col} DROP DEFAULT")
        op.execute(f"ALTER TYPE {typ} RENAME TO {typ}_b13")
        op.execute(f"CREATE TYPE {typ} AS ENUM ({values})")
        op.execute(f"ALTER TABLE live_updates ALTER COLUMN {col} TYPE {typ} USING {col}::text::{typ}")
        op.execute(f"ALTER TABLE live_updates ALTER COLUMN {col} SET DEFAULT '{default}'")
        op.execute(f"DROP TYPE {typ}_b13")
