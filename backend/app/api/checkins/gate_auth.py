"""Who is at the door.

Three ways in: the club that runs the event, or one co-hosting it
(everything; app/api/cohosts), an approved
volunteer signed into their account (their switches), or a phone opened on
a door's gate link (that door's switches, with the door as the name on
every admission).
"""
import logging
from dataclasses import dataclass
from typing import Annotated, Optional

from fastapi import BackgroundTasks, Depends, Request
from sqlalchemy import or_, select
from sqlalchemy.orm import joinedload

from app.api.checkins import doors as doors_mod
from app.api.checkins.models import Doors
from app.api.events.access import is_admin_user
from app.api.events.models import Events
from app.api.events.volunteer.models import Volunteer
from app.api.users.models import Users, UserTypes
from app.core.auth.dependencies import check_user_type
from app.db.core import SessionDep
from app.response import CustomHTTPException

GATE_KEY_HEADER = "X-Gate-Key"

logger = logging.getLogger(__name__)

AnyUser = Annotated[Optional[Users], Depends(check_user_type([t.value for t in UserTypes], optional=True))]


@dataclass
class GateActor:
    kind: str  # "user" | "door"
    name: str
    user: Optional[Users] = None
    volunteer: Optional[Volunteer] = None
    door: Optional[Doors] = None
    can_check_in: bool = False
    can_walkup: bool = False
    can_merch: bool = False
    # Access from above volunteer: the club or an admin. Overrides the switches.
    full: bool = False
    # What the console says it understands (X-Gate-Features): "quests" gets
    # the station and swag-desk outcomes (app/api/quests/gate.py).
    features: frozenset = frozenset()
    # Batch 21: who may "Let in again" a guest already in. None: anyone with
    # full access who is a person (the club, a co-host, a platform admin);
    # gate_actor sets False for a club member with the Door role.
    organiser: Optional[bool] = None

    @property
    def may_let_in_again(self) -> bool:
        if self.organiser is not None:
            return self.organiser
        return self.full and self.kind == "user"

    @property
    def user_id(self) -> Optional[int]:
        return self.user.id if self.user is not None else None

    @property
    def permissions(self) -> dict:
        return {"check_in": self.can_check_in or self.full, "walkup": self.can_walkup or self.full, "merch": self.can_merch or self.full, "full": self.full,
                # Batch 21: may "Let in again" a guest already in (organisers only).
                "let_in_again": self.may_let_in_again}


async def load_event(session, event_id: int) -> Events:
    event = await session.scalar(select(Events).options(joinedload(Events.club)).where(Events.id == event_id, Events.is_deleted == False))
    if event is None:
        raise CustomHTTPException(404, message="Event not found")
    return event


async def actor_for(session, event: Events, user: Optional[Users], gate_key: Optional[str], method: str = "GET") -> GateActor:
    if gate_key:
        door = await doors_mod.door_by_key(session, gate_key)
        if door is None or door.event_id != event.id:
            raise CustomHTTPException(403, message="This gate link is no longer valid. Ask the organiser for a new one.", error_code="GATE_LINK_INVALID")
        return GateActor(kind="door", name=door.name, door=door, can_check_in=True, can_walkup=door.link_can_walkup)
    if user is None:
        raise CustomHTTPException(401, message="Sign in, or open the gate link the organiser sent you.")
    if is_admin_user(user):
        # Any event's door, so the admin's role must allow what the request
        # does: looking is VIEW, admitting someone changes the club's records.
        from app.core.auth.permissions import capability_for_method, ensure_can

        ensure_can(user, capability_for_method(method))
        return GateActor(kind="user", name=user.full_name or user.email, user=user, full=True)
    if event.club is not None and event.club.user_id == user.id:
        return GateActor(kind="user", name=user.full_name or user.email, user=user, full=True)
    # A club co-hosting the event runs its door as the host does (app/api/cohosts).
    from app.api.cohosts import access as cohosts

    if cohosts.granted(event.id, user.id):
        return GateActor(kind="user", name=user.full_name or user.email, user=user, full=True)
    # The event's volunteers, and the host's and each co-host's club-wide ones.
    clubs = [event.club_id, *await cohosts.cohost_club_ids(session, event.id)]
    volunteer = await session.scalar(
        select(Volunteer).where(
            Volunteer.user_id == user.id,
            Volunteer.is_deleted == False,
            Volunteer.is_approved == True,
            or_(Volunteer.event_id == event.id, Volunteer.club_id.in_([c for c in clubs if c is not None])),
        ).order_by(Volunteer.event_id.desc().nulls_last())
    )
    if volunteer is None:
        raise CustomHTTPException(403, message="You are not on this event's team.", error_code="NOT_A_VOLUNTEER")
    return GateActor(
        kind="user", name=user.full_name or user.email, user=user, volunteer=volunteer,
        can_check_in=volunteer.can_check_in, can_walkup=volunteer.can_walkup, can_merch=volunteer.can_merch,
    )


def actor_key(actor: GateActor) -> str:
    """Who is asking, for the gate's own limits: the door of a gate link, else the account."""
    if actor.door is not None:
        return f"gate:door:{actor.door.id}"
    return f"gate:user:{actor.user_id}"


async def gate_actor(request: Request, session: SessionDep, event_id: int, user: AnyUser, background: BackgroundTasks) -> GateActor:
    """The key from the X-Gate-Key header only: a key in the query string
    lands in every access log between the phone and here. A gate link or a
    volunteer reads the guests masked (club_access.door): `door_view`."""
    event = await load_event(session, event_id)
    actor = await actor_for(session, event, user, request.headers.get(GATE_KEY_HEADER), request.method)
    from app.api.quests.gate import FEATURES_HEADER, features_of

    actor.features = features_of(request.headers.get(FEATURES_HEADER))
    # Batch 21 (owner, 11 Dec): only an organiser lets a guest in again. A
    # club member with the Door role acts as the club, but is door staff.
    member = getattr(request.state, "club_member", None)
    if member is not None and getattr(member, "role", None) == "door":
        actor.organiser = False
    request.state.gate_event = event
    request.state.gate_actor_key = actor_key(actor)
    request.state.door_view = not actor.full
    # Batch 13 (club F2.x): this phone has the door console open; noted after
    # the response, at most every 30 s per device (checkins/devices.py).
    from app.api.checkins import devices

    note = devices.due(request, event.id, request.state.gate_actor_key)
    if note is not None:
        background.add_task(devices.touch, note, actor.name)
    return actor


GateAuth = Annotated[GateActor, Depends(gate_actor)]
#: For a PDF the console prints: the header too, as everywhere. It also read
#: `?key=`, for consoles deployed before they fetched the PDF with the header
#: and framed the blob (moa_web idcards PrintFrame); a key in a link could
#: record a print from anywhere, and landed in the access logs.
GateFrameAuth = GateAuth
