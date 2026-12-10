"""A club's balance with MyOtherApp: money the platform's Razorpay took for
the club, and what it has paid out (batch 7, owner decision of 8 Dec).

Three tables:

- `club_balance_entries`, append-only (a trigger refuses UPDATE, DELETE and
  TRUNCATE). One line per thing that moved the club's balance, signed from
  the club's side in integer paise: a sale in (+), Razorpay's fee on it (-),
  a refund (-), a chargeback lost (-), a payout made (-), a payout that
  failed or came back (+). `entry_key` names the source ("sale:<log id>"),
  unique, so posting the same thing twice writes nothing.
- `club_balance_open`, the entries not yet in a payout: a work list, not a
  record. A row is deleted when a payout run takes its entry; what a payout
  took is kept for good in `club_payout_items`.
- `club_payout_items`, append-only: which entries each payout took.

An entry counts towards a payout once `not_before` has passed and, for an
entry of an event, once the event ended `payout_hold_days` (7) ago. The hold
is read from the event each time, so an event moved later is held later.

No foreign key from the entries to clubs, events or payments: as the money
ledger, a record of money outlives the rows it names.
"""
from __future__ import annotations

from sqlalchemy import (
    BigInteger,
    Column,
    DDL,
    ForeignKey,
    Index,
    Integer,
    String,
    event as sa_event,
    text,
)
from sqlalchemy.dialects.postgresql import UUID

from app.core.utils.db_fields import TZAwareDateTime
from app.db.base import AbstractSQLModel

# Kinds of entry.
SALE = "sale"
FEE = "fee"
FEE_ADJUST = "fee_adjust"
REFUND = "refund"
CHARGEBACK = "chargeback"
PAYOUT = "payout"
PAYOUT_BACK = "payout_back"
#: MyOtherApp's commission on a sale (batch 8): the order's rate on the sale
#: less Razorpay's fee, taken when the sale is posted.
COMMISSION = "commission"
KINDS = (SALE, FEE, FEE_ADJUST, COMMISSION, REFUND, CHARGEBACK, PAYOUT, PAYOUT_BACK)


class ClubBalanceEntries(AbstractSQLModel):
    __tablename__ = "club_balance_entries"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    entry_key = Column(String(120), nullable=False, unique=True)
    club_id = Column(Integer, nullable=False)
    event_id = Column(Integer, nullable=True)
    kind = Column(String(20), nullable=False)
    #: Signed from the club's side: + is owed to the club.
    amount_paise = Column(BigInteger, nullable=False)
    payout_id = Column(Integer, nullable=True)
    payment_log_id = Column(UUID(as_uuid=True), nullable=True)
    razorpay_payment_id = Column(String(64), nullable=True)
    #: The row it came from: its table and its id.
    source = Column(String(40), nullable=False)
    source_id = Column(String(80), nullable=False)
    #: When the money moved.
    occurred_at = Column(TZAwareDateTime(timezone=True), nullable=False)
    #: The earliest a payout may take it (the event's hold applies on top).
    not_before = Column(TZAwareDateTime(timezone=True), nullable=False)
    recorded_at = Column(TZAwareDateTime(timezone=True), nullable=False, server_default=text("now()"))
    note = Column(String(200), nullable=True)

    __table_args__ = (
        # A club's statement, newest first (keyset on id).
        Index("ix_club_balance_entries_club", "club_id", "id"),
        Index("ix_club_balance_entries_event", "event_id", postgresql_where=text("event_id IS NOT NULL")),
        Index("ix_club_balance_entries_commission", "occurred_at", postgresql_where=text("kind = 'commission'")),
        # Batch 16: the payouts summary's "fees this month" (b16_admin_ix).
        Index("ix_club_balance_entries_fee", "occurred_at", postgresql_where=text("kind IN ('fee', 'fee_adjust')")),
        Index("ix_club_balance_entries_payout", "payout_id", postgresql_where=text("payout_id IS NOT NULL")),
        # An estimated fee found again when Razorpay's is read.
        Index("ix_club_balance_entries_payment", "razorpay_payment_id", postgresql_where=text("razorpay_payment_id IS NOT NULL")),
    )


class ClubBalanceOpen(AbstractSQLModel):
    __tablename__ = "club_balance_open"

    entry_id = Column(BigInteger, ForeignKey("club_balance_entries.id"), primary_key=True)
    club_id = Column(Integer, nullable=False)
    event_id = Column(Integer, nullable=True)
    amount_paise = Column(BigInteger, nullable=False)
    not_before = Column(TZAwareDateTime(timezone=True), nullable=False)

    __table_args__ = (
        Index("ix_club_balance_open_club", "club_id"),
        Index("ix_club_balance_open_event", "event_id", postgresql_where=text("event_id IS NOT NULL")),
    )


class ClubPayoutItems(AbstractSQLModel):
    __tablename__ = "club_payout_items"

    entry_id = Column(BigInteger, ForeignKey("club_balance_entries.id"), primary_key=True)
    payout_id = Column(Integer, ForeignKey("club_payouts.id"), nullable=False)

    __table_args__ = (Index("ix_club_payout_items_payout", "payout_id"),)


class ClubBalanceNegative(AbstractSQLModel):
    """A club whose released balance is below zero, and since when (batch 8).
    Kept by the sync: a club back at zero or above loses its row. After
    NEGATIVE_FLAG_DAYS the club is in admin Needs you."""

    __tablename__ = "club_balance_negative"

    club_id = Column(Integer, primary_key=True)
    since = Column(TZAwareDateTime(timezone=True), nullable=False)
    amount_paise = Column(BigInteger, nullable=False)
    checked_at = Column(TZAwareDateTime(timezone=True), nullable=False, server_default=text("now()"))

    __table_args__ = (Index("ix_club_balance_negative_since", "since", "club_id"),)


APPEND_ONLY_FN = """
CREATE OR REPLACE FUNCTION moa_club_balance_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION '% is append-only: % refused (post a correcting entry instead)', TG_TABLE_NAME, TG_OP
    USING ERRCODE = 'restrict_violation';
END $$
"""


def append_only_sql(table: str) -> list[str]:
    return [
        f"CREATE TRIGGER trg_{table}_append_only BEFORE UPDATE OR DELETE ON {table} "
        "FOR EACH ROW EXECUTE FUNCTION moa_club_balance_append_only()",
        f"CREATE TRIGGER trg_{table}_no_truncate BEFORE TRUNCATE ON {table} "
        "FOR EACH STATEMENT EXECUTE FUNCTION moa_club_balance_append_only()",
    ]


for _table in (ClubBalanceEntries.__table__, ClubPayoutItems.__table__):
    sa_event.listen(_table, "after_create", DDL(APPEND_ONLY_FN.replace("%", "%%")).execute_if(dialect="postgresql"))
    for _sql in append_only_sql(_table.name):
        sa_event.listen(_table, "after_create", DDL(_sql).execute_if(dialect="postgresql"))
