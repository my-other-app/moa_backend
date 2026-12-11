"""Batch 22: the columns behind the last admin, app and club asks.

- payment_disputes.card_last4 (nullable): M5's card, from the webhook.
- ix_speaker_profiles_city (CONCURRENTLY): SPL1's "Any city" choices.
- tracking_links.ticket_type_id (nullable, FK ticket_types SET NULL) and
  uq_tracking_links_ticket_type: a hidden ticket type's short link (G23).
- table game_prizes: the organiser's "prize given" tick (who, when), with
  uq_game_prizes_player and ix_game_prizes_event_game; 3 FKs.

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
    ("tracking_links", "ticket_type_id", "integer"),
)

#: (table, constraint, column, target, on delete)
FKS = (
    ("tracking_links", "fk_tracking_links_ticket_type", "ticket_type_id", "ticket_types", "SET NULL"),
    ("game_prizes", "fk_game_prizes_event", "event_id", "events", "CASCADE"),
    ("game_prizes", "fk_game_prizes_registration", "registration_id", "event_registrations_link", "CASCADE"),
    ("game_prizes", "fk_game_prizes_given_by", "given_by", "users", "SET NULL"),
)

#: A new table: its own indexes come with it (nothing to lock).
GAME_PRIZES = """
CREATE TABLE IF NOT EXISTS game_prizes (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    event_id integer NOT NULL,
    registration_id uuid NOT NULL,
    game varchar(8) NOT NULL,
    given_at timestamptz NOT NULL,
    given_by integer,
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT uq_game_prizes_player UNIQUE (event_id, registration_id, game)
)
"""

#: (name, CREATE INDEX body after "ON")
INDEXES = (
    ("ix_speaker_profiles_city", "speaker_profiles (city) WHERE deleted_at IS NULL AND city IS NOT NULL"),
)
#: Unique indexes, built CONCURRENTLY the same way.
UNIQUE = (
    ("uq_tracking_links_ticket_type", "tracking_links (ticket_type_id) WHERE ticket_type_id IS NOT NULL AND is_deleted = false"),
)


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    for table, column, kind in COLUMNS:
        op.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {column} {kind}")
    op.execute(GAME_PRIZES)
    op.execute("CREATE INDEX IF NOT EXISTS ix_game_prizes_event_game ON game_prizes (event_id, game)")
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
        for name, body in UNIQUE:
            op.execute(f"CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS {name} ON {body}")


def downgrade() -> None:
    with op.get_context().autocommit_block():
        for name, _ in INDEXES + UNIQUE:
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {name}")
    op.execute("SET LOCAL lock_timeout = '3s'")
    for table, name, *_ in FKS:
        op.execute(f"ALTER TABLE {table} DROP CONSTRAINT IF EXISTS {name}")
    op.execute("DROP TABLE IF EXISTS game_prizes")
    for table, column, _ in reversed(COLUMNS):
        op.execute(f"ALTER TABLE {table} DROP COLUMN IF EXISTS {column}")
