"""Saving an event for later, unsaving it, and my saved events (batch 4).

Saving is idempotent (ON CONFLICT DO NOTHING) and so is unsaving. The list
walks ix_saved_events_user_saved newest first with a keyset cursor
("{saved_at iso}|{event_id}"), joined to the events still live; a deleted
event's row goes with it (ON DELETE CASCADE), a soft-deleted one is skipped.
A person keeps at most MAX_SAVED.
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import and_, func, or_, select
from sqlalchemy.dialects.postgresql import insert

from app.api.closeout.models import EventStatus
from app.api.clubs.models import Clubs
from app.api.events.models import Events
from app.api.saved_events.models import SavedEvents
from app.response import CustomHTTPException

MAX_SAVED = 1000


async def _event(session, event_id: int) -> Events:
    event = await session.scalar(select(Events).where(
        Events.id == event_id, Events.is_deleted == False, Events.lifecycle != EventStatus.draft,  # noqa: E712
    ))
    if event is None:
        raise CustomHTTPException(404, message="Event not found", error_code="EVENT_NOT_FOUND")
    return event


async def save(session, user_id: int, event_id: int) -> dict:
    await _event(session, event_id)
    count = int(await session.scalar(select(func.count()).select_from(SavedEvents).where(SavedEvents.user_id == user_id)) or 0)
    if count >= MAX_SAVED:
        already = await session.scalar(select(SavedEvents.event_id).where(
            SavedEvents.user_id == user_id, SavedEvents.event_id == event_id))
        if already is None:
            raise CustomHTTPException(422, message=f"You can save up to {MAX_SAVED} events. Unsave some first.",
                                      error_code="TOO_MANY_SAVED")
    await session.execute(
        insert(SavedEvents).values(user_id=user_id, event_id=event_id).on_conflict_do_nothing(index_elements=["user_id", "event_id"])
    )
    await session.commit()
    return {"event_id": event_id, "saved": True}


async def unsave(session, user_id: int, event_id: int) -> dict:
    from sqlalchemy import delete

    await session.execute(delete(SavedEvents).where(SavedEvents.user_id == user_id, SavedEvents.event_id == event_id))
    await session.commit()
    return {"event_id": event_id, "saved": False}


def _cursor(saved_at: datetime, event_id: int) -> str:
    return f"{saved_at.isoformat()}|{event_id}"


def _parse(after: Optional[str]):
    if not after:
        return None
    try:
        at, eid = after.replace(" ", "+").rsplit("|", 1)
        return datetime.fromisoformat(at), int(eid)
    except ValueError:
        raise CustomHTTPException(422, message="That page link is not valid.", error_code="BAD_CURSOR") from None


def _poster(event) -> Optional[str]:
    p = event.poster if isinstance(event.poster, dict) else None
    return (p or {}).get("medium") or (p or {}).get("original")


async def mine(session, user_id: int, *, after: Optional[str], limit: int) -> dict:
    key = _parse(after)
    q = (
        select(SavedEvents.saved_at, Events, Clubs.name, Clubs.slug)
        .join(Events, Events.id == SavedEvents.event_id)
        .outerjoin(Clubs, Clubs.id == Events.club_id)
        .where(SavedEvents.user_id == user_id, Events.is_deleted == False)  # noqa: E712
    )
    if key is not None:
        q = q.where(or_(SavedEvents.saved_at < key[0], and_(SavedEvents.saved_at == key[0], SavedEvents.event_id < key[1])))
    rows = (await session.execute(q.order_by(SavedEvents.saved_at.desc(), SavedEvents.event_id.desc()).limit(limit + 1))).all()
    more = len(rows) > limit
    rows = rows[:limit]
    items = [
        {
            "event": {
                "id": e.id, "slug": e.slug, "name": e.name, "event_datetime": e.event_datetime, "duration": e.duration,
                "poster": _poster(e), "location_name": e.location_name, "is_online": bool(e.is_online),
                "has_fee": bool(e.has_fee), "status": getattr(e.lifecycle, "value", e.lifecycle),
                "club": {"name": club_name, "slug": club_slug} if club_name else None,
            },
            "saved_at": saved_at,
        }
        for saved_at, e, club_name, club_slug in rows
    ]
    last = rows[-1] if rows else None
    return {"items": items, "next": _cursor(last[0], last[1].id) if more and last is not None else None}


async def saved_ids(session, user_id: int, event_ids: list[int]) -> set[int]:
    """Which of these events the person saved (for a page of cards)."""
    if not event_ids:
        return set()
    return set((await session.scalars(select(SavedEvents.event_id).where(
        SavedEvents.user_id == user_id, SavedEvents.event_id.in_(event_ids)))).all())
