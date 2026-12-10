"""Batch 20 group B: the columns behind the admin redesign's last fields.

- organizations.region (nullable), created_by (nullable, FK users SET NULL)
  and blocked_at (nullable): OR1/OR2's "Kochi, Kerala", "Added by" and the
  blocked date. Plus ix_organizations_created for `sort=created`.
- club_domains.failing_since and ssl_expires_at (nullable): CD1.
- club_payment_gateways.failing_since (nullable), failing_count (integer,
  constant default 0) and disabled_by (nullable, FK users SET NULL): GW1.
- live_updates.from_shift (boolean, constant default false): a schedule
  shift's notice, exempt from the daily push limit (owner, 11 Dec).

WhatsApp opt-outs need no column: platform_wa_conversations.opted_out_at
(batch 6) records a STOP, and ix_platform_wa_conversations_opted_out
already counts them.

Every new column is nullable or has a constant default: a catalogue change
only (PostgreSQL 11+), no rewrite. The two foreign keys are added NOT VALID,
then validated outside the transaction; the index is built CONCURRENTLY.

Revision ID: b21_admin_fields
Revises: b21_door_reentries
"""
import sqlalchemy as sa
from alembic import op

revision = "b21_admin_fields"
down_revision = "b21_door_reentries"
branch_labels = None
depends_on = None

COLUMNS = (
    ("organizations", "region", "varchar(80)"),
    ("organizations", "created_by", "integer"),
    ("organizations", "blocked_at", "timestamptz"),
    ("club_domains", "failing_since", "timestamptz"),
    ("club_domains", "ssl_expires_at", "timestamptz"),
    ("club_payment_gateways", "failing_since", "timestamptz"),
    ("club_payment_gateways", "failing_count", "integer NOT NULL DEFAULT 0"),
    ("club_payment_gateways", "disabled_by", "integer"),
    ("live_updates", "from_shift", "boolean NOT NULL DEFAULT false"),
)

FKS = (
    ("organizations", "fk_organizations_created_by", "created_by"),
    ("club_payment_gateways", "fk_club_payment_gateways_disabled_by", "disabled_by"),
)


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    for table, column, kind in COLUMNS:
        op.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {column} {kind}")
    bind = op.get_bind()
    for table, name, column in FKS:
        exists = bind.execute(sa.text("SELECT 1 FROM pg_constraint WHERE conname = :n"), {"n": name}).scalar()
        if not exists:
            op.execute(f"ALTER TABLE {table} ADD CONSTRAINT {name} FOREIGN KEY ({column}) REFERENCES users (id) ON DELETE SET NULL NOT VALID")
    with op.get_context().autocommit_block():
        op.execute("SET lock_timeout = '3s'")
        for table, name, _ in FKS:
            op.execute(f"ALTER TABLE {table} VALIDATE CONSTRAINT {name}")
        op.execute("SET lock_timeout = 0")
        op.execute(
            "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_organizations_created "
            "ON organizations (created_at, id) WHERE NOT is_deleted"
        )


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute("DROP INDEX CONCURRENTLY IF EXISTS ix_organizations_created")
    op.execute("SET LOCAL lock_timeout = '3s'")
    for table, name, _ in FKS:
        op.execute(f"ALTER TABLE {table} DROP CONSTRAINT IF EXISTS {name}")
    for table, column, _ in reversed(COLUMNS):
        op.execute(f"ALTER TABLE {table} DROP COLUMN IF EXISTS {column}")
