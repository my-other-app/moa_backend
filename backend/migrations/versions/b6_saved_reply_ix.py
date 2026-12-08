"""Saved-reply usage this month (batch 6, D33).

- ix_support_messages_saved_reply (saved_reply_id, created_at) WHERE
  saved_reply_id IS NOT NULL, CONCURRENTLY (an INVALID leftover is rebuilt).

Revision ID: b6_saved_reply_ix
Revises: b6_topic_alias
"""
import sqlalchemy as sa
from alembic import op

revision = "b6_saved_reply_ix"
down_revision = "b6_topic_alias"
branch_labels = None
depends_on = None

NAME = "ix_support_messages_saved_reply"


def upgrade() -> None:
    with op.get_context().autocommit_block():
        valid = op.get_bind().execute(sa.text(
            "SELECT i.indisvalid FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
            "WHERE c.relname = :n AND c.relnamespace = current_schema()::regnamespace"), {"n": NAME}).scalar()
        if valid is False:
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {NAME}")
        if not valid:
            op.execute(f"CREATE INDEX CONCURRENTLY {NAME} ON support_messages (saved_reply_id, created_at) "
                       "WHERE saved_reply_id IS NOT NULL")


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {NAME}")
