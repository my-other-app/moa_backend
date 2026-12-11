"""Saved-search alerts (batch 23): save, list, delete. See service.py."""
from __future__ import annotations

import uuid
from typing import Literal, Optional

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select, text

from app.api.saved_searches import service
from app.api.saved_searches.models import SavedSearches
from app.core.auth.dependencies import UserAuth
from app.core.rate_limit import account_or_address, limiter
from app.db.core import SessionDep
from app.response import CustomHTTPException

router = APIRouter(prefix="/saved-searches", tags=["saved-searches"])


class SavedSearchIn(BaseModel):
    q: Optional[str] = Field(None, max_length=100)
    #: Topic slugs or ids; any of them.
    topics: list[str] = Field(default_factory=list, max_length=8)
    interest: Optional[int] = Field(None, ge=1, le=2**31 - 1)
    category: Optional[int] = Field(None, ge=1, le=2**31 - 1)
    when: Literal["any", "today", "tomorrow", "this_week", "this_weekend", "next_week", "this_month"] = "any"
    price: Literal["any", "free", "paid"] = "any"
    type: Literal["any", "in_person", "online"] = "any"
    lat: Optional[float] = Field(None, ge=-90, le=90)
    lng: Optional[float] = Field(None, ge=-180, le=180)
    radius_km: Optional[float] = Field(None, gt=0, le=service.MAX_RADIUS_KM)
    place: Optional[str] = Field(None, max_length=80)


def _out(s: SavedSearches) -> dict:
    return {"id": str(s.id), "q": s.q, "topic_ids": list(s.topic_ids or []), "interest": s.interest_id, "category": s.category_id,
            "when": s.when, "price": s.price, "type": s.type, "lat": s.lat, "lng": s.lng, "radius_km": s.radius_km,
            "place": s.place, "created_at": s.created_at.isoformat() if s.created_at else None,
            "last_notified_at": s.last_notified_at.isoformat() if s.last_notified_at else None}


@router.get("", summary="My saved searches (newest first)")
async def list_saved(session: SessionDep, user: UserAuth) -> dict:
    rows = (await session.scalars(select(SavedSearches).where(SavedSearches.user_id == user.id)
                                  .order_by(SavedSearches.created_at.desc()).limit(service.MAX_PER_USER))).all()
    return {"items": [_out(r) for r in rows], "limit": service.MAX_PER_USER}


@router.post("", summary="Save this search: tell me when a matching event is posted", status_code=201)
@limiter.limit("30/hour", key_func=account_or_address)
async def save(request: Request, body: SavedSearchIn, session: SessionDep, user: UserAuth) -> dict:
    from app.api.search.engine import topic_ref

    ids = []
    for t in body.topics:
        tid = await topic_ref(session, t)
        if tid is None or tid < 0:
            raise CustomHTTPException(422, message=f"There's no topic “{t}”.", error_code="UNKNOWN_TOPIC")
        ids.append(int(tid))
    placed = body.lat is not None and body.lng is not None
    if not ids and body.interest is None and not placed:
        raise CustomHTTPException(422, message="Pick a topic or a place to be told about.", error_code="TOPIC_OR_PLACE_REQUIRED")
    if body.interest is not None and not ids:
        from app.api.interests.models import Interests

        cat = await session.scalar(select(Interests.category_id).where(Interests.id == body.interest))
        if cat is None:
            raise CustomHTTPException(422, message="There's no such interest.", error_code="UNKNOWN_INTEREST")
        ids = [int(cat)]
    await session.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": f"saved_search:{user.id}"})
    n = int(await session.scalar(select(func.count()).select_from(SavedSearches).where(SavedSearches.user_id == user.id)) or 0)
    if n >= service.MAX_PER_USER:
        raise CustomHTTPException(409, message=f"You can save up to {service.MAX_PER_USER} searches. Delete one first.",
                                  error_code="TOO_MANY_SAVED_SEARCHES")
    row = SavedSearches(
        id=uuid.uuid4(), user_id=user.id, q=" ".join((body.q or "").split()) or None, topic_ids=sorted(set(ids)),
        interest_id=body.interest, category_id=body.category, when=body.when, price=body.price, type=body.type,
        lat=body.lat if placed else None, lng=body.lng if placed else None,
        radius_km=(body.radius_km or 25.0) if placed else None, place=body.place,
    )
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return _out(row)


@router.delete("/{search_id}", summary="Stop a saved search")
async def remove(search_id: uuid.UUID, session: SessionDep, user: UserAuth) -> dict:
    gone = (await session.execute(delete(SavedSearches).where(SavedSearches.id == search_id, SavedSearches.user_id == user.id))).rowcount
    await session.commit()
    if not gone:
        raise CustomHTTPException(404, message="That saved search isn't yours or is gone.", error_code="SAVED_SEARCH_NOT_FOUND")
    return {"deleted": str(search_id)}
