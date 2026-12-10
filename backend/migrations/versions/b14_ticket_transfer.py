"""Ticket transfer (batch 14, owner decision 10 Dec; app/api/ticket_transfer).

- events.allow_transfer (bool, default true) and events.transfer_cutoff_hours
  (int, default 24): constant defaults, so no table rewrite.
- event_registrations_link.transferred_at (timestamptz) and holder_version
  (int, default 0): the same.
- ticket_transfers: one row per transfer. Partial unique indexes keep one
  pending and one accepted transfer per registration; ix_ticket_transfers_event
  and ix_ticket_transfers_registration for the lists. A new table, so its
  indexes are built with it. Its four foreign keys are added NOT VALID, then
  validated outside the transaction (the table is empty).

Revision ID: b14_ticket_transfer
Revises: b14_door_test_scans
"""
import sqlalchemy as sa
from alembic import op

revision = "b14_ticket_transfer"
down_revision = "b14_door_test_scans"
branch_labels = None
depends_on = None

FKS = (
    ("fk_ticket_transfers_registration", "registration_id", "event_registrations_link (id) ON DELETE CASCADE"),
    ("fk_ticket_transfers_event", "event_id", "events (id) ON DELETE CASCADE"),
    ("fk_ticket_transfers_from_user", "from_user_id", "users (id) ON DELETE SET NULL"),
    ("fk_ticket_transfers_to_user", "to_user_id", "users (id) ON DELETE SET NULL"),
)


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.execute("ALTER TABLE events ADD COLUMN IF NOT EXISTS allow_transfer boolean NOT NULL DEFAULT true")
    op.execute("ALTER TABLE events ADD COLUMN IF NOT EXISTS transfer_cutoff_hours integer NOT NULL DEFAULT 24")
    op.execute("ALTER TABLE event_registrations_link ADD COLUMN IF NOT EXISTS transferred_at timestamptz")
    op.execute("ALTER TABLE event_registrations_link ADD COLUMN IF NOT EXISTS holder_version integer NOT NULL DEFAULT 0")
    op.execute(
        "CREATE TABLE IF NOT EXISTS ticket_transfers ("
        " id uuid PRIMARY KEY DEFAULT gen_random_uuid(),"
        " registration_id uuid NOT NULL,"
        " event_id integer NOT NULL,"
        " status varchar(12) NOT NULL DEFAULT 'pending',"
        " nonce varchar(32) NOT NULL,"
        " client_ref varchar(64),"
        " started_via varchar(12) NOT NULL DEFAULT 'account',"
        " from_user_id integer,"
        " from_name varchar(100) NOT NULL,"
        " from_email varchar(100) NOT NULL,"
        " from_phone varchar(15),"
        " from_ticket_id varchar(60) NOT NULL,"
        " from_answers jsonb,"
        " to_email varchar(100) NOT NULL,"
        " to_name varchar(100),"
        " to_user_id integer,"
        " to_ticket_id varchar(60),"
        " created_at timestamptz NOT NULL DEFAULT now(),"
        " expires_at timestamptz NOT NULL,"
        " decided_at timestamptz)"
    )
    op.execute("CREATE UNIQUE INDEX IF NOT EXISTS uq_ticket_transfers_pending ON ticket_transfers (registration_id) WHERE status = 'pending'")
    op.execute("CREATE UNIQUE INDEX IF NOT EXISTS uq_ticket_transfers_accepted ON ticket_transfers (registration_id) WHERE status = 'accepted'")
    op.execute("CREATE INDEX IF NOT EXISTS ix_ticket_transfers_event ON ticket_transfers (event_id, created_at)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_ticket_transfers_registration ON ticket_transfers (registration_id, created_at)")
    bind = op.get_bind()
    for name, col, ref in FKS:
        exists = bind.execute(sa.text(
            "SELECT 1 FROM pg_constraint WHERE conname = :n AND conrelid = 'ticket_transfers'::regclass"), {"n": name}).scalar()
        if not exists:
            op.execute(f"ALTER TABLE ticket_transfers ADD CONSTRAINT {name} FOREIGN KEY ({col}) REFERENCES {ref} NOT VALID")
    with op.get_context().autocommit_block():
        op.execute("SET lock_timeout = '3s'")
        for name, _col, _ref in FKS:
            op.execute(f"ALTER TABLE ticket_transfers VALIDATE CONSTRAINT {name}")


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.execute("DROP TABLE IF EXISTS ticket_transfers")
    op.execute("ALTER TABLE event_registrations_link DROP COLUMN IF EXISTS holder_version")
    op.execute("ALTER TABLE event_registrations_link DROP COLUMN IF EXISTS transferred_at")
    op.execute("ALTER TABLE events DROP COLUMN IF EXISTS transfer_cutoff_hours")
    op.execute("ALTER TABLE events DROP COLUMN IF EXISTS allow_transfer")
