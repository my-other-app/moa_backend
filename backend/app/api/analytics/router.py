from typing import Optional

from fastapi import APIRouter, Request
from pydantic import BaseModel
from sqlalchemy import select

from app.api.analytics import service
from app.api.analytics.schemas import ClubDashboard, ClubLifetime, EventFigures, EventSummary, PlatformDoors
from app.api.clubs.models import Clubs
from app.api.deliveries import service as deliveries
from app.core.auth.dependencies import AdminAuth, ClubAuth
from app.db.core import SessionDep
from app.response import CustomHTTPException

router = APIRouter()


@router.get("/events/{event_id}/figures", summary="The door as a shape: arrivals, doors, types, sends")
async def figures(session: SessionDep, user: ClubAuth, event_id: int) -> EventFigures:
    event = await deliveries.event_for_club(session, user, event_id)
    return EventFigures(**await service.figures(session, event))


@router.get("/events/{event_id}/summary", summary="Everything the event's overview shows")
async def summary(session: SessionDep, user: ClubAuth, event_id: int) -> EventSummary:
    """One response, so no figure on the page describes a different moment
    from the one beside it. Once retention has deleted the guest list, the
    analytics come back from the closeout report's frozen copy."""
    event = await deliveries.event_for_club(session, user, event_id)
    return EventSummary(**await service.summary(session, event))


class TestEventIn(BaseModel):
    is_test: bool


class TestEventOut(BaseModel):
    is_test: bool
    test_source: Optional[str] = None


@router.put("/events/{event_id}/test", summary="Mark the event as a test, or not: a test is left out of the platform's figures")
async def set_test(request: Request, session: SessionDep, user: ClubAuth, event_id: int, body: TestEventIn) -> TestEventOut:
    """Batch 13 (Figma F1.6). The event works as before; the platform's
    figures (admin overview and trends, the feedback benchmark, the front
    page's cities) leave it out. The host only (a co-host is refused)."""
    from app.api.events import test_events

    event = await deliveries.event_for_club(session, user, event_id)
    return TestEventOut(**await test_events.set_test(session, event, body.is_test, user=user, request=request))


@router.get("/clubs/dashboard", summary="Where the club's events stand, what needs a decision, which doors are open")
async def dashboard(session: SessionDep, user: ClubAuth) -> ClubDashboard:
    club = await session.scalar(select(Clubs).where(Clubs.user_id == user.id))
    if club is None:
        raise CustomHTTPException(status_code=404, message="No club for this account")
    return ClubDashboard(**await service.dashboard(session, club))


@router.get("/clubs/admin/{club_id}/lifetime", summary="What a club has done over every event it has run (admin)")
async def lifetime(session: SessionDep, user: AdminAuth, club_id: int) -> ClubLifetime:
    club = await session.scalar(select(Clubs).where(Clubs.id == club_id))
    if club is None:
        raise CustomHTTPException(status_code=404, message="Club not found")
    return ClubLifetime(**await service.lifetime(session, club))


@router.get("/admin/doors", summary="Every door open on the platform, and what needs a decision (admin)")
async def platform_doors(session: SessionDep, user: AdminAuth) -> PlatformDoors:
    return PlatformDoors(**await service.platform_doors(session))
