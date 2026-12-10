"""Door test mode (batch 14, owner decision 10 Dec).

- door_test_scans: one row per test-mode scan (uq_door_test_scans_event_ref
  on (event_id, client_ref), so a retried test scan is recorded once), and
  ix_door_test_scans_event_at (event_id, created_at) for the figures. A new
  table, so its indexes are built with it.
- Its four foreign keys (events CASCADE; registrations, doors, users SET
  NULL) are added NOT VALID, then validated outside the transaction (the
  table is empty, so each check is instant).

Revision ID: b14_door_test_scans
Revises: b13_commission_ix
"""
import sqlalchemy as sa
from alembic import op

revision = "b14_door_test_scans"
down_revision = "b13_commission_ix"
branch_labels = None
depends_on = None

FKS = (
    ("fk_door_test_scans_event", "event_id", "events (id) ON DELETE CASCADE"),
    ("fk_door_test_scans_registration", "registration_id", "event_registrations_link (id) ON DELETE SET NULL"),
    ("fk_door_test_scans_door", "door_id", "doors (id) ON DELETE SET NULL"),
    ("fk_door_test_scans_user", "scanned_by", "users (id) ON DELETE SET NULL"),
)


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.execute(
        "CREATE TABLE IF NOT EXISTS door_test_scans ("
        " id bigserial PRIMARY KEY,"
        " event_id integer NOT NULL,"
        " registration_id uuid,"
        " door_id uuid,"
        " door_label varchar(40),"
        " outcome varchar(24) NOT NULL,"
        " via varchar(16) NOT NULL DEFAULT 'gate',"
        " scanned_by integer,"
        " client_ref varchar(64) NOT NULL,"
        " scanned_at timestamptz,"
        " created_at timestamptz NOT NULL DEFAULT now(),"
        " CONSTRAINT uq_door_test_scans_event_ref UNIQUE (event_id, client_ref))"
    )
    op.execute("CREATE INDEX IF NOT EXISTS ix_door_test_scans_event_at ON door_test_scans (event_id, created_at)")
    bind = op.get_bind()
    for name, col, ref in FKS:
        exists = bind.execute(sa.text(
            "SELECT 1 FROM pg_constraint WHERE conname = :n AND conrelid = 'door_test_scans'::regclass"), {"n": name}).scalar()
        if not exists:
            op.execute(f"ALTER TABLE door_test_scans ADD CONSTRAINT {name} FOREIGN KEY ({col}) REFERENCES {ref} NOT VALID")
    with op.get_context().autocommit_block():
        op.execute("SET lock_timeout = '3s'")
        for name, _col, _ref in FKS:
            op.execute(f"ALTER TABLE door_test_scans VALIDATE CONSTRAINT {name}")


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.execute("DROP TABLE IF EXISTS door_test_scans")
