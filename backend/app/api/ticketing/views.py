"""What the event page, the club's editor and the event's overview show of
an event's tickets: types with what is left, the waiting list, the sales."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import and_, func, or_, select

from app.api.events.models import EventRegistrationsLink
from app.api.ticketing import hidden, places, waitlist
from app.api.ticketing import types as types_mod
from app.api.ticketing.models import DEFAULT_OFFER_HOURS, DiscountCodes
from app.core import money
from app.api.links.source import WALKUP_DOMAIN


def _now() -> datetime:
    return datetime.now(timezone.utc)


def type_status(event, ttype, left: Optional[int], now: datetime) -> str:
    """on_sale, sold_out, not_started, ended, or closed (the event's registration)."""
    if not waitlist.registration_open(event, now):
        return "closed"
    starts = max([d for d in (ttype.sales_start, event.reg_startdate) if d is not None], default=None)
    if starts is not None and now < starts:
        return "not_started"
    if ttype.sales_end is not None and now >= ttype.sales_end:
        return "ended"
    if left is not None and left <= 0:
        return "sold_out"
    return "on_sale"


async def public(
    session, event, *, include_hidden: Optional[int] = None, ticket_key: Optional[str] = None, viewer=None,
) -> dict:
    """The event page's tickets. Hidden types are left out, but for the one
    a link names (`include_hidden`) with its key (`ticket_key`,
    ticketing.hidden). Makes the event's default type when it has none (the
    caller commits).

    `event` is as its caller read it in this request (both pages read it just
    before): its counts are not read again, and the types are read once, as
    the database holds them now. They were read three times (to make sure of
    the default, then the event's counts and the types again)."""
    now = _now()
    types = await types_mod.ensure(session, event, fresh=True)
    room = places.compute(event, types, await places.lines(session, event.id, now=now))
    wl_on = await waitlist.enabled(session, event)
    settings_row = await waitlist.settings_for(session, event.id) if wl_on else None
    shown = []
    for t in types:
        if t.is_hidden and (t.id != include_hidden or not hidden.may_sell(t, ticket_key)):
            continue
        left = room.for_type(t.id)
        status = type_status(event, t, left, now)
        price = types_mod.price_of(event, t, types)
        shown.append({
            "id": t.id,
            "name": t.name,
            "description": t.description,
            "price": float(price),
            "currency": "INR",
            "is_free": price == 0,
            "capacity": types_mod.capacity_of(event, t, types),
            "available": left,
            "status": status,
            "sales_start": t.sales_start,
            "sales_end": t.sales_end,
            "per_person_limit": t.per_person_limit,
            "is_hidden": bool(t.is_hidden),
            "waitlist": wl_on and status == "sold_out",
        })
    # How many wait for each type, for "38 on the waitlist" and "you'd be #39"
    # (batch 5): one grouped count on the line's index (ix_waitlist_line).
    waiting = await waitlist.waiting_by_type(session, event.id) if wl_on else {}
    for s in shown:
        n = waiting.get(s["id"], 0)
        s["waiting"] = n
        s["next_position"] = n + 1 if s["waitlist"] else None
    visible = [t for t in types if not t.is_hidden]
    out = {
        "types": shown,
        # A registration must name its type (ticket_type_id) when this is true.
        "requires_choice": len(types) > 1 and len(visible) != 1,
        "available": room.event_public,
        "sold_out": bool(shown) and all(s["status"] == "sold_out" for s in shown),
        "waitlist": {
            "enabled": wl_on,
            "offer_hours": settings_row.offer_hours if settings_row is not None else DEFAULT_OFFER_HOURS,
            "waiting": sum(waiting.get(s["id"], 0) for s in shown),
            # Batch 25: how many places usually open up before the day.
            "typical_openings": await typical_openings(session, event) if wl_on else None,
        },
        "viewer_waitlist": [],
        "requires_approval": bool(getattr(event, "requires_approval", False)),
    }
    if viewer is not None:
        out["viewer_waitlist"] = [await entry_public(session, e) for e in await waitlist.mine(session, event.id, viewer)]
        # Their own registration request, while it is open (app/api/approvals).
        from app.api.approvals import service as approvals

        out["viewer_request"] = await approvals.viewer_request(session, event.id, viewer)
        # And, once none is open, how the last one ended (declined, cancelled,
        # expired), so the page doesn't offer "Register" as if they never had.
        out["viewer_last_request"] = (
            await approvals.viewer_last_request(session, event.id, viewer) if out["viewer_request"] is None else None
        )
    return out


async def entry_public(session, entry) -> dict:
    names = await types_mod.names(session, [entry.ticket_type_id])
    return {
        "id": entry.id,
        "ticket_type_id": entry.ticket_type_id,
        "ticket_type_name": names.get(entry.ticket_type_id),
        "status": entry.status,
        "position": await waitlist.position(session, entry),
        "offer_expires_at": entry.offer_expires_at if entry.status == "offered" else None,
        "joined_at": entry.created_at,
    }


async def club_types(session, event, *, links: bool = True) -> dict:
    """The editor's list: every live type, hidden ones too, with what sold,
    and each one's link to the event page (a hidden type's with its key,
    ticketing.hidden). `links=False` (door staff) leaves the links out."""
    from app.api.subscriptions import gates

    await types_mod.ensure(session, event)
    await session.commit()
    types = await places.fresh(session, event)
    lines_ = await places.lines(session, event.id)
    room = places.compute(event, types, lines_)
    held = await _registered(session, [t.id for t in types])
    # Batch 22 (G23): each hidden type's short link, made the first time it is shown.
    from app.api.ticketing import short_links

    shorts = await short_links.for_types(session, event, types, make=links) if links else {}
    if shorts:
        await session.commit()
    return {
        "types": [
            {
                "id": t.id, "name": t.name, "description": t.description,
                "price": float(types_mod.price_of(event, t, types)),
                "capacity": types_mod.capacity_of(event, t, types) if not types_mod.follows(types) else event.max_participants,
                "sales_start": t.sales_start, "sales_end": t.sales_end, "is_hidden": bool(t.is_hidden),
                "per_person_limit": t.per_person_limit, "sort_order": t.sort_order, "is_default": bool(t.is_default),
                "sell_at_door": bool(t.sell_at_door),
                "sold": int(t.taken_count or 0), "available": room.for_type(t.id),
                "waiting": lines_.get(t.id, places.Line()).waiting,
                # The waiting list's offers; a confirmed request's hold is `held`.
                "offered": lines_.get(t.id, places.Line()).offered - lines_.get(t.id, places.Line()).held,
                "held": lines_.get(t.id, places.Line()).held,
                "has_registrations": held.get(t.id, False),
                "link": hidden.link_for(event, t) if links else None,
                "short_link": shorts.get(t.id),
            }
            for t in types
        ],
        "follows_event": types_mod.follows(types),
        "event_capacity": event.max_participants,
        "event_available": room.event_public,
        "max_types": await gates.cap(session, event.club_id, "ticket_types_per_event"),
        "currency": "INR",
    }


async def _registered(session, type_ids: list[int]) -> dict[int, bool]:
    if not type_ids:
        return {}
    R = EventRegistrationsLink
    rows = await session.scalars(
        select(R.ticket_type_id).where(R.ticket_type_id.in_(type_ids), R.is_deleted == False).distinct()  # noqa: E712
    )
    return {i: True for i in rows.all()}


async def sales(session, event) -> dict:
    """The event's overview: per type, what sold and for how much, what is
    waiting for its payment, what is left, and who is in line; and the codes
    used on its tickets. `held`: places held for confirmed registration
    requests not paid yet (app/api/approvals), apart from the waiting list's
    `offered`; both hold their places."""
    await types_mod.ensure(session, event)
    await session.commit()
    types = await places.fresh(session, event)
    R = EventRegistrationsLink
    holding = or_(R.is_paid == True, R.actual_amount == 0)  # noqa: E712
    rows = (await session.execute(
        select(
            R.ticket_type_id,
            func.count().filter(holding),
            func.count().filter(R.is_paid == True),  # noqa: E712
            func.coalesce(func.sum(R.paid_amount).filter(R.is_paid == True), 0),  # noqa: E712
            func.count().filter(and_(R.is_paid == False, R.actual_amount > 0)),  # noqa: E712
            func.coalesce(func.sum(R.discount_amount).filter(holding), 0),
            # Batch 21 (club F8.5 "Came"): checked in, by type.
            func.count().filter(R.is_attended == True),  # noqa: E712
            # Batch 22 (F8.5): walk-ins, registered at the door.
            func.count().filter(or_(R.walk_up == True, R.email.like("%@" + WALKUP_DOMAIN))),  # noqa: E712
        )
        .where(R.event_id == event.id, R.is_deleted == False)  # noqa: E712
        .group_by(R.ticket_type_id)
    )).all()
    by_type = {r[0]: r for r in rows}
    lines_ = await places.lines(session, event.id)
    room = places.compute(event, types, lines_)
    out_types = []
    totals = {"sold": 0, "paid": 0, "revenue": 0.0, "pending": 0, "discount_total": 0.0, "waiting": 0, "offered": 0, "held": 0, "checked_in": 0, "walk_ins": 0}
    for t in types:
        r = by_type.get(t.id)
        line = lines_.get(t.id, places.Line())
        item = {
            "id": t.id, "name": t.name, "price": float(types_mod.price_of(event, t, types)),
            "capacity": types_mod.capacity_of(event, t, types) if not types_mod.follows(types) else event.max_participants,
            "is_hidden": bool(t.is_hidden),
            "sold": int(r[1]) if r else 0,
            "paid": int(r[2]) if r else 0,
            "revenue": float(money.rupees(r[3])) if r else 0.0,
            "pending": int(r[4]) if r else 0,
            "discount_total": float(money.rupees(r[5])) if r else 0.0,
            "available": room.for_type(t.id),
            "waiting": line.waiting, "offered": line.offered - line.held, "held": line.held,
            "checked_in": int(r[6]) if r else 0,
            "walk_ins": int(r[7]) if r else 0,
        }
        for key in totals:
            totals[key] += item[key]
        out_types.append(item)
    untyped = by_type.get(None)
    if untyped is not None:
        totals["sold"] += int(untyped[1])
        totals["paid"] += int(untyped[2])
        totals["revenue"] += float(money.rupees(untyped[3]))
        totals["pending"] += int(untyped[4])
        totals["checked_in"] += int(untyped[6])
        totals["walk_ins"] += int(untyped[7])
    code_rows = (await session.execute(
        select(DiscountCodes.id, DiscountCodes.code, func.count(R.id), func.coalesce(func.sum(R.discount_amount), 0))
        .join(R, R.discount_code_id == DiscountCodes.id)
        .where(R.event_id == event.id, R.is_deleted == False, holding)  # noqa: E712
        .group_by(DiscountCodes.id, DiscountCodes.code)
        .order_by(func.count(R.id).desc())
        .execution_options(include_deleted=True)
    )).all()
    totals["revenue"] = round(totals["revenue"], 2)
    totals["discount_total"] = round(totals["discount_total"], 2)
    return {
        "types": out_types,
        "totals": totals,
        "codes": [{"id": i, "code": c, "uses": int(n), "discount_total": float(money.rupees(d))} for i, c, n, d in code_rows],
        "event_capacity": event.max_participants,
        "event_available": room.event_public,
        "waitlist_enabled": await waitlist.enabled(session, event),
        "currency": "INR",
    }


#: Past events looked at, and how many with a waiting list it takes to say anything.
OPENINGS_LOOKBACK, OPENINGS_MIN = 10, 3
OPENINGS_SECONDS = 600


async def typical_openings(session, event) -> Optional[dict]:
    """Batch 25: {low, high}: the places that usually opened to the waiting
    list before the day (India), from the club's last OPENINGS_LOOKBACK past
    events that had a waiting list -- their lower and upper quartile. None
    with fewer than OPENINGS_MIN such events. One grouped read, kept 10
    minutes per club."""
    if not getattr(event, "club_id", None):
        return None
    from app.api import hot_reads

    async def build():
        from sqlalchemy import text

        rows = (await session.execute(text("""
            SELECT count(w.id) FILTER (
                       WHERE w.offered_at IS NOT NULL
                         AND w.offered_at < (date_trunc('day', e.event_datetime AT TIME ZONE 'Asia/Kolkata') AT TIME ZONE 'Asia/Kolkata')
                   ) AS opened
            FROM (SELECT id, event_datetime FROM events
                  WHERE club_id = :club AND NOT is_deleted AND event_datetime < now() AND id <> :event
                  ORDER BY event_datetime DESC LIMIT 30) e
            JOIN waitlist_entries w ON w.event_id = e.id
            GROUP BY e.id, e.event_datetime
            ORDER BY e.event_datetime DESC
            LIMIT :n
        """), {"club": event.club_id, "event": event.id, "n": OPENINGS_LOOKBACK})).all()
        counts = sorted(int(r[0] or 0) for r in rows)
        if len(counts) < OPENINGS_MIN:
            return None

        def q(p: float) -> int:
            k = (len(counts) - 1) * p
            lo, hi = int(k), min(int(k) + 1, len(counts) - 1)
            return int(round(counts[lo] + (counts[hi] - counts[lo]) * (k - lo)))

        return {"low": q(0.25), "high": q(0.75), "events": len(counts)}

    return await hot_reads.kept(("typical_openings", event.club_id, event.id), OPENINGS_SECONDS, build)
