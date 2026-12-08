"""GET (anyone) / PUT (the club) /events/{event_id}/faq (batch 5, item 4)."""
from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.api.checkins.gate_auth import load_event
from app.api.deliveries import service as deliveries
from app.api.event_faq import service
from app.core.auth.dependencies import ClubAuth
from app.db.core import SessionDep

router = APIRouter(prefix="/events/{event_id}/faq", tags=["events"])


class FaqItemIn(BaseModel):
    question: str = Field(..., max_length=service.MAX_QUESTION)
    answer: str = Field(..., max_length=service.MAX_ANSWER)


class FaqIn(BaseModel):
    items: list[FaqItemIn] = Field(default_factory=list, max_length=service.MAX_ITEMS)


class FaqItemOut(BaseModel):
    id: int
    question: str
    answer: str


class FaqOut(BaseModel):
    items: list[FaqItemOut]


@router.get("", summary="The event's questions and answers, in order, for anyone")
async def get_faq(session: SessionDep, event_id: int) -> FaqOut:
    event = await load_event(session, event_id)
    return FaqOut(items=await service.list_for(session, event.id))


@router.put("", summary="Save the event's questions and answers as an ordered list (at most 30)")
async def put_faq(session: SessionDep, user: ClubAuth, event_id: int, body: FaqIn) -> FaqOut:
    """The whole list, in order: what is left out is gone. A pair with an
    empty question or answer is dropped. Host, co-host or an admin acting as the club."""
    event = await deliveries.event_for_club(session, user, event_id)
    return FaqOut(items=await service.replace(session, event.id, body.items, actor=user))
