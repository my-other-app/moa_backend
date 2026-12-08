"""The club's list of guideline agreements (app/api/guidelines/service.py)."""
from fastapi import APIRouter, Query

from app.api.deliveries import service as deliveries
from app.api.guidelines import service
from app.core.auth.dependencies import ClubAuth
from app.db.core import SessionDep

router = APIRouter(tags=["guidelines"])


@router.get("/events/registration/{event_id}/guideline-agreements", summary="Who agreed to the event's guidelines, and when")
async def guideline_agreements(
    session: SessionDep, user: ClubAuth, event_id: int,
    after: str | None = Query(None, max_length=120), limit: int = Query(50, ge=1, le=200),
) -> dict:
    """Newest first, keyset pages (`next`). Each: the registration or
    request, the address, the hash of the text agreed to, and when."""
    event = await deliveries.event_for_club(session, user, event_id)
    return await service.agreements(session, event.id, after=after, limit=limit)
