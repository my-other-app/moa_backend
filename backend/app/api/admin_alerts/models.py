"""What the platform tells its admins: a club applied, a payment failed, a
club's grace ran out.

One row per alert, read or not. Shared by every admin: marking one read marks
it read for the team, the way a shared inbox works -- the point is that
somebody looked, not who.
"""

from datetime import datetime, timezone

from sqlalchemy import JSON, Column, ForeignKey, Index, Integer, PrimaryKeyConstraint, String, Text, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import relationship

from app.core.utils.db_fields import TZAwareDateTime
from app.db.base import AbstractSQLModel


def _now() -> datetime:
    return datetime.now(timezone.utc)


class AdminNotifications(AbstractSQLModel):
    __tablename__ = "admin_notifications"

    id = Column(Integer, primary_key=True, autoincrement=True)
    #: What happened, as a stable machine name (`payment_failed`, ...): see
    #: admin_alerts.service.KINDS.
    kind = Column(String(40), nullable=False)
    title = Column(String(200), nullable=False)
    body = Column(Text, nullable=False, default="", server_default="")

    # Nulled rather than cascaded: an alert outlives what it was about, and
    # "a club we no longer have failed a payment" is still a true line.
    club_id = Column(Integer, ForeignKey("clubs.id", ondelete="SET NULL"), nullable=True)
    subscription_id = Column(
        Integer, ForeignKey("club_subscriptions.id", ondelete="SET NULL"), nullable=True
    )
    #: Whatever the kind carries: the plan, the amount, the failure reason.
    data = Column(JSON, nullable=True)
    #: Set on an alert for one admin only (a question to an owner, batch 4
    #: A): it shows in their own bell and nobody else's, and never in the
    #: shared list. NULL: an alert for the whole team.
    for_admin_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE", name="fk_admin_notifications_for_admin"),
                          nullable=True)

    created_at = Column(
        TZAwareDateTime(timezone=True), nullable=False, default=_now, server_default=text("now()")
    )
    read_at = Column(TZAwareDateTime(timezone=True), nullable=True)

    club = relationship("Clubs", foreign_keys=[club_id])

    __table_args__ = (
        # The bell: unread first, newest first.
        Index("ix_admin_notifications_read_created", "read_at", text("created_at DESC")),
        # The ten-minute duplicate check (admin_alerts.service.notify).
        Index("ix_admin_notifications_dedupe", "kind", "subscription_id", "created_at"),
        # Each admin's own bell looks at the recent window only (migration b3_admin_alert_reads).
        Index("ix_admin_notifications_created", "created_at"),
        # One admin's own addressed alerts (migration b4_owner_asks).
        Index("ix_admin_notifications_for_admin", "for_admin_id", "id", postgresql_where=text("for_admin_id IS NOT NULL")),
    )


class AdminAlertState(AbstractSQLModel):
    """One admin's own bell (G4): everything up to `read_through_id` is read
    for them, and the kinds they muted ("Choose what I get"). The shared
    `read_at` above is untouched: it still says somebody looked."""

    __tablename__ = "admin_alert_state"

    admin_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    read_through_id = Column(Integer, nullable=False, default=0, server_default="0")
    muted_kinds = Column(JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb"))
    updated_at = Column(TZAwareDateTime(timezone=True), nullable=False, default=_now, server_default=text("now()"))


class AdminAlertReads(AbstractSQLModel):
    """One alert one admin read above their watermark. Cleared below it when
    they mark all read, so the table stays a few rows per admin."""

    __tablename__ = "admin_alert_reads"

    admin_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    alert_id = Column(Integer, ForeignKey("admin_notifications.id", ondelete="CASCADE"), nullable=False)
    read_at = Column(TZAwareDateTime(timezone=True), nullable=False, default=_now, server_default=text("now()"))

    __table_args__ = (PrimaryKeyConstraint("admin_id", "alert_id", name="pk_admin_alert_reads"),)
