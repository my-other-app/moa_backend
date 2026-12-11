from datetime import datetime, timezone
from sqlalchemy import and_, case, delete, exists, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from app.api.events.volunteer.models import Volunteer
from app.api.users.models import UserProfiles, Users
from app.response import CustomHTTPException
from app.api.events.models import EventRegistrationsLink, Events
from app.api.clubs.models import Clubs
from app.core.notifications.triggers import notify_user_added_as_volunteer


async def _runs_event(session: AsyncSession, event: Events, caller_user_id: int) -> bool:
    """The event's own club, or a club co-hosting it (app/api/cohosts): the
    volunteer routes name the event in a body or a path of their own."""
    from app.api.cohosts import access as cohosts

    if event.club.user_id == caller_user_id or cohosts.granted(event.id, caller_user_id):
        return True
    club_id = await session.scalar(select(Clubs.id).where(Clubs.user_id == caller_user_id, Clubs.is_deleted == False))  # noqa: E712
    return club_id is not None and await cohosts.is_cohost(session, event.id, club_id)


async def _assert_club_owns_target(
    session: AsyncSession,
    caller_user_id: int,
    event_id: int | None,
    club_id: int | None,
) -> None:
    """Raise 403 unless the caller (matched by Users.id, same convention as
    registration/service.py's `event.club.user_id != user_id` checks) actually
    owns the event/club being targeted."""
    if event_id is not None:
        event = await session.scalar(
            select(Events)
            .where(Events.id == event_id, Events.is_deleted == False)
            .options(joinedload(Events.club))
        )
        if not event or not event.club or not await _runs_event(session, event, caller_user_id):
            raise CustomHTTPException(
                403, "You do not have permission to manage volunteers for this event."
            )
    elif club_id is not None:
        club = await session.scalar(
            select(Clubs).where(Clubs.id == club_id, Clubs.is_deleted == False)
        )
        if not club or club.user_id != caller_user_id:
            raise CustomHTTPException(
                403, "You do not have permission to manage volunteers for this club."
            )


async def add_volunteer(
    session: AsyncSession,
    caller_user_id: int,
    email_id: str,
    event_id: int,
    club_id: int,
    full_name: str | None = None,
    phone: str | None = None,
) -> None:
    """Add volunteers to an event."""
    await _assert_club_owns_target(session, caller_user_id, event_id, club_id)

    volunteer_exists = await session.scalar(
        select(
            exists(Volunteer).where(
                Volunteer.email == email_id, Volunteer.event_id == event_id
            )
        )
    )
    if volunteer_exists:
        raise CustomHTTPException(
            status_code=400, message="Volunteer already exists for this event."
        )
    
    # Check if user exists. Any kind of account, a club's own included, as
    # before; ignoring case, and the app account first when there is one.
    from app.api.users import service as user_service
    from app.api.users.models import UserTypes

    user = await session.scalar(
        select(Users)
        .where(user_service.same_email(Users.email, email_id), Users.is_deleted == False)
        .order_by(
            case((Users.user_type == UserTypes.app_user, 0), (Users.user_type == UserTypes.guest, 2), else_=1),
            Users.id.desc(),
        )
        .limit(1)
    )

    if not user:
        if not full_name:
            raise CustomHTTPException(
                status_code=400, message="User not found. Please provide full name to add as guest."
            )
        
        # Create guest user
        user = await user_service.create_user(
            session=session,
            full_name=full_name,
            email=email_id,
            phone=phone,
            provider="email",
            user_type=UserTypes.guest,
        )

    volunteer = Volunteer(
        email=email_id,
        event_id=event_id,
        user_id=user.id,
        club_id=club_id,
        is_approved=True,  # TODO: Change this to manual approval by the requested user.
    )

    session.add(volunteer)
    await session.commit()
    
    # Trigger 5: Send notification to user about being added as volunteer
    if user.id:
        try:
            # Get event and club details for notification
            event = await session.scalar(
                select(Events).where(Events.id == event_id).options(joinedload(Events.club))
            )
            if event and event.club:
                await notify_user_added_as_volunteer(
                    session=session,
                    user_id=user.id,
                    event_id=event_id,
                    event_name=event.name,
                    club_name=event.club.name,
                    # The inbox line shows the club it came from (from_club).
                    club_id=event.club_id,
                )
        except Exception as e:
            import logging
            logging.getLogger(__name__).error(f"Failed to send volunteer notification: {e}")
    
    return None


async def remove_event_volunteer(
    session: AsyncSession, caller_user_id: int, email_id: str, event_id: int
) -> None:
    """Remove volunteers from an event."""
    await _assert_club_owns_target(session, caller_user_id, event_id, None)

    volunteer = select(Volunteer).where(
        Volunteer.email == email_id, Volunteer.event_id == event_id
    )
    volunteer = await session.execute(volunteer)
    volunteer = volunteer.scalars().first()
    if not volunteer:
        raise CustomHTTPException(
            status_code=404, message="Volunteer does not exist for this event."
        )
    volunteer.soft_delete()
    await session.commit()
    return None


async def remove_club_volunteer(
    session: AsyncSession, caller_user_id: int, email_id: str, club_id: int
) -> None:
    """Remove volunteers from a club."""
    await _assert_club_owns_target(session, caller_user_id, None, club_id)

    volunteer = select(Volunteer).where(
        Volunteer.email == email_id, Volunteer.club_id == club_id
    )
    volunteer = await session.execute(volunteer)
    volunteer = volunteer.scalars().first()
    if not volunteer:
        raise CustomHTTPException(
            status_code=404, message="Volunteer does not exist for this club."
        )
    volunteer.soft_delete()
    await session.commit()
    return None


async def list_volunteers(
    session: AsyncSession,
    event_id: int,
    include_club_volunteers=True,
    caller_user_id: int | None = None,
) -> list[dict]:
    """List all volunteers for an event."""
    if caller_user_id is not None and event_id is not None:
        await _assert_club_owns_target(session, caller_user_id, event_id, None)

    if include_club_volunteers:
        result = (
            select(Volunteer, UserProfiles)
            .outerjoin(Clubs, Clubs.id == Volunteer.club_id)
            .outerjoin(Events, Events.club_id == Clubs.id)
            .where(
                or_(
                    Volunteer.event_id == event_id,
                    and_(Events.club_id == Volunteer.club_id, Events.id == event_id),
                ),
                Volunteer.is_deleted == False,  # Filter deleted volunteers
            )
            .outerjoin(UserProfiles, Volunteer.user_id == UserProfiles.user_id)
            .distinct()
        )
    else:
        result = (
            select(Volunteer, UserProfiles)
            .where(
                Volunteer.event_id == event_id,
                Volunteer.is_deleted == False,  # Filter deleted volunteers
            )
            .outerjoin(UserProfiles, Volunteer.user_id == UserProfiles.user_id)
        )
    result = await session.execute(result)
    
    # Return only the fields expected by ListVolunteersResponse schema
    return [
        {
            "email": volunteer.email,
            "is_approved": volunteer.is_approved,
            "confirmed_at": volunteer.confirmed_at,
            "invited_at": volunteer.created_at,
            "user_id": volunteer.user_id,
            "full_name": profile.full_name if profile else None,
            "profile_pic": _photo_link(profile.profile_pic) if profile else None,
        }
        for volunteer, profile in result
    ]


def _photo_link(pic) -> str | None:
    """One link for an uploaded photo. The column reads back as its links by
    size, and the response's `profile_pic` is a string: a volunteer with a
    photo turned the whole list into a 500 -- and the app now lets anyone
    upload one."""
    if isinstance(pic, dict):
        return pic.get("medium") or pic.get("thumbnail") or pic.get("original")
    return pic if isinstance(pic, str) and pic else None


CHECK_IN_OFF = "CHECK_IN_NOT_ALLOWED"


def refuse_without_check_in(volunteer) -> None:
    """403 for a volunteer whose "can check in" switch is off: the gate's rule, on the app's old scanner too."""
    if volunteer is None or not volunteer.can_check_in:
        raise CustomHTTPException(403, "You may not check guests in at this event.", error_code=CHECK_IN_OFF)


async def checkin_user(
    session: AsyncSession, event_id: int, ticker_id: str, volunteer_id: int, background=None
) -> None:
    """Check-in a participant for an event, from the volunteer app.

    Accepts a ticket id (MOA-XXXXX-XXXXX) only: not a registration's id nor
    an admission number, neither of which is a scan code (checkins.service). Goes through the same
    admission as every door, so the check-in is recorded with who did it;
    the app's error codes are kept.
    """
    from app.api.checkins import service as checkins
    from app.api.checkins.gate_auth import GateActor
    from app.api.checkins.models import CheckInVia

    event = await session.scalar(select(Events).where(Events.id == event_id).options(joinedload(Events.club)))
    if event is None:
        raise CustomHTTPException(404, "Event not found", error_code="EVENT_NOT_FOUND")
    volunteer = await session.scalar(select(Volunteer).where(Volunteer.id == volunteer_id))
    refuse_without_check_in(volunteer)
    user = await session.scalar(select(Users).where(Users.id == volunteer.user_id)) if volunteer and volunteer.user_id else None
    # The volunteer's own switch, as at the gate (checkins.gate_auth): it was
    # set on here whatever the club had chosen.
    actor = GateActor(kind="user", name=(user.full_name if user else None) or "Volunteer", user=user, volunteer=volunteer, can_check_in=bool(volunteer.can_check_in))
    result = await checkins.scan(
        session, event, code=ticker_id.strip(), door_label=None, client_ref=None, scanned_at=None, actor=actor, via=CheckInVia.app, background=background
    )
    outcome = result["outcome"]
    if outcome == "CHECKED_IN":
        await _queue_card(session, event, ticker_id.strip(), user)
        return True
    if outcome == "WRONG_EVENT":
        name = (result.get("other_event") or {}).get("name") or "another event"
        raise CustomHTTPException(400, f"Incorrect event: This ticket belongs to '{name}'", error_code="TICKET_WRONG_EVENT")
    if outcome == "ALREADY_CHECKED_IN":
        raise CustomHTTPException(400, "User already checked-in", error_code="TICKET_ALREADY_USED")
    if outcome == "UNPAID":
        raise CustomHTTPException(400, "User has not paid the fee, Please verify the payment details.", error_code="FEE_UNPAID")
    if outcome == "REVOKED":
        raise CustomHTTPException(400, "This ticket was revoked.", error_code="TICKET_REVOKED")
    if outcome == "EVENT_NOT_OPEN":
        raise CustomHTTPException(400, "The door is closed for this event.", error_code="EVENT_NOT_OPEN")
    raise CustomHTTPException(400, "Registration not found", error_code="REGISTRATION_NOT_FOUND")


async def _queue_card(session: AsyncSession, event: Events, ticket_id: str, user) -> None:
    """With "Print the card when a guest is checked in" on, a check-in from
    the volunteer app sends the guest's card to the print stations, as the
    door console does after its scan. It goes to any printer (the app has no
    door). Never fails the check-in: a card that cannot be queued is logged,
    and the help desk can print it from the guest's page."""
    if not getattr(event, "auto_print_badges", False):
        return
    try:
        from app.api.events.models import EventRegistrationsLink
        from app.api.kiosk import print_requests

        reg = await session.scalar(select(EventRegistrationsLink).where(
            EventRegistrationsLink.event_id == event.id, EventRegistrationsLink.ticket_id == ticket_id,
            EventRegistrationsLink.is_deleted == False,  # noqa: E712
        ))
        if reg is None or getattr(reg, "badge_printed_at", None) is not None:
            return
        await print_requests.ask(session, event, reg, source="door", user_id=getattr(user, "id", None), override=False, by_organiser=False)
    except Exception:  # noqa: BLE001 - the check-in already happened; printing is best effort
        import logging

        logging.getLogger(__name__).warning("could not queue the card after an app check-in", exc_info=True)
        await session.rollback()


async def validate_ticket(
    session: AsyncSession, event_id: int, ticket_id: str
) -> dict:
    """
    Validate a ticket without marking attendance.
    Returns ticket details if valid, raises exception if invalid.
    Accepts a ticket id (MOA-XXXXX-XXXXX) only, as the door does.

    The door's own lookup (checkins.service): the code on this event off the
    ticket id's unique index, and only on a miss the same code anywhere, to
    tell a ticket for another event from one that does not exist. It used to
    read, and log, the ticket ids of the event on every miss.
    """
    from app.api.checkins import service as checkins
    from app.api.users.models import UserProfiles

    ticket_id = ticket_id.strip()
    registration = await checkins.lookup(session, event_id, ticket_id)
    if not registration:
        other = await checkins.elsewhere(session, ticket_id)
        if other is not None and other.event_id != event_id:
            event_name = other.event.name if other.event else "another event"
            raise CustomHTTPException(
                400,
                f"Incorrect event: This ticket belongs to '{event_name}'",
                error_code="TICKET_WRONG_EVENT",
            )
        raise CustomHTTPException(
            400, "Registration not found", error_code="REGISTRATION_NOT_FOUND"
        )

    if registration.is_attended:
        raise CustomHTTPException(
            400, "User already checked-in", error_code="TICKET_ALREADY_USED"
        )

    if registration.event.has_fee and not registration.is_paid:
        raise CustomHTTPException(
            400,
            "User has not paid the fee, Please verify the payment details.",
            error_code="FEE_UNPAID",
        )

    # Get user profile for ticket holder name
    profile = await session.scalar(
        select(UserProfiles).where(UserProfiles.user_id == registration.user_id)
    )

    # Return ticket details without marking as attended
    return {
        "valid": True,
        "ticket_id": ticket_id,
        "ticket_holder_name": profile.full_name if profile else "Unknown",
        "ticket_holder_email": registration.email,
        "event_name": registration.event.name,
        "event_datetime": registration.event.event_datetime.isoformat() if registration.event.event_datetime else None,
        "location": registration.event.location_name,
        "is_paid": registration.is_paid,
        "has_fee": registration.event.has_fee,
    }


async def is_volunteer(session: AsyncSession, user_id: int, event_id: int):
    """This user's volunteer place for the event, or for the club running it.

    The club-wide branch used to match any volunteer row of the event's club
    without asking whose it was, so any signed-in account at all -- a guest
    fresh from the public form included -- could check people in at every
    event of a club with one club-wide volunteer. Same rule as the gate's
    (checkins.gate_auth.actor_for)."""
    from app.api.cohosts.models import ACCEPTED, EventCohosts

    club_id = select(Events.club_id).where(Events.id == event_id).scalar_subquery()
    # And the club-wide volunteers of each club co-hosting it (app/api/cohosts).
    cohosts = select(EventCohosts.club_id).where(EventCohosts.event_id == event_id, EventCohosts.status == ACCEPTED)
    return await session.scalar(
        select(Volunteer)
        .where(
            Volunteer.user_id == user_id,
            Volunteer.is_deleted == False,
            Volunteer.is_approved == True,
            or_(Volunteer.event_id == event_id, Volunteer.club_id == club_id, Volunteer.club_id.in_(cohosts)),
        )
        .order_by(Volunteer.event_id.desc().nulls_last())
        .limit(1)
    )


async def get_volunteer_events(session: AsyncSession, user_id: int):
    """The events this user volunteers at, as the gate counts them
    (checkins.gate_auth.actor_for, is_volunteer): an approved place on the
    event itself, or a club-wide place in the club running it or in a club
    co-hosting it. Each event once, newest first.

    It joined on the place's event, so a club-wide place (no event) matched
    nothing: those volunteers had no event to open in the app, though the
    gate let them in. A club-wide place lists its clubs' events whose door
    can open (published or live), not their drafts or past ones."""
    from app.api.closeout.models import DOOR_OPEN_STATUSES
    from app.api.cohosts.models import ACCEPTED, EventCohosts

    theirs = (Volunteer.user_id == user_id, Volunteer.is_deleted == False, Volunteer.is_approved == True)  # noqa: E712
    on_event = select(Volunteer.id).where(*theirs, Volunteer.event_id == Events.id).exists()
    # The listed event's own co-hosts: correlated by hand, two levels down.
    cohosts = select(EventCohosts.club_id).where(EventCohosts.event_id == Events.id, EventCohosts.status == ACCEPTED).correlate(Events)
    club_wide = select(Volunteer.id).where(
        *theirs, Volunteer.event_id.is_(None), or_(Volunteer.club_id == Events.club_id, Volunteer.club_id.in_(cohosts)),
    ).exists()
    query = (
        select(Events)
        .join(Clubs, Clubs.id == Events.club_id)
        .where(Events.is_deleted == False, or_(on_event, and_(Events.lifecycle.in_(DOOR_OPEN_STATUSES), club_wide)))  # noqa: E712
        .options(joinedload(Events.club))
        .order_by(Events.event_datetime.desc(), Events.id.desc())
    )
    return list(await session.scalars(query))


async def door_today(session, user_id: int, now=None) -> list[dict]:
    """Batch 23 (app): the events this person is at the door for today
    (India day): get_volunteer_events' rule, kept to events running at some
    point today (starting before tomorrow, ending after midnight), soonest
    first. The app shows its door shortcut from it."""
    from app.api.closeout.models import DOOR_OPEN_STATUSES
    from app.api.cohosts.models import ACCEPTED, EventCohosts
    from app.api.events.models import ends_at_sql
    from app.api.support.hours import today_bounds

    start, end = today_bounds(now)
    theirs = (Volunteer.user_id == user_id, Volunteer.is_deleted == False, Volunteer.is_approved == True)  # noqa: E712
    on_event = select(Volunteer.id).where(*theirs, Volunteer.event_id == Events.id).exists()
    cohosts = select(EventCohosts.club_id).where(EventCohosts.event_id == Events.id, EventCohosts.status == ACCEPTED).correlate(Events)
    club_wide = select(Volunteer.id).where(
        *theirs, Volunteer.event_id.is_(None), or_(Volunteer.club_id == Events.club_id, Volunteer.club_id.in_(cohosts)),
    ).exists()
    ends = ends_at_sql()
    rows = (await session.execute(
        select(Events, ends.label("ends_at"))
        .where(Events.is_deleted == False, Events.event_datetime < end,  # noqa: E712
               ends >= start, Events.lifecycle.in_(DOOR_OPEN_STATUSES),
               or_(on_event, club_wide))
        .options(joinedload(Events.club))
        .order_by(Events.event_datetime, Events.id).limit(20)
    )).all()
    from datetime import timezone as _tz

    out = []
    for e, ends_at in rows:
        if ends_at is not None and ends_at.tzinfo is None:
            ends_at = ends_at.replace(tzinfo=_tz.utc)
        out.append({
            "event_id": e.id, "name": e.name, "slug": e.slug,
            "starts_at": e.event_datetime.isoformat() if e.event_datetime else None,
            "ends_at": ends_at.isoformat() if ends_at else None,
            "club": {"id": e.club.id, "name": e.club.name} if e.club is not None else None,
        })
    return out


# ─── Door volunteers confirming (club O5) ───────────────────────────────────


async def set_confirmed(session, event_id: int, user_id: int, confirmed: bool) -> int:
    """The signed-in person confirms (or withdraws) being at the door for this
    event: their own event-scoped volunteer rows only. Returns rows changed;
    0 means they are not a volunteer on it (the caller answers 404)."""
    from datetime import datetime, timezone

    from sqlalchemy import update as sa_update

    from app.api.events.volunteer.models import Volunteer

    result = await session.execute(
        sa_update(Volunteer)
        .where(
            Volunteer.event_id == event_id, Volunteer.user_id == user_id,
            Volunteer.is_deleted == False, Volunteer.is_approved == True,  # noqa: E712
        )
        .values(confirmed_at=datetime.now(timezone.utc) if confirmed else None)
        .execution_options(synchronize_session=False)
    )
    return int(result.rowcount or 0)


async def door_volunteer_counts(session, event_id: int) -> dict | None:
    """{needed, confirmed}: the event's own door volunteers (may check people
    in) and how many confirmed. None when it has none. One aggregate."""
    from sqlalchemy import func, select

    from app.api.events.volunteer.models import Volunteer

    needed, confirmed = (await session.execute(
        select(func.count(), func.count(Volunteer.confirmed_at)).where(
            Volunteer.event_id == event_id, Volunteer.is_deleted == False,  # noqa: E712
            Volunteer.is_approved == True, Volunteer.can_check_in == True,  # noqa: E712
        )
    )).one()
    return {"needed": int(needed), "confirmed": int(confirmed)} if needed else None
