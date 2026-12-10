"""The daily follower digest (batch 19).

Once a day, people who follow a club get one email listing the clubs' newly
published public events since their last digest: one email per person across
every club they follow. It is marketing (club_optouts: audience FOLLOWERS):
each club's section carries that club's unsubscribe link, the mail carries a
one-click List-Unsubscribe for every club in it, and clubs the person
unsubscribed from are left out.

**When.** The email sweep's minute (emails.service.sweep_loop, under its lock)
calls `plan_if_due`: from SEND_HOUR in India, once a day (the `scheduled_runs`
row "follower_digest"). The run covers events published in (the last run's
end, now]; the first run looks back a day.

**How (the send queue).**
1. `follower_digest.plan` (a job): the clubs with an event in the window
   (ix_events_shown_published), then each one's followers a page at a time by
   user id (ix_club_users_link_following), a `follower_digest.send` job per
   page. A long run hands itself on to a fresh plan job (PLAN_PAGES pages a
   job). Every job has a dedupe key.
2. `follower_digest.send` (a job, PAGE people): for each person, read in a
   few keyed reads for the whole page, the events of every club they follow
   published since their last digest (or the run's start), not yet started,
   that they are not registered for, from clubs they did not unsubscribe
   from, follow without muting and do not hide. One `follower_digests` row
   per person and day (unique): a second page holding the same person (they
   follow two clubs with news), a retry or a restart writes nothing more. The
   row is claimed before it is sent and the provider gets the idempotency key
   `follower-digest:{user}:{day}`.

**Who is skipped.** No email; an address nobody verified (a password account
that never typed its code back; Google, Apple and code sign-ins are
verified); a suppressed (bounced, complained) address; a suspended, deleted
or guest account. Nothing new: no row, no email.
"""
from __future__ import annotations

import asyncio
import html as html_mod
import logging
from datetime import date, datetime, timedelta, timezone
from typing import Optional
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.api.club_optouts import service as optouts
from app.api.club_optouts.models import ClubEmailOptOuts
from app.api.clubs.models import Clubs, ClubUsersLink
from app.api.events.models import EventRegistrationsLink, Events
from app.api.follower_digest.models import FollowerDigests
from app.api.users.models import UserTypes, Users
from app.config import settings
from app.core import jobs, public_urls
from app.core.mail import links

logger = logging.getLogger(__name__)

INDIA = ZoneInfo("Asia/Kolkata")
#: The hour (India) from which the day's digest goes.
SEND_HOUR = 9
RUN = "follower_digest"
PLAN_JOB = "follower_digest.plan"
SEND_JOB = "follower_digest.send"
#: The first run's look back, and the furthest any digest looks back.
FIRST_WINDOW = timedelta(days=1)
LOOKBACK = timedelta(days=7)
#: People a send job; pages a plan job.
PAGE = 200
PLAN_PAGES = 50
#: What one email lists at most.
MAX_CLUBS = 10
MAX_PER_CLUB = 5
#: A claimed row whose send never finished (the process stopped) is taken again after this.
STALE = timedelta(minutes=10)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat()


def _at(value: str) -> datetime:
    return datetime.fromisoformat(value)


def _shown():
    """A public event, as the public site lists it."""
    from app.api.closeout.models import EventStatus

    return [
        Events.is_deleted == False,  # noqa: E712
        Events.lifecycle.in_((EventStatus.published, EventStatus.live)),
        Events.hidden_from_discovery == False,  # noqa: E712
        Events.is_test == False,  # noqa: E712
        Events.club_id.isnot(None),
        Clubs.listed == True, Clubs.is_verified == True, Clubs.is_deleted == False,  # noqa: E712
    ]


# ─── Once a day ─────────────────────────────────────────────────────────


async def plan_if_due(session, now: Optional[datetime] = None) -> Optional[dict]:
    """From SEND_HOUR in India, once a day: the run's window, and its plan job.
    None when not due. Committed."""
    from app.api.models import ScheduledRuns

    now = now or _now()
    local = now.astimezone(INDIA)
    if local.hour < SEND_HOUR:
        return None
    day = local.date()
    row = (await session.execute(select(ScheduledRuns.started_at, ScheduledRuns.result).where(ScheduledRuns.name == RUN))).first()
    if row is not None and row[0] is not None and row[0].astimezone(INDIA).date() >= day:
        return None
    previous = (row[1] or {}).get("until") if row is not None else None
    since = max(_at(previous), now - LOOKBACK) if previous else now - FIRST_WINDOW
    result = {"day": day.isoformat(), "since": _iso(since), "until": _iso(now)}
    stmt = pg_insert(ScheduledRuns.__table__).values(name=RUN, started_at=now, finished_at=now, result=result)
    await session.execute(stmt.on_conflict_do_update(index_elements=["name"], set_={"started_at": now, "finished_at": now, "result": result}))
    await jobs.enqueue(session, PLAN_JOB, {**result, "club_after": 0, "user_after": 0}, dedupe_key=f"follower_digest_plan:{day}:0:0")
    await session.commit()
    return result


async def candidate_clubs(session, since: datetime, until: datetime, *, from_club: int = 0) -> list[int]:
    """Clubs with a public event published in (since, until] that has not started."""
    rows = await session.scalars(
        select(Events.club_id).join(Clubs, Clubs.id == Events.club_id)
        .where(*_shown(), Events.published_at > since, Events.published_at <= until, Events.event_datetime > until, Events.club_id >= from_club)
        .group_by(Events.club_id).order_by(Events.club_id)
    )
    return list(rows.all())


async def plan(session, p: dict) -> dict:
    """One plan job: send jobs for the candidate clubs' followers, a page each,
    from (club_after, user_after); past PLAN_PAGES pages, the rest to a new plan job."""
    since, until = _at(p["since"]), _at(p["until"])
    club_after, user_after = int(p.get("club_after") or 0), int(p.get("user_after") or 0)
    base = {"day": p["day"], "since": p["since"], "until": p["until"]}
    pages = 0
    for club_id in await candidate_clubs(session, since, until, from_club=club_after):
        after = user_after if club_id == club_after else 0
        while True:
            ids = list((await session.scalars(
                select(ClubUsersLink.user_id)
                .where(ClubUsersLink.club_id == club_id, ClubUsersLink.is_following == True, ClubUsersLink.is_deleted == False,  # noqa: E712
                       ClubUsersLink.user_id > after)
                .order_by(ClubUsersLink.user_id).limit(PAGE)
            )).all())
            if not ids:
                break
            await jobs.enqueue(session, SEND_JOB, {**base, "user_ids": ids}, dedupe_key=f"follower_digest:{p['day']}:{club_id}:{ids[0]}")
            after = ids[-1]
            pages += 1
            if pages >= PLAN_PAGES:
                await jobs.enqueue(session, PLAN_JOB, {**base, "club_after": club_id, "user_after": after},
                                   dedupe_key=f"follower_digest_plan:{p['day']}:{club_id}:{after}")
                await session.commit()
                return {"pages": pages, "more": True}
            if len(ids) < PAGE:
                break
    await session.commit()
    return {"pages": pages, "more": False}


# ─── One page of people ─────────────────────────────────────────────────


def _verified(u: Users) -> bool:
    return bool(u.email_verified)


async def build(session, day: date, run_since: datetime, until: datetime, user_ids: list[int]) -> int:
    """Today's rows for these people (those with news and none yet today):
    events not started at the run's cut (`until`). Returns how many were
    written. Committed."""
    from app.core.mail import suppression

    ids = sorted({int(u) for u in user_ids})
    if not ids:
        return 0
    have = set((await session.scalars(select(FollowerDigests.user_id).where(FollowerDigests.user_id.in_(ids), FollowerDigests.day == day))).all())
    people = [u for u in (await session.scalars(
        select(Users).where(Users.id.in_([i for i in ids if i not in have]), Users.user_type == UserTypes.app_user,
                            Users.is_deleted == False, Users.is_active == True)  # noqa: E712
    )).all() if (u.email or "").strip() and _verified(u)]
    if not people:
        return 0
    blocked = await suppression.reasons(session, [u.email for u in people])
    people = [u for u in people if suppression.normal(u.email) not in blocked]
    if not people:
        return 0
    pid = [u.id for u in people]
    last = dict((await session.execute(
        select(FollowerDigests.user_id, func.max(FollowerDigests.window_end))
        .where(FollowerDigests.user_id.in_(pid), FollowerDigests.day >= (until - LOOKBACK - timedelta(days=1)).date())
        .group_by(FollowerDigests.user_id)
    )).all())
    floor = until - LOOKBACK
    since_of = {u: max(last.get(u) or run_since, floor) for u in pid}
    follows: dict[int, set[int]] = {}
    for uid, cid in (await session.execute(
        select(ClubUsersLink.user_id, ClubUsersLink.club_id).where(
            ClubUsersLink.user_id.in_(pid), ClubUsersLink.is_following == True, ClubUsersLink.is_deleted == False,  # noqa: E712
            ClubUsersLink.is_muted == False, ClubUsersLink.is_hidden == False)  # noqa: E712
    )).all():
        follows.setdefault(uid, set()).add(cid)
    club_ids = sorted({c for cs in follows.values() for c in cs})
    if not club_ids:
        return 0
    rows = (await session.execute(
        select(Events.id, Events.club_id, Events.name, Events.slug, Events.event_datetime, Events.is_online, Events.location_name,
               Events.city_name, Events.published_at, Clubs.name, Clubs.slug)
        .join(Clubs, Clubs.id == Events.club_id)
        .where(*_shown(), Events.club_id.in_(club_ids), Events.published_at > min(since_of.values()), Events.published_at <= until,
               Events.event_datetime > until)
        .order_by(Events.club_id, Events.event_datetime, Events.id)
    )).all()
    if not rows:
        return 0
    by_club: dict[int, list] = {}
    for r in rows:
        by_club.setdefault(r[1], []).append(r)
    hashes = {u.id: optouts.email_hash(u.email) for u in people}
    out_of = set((await session.execute(
        select(ClubEmailOptOuts.club_id, ClubEmailOptOuts.email_hash)
        .where(ClubEmailOptOuts.club_id.in_(list(by_club)), ClubEmailOptOuts.email_hash.in_(list(hashes.values())))
    )).all())
    going = set((await session.execute(
        select(EventRegistrationsLink.user_id, EventRegistrationsLink.event_id)
        .where(EventRegistrationsLink.user_id.in_(pid), EventRegistrationsLink.event_id.in_([r[0] for r in rows]),
               EventRegistrationsLink.is_deleted == False)  # noqa: E712
    )).all())
    written = 0
    for u in people:
        since = since_of[u.id]
        clubs = []
        for cid in sorted(follows.get(u.id, ())):
            if (cid, hashes[u.id]) in out_of:
                continue
            evs = [r for r in by_club.get(cid, ()) if r[8] is not None and r[8] > since and (u.id, r[0]) not in going]
            if not evs:
                continue
            clubs.append({
                "club_id": cid, "name": evs[0][9], "slug": evs[0][10], "more": max(0, len(evs) - MAX_PER_CLUB),
                "events": [{"id": r[0], "name": r[2], "slug": r[3], "starts_at": _iso(r[4]), "online": bool(r[5]),
                            "where": r[6] or r[7] or None} for r in evs[:MAX_PER_CLUB]],
            })
        if not clubs:
            continue
        clubs.sort(key=lambda c: (-(len(c["events"]) + c["more"]), c["name"] or ""))
        res = await session.execute(
            pg_insert(FollowerDigests.__table__)
            .values(user_id=u.id, day=day, window_start=since, window_end=until, clubs=clubs[:MAX_CLUBS], status="pending")
            .on_conflict_do_nothing(index_elements=["user_id", "day"])
        )
        written += res.rowcount or 0
    await session.commit()
    return written


def unsubscribe_all_url(digest_id: int, address: str) -> str:
    """The digest's one-click link: every club in this email (the List-Unsubscribe header)."""
    h = optouts.email_hash(address)
    query = {"d": int(digest_id), "h": h, "t": links.sign(_digest_message(digest_id, h))}
    return f"{settings.PUBLIC_API_URL.rstrip('/')}/api/v1/unsubscribe/digest?{urlencode(query)}"


def _digest_message(digest_id: int, h: str) -> str:
    return f"digest-optout:{int(digest_id)}:{h}"


def digest_token_ok(digest_id: int, h: str, token: str) -> bool:
    return links.verify(_digest_message(digest_id, h), token or "")


def _when(iso: str) -> str:
    t = _at(iso).astimezone(INDIA)
    return t.strftime("%a %-d %b, %-I:%M %p")


def compose(name: Optional[str], address: str, clubs: list[dict], digest_id: int) -> dict:
    """{subject, text, html, headers} of one person's digest."""
    esc = html_mod.escape
    brand = settings.MAIL_FROM_NAME or "MyOtherApp"
    total = sum(len(c["events"]) + c.get("more", 0) for c in clubs)
    if total == 1:
        subject = f"New from {clubs[0]['name']}: {clubs[0]['events'][0]['name']}"
    elif len(clubs) == 1:
        subject = f"{total} new events from {clubs[0]['name']}"
    else:
        subject = f"{total} new events from clubs you follow"
    first = (name or "").strip().split(" ")[0]
    greeting = f"Hi {first}," if first else "Hi,"
    intro = "New from the clubs you follow:"
    footer = (f"You're getting this because you follow these clubs on {brand}. At most one email a day, and only when "
              "there's something new. Your tickets, reminders and receipts always come.")
    text = [greeting, intro]
    parts = [
        '<div style="font-family:-apple-system,BlinkMacSystemFont,\'Segoe UI\',Roboto,Helvetica,Arial,sans-serif;'
        'color:#2C333D;max-width:520px;margin:0 auto;padding:24px 16px">',
        f'<p style="font-size:20px;font-weight:700;margin:0 0 24px">{esc(brand)}</p>',
        f"<p>{esc(greeting)}</p><p>{esc(intro)}</p>",
    ]
    for c in clubs:
        club_url = public_urls.site_url(f"/clubs/{c['slug']}") if c.get("slug") else public_urls.site_url("/")
        stop = optouts.url(c["club_id"], address)
        parts.append(f'<h3 style="font-size:16px;margin:28px 0 8px"><a href="{esc(club_url, quote=True)}" style="color:#2C333D">{esc(c["name"] or "")}</a></h3>')
        text.append(f"{c['name']}\n{club_url}")
        for e in c["events"]:
            url = public_urls.event_url(e["slug"])
            where = "Online" if e.get("online") else (e.get("where") or "")
            meta = " · ".join(x for x in (_when(e["starts_at"]), where) if x)
            parts.append(
                f'<p style="margin:0 0 12px"><a href="{esc(url, quote=True)}" style="color:#2C333D;font-weight:600">{esc(e["name"])}</a>'
                f'<br><span style="color:#6B7280;font-size:14px">{esc(meta)}</span></p>'
            )
            text.append(f"- {e['name']} · {meta}\n  {url}")
        if c.get("more"):
            parts.append(f'<p style="margin:0 0 12px"><a href="{esc(club_url, quote=True)}" style="color:#2C333D">…and {c["more"]} more from {esc(c["name"] or "")}</a></p>')
            text.append(f"…and {c['more']} more: {club_url}")
        parts.append(f'<p style="color:#6B7280;font-size:12px;margin:0 0 8px">Don\'t want {esc(c["name"] or "this club")}\'s updates? '
                     f'<a href="{esc(stop, quote=True)}" style="color:#6B7280">Unsubscribe</a>.</p>')
        text.append(f"Don't want {c['name']}'s updates? Unsubscribe: {stop}")
    parts.append(f'<p style="color:#6B7280;font-size:13px;margin-top:32px">{esc(footer)}</p></div>')
    text.append(footer)
    one_click = unsubscribe_all_url(digest_id, address)
    return {
        "subject": subject[:200], "text": "\n\n".join(text) + "\n", "html": "".join(parts),
        "headers": optouts.headers(one_click),
    }


async def send_rows(session, day: date, user_ids: list[int], now: Optional[datetime] = None) -> dict:
    """Send these people's rows for the day that are pending (or were claimed
    by a process that stopped). Raises when any could not go: the job tries again."""
    from app.core.email import email as email_mod

    now = now or _now()
    claimed = (await session.execute(
        update(FollowerDigests)
        .where(FollowerDigests.user_id.in_(user_ids), FollowerDigests.day == day,
               or_(FollowerDigests.status == "pending", and_(FollowerDigests.status == "sending", FollowerDigests.claimed_at < now - STALE)))
        .values(status="sending", claimed_at=now)
        .returning(FollowerDigests.id, FollowerDigests.user_id, FollowerDigests.clubs)
        .execution_options(synchronize_session=False)
    )).all()
    await session.commit()
    if not claimed:
        return {"sent": 0, "failed": 0}
    who = {u.id: u for u in (await session.scalars(select(Users).where(Users.id.in_([c[1] for c in claimed])))).all()}
    sent = failed = 0
    for digest_id, user_id, clubs in claimed:
        u = who.get(user_id)
        values: dict
        if u is None or not (u.email or "").strip():
            values = {"status": "skipped", "error": "no email address"}
        else:
            mail = compose(u.full_name, u.email, clubs, digest_id)
            try:
                await asyncio.to_thread(
                    email_mod.send_email, recipients=[u.email], subject=mail["subject"], text=mail["text"], html=mail["html"],
                    idempotency_key=f"follower-digest:{user_id}:{day.isoformat()}", headers=mail["headers"],
                )
                values = {"status": "sent", "sent_at": _now(), "error": None}
                sent += 1
            except Exception as exc:  # noqa: BLE001 -- one person's failure is not the others'
                logger.warning("follower digest %s could not be sent", digest_id, exc_info=True)
                values = {"status": "pending", "error": (str(exc) or exc.__class__.__name__)[:300]}
                failed += 1
        await session.execute(update(FollowerDigests).where(FollowerDigests.id == digest_id).values(claimed_at=None, **values)
                              .execution_options(synchronize_session=False))
        await session.commit()
    if failed:
        raise RuntimeError(f"follower digest: {failed} of {len(claimed)} could not be sent; trying again")
    return {"sent": sent, "failed": 0}


async def run_page(session, p: dict) -> dict:
    day = date.fromisoformat(p["day"])
    ids = [int(u) for u in p["user_ids"]]
    written = await build(session, day, _at(p["since"]), _at(p["until"]), ids)
    out = await send_rows(session, day, ids)
    return {"written": written, **out}


@jobs.handler(PLAN_JOB, max_attempts=4, timeout=300.0, priority=jobs.LOW)
async def _plan_job(p: dict) -> None:
    async with jobs.scope() as session:
        await plan(session, p)


@jobs.handler(SEND_JOB, max_attempts=4, timeout=300.0, priority=jobs.LOW, concurrency=2)
async def _send_job(p: dict) -> None:
    async with jobs.scope() as session:
        await run_page(session, p)


# ─── Unsubscribing from the whole digest's clubs ────────────────────────


async def clubs_of(session, digest_id: int) -> list[dict]:
    clubs = await session.scalar(select(FollowerDigests.clubs).where(FollowerDigests.id == int(digest_id)))
    return list(clubs or [])

