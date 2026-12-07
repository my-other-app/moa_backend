"""Missing answers stored on each registration, so the Missing filter is SQL.

The guest list's Missing filter (and its count) loaded every registration
of the event and checked each one's answers against the form in Python, on
every view. Each registration now keeps what it is missing:

- event_registrations_link.missing_keys (varchar[], nullable): the required
  questions not validly answered, as of the form whose fingerprint is
- event_registrations_link.missing_form (varchar(16), nullable). NULL means
  "work it out again" (app.api.missing_answers.service.refresh_missing).
- trg_registrations_missing_keys_stale: BEFORE UPDATE OF additional_details,
  when the answers really changed, sets missing_form to NULL. Every writer
  is covered, ORM or not.
- ix_registrations_event_missing: (event_id, missing_form) WHERE NOT
  is_deleted AND cardinality(missing_keys) > 0, built CONCURRENTLY.

No backfill: every row starts NULL (stale) and is worked out, a locked
batch at a time, the first time its event's Missing filter is read; a row
the form or an answer changes is worked out again the same way.

Downgrade drops the trigger, its function, the index and both columns.

Revision ID: scale_missing_keys
Revises: scale_delivery_log_ix
"""
import sqlalchemy as sa
from alembic import op

revision = "scale_missing_keys"
down_revision = "scale_delivery_log_ix"
branch_labels = None
depends_on = None

LOCK_TIMEOUT = "SET LOCAL lock_timeout = '3s'"
INDEX = "ix_registrations_event_missing"

FUNCTION = """
CREATE OR REPLACE FUNCTION moa_missing_keys_stale() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  NEW.missing_form := NULL;
  RETURN NEW;
END $$
"""
TRIGGER = """
CREATE TRIGGER trg_registrations_missing_keys_stale
BEFORE UPDATE OF additional_details ON event_registrations_link
FOR EACH ROW WHEN (OLD.additional_details::text IS DISTINCT FROM NEW.additional_details::text)
EXECUTE FUNCTION moa_missing_keys_stale()
"""


def _state(name: str):
    """None when there is no such index, else whether it is valid."""
    row = op.get_bind().execute(
        sa.text(
            "SELECT i.indisvalid FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
            "WHERE c.relname = :name AND c.relnamespace = current_schema()::regnamespace"
        ),
        {"name": name},
    ).first()
    return None if row is None else bool(row[0])


def upgrade() -> None:
    # Nullable columns with no default: a catalogue change, no table rewrite.
    op.execute(LOCK_TIMEOUT)
    op.execute("ALTER TABLE event_registrations_link ADD COLUMN IF NOT EXISTS missing_keys varchar[]")
    op.execute("ALTER TABLE event_registrations_link ADD COLUMN IF NOT EXISTS missing_form varchar(16)")
    op.execute(FUNCTION)
    op.execute("DROP TRIGGER IF EXISTS trg_registrations_missing_keys_stale ON event_registrations_link")
    op.execute(TRIGGER)

    with op.get_context().autocommit_block():
        state = _state(INDEX)
        if state is False:
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {INDEX}")
        if not state:
            op.execute(
                f"CREATE INDEX CONCURRENTLY {INDEX} ON event_registrations_link (event_id, missing_form) "
                "WHERE NOT is_deleted AND cardinality(missing_keys) > 0"
            )


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {INDEX}")
    op.execute(LOCK_TIMEOUT)
    op.execute("DROP TRIGGER IF EXISTS trg_registrations_missing_keys_stale ON event_registrations_link")
    op.execute("DROP FUNCTION IF EXISTS moa_missing_keys_stale()")
    op.execute("ALTER TABLE event_registrations_link DROP COLUMN IF EXISTS missing_form")
    op.execute("ALTER TABLE event_registrations_link DROP COLUMN IF EXISTS missing_keys")
