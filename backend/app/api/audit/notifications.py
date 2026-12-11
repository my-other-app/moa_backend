"""Every announcement the platform has pushed, across all clubs.

/clubs/notifications/history answers this for the calling club only, so an
admin could not see what had been sent to people's phones -- the one action in
the product that reaches a user's device and cannot be recalled.

Notifications are stored one row per recipient, so they are grouped back into
the send they came from, the same way the club-facing endpoint does: by title,
event and hour.

The platform's largest table: one row per person per push. So the page looks
back `days` (90 by default) rather than over everything ever sent, and the
groups are made once, with the page's total counted alongside (a window
count), rather than once to count them and again for the page.
"""
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.clubs.models import Clubs
from app.api.events.models import Events
from app.api.notifications.models import NotificationStatus, Notifications


#: A send to at least this many phones is a big one (batch 4 E, D32).
BIG_SEND = 1000


async def list_sent_announcements(
    session: AsyncSession,
    club_id: int | None = None,
    limit: int = 20,
    offset: int = 0,
    days: int = 90,
    big: Optional[bool] = None,
    q: Optional[str] = None,
    reported: Optional[bool] = None,
) -> tuple[list[dict], int]:
    """`big`: only sends to BIG_SEND phones or more (True), or fewer (False).

    Each row (batch 4 E, CA1/D32) also says: its club's id, its opened %,
    `reported` (open reports on the club or what it posted, now), whether the
    club is at its monthly announcements limit now (`at_limit`), and `big`.
    The extras are read for the page's clubs at once: one grouped count of
    reports, one of this month's sends, and each distinct club's plan
    (request-cached; at most a page of clubs)."""
    hour = func.date_trunc("hour", Notifications.created_at).label("hour")

    filters = [
        Notifications.type == "club_announcement",
        Notifications.is_deleted == False,
        Notifications.created_at >= datetime.now(timezone.utc) - timedelta(days=days),
    ]
    filters += _filters(club_id=club_id, q=q, reported=reported)

    # One row per send, counted in SQL rather than by loading every recipient
    # row into memory -- a single announcement to a large club is thousands.
    grouped = (
        select(
            Notifications.title,
            Notifications.description,
            Notifications.event_id,
            Notifications.from_club_id,
            hour,
            func.count().label("sent_count"),
            func.count()
            .filter(Notifications.status == NotificationStatus.read)
            .label("read_count"),
            func.min(Notifications.created_at).label("created_at"),
            func.count().over().label("total"),
        )
        .where(*filters)
        .group_by(
            Notifications.title,
            Notifications.description,
            Notifications.event_id,
            Notifications.from_club_id,
            hour,
        )
        .order_by(func.min(Notifications.created_at).desc())
    )
    if big is not None:
        grouped = grouped.having(func.count() >= BIG_SEND if big else func.count() < BIG_SEND)

    rows = (await session.execute(grouped.limit(limit).offset(offset))).all()
    if rows:
        total = int(rows[0].total)
    elif offset:  # past the last page, no row carries it
        total = int(await session.scalar(select(func.count()).select_from(grouped.subquery())) or 0)
    else:
        total = 0

    event_ids = {r.event_id for r in rows if r.event_id}
    club_ids = {r.from_club_id for r in rows if r.from_club_id}

    events = (
        {
            e.id: e.name
            for e in await session.scalars(
                select(Events).where(Events.id.in_(event_ids))
            )
        }
        if event_ids
        else {}
    )
    clubs = (
        {
            c.id: c.name
            for c in await session.scalars(
                select(Clubs).where(Clubs.id.in_(club_ids))
            )
        }
        if club_ids
        else {}
    )

    reported = await _open_reports(session, club_ids)
    at_limit = await _at_limit(session, club_ids)

    return [
        {
            "title": row.title,
            "description": row.description,
            "event_id": row.event_id,
            "event_name": events.get(row.event_id),
            "club_id": row.from_club_id,
            "club_name": clubs.get(row.from_club_id),
            "sent_count": row.sent_count,
            "read_count": row.read_count,
            "opened_pct": round(100.0 * row.read_count / row.sent_count, 1) if row.sent_count else None,
            "big": row.sent_count >= BIG_SEND,
            "reported": reported.get(row.from_club_id, 0),
            "at_limit": at_limit.get(row.from_club_id, False),
            "created_at": row.created_at,
        }
        for row in rows
    ], total


def _like(text: str) -> str:
    return "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _filters(*, club_id=None, q=None, reported=None) -> list:
    """Batch 23 (CA1): `q` words in the club's name, the title or the
    message; `reported` sends by clubs with open reports now (true), or
    without (false)."""
    from sqlalchemy import or_

    from app.api.reports.models import ContentReports as R

    out = []
    if club_id is not None:
        out.append(Notifications.from_club_id == club_id)
    text = (q or "").strip()[:80]
    if text:
        like = _like(text)
        clubs = select(Clubs.id).where(Clubs.name.ilike(like, escape="\\"))
        out.append(or_(Notifications.title.ilike(like, escape="\\"), Notifications.description.ilike(like, escape="\\"),
                       Notifications.from_club_id.in_(clubs)))
    if reported is not None:
        open_ = select(R.club_id).where(R.status == "open", R.club_id.isnot(None))
        out.append(Notifications.from_club_id.in_(open_) if reported else Notifications.from_club_id.notin_(open_))
    return out


def _sends(filters: list):
    hour = func.date_trunc("hour", Notifications.created_at)
    return (
        select(
            Notifications.from_club_id.label("club_id"),
            func.count().label("sent"),
            func.count().filter(Notifications.status == NotificationStatus.read).label("read"),
        )
        .where(*filters)
        .group_by(Notifications.title, Notifications.description, Notifications.event_id, Notifications.from_club_id, hour)
    )


#: How many clubs' plans the summary asks for "at their limit" (each is a plan read).
AT_LIMIT_CLUBS_MAX = 200


async def summary(session, *, club_id=None, days: int = 90, q=None, reported=None, big=None) -> dict:
    """Batch 23 (CA1's KPIs) over the whole range, not the page:
    clubs that sent, people reached (phones sent to), the change on the
    same length of time just before (%), the median opened % per send, the
    clubs at their plan's monthly announcements limit now, and
    `limit_per_day` (always null: club announcements have a monthly limit per
    plan, no daily one). Two grouped reads over the sends."""
    now = datetime.now(timezone.utc)
    base = [Notifications.type == "club_announcement", Notifications.is_deleted == False]  # noqa: E712
    base += _filters(club_id=club_id, q=q, reported=reported)

    def having(stmt):
        if big is None:
            return stmt
        return stmt.having(func.count() >= BIG_SEND if big else func.count() < BIG_SEND)

    window = [Notifications.created_at >= now - timedelta(days=days)]
    sends = having(_sends(base + window)).subquery()
    pct = 100.0 * sends.c.read / func.nullif(sends.c.sent, 0)
    row = (await session.execute(select(
        func.count(func.distinct(sends.c.club_id)), func.coalesce(func.sum(sends.c.sent), 0),
        func.percentile_cont(0.5).within_group(pct),
    ))).one()
    before = [Notifications.created_at >= now - timedelta(days=2 * days), Notifications.created_at < now - timedelta(days=days)]
    prev = having(_sends(base + before)).subquery()
    earlier = int(await session.scalar(select(func.coalesce(func.sum(prev.c.sent), 0))) or 0)
    reached = int(row[1] or 0)
    club_ids = set((await session.scalars(
        select(sends.c.club_id).where(sends.c.club_id.isnot(None)).distinct().limit(AT_LIMIT_CLUBS_MAX))).all())
    at_limit = await _at_limit(session, club_ids)
    return {
        "clubs": int(row[0] or 0),
        "reached": reached,
        "reached_change_pct": round(100.0 * (reached - earlier) / earlier, 1) if earlier else None,
        "opened_median_pct": round(float(row[2]), 1) if row[2] is not None else None,
        "clubs_at_limit": sum(1 for v in at_limit.values() if v),
        "limit_per_day": None,
    }


async def _open_reports(session, club_ids: set) -> dict[int, int]:
    """Open reports on each club or on what it posted (ix_content_reports_club_open)."""
    from app.api.reports.models import ContentReports as R

    if not club_ids:
        return {}
    rows = (await session.execute(
        select(R.club_id, func.count()).where(R.club_id.in_(club_ids), R.status == "open").group_by(R.club_id)
    )).all()
    return {c: int(n) for c, n in rows}


async def _at_limit(session, club_ids: set) -> dict[int, bool]:
    """Whether each club has used its plan's announcements this month. The
    sends are counted for every club at once (the dashboard's rule: one
    title, body and event in a minute is one send); the cap is each club's
    own plan (gates.entitlements, once per club per request)."""
    from app.api.subscriptions import gates, service as subs

    if not club_ids:
        return {}
    caps = {}
    for cid in club_ids:
        cap = (await gates.entitlements(session, cid)).limit("announcements_per_month")
        if cap is not None:
            caps[cid] = cap
    if not caps:
        return {}
    one_send = func.concat_ws("|", Notifications.title, Notifications.description, Notifications.event_id,
                              func.date_trunc("minute", Notifications.created_at))
    rows = (await session.execute(
        select(Events.club_id, func.count(func.distinct(one_send)))
        .join(Events, Events.id == Notifications.event_id)
        .where(Events.club_id.in_(list(caps)), Notifications.type == "club_announcement",
               Notifications.is_deleted == False, Notifications.created_at >= subs.month_start())  # noqa: E712
        .group_by(Events.club_id)
    )).all()
    used = {c: int(n) for c, n in rows}
    return {cid: used.get(cid, 0) >= cap for cid, cap in caps.items()}
