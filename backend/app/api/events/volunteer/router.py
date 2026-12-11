from typing import List
from fastapi import APIRouter, BackgroundTasks, Request

from app.api.events.volunteer.schemas import (
    CheckinRequest,
    MyEventEventDetails,
    VolunteerCreateRemove,
    ListVolunteersResponse,
)
from app.core.auth.dependencies import ClubAuth, DependsAuth
from app.db.core import SessionDep
from app.api.events.volunteer import service
from app.response import CustomHTTPException
from app.core.rate_limit import account_or_address, limiter

router = APIRouter(prefix="/volunteer")


@router.post("/add", summary="Add volunteers to an event or club")
async def add_volunteers(
    session: SessionDep, user: ClubAuth, volunteer: VolunteerCreateRemove
) -> List[ListVolunteersResponse]:
    if not volunteer.event_id and not volunteer.club_id:
        raise CustomHTTPException(400, "Either event_id or club_id is required")

    if volunteer.event_id and volunteer.club_id:
        raise CustomHTTPException(400, "Only one of event_id or club_id is allowed")

    await service.add_volunteer(
        session,
        caller_user_id=user.id,
        email_id=volunteer.email_id,
        event_id=volunteer.event_id,
        club_id=volunteer.club_id,
        full_name=volunteer.full_name,
        phone=volunteer.phone,
    )
    return await service.list_volunteers(
        session, volunteer.event_id, caller_user_id=user.id
    )


@router.delete("/remove", summary="Remove volunteers from an event")
async def remove_volunteers(
    session: SessionDep, user: ClubAuth, volunteer: VolunteerCreateRemove
) -> List[ListVolunteersResponse]:
    if volunteer.event_id:
        await service.remove_event_volunteer(
            session, user.id, volunteer.email_id, volunteer.event_id
        )
    elif volunteer.club_id:
        await service.remove_club_volunteer(
            session, user.id, volunteer.email_id, volunteer.club_id
        )
    return await service.list_volunteers(
        session, volunteer.event_id, caller_user_id=user.id
    )


@router.get("/list/{event_id}", summary="List all volunteers for an event")
async def list_volunteers(
    session: SessionDep, user: ClubAuth, event_id: int
) -> List[ListVolunteersResponse]:
    return await service.list_volunteers(session, event_id, caller_user_id=user.id)


@router.post("/checkin/{event_id}", summary="Check-in a participant for an event")
async def checkin_participant(
    session: SessionDep, event_id: int, request: CheckinRequest, user: DependsAuth, background_tasks: BackgroundTasks
) -> dict:
    if volunteer := await service.is_volunteer(session, user.id, event_id):
        await service.checkin_user(
            session, event_id, ticker_id=request.ticket_id, volunteer_id=volunteer.id, background=background_tasks
        )
        return {"message": "User checked-in"}
    raise CustomHTTPException(
        401,
        "User is not a volunteer for this event",
        error_code="NOT_A_VOLUNTEER",
    )


@router.post("/validate/{event_id}", summary="Validate a ticket without checking in")
async def validate_ticket(
    session: SessionDep, event_id: int, request: CheckinRequest, user: DependsAuth
) -> dict:
    """
    Validate a ticket to check if it's valid for entry.
    Does NOT mark the user as attended - use checkin endpoint for that.
    """
    volunteer = await service.is_volunteer(session, user.id, event_id)
    if not volunteer:
        raise CustomHTTPException(
            401,
            "User is not a volunteer for this event",
            error_code="NOT_A_VOLUNTEER",
        )
    # It answers with the holder's name and email: checking in, as at the gate.
    service.refuse_without_check_in(volunteer)
    return await service.validate_ticket(session, event_id, ticket_id=request.ticket_id)


@router.get("/my-events", summary="List all events a user is volunteering for")
async def my_events(
    session: SessionDep, user: DependsAuth
) -> List[MyEventEventDetails]:
    return await service.get_volunteer_events(session, user.id)


@router.get("/door-today", summary="Events this person is at the door for today (India day)")
async def door_today(session: SessionDep, user: DependsAuth) -> dict:
    """Batch 23 (app): `{items: [{event_id, name, slug, starts_at, ends_at, club}]}`,
    soonest first, at most 20; empty when they aren't at a door today."""
    return {"items": await service.door_today(session, user.id)}


def _forget_overview(event_id: int) -> None:
    """The overview's shared 5 s copy (app/api/hot_reads): the count moves now."""
    from app.api import hot_reads

    hot_reads.forget(("console", event_id))


@router.post("/confirm/{event_id}", summary="A volunteer confirms they will be at the door for this event")
@limiter.limit("20/minute", key_func=account_or_address)
async def confirm_volunteering(request: Request, session: SessionDep, event_id: int, user: DependsAuth) -> dict:
    if not await service.set_confirmed(session, event_id, user.id, True):
        raise CustomHTTPException(404, message="You are not a volunteer on this event", error_code="NOT_A_VOLUNTEER")
    await session.commit()
    _forget_overview(event_id)
    return {"confirmed": True}


@router.delete("/confirm/{event_id}", summary="A volunteer withdraws their confirmation")
@limiter.limit("20/minute", key_func=account_or_address)
async def unconfirm_volunteering(request: Request, session: SessionDep, event_id: int, user: DependsAuth) -> dict:
    if not await service.set_confirmed(session, event_id, user.id, False):
        raise CustomHTTPException(404, message="You are not a volunteer on this event", error_code="NOT_A_VOLUNTEER")
    await session.commit()
    _forget_overview(event_id)
    return {"confirmed": False}
