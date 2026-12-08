"""Payments split by what they bought (batch 4), and how a refund was made.

- payment_logs.ticket_amount, merch_amount numeric(10,2) NULL: the ticket's
  part and the store's, set when a payment is applied. Existing rows stay
  NULL and read as all ticket (no backfill: a rewrite of a hot table).
- payment_logs.refund_method varchar(20) NULL: auto, admin, club,
  self_cancel or razorpay.
- ix_payment_logs_merch (created_at) WHERE merch_amount > 0, CONCURRENTLY:
  the Store tab.

Adding nullable columns without a default is a catalogue-only change.

Revision ID: b4_payment_parts
Revises: b4_review_deliveries
"""
import sqlalchemy as sa
from alembic import op

revision = "b4_payment_parts"
down_revision = "b4_review_deliveries"
branch_labels = None
depends_on = None

INDEX = "ix_payment_logs_merch"


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.add_column("payment_logs", sa.Column("ticket_amount", sa.Numeric(10, 2), nullable=True))
    op.add_column("payment_logs", sa.Column("merch_amount", sa.Numeric(10, 2), nullable=True))
    op.add_column("payment_logs", sa.Column("refund_method", sa.String(20), nullable=True))
    with op.get_context().autocommit_block():
        valid = op.get_bind().execute(sa.text(
            "SELECT i.indisvalid FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
            "WHERE c.relname = :n AND c.relnamespace = current_schema()::regnamespace"), {"n": INDEX}).scalar()
        if valid is False:
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {INDEX}")
        if not valid:
            op.execute(f"CREATE INDEX CONCURRENTLY {INDEX} ON payment_logs (created_at) WHERE merch_amount > 0")


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {INDEX}")
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.drop_column("payment_logs", "refund_method")
    op.drop_column("payment_logs", "merch_amount")
    op.drop_column("payment_logs", "ticket_amount")
