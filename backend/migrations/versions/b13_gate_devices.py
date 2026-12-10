"""Door consoles seen at an event (batch 13, club F2.x "door mode on 3 phones").

- gate_devices: one row per event and device (uq_gate_devices_event_device),
  its last_seen_at moved by the gate's requests at most every 30 s
  (checkins/devices.py). ix_gate_devices_event_seen (event_id, last_seen_at).
  A new table, so its indexes are built with it.
- fk_gate_devices_event -> events(id) ON DELETE CASCADE: added NOT VALID
  (no scan of events under its lock), then validated in its own
  transaction (the table is empty, so the check is instant).

Revision ID: b13_gate_devices
Revises: b13_feedback_themes
"""
import sqlalchemy as sa
from alembic import op

revision = "b13_gate_devices"
down_revision = "b13_feedback_themes"
branch_labels = None
depends_on = None

FK = "fk_gate_devices_event"


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.execute(
        "CREATE TABLE IF NOT EXISTS gate_devices ("
        " id bigserial PRIMARY KEY,"
        " event_id integer NOT NULL,"
        " device_key varchar(64) NOT NULL,"
        " actor_key varchar(80) NOT NULL,"
        " name varchar(80),"
        " kind varchar(8) NOT NULL DEFAULT 'web',"
        " first_seen_at timestamptz NOT NULL DEFAULT now(),"
        " last_seen_at timestamptz NOT NULL DEFAULT now(),"
        " CONSTRAINT uq_gate_devices_event_device UNIQUE (event_id, device_key))"
    )
    op.execute("CREATE INDEX IF NOT EXISTS ix_gate_devices_event_seen ON gate_devices (event_id, last_seen_at)")
    exists = op.get_bind().execute(sa.text(
        "SELECT 1 FROM pg_constraint WHERE conname = :n AND conrelid = 'gate_devices'::regclass"), {"n": FK}).scalar()
    if not exists:
        op.execute(f"ALTER TABLE gate_devices ADD CONSTRAINT {FK} FOREIGN KEY (event_id) REFERENCES events (id) ON DELETE CASCADE NOT VALID")
    with op.get_context().autocommit_block():
        op.execute("SET lock_timeout = '3s'")
        op.execute(f"ALTER TABLE gate_devices VALIDATE CONSTRAINT {FK}")


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.execute("DROP TABLE IF EXISTS gate_devices")
