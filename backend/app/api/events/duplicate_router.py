from datetime import datetime
from typing import Optional

from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.api.deliveries import service as deliveries
from app.api.events.duplicate import duplicate_event
from app.api.events.models import MAX_EVENT_HOURS
from app.api.events.service import check_duration
from app.api.subscriptions import gates
from app.core.auth.dependencies import ClubAuth
from app.db.core import SessionDep

router = APIRouter(prefix="/events/{event_id}")


class DuplicateBody(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    event_datetime: datetime
    duration: Optional[float] = Field(default=None, gt=0, le=MAX_EVENT_HOURS)
    # The parts of the setup that are a judgement call, rather than always wanted.
    copy_doors: bool = False
    copy_team: bool = False
    copy_agenda: bool = False
    copy_merch: bool = True


class Duplicated(BaseModel):
    id: int
    slug: str
    name: str
    copied: dict
    #: What the club's plan kept off the copy, by flag or limit key: "merch"
    #: (the store switched on, and the store items offered), "swag" (the
    #: handouts switched on, and the handout items), "merch_items_per_event"
    #: (items past the cap), "badges" (the ID card designs), "report" (the
    #: report's recipients). Always present; empty when everything came across.
    #: `copied` counts "merch" (handout items) and "store" (store offers) apart.
    skipped: list[str] = Field(default_factory=list)


@router.post("/duplicate", summary="A new event from this one's setup", status_code=201)
async def duplicate(session: SessionDep, user: ClubAuth, event_id: int, body: DuplicateBody) -> Duplicated:
    """Settings, fields, designs, the email journey, the merchandise and the
    organisers come across; doors, team and agenda when asked; the venue, the
    guest list and every record of the day stay behind. The copy starts as a draft.

    The copy is a new event: it gets only what the club's plan allows, and
    `skipped` says what was left behind."""
    source = await deliveries.event_for_club(session, user, event_id)
    # A copy of an event saved before the length limit needs a length within it.
    check_duration(body.duration or source.duration)
    # A new event: this month's count, and paid tickets when the copy is paid.
    await gates.check_event_create(session, source.club_id, has_fee=bool(source.has_fee), actor=user)
    # The copy's places, within the free plan's (a copy without a limit is checked after it is made).
    places = await gates.check_event_size(session, source.club_id, source.max_participants, actor=user)
    allowed = await gates.duplicate_allowances(session, source.club_id, actor=user)
    copied = await duplicate_event(
        session, source, user, name=body.name, event_datetime=body.event_datetime, duration=body.duration,
        copy_doors=body.copy_doors, copy_team=body.copy_team, copy_agenda=body.copy_agenda, copy_merch=body.copy_merch,
        allowed=allowed,
    )
    # Its ticket types, set up as the source's (app/api/ticketing): as many as the plan allows.
    from app.api.ticketing import types as ticket_types

    cap = await gates.cap(session, source.club_id, "ticket_types_per_event", actor=user)
    n = await ticket_types.copy_from(session, source, copied["id"], allow_more=cap is None or cap > 1)
    copied["copied"]["ticket_types"] = n
    if places != source.max_participants:
        from app.api.events.models import Events

        copy = await session.get(Events, copied["id"])
        copy.max_participants = places
        await session.commit()
    return Duplicated(**copied)
