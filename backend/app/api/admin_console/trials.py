"""Club trials for Sales (B1 "Trials ending") and the "Extend trial" action.

A club's trial is one of two kinds, the one that decides its plan now
(subscriptions.service.active_trial): an admin's Enterprise trial laid over
everything, else the free trial (trial_plan_id). A Razorpay checkout trial
(status `trial` with a mandate) is listed too, as kind "checkout".

- ending(): trials whose end falls in the next `days` (1-30, default 7):
  {count, items, next_before}, keyset on (ends_at, subscription id). The two
  partial indexes from b3_trial_ends_ix keep the window off every other row;
  the count is kept COUNT_SECONDS for the Sales tile.
- extend(): moves a running free or Enterprise trial's end `days` later
  (1-90), separate from extend grace. A checkout trial is Razorpay's and is
  refused (409 TRIAL_AT_RAZORPAY). The "ends soon" reminder is armed again,
  the change is audited and the admins' bell hears of it.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Optional

import sqlalchemy as sa
from sqlalchemy import select

from app.api import hot_reads
from app.response import CustomHTTPException

COUNT_SECONDS = 60.0
MAX_DAYS = 30


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _kind_and_end(now):
    from app.api.subscriptions.models import ClubSubscriptions as S, SubscriptionStatus

    ent_live = sa.and_(S.enterprise_trial_plan_id.isnot(None), S.enterprise_trial_ends_at > now)
    free_live = sa.and_(S.trial_plan_id.isnot(None), S.trial_ends_at > now)
    checkout = sa.and_(S.status == SubscriptionStatus.trial, S.trial_plan_id.is_(None), S.trial_ends_at > now)
    kind = sa.case((ent_live, "enterprise"), (free_live, "free"), (checkout, "checkout"), else_=None)
    end = sa.case((ent_live, S.enterprise_trial_ends_at), (free_live, S.trial_ends_at), (checkout, S.trial_ends_at), else_=None)
    return kind, end


def _window(now, days: int):
    from app.api.subscriptions.models import ClubSubscriptions as S

    until = now + timedelta(days=days)
    # Index-backed: each arm is one of the two partial indexes' ranges.
    return sa.and_(S.is_deleted == False, sa.or_(  # noqa: E712
        sa.and_(S.trial_ends_at > now, S.trial_ends_at <= until),
        sa.and_(S.enterprise_trial_ends_at > now, S.enterprise_trial_ends_at <= until),
    ))


def _cursor(before: Optional[str]):
    if not before:
        return None
    try:
        # A "+" in the offset arrives as a space when the caller did not encode it.
        at, _, ident = before.replace(" ", "+").rpartition("|")
        return datetime.fromisoformat(at), int(ident)
    except ValueError:
        raise CustomHTTPException(422, message="before is the next_before of the last page.", error_code="INVALID_CURSOR") from None


async def _count(session, days: int) -> int:
    from app.api.subscriptions.models import ClubSubscriptions as S

    now = _now()
    _kind, end = _kind_and_end(now)
    return int(await session.scalar(select(sa.func.count()).select_from(S).where(
        _window(now, days), end.isnot(None), end <= now + timedelta(days=days))) or 0)


def _has_card():
    """A card (a Razorpay mandate) on file: the subscription was authenticated
    at Razorpay. A checkout trial always has one; the free trial never needs
    one, so it has one only if the club also subscribed."""
    from app.api.subscriptions.models import ClubSubscriptions as S

    return sa.and_(S.razorpay_subscription_id.isnot(None), S.authenticated_at.isnot(None))


async def without_card(session, days: int = 7) -> int:
    """Batch 20 group B (M3 Needs attention): trials ending within `days` with no card on file."""
    from app.api.subscriptions.models import ClubSubscriptions as S

    now = _now()
    _kind, end = _kind_and_end(now)
    return int(await session.scalar(select(sa.func.count()).select_from(S).where(
        _window(now, days), end.isnot(None), end <= now + timedelta(days=days), sa.not_(_has_card()))) or 0)


async def count(session, days: int = 7) -> int:
    return await hot_reads.kept(("admin-trials-ending", days), COUNT_SECONDS, lambda: _count(session, days))


async def ending(session, *, days: int = 7, before: Optional[str] = None, limit: int = 25) -> dict:
    from app.api.clubs.models import Clubs
    from app.api.subscriptions.models import ClubSubscriptions as S, Plans

    days = max(1, min(int(days), MAX_DAYS))
    now = _now()
    kind, end = _kind_and_end(now)
    plan_id = sa.case((kind == "enterprise", S.enterprise_trial_plan_id), (kind == "free", S.trial_plan_id), else_=S.plan_id)
    inner = (select(S.id.label("sid"), S.club_id, kind.label("kind"), end.label("ends_at"), plan_id.label("plan_id"),
                    S.plan_id.label("underlying_plan_id"), S.status, _has_card().label("has_card"))
             .where(_window(now, days)).subquery())
    q = (select(inner, Clubs.name.label("club_name"), Clubs.slug.label("club_slug"), Plans.name.label("plan_name"), Plans.key.label("plan_key"))
         .join(Clubs, Clubs.id == inner.c.club_id).outerjoin(Plans, Plans.id == inner.c.plan_id)
         .where(inner.c.ends_at.isnot(None), inner.c.ends_at <= now + timedelta(days=days)))
    cur = _cursor(before)
    if cur:
        q = q.where(sa.tuple_(inner.c.ends_at, inner.c.sid) > sa.tuple_(sa.literal(cur[0]), sa.literal(cur[1])))
    rows = (await session.execute(q.order_by(inner.c.ends_at, inner.c.sid).limit(limit + 1))).mappings().all()
    more = len(rows) > limit
    rows = rows[:limit]
    items = [{
        "subscription_id": r["sid"], "club": {"id": r["club_id"], "name": r["club_name"], "slug": r["club_slug"]},
        "kind": r["kind"], "plan": {"id": r["plan_id"], "name": r["plan_name"], "key": r["plan_key"]},
        "ends_at": r["ends_at"].isoformat(), "days_left": max(0, (r["ends_at"] - now).days),
        "status": getattr(r["status"], "value", r["status"]),
        "has_card": bool(r["has_card"]) or r["kind"] == "checkout",
    } for r in rows]
    nxt = f"{rows[-1]['ends_at'].isoformat()}|{rows[-1]['sid']}" if more and rows else None
    return {"days": days, "count": await count(session, days), "items": items, "next_before": nxt}


async def extend(session, admin, club_id: int, *, days: int, which: Optional[str], request=None):
    from app.api.audit import service as audit
    from app.api.clubs.models import Clubs
    from app.api.subscriptions import notices, service
    from app.api.subscriptions.models import SubscriptionStatus

    club = await session.get(Clubs, club_id)
    if club is None or club.is_deleted:
        raise CustomHTTPException(404, message="Club not found", error_code="CLUB_NOT_FOUND")
    now = _now()
    row = await service.get_club_subscription(session, club_id, for_update=True)
    which = which or ("enterprise" if service.enterprise_trial_live(row, now)
                      else "free" if service.free_trial_live(row, now) else None)
    if which is None and row is not None and row.status == SubscriptionStatus.trial and row.trial_ends_at and row.trial_ends_at > now:
        raise CustomHTTPException(409, message="This trial is Razorpay's (set at checkout); it can't be extended here.",
                                  error_code="TRIAL_AT_RAZORPAY")
    live = (service.enterprise_trial_live(row, now) if which == "enterprise"
            else service.free_trial_live(row, now) if which == "free" else False)
    if not live:
        raise CustomHTTPException(409, message="This club has no trial running.", error_code="NO_TRIAL")
    if which == "enterprise":
        was = row.enterprise_trial_ends_at
        row.enterprise_trial_ends_at = was + timedelta(days=days)
        row.enterprise_trial_reminded_at = None
        new = row.enterprise_trial_ends_at
    else:
        was = row.trial_ends_at
        row.trial_ends_at = was + timedelta(days=days)
        # A club on the free trial only is billed to the trial's end.
        if row.current_period_end == was:
            row.current_period_end = row.trial_ends_at
        row.trial_reminded_at = None
        new = row.trial_ends_at
    label = "Enterprise" if which == "enterprise" else "free"
    await audit.record(session, actor=admin, action=f"subscription.{which}_trial_extend", entity_type="club", entity_id=club_id,
                       summary=f"Extended {club.name}'s {label} trial by {days} day{'s' if days != 1 else ''}, to {notices.day(new)}"[:255],
                       details={"subscription_id": row.id, "trial": which, "days": days, "was_ending": was.isoformat(),
                                "ends_at": new.isoformat()}, request=request)
    for d in range(1, MAX_DAYS + 1):
        hot_reads.forget(("admin-trials-ending", d))
    return row, which, was, new
