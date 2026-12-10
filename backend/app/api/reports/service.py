"""Reports and blocks (app/api/reports/models.py says what each one is)."""
from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from app.core import jobs
from sqlalchemy import case, delete, func, select, update
from sqlalchemy import tuple_ as sa_tuple
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import selectinload

from app.api.clubs.models import Clubs
from app.api.reports.models import ContentReports, UserBlocks
from app.api.threads.models import ClubThreads, ThreadComments
from app.api.users.models import UserProfiles, Users, UserTypes
from app.config import settings
from app.db.listeners import INCLUDE_DELETED
from app.response import CustomHTTPException

logger = logging.getLogger(__name__)

# Open reports weighing settings.REPORTS_TO_HIDE (three by default) hide a
# comment from everyone but its author until an admin resolves them. A
# report from an account younger than REPORT_NEW_ACCOUNT_DAYS weighs
# REPORT_NEW_ACCOUNT_WEIGHT (a half), so three accounts made for the purpose
# are not enough; a deleted account's report weighs nothing.
#: Reports one person may make in an hour.
REPORTS_PER_HOUR = 20
RATE_WINDOW = timedelta(hours=1)
PREVIEW_CHARS = 200


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _clip(text: str | None, limit: int = PREVIEW_CHARS) -> str:
    text = (text or "").strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


# ─── People, as a list shows them ───────────────────────────────────────


async def people(session, ids, include_deleted: bool = False) -> dict[int, Users]:
    """Accounts by id, with what their name and picture need loaded: a
    profile and its avatar, and a club account's club. Deleted accounts only
    when asked for (the admin's queue names who reported, whatever since)."""
    ids = {i for i in ids if i is not None}
    if not ids:
        return {}
    rows = await session.scalars(
        select(Users)
        .where(Users.id.in_(ids))
        .options(*picture_options())
        .execution_options(**{INCLUDE_DELETED: include_deleted})
    )
    return {u.id: u for u in rows.all()}


def picture_options():
    """What `avatar` reads, as loader options on a query of Users (or under
    a relationship to one: `joinedload(X.user).options(*picture_options())`).
    One query per relationship for the whole page, not one per row -- and an
    async session cannot lazy-load them at all."""
    return (selectinload(Users.profile).selectinload(UserProfiles.avatar), selectinload(Users.club))


def display_name(user: Users | None) -> str:
    """The name a comment shows for its writer (threads.service._comment_out),
    so "Block {name}" and the blocked list agree: a club account's club."""
    if user is None:
        return "Someone"
    if user.user_type == UserTypes.club and user.club is not None:
        return user.club.name
    return user.full_name or user.username or "Someone"


def avatar(user: Users | None):
    """The picture a list shows beside a name: a club account's logo, or the
    person's photo, or the avatar they picked. An image's variations by
    name ({"original", "thumbnail", ...}), or null."""
    if user is None:
        return None
    if user.user_type == UserTypes.club and user.club is not None:
        return user.club.logo
    profile = user.profile
    if profile is None:
        return None
    return profile.profile_pic or (profile.avatar.image if profile.avatar is not None else None)


# ─── Blocks ─────────────────────────────────────────────────────────────


async def blocked_by(session, viewer_id: int | None) -> set[int]:
    """Whom this person has blocked."""
    if viewer_id is None:
        return set()
    return set((await session.scalars(select(UserBlocks.blocked_id).where(UserBlocks.blocker_id == viewer_id))).all())


async def block(session, blocker, user_id: int) -> dict:
    if user_id == blocker.id:
        raise CustomHTTPException(422, message="You can't block yourself.", error_code="CANNOT_BLOCK_SELF")
    target = await session.scalar(select(Users.id).where(Users.id == user_id, Users.is_deleted == False))  # noqa: E712
    if target is None:
        raise CustomHTTPException(404, message="User not found", error_code="USER_NOT_FOUND")
    # Blocking twice is blocking once.
    await session.execute(
        pg_insert(UserBlocks).values(blocker_id=blocker.id, blocked_id=user_id).on_conflict_do_nothing(index_elements=["blocker_id", "blocked_id"])
    )
    await session.commit()
    return _block_item(user_id, (await people(session, [user_id])).get(user_id))


async def unblock(session, blocker, user_id: int) -> None:
    await session.execute(delete(UserBlocks).where(UserBlocks.blocker_id == blocker.id, UserBlocks.blocked_id == user_id))
    await session.commit()


async def list_blocks(session, blocker) -> list[dict]:
    rows = (
        await session.execute(
            select(UserBlocks.blocked_id).where(UserBlocks.blocker_id == blocker.id).order_by(UserBlocks.created_at.desc(), UserBlocks.blocked_id)
        )
    ).scalars().all()
    found = await people(session, rows)
    return [_block_item(i, found.get(i)) for i in rows]


def _block_item(user_id: int, user: Users | None) -> dict:
    return {"user_id": user_id, "name": display_name(user), "avatar": avatar(user)}


# ─── What a report is about ─────────────────────────────────────────────


@dataclass
class Target:
    type: str
    #: As stored: a UUID's text, or an id's digits.
    key: str
    author_id: int | None
    club_id: int | None
    preview: str
    removed: bool = False


def _not_found() -> CustomHTTPException:
    return CustomHTTPException(404, message="We couldn't find what you're reporting.", error_code="TARGET_NOT_FOUND")


def normalise_id(target_type: str, target_id) -> str:
    """The stored form of a target's id, or TARGET_NOT_FOUND for one that
    cannot be an id of that type."""
    if target_type in ("thread", "comment"):
        try:
            return str(uuid.UUID(str(target_id)))
        except (ValueError, AttributeError, TypeError):
            raise _not_found()
    if isinstance(target_id, bool):
        raise _not_found()
    if isinstance(target_id, int) or (isinstance(target_id, str) and target_id.strip().isdigit()):
        return str(int(target_id))
    raise _not_found()


async def live_target(session, target_type: str, key: str, reporter_id: int | None = None) -> Target:
    """The thing being reported, as it is now: refused when it is gone (a
    profile: when the reporter could not find it, blocked either way included)."""
    if target_type == "thread":
        t = await session.scalar(select(ClubThreads).where(ClubThreads.id == uuid.UUID(key), ClubThreads.is_deleted == False))  # noqa: E712
        club = await session.get(Clubs, t.club_id) if t is not None else None
        if t is None or club is None or club.is_deleted:
            raise _not_found()
        return Target("thread", key, club.user_id, club.id, _clip(t.body))
    if target_type == "comment":
        c = await session.scalar(select(ThreadComments).where(ThreadComments.id == uuid.UUID(key), ThreadComments.is_deleted == False))  # noqa: E712
        t = await session.scalar(select(ClubThreads).where(ClubThreads.id == c.thread_id, ClubThreads.is_deleted == False)) if c is not None else None  # noqa: E712
        if c is None or t is None:
            raise _not_found()
        return Target("comment", key, c.user_id, t.club_id, _clip(c.body))
    if target_type == "user":
        u = await session.scalar(select(Users).where(Users.id == int(key), Users.is_deleted == False))  # noqa: E712
        if u is None:
            raise _not_found()
        return Target("user", key, u.id, None, u.full_name or u.username or "")
    if target_type == "profile":
        # A profile anyone may find now (app/api/profiles/access.py); its owner is the author.
        from app.api.profiles import access as profiles, admin as profiles_admin

        try:
            u = await profiles.visible_person(session, reporter_id, user_id=int(key))
        except CustomHTTPException:
            raise _not_found()
        return Target("profile", key, u.id, None, _clip(profiles_admin.preview(u, u.profile)))
    club = await session.scalar(select(Clubs).where(Clubs.id == int(key), Clubs.is_deleted == False))  # noqa: E712
    if club is None:
        raise _not_found()
    return Target("club", key, club.user_id, club.id, club.name)


async def _previews(session, rows: list[ContentReports], held: set | None = None) -> dict[tuple[str, str], tuple[str, bool]]:
    """Each reported thing's words as they stand, and whether it has been
    removed since -- the admin judges what was reported even after it went.
    `held` collects the threads and comments hidden while we check."""
    held = held if held is not None else set()
    by_type: dict[str, set[str]] = {}
    for r in rows:
        by_type.setdefault(r.target_type, set()).add(r.target_id)
    out: dict[tuple[str, str], tuple[str, bool]] = {}
    seen = {INCLUDE_DELETED: True}

    def uuids(keys):
        return [uuid.UUID(k) for k in keys]

    if by_type.get("thread"):
        for t in (await session.scalars(select(ClubThreads).where(ClubThreads.id.in_(uuids(by_type["thread"]))).execution_options(**seen))).all():
            out[("thread", str(t.id))] = (_clip(t.body), bool(t.is_deleted))
            if t.held_at is not None:
                held.add(("thread", str(t.id)))
    if by_type.get("comment"):
        for c in (await session.scalars(select(ThreadComments).where(ThreadComments.id.in_(uuids(by_type["comment"]))).execution_options(**seen))).all():
            out[("comment", str(c.id))] = (_clip(c.body), bool(c.is_deleted))
            if c.held_at is not None:
                held.add(("comment", str(c.id)))
    if by_type.get("user"):
        for u in (await session.scalars(select(Users).where(Users.id.in_([int(k) for k in by_type["user"]])).execution_options(**seen))).all():
            out[("user", str(u.id))] = (u.full_name or u.username or "", bool(u.is_deleted))
    if by_type.get("club"):
        for c in (await session.scalars(select(Clubs).where(Clubs.id.in_([int(k) for k in by_type["club"]])).execution_options(**seen))).all():
            out[("club", str(c.id))] = (c.name, bool(c.is_deleted))
    if by_type.get("profile"):
        # Removed: the profile is hidden (or its account deleted).
        for uid, p in (await _profiles(session, by_type["profile"])).items():
            out[("profile", str(uid))] = (_clip(p["preview"]), p["removed"])
    return out


async def _author_earlier(session, rows: list[ContentReports]) -> dict[int, dict]:
    """Per report on the page: the earlier reports on its author's things.
    One grouped query over ix_content_reports_author for the page's rows."""
    ids = [r.id for r in rows if r.target_author_id is not None]
    if not ids:
        return {}
    me, other = ContentReports.__table__.alias("me"), ContentReports.__table__.alias("other")
    upheld = other.c.resolution.in_(("remove_content", "suspend_author"))
    found = (await session.execute(
        select(me.c.id, func.count(other.c.id), func.count(other.c.id).filter(upheld))
        .select_from(me.join(other, (other.c.target_author_id == me.c.target_author_id) & (other.c.created_at < me.c.created_at)))
        .where(me.c.id.in_(ids)).group_by(me.c.id)
    )).all()
    out = {i: {"reports": 0, "upheld": 0} for i in ids}
    for rid, n, kept in found:
        out[rid] = {"reports": int(n), "upheld": int(kept)}
    return out


async def _profiles(session, keys) -> dict[int, dict]:
    from app.api.profiles import admin as profiles_admin

    return await profiles_admin.reported(session, [int(k) for k in keys])


async def open_counts(session, pairs) -> dict[tuple[str, str], int]:
    """Open reports from different people, per thing."""
    pairs = set(pairs)
    if not pairs:
        return {}
    out: dict[tuple[str, str], int] = {}
    by_type: dict[str, list[str]] = {}
    for kind, key in pairs:
        by_type.setdefault(kind, []).append(key)
    for kind, keys in by_type.items():
        rows = await session.execute(
            select(ContentReports.target_id, func.count(func.distinct(ContentReports.reporter_id)))
            .where(ContentReports.target_type == kind, ContentReports.target_id.in_(keys), ContentReports.status == "open")
            .group_by(ContentReports.target_id)
        )
        for key, n in rows.all():
            out[(kind, key)] = int(n)
    return out


async def open_weights(session, target_type: str, keys) -> dict[str, float]:
    """The weight of the open reports on each thing: each reporter's report
    counts 1, or REPORT_NEW_ACCOUNT_WEIGHT when their account is younger than
    REPORT_NEW_ACCOUNT_DAYS. (One open report per person per thing: the
    unique index uq_content_reports_open.)"""
    keys = list(keys)
    if not keys:
        return {}
    young = _now() - timedelta(days=settings.REPORT_NEW_ACCOUNT_DAYS)
    weight = case((Users.created_at > young, settings.REPORT_NEW_ACCOUNT_WEIGHT), else_=1.0)
    rows = await session.execute(
        select(ContentReports.target_id, func.sum(weight))
        .join(Users, Users.id == ContentReports.reporter_id)
        .where(ContentReports.target_type == target_type, ContentReports.target_id.in_(keys), ContentReports.status == "open")
        .group_by(ContentReports.target_id)
    )
    return {key: float(w) for key, w in rows.all()}


async def hidden_comments(session, comment_ids) -> set:
    """Of these comments, the ones whose open reports weigh
    settings.REPORTS_TO_HIDE or more (open_weights)."""
    keys = {str(i): i for i in comment_ids}
    if not keys:
        return set()
    weights = await open_weights(session, "comment", keys)
    hidden = {keys[k] for k, w in weights.items() if w >= settings.REPORTS_TO_HIDE}
    # Held by an admin while they check (batch 3, hold()).
    held = await session.scalars(select(ThreadComments.id).where(ThreadComments.id.in_(list(keys.values())), ThreadComments.held_at.isnot(None)))
    return hidden | set(held.all())


# ─── Reporting ──────────────────────────────────────────────────────────


async def report(session, reporter, *, target_type: str, target_id, reason: str, note: str | None) -> tuple[ContentReports, bool]:
    """The reporter's open report on this thing: made now (True), or the one
    they already had (False)."""
    key = normalise_id(target_type, target_id)
    if target_type in ("user", "profile") and int(key) == reporter.id:
        raise CustomHTTPException(422, message="You can't report yourself.", error_code="CANNOT_REPORT_SELF")
    target = await live_target(session, target_type, key, reporter.id)

    async def mine() -> ContentReports | None:
        return await session.scalar(
            select(ContentReports).where(
                ContentReports.reporter_id == reporter.id,
                ContentReports.target_type == target_type,
                ContentReports.target_id == key,
                ContentReports.status == "open",
            )
        )

    existing = await mine()
    if existing is not None:
        return existing, False

    since = _now() - RATE_WINDOW
    recent = await session.scalar(
        select(func.count(ContentReports.id)).where(ContentReports.reporter_id == reporter.id, ContentReports.created_at >= since)
    )
    if (recent or 0) >= REPORTS_PER_HOUR:
        oldest = await session.scalar(
            select(func.min(ContentReports.created_at)).where(ContentReports.reporter_id == reporter.id, ContentReports.created_at >= since)
        )
        wait = max(1, int(((oldest or _now()) + RATE_WINDOW - _now()).total_seconds()))
        raise CustomHTTPException(
            429,
            message="You've sent a lot of reports. Try again in a while.",
            error_code="RATE_LIMITED",
            errors={"retry_after": wait},
        )

    row = ContentReports(
        reporter_id=reporter.id,
        target_type=target_type,
        target_id=key,
        reason=reason,
        note=(note or "").strip() or None,
        status="open",
        target_author_id=target.author_id,
        club_id=target.club_id,
    )
    try:
        async with session.begin_nested():
            session.add(row)
            await session.flush()
    except IntegrityError:
        # The same tap twice at once: the other request made it.
        existing = await mine()
        if existing is not None:
            return existing, False
        raise

    count = (await open_counts(session, [(target_type, key)])).get((target_type, key), 1)
    await tell_club(session, row, target.preview)
    from app.api.admin_alerts import service as admin_alerts

    what = {"thread": "A post", "comment": "A comment", "user": "A user", "club": "A club", "profile": "A profile"}[target_type]
    await admin_alerts.notify(
        session,
        "content_reported",
        title=f"{what} was reported for {reason}" + (f" ({count} open reports)" if count > 1 else ""),
        body=target.preview,
        club=target.club_id,
        data={"target_type": target_type, "target_id": key, "reason": reason, "report_count": count},
        # One alert per thing in the window, however many people report it.
        dedupe_on={"target_type": target_type, "target_id": key},
    )
    await session.commit()
    return row, True


# ─── The club's side (D11, batch 6) ─────────────────────────────────────


async def tell_club(session, row: ContentReports, preview: str | None) -> None:
    """A report on a club's post or comment goes to the club's bell, once per
    thing (dedupe); every report on it records when the club was told."""
    if row.club_id is None or row.target_type not in ("thread", "comment"):
        return
    from app.api.club_alerts import service as club_alerts

    what = "post" if row.target_type == "thread" else "comment"
    made = await club_alerts.notify(
        session, row.club_id, "content_reported", title=f"A {what} on your page was reported",
        body=(preview or "")[:300], data={"target_type": row.target_type, "target_id": row.target_id},
        dedupe_key=f"reported:{row.target_type}:{row.target_id}",
    )
    if made is not None:
        row.club_told_at = _now()
    else:
        row.club_told_at = await session.scalar(
            select(func.min(ContentReports.club_told_at)).where(
                ContentReports.target_type == row.target_type, ContentReports.target_id == row.target_id,
                ContentReports.club_told_at.isnot(None),
            )
        )


async def club_removed(session, target_type: str, target_id, by_user_id) -> int:
    """The club's moderators took a reported post or comment down: noted on
    its open reports (the admin sees "The club removed it"). In the caller's
    transaction; ix_content_reports_target."""
    result = await session.execute(
        update(ContentReports).where(
            ContentReports.target_type == target_type, ContentReports.target_id == str(target_id),
            ContentReports.status == "open", ContentReports.club_action.is_(None),
        ).values(club_action="removed", club_action_at=_now(), club_action_by=by_user_id)
    )
    return int(result.rowcount or 0)


# ─── The admin's queue ──────────────────────────────────────────────────


async def list_reports(session, *, status: str | None, target_type: str | None, offset: int, limit: int,
                       reason: str | None = None, author_id: int | None = None, q: str | None = None) -> dict:
    """`reason`: one reason (ix_content_reports_reason_queue). `author_id`:
    every report on things one person wrote (their earlier reports, D11;
    ix_content_reports_author)."""
    criteria = []
    if status:
        criteria.append(ContentReports.status == status)
    if target_type:
        criteria.append(ContentReports.target_type == target_type)
    if reason:
        criteria.append(ContentReports.reason == reason)
    if author_id is not None:
        criteria.append(ContentReports.target_author_id == author_id)
    if q and q.strip():
        criteria.append(await _matching(session, q))
    total = await session.scalar(select(func.count(ContentReports.id)).where(*criteria))
    rows = list(
        (
            await session.scalars(
                select(ContentReports).where(*criteria).order_by(ContentReports.created_at.desc(), ContentReports.id.desc()).offset(offset).limit(limit)
            )
        ).all()
    )
    return {"items": await items(session, rows), "total": int(total or 0)}


async def _matching(session, q: str):
    """Batch 20 group B (N5 search): every word (3+ letters) in the name of
    the person reported, who reported, or the club (ix_users_search_trgm,
    ix_clubs_search_trgm), or in the reporter's note; or the reported thing's
    id exactly. People and clubs are found first as id sets, so the reports
    are filtered by keyed ids, not a join."""
    from app.api.admin_console.search import _like, _words
    from app.api.search import text as stext

    raw = " ".join(q.split())[:100]
    words = _words(await stext.normalise(session, raw))
    exact = ContentReports.target_id == raw
    if not words:
        return exact
    conds = []
    for w in words:
        like = _like(w)
        people = select(Users.id).where(Users.search_text.like(like, escape="\\"), Users.is_deleted == False)  # noqa: E712
        clubs = select(Clubs.id).where(Clubs.search_text.like(like, escape="\\"))
        conds.append(ContentReports.target_author_id.in_(people) | ContentReports.reporter_id.in_(people)
                     | ContentReports.club_id.in_(clubs) | ContentReports.note.ilike(like, escape="\\"))
        conds[-1] = conds[-1] | (ContentReports.target_type.in_(("user", "profile")) & ContentReports.target_id.in_(
            select(func.cast(Users.id, ContentReports.target_id.type)).where(Users.search_text.like(like, escape="\\"))))
    from sqlalchemy import and_, or_

    return or_(exact, and_(*conds))


async def items(session, rows: list[ContentReports]) -> list[dict]:
    found = await people(session, [r.reporter_id for r in rows] + [r.target_author_id for r in rows]
                         + [r.club_action_by for r in rows if r.club_action_by is not None], include_deleted=True)
    club_ids = {r.club_id for r in rows if r.club_id is not None}
    clubs = (
        {c.id: c for c in (await session.scalars(select(Clubs).where(Clubs.id.in_(club_ids)).execution_options(**{INCLUDE_DELETED: True}))).all()}
        if club_ids
        else {}
    )
    held: set = set()
    previews = await _previews(session, rows, held)
    earlier = await _author_earlier(session, rows)
    counts = await open_counts(session, [(r.target_type, r.target_id) for r in rows])
    profiles = await _profiles(session, {r.target_id for r in rows if r.target_type == "profile"})
    extras = await _extras(session, rows)
    out = []
    for r in rows:
        reporter = found.get(r.reporter_id)
        author = found.get(r.target_author_id) if r.target_author_id is not None else None
        club = clubs.get(r.club_id) if r.club_id is not None else None
        preview, removed = previews.get((r.target_type, r.target_id), ("", True))
        out.append(
            {
                "id": r.id,
                "target_type": r.target_type,
                # Always text: a thread's or comment's UUID, a user's or club's id in digits.
                "target_id": r.target_id,
                "reason": r.reason,
                "note": r.note,
                "status": r.status,
                "reporter": {"id": r.reporter_id, "name": display_name(reporter), "avatar": avatar(reporter)},
                "target_preview": preview,
                "target_author": (
                    {"id": r.target_author_id, "name": display_name(author), "avatar": avatar(author)}
                    if r.target_author_id is not None
                    else None
                ),
                "club": {"id": club.id, "name": club.name, "slug": club.slug} if club is not None else None,
                "report_count": counts.get((r.target_type, r.target_id), 0),
                "target_removed": removed,
                "created_at": r.created_at,
                "resolved_at": r.resolved_at,
                "resolution": r.resolution,
                "resolution_note": r.resolution_note,
                "profile": profiles.get(int(r.target_id), {}).get("profile") if r.target_type == "profile" else None,
                # Hidden while we check (POST /{id}/hold), until decided.
                "held": (r.target_type, r.target_id) in held,
                # D11: reports on this author's things made before this one,
                # and how many of those were upheld (removed or suspended).
                "author_earlier": earlier.get(r.id) if r.target_author_id is not None else None,
                # D11 (batch 6): when the club was told, and what its moderators did.
                "club_told_at": r.club_told_at,
                "club_action": r.club_action,
                "club_action_at": r.club_action_at,
                "club_action_by": r.club_action_by,
                # Batch 8: who that was, by name (the id above stays for older readers).
                "club_action_by_user": (
                    {"id": r.club_action_by, "name": display_name(found.get(r.club_action_by))} if r.club_action_by is not None else None
                ),
                # Batch 21 (admin N5): when the thing was written, the post a
                # comment is under (its first words: posts have no title), every
                # report's reason on it, and when its author joined.
                **extras.get((r.target_type, r.target_id), {"target_created_at": None, "thread_title": None, "reasons": [r.reason]}),
                "author_joined_at": getattr(author, "created_at", None) if author is not None else None,
            }
        )
    return out


async def _extras(session, rows: list[ContentReports]) -> dict:
    """{(type, id): {target_created_at, thread_title, reasons}} for a page:
    one keyed read per kind, and one grouped read of the reasons
    (ix_content_reports_target)."""
    out: dict = {}
    keys = {(r.target_type, r.target_id) for r in rows}
    for k in keys:
        out[k] = {"target_created_at": None, "thread_title": None, "reasons": []}
    seen = {INCLUDE_DELETED: True}

    def uuids(t):
        found = []
        for kind, key in keys:
            if kind == t:
                try:
                    found.append(uuid.UUID(key))
                except ValueError:
                    pass
        return found

    def title(body) -> str:
        first = (body or "").strip().splitlines()[0] if (body or "").strip() else ""
        return _clip(first, 80) if first else ""

    if uuids("thread"):
        for tid, body, at in (await session.execute(select(ClubThreads.id, ClubThreads.body, ClubThreads.created_at).where(ClubThreads.id.in_(uuids("thread"))).execution_options(**seen))).all():
            out[("thread", str(tid))].update(target_created_at=at, thread_title=title(body) or None)
    if uuids("comment"):
        for cid, at, body in (await session.execute(
            select(ThreadComments.id, ThreadComments.created_at, ClubThreads.body).join(ClubThreads, ClubThreads.id == ThreadComments.thread_id)
            .where(ThreadComments.id.in_(uuids("comment"))).execution_options(**seen)
        )).all():
            out[("comment", str(cid))].update(target_created_at=at, thread_title=title(body) or None)
    for kind, key, reasons in (await session.execute(
        select(ContentReports.target_type, ContentReports.target_id, func.array_agg(ContentReports.reason))
        .where(sa_tuple(ContentReports.target_type, ContentReports.target_id).in_(list(keys)))
        .group_by(ContentReports.target_type, ContentReports.target_id)
    )).all() if keys else []:
        if (kind, str(key)) in out:
            out[(kind, str(key))]["reasons"] = sorted(set(reasons or []))
    return out


async def _remove(session, target_type: str, key: str) -> bool:
    """Take the reported thread or comment down, as its club would. True
    when it was there to take down."""
    now = _now()
    if target_type == "comment":
        c = await session.scalar(select(ThreadComments).where(ThreadComments.id == uuid.UUID(key), ThreadComments.is_deleted == False))  # noqa: E712
        if c is None:
            return False
        # The post's comments_count follows by trigger (threads.models.THREAD_COUNTS_SQL).
        c.is_deleted = True
        c.deleted_at = now
        return True
    if target_type == "thread":
        t = await session.scalar(select(ClubThreads).where(ClubThreads.id == uuid.UUID(key), ClubThreads.is_deleted == False))  # noqa: E712
        if t is None:
            return False
        t.is_deleted = True
        t.deleted_at = now
        t.pinned = False
        return True
    return False


def _held_model(target_type: str):
    return {"thread": ClubThreads, "comment": ThreadComments}.get(target_type)


async def hold(session, admin, report_id: int, *, request=None) -> dict:
    """"Hide while we check" (batch 3): a reported thread or comment is hidden
    from everyone but its author (a thread: but its club) until the report is
    decided; deciding it lifts the hold (dismiss shows it again). Audited."""
    from app.api.audit import service as audit

    row = await session.scalar(select(ContentReports).where(ContentReports.id == report_id))
    if row is None:
        raise CustomHTTPException(404, message="Report not found", error_code="REPORT_NOT_FOUND")
    if row.status != "open":
        raise CustomHTTPException(409, message="This report is already resolved.", error_code="ALREADY_RESOLVED")
    model = _held_model(row.target_type)
    if model is None:
        raise CustomHTTPException(422, message="Only a thread or a comment can be hidden while you check.", error_code="NOT_HOLDABLE")
    now = _now()
    done = await session.execute(update(model).where(model.id == uuid.UUID(row.target_id), model.held_at.is_(None))
                                 .values(held_at=now).execution_options(synchronize_session=False))
    if done.rowcount:
        await audit.record(session, actor=admin, action="report.hold", entity_type=row.target_type, entity_id=row.target_id,
                           summary=f"Hid a reported {row.target_type} while checking", details={"report_id": row.id}, request=request)
    await session.commit()
    return {"report_id": row.id, "target_type": row.target_type, "target_id": row.target_id, "held": True}


async def _release(session, target_type: str, target_id: str) -> None:
    model = _held_model(target_type)
    if model is not None:
        await session.execute(update(model).where(model.id == uuid.UUID(target_id), model.held_at.isnot(None))
                              .values(held_at=None).execution_options(synchronize_session=False))


async def resolve(session, admin, report_id: int, *, action: str, note: str | None, request=None) -> dict:
    """The admin's decision on one report, applied to every open report on
    the same thing.

    dismiss         nothing is taken down; a hidden comment shows again.
    remove_content  the thread or comment is removed; a profile is hidden
                    (its suspended_at: it, its vCard and its code 404). Not
                    for a user or a club.
    suspend_author  its author's account is suspended, as the Users page
                    does (sign-in and every token refused, ACCOUNT_SUSPENDED),
                    and a reported thread or comment is removed too.
    """
    row = await session.scalar(select(ContentReports).where(ContentReports.id == report_id))
    if row is None:
        raise CustomHTTPException(404, message="Report not found", error_code="REPORT_NOT_FOUND")
    if row.status != "open":
        raise CustomHTTPException(409, message="This report is already resolved.", error_code="ALREADY_RESOLVED")
    if action == "remove_content" and row.target_type not in ("thread", "comment", "profile"):
        raise CustomHTTPException(
            422, message="Only a thread, a comment or a profile can be removed. Suspend the account instead.", error_code="NOT_REMOVABLE"
        )
    author_id = row.target_author_id
    if action == "suspend_author":
        live_author = (
            await session.scalar(select(Users.id).where(Users.id == author_id, Users.is_deleted == False))  # noqa: E712
            if author_id is not None
            else None
        )
        if live_author is None:
            raise CustomHTTPException(422, message="There is no account to suspend for this report.", error_code="NO_AUTHOR")
        if author_id == admin.id:
            raise CustomHTTPException(422, message="You cannot suspend your own account", error_code="CANNOT_SUSPEND_SELF")

    removed = False
    if action == "remove_content" and row.target_type == "profile":
        # "Hide profile": it, its vCard and its code 404 until an admin shows it again.
        from app.api.profiles import admin as profiles_admin

        removed = await profiles_admin.hide(session, int(row.target_id))
    elif action in ("remove_content", "suspend_author"):
        removed = await _remove(session, row.target_type, row.target_id)

    # Decided: a hold "while we check" is over (a removed thing stays removed).
    await _release(session, row.target_type, row.target_id)
    note = (note or "").strip() or None
    now = _now()
    result = await session.execute(
        update(ContentReports)
        .where(ContentReports.target_type == row.target_type, ContentReports.target_id == row.target_id, ContentReports.status == "open")
        .values(status="resolved", resolved_at=now, resolved_by=admin.id, resolution=action, resolution_note=note, updated_at=now)
        .execution_options(synchronize_session=False)
    )
    resolved = int(result.rowcount or 0)

    from app.api.audit import service as audit

    await audit.record(
        session,
        actor=admin,
        action="report.resolve",
        entity_type=row.target_type,
        entity_id=row.target_id,
        summary=f"{action.replace('_', ' ').capitalize()}: {resolved} report{'s' if resolved != 1 else ''} on a {row.target_type}",
        details={"report_id": row.id, "action": action, "note": note, "resolved": resolved, "removed": removed, "author_id": author_id},
        request=request,
    )
    if action != "dismiss":
        # N5 (batch 20): after the commit, the author is told which rule it
        # broke and the reporters get a "thanks, we acted" note.
        await jobs.enqueue(session, OUTCOME_JOB, {"target_type": row.target_type, "target_id": str(row.target_id), "action": action,
                                                  "reason": row.reason, "author_id": author_id, "at": now.isoformat()},
                           dedupe_key=f"report-outcome:{row.target_type}:{row.target_id}:{now.isoformat()}")
    if action == "suspend_author":
        from app.api.users import service as users

        # Commits the suspension with everything above.
        await users.set_user_active(session, author_id, is_active=False, reason=f"Reported {row.target_type}: {row.reason}"[:255])
    else:
        await session.commit()

    fresh = await session.scalar(select(ContentReports).where(ContentReports.id == row.id).execution_options(populate_existing=True))
    return {"resolved": resolved, "report": (await items(session, [fresh]))[0]}


# ─── N5: telling the author and the reporters (batch 20) ────────────────

OUTCOME_JOB = "reports.outcome_notice"
RULES = {
    "spam": "spam", "harassment": "harassment", "hate": "hate speech", "sexual": "sexual content",
    "violence": "violence", "misinformation": "misinformation", "other": "our community guidelines",
}
THINGS = {"thread": "post", "comment": "comment", "profile": "profile", "user": "account", "club": "club"}


def outcome_lines(target_type: str, action: str, reason: str) -> dict:
    """{author: (title, body) | None, reporter: (title, body)}: the two notes."""
    thing = THINGS.get(target_type, "post")
    rule = RULES.get(reason, RULES["other"])
    done = "suspended its author's account" if action == "suspend_author" else f"removed the {thing}"
    if action == "suspend_author":
        author = ("Your account was suspended", f"Your {thing} broke our rule on {rule}. Write to support if you think this is a mistake.")
    else:
        author = (f"We removed your {thing}", f"It broke our rule on {rule}. Write to support if you think this is a mistake.")
    if target_type in ("user", "club"):
        author = None if action != "suspend_author" else author
    reporter = ("Thanks, we acted on your report", f"The {thing} you reported broke our rule on {rule}, and we {done}. Thank you for telling us.")
    return {"author": author, "reporter": reporter}


async def tell_outcome(session, p: dict) -> dict:
    """The notes, in the app's inbox: one to the author, one to each person
    who reported it (the reports this decision resolved). Never the admin's note."""
    from datetime import datetime as _dt

    from app.api.notifications import service as inbox

    at = _dt.fromisoformat(p["at"])
    lines = outcome_lines(p["target_type"], p["action"], p["reason"])
    reporters = list((await session.scalars(
        select(ContentReports.reporter_id).where(
            ContentReports.target_type == p["target_type"], ContentReports.target_id == p["target_id"],
            ContentReports.status == "resolved", ContentReports.resolved_at == at,
        ).distinct()
    )).all())
    told = 0
    author_id = p.get("author_id")
    if lines["author"] and author_id:
        await inbox.create_notification(session=session, user_id=int(author_id), title=lines["author"][0], description=lines["author"][1],
                                        type="report_outcome_author", data={"target_type": p["target_type"], "rule": p["reason"], "action": p["action"]})
        told += 1
    for rid in reporters:
        if author_id is not None and rid == int(author_id):
            continue
        await inbox.create_notification(session=session, user_id=int(rid), title=lines["reporter"][0], description=lines["reporter"][1],
                                        type="report_outcome_reporter", data={"target_type": p["target_type"], "rule": p["reason"], "action": p["action"]})
        told += 1
    await session.commit()
    emailed = False
    if p["action"] == "suspend_author" and author_id:
        # Batch 21 (owner, 11 Dec): a suspended account can't open the app,
        # so the author is also emailed which rule was broken. After the
        # commit, once (the provider's idempotency key), never failing the job.
        emailed = await _email_suspended(session, int(author_id), p, at)
    return {"told": told, "emailed": emailed}


def suspension_mail(target_type: str, reason: str, name: str | None = None) -> dict:
    """{subject, text, html} of the email to a suspended author (batch 21)."""
    from app.core.email import plain

    brand = plain.brand()
    thing = THINGS.get(target_type, "post")
    rule = RULES.get(reason, RULES["other"])
    first = (name or "").strip().split(" ")[0]
    whose = "Your account" if target_type == "user" else f"Your {thing}"
    paragraphs = [
        f"Hi {first}," if first else "Hi,",
        f"We suspended your {brand} account.",
        f"{whose} broke our rule on {rule}. While the account is suspended you can't sign in or use the app.",
        f"If you think this is a mistake, reply to this email or write to {settings.SUPPORT_FROM_ADDRESS}, and a person will look at it again.",
    ]
    footer = f"You're getting this because your {brand} account was suspended."
    return {"subject": f"Your {brand} account was suspended", "text": plain.text(paragraphs, footer=footer), "html": plain.render(paragraphs, footer=footer)}


async def _email_suspended(session, author_id: int, p: dict, at) -> bool:
    from starlette.concurrency import run_in_threadpool

    from app.core.email import email as email_mod

    row = (await session.execute(select(Users.email, Users.full_name).where(Users.id == author_id))).first()
    if row is None or not row[0]:
        return False
    mail = suspension_mail(p["target_type"], p["reason"], row[1])
    try:
        await run_in_threadpool(
            email_mod.send_email, recipients=[row[0]], subject=mail["subject"], text=mail["text"], html=mail["html"],
            reply_to=settings.SUPPORT_FROM_ADDRESS, idempotency_key=f"report-suspended:{author_id}:{at.isoformat()}",
        )
        return True
    except Exception:  # noqa: BLE001 - the in-app note is written; the email is best effort
        logger.warning("suspension email to user %s could not be sent", author_id, exc_info=True)
        return False


@jobs.handler(OUTCOME_JOB, max_attempts=4, timeout=60.0, priority=jobs.NORMAL)
async def _outcome_job(p: dict) -> None:
    async with jobs.scope() as session:
        await tell_outcome(session, p)
