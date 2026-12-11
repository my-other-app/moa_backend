"""Batch 22: the app's Explore numbers (app redesign D2-D5).

- D2 `places`: each city the place sheet offers (app.core.cities, the same
  list as the website's city pages and the app's discover_cities.dart) with
  how many events are on within its radius, plus how many are online. Each
  is a capped count (service.capped_count: it stops at COUNT_CAP) on the
  events' cell index (service._within); the whole answer is kept for five
  minutes, shared, so a busy sheet costs nothing more.
- D3 `relax`: when a search finds nothing, what each filter on would find
  if it were taken off, one capped count each, only on a first page that
  came back empty.
- D4 topic `followers` (people who picked any of its interests, kept ten
  minutes per topic, one read on ix_user_interests_interest) and the signed-in
  reader's `following`.
- D5 `group` on /discover/clubs: "At {college}" for the reader's own
  college's clubs, else "Around {city}" with the place the list is for.
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Optional

from sqlalchemy import exists, func, select

from app.api.discover import cache, service, upcoming
from app.api.discover.service import now_utc

PLACES_TTL = 300.0
FOLLOWERS_TTL = 600.0


# ─── D2: per-place counts ──────────────────────────────────────────────────


async def _places(session, now: datetime) -> dict:
    from app.core.cities import CITIES

    since = await upcoming.since(session, now)
    out = []
    for c in CITIES:
        conds = service._conditions(now, since) + [service._within((c["lat"], c["lng"]), float(c["radius_km"]))]
        total, capped = await service.capped_count(session, service._event_ids(conds))
        out.append({"slug": c["slug"], "name": c["name"], "state": c["state"], "lat": c["lat"], "lng": c["lng"],
                    "radius_km": c["radius_km"], "upcoming": total, "upcoming_capped": capped})
    online, online_capped = await service.capped_count(
        session, service._event_ids(service._conditions(now, since, type_="online")))
    # Batch 25: everything upcoming, wherever it is (the sheet's "Everywhere").
    everywhere, everywhere_capped = await service.capped_count(session, service._event_ids(service._conditions(now, since)))
    return {"places": out, "online": online, "online_capped": online_capped,
            "everywhere": everywhere, "everywhere_capped": everywhere_capped}


async def places(session, now: Optional[datetime] = None) -> dict:
    now = now or now_utc()
    return await cache.kept(cache.shared, ("places",), _places, session, now, ttl=PLACES_TTL)


# ─── D3: what taking a filter off would find ───────────────────────────────

#: The filters, in the order the no-results screen lists them.
RELAXABLE = ("q", "when", "category", "topic", "type", "price", "radius")


async def relax(
    session, where: dict, *, q: Optional[str], when: str, category: Optional[int], type_: str, price: str,
    radius_km: float, from_: Optional[date], to: Optional[date], topic: Optional[str], interest: Optional[int],
    now: Optional[datetime] = None,
) -> list[dict]:
    """[{drop, total, total_capped}] for each filter that is on: `q` (the
    words), `when` (the day or dates), `category`, `topic` (or `interest`),
    `type`, `price`, `radius` (anywhere). Each count is every other filter
    kept and that one taken off."""
    from app.api.search import text as stext

    now = now or now_utc()
    since = await upcoming.since(session, now)
    q = await stext.normalise(session, q)
    days = service.date_range(from_, to) if (from_ is not None or to is not None) else None
    here = service._here(where)
    on = {
        "q": bool(service.words_of(q)),
        "when": when != "any" or days is not None,
        "category": category is not None,
        "topic": topic is not None or interest is not None,
        "type": type_ != "any",
        "price": price != "any",
        "radius": here is not None and type_ != "online" and radius_km > 0,
    }
    out = []
    for drop in RELAXABLE:
        if not on[drop]:
            continue
        conds = service._conditions(
            now, since,
            when="any" if drop == "when" else when,
            days=None if drop == "when" else days,
            category=None if drop == "category" else category,
            type_="any" if drop == "type" else type_,
            price="any" if drop == "price" else price,
            topic=None if drop == "topic" else topic,
            interest=None if drop == "topic" else interest,
        )
        if on["radius"] and drop != "radius":
            conds.append(service._within(here, radius_km))
        if on["q"] and drop != "q":
            conds.append(service._event_words(q))
        total, capped = await service.capped_count(session, service._event_ids(conds))
        out.append({"drop": drop, "total": total, "total_capped": capped})

    def kept(**change) -> list:
        """Every filter that is on, with `change` in place of its own."""
        args = dict(when=when, days=days, category=category, type_=type_, price=price, topic=topic, interest=interest)
        args.update(change)
        conds = service._conditions(now, since, **args)
        if on["radius"]:
            conds.append(service._within(here, radius_km))
        if on["q"]:
            conds.append(service._event_words(q))
        return conds

    # Batch 25: "any date this month" in place of the day or dates picked.
    if on["when"] and not (when == "this_month" and days is None):
        total, capped = await service.capped_count(session, service._event_ids(kept(when="this_month", days=None)))
        out.append({"drop": "when_month", "total": total, "total_capped": capped})
    # Batch 25: the interest widened to its topic.
    if interest is not None:
        from app.api.interests.models import Interests

        topic_id = await session.scalar(select(Interests.category_id).where(Interests.id == interest))
        if topic_id is not None:
            total, capped = await service.capped_count(
                session, service._event_ids(kept(interest=None, topic=str(topic_id))))
            out.append({"drop": "interest_to_topic", "total": total, "total_capped": capped, "topic_id": int(topic_id)})
    return out


# ─── D4: a topic's followers ───────────────────────────────────────────────


async def _followers(session, now, topic_id: int) -> int:
    from app.api.interests.models import Interests
    from app.api.users.models import UserInterests

    return int(await session.scalar(
        select(func.count(func.distinct(UserInterests.user_id)))
        .join(Interests, Interests.id == UserInterests.interest_id)
        .where(Interests.category_id == topic_id, Interests.is_deleted == False, UserInterests.is_deleted == False)  # noqa: E712
    ) or 0)


async def topic_followers(session, topic_id: int, now: Optional[datetime] = None) -> int:
    now = now or now_utc()

    async def build(s, at):
        return await _followers(s, at, topic_id)

    return await cache.kept(cache.shared, ("topic-followers", topic_id), build, session, now, ttl=FOLLOWERS_TTL)


async def topic_following(session, topic_id: int, user_id: int) -> bool:
    from app.api.interests.models import Interests
    from app.api.users.models import UserInterests

    return bool(await session.scalar(select(exists().where(
        UserInterests.user_id == user_id, UserInterests.is_deleted == False,  # noqa: E712
        UserInterests.interest_id == Interests.id, Interests.category_id == topic_id, Interests.is_deleted == False,  # noqa: E712
    ))))


# ─── D5: the clubs list's groups ───────────────────────────────────────────


async def club_groups(session, items: list[dict], where: dict, user_id: Optional[int]) -> None:
    """Sets `group` ("At CET" / "Around Kochi") and `group_kind` ("college"
    / "around") on each club card, in place. College: the club belongs to
    the reader's college (their profile's organisation); its short name, else
    its name. Around: the city of the place the list is for. Neither (signed
    out with no place): null. Two keyed reads: the reader's college, and the
    page's clubs' organisations."""
    from app.api.clubs.models import Clubs
    from app.api.orgs.models import Organizations
    from app.api.users.models import UserProfiles

    college_id, college = None, None
    if user_id is not None:
        row = (await session.execute(
            select(Organizations.id, Organizations.short_name, Organizations.name)
            .join(UserProfiles, UserProfiles.org_id == Organizations.id)
            .where(UserProfiles.user_id == user_id)
        )).first()
        if row is not None:
            college_id, college = row[0], (row[1] or row[2])
    orgs = {}
    ids = [i["id"] for i in items]
    if college_id is not None and ids:
        orgs = dict((await session.execute(select(Clubs.id, Clubs.org_id).where(Clubs.id.in_(ids)))).all())
    # Batch 23: whether the signed-in reader follows each club (one keyed read
    # on the follow links for the page); null signed out.
    following: set[int] = set()
    if user_id is not None and ids:
        from app.api.clubs.models import ClubUsersLink as F

        following = set((await session.scalars(select(F.club_id).where(
            F.user_id == user_id, F.club_id.in_(ids), F.is_following == True, F.is_deleted == False))).all())  # noqa: E712
    city = (where or {}).get("city")
    for item in items:
        item["is_following"] = (item["id"] in following) if user_id is not None else None
        if college_id is not None and orgs.get(item["id"]) == college_id:
            item["group"], item["group_kind"] = f"At {college}", "college"
        elif city:
            item["group"], item["group_kind"] = f"Around {city}", "around"
        else:
            item["group"], item["group_kind"] = None, None
