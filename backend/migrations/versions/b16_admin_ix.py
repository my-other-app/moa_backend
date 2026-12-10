"""Two indexes for the admin redesign's lists (batch 16).

Each CONCURRENTLY, outside a transaction; an INVALID leftover from a failed
build is dropped and built again.

- ix_club_balance_entries_fee (occurred_at) WHERE kind IN ('fee',
  'fee_adjust'): the payouts summary's "fees this month" is one range read,
  as ix_club_balance_entries_commission does for commission, not a walk of
  the whole append-only ledger.
- ix_payment_logs_created (created_at, id) WHERE NOT is_deleted: the payments
  list's `since` filter (its count and sums) is a range read, and its default
  order (newest first) walks the index instead of sorting every payment.

Revision ID: b16_admin_ix
Revises: b16_badge_award_event
"""
import sqlalchemy as sa
from alembic import op

revision = "b16_admin_ix"
down_revision = "b16_badge_award_event"
branch_labels = None
depends_on = None

INDEXES = (
    ("ix_club_balance_entries_fee", "club_balance_entries (occurred_at) WHERE kind IN ('fee', 'fee_adjust')"),
    ("ix_payment_logs_created", "payment_logs (created_at, id) WHERE NOT is_deleted"),
)


def upgrade() -> None:
    with op.get_context().autocommit_block():
        bind = op.get_bind()
        for name, spec in INDEXES:
            valid = bind.execute(sa.text(
                "SELECT i.indisvalid FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
                "WHERE c.relname = :n AND c.relnamespace = current_schema()::regnamespace"), {"n": name}).scalar()
            if valid is False:
                op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {name}")
            if not valid:
                op.execute(f"CREATE INDEX CONCURRENTLY {name} ON {spec}")


def downgrade() -> None:
    with op.get_context().autocommit_block():
        for name, _spec in INDEXES:
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {name}")
