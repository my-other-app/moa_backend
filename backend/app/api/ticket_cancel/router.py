"""The guest's “Give my ticket back” page's two calls, and the club's list
of tickets given back (app/api/ticket_cancel/service.py)."""
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from app.api.events.access import is_admin_user
from app.api.ticket_cancel import service
from app.core.auth.dependencies import ClubAuth, DependsAuth
from app.core.rate_limit import limiter
from app.db.core import SessionDep

router = APIRouter(prefix="/tickets/cancel", tags=["tickets"])
club_router = APIRouter(prefix="/events/registration", tags=["tickets"])


class CancelIn(BaseModel):
    reason: Optional[str] = Field(None, max_length=service.REASON_MAX)


class PaidCancelIn(BaseModel):
    #: Paid self-cancel on or off.
    paid: bool
    #: The last moment a paid ticket may be given back; none: until the event starts.
    until: Optional[datetime] = None


@router.get("/{token}", summary="What a cancel link is for, and whether the ticket can be given back (public)")
@limiter.limit("30/minute")
async def cancel_preview(request: Request, session: SessionDep, token: str) -> dict:
    return await service.preview(session, token)


@router.post("/{token}", summary="Give the ticket back: free tickets only, before the event starts (public)")
@limiter.limit("10/minute")
async def cancel_ticket(request: Request, session: SessionDep, token: str, body: Optional[CancelIn] = None) -> dict:
    return await service.cancel(session, token, body.reason if body is not None else None)


@router.get("/mine/{ticket_code}", summary="The signed-in owner's ticket: can it be given back, and what comes back")
@limiter.limit("30/minute")
async def cancel_mine_preview(request: Request, session: SessionDep, user: DependsAuth, ticket_code: str) -> dict:
    """The app's ticket ⋮ "Cancel my ticket": the link's preview, for the
    ticket's own holder by its code (no email token). 404 for anyone else's."""
    return await service.preview_mine(session, user.id, ticket_code)


@router.post("/mine/{ticket_code}", summary="The signed-in owner gives their ticket back (same rules as the link)")
@limiter.limit("10/minute")
async def cancel_mine(request: Request, session: SessionDep, user: DependsAuth, ticket_code: str,
                      body: Optional[CancelIn] = None) -> dict:
    """As POST /tickets/cancel/{token}: free tickets, or paid ones under the
    club's paid self-cancel (refunded less the gateway's fee); 409 with the
    reason code otherwise."""
    return await service.cancel_mine(session, user.id, ticket_code, body.reason if body is not None else None)


@club_router.get("/{event_id}/cancellations", summary="Tickets the guests gave back themselves, newest first")
async def cancellations(session: SessionDep, user: ClubAuth, event_id: int) -> dict:
    """Beside the list (which shows only the people still on it): who gave
    their ticket back by the email's link, when, and why if they said."""
    from sqlalchemy import select
    from sqlalchemy.orm import joinedload

    from app.api.events.access import ensure_event_access
    from app.api.events.models import Events
    from app.response import CustomHTTPException

    event = await session.scalar(select(Events).where(Events.id == event_id, Events.is_deleted == False).options(joinedload(Events.club)))  # noqa: E712
    if event is None:
        raise CustomHTTPException(404, message="Event not found")
    ensure_event_access(event, user.id, is_admin_user(user), message="Not authorized to manage this event")
    return {"items": await service.given_back(session, event_id)}


@club_router.put("/{event_id}/cancellations/settings", summary="Paid self-cancel: on or off, and its deadline")
async def paid_cancel_settings(request: Request, session: SessionDep, user: ClubAuth, event_id: int, body: PaidCancelIn) -> dict:
    """On: a guest may give a paid ticket back by their link until `until`
    (or the start), refunded in full less the gateway's fee through the
    club's own Razorpay. Needs the club's Razorpay connected (422
    CLUB_GATEWAY_NEEDED); `until` must be before the start (422). Audited."""
    from sqlalchemy import select

    from app.api.audit import service as audit
    from app.api.club_ops.access import actor_of
    from app.api.events.access import ensure_event_access
    from app.api.events.models import Events
    from app.api.payment_gateways import service as gateways
    from app.response import CustomHTTPException

    from sqlalchemy.orm import joinedload

    event = await session.scalar(
        select(Events).where(Events.id == event_id, Events.is_deleted == False).options(joinedload(Events.club))  # noqa: E712
    )
    if event is None:
        raise CustomHTTPException(404, message="Event not found")
    ensure_event_access(event, user.id, is_admin_user(user), message="Not authorized to manage this event")
    until = body.until
    if until is not None and until.tzinfo is None:
        from datetime import timezone

        until = until.replace(tzinfo=timezone.utc)
    if body.paid:
        if event.club_id is None or await gateways.live_gateway(session, event.club_id) is None:
            raise CustomHTTPException(
                422, message="Connect your club's Razorpay first: refunds go back through it.",
                error_code="CLUB_GATEWAY_NEEDED",
            )
        if until is not None and event.event_datetime is not None and until >= event.event_datetime:
            raise CustomHTTPException(
                422, message="The last day to cancel must be before the event starts.", error_code="DEADLINE_AFTER_START",
                errors={"until": "before the start"},
            )
    event.paid_self_cancel = bool(body.paid)
    event.paid_self_cancel_until = until if body.paid else None
    actor = actor_of(request, user)
    await audit.record(
        session, actor=user, action="club.event.paid_self_cancel", entity_type="event", entity_id=event.id,
        summary=f"Paid self-cancel {'on' if body.paid else 'off'} for {event.name}"[:255],
        details={"paid": bool(body.paid), "until": until.isoformat() if until else None, **actor.details()}, request=request,
    )
    out = {"paid": bool(event.paid_self_cancel), "until": event.paid_self_cancel_until}
    await session.commit()
    return out
