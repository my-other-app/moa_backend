"""Ticket transfer's calls (batch 14; app/api/ticket_transfer/service.py).

The holder: signed in by the ticket's code (`/mine/{code}`), or by the
ticket's own emailed link (`/ticket/{code}?s=`). The recipient: the accept
link's token (`/accept/{token}`), signed in or not. The club: the event's
list of transfers and its setting.
"""
from typing import Optional

from fastapi import APIRouter, Query, Request, Response
from pydantic import BaseModel, EmailStr, Field

from app.api.events.access import is_admin_user
from app.api.ticket_cancel import service as ticket_cancel
from app.api.ticket_transfer import service
from app.core.auth.dependencies import ClubAuth, DependsAuth, OptionalUserAuth
from app.core.rate_limit import limiter
from app.db.core import SessionDep

router = APIRouter(prefix="/tickets/transfer", tags=["tickets"])
club_router = APIRouter(prefix="/events/registration", tags=["tickets"])

START_LIMIT = "5/minute"


class StartIn(BaseModel):
    to_email: EmailStr
    to_name: Optional[str] = Field(None, max_length=100)
    #: The client's own key, so a retried start makes one transfer.
    client_ref: Optional[str] = Field(None, min_length=8, max_length=64)


class AcceptIn(BaseModel):
    full_name: str = Field(min_length=1, max_length=100)
    phone: Optional[str] = Field(None, max_length=15)
    #: The event's questions, answered by the new holder (when it asks any).
    additional_details: Optional[dict] = None
    #: Signed in under another address: take it as a guest under the invited one.
    as_guest: bool = False


class SettingsIn(BaseModel):
    enabled: bool
    #: Hours before the start that transfers close (0 = at the start).
    cutoff_hours: int = Field(service.DEFAULT_CUTOFF_HOURS, ge=0, le=service.MAX_CUTOFF_HOURS)


async def _state_of(session, rid) -> dict:
    reg, event = await ticket_cancel._load_id(session, rid)
    return await service.state(session, reg, event)


def _started(response: Response, out: tuple) -> dict:
    transfer, created = out
    response.status_code = 201 if created else 200
    return {"transfer": transfer, "created": created}


# --- the holder, signed in ----------------------------------------------------


@router.get("/mine/{ticket_code}", summary="Can the signed-in holder transfer this ticket, and the pending transfer")
@limiter.limit("30/minute")
async def mine_state(request: Request, session: SessionDep, user: DependsAuth, ticket_code: str) -> dict:
    return await _state_of(session, await ticket_cancel.owned_registration_id(session, user.id, ticket_code))


@router.post("/mine/{ticket_code}", summary="Offer the ticket to someone by email (once, before the cutoff)", status_code=201)
@limiter.limit(START_LIMIT)
async def mine_start(request: Request, response: Response, session: SessionDep, user: DependsAuth, ticket_code: str, body: StartIn) -> dict:
    rid = await ticket_cancel.owned_registration_id(session, user.id, ticket_code)
    return _started(response, await service.start(session, rid, to_email=str(body.to_email), to_name=body.to_name, client_ref=body.client_ref, via="account", actor=user, request=request))


@router.delete("/mine/{ticket_code}", summary="Take back a pending transfer")
@limiter.limit("10/minute")
async def mine_cancel(request: Request, session: SessionDep, user: DependsAuth, ticket_code: str) -> dict:
    rid = await ticket_cancel.owned_registration_id(session, user.id, ticket_code)
    return await service.cancel(session, rid, actor=user, request=request)


# --- the holder, by the ticket's own link ------------------------------------------------


@router.get("/ticket/{ticket_code}", summary="As /mine, for the holder with the ticket's emailed link (`s`)")
@limiter.limit("30/minute")
async def link_state(request: Request, session: SessionDep, ticket_code: str, s: str = Query("", max_length=80)) -> dict:
    return await _state_of(session, await service.registration_by_ticket_link(session, ticket_code, s))


@router.post("/ticket/{ticket_code}", summary="Offer the ticket by its emailed link", status_code=201)
@limiter.limit(START_LIMIT)
async def link_start(request: Request, response: Response, session: SessionDep, ticket_code: str, body: StartIn, s: str = Query("", max_length=80)) -> dict:
    rid = await service.registration_by_ticket_link(session, ticket_code, s)
    return _started(response, await service.start(session, rid, to_email=str(body.to_email), to_name=body.to_name, client_ref=body.client_ref, via="link", request=request))


@router.delete("/ticket/{ticket_code}", summary="Take back a pending transfer, by the ticket's emailed link")
@limiter.limit("10/minute")
async def link_cancel(request: Request, session: SessionDep, ticket_code: str, s: str = Query("", max_length=80)) -> dict:
    rid = await service.registration_by_ticket_link(session, ticket_code, s)
    return await service.cancel(session, rid, request=request)


# --- the recipient ------------------------------------------------------------------


@router.get("/accept/{token}", summary="What a transfer link offers, and the questions to answer (public)")
@limiter.limit("30/minute")
async def accept_preview(request: Request, session: SessionDep, token: str, user: OptionalUserAuth) -> dict:
    return await service.preview(session, token, user)


@router.post("/accept/{token}", summary="Accept the ticket: it becomes yours, with a fresh code (public)")
@limiter.limit("10/minute")
async def accept(request: Request, session: SessionDep, token: str, body: AcceptIn, user: OptionalUserAuth) -> dict:
    return await service.accept(
        session, token, user=user, full_name=body.full_name, phone=body.phone, additional_details=body.additional_details, as_guest=body.as_guest, request=request,
    )


# --- the club ---------------------------------------------------------------------


async def _club_event(session, user, event_id: int):
    from sqlalchemy import select
    from sqlalchemy.orm import joinedload

    from app.api.events.access import ensure_event_access
    from app.api.events.models import Events
    from app.response import CustomHTTPException

    event = await session.scalar(select(Events).where(Events.id == event_id, Events.is_deleted == False).options(joinedload(Events.club)))  # noqa: E712
    if event is None:
        raise CustomHTTPException(404, message="Event not found")
    ensure_event_access(event, user.id, is_admin_user(user), message="Not authorized to manage this event")
    return event


@club_router.get("/{event_id}/transfers", summary="Tickets moved between guests, newest first, and the event's setting")
async def club_transfers(session: SessionDep, user: ClubAuth, event_id: int) -> dict:
    return await service.club_list(session, await _club_event(session, user, event_id))


@club_router.put("/{event_id}/transfers/settings", summary="Ticket transfers: on or off, and the cutoff before the start")
async def club_transfer_settings(request: Request, session: SessionDep, user: ClubAuth, event_id: int, body: SettingsIn) -> dict:
    """On by default, closing 24 h before the start. Turning it off leaves
    pending transfers to fail on accept (they are refused then). Audited."""
    from app.api.audit import service as audit
    from app.api.club_ops.access import actor_of

    event = await _club_event(session, user, event_id)
    event.allow_transfer = bool(body.enabled)
    event.transfer_cutoff_hours = int(body.cutoff_hours)
    actor = actor_of(request, user)
    await audit.record(
        session, actor=user, action="club.event.ticket_transfer", entity_type="event", entity_id=event.id,
        summary=f"Ticket transfers {'on' if body.enabled else 'off'} for {event.name}"[:255],
        details={"enabled": bool(body.enabled), "cutoff_hours": int(body.cutoff_hours), **actor.details()}, request=request,
    )
    out = service.settings_of(event)
    await session.commit()
    return out
