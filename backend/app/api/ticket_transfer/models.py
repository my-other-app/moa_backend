"""A ticket handed by its holder to someone else (batch 14, owner decision
10 Dec; app/api/ticket_transfer/service.py).

One row per attempt: pending until the recipient accepts by the emailed
link, the sender cancels, or it expires (72 h, or the event's transfer
cutoff, whichever is first). An accepted row is the record of the move: who
held the ticket before (name, email, phone, account, ticket code and
answers) and who holds it now.
"""
import uuid

import sqlalchemy as sa
from sqlalchemy import Column, ForeignKey, Integer, String
from sqlalchemy.dialects.postgresql import JSONB, UUID

from app.core.utils.db_fields import TZAwareDateTime
from app.db.base import AbstractSQLModel

PENDING, ACCEPTED, CANCELLED, EXPIRED = "pending", "accepted", "cancelled", "expired"


class TicketTransfers(AbstractSQLModel):
    __tablename__ = "ticket_transfers"

    id = Column(UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()"), default=uuid.uuid4)
    registration_id = Column(UUID(as_uuid=True), ForeignKey("event_registrations_link.id", ondelete="CASCADE", name="fk_ticket_transfers_registration"), nullable=False)
    event_id = Column(Integer, ForeignKey("events.id", ondelete="CASCADE", name="fk_ticket_transfers_event"), nullable=False)
    status = Column(String(12), nullable=False, default=PENDING, server_default=PENDING)
    #: The link's secret part: a cancelled or expired transfer's link dies with it.
    nonce = Column(String(32), nullable=False)
    #: The sender's own key for the request, so a retried start makes one transfer.
    client_ref = Column(String(64), nullable=True)
    #: How it was started: "account" (signed in) or "link" (the ticket's own link).
    started_via = Column(String(12), nullable=False, default="account", server_default="account")

    # The holder when it was started.
    from_user_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL", name="fk_ticket_transfers_from_user"), nullable=True)
    from_name = Column(String(100), nullable=False)
    from_email = Column(String(100), nullable=False)
    from_phone = Column(String(15), nullable=True)
    from_ticket_id = Column(String(60), nullable=False)
    #: The old holder's answers, kept when the new holder answers afresh.
    from_answers = Column(JSONB, nullable=True)

    to_email = Column(String(100), nullable=False)
    to_name = Column(String(100), nullable=True)
    #: Set on accept.
    to_user_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL", name="fk_ticket_transfers_to_user"), nullable=True)
    to_ticket_id = Column(String(60), nullable=True)

    created_at = Column(TZAwareDateTime(timezone=True), nullable=False, server_default=sa.text("now()"))
    expires_at = Column(TZAwareDateTime(timezone=True), nullable=False)
    decided_at = Column(TZAwareDateTime(timezone=True), nullable=True)

    __table_args__ = (
        # One open transfer per ticket, and a ticket moves once.
        sa.Index("uq_ticket_transfers_pending", "registration_id", unique=True, postgresql_where=sa.text("status = 'pending'")),
        sa.Index("uq_ticket_transfers_accepted", "registration_id", unique=True, postgresql_where=sa.text("status = 'accepted'")),
        sa.Index("ix_ticket_transfers_event", "event_id", "created_at"),
        sa.Index("ix_ticket_transfers_registration", "registration_id", "created_at"),
    )
