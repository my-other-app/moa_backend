"""Reports list: filter by reason, and the author's earlier reports (batch 4 C, D11).

- ix_content_reports_reason_queue (reason, status, created_at DESC)
- ix_content_reports_author (target_author_id, created_at) WHERE
  target_author_id IS NOT NULL
Both CONCURRENTLY; an invalid leftover from a failed run is dropped first.

Revision ID: b4_report_filters
Revises: b4_push_stats
"""
import sqlalchemy as sa
from alembic import op

revision = "b4_report_filters"
down_revision = "b4_push_stats"
branch_labels = None
depends_on = None

INDEXES = {
    "ix_content_reports_reason_queue": "ON content_reports (reason, status, created_at DESC)",
    "ix_content_reports_author": "ON content_reports (target_author_id, created_at) WHERE target_author_id IS NOT NULL",
}


def upgrade() -> None:
    with op.get_context().autocommit_block():
        for name, body in INDEXES.items():
            valid = op.get_bind().execute(sa.text(
                "SELECT i.indisvalid FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
                "WHERE c.relname = :n AND c.relnamespace = current_schema()::regnamespace"), {"n": name}).scalar()
            if valid is False:
                op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {name}")
            if not valid:
                op.execute(f"CREATE INDEX CONCURRENTLY {name} {body}")


def downgrade() -> None:
    with op.get_context().autocommit_block():
        for name in INDEXES:
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {name}")
