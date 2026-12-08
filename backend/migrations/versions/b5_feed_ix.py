"""The app's Following feed: each followed club's newest public events (batch 5, item 9).

- ix_events_club_created (club_id, created_at, id) WHERE NOT is_deleted AND
  status IN ('published', 'live', 'closed', 'archived'), CONCURRENTLY. Also
  read by "tell me about the next one" (app/api/event_alerts).

Revision ID: b5_feed_ix
Revises: b5_event_alerts
"""
import sqlalchemy as sa
from alembic import op

revision = "b5_feed_ix"
down_revision = "b5_event_alerts"
branch_labels = None
depends_on = None

INDEX = "ix_events_club_created"


def upgrade() -> None:
    with op.get_context().autocommit_block():
        valid = op.get_bind().execute(sa.text(
            "SELECT i.indisvalid FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
            "WHERE c.relname = :n AND c.relnamespace = current_schema()::regnamespace"), {"n": INDEX}).scalar()
        if valid is False:
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {INDEX}")
        if not valid:
            op.execute(f"CREATE INDEX CONCURRENTLY {INDEX} ON events (club_id, created_at, id) "
                       "WHERE NOT is_deleted AND status IN ('published', 'live', 'closed', 'archived')")


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {INDEX}")
