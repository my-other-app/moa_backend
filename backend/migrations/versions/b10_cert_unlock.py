"""Certificate after feedback: the lock lifts when the survey closes (batch 10, owner).

- events.certificate_unlocked_at timestamptz NULL (catalogue only): when the
  sweep lifted the event's lock for every guest. Null on every existing row,
  so nothing changes until a survey closes.
- ix_events_cert_lock_open (id) WHERE certificate_after_feedback AND
  certificate_unlocked_at IS NULL AND NOT is_deleted, CONCURRENTLY: the few
  events the minute sweep looks at. An INVALID leftover is dropped and built again.

Revision ID: b10_cert_unlock
Revises: b9_admin_ix
"""
import sqlalchemy as sa
from alembic import op

revision = "b10_cert_unlock"
down_revision = "b9_admin_ix"
branch_labels = None
depends_on = None

INDEX = "ix_events_cert_lock_open"
DDL = (f"CREATE INDEX CONCURRENTLY {INDEX} ON events (id) "
       "WHERE certificate_after_feedback AND certificate_unlocked_at IS NULL AND NOT is_deleted")


def _valid():
    return op.get_bind().execute(sa.text(
        "SELECT i.indisvalid FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
        "WHERE c.relname = :n AND c.relnamespace = current_schema()::regnamespace"), {"n": INDEX}).scalar()


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.execute("ALTER TABLE events ADD COLUMN IF NOT EXISTS certificate_unlocked_at timestamptz")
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
    op.execute("ALTER TABLE events DROP COLUMN IF EXISTS certificate_unlocked_at")
