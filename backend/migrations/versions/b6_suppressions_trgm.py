"""The blocked addresses' search (batch 6, D31 / BA1).

- ix_email_suppressions_email_trgm: GIN gin_trgm_ops on email, CONCURRENTLY
  (the admin list's "part of the address" is LIKE '%x%').

Revision ID: b6_suppressions_trgm
Revises: b6_wa_stop_ix
"""
import sqlalchemy as sa
from alembic import op

revision = "b6_suppressions_trgm"
down_revision = "b6_wa_stop_ix"
branch_labels = None
depends_on = None

INDEX = "ix_email_suppressions_email_trgm"


def upgrade() -> None:
    with op.get_context().autocommit_block():
        valid = op.get_bind().execute(sa.text(
            "SELECT i.indisvalid FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
            "WHERE c.relname = :n AND c.relnamespace = current_schema()::regnamespace"), {"n": INDEX}).scalar()
        if valid is False:
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {INDEX}")
        if not valid:
            op.execute(f"CREATE INDEX CONCURRENTLY {INDEX} ON email_suppressions USING gin (email gin_trgm_ops)")


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {INDEX}")
