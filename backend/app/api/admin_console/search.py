"""⌘K: one search across people, clubs, events, organisations and payments (G3).

Each group is one query capped at `per_group` rows (≤ 20), so a common word
costs five small index reads, not five lists:

- people, clubs, events, organisations: every word a LIKE on the row's
  normalised search_text (app.api.search.text), each served by its GIN
  trigram index (ix_users_search_trgm, ix_clubs_search_trgm,
  ix_events_search_trgm, ix_organizations_search_trgm). Words shorter than
  three letters cannot use a trigram index, so a query with none of three or
  more searches people by exact username, id or address only, and skips the
  other text groups rather than scan;
- payments: exact ids only (pay_…, order_…, a receipt, the payment's uuid),
  each a unique or btree index. A substring search over payment ids would be
  a scan of every payment.

The statement timeout is set to STATEMENT_TIMEOUT_MS for the request's
transaction, so a pathological query is cut off rather than held.

Built behind `search(...)` with Postgres as the engine, so a later move to
Meilisearch (app.core.search already holds the client and breaker for events
and clubs) replaces a group's query and keeps the response shape; the
response names the `engine` that answered.
"""
from __future__ import annotations

import uuid
from typing import Optional

import sqlalchemy as sa
from sqlalchemy import select

MAX_PER_GROUP = 20
STATEMENT_TIMEOUT_MS = 3000
MIN_WORD = 3
GROUPS = ("people", "clubs", "events", "orgs", "payments")


def _like(word: str) -> str:
    return "%" + word.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _words(folded: str) -> list[str]:
    return [w for w in folded.split(" ") if len(w) >= MIN_WORD][:6]


async def _people(session, q: str, words: list[str], limit: int) -> list[dict]:
    from app.api.users.models import Users

    exact = [Users.username == q]
    if q.isdigit() and len(q) < 10:
        exact.append(Users.id == int(q))
    if "@" in q:
        exact.append(sa.func.lower(sa.func.btrim(Users.email)) == q.lower())
    found = [sa.or_(*exact)]
    if words:
        found.append(sa.and_(*[Users.search_text.like(_like(w), escape="\\") for w in words]))
    rows = (await session.execute(
        select(Users.id, Users.full_name, Users.username, Users.email, Users.user_type, Users.is_active, Users.created_at)
        .where(Users.is_deleted == False, sa.or_(*found))  # noqa: E712
        .order_by(Users.id.desc()).limit(limit)
    )).all()
    return [{"id": r.id, "full_name": r.full_name, "username": r.username, "email": r.email,
             "user_type": getattr(r.user_type, "value", r.user_type), "is_active": r.is_active,
             "created_at": r.created_at.isoformat() if r.created_at else None} for r in rows]


async def _clubs(session, words: list[str], limit: int) -> list[dict]:
    from app.api.clubs.models import Clubs

    if not words:
        return []
    rows = (await session.execute(
        select(Clubs.id, Clubs.name, Clubs.slug, Clubs.is_verified)
        .where(Clubs.is_deleted == False, *[Clubs.search_text.like(_like(w), escape="\\") for w in words])  # noqa: E712
        .order_by(Clubs.id.desc()).limit(limit)
    )).all()
    extra = await _club_extras(session, [r.id for r in rows])
    return [{"id": r.id, "name": r.name, "slug": r.slug, "is_verified": r.is_verified, **extra.get(r.id, {})} for r in rows]


async def _club_extras(session, ids: list[int]) -> dict:
    """Batch 21 (admin K1): each found club's city, followers, plan, open
    support cases and what it is owed: one grouped read each, for at most
    MAX_PER_GROUP clubs."""
    if not ids:
        return {}
    from app.api.admin_console import club_plans
    from app.api.admin_ops.models import ClubPayouts
    from app.api.club_balance.service import paise, rupees
    from app.api.clubs.models import ClubUsersLink, Clubs
    from app.api.support.models import UNFINISHED, SupportCases

    city = dict((await session.execute(select(Clubs.id, Clubs.location_name).where(Clubs.id.in_(ids)))).all())
    followers = dict((await session.execute(
        select(ClubUsersLink.club_id, sa.func.count()).where(ClubUsersLink.club_id.in_(ids), ClubUsersLink.is_following == True,  # noqa: E712
                                                             ClubUsersLink.is_deleted == False).group_by(ClubUsersLink.club_id)  # noqa: E712
    )).all())
    cases = dict((await session.execute(
        select(SupportCases.requester_club_id, sa.func.count()).where(SupportCases.requester_club_id.in_(ids), SupportCases.status.in_(UNFINISHED))
        .group_by(SupportCases.requester_club_id)
    )).all())
    owed = dict((await session.execute(
        select(ClubPayouts.club_id, sa.func.coalesce(sa.func.sum(ClubPayouts.amount), 0))
        .where(ClubPayouts.club_id.in_(ids), ClubPayouts.status == "due", ClubPayouts.voided_at.is_(None)).group_by(ClubPayouts.club_id)
    )).all())
    plans = await club_plans.current_plans(session, ids)
    return {i: {"city": city.get(i), "followers_count": int(followers.get(i, 0)), "plan": (plans.get(i) or {}).get("name"),
                "open_cases": int(cases.get(i, 0)), "owed": rupees(paise(owed.get(i, 0)))} for i in ids}


async def _events(session, words: list[str], limit: int) -> list[dict]:
    from app.api.events.models import Events

    if not words:
        return []
    rows = (await session.execute(
        select(Events.id, Events.name, Events.slug, Events.club_id, Events.event_datetime)
        .where(Events.is_deleted == False, *[Events.search_text.like(_like(w), escape="\\") for w in words])  # noqa: E712
        .order_by(Events.event_datetime.desc(), Events.id.desc()).limit(limit)
    )).all()
    return [{"id": r.id, "name": r.name, "slug": r.slug, "club_id": r.club_id,
             "event_datetime": r.event_datetime.isoformat() if r.event_datetime else None} for r in rows]


async def _orgs(session, q: str, limit: int) -> list[dict]:
    from app.api.orgs.models import Organizations
    from app.api.search import text as stext

    words = _words(await stext.normalise_org(session, q))
    if not words:
        return []
    rows = (await session.execute(
        select(Organizations.id, Organizations.name, Organizations.type, Organizations.is_blocked)
        .where(Organizations.is_deleted == False, *[Organizations.search_text.like(_like(w), escape="\\") for w in words])  # noqa: E712
        .order_by(Organizations.id.desc()).limit(limit)
    )).all()
    return [{"id": r.id, "name": r.name, "type": getattr(r.type, "value", r.type), "is_blocked": r.is_blocked} for r in rows]


async def _payments(session, q: str, limit: int) -> list[dict]:
    from app.api.payments.models import PaymentLogs, PaymentOrders

    term = q.strip()
    if not term or " " in term or len(term) > 64:
        return []
    match = [PaymentLogs.razorpay_payment_id == term,
             PaymentLogs.order_id.in_(select(PaymentOrders.id).where(
                 sa.or_(PaymentOrders.razorpay_order_id == term, PaymentOrders.receipt == term)))]
    try:
        match.append(PaymentLogs.id == uuid.UUID(term))
    except ValueError:
        pass
    rows = (await session.execute(
        select(PaymentLogs.id, PaymentLogs.razorpay_payment_id, PaymentLogs.amount, PaymentLogs.status, PaymentLogs.created_at,
               PaymentLogs.order_id)
        .where(PaymentLogs.is_deleted == False, sa.or_(*match))  # noqa: E712
        .order_by(PaymentLogs.created_at.desc()).limit(limit)
    )).all()
    labels: dict = {}
    if rows:
        # Batch 21 (admin K1): what the payment was for, as the payments list says it.
        from sqlalchemy.orm import joinedload

        from app.api.payments import admin_rows

        full = (await session.scalars(select(PaymentLogs).options(joinedload(PaymentLogs.order)).where(PaymentLogs.id.in_([r.id for r in rows])))).all()
        labels = {k: (v.get("for_label") or None) for k, v in (await admin_rows.extras(session, full)).items()}
    return [{"id": str(r.id), "razorpay_payment_id": r.razorpay_payment_id, "amount": float(r.amount or 0),
             "status": getattr(r.status, "value", r.status), "order_id": str(r.order_id),
             "created_at": r.created_at.isoformat() if r.created_at else None, "label": labels.get(r.id)} for r in rows]


async def search(session, q: str, *, per_group: int = 5, groups: Optional[set[str]] = None) -> dict:
    from app.api.search import text as stext

    q = " ".join((q or "").split())[:100]
    want = set(groups or GROUPS) & set(GROUPS)
    limit = max(1, min(int(per_group), MAX_PER_GROUP))
    out: dict = {"q": q, "engine": "postgres", "per_group": limit, "groups": {g: [] for g in GROUPS if g in want}}
    if not q:
        return out
    await session.execute(sa.text(f"SET LOCAL statement_timeout = {STATEMENT_TIMEOUT_MS}"))
    words = _words(await stext.normalise(session, q))
    if "people" in want:
        out["groups"]["people"] = await _people(session, q, words, limit)
    if "clubs" in want:
        out["groups"]["clubs"] = await _clubs(session, words, limit)
    if "events" in want:
        out["groups"]["events"] = await _events(session, words, limit)
    if "orgs" in want:
        out["groups"]["orgs"] = await _orgs(session, q, limit)
    if "payments" in want:
        out["groups"]["payments"] = await _payments(session, q, limit)
    out["short_query"] = not words
    return out
