"""Test events (batch 13, Figma F1.6): kept out of every platform figure.

- events.is_test boolean NOT NULL DEFAULT false (a constant default: the
  catalogue only), events.test_source varchar(20) NULL.
- The test events from before are marked: every event of a demo club
  (scripts/demo: the club's login is {slug}@demo.myotherapp.in) as "demo",
  and every event named "[TEST] ..." (scripts/seed_test_events.py and the
  test copy of DevFest) as "name_marker". One UPDATE over events (small).
- ix_events_is_test (id) WHERE is_test, CONCURRENTLY: the platform figures'
  anti-join. An INVALID leftover is dropped and built again.

Revision ID: b13_event_is_test
Revises: b10_cert_unlock
"""
import sqlalchemy as sa
from alembic import op

revision = "b13_event_is_test"
down_revision = "b10_cert_unlock"
branch_labels = None
depends_on = None

INDEX = "ix_events_is_test"
DDL = f"CREATE INDEX CONCURRENTLY {INDEX} ON events (id) WHERE is_test"
DEMO = "demo.myotherapp.in"


def _valid():
    return op.get_bind().execute(sa.text(
        "SELECT i.indisvalid FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
        "WHERE c.relname = :n AND c.relnamespace = current_schema()::regnamespace"), {"n": INDEX}).scalar()


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.execute("ALTER TABLE events ADD COLUMN IF NOT EXISTS is_test boolean NOT NULL DEFAULT false")
    op.execute("ALTER TABLE events ADD COLUMN IF NOT EXISTS test_source varchar(20)")
    op.execute(sa.text(
        "UPDATE events e SET is_test = true, test_source = 'demo' "
        "FROM clubs c JOIN users u ON u.id = c.user_id "
        "WHERE e.club_id = c.id AND NOT e.is_test AND lower(btrim(u.email)) = lower(c.slug) || :at"
    ).bindparams(at="@" + DEMO))
    # migration-check: ok full-table-update -- events is hundreds of rows; only the few test events are locked
    op.execute("UPDATE events SET is_test = true, test_source = 'name_marker' WHERE NOT is_test AND name LIKE '[TEST]%'")
    with op.get_context().autocommit_block():
        op.execute("SET lock_timeout = '3s'")
        valid = _valid()
        if valid is False:
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {INDEX}")
        if not valid:
            op.execute(DDL)


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {INDEX}")
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.execute("ALTER TABLE events DROP COLUMN IF EXISTS test_source")
    op.execute("ALTER TABLE events DROP COLUMN IF EXISTS is_test")
