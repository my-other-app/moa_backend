"""An event's questions and answers (batch 5, item 4): an ordered list the
club writes, the public reads (the website's FAQ tab, the app)."""
import sqlalchemy as sa
from sqlalchemy import Column, ForeignKey, Integer, String, Text

from app.core.utils.db_fields import TZAwareDateTime
from app.db.base import AbstractSQLModel


class EventFaqs(AbstractSQLModel):
    __tablename__ = "event_faqs"

    id = Column(Integer, primary_key=True, autoincrement=True)
    event_id = Column(Integer, ForeignKey("events.id", ondelete="CASCADE"), nullable=False)
    position = Column(Integer, nullable=False)
    question = Column(String(300), nullable=False)
    answer = Column(Text, nullable=False)
    created_at = Column(TZAwareDateTime(timezone=True), nullable=False, server_default=sa.text("now()"))
    updated_at = Column(TZAwareDateTime(timezone=True), nullable=False, server_default=sa.text("now()"))

    __table_args__ = (
        # The event's list in order: the only way it is read.
        sa.Index("ix_event_faqs_event_position", "event_id", "position", "id"),
    )
