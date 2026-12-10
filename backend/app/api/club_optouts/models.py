"""People who unsubscribed from a club's marketing-style emails (batch 18).

One row per person per club. The person is their email address, kept only as
its SHA-256 (`service.email_hash`): the check at each send hashes the
address it is about to write to, and nothing here can be read back into an
address. Migration b18_club_optouts.
"""
import sqlalchemy as sa
from sqlalchemy import UUID, BigInteger, Column, ForeignKey, Integer, String

from app.core.utils.db_fields import TZAwareDateTime
from app.db.base import AbstractSQLModel


class ClubEmailOptOuts(AbstractSQLModel):
    __tablename__ = "club_email_optouts"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    club_id = Column(Integer, ForeignKey("clubs.id", ondelete="CASCADE", name="fk_club_email_optouts_club"), nullable=False)
    email_hash = Column(String(64), nullable=False)
    #: The event whose email carried the link (the after-event page counts by it).
    event_id = Column(Integer, ForeignKey("events.id", ondelete="SET NULL", name="fk_club_email_optouts_event"), nullable=True)
    #: The message it came from; no foreign key: a message may be deleted with its event.
    message_id = Column(UUID(as_uuid=True), nullable=True)
    #: "link" (the footer's page) or "one_click" (the mail app's own button, RFC 8058).
    source = Column(String(12), nullable=False, default="link", server_default="link")
    created_at = Column(TZAwareDateTime(timezone=True), nullable=False, server_default=sa.text("now()"))

    __table_args__ = (
        sa.Index("uq_club_email_optouts_person", "club_id", "email_hash", unique=True),
        sa.Index("ix_club_email_optouts_event", "event_id", "created_at", postgresql_where=sa.text("event_id IS NOT NULL")),
    )
