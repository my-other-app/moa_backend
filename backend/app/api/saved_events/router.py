"""Saved events (batch 4): save, unsave, my saved events (app/api/saved_events/service.py)."""
from fastapi import APIRouter, Query, Request

from app.api.saved_events import service
from app.core.auth.dependencies import DependsAuth
from app.core.rate_limit import limiter
from app.db.core import SessionDep

router = APIRouter(tags=["saved events"])


@router.put("/events/{event_id}/save", summary="Save an event for later")
@limiter.limit("60/minute")
async def save_event(request: Request, session: SessionDep, user: DependsAuth, event_id: int) -> dict:
    """Idempotent. 404 for an event that is gone or a draft; 422
    TOO_MANY_SAVED past 1000."""
    return await service.save(session, user.id, event_id)


@router.delete("/events/{event_id}/save", summary="Unsave an event")
@limiter.limit("60/minute")
async def unsave_event(request: Request, session: SessionDep, user: DependsAuth, event_id: int) -> dict:
    return await service.unsave(session, user.id, event_id)


@router.get("/users/me/saved-events", summary="My saved events, newest saved first")
async def my_saved_events(
    session: SessionDep, user: DependsAuth,
    after: str | None = Query(None, max_length=80, description="The `next` of the page before"),
    limit: int = Query(20, ge=1, le=50),
) -> dict:
    """Keyset pages: `items` [{event, saved_at}], `next`."""
    return await service.mine(session, user.id, after=after, limit=limit)


@router.get("/users/me/saved-events/ids", summary="Which of these events I saved")
async def my_saved_ids(
    session: SessionDep, user: DependsAuth, event_ids: list[int] = Query(..., max_length=100),
) -> dict:
    """For a page of event cards: the ids among `event_ids` that are saved."""
    return {"saved": sorted(await service.saved_ids(session, user.id, event_ids))}
