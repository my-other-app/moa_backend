"""Referrals (batch 24, docs/scale/BATCH24_REFERRALS.md): the website's W12.4
"Tell your friends".

A guest's share link is their "I'm attending" poster link (tracking_links
kind `poster_guest`, guest_posters.tracking_link_id). A registration made
with it is a referral of that guest's registration, counted when the ticket
is confirmed, taken back when it is cancelled or refunded in full.

- referral_settings: the programme per event (off unless a club turns it on).
- referrals: one per referred registration.
- referral_rewards: the top N at the freeze, and the swag desk's tick.
- wallets / wallet_entries: the optional credit, per person and club,
  spendable only on that club's tickets (off unless credit_paise > 0).
"""
import uuid

import sqlalchemy as sa
from sqlalchemy import Boolean, Column, ForeignKey, Integer, String
from sqlalchemy.dialects.postgresql import UUID

from app.core.utils.db_fields import TZAwareDateTime
from app.db.base import AbstractSQLModel

NOW = sa.text("now()")

PENDING, CONFIRMED, PENDING_REVIEW, REVERSED, REJECTED, VOID = (
    "pending", "confirmed", "pending_review", "reversed", "rejected", "void",
)
STATUSES = (PENDING, CONFIRMED, PENDING_REVIEW, REVERSED, REJECTED, VOID)

# wallet_entries.kind
CREDIT, SPENT, RETURNED, TAKEN_BACK, EXPIRED = "referral", "spent", "returned", "reversed", "expired"
KINDS = (CREDIT, SPENT, RETURNED, TAKEN_BACK, EXPIRED)


def _status_check(table: str) -> sa.CheckConstraint:
    return sa.CheckConstraint(f"status IN ({', '.join(repr(s) for s in STATUSES)})", name=f"ck_{table}_status")


class ReferralSettings(AbstractSQLModel):
    __tablename__ = "referral_settings"

    event_id = Column(Integer, ForeignKey("events.id", ondelete="CASCADE"), primary_key=True)
    enabled = Column(Boolean, nullable=False, default=False, server_default=sa.false())
    #: The prize in words: "a MyOtherApp hoodie".
    reward_text = Column(String(120), nullable=True)
    top_n = Column(Integer, nullable=False, default=3, server_default="3")
    #: Optional: the club's merch item handed out as the prize (merch_items.id).
    merch_item_id = Column(UUID(as_uuid=True), ForeignKey("merch_items.id", ondelete="SET NULL"), nullable=True)
    #: The optional credit per confirmed referral, and its cap per referrer (0: off).
    credit_paise = Column(Integer, nullable=False, default=0, server_default="0")
    credit_cap_paise = Column(Integer, nullable=False, default=0, server_default="0")
    #: When the board freezes; null: when the event ends.
    ends_at = Column(TZAwareDateTime(timezone=True), nullable=True)
    winners_frozen_at = Column(TZAwareDateTime(timezone=True), nullable=True)
    updated_by = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(TZAwareDateTime(timezone=True), nullable=False, server_default=NOW, default=sa.func.now())
    updated_at = Column(TZAwareDateTime(timezone=True), nullable=False, server_default=NOW, default=sa.func.now())

    __table_args__ = (
        sa.CheckConstraint("top_n BETWEEN 1 AND 50", name="ck_referral_settings_top_n"),
        sa.CheckConstraint("credit_paise >= 0 AND credit_cap_paise >= 0", name="ck_referral_settings_credit"),
        # The sweep's "boards to freeze": only the few programmes switched on and not frozen.
        sa.Index("ix_referral_settings_to_freeze", "event_id", postgresql_where=sa.text("enabled AND winners_frozen_at IS NULL")),
    )


class Referrals(AbstractSQLModel):
    __tablename__ = "referrals"

    id = Column(UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()"), default=uuid.uuid4)
    event_id = Column(Integer, ForeignKey("events.id", ondelete="CASCADE"), nullable=False)
    referrer_registration_id = Column(UUID(as_uuid=True), ForeignKey("event_registrations_link.id", ondelete="CASCADE"), nullable=False)
    referred_registration_id = Column(UUID(as_uuid=True), ForeignKey("event_registrations_link.id", ondelete="CASCADE"), nullable=False)
    tracking_link_id = Column(UUID(as_uuid=True), ForeignKey("tracking_links.id", ondelete="SET NULL"), nullable=True)
    #: The referrer's account (for the wallet), and the referred person's.
    referrer_user_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    referred_user_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    #: The referred address as matching reads it (lower case; gmail dots and +tags off).
    referred_email_key = Column(String(120), nullable=False)
    status = Column(String(16), nullable=False, default=PENDING, server_default=PENDING)
    #: Why it is rejected/pending_review/void (self, same_email, same_phone, same_device, staff,
    #: daily_cap, ip_cluster, device_cluster, club, admin).
    reason = Column(String(20), nullable=True)
    note = Column(String(300), nullable=True)
    credit_paise = Column(Integer, nullable=False, default=0, server_default="0")
    device_hash = Column(String(64), nullable=True)
    ip_hash = Column(String(64), nullable=True)
    #: The club (or an admin) looked at it: the automatic checks don't hold it again.
    reviewed_at = Column(TZAwareDateTime(timezone=True), nullable=True)
    reviewed_by = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(TZAwareDateTime(timezone=True), nullable=False, server_default=NOW, default=sa.func.now())
    confirmed_at = Column(TZAwareDateTime(timezone=True), nullable=True)
    reversed_at = Column(TZAwareDateTime(timezone=True), nullable=True)

    __table_args__ = (
        sa.UniqueConstraint("referred_registration_id", name="uq_referrals_referred"),
        _status_check("referrals"),
        sa.Index("ix_referrals_referrer", "event_id", "referrer_registration_id", "status"),
        sa.Index("ix_referrals_event_status", "event_id", "status", "confirmed_at"),
        # Once per referred address per event.
        sa.Index("uq_referrals_event_email", "event_id", "referred_email_key", unique=True),
        sa.Index("ix_referrals_ip", "event_id", "ip_hash", "created_at", postgresql_where=sa.text("ip_hash IS NOT NULL")),
    )


class ReferralRewards(AbstractSQLModel):
    __tablename__ = "referral_rewards"

    id = Column(UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()"), default=uuid.uuid4)
    event_id = Column(Integer, ForeignKey("events.id", ondelete="CASCADE"), nullable=False)
    registration_id = Column(UUID(as_uuid=True), ForeignKey("event_registrations_link.id", ondelete="CASCADE"), nullable=False)
    rank = Column(Integer, nullable=False)
    confirmed = Column(Integer, nullable=False, default=0, server_default="0")
    reward_text = Column(String(120), nullable=True)
    merch_item_id = Column(UUID(as_uuid=True), ForeignKey("merch_items.id", ondelete="SET NULL"), nullable=True)
    collected_at = Column(TZAwareDateTime(timezone=True), nullable=True)
    collected_by = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(TZAwareDateTime(timezone=True), nullable=False, server_default=NOW, default=sa.func.now())

    __table_args__ = (sa.UniqueConstraint("event_id", "registration_id", name="uq_referral_rewards_winner"),)


class Wallets(AbstractSQLModel):
    """A person's credit with one club: the sum of their entries, kept here
    in the same transaction as each entry."""

    __tablename__ = "wallets"

    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    club_id = Column(Integer, ForeignKey("clubs.id", ondelete="CASCADE"), primary_key=True)
    balance_paise = Column(Integer, nullable=False, default=0, server_default="0")
    #: 12 months after the latest credit; what is left then expires.
    expires_at = Column(TZAwareDateTime(timezone=True), nullable=True)
    updated_at = Column(TZAwareDateTime(timezone=True), nullable=False, server_default=NOW, default=sa.func.now())

    __table_args__ = (
        sa.Index("ix_wallets_expiring", "expires_at", postgresql_where=sa.text("balance_paise > 0")),
    )


class WalletEntries(AbstractSQLModel):
    __tablename__ = "wallet_entries"

    id = Column(UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()"), default=uuid.uuid4)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    club_id = Column(Integer, ForeignKey("clubs.id", ondelete="CASCADE"), nullable=False)
    kind = Column(String(10), nullable=False)
    amount_paise = Column(Integer, nullable=False)
    referral_id = Column(UUID(as_uuid=True), ForeignKey("referrals.id", ondelete="SET NULL"), nullable=True)
    registration_id = Column(UUID(as_uuid=True), ForeignKey("event_registrations_link.id", ondelete="SET NULL"), nullable=True)
    event_id = Column(Integer, ForeignKey("events.id", ondelete="SET NULL"), nullable=True)
    expires_at = Column(TZAwareDateTime(timezone=True), nullable=True)
    created_at = Column(TZAwareDateTime(timezone=True), nullable=False, server_default=NOW, default=sa.func.now())

    __table_args__ = (
        sa.CheckConstraint(f"kind IN ({', '.join(repr(k) for k in KINDS)})", name="ck_wallet_entries_kind"),
        sa.Index("ix_wallet_entries_user", "user_id", "created_at"),
        # A registration's spend, and its return, once each.
        sa.Index("uq_wallet_entries_spent", "registration_id", unique=True, postgresql_where=sa.text("kind = 'spent'")),
        sa.Index("uq_wallet_entries_returned", "registration_id", unique=True, postgresql_where=sa.text("kind = 'returned'")),
    )
