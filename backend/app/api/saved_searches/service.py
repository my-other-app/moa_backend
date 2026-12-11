"""Saved-search alerts (batch 23, app X5).

A signed-in person saves the search they are looking at (words, topics or
an interest, category, when, price, type, place and radius): at most
MAX_PER_USER. A saved search needs a topic (or interest) or a place, so a
new event can find the searches it may match through an index instead of
reading every search:

- searches with topics: `topic_ids && {the event's topics}` (GIN);
- place-only searches: a latitude band around the event's point
  (ix_saved_searches_place), radius at most MAX_RADIUS_KM.

When an event becomes public (created published, or a draft published),
the job `saved_searches.match` (one waiting per event) pages through those
candidates 500 at a time, checks each search's other filters against the
event in memory, and claims the matches in one UPDATE per page: a search
already told today, or about this event, is skipped. The claimed people
get one inbox line (type `saved_search`, once per person and event) and a
push. Run again, the claim finds nobody new: idempotent.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import and_, func, or_, select, update

from app.api.saved_searches.models import SavedSearches
from app.core import jobs

logger = logging.getLogger(__name__)

MAX_PER_USER = 10
MAX_RADIUS_KM = 100.0
PAGE = 500
MATCH_JOB = "saved_searches.match"
TYPE = "saved_search"
IST = timezone(timedelta(hours=5, minutes=30))
WHENS = ("any", "today", "tomorrow", "this_week", "this_weekend", "next_week", "this_month")


def _now() -> datetime:
    return datetime.now(timezone.utc)


async def enqueue_match(session, event_id: int) -> None:
    """After the caller's commit: match the event against saved searches."""
    await jobs.enqueue(session, MATCH_JOB, {"event_id": int(event_id)}, dedupe_key=f"saved_search:{int(event_id)}")


async def _event_topics(session, event_id: int) -> list[int]:
    from app.api.events.models import EventInterestsLink
    from app.api.interests.models import Interests

    return sorted(set((await session.scalars(
        select(Interests.category_id).join(EventInterestsLink, EventInterestsLink.interest_id == Interests.id)
        .where(EventInterestsLink.event_id == event_id, EventInterestsLink.is_deleted == False)  # noqa: E712
    )).all()))


async def _event_interests(session, event_id: int) -> set[int]:
    from app.api.events.models import EventInterestsLink

    return set((await session.scalars(select(EventInterestsLink.interest_id).where(
        EventInterestsLink.event_id == event_id, EventInterestsLink.is_deleted == False))).all())  # noqa: E712


def matches(s: SavedSearches, e, topics: set[int], interests: set[int], now: datetime) -> bool:
    """Whether event `e` fits every filter of search `s`."""
    from app.api.discover import geo, service as discover

    if s.interest_id is not None and s.interest_id not in interests:
        return False
    if s.topic_ids and not (set(s.topic_ids) & topics):
        return False
    if s.category_id is not None and e.category_id != s.category_id:
        return False
    if s.price == "free" and e.has_fee:
        return False
    if s.price == "paid" and not e.has_fee:
        return False
    if s.type == "online" and not e.is_online:
        return False
    if s.type == "in_person" and e.is_online:
        return False
    if s.when != "any":
        start, end = discover.window(s.when, now)
        if (start is not None and e.event_datetime < start - timedelta(days=1)) or (end is not None and e.event_datetime >= end):
            return False
    if s.lat is not None and s.lng is not None:
        if e.is_online or e.lat is None or e.lng is None:
            return False
        if geo.km(s.lat, s.lng, e.lat, e.lng) > float(s.radius_km or 25):
            return False
    if s.q:
        text = " ".join(str(x or "") for x in (e.name, getattr(e, "about", None), e.location_name)).lower()
        if not all(w in text for w in discover.words_of(s.q.lower())):
            return False
    return True


async def match_event(session, event_id: int, now: Optional[datetime] = None) -> int:
    """Tell the people whose saved searches the event fits; how many."""
    from app.api.discover import service as discover
    from app.api.discover import upcoming
    from app.api.events.models import Events
    from app.api.users.models import Users
    from app.core.notifications import fanout

    now = now or _now()
    since = await upcoming.since(session, now)
    shown = await session.scalar(discover._event_ids(discover._conditions(now, since) + [Events.id == event_id]).limit(1))
    if shown is None:
        return 0  # a draft, hidden, over or gone: nothing to tell
    e = await session.get(Events, event_id)
    topics = await _event_topics(session, event_id)
    interests = await _event_interests(session, event_id)
    by_topic = SavedSearches.topic_ids.overlap(topics) if topics else None
    by_place = None
    if not e.is_online and e.lat is not None and e.lng is not None:
        band = MAX_RADIUS_KM / 111.0
        by_place = and_(func.cardinality(SavedSearches.topic_ids) == 0, SavedSearches.lat.isnot(None),
                        SavedSearches.lat.between(e.lat - band, e.lat + band))
    where = [w for w in (by_topic, by_place) if w is not None]
    if not where:
        return 0
    today = now.astimezone(IST).date()
    told: set[int] = set()
    after = None
    while True:
        q = select(SavedSearches).where(or_(*where)).order_by(SavedSearches.id).limit(PAGE)
        if after is not None:
            q = q.where(SavedSearches.id > after)
        rows = list((await session.scalars(q)).all())
        if not rows:
            break
        after = rows[-1].id
        hit = [s.id for s in rows if s.user_id != getattr(e, "created_by", None) and matches(s, e, set(topics), interests, now)]
        if hit:
            claimed = (await session.execute(
                update(SavedSearches).where(
                    SavedSearches.id.in_(hit),
                    or_(SavedSearches.last_notified_on.is_(None), SavedSearches.last_notified_on < today),
                    or_(SavedSearches.last_event_id.is_(None), SavedSearches.last_event_id != event_id),
                ).values(last_notified_on=today, last_event_id=event_id, last_notified_at=now)
                .returning(SavedSearches.user_id)
            )).scalars().all()
            told |= set(claimed)
            await session.commit()
        if len(rows) < PAGE:
            break
    if not told:
        return 0
    title, body = "A new event matches your search", e.name
    key = fanout.line_key(TYPE, event_id)
    data = {"event_id": event_id, "event_name": e.name}
    reached = await fanout.insert_for_audience(
        session, select(Users.id).where(Users.id.in_(sorted(told))), title=title, description=body, type=TYPE, data=data,
        from_club_id=e.club_id, event_id=event_id, once=True, line_key=key,
    )
    if reached:
        await fanout.enqueue_push(session, type=TYPE, event_id=event_id, title=title, body=body,
                                  data=fanout.with_line({"type": TYPE, "event_id": str(event_id)}, key))
    await session.commit()
    return len(told)


@jobs.handler(MATCH_JOB, max_attempts=4, timeout=600.0, concurrency=2)
async def _match_job(p: dict) -> None:
    async with jobs.scope() as s:
        await match_event(s, int(p["event_id"]))
