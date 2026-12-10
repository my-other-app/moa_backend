"""A theme on each written survey answer (batch 13, Figma F1.4).

- feedback_responses.themes jsonb NULL and themes_at timestamptz NULL
  (catalogue only). Null on every existing row: the feedback sweep labels
  them, 200 a minute (live/feedback_themes.label_backlog).
- ix_feedback_responses_unthemed (submitted_at) WHERE themes_at IS NULL,
  CONCURRENTLY: that backlog. It empties as the sweep works, and stays
  near empty after (new answers are labelled as they are saved). An INVALID
  leftover is dropped and built again.

Revision ID: b13_feedback_themes
Revises: b13_event_is_test
"""
import sqlalchemy as sa
from alembic import op

revision = "b13_feedback_themes"
down_revision = "b13_event_is_test"
branch_labels = None
depends_on = None

INDEX = "ix_feedback_responses_unthemed"
DDL = f"CREATE INDEX CONCURRENTLY {INDEX} ON feedback_responses (submitted_at) WHERE themes_at IS NULL"


def _valid():
    return op.get_bind().execute(sa.text(
        "SELECT i.indisvalid FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
        "WHERE c.relname = :n AND c.relnamespace = current_schema()::regnamespace"), {"n": INDEX}).scalar()


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.execute("ALTER TABLE feedback_responses ADD COLUMN IF NOT EXISTS themes jsonb")
    op.execute("ALTER TABLE feedback_responses ADD COLUMN IF NOT EXISTS themes_at timestamptz")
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
    op.execute("ALTER TABLE feedback_responses DROP COLUMN IF EXISTS themes_at")
    op.execute("ALTER TABLE feedback_responses DROP COLUMN IF EXISTS themes")
