""""N from your college" on the public event page (batch 5, item 3).

- ix_user_profiles_org_user (org_id, user_id) WHERE org_id IS NOT NULL AND
  NOT is_deleted, CONCURRENTLY: a college's people, joined with an event's
  live registrations (uq_registrations_event_user_live), both index-only.

Revision ID: b5_college_ix
Revises: b5_verified_tag
"""
import sqlalchemy as sa
from alembic import op

revision = "b5_college_ix"
down_revision = "b5_verified_tag"
branch_labels = None
depends_on = None

INDEX = "ix_user_profiles_org_user"


def upgrade() -> None:
    with op.get_context().autocommit_block():
        valid = op.get_bind().execute(sa.text(
            "SELECT i.indisvalid FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
            "WHERE c.relname = :n AND c.relnamespace = current_schema()::regnamespace"), {"n": INDEX}).scalar()
        if valid is False:
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {INDEX}")
        if not valid:
            op.execute(f"CREATE INDEX CONCURRENTLY {INDEX} ON user_profiles (org_id, user_id) "
                       "WHERE org_id IS NOT NULL AND NOT is_deleted")


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {INDEX}")
