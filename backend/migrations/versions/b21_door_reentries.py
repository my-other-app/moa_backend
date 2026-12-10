"""Batch 21: a guest let in again by an organiser.

- check_in_reentries: one row per re-entry (who, when, which door), keyed to
  the check-in and the registration. A new table, so its indexes are built
  with it; its foreign keys are added NOT VALID, then validated outside the
  transaction.
- check_ins.reentry_count (integer, constant default 0) and
  check_ins.last_reentry_at (nullable): the log's `again` with no second
  read. A constant default is a catalogue change only (PostgreSQL 11+): no
  table rewrite.

Revision ID: b21_door_reentries
Revises: b19_follower_digest
"""
import sqlalchemy as sa
from alembic import op

revision = "b21_door_reentries"
down_revision = "b19_follower_digest"
branch_labels = None
depends_on = None

FKS = (
    ("fk_check_in_reentries_event", "event_id", "events (id) ON DELETE CASCADE"),
    ("fk_check_in_reentries_check_in", "check_in_id", "check_ins (id) ON DELETE CASCADE"),
    ("fk_check_in_reentries_registration", "registration_id", "event_registrations_link (id) ON DELETE CASCADE"),
    ("fk_check_in_reentries_door", "door_id", "doors (id) ON DELETE SET NULL"),
    ("fk_check_in_reentries_user", "let_in_by", "users (id) ON DELETE SET NULL"),
)


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.execute("ALTER TABLE check_ins ADD COLUMN IF NOT EXISTS reentry_count integer NOT NULL DEFAULT 0")
    op.execute("ALTER TABLE check_ins ADD COLUMN IF NOT EXISTS last_reentry_at timestamptz")
    op.execute(
        "CREATE TABLE IF NOT EXISTS check_in_reentries ("
        " id bigserial PRIMARY KEY,"
        " event_id integer NOT NULL,"
        " check_in_id uuid NOT NULL,"
        " registration_id uuid NOT NULL,"
        " door_id uuid,"
        " door_label varchar(40),"
        " let_in_by integer,"
        " via varchar(16) NOT NULL DEFAULT 'gate',"
        " client_ref varchar(64) NOT NULL,"
        " let_in_at timestamptz NOT NULL,"
        " created_at timestamptz NOT NULL DEFAULT now(),"
        " CONSTRAINT uq_check_in_reentries_event_ref UNIQUE (event_id, client_ref))"
    )
    op.execute("CREATE INDEX IF NOT EXISTS ix_check_in_reentries_event_at ON check_in_reentries (event_id, let_in_at)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_check_in_reentries_check_in ON check_in_reentries (check_in_id)")
    bind = op.get_bind()
    for name, col, ref in FKS:
        exists = bind.execute(sa.text("SELECT 1 FROM pg_constraint WHERE conname = :n AND conrelid = 'check_in_reentries'::regclass"), {"n": name}).scalar()
        if not exists:
            op.execute(f"ALTER TABLE check_in_reentries ADD CONSTRAINT {name} FOREIGN KEY ({col}) REFERENCES {ref} NOT VALID")
    with op.get_context().autocommit_block():
        op.execute("SET lock_timeout = '3s'")
        for name, _, _ in FKS:
            op.execute(f"ALTER TABLE check_in_reentries VALIDATE CONSTRAINT {name}")
        op.execute("SET lock_timeout = 0")


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.execute("DROP TABLE IF EXISTS check_in_reentries")
    op.execute("ALTER TABLE check_ins DROP COLUMN IF EXISTS last_reentry_at")
    op.execute("ALTER TABLE check_ins DROP COLUMN IF EXISTS reentry_count")
