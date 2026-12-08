"""The platform WhatsApp inbox's "Wrote STOP" tab (batch 6, D10).

- ix_platform_wa_conversations_opted_out (last_message_at) WHERE
  opted_out_at IS NOT NULL, CONCURRENTLY (an INVALID leftover is rebuilt).

Revision ID: b6_wa_stop_ix
Revises: b6_published_at
"""
import sqlalchemy as sa
from alembic import op

revision = "b6_wa_stop_ix"
down_revision = "b6_published_at"
branch_labels = None
depends_on = None

INDEX = "ix_platform_wa_conversations_opted_out"


def upgrade() -> None:
    with op.get_context().autocommit_block():
        valid = op.get_bind().execute(sa.text(
            "SELECT i.indisvalid FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
            "WHERE c.relname = :n AND c.relnamespace = current_schema()::regnamespace"), {"n": INDEX}).scalar()
        if valid is False:
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {INDEX}")
        if not valid:
            op.execute(f"CREATE INDEX CONCURRENTLY {INDEX} ON platform_wa_conversations (last_message_at) "
                       "WHERE opted_out_at IS NOT NULL")


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {INDEX}")
