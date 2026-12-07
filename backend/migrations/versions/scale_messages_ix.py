"""An event's messages, newest first: an index in that order.

GET /events/{id}/messages pages newest first, test sends left out; only
messages(event_id) was indexed, so each page sorted the event's messages.

- ix_messages_event_created: messages (event_id, created_at DESC, id DESC)
  WHERE kind <> 'TEST', built CONCURRENTLY in an autocommit block (one left
  INVALID is rebuilt).

Downgrade drops it the same way.

Revision ID: scale_messages_ix
Revises: scale_print_jobs_ix
"""
import sqlalchemy as sa
from alembic import op

revision = "scale_messages_ix"
down_revision = "scale_print_jobs_ix"
branch_labels = None
depends_on = None

INDEX = "ix_messages_event_created"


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
    with op.get_context().autocommit_block():
        state = _state(INDEX)
        if state is False:
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {INDEX}")
        if not state:
            op.execute(f"CREATE INDEX CONCURRENTLY {INDEX} ON messages (event_id, created_at DESC, id DESC) WHERE kind <> 'TEST'")


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {INDEX}")
