"""Registration requests: "Confirm each registration" (docs/APPROVALS.md).

When a club turns on `events.requires_approval`, the public form makes a
request instead of a registration. A request holds no place: places are taken
only when the club confirms it (a free ticket: registered then) or when the
person pays inside the hold a confirmation gives them (a paid ticket: an offer
in the waiting-list machinery, app/api/ticketing/waitlist.py).

Requests live in their own table, never in `event_registrations_link`, so
everything that reads registrations -- the door, certificates, journeys,
exports, the counts and the ledger -- never sees one until it is confirmed.

A request's life (`status`), forward only but for the club's reopen:

    pending ──confirm──> approved ──(paid: hold runs out)──> lapsed
       │                    │
       ├──decline──> declined          (reopen: declined or lapsed -> pending)
       ├──withdraw─> withdrawn         (approved and unpaid may withdraw too)
       └──registered another way, or the event over, deleted or cancelled──> closed
                                        (pending, or approved and unpaid; `closed_reason` says which)
"""
import uuid

import sqlalchemy as sa
from app.core.utils import answer_search
from sqlalchemy import Boolean, CheckConstraint, Column, ForeignKey, Integer, Numeric, String
from sqlalchemy.dialects.postgresql import JSONB, UUID

from app.core.utils.db_fields import TZAwareDateTime
from app.db.base import AbstractSQLModel
from app.db.mixins import TimestampsMixin

PENDING, APPROVED, DECLINED, WITHDRAWN, LAPSED, CLOSED = "pending", "approved", "declined", "withdrawn", "lapsed", "closed"
STATUSES = (PENDING, APPROVED, DECLINED, WITHDRAWN, LAPSED, CLOSED)
#: Why a request is `closed`: the person got a ticket another way (the desk,
#: an import, the form once the setting was off), or the event ended, was
#: deleted or was called off.
REGISTERED_DIRECTLY, EVENT_ENDED, EVENT_DELETED, EVENT_CANCELLED = (
    "registered_directly", "event_ended", "event_deleted", "event_cancelled",
)
CLOSED_REASONS = (REGISTERED_DIRECTLY, EVENT_ENDED, EVENT_DELETED, EVENT_CANCELLED)
#: A person has at most one of these per event (address and account).
OPEN = (PENDING, APPROVED)
#: The statuses the club may put back in the queue.
REOPENABLE = (DECLINED, LAPSED)

_OPEN_SQL = "status IN ('pending', 'approved')"


class RegistrationRequests(AbstractSQLModel, TimestampsMixin):
    """Someone who filled an approval event's form: waiting for the club."""

    __tablename__ = "registration_requests"

    id = Column(UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()"), default=uuid.uuid4)
    event_id = Column(Integer, ForeignKey("events.id", ondelete="CASCADE"), nullable=False)
    #: The account, or the guest made at submission (as a registration makes one).
    user_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    full_name = Column(String(100), nullable=False)
    # As wide as the registration's own columns: a confirmed request is one.
    email = Column(String(100), nullable=False)
    phone = Column(String(15), nullable=True)
    ticket_type_id = Column(Integer, ForeignKey("ticket_types.id", ondelete="SET NULL"), nullable=True)
    #: As typed (normalised); checked again when the club confirms.
    discount_code = Column(String(40), nullable=True)
    #: The form's answers (`additional_details`), checked at submission.
    answers = Column(JSONB, nullable=True)
    whatsapp_opt_in = Column(Boolean, nullable=False, default=False, server_default=sa.false())
    #: "Get updates from <club> on WhatsApp", ticked: kept on confirmation.
    club_updates_whatsapp = Column(Boolean, nullable=False, default=False, server_default=sa.false())
    #: The club's tracking link the page carried; credited on confirmation.
    tracking_link_id = Column(UUID(as_uuid=True), ForeignKey("tracking_links.id", ondelete="SET NULL"), nullable=True)
    #: UTM tags when no tracking link matched (E3); copied to the registration.
    utm = Column(sa.JSON, nullable=True)
    status = Column(String(12), nullable=False, default=PENDING, server_default=PENDING)
    #: The guest's status link's secret (url-safe).
    token = Column(String(64), nullable=False)
    #: The queue's order is (submitted_at, id).
    submitted_at = Column(TZAwareDateTime(timezone=True), nullable=False, server_default=sa.text("now()"))
    decided_at = Column(TZAwareDateTime(timezone=True), nullable=True)
    decided_by_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    #: Who decided, as the dashboard names them (a team member's own name).
    decided_by_name = Column(String(120), nullable=True)
    decline_note = Column(String(300), nullable=True)
    #: What a confirmed paid ticket costs, as confirmed (its code taken off).
    amount = Column(Numeric(10, 2), nullable=True)
    #: The registration, once there is one (free: at confirmation; paid: at the claim).
    registration_id = Column(
        UUID(as_uuid=True), ForeignKey("event_registrations_link.id", ondelete="SET NULL"), nullable=True
    )
    #: A paid confirmation's hold: an offer in the waiting-list machinery.
    waitlist_entry_id = Column(UUID(as_uuid=True), ForeignKey("waitlist_entries.id", ondelete="SET NULL"), nullable=True)
    #: When the "request received" email last went again, for a form sent twice.
    resent_at = Column(TZAwareDateTime(timezone=True), nullable=True)
    #: Why it is `closed` (CLOSED_REASONS); null for any other status.
    closed_reason = Column(String(24), nullable=True)
    #: Decide, then send (Events.hold_review_outcomes): the club's decision
    #: on a pending request, not yet sent -- "approve", "decline" (told) or
    #: "decline_quiet" (not told) -- with its note, when and by whom. The
    #: request stays pending until send_outcomes carries it out.
    decision = Column(String(16), nullable=True)
    decision_note = Column(String(300), nullable=True)
    decision_at = Column(TZAwareDateTime(timezone=True), nullable=True)
    decision_by_name = Column(String(120), nullable=True)
    #: The club team's private note on the request (E2, G71): never shown to
    #: the guest, nor sent; each change is in the audit log.
    team_note = Column(String(1000), nullable=True)
    team_note_at = Column(TZAwareDateTime(timezone=True), nullable=True)
    team_note_by_name = Column(String(120), nullable=True)

    __table_args__ = (
        # The queue, its pages and its counts: an event's requests by status, oldest first.
        sa.Index("ix_registration_requests_queue", "event_id", "status", "submitted_at", "id"),
        # One open request per person per event: by address, and by account.
        sa.Index(
            "uq_registration_requests_open_email", "event_id", sa.func.lower(sa.func.btrim(email)),
            unique=True, postgresql_where=sa.text(_OPEN_SQL),
        ),
        sa.Index(
            "uq_registration_requests_open_user", "event_id", "user_id",
            unique=True, postgresql_where=sa.text(f"{_OPEN_SQL} AND user_id IS NOT NULL"),
        ),
        sa.Index("uq_registration_requests_token", "token", unique=True),
        # A person's own requests (GET /registration-requests/mine), newest first.
        sa.Index("ix_registration_requests_user", "user_id", "submitted_at", postgresql_where=sa.text("user_id IS NOT NULL")),
        # The holds a confirmation gave: the claim finds its request, the expiry the ones run out.
        sa.Index(
            "ix_registration_requests_hold", "waitlist_entry_id",
            postgresql_where=sa.text("waitlist_entry_id IS NOT NULL"),
        ),
        # The queue itself, the requests still waiting, in order: the club's
        # pending page walks it with no sort, and the sweep that closes them
        # once an event is over finds the events by it (a loose index scan:
        # a step per event, however many requests each has decided).
        sa.Index(
            "ix_registration_requests_pending", "event_id", "submitted_at", "id",
            postgresql_where=sa.text("status = 'pending'"),
        ),
        # The request a registration came from: the registration's own
        # deletion (the foreign key's SET NULL) and the figures that tell a
        # confirmed registration from one added directly read it.
        sa.Index(
            "ix_registration_requests_registration", "registration_id",
            postgresql_where=sa.text("registration_id IS NOT NULL"),
        ),
        # The Review list sorted by name or by email (case ignored) within a
        # status tab: walked in order from the cursor, with no sort of the event's requests.
        sa.Index("ix_registration_requests_event_name", "event_id", "status", sa.func.lower(full_name), "id"),
        sa.Index("ix_registration_requests_event_email", "event_id", "status", sa.func.lower(email), "id"),
        # Search by name, email, phone or answer (app/core/utils/answer_search.py).
        sa.Index(
            "ix_registration_requests_search_trgm", sa.text(f"({answer_search.REQUESTS_SQL}) gin_trgm_ops"),
            postgresql_using="gin",
        ),
        # The outcomes not sent yet: the Review list's count and the send.
        sa.Index(
            "ix_registration_requests_unsent", "event_id", "submitted_at", "id",
            postgresql_where=sa.text("status = 'pending' AND decision IS NOT NULL"),
        ),
        CheckConstraint(
            "decision IS NULL OR decision IN ('approve', 'decline', 'decline_quiet')",
            name="ck_registration_requests_decision",
        ),
        CheckConstraint(
            "status IN ('pending', 'approved', 'declined', 'withdrawn', 'lapsed', 'closed')",
            name="ck_registration_requests_status",
        ),
        CheckConstraint(
            "closed_reason IS NULL OR closed_reason IN "
            "('registered_directly', 'event_ended', 'event_deleted', 'event_cancelled')",
            name="ck_registration_requests_closed_reason",
        ),
    )
