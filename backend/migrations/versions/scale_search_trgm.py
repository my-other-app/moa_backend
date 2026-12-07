"""Trigram indexes for guest search.

The guest list, check-in log, delivery log and waitlist search registrations
with ILIKE '%x%' on name and email, scoped by event. A btree can't serve a
leading wildcard; these GIN trigram indexes can, and the planner combines
them with the event's own index. (Club events search already has
ix_events_name_trgm.)

- pg_trgm: CREATE EXTENSION IF NOT EXISTS (already there in production for
  the events, clubs and audit indexes; harmless if so).
- ix_registrations_name_trgm: event_registrations_link USING gin (full_name gin_trgm_ops) WHERE NOT is_deleted
- ix_registrations_email_trgm: event_registrations_link USING gin (email gin_trgm_ops) WHERE NOT is_deleted

Both built CONCURRENTLY in an autocommit block (one left INVALID is rebuilt):
the registrations table is the platform's biggest. Downgrade drops both
indexes; the extension stays (other indexes need it).

Revision ID: scale_search_trgm
Revises: scale_messages_ix
"""
import sqlalchemy as sa
from alembic import op

revision = "scale_search_trgm"
down_revision = "scale_messages_ix"
branch_labels = None
depends_on = None

INDEXES = {
    "ix_registrations_name_trgm": "event_registrations_link USING gin (full_name gin_trgm_ops) WHERE NOT is_deleted",
    "ix_registrations_email_trgm": "event_registrations_link USING gin (email gin_trgm_ops) WHERE NOT is_deleted",
}


def _state(name: str):
    row = op.get_bind().execute(
        sa.text(
            "SELECT i.indisvalid FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
            "WHERE c.relname = :name AND c.relnamespace = current_schema()::regnamespace"
        ),
        {"name": name},
    ).first()
    return None if row is None else bool(row[0])


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
    with op.get_context().autocommit_block():
        for name, on in INDEXES.items():
            state = _state(name)
            if state is False:
                op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {name}")
            if not state:
                op.execute(f"CREATE INDEX CONCURRENTLY {name} ON {on}")


def downgrade() -> None:
    with op.get_context().autocommit_block():
        for name in INDEXES:
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {name}")
