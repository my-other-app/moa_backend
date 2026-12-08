"""Agreements to an event's guidelines (batch 4): who ticked "I agree", to
which text (its hash), and when. One per registration or request."""
import uuid

import sqlalchemy as sa
from sqlalchemy import Column, ForeignKey, Integer, String
from sqlalchemy.dialects.postgresql import UUID

from app.core.utils.db_fields import TZAwareDateTime
from app.db.base import AbstractSQLModel


class GuidelineAgreements(AbstractSQLModel):
    __tablename__ = "guideline_agreements"

    id = Column(UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()"), default=uuid.uuid4)
    event_id = Column(Integer, ForeignKey("events.id", ondelete="CASCADE"), nullable=False)
    registration_id = Column(UUID(as_uuid=True), ForeignKey("event_registrations_link.id", ondelete="CASCADE"), nullable=True)
    request_id = Column(UUID(as_uuid=True), ForeignKey("registration_requests.id", ondelete="SET NULL"), nullable=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    email = Column(String(100), nullable=False)
    #: sha256 of the guidelines as they read when agreed (first 16 hex).
    guidelines_hash = Column(String(16), nullable=False)
    agreed_at = Column(TZAwareDateTime(timezone=True), nullable=False, server_default=sa.text("now()"))

    __table_args__ = (
        # The event's agreements, newest first (the club's list).
        sa.Index("ix_guideline_agreements_event", "event_id", "agreed_at", "id"),
        sa.Index("uq_guideline_agreements_registration", "registration_id", unique=True,
                 postgresql_where=sa.text("registration_id IS NOT NULL")),
        sa.Index("uq_guideline_agreements_request", "request_id", unique=True,
                 postgresql_where=sa.text("request_id IS NOT NULL")),
    )
