from datetime import datetime
from typing import Literal, Optional
from uuid import UUID

from pydantic import BaseModel, Field


class DeliveryBrief(BaseModel):
    """One channel's state for one guest, as the attendee list shows it."""

    channel: str
    status: str
    error: Optional[str] = None
    outcome: Optional[str] = None
    reason: Optional[str] = None
    attempts: int = 0
    sent_at: Optional[datetime] = None
    # A WhatsApp send's number: "club" (the club's own) or "platform"; and,
    # from the platform's when the club wanted its own, why (Meta's code or ours).
    via: Optional[str] = None
    fallback_code: Optional[str] = None
    fallback_reason: Optional[str] = None


#: How a send reaches guests: email alone, WhatsApp (email for whoever it can't reach), or both.
ChannelMode = Literal["email", "whatsapp", "both"]


class SendTicketsRequest(BaseModel):
    # unsent: everyone not yet reached; failed: retry what failed or was
    # skipped; all: everyone again, delivered or not.
    only: Literal["unsent", "failed", "all"] = "unsent"
    registration_ids: Optional[list[UUID]] = Field(default=None, max_length=5000)
    # Unset: the event's choice for this kind (GET .../delivery-channels).
    channels: Optional[ChannelMode] = None


class SendOneRequest(BaseModel):
    """One guest's ticket or certificate again. The body is optional."""

    channels: Optional[ChannelMode] = None


class DeliveryChannels(BaseModel):
    """Per event: how each automatic send reaches guests. "both" by default."""

    ticket: ChannelMode = "both"
    reminder: ChannelMode = "both"
    certificate: ChannelMode = "both"


class DeliveryChannelsState(DeliveryChannels):
    # Whether WhatsApp can send at all for this event's club (the platform's
    # number, or the club's own); when not, why. Every choice still saves.
    whatsapp_available: bool
    whatsapp_note: Optional[str] = None


class SendResponse(BaseModel):
    queued: int
    already_sent: int
    # Guests whose ticket is revoked are not sent anything.
    revoked: int
    channels: list[str]


class RevokeRequest(BaseModel):
    reason: Optional[str] = Field(default=None, max_length=300)


class TicketState(BaseModel):
    registration_id: UUID
    ticket_id: str
    revoked_at: Optional[datetime]


class ChannelSummary(BaseModel):
    channel: str
    sent: int
    failed: int
    skipped: int
    pending: int
    # Registrations with no row on this channel at all.
    unsent: int


class DeliverySummary(BaseModel):
    kind: str
    registrations: int
    revoked: int
    channels: list[ChannelSummary]
    # Which channels have a provider behind them; one without sends nothing and says so.
    providers: list[dict] = []


class DeliveryLogRow(BaseModel):
    id: UUID
    registration_id: UUID
    ticket_id: str
    name: str
    address: Optional[str]
    kind: str
    # A message's subject; nothing for a ticket or certificate.
    what: Optional[str] = None
    channel: str
    status: str
    outcome: Optional[str]
    reason: Optional[str]
    attempts: int
    sent_at: Optional[datetime]
    outcome_at: Optional[datetime]
    # As DeliveryBrief: which number a WhatsApp send went from, and why it fell back.
    via: Optional[str] = None
    fallback_code: Optional[str] = None
    fallback_reason: Optional[str] = None
    #: Batch 25: the guest read an in-app line about this event written at or
    #: after this send (true), has one unread (false); null: none (not on the
    #: app, or nothing reached the app with it).
    read_in_app: Optional[bool] = None


class DeliveryTally(BaseModel):
    sent: int
    delivered: int
    awaiting: int
    bounced: int
    complained: int
    failed: int
    skipped: int
    pending: int


class DeliveryLog(BaseModel):
    items: list[DeliveryLogRow]
    total: int
    page: int
    page_size: int
    tally: DeliveryTally
    #: The cursor for the next page: send it back as `after` (no deep OFFSET).
    next_after: Optional[str] = None
