"""The shapes of registration requests' routes (docs/APPROVALS.md)."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Optional
from uuid import UUID

from pydantic import EmailStr, Field, model_validator

from app.api.auth.schemas import Token
from app.core.response.base_model import CustomBaseModel


class ApprovalBrief(CustomBaseModel):
    id: UUID
    status: str
    submitted_at: datetime
    #: The status link's secret. Null when the form was sent again by someone
    #: who could not show the request is theirs: the link goes to the
    #: request's own address by email instead.
    token: Optional[str] = None
    status_url: Optional[str] = None


class RegistrationApprovalResponse(CustomBaseModel):
    """POST /events/registration/{event}/register on an event that confirms
    each registration: a request, not a registration."""

    approval: ApprovalBrief
    event_registration_id: None = None
    event_id: int
    event_name: str
    #: A session for the guest the request made (the public form), as a registration hands one out.
    auth_token: Optional[Token] = None


class RequestEventClub(CustomBaseModel):
    name: str
    slug: str


class RequestEvent(CustomBaseModel):
    id: int
    slug: Optional[str] = None
    name: Optional[str] = None
    event_datetime: Optional[datetime] = None
    poster: Optional[str] = None
    club: Optional[RequestEventClub] = None


class RequestPay(CustomBaseModel):
    amount: float
    pay_by: datetime
    claim_token: str
    claim_url: Optional[str] = None


class RequestPublic(CustomBaseModel):
    id: UUID
    status: str
    event: RequestEvent
    ticket_type: Optional[dict[str, Any]] = None
    full_name: str
    submitted_at: datetime
    decided_at: Optional[datetime] = None
    decline_note: Optional[str] = None
    #: Why it is `closed`: registered_directly, event_ended, event_deleted or event_cancelled.
    closed_reason: Optional[str] = None
    ticket_id: Optional[str] = None
    pay: Optional[RequestPay] = None
    token: Optional[str] = None
    status_url: Optional[str] = None
    #: While the club asks them for answers they're missing:
    #: {"count", "url", "deadline"}; null otherwise (app/api/missing_answers).
    answers_needed: Optional[dict[str, Any]] = None
    #: Batch 23: the page where a pending request's answers are changed; null
    #: once decided or when the form asks nothing.
    answers_url: Optional[str] = None


class RequestAnswersIn(CustomBaseModel):
    answers: dict[str, Any] = {}


class RequestAnswers(CustomBaseModel):
    request_id: UUID
    status: str
    editable: bool
    #: Why not: not_pending, decided, no_questions, event_closed.
    reason: Optional[str] = None
    event: Optional[dict[str, Any]] = None
    questions: list[Any] = []
    answers: dict[str, Any] = {}
    status_url: Optional[str] = None


class RequestsMine(CustomBaseModel):
    items: list[RequestPublic]


class RequestClubItem(CustomBaseModel):
    id: UUID
    status: str
    full_name: str
    email: str
    phone: Optional[str] = None
    ticket_type: Optional[dict[str, Any]] = None
    answers: dict[str, Any] = Field(default_factory=dict)
    submitted_at: datetime
    decided_at: Optional[datetime] = None
    decided_by: Optional[dict[str, Any]] = None
    decline_note: Optional[str] = None
    registration_id: Optional[UUID] = None
    #: Why it is `closed`: registered_directly, event_ended, event_deleted or event_cancelled.
    closed_reason: Optional[str] = None
    pay_by: Optional[datetime] = None
    #: A confirmed paid ticket's price, as confirmed (its code taken off).
    amount: Optional[float] = None
    discount_code: Optional[str] = None
    whatsapp_opt_in: bool = False
    #: The required questions they haven't validly answered, keys in form
    #: order; [] when none (app/api/missing_answers).
    missing_answers: list[str] = Field(default_factory=list)
    #: Decide-then-send: the decision kept on a pending request, not sent yet
    #: (approve, decline or decline_quiet), and its note.
    decision: Optional[str] = None
    decision_note: Optional[str] = None
    #: Where they came from, one line (E3; app/api/links/source.py).
    source: Optional[str] = None
    #: The team's private note (E2): never shown to the guest.
    team_note: Optional[str] = None
    team_note_at: Optional[datetime] = None
    team_note_by_name: Optional[str] = None


class RequestCounts(CustomBaseModel):
    pending: int = 0
    approved: int = 0
    declined: int = 0
    withdrawn: int = 0
    lapsed: int = 0
    closed: int = 0
    total: int = 0
    #: Pending requests with a decision kept, not sent yet.
    unsent: int = 0
    #: `unsent` by the decision kept (E1): approve, decline (told) and
    #: decline_quiet (not told). There is no "waitlist" decision: an approve
    #: on a full ticket type holds a place when it is sent.
    unsent_by_outcome: dict[str, int] = {"confirmed": 0, "declined": 0, "declined_quietly": 0}


class RequestsPage(CustomBaseModel):
    items: list[RequestClubItem]
    next: Optional[str] = None
    counts: RequestCounts
    #: Null: no cap.
    places_left: Optional[int] = None
    #: The event's decide-then-send switch.
    hold_outcomes: bool = False


class TeamNoteIn(CustomBaseModel):
    """The team's private note; empty or null clears it."""
    note: Optional[str] = Field(None, max_length=1000)


class RequestCorrectionIn(CustomBaseModel):
    """The organiser's correction of a request: given fields only. Answers
    merge into theirs, by question key."""

    full_name: Optional[str] = Field(None, min_length=1, max_length=100)
    email: Optional[EmailStr] = None
    phone: Optional[str] = Field(None, max_length=15)
    answers: Optional[dict[str, Any]] = None


class ApproveIn(CustomBaseModel):
    """`ids` (at most 500), or `all_pending` with a `limit` (oldest first)."""

    ids: Optional[list[UUID]] = Field(None, max_length=500)
    all_pending: bool = False
    limit: int = Field(500, ge=1, le=500)

    @model_validator(mode="after")
    def _one_of(self):
        if not self.all_pending and not self.ids:
            raise ValueError("Send the requests' ids, or all_pending.")
        return self


class ApprovedRow(CustomBaseModel):
    id: UUID
    registration_id: Optional[UUID] = None
    pay_by: Optional[datetime] = None


class SkippedRow(CustomBaseModel):
    id: UUID
    reason: str


class ApproveOut(CustomBaseModel):
    approved: list[ApprovedRow]
    skipped: list[SkippedRow]
    places_left: Optional[int] = None
    #: Decide-then-send: the requests whose confirmation was kept, not sent.
    held: list[UUID] = Field(default_factory=list)


class DeclineIn(CustomBaseModel):
    """`ids` (at most 500), or `all_pending` with a `limit` (oldest first)."""

    ids: Optional[list[UUID]] = Field(None, max_length=500)
    all_pending: bool = False
    limit: int = Field(500, ge=1, le=500)
    notify: bool = True
    note: Optional[str] = Field(None, max_length=300)

    @model_validator(mode="after")
    def _one_of(self):
        if not self.all_pending and not self.ids:
            raise ValueError("Send the requests' ids, or all_pending.")
        return self


class DeclineOut(CustomBaseModel):
    declined: list[UUID]
    skipped: list[SkippedRow]
    #: Decide-then-send: the requests whose decline was kept, not sent.
    held: list[UUID] = Field(default_factory=list)


class SendOutcomesIn(CustomBaseModel):
    """`ids`: only these; none: every decision kept on the event."""
    ids: Optional[list[UUID]] = Field(None, max_length=500)


class SendOutcomesOut(CustomBaseModel):
    approved: list[ApprovedRow]
    declined: list[UUID]
    skipped: list[SkippedRow]
    places_left: Optional[int] = None
    #: Decisions still kept after this (skipped confirmations keep theirs).
    unsent: int = 0


class UndecideIn(CustomBaseModel):
    ids: list[UUID] = Field(..., min_length=1, max_length=500)


class UndecideOut(CustomBaseModel):
    undecided: list[UUID]
    skipped: list[SkippedRow]


class ReviewSettingsIn(CustomBaseModel):
    hold_outcomes: bool


class ReviewSettingsOut(CustomBaseModel):
    hold_outcomes: bool


class ReopenIn(CustomBaseModel):
    ids: list[UUID] = Field(..., min_length=1, max_length=500)


class ReopenOut(CustomBaseModel):
    reopened: list[UUID]
    skipped: list[SkippedRow]


class RequestStats(CustomBaseModel):
    """The event's requests, as its overview's funnel reads them
    (`GET /events/{id}/summary` → `requests`)."""

    enabled: bool = False
    total: int = 0
    pending: int = 0
    approved: int = 0
    declined: int = 0
    withdrawn: int = 0
    lapsed: int = 0
    closed: int = 0
    approved_paid: int = 0
    approved_awaiting_payment: int = 0
    awaiting_payment_amount: float = 0.0
    earliest_hold_expires_at: Optional[datetime] = None
    checked_in: int = 0
    oldest_pending_at: Optional[datetime] = None
    avg_decision_hours: Optional[float] = None
    #: Registrations that came from no request (the desk, an import, before
    #: the switch): those that did and these are `registered`.
    added_directly: int = 0


class PlacesFigures(CustomBaseModel):
    """The event's places as the ticket picker counts them: holds count,
    pending requests don't. `capacity`/`left` null: no cap."""

    capacity: Optional[int] = None
    taken: int = 0
    held: int = 0
    left: Optional[int] = None
