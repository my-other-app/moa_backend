"""Credit-pack revenue on the admin's money page (batch 4 G).

- ix_message_credit_purchases_paid (paid_at) INCLUDE (amount_paise,
  refunded_paise) WHERE paid_at IS NOT NULL, CONCURRENTLY.

Revision ID: b4_credit_revenue
Revises: b4_tell_club
"""
import sqlalchemy as sa
from alembic import op

revision = "b4_credit_revenue"
down_revision = "b4_tell_club"
branch_labels = None
depends_on = None

INDEX = "ix_message_credit_purchases_paid"


def upgrade() -> None:
    with op.get_context().autocommit_block():
        valid = op.get_bind().execute(sa.text(
            "SELECT i.indisvalid FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
            "WHERE c.relname = :n AND c.relnamespace = current_schema()::regnamespace"), {"n": INDEX}).scalar()
        if valid is False:
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {INDEX}")
        if not valid:
            op.execute(f"CREATE INDEX CONCURRENTLY {INDEX} ON message_credit_purchases (paid_at) "
                       "INCLUDE (amount_paise, refunded_paise) WHERE paid_at IS NOT NULL")


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {INDEX}")
