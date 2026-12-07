"""The signed-in person's certificates, a page at a time (GET /me/certificates).

The app found them by walking /events/list?is_registered=true page after
page and keeping the rows with has_certificate. Now one query: the person's
registrations whose certificate is issued and not revoked (the whole rule,
app.api.events.certificates.availability), searched and sorted in SQL and
paged by a keyset cursor -- newest/oldest walk
ix_registrations_user_certificates (user_id, certificate_issued_at DESC, id DESC).

Each item is the /events/list row the app already reads
(Certificate.fromEventJson), plus `registration_id` and `certificate_issued_at`.
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Query
from fastapi.encoders import jsonable_encoder
from sqlalchemy import func, or_, select
from sqlalchemy.orm import joinedload

from app.api.clubs.models import Clubs
from app.api.discover import cursor as cursors
from app.api.events.certificates import number_of, public_url_of
from app.api.events.models import EventCategories, EventRegistrationsLink, Events
from app.api.events.schemas import EventListResponse
from app.core.auth.dependencies import UserAuth
from app.db.core import SessionDep
from app.response import CustomHTTPException

SORTS = ("newest", "oldest", "name", "club")
LIMIT_MAX = 100
R = EventRegistrationsLink

router = APIRouter(prefix="/me", tags=["certificates"])


def _like(q: str) -> str:
    t = q.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{t}%"


def _keys(sort: str):
    """((expression, descending), ...) for the sort, ending in the registration id."""
    if sort == "oldest":
        return [(R.certificate_issued_at, False), (R.id, False)], ["dt", "uuid"]
    if sort == "name":
        return [(func.lower(Events.name), False), (R.id, False)], ["str", "uuid"]
    if sort == "club":
        return [(func.lower(func.coalesce(Clubs.name, "")), False), (R.id, False)], ["str", "uuid"]
    return [(R.certificate_issued_at, True), (R.id, True)], ["dt", "uuid"]


def _value(reg, event, sort: str):
    if sort == "name":
        return (event.name or "").lower()
    if sort == "club":
        return ((event.club.name if event.club else "") or "").lower()
    return reg.certificate_issued_at


async def my_certificates(session, user_id: int, *, q: Optional[str] = None, sort: str = "newest", limit: int = 30, after: Optional[str] = None) -> dict:
    keys, types = _keys(sort)
    kind = f"my-certificates-{sort}"
    start = cursors.decode(after, kind, types) if after else None
    stmt = (
        select(R, Events)
        .join(Events, Events.id == R.event_id)
        .outerjoin(Clubs, Clubs.id == Events.club_id)
        .where(
            R.user_id == user_id, R.is_deleted == False,  # noqa: E712
            R.certificate_issued_at.isnot(None), R.certificate_revoked_at.is_(None),
            Events.is_deleted == False,  # noqa: E712
        )
    )
    if q and q.strip():
        pat = _like(q)
        in_category = select(EventCategories.id).where(EventCategories.id == Events.category_id, EventCategories.name.ilike(pat)).exists()
        stmt = stmt.where(or_(Events.name.ilike(pat), Clubs.name.ilike(pat), in_category))
    if start is not None:
        stmt = stmt.where(cursors.after(keys, start))
    order = [expr.desc() if desc else expr.asc() for expr, desc in keys]
    stmt = stmt.order_by(*order).limit(limit + 1).options(
        joinedload(Events.club), joinedload(Events.category),
    )
    rows = (await session.execute(stmt)).unique().all()
    more = len(rows) > limit
    rows = rows[:limit]
    items = []
    for reg, event in rows:
        row = jsonable_encoder(EventListResponse.model_validate(event))
        row.update(
            registration_id=str(reg.id), ticket_id=reg.ticket_id, is_attended=reg.is_attended,
            has_certificate=True, certificate_revoked=False,
            certificate_no=number_of(reg) or None, certificate_url=public_url_of(reg),
            certificate_issued_at=reg.certificate_issued_at.isoformat() if reg.certificate_issued_at else None,
        )
        items.append(row)
    next_cursor = None
    if more and rows:
        reg, event = rows[-1]
        next_cursor = cursors.encode(kind, [_value(reg, event, sort), reg.id])
    return {"items": items, "next_cursor": next_cursor}


@router.get("/certificates", summary="My certificates, a page at a time: searched and sorted on the server")
async def list_my_certificates(
    session: SessionDep, user: UserAuth,
    q: Optional[str] = Query(None, max_length=100, description="Words of the event, club or category name"),
    sort: str = Query("newest", description="newest · oldest · name · club"),
    limit: int = Query(30, ge=1, le=LIMIT_MAX),
    after: Optional[str] = Query(None, max_length=400, description="From `next_cursor`: the page after that certificate"),
) -> dict:
    if sort not in SORTS:
        raise CustomHTTPException(422, message="Unknown sort.")
    return await my_certificates(session, user.id, q=q, sort=sort, limit=limit, after=after)


__all__ = ["router", "my_certificates", "SORTS"]
