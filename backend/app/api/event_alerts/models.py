"""Email alerts about new events (batch 5, items 8 and 10).

One row per address and what it asked for:
- kind "search": "email me new events like this", the events list's filters
  (`filters`); a digest at most once a day with what was published since
  the last one;
- kind "club_next": "tell me about the next one" (a closed event's page) or
  "tell me the new date" (a cancelled one: `source_event_id`): one mail
  when the club publishes its next event, then the alert ends.

Double opt-in: an alert starts unconfirmed (`confirmed_at` null) unless a
signed-in account with a verified address asked for itself; the mail's link
confirms it. Unconfirmed rows are deleted after CONFIRM_DAYS. Every mail
carries a signed unsubscribe link (one-click too). An ended alert keeps its
row (`ended_at`, `end_reason`: unsubscribed | sent | removed) so a repeat
of the same filters makes a fresh one.
"""
import uuid

import sqlalchemy as sa
from sqlalchemy import Column, ForeignKey, Integer, String
from sqlalchemy.dialects.postgresql import JSONB, UUID

from app.core.utils.db_fields import TZAwareDateTime
from app.db.base import AbstractSQLModel


class EventAlerts(AbstractSQLModel):
    __tablename__ = "event_alerts"

    id = Column(UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()"), default=uuid.uuid4)
    kind = Column(String(12), nullable=False)
    email = Column(String(254), nullable=False)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    filters = Column(JSONB, nullable=False, server_default=sa.text("'{}'::jsonb"))
    #: sha256 of the kind and its canonical filters (or club): one live alert per address and key.
    filters_key = Column(String(64), nullable=False)
    label = Column(String(120), nullable=True)
    club_id = Column(Integer, ForeignKey("clubs.id", ondelete="CASCADE"), nullable=True)
    source_event_id = Column(Integer, ForeignKey("events.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(TZAwareDateTime(timezone=True), nullable=False, server_default=sa.text("now()"))
    confirm_sent_at = Column(TZAwareDateTime(timezone=True), nullable=True)
    confirmed_at = Column(TZAwareDateTime(timezone=True), nullable=True)
    #: When the digest sweep looks at it next (null until confirmed, and once ended).
    next_run_at = Column(TZAwareDateTime(timezone=True), nullable=True)
    #: Events made after this are new to it: the confirmation, then each mail's newest.
    watermark = Column(TZAwareDateTime(timezone=True), nullable=True)
    last_sent_at = Column(TZAwareDateTime(timezone=True), nullable=True)
    sent_count = Column(Integer, nullable=False, server_default="0")
    ended_at = Column(TZAwareDateTime(timezone=True), nullable=True)
    end_reason = Column(String(16), nullable=True)

    __table_args__ = (
        sa.CheckConstraint("kind IN ('search', 'club_next')", name="ck_event_alerts_kind"),
        # One live alert per address and filters; its prefix is the address's live alerts (the cap per address).
        sa.Index("uq_event_alerts_live", "email", "filters_key", unique=True, postgresql_where=sa.text("ended_at IS NULL")),
        # The sweep: what is due, oldest first.
        sa.Index("ix_event_alerts_due", "next_run_at", "id", postgresql_where=sa.text("ended_at IS NULL AND next_run_at IS NOT NULL")),
        # Unconfirmed ones past their time, deleted by the sweep.
        sa.Index("ix_event_alerts_unconfirmed", "created_at", postgresql_where=sa.text("confirmed_at IS NULL AND ended_at IS NULL")),
        # My alerts (signed in), newest first, a keyset page at a time.
        sa.Index("ix_event_alerts_user", "user_id", "created_at", "id", postgresql_where=sa.text("user_id IS NOT NULL AND ended_at IS NULL")),
    )
