"""Batch 22: the columns behind the last admin, app and club asks.

- payment_disputes.card_last4 (nullable): M5's card, from the webhook.
- ix_speaker_profiles_city (CONCURRENTLY): SPL1's "Any city" choices.

Every new column is nullable or has a constant default: a catalogue change
only (PostgreSQL 11+), no rewrite. Foreign keys are added NOT VALID, then
validated outside the transaction; indexes are built CONCURRENTLY.

Revision ID: b22_admin_asks
Revises: b21_admin_fields
"""
import sqlalchemy as sa
from alembic import op

revision = "b22_admin_asks"
down_revision = "b21_admin_fields"
branch_labels = None
depends_on = None

COLUMNS = (
    ("payment_disputes", "card_last4", "varchar(4)"),
)

#: (table, constraint, column, target, on delete)
FKS = ()

#: (name, CREATE INDEX body after "ON")
INDEXES = (
    ("ix_speaker_profiles_city", "speaker_profiles (city) WHERE deleted_at IS NULL AND city IS NOT NULL"),
)


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    for table, column, kind in COLUMNS:
        op.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {column} {kind}")
    bind = op.get_bind()
    for table, name, column, target, on_delete in FKS:
        exists = bind.execute(sa.text("SELECT 1 FROM pg_constraint WHERE conname = :n"), {"n": name}).scalar()
        if not exists:
            op.execute(f"ALTER TABLE {table} ADD CONSTRAINT {name} FOREIGN KEY ({column}) REFERENCES {target} (id) "
                       f"ON DELETE {on_delete} NOT VALID")
    with op.get_context().autocommit_block():
        op.execute("SET lock_timeout = '3s'")
        for table, name, *_ in FKS:
            op.execute(f"ALTER TABLE {table} VALIDATE CONSTRAINT {name}")
        op.execute("SET lock_timeout = 0")
        for name, body in INDEXES:
            op.execute(f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {name} ON {body}")


def downgrade() -> None:
    with op.get_context().autocommit_block():
        for name, _ in INDEXES:
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {name}")
    op.execute("SET LOCAL lock_timeout = '3s'")
    for table, name, *_ in FKS:
        op.execute(f"ALTER TABLE {table} DROP CONSTRAINT IF EXISTS {name}")
    for table, column, _ in reversed(COLUMNS):
        op.execute(f"ALTER TABLE {table} DROP COLUMN IF EXISTS {column}")
