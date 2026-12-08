"""Refunds this week (batch 6, D15).

- ix_club_refunds_created (created_at) and ix_payment_refunds_created
  (created_at), CONCURRENTLY (an INVALID leftover is rebuilt).

Revision ID: b6_refund_created_ix
Revises: b6_club_application
"""
import sqlalchemy as sa
from alembic import op

revision = "b6_refund_created_ix"
down_revision = "b6_club_application"
branch_labels = None
depends_on = None

INDEXES = {"ix_club_refunds_created": "club_refunds", "ix_payment_refunds_created": "payment_refunds"}


def upgrade() -> None:
    with op.get_context().autocommit_block():
        for name, table in INDEXES.items():
            valid = op.get_bind().execute(sa.text(
                "SELECT i.indisvalid FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
                "WHERE c.relname = :n AND c.relnamespace = current_schema()::regnamespace"), {"n": name}).scalar()
            if valid is False:
                op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {name}")
            if not valid:
                op.execute(f"CREATE INDEX CONCURRENTLY {name} ON {table} (created_at)")


def downgrade() -> None:
    with op.get_context().autocommit_block():
        for name in INDEXES:
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {name}")
