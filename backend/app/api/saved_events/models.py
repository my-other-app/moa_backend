"""Events a person saved for later (batch 4): one row per person and event."""
import sqlalchemy as sa
from sqlalchemy import Column, ForeignKey, Integer

from app.core.utils.db_fields import TZAwareDateTime
from app.db.base import AbstractSQLModel


class SavedEvents(AbstractSQLModel):
    __tablename__ = "saved_events"

    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    event_id = Column(Integer, ForeignKey("events.id", ondelete="CASCADE"), primary_key=True)
    saved_at = Column(TZAwareDateTime(timezone=True), nullable=False, server_default=sa.text("now()"))

    __table_args__ = (
        # My saved events, newest first, a keyset page at a time.
        sa.Index("ix_saved_events_user_saved", "user_id", "saved_at", "event_id"),
        # An event's deletion (the foreign key's cascade) and its save count.
        sa.Index("ix_saved_events_event", "event_id"),
    )
