"""The admin's "Platform fees" tile reads this month's commission (batch 13, D18).

- ix_club_balance_entries_commission: club_balance_entries (occurred_at)
  WHERE kind = 'commission', built CONCURRENTLY (an INVALID leftover from a
  failed build is dropped and rebuilt).

Revision ID: b13_commission_ix
Revises: b13_live_update_channels
"""
import sqlalchemy as sa
from alembic import op

revision = "b13_commission_ix"
down_revision = "b13_live_update_channels"
branch_labels = None
depends_on = None

INDEXES = {
    "ix_club_balance_entries_commission": "club_balance_entries (occurred_at) WHERE kind = 'commission'",
}


def _state(name: str):
    row = op.get_bind().execute(
        sa.text(
            "SELECT i.indisvalid FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
            "WHERE c.relname = :name AND c.relnamespace = current_schema()::regnamespace"
        ),
        {"name": name},
    ).first()
    return None if row is None else bool(row[0])


def upgrade() -> None:
    with op.get_context().autocommit_block():
        for name, on in INDEXES.items():
            state = _state(name)
            if state is False:
                op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {name}")
            if not state:
                op.execute(f"CREATE INDEX CONCURRENTLY {name} ON {on}")


def downgrade() -> None:
    with op.get_context().autocommit_block():
        for name in INDEXES:
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {name}")
