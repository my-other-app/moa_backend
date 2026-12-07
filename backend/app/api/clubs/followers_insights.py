"""The club's followers, as the followers page needs them.

A follower is more than a name and a date: how many of the club's events
they signed up for and came to, when they were last seen, where they are
from, what they care about, and which link brought them. Above the list,
the audience as a whole: how it grows, how much of it turns up, where it
comes from, and what it is interested in.

Everything is worked out in SQL: the list filters, sorts and pages in the
database (keyset on ix_club_users_followers for newest/oldest), the segment
counts and the insights are aggregates, and only one page of followers is
ever loaded as objects. The export streams from a cursor to a file.
"""
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import and_, case, func, literal, or_, select
from sqlalchemy.orm import joinedload, selectinload

from app.api import hot_reads
from app.api.clubs.models import ClubUsersLink
from app.api.discover import cursor as cursors
from app.api.events.models import EventRegistrationsLink, Events
from app.api.interests.models import Interests
from app.api.links.models import TrackingLinks
from app.api.orgs.models import Organizations
from app.api.users.models import UserInterests, UserProfiles, Users

SEGMENTS = ("all", "new", "regulars", "once", "never", "quiet")
SORTS = ("newest", "oldest", "active", "name")
NEW_DAYS = 30
QUIET_DAYS = 90
COUNTS_SECONDS = 30.0
CURSOR_KIND = "followers-page"
C = ClubUsersLink
R = EventRegistrationsLink


def _display_name(user: Users) -> str:
    p = user.profile
    return (p.full_name if p and p.full_name else None) or user.full_name or user.username or "Someone"


def _avatar(user: Users):
    p = user.profile
    if p is None:
        return None
    return p.profile_pic or (p.avatar.image if p.avatar else None)


def _act(club_id: int, now: datetime):
    """Per person: registrations with the club, how many they came to, the
    last one, and how many are for events ahead. One GROUP BY in SQL."""
    return (
        select(
            R.user_id.label("uid"),
            func.count().label("regs"),
            func.count().filter(R.is_attended == True).label("came"),  # noqa: E712
            func.max(R.created_at).label("last"),
            func.count().filter(Events.event_datetime > now).label("ahead"),
        )
        .join(Events, Events.id == R.event_id)
        .where(Events.club_id == club_id, Events.is_deleted == False, R.is_deleted == False)  # noqa: E712
        .group_by(R.user_id)
        .subquery("act")
    )


def _live(club_id: int):
    return [C.club_id == club_id, C.is_following == True, C.is_deleted == False]  # noqa: E712


def _seg(act, now: datetime) -> dict:
    """Each segment as a SQL condition over a follower row and its activity."""
    came = func.coalesce(act.c.came, 0)
    ahead = func.coalesce(act.c.ahead, 0)
    seen = func.coalesce(act.c.last, C.created_at)
    return {
        "new": C.created_at >= now - timedelta(days=NEW_DAYS),
        "regulars": came >= 2,
        "once": came == 1,
        "never": came == 0,
        "quiet": and_(seen < now - timedelta(days=QUIET_DAYS), ahead == 0),
    }


def _like(term: str) -> str:
    t = term.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{t}%"


def _search(term: str):
    """Name (profile or account), username, or organisation contains the term."""
    pat = _like(term)
    in_profile = (
        select(literal(1))
        .select_from(UserProfiles)
        .outerjoin(Organizations, Organizations.id == UserProfiles.org_id)
        .where(UserProfiles.user_id == Users.id, or_(UserProfiles.full_name.ilike(pat), Organizations.name.ilike(pat)))
        .exists()
    )
    return or_(Users.full_name.ilike(pat), Users.username.ilike(pat), in_profile)


def _name_key():
    profile_name = (
        select(UserProfiles.full_name).where(UserProfiles.user_id == Users.id, UserProfiles.full_name != "")
        .order_by(UserProfiles.id).limit(1).scalar_subquery()
    )
    return func.lower(func.coalesce(profile_name, func.nullif(Users.full_name, ""), Users.username, "Someone"))


async def _counts(session, club_id: int) -> dict:
    """How many followers are in each segment: one aggregate, kept a few seconds."""

    async def build():
        now = datetime.now(timezone.utc)
        act = _act(club_id, now)
        seg = _seg(act, now)
        q = (
            select(func.count(), *[func.count().filter(seg[s]) for s in SEGMENTS[1:]])
            .select_from(C).join(Users, Users.id == C.user_id).outerjoin(act, act.c.uid == C.user_id)
            .where(*_live(club_id))
        )
        row = (await session.execute(q)).one()
        return {s: int(n) for s, n in zip(SEGMENTS, row)}

    return await hot_reads.kept(("followers-counts", club_id), COUNTS_SECONDS, build)


async def _activity(session, club_id: int, user_ids: list[int]) -> dict[int, dict]:
    """The activity of one page's people only."""
    out = {u: dict(registrations=0, attended=0, last_registered_at=None, upcoming=0) for u in user_ids}
    if not user_ids:
        return out
    now = datetime.now(timezone.utc)
    q = (
        select(R.user_id, func.count(), func.count().filter(R.is_attended == True), func.max(R.created_at), func.count().filter(Events.event_datetime > now))  # noqa: E712
        .join(Events, Events.id == R.event_id)
        .where(R.user_id.in_(user_ids), R.is_deleted == False, Events.club_id == club_id, Events.is_deleted == False)  # noqa: E712
        .group_by(R.user_id)
    )
    for uid, regs, came, last, ahead in (await session.execute(q)).all():
        out[uid].update(registrations=regs, attended=came, last_registered_at=last, upcoming=ahead)
    return out


def _segment_of(followed_at, act: dict, now: datetime) -> list[str]:
    tags = []
    if followed_at and now - followed_at <= timedelta(days=NEW_DAYS):
        tags.append("new")
    if act["attended"] >= 2:
        tags.append("regulars")
    elif act["attended"] == 1:
        tags.append("once")
    else:
        tags.append("never")
    seen = act["last_registered_at"] or followed_at
    if seen and now - seen > timedelta(days=QUIET_DAYS) and act["upcoming"] == 0:
        tags.append("quiet")
    return tags


async def _hydrate(session, club_id: int, link_ids: list[int]) -> list[dict]:
    """One page of followers, in the order given, as the page shows them."""
    if not link_ids:
        return []
    q = (
        select(C).where(C.id.in_(link_ids))
        .options(joinedload(C.user).options(joinedload(Users.profile).options(joinedload(UserProfiles.avatar), joinedload(UserProfiles.org)), selectinload(Users.interests)))
    )
    by_id = {l.id: l for l in (await session.scalars(q)).unique().all()}
    links = [by_id[i] for i in link_ids if i in by_id and by_id[i].user is not None]
    acts = await _activity(session, club_id, [l.user_id for l in links])
    tl = {l.tracking_link_id for l in links if l.tracking_link_id}
    sources = {}
    if tl:
        sources = dict((await session.execute(select(TrackingLinks.id, TrackingLinks.name).where(TrackingLinks.id.in_(tl)))).all())
    now = datetime.now(timezone.utc)
    rows = []
    for l in links:
        u, act, p = l.user, acts[l.user_id], l.user.profile
        rows.append(dict(
            user=dict(id=u.id, full_name=_display_name(u), username=u.username, avatar=_avatar(u)),
            org=(p.org.name if p and p.org else None),
            interests=[i.name for i in (u.interests or [])][:4],
            followed_at=l.created_at,
            source=sources.get(l.tracking_link_id) if l.tracking_link_id else None,
            registrations=act["registrations"], attended=act["attended"],
            last_registered_at=act["last_registered_at"], upcoming=act["upcoming"],
            segments=_segment_of(l.created_at, act, now),
        ))
    return rows


async def list_followers(
    session, club_id: int, *, segment: str = "all", search: Optional[str] = None, sort: str = "newest",
    limit: int = 24, offset: int = 0, after: Optional[str] = None,
) -> tuple[list, int, dict, Optional[str]]:
    """One page of followers: (rows, total matching, segment counts, next cursor).

    WHERE, ORDER BY and LIMIT run in SQL. Newest/oldest pages walk
    ix_club_users_followers; `after` (the `next_after` of the page before)
    starts after a follower, with no OFFSET. The other sorts page by offset.
    Activity is joined only when the segment or the sort needs it."""
    now = datetime.now(timezone.utc)
    term = (search or "").strip()
    need_act = segment in ("regulars", "once", "never", "quiet") or sort == "active"
    act = _act(club_id, now) if need_act else None
    where = list(_live(club_id))
    if segment == "new":
        where.append(C.created_at >= now - timedelta(days=NEW_DAYS))
    elif segment != "all":
        where.append(_seg(act, now)[segment])
    if term:
        where.append(_search(term))

    q = select(C.id, C.created_at).select_from(C).join(Users, Users.id == C.user_id)
    if act is not None:
        q = q.outerjoin(act, act.c.uid == C.user_id)
    q = q.where(*where)

    keyset = sort in ("newest", "oldest")
    desc = sort == "newest"
    if keyset:
        keys = [(C.created_at, desc), (C.id, desc)]
        start = cursors.decode(after, f"{CURSOR_KIND}-{sort}", ["dt", "int"])
        if start is not None:
            q = q.where(cursors.after(keys, start))
            offset = 0
        order = [C.created_at.desc(), C.id.desc()] if desc else [C.created_at.asc(), C.id.asc()]
    elif sort == "active":
        order = [func.coalesce(act.c.came, 0).desc(), func.coalesce(act.c.regs, 0).desc(), act.c.last.desc().nulls_last(), C.id.desc()]
    else:
        order = [_name_key().asc(), C.id.asc()]
    page = (await session.execute(q.order_by(*order).offset(offset).limit(limit + 1))).all()
    more = len(page) > limit
    page = page[:limit]

    counts = await _counts(session, club_id)
    if term:
        total = int(await session.scalar(select(func.count()).select_from(q.subquery())) or 0)
    else:
        total = counts[segment]
    next_after = None
    if keyset and more and page:
        next_after = cursors.encode(f"{CURSOR_KIND}-{sort}", [page[-1][1], page[-1][0]])
    rows = await _hydrate(session, club_id, [r[0] for r in page])
    return rows, total, counts, next_after


def _months(now: datetime) -> list[str]:
    months, y, m = [], now.year, now.month
    for _ in range(12):
        months.append(f"{y:04d}-{m:02d}")
        y, m = (y - 1, 12) if m == 1 else (y, m - 1)
    return months[::-1]


async def _top(session, club_id: int, label, joins, limit: int) -> list[dict]:
    q = select(label.label("name"), func.count().label("n")).select_from(C).join(Users, Users.id == C.user_id)
    for target, on in joins:
        q = q.outerjoin(target, on)
    q = q.where(*_live(club_id), label.isnot(None)).group_by(label).order_by(func.count().desc(), label.asc()).limit(limit)
    return [dict(name=n, count=int(c)) for n, c in (await session.execute(q)).all()]


async def insights(session, club_id: int) -> dict:
    """The audience above the list: every figure an aggregate in SQL."""
    now = datetime.now(timezone.utc)
    act = _act(club_id, now)
    seg = _seg(act, now)
    came = func.coalesce(act.c.came, 0)
    head = (
        select(
            func.count(), *[func.count().filter(seg[s]) for s in SEGMENTS[1:]],
            func.count().filter(and_(C.created_at < now - timedelta(days=NEW_DAYS), C.created_at >= now - timedelta(days=2 * NEW_DAYS))),
            func.count().filter(came >= 1),
            func.count().filter(func.coalesce(act.c.ahead, 0) > 0),
        )
        .select_from(C).join(Users, Users.id == C.user_id).outerjoin(act, act.c.uid == C.user_id)
        .where(*_live(club_id))
    )
    row = (await session.execute(head)).one()
    segs = {s: int(n) for s, n in zip(SEGMENTS, row[:6])}
    total, new, prev_new, came_n, ahead_n = segs["all"], segs["new"], int(row[6]), int(row[7]), int(row[8])

    months = _months(now)
    first = datetime(int(months[0][:4]), int(months[0][5:]), 1, tzinfo=timezone.utc)
    month = func.to_char(func.timezone("UTC", C.created_at), "YYYY-MM")
    g = select(
        case((C.created_at < first, literal("before")), else_=month).label("k"), func.count()
    ).select_from(C).join(Users, Users.id == C.user_id).where(*_live(club_id)).group_by("k")
    joined = {k: int(n) for k, n in (await session.execute(g)).all()}
    growth, running = [], joined.get("before", 0)
    for k in months:
        running += joined.get(k, 0)
        growth.append(dict(month=k, joined=joined.get(k, 0), total=running))

    org = func.coalesce(Organizations.name, "Not given")
    by_org = await _top(session, club_id, org, [
        (UserProfiles, and_(UserProfiles.user_id == Users.id, UserProfiles.is_deleted == False)),  # noqa: E712
        (Organizations, Organizations.id == UserProfiles.org_id),
    ], 6)
    interests = await _top(session, club_id, Interests.name, [
        (UserInterests, UserInterests.user_id == Users.id), (Interests, Interests.id == UserInterests.interest_id),
    ], 8)
    source = func.coalesce(TrackingLinks.name, "On the app")
    sources = await _top(session, club_id, source, [(TrackingLinks, TrackingLinks.id == C.tracking_link_id)], 6)
    upcoming_event = await session.scalar(
        select(Events).where(Events.club_id == club_id, Events.is_deleted == False, Events.event_datetime > now).order_by(Events.event_datetime.asc()).limit(1)  # noqa: E712
    )
    return dict(
        total=total, new=new, new_delta=(new - prev_new) if (new or prev_new) else None,
        came=came_n, regulars=segs["regulars"], registered_ahead=ahead_n, quiet=segs["quiet"],
        next_event=dict(id=upcoming_event.id, name=upcoming_event.name) if upcoming_event else None,
        growth=growth, by_org=by_org, interests=interests, sources=sources,
        segments={s: segs[s] for s in SEGMENTS if s != "all"} | {"all": total},
        generated_at=now,
    )


EXPORT_HEADERS = ["name", "username", "organisation", "followed_on", "registrations", "came", "last_registered", "interests", "source"]
EXPORT_BATCH = 2000


async def export_rows(session, club_id: int, *, segment: str = "all"):
    """The followers in a segment, newest first, a row each (typed: the days
    as dates, the counts as numbers), off a server-side cursor a batch at a
    time; each batch's interests come in one query. The CSV and the workbook
    are both written from it."""
    now = datetime.now(timezone.utc)
    act = _act(club_id, now)
    where = list(_live(club_id))
    if segment != "all":
        where.append(_seg(act, now)[segment])
    pname = func.coalesce(func.nullif(UserProfiles.full_name, ""), func.nullif(Users.full_name, ""), Users.username, "Someone")
    q = (
        select(
            C.id, Users.id, pname, Users.username, Organizations.name, C.created_at,
            func.coalesce(act.c.regs, 0), func.coalesce(act.c.came, 0), act.c.last, TrackingLinks.name,
        )
        .select_from(C).join(Users, Users.id == C.user_id)
        .outerjoin(act, act.c.uid == C.user_id)
        .outerjoin(UserProfiles, and_(UserProfiles.user_id == Users.id, UserProfiles.is_deleted == False))  # noqa: E712
        .outerjoin(Organizations, Organizations.id == UserProfiles.org_id)
        .outerjoin(TrackingLinks, TrackingLinks.id == C.tracking_link_id)
        .where(*where)
        .order_by(C.created_at.desc(), C.id.desc())
        .execution_options(yield_per=EXPORT_BATCH)
    )
    result = await session.stream(q)
    async for batch in result.partitions(EXPORT_BATCH):
        uids = list({r[1] for r in batch})
        names: dict[int, list[str]] = {}
        iq = select(UserInterests.user_id, Interests.name).join(Interests, Interests.id == UserInterests.interest_id).where(UserInterests.user_id.in_(uids)).order_by(UserInterests.user_id, UserInterests.id)
        for uid, name in (await session.execute(iq)).all():
            names.setdefault(uid, []).append(name)
        seen = set()
        for _lid, uid, name, username, org, followed, regs, came, last, source in batch:
            if _lid in seen:
                continue
            seen.add(_lid)
            yield [
                name, username or "", org or "", followed.date() if followed else "",
                int(regs), int(came), last.date() if last else "", "; ".join(names.get(uid, [])[:4]), source or "",
            ]


async def export_csv(session, club_id: int, *, segment: str = "all") -> str:
    """The rows as a CSV file on disk; the caller sends it with
    csv_export.csv_response, which removes it."""
    from app.core.utils import csv_export

    return await csv_export.write_csv(export_rows(session, club_id, segment=segment), headers=EXPORT_HEADERS, prefix="followers-")


async def export_xlsx(session, club_id: int, *, segment: str = "all") -> str:
    """The same rows as an .xlsx file on disk; the caller sends it and
    removes it (app/core/utils/spreadsheet.py)."""
    from app.core.utils import spreadsheet

    return await spreadsheet.write_xlsx(export_rows(session, club_id, segment=segment), title="Followers", headers=EXPORT_HEADERS)


__all__ = ["list_followers", "insights", "export_csv", "export_xlsx", "SEGMENTS", "SORTS"]
