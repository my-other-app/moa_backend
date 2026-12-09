"""The admin's event page (E2, batch 9; PARITY 4.2, names as the frontend
proposed them).

- `fields`: added to /events/info for an admin only -- `confirmed_count`,
  `waitlist_count`, `refunds {count, amount, amount_paise, this_week}`,
  `payments_to` ("platform": MyOtherApp's Razorpay holds the ticket money for
  the club; "club": the club's own Razorpay) and `hosts` (host and accepted
  co-hosts with plan and Verified).
- `guest_fixes`: GET /events/admin/{id}/guest-fixes, the guests who need a
  fix: a bounced email, a college no organisation matches, or an email used
  by more than one registration. Keyset by registration id per kind.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Optional
from uuid import UUID

from sqlalchemy import func, literal, select

from app.core import money
from app.response import CustomHTTPException

KINDS = ("bounced_email", "unknown_college", "duplicate")
#: The registration form's college answer, as the event's analytics read it.
COLLEGE_KEYS = ("College Name", "Institution", "college")


async def _refunds(session, event_id: int) -> dict:
    """The club's refunds on this event (not failed) and the platform's
    (admins'), on ix_club_refunds (event_id) and ix_payment_refunds_registration."""
    from app.api.admin_ops.models import PaymentRefunds
    from app.api.club_ops.models import FAILED, ClubRefunds
    from app.api.events.models import EventRegistrationsLink as R

    week = datetime.now(timezone.utc) - timedelta(days=7)
    c_n, c_sum, c_week = (await session.execute(
        select(func.count(), func.coalesce(func.sum(ClubRefunds.amount), 0), func.count().filter(ClubRefunds.created_at >= week))
        .where(ClubRefunds.event_id == event_id, ClubRefunds.status != FAILED)
    )).one()
    p_n, p_sum, p_week = (await session.execute(
        select(func.count(), func.coalesce(func.sum(PaymentRefunds.amount), 0), func.count().filter(PaymentRefunds.created_at >= week))
        .select_from(PaymentRefunds).join(R, R.id == PaymentRefunds.registration_id)
        .where(R.event_id == event_id, PaymentRefunds.kind != "asking")
    )).one()
    paise = money.to_paise(money.rupees(c_sum) + money.rupees(p_sum))
    return {"count": int(c_n) + int(p_n), "amount": float(money.from_paise(paise)), "amount_paise": paise,
            "this_week": int(c_week) + int(p_week), "by_club": int(c_n), "by_platform": int(p_n)}


async def _hosts(session, event) -> list[dict]:
    from app.api.clubs.models import Clubs
    from app.api.cohosts import access as cohosts
    from app.api.subscriptions import service as subs

    ids = ([event.club_id] if event.club_id else []) + [c for c in await cohosts.cohost_club_ids(session, event.id) if c != event.club_id]
    if not ids:
        return []
    clubs = {c.id: c for c in (await session.scalars(select(Clubs).where(Clubs.id.in_(ids)).execution_options(include_deleted=True))).all()}
    out = []
    for cid in ids:
        club = clubs.get(cid)
        if club is None:
            continue
        plan = (await subs.resolve_entitlements(session, cid)).plan
        out.append({
            "club_id": cid, "name": club.name, "role": "host" if cid == event.club_id else "cohost",
            "plan": {"id": plan.id, "key": plan.key, "name": plan.name} if plan is not None else None,
            "verified": bool(club.verified_badge),
            # Co-hosts see the guests (everything but money, deleting and co-host management).
            "can_see_guests": True,
        })
    return out


async def fields(session, event) -> dict:
    from app.api.club_balance import service as balance
    from app.api.ticketing.models import WaitlistEntries as W

    waiting = int(await session.scalar(
        select(func.count()).select_from(W).where(W.event_id == event.id, W.status.in_(("waiting", "offered")),
                                                  W.via_request == False)  # noqa: E712
    ) or 0)
    return {
        # A paid event counts its paid places; a free one everyone registered (both trigger-kept).
        "confirmed_count": int((event.paid_count if event.has_fee else event.going_count) or 0),
        "waitlist_count": waiting,
        "refunds": await _refunds(session, event.id),
        "payments_to": await balance.payments_to(session, event.club_id) if event.club_id else None,
        "hosts": await _hosts(session, event),
    }


def _college():
    from app.api.events.models import EventRegistrationsLink as R

    return func.btrim(func.coalesce(*(func.nullif(func.btrim(R.additional_details[k].as_string()), "") for k in COLLEGE_KEYS)))


def _kind_query(kind: str, event_id: int):
    """Registrations of one kind needing a fix, with the group size for duplicates."""
    from app.api.events.models import EventRegistrationsLink as R
    from app.api.orgs.models import Organizations as O

    live = [R.event_id == event_id, R.is_deleted == False]  # noqa: E712
    college = _college()
    cols = [R.id, R.full_name, R.email, college.label("college")]
    if kind == "bounced_email":
        return select(*cols, literal(1).label("guests")).where(*live, R.email_bounced_at.isnot(None))
    if kind == "unknown_college":
        known = select(O.id).where(O.is_deleted == False, func.lower(func.btrim(O.name)) == func.lower(college))  # noqa: E712
        short = select(O.id).where(O.is_deleted == False, func.lower(O.short_name) == func.lower(college))  # noqa: E712
        return select(*cols, literal(1).label("guests")).where(*live, college.isnot(None), college != "",
                                                               ~known.exists(), ~short.exists())
    # duplicate: an email registered more than once on this event.
    key = func.lower(func.btrim(R.email))
    groups = (select(key.label("k"), func.count().label("n")).where(*live).group_by(key).having(func.count() > 1)).subquery()
    return select(*cols, groups.c.n.label("guests")).join(groups, groups.c.k == key).where(*live)


async def guest_fixes(session, event_id: int, *, kind: Optional[str] = None, limit: int = 50, after: Optional[UUID] = None) -> dict:
    from app.api.events.models import EventRegistrationsLink as R, Events

    if await session.scalar(select(Events.id).where(Events.id == event_id)) is None:
        raise CustomHTTPException(404, message="Event not found", error_code="EVENT_NOT_FOUND")
    kinds = [kind] if kind else list(KINDS)
    counts = {}
    for k in KINDS:
        counts[k] = int(await session.scalar(select(func.count()).select_from(_kind_query(k, event_id).subquery())) or 0)
    items: list[dict] = []
    for k in kinds:
        q = _kind_query(k, event_id)
        if after is not None:
            q = q.where(R.id > after)
        rows = (await session.execute(q.order_by(R.id).limit(limit))).all()
        items += [{"kind": k, "registration_id": str(r.id), "name": r.full_name, "email": r.email, "college": r.college or None,
                   "guests": int(r.guests)} for r in rows]
    nxt = items[-1]["registration_id"] if kind and len(items) == limit else None
    return {"items": items, "total": sum(counts[k] for k in kinds), "counts": counts, "next": nxt}
