"""Clubs carrying a negative balance, and since when (batch 8, owner decision
of 8 Dec: carry forward; after 30 days flag the club in admin Needs you).

- club_balance_negative: one row per club whose released balance is below
  zero (club_id primary key, since, amount_paise, checked_at), kept by the
  club balance sync; a club back at zero or above loses its row. A new,
  empty table, made with its index ix_club_balance_negative_since (since).

Revision ID: b8_negative_balance
Revises: b8_commission
"""
from alembic import op

revision = "b8_negative_balance"
down_revision = "b8_commission"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.execute(
        "CREATE TABLE IF NOT EXISTS club_balance_negative ("
        " club_id integer PRIMARY KEY,"
        " since timestamptz NOT NULL,"
        " amount_paise bigint NOT NULL,"
        " checked_at timestamptz NOT NULL DEFAULT now())"
    )
    op.execute("CREATE INDEX IF NOT EXISTS ix_club_balance_negative_since ON club_balance_negative (since, club_id)")


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.execute("DROP TABLE IF EXISTS club_balance_negative")
