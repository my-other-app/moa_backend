"""The admin's announcements list: a club's open reports (batch 4 E, D32).

- ix_content_reports_club_open (club_id) WHERE status = 'open' AND club_id IS
  NOT NULL, CONCURRENTLY.

Revision ID: b4_announce_reports
Revises: b4_moderated_badges
"""
import sqlalchemy as sa
from alembic import op

revision = "b4_announce_reports"
down_revision = "b4_moderated_badges"
branch_labels = None
depends_on = None

INDEX = "ix_content_reports_club_open"


def upgrade() -> None:
    with op.get_context().autocommit_block():
        valid = op.get_bind().execute(sa.text(
            "SELECT i.indisvalid FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
            "WHERE c.relname = :n AND c.relnamespace = current_schema()::regnamespace"), {"n": INDEX}).scalar()
        if valid is False:
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {INDEX}")
        if not valid:
            op.execute(f"CREATE INDEX CONCURRENTLY {INDEX} ON content_reports (club_id) "
                       "WHERE status = 'open' AND club_id IS NOT NULL")


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {INDEX}")
