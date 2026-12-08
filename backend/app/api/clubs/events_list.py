"""The club's events, as the list page needs them.

A row is the event plus what an organiser checks it for: how many are in
(and of how many), how many came, what it has brought in, whether sign-up is
open right now, whether the door is. Above the list sit the figures for the
season and the count of things waiting on somebody.
"""
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi.encoders import jsonable_encoder
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import INTERVAL
from sqlalchemy.orm import joinedload

from app.api.checkins.models import CheckIns
from app.api.checkins.service import door_open, opens_before, shuts_after
from app.api.closeout.models import EventStatus
from app.api.closeout.service import stage as closeout_stage
from app.api.events.models import EventRegistrationsLink, Events
from app.api.finance.service import _per_event

SCOPES = ("upcoming", "now", "draft", "past", "all")
SORTS = ("soonest", "latest", "registered", "viewed")
CLOSING_SOON = timedelta(hours=48)


def _ends_at_sql():
    return Events.event_datetime + func.cast(func.concat(Events.duration, " HOURS"), INTERVAL)


def ends_at(event: Events) -> datetime:
    return event.event_datetime + timedelta(hours=event.duration or 0)


def door_is_open(event: Events, now: datetime) -> bool:
    """The gate admits now: its switch says so, and the event is within its
    opening time before the start and its closing time after the end."""
    if not door_open(event, now):
        return False
    return event.event_datetime - timedelta(minutes=opens_before(event)) <= now <= ends_at(event) + timedelta(minutes=shuts_after(event))


def registration_open(event: Events, regs: int, now: datetime) -> bool:
    """Whether someone could sign up this minute."""
    if (event.lifecycle or EventStatus.published) not in (EventStatus.published, EventStatus.live):
        return False
    if ends_at(event) <= now:
        return False
    if event.reg_startdate and event.reg_startdate > now:
        return False
    if event.reg_enddate and event.reg_enddate < now:
        return False
    if event.max_participants and regs >= event.max_participants:
        return False
    return True


def draft_missing(event: Events) -> list[str]:
    """What a draft still lacks before it is worth publishing, from the row
    itself (no query): venue · poster · description · price."""
    missing = []
    if not event.is_online and not (event.location_name or "").strip():
        missing.append("venue")
    if not event.poster and not event.images:
        missing.append("poster")
    if not (event.about or "").strip():
        missing.append("description")
    if event.has_fee and not event.reg_fee:
        missing.append("price")
    return missing


def row_hint(event: Events, regs: int, attended: int, checked: int, pending: int, now: datetime) -> Optional[dict]:
    """The one-line status under an event row on /v2/events (club O2), the
    most pressing first. Built only from what the page query already read:
    no statement per row.

    kind: doors_open {count=checked in, of=registered} · requests_waiting
    {count} · closing_soon {at=registration closes, count=taken, of=places} ·
    full {count, of} · draft_missing {missing[]} · draft_ready ·
    attendance_unmarked {count=registered} · starts_soon {at}. None: nothing
    to say."""
    lifecycle = event.lifecycle or EventStatus.published
    ends = ends_at(event)
    hint = lambda kind, **kw: {"kind": kind, "at": kw.get("at"), "count": kw.get("count"), "of": kw.get("of"), "missing": kw.get("missing")}  # noqa: E731
    if lifecycle is EventStatus.draft:
        missing = draft_missing(event)
        return hint("draft_missing", missing=missing) if missing else hint("draft_ready")
    if lifecycle in (EventStatus.cancelled, EventStatus.archived):
        return None
    if ends > now and door_is_open(event, now):
        return hint("doors_open", count=checked, of=regs)
    if pending:
        return hint("requests_waiting", count=pending)
    if ends > now:
        if event.reg_enddate and now < event.reg_enddate <= now + CLOSING_SOON and registration_open(event, regs, now):
            return hint("closing_soon", at=event.reg_enddate, count=regs, of=event.max_participants)
        if event.max_participants and regs >= event.max_participants:
            return hint("full", count=regs, of=event.max_participants)
        if event.event_datetime > now and event.event_datetime <= now + timedelta(hours=24):
            return hint("starts_soon", at=event.event_datetime)
        return None
    if regs > 0 and attended == 0 and checked == 0:
        return hint("attendance_unmarked", count=regs)
    return None


def _counts():
    reg = select(func.count(EventRegistrationsLink.id)).where(EventRegistrationsLink.event_id == Events.id, EventRegistrationsLink.is_deleted == False).correlate(Events).scalar_subquery()  # noqa: E712
    attended = select(func.count(EventRegistrationsLink.id)).where(EventRegistrationsLink.event_id == Events.id, EventRegistrationsLink.is_attended == True, EventRegistrationsLink.is_deleted == False).correlate(Events).scalar_subquery()  # noqa: E712
    checked = select(func.count(CheckIns.id)).where(CheckIns.event_id == Events.id).correlate(Events).scalar_subquery()
    return reg, attended, checked


def _scoped(query, scope: str, now):
    ends = _ends_at_sql()
    if scope == "upcoming":
        return query.where(ends >= now, Events.lifecycle != EventStatus.draft)
    if scope == "now":
        return query.where(Events.lifecycle == EventStatus.live)
    if scope == "draft":
        return query.where(Events.lifecycle == EventStatus.draft)
    if scope == "past":
        return query.where(ends < now)
    return query


ROLES = ("all", "hosted", "cohosted")


def _of_club(club_id: int, role: str = "all"):
    """The club's events: those it hosts, those it co-hosts (app/api/cohosts), or both."""
    from app.api.cohosts import access as cohosts

    if role == "hosted":
        return Events.club_id == club_id
    if role == "cohosted":
        return Events.id.in_(cohosts.cohosted_event_ids(club_id))
    return cohosts.hosted_or_cohosted(club_id)


async def list_events(session, club_id: int, *, scope: str = "all", sort: Optional[str] = None, search: Optional[str] = None, limit: int = 20, offset: int = 0, is_ended: Optional[bool] = None, role: str = "all") -> tuple[list, int]:
    from app.api.cohosts import access as cohosts

    now = func.now()
    reg, attended, checked = _counts()
    # The club's own events and those it co-hosts, each once.
    base = select(Events).where(_of_club(club_id, role), Events.is_deleted == False)  # noqa: E712
    # The old switch still works: is_ended maps onto the scopes.
    if is_ended is True and scope == "all":
        scope = "past"
    elif is_ended is False and scope == "all":
        scope = "upcoming"
    base = _scoped(base, scope, now)
    if search and search.strip():
        base = base.where(Events.name.ilike(f"%{search.strip()}%"))

    total = await session.scalar(select(func.count()).select_from(base.subquery())) or 0

    order = {
        "soonest": (Events.event_datetime.asc(),),
        "latest": (Events.event_datetime.desc(),),
        "registered": (reg.desc(), Events.event_datetime.desc()),
        "viewed": (Events.page_views.desc().nulls_last(), Events.event_datetime.desc()),
    }.get(sort or ("soonest" if scope in ("upcoming", "now") else "latest"), (Events.event_datetime.desc(),))

    q = select(Events, reg, attended, checked).where(Events.id.in_(select(base.subquery().c.id))).options(joinedload(Events.category), joinedload(Events.club)).order_by(*order).limit(limit).offset(offset)
    rows = (await session.execute(q)).all()
    money = await _per_event(session, [e.id for e, *_ in rows])
    # Registration requests waiting for the club (app/api/approvals).
    from app.api.approvals import service as approvals

    # One grouped statement for the page, never a subquery a row.
    asked = await approvals.totals(session, [e.id for e, *_ in rows])
    # Each event's co-hosts, for the page in one statement (app/api/cohosts).
    shared = await cohosts.refs(session, [e.id for e, *_ in rows])
    at = datetime.now(timezone.utc)
    items = []
    for event, regs, attended_n, checked_n in rows:
        m = money[event.id]
        items.append(
            jsonable_encoder(event)
            | {
                "viewer_role": "host" if event.club_id == club_id else "cohost",
                "cohosts": shared.get(event.id, []),
                "requires_approval": bool(event.requires_approval),
                "high_demand_label": bool(event.high_demand_label),
                "requests_pending": asked.get(event.id, {}).get("pending", 0),
                "requests_total": asked.get(event.id, {}).get("total", 0),
                "registration_count": regs, "attended_count": attended_n, "checked_in": checked_n,
                "status": event.status, "max_participants": event.max_participants,
                # draft / published / live / ended / closed / archived / cancelled (batch 3)
                "stage": closeout_stage(event, at),
                "collected": float(m["tickets"] + m["merch"]), "outstanding": float(m["outstanding"]),
                "door_open": door_is_open(event, at), "registration_open": registration_open(event, regs, at),
                "ends_at": ends_at(event),
                # The row's one-line status (club O2); null: nothing to say.
                "hint": jsonable_encoder(row_hint(event, regs, attended_n, checked_n, asked.get(event.id, {}).get("pending", 0), at)),
            }
        )
    # Which version of its questions each is on (app/api/missing_answers): one statement.
    from app.api.missing_answers import service as missing_answers

    await missing_answers.attach_form_meta(session, items)
    return items, total


async def figures(session, club_id: int) -> dict:
    """The season above the list: what is coming, who is in, what it brought, and what waits.

    The counts include the events the club co-hosts (app/api/cohosts), with
    `cohosted_upcoming` saying how many of the upcoming are; the money is
    the club's own events' only -- a co-hosted event's went to its host."""
    now = datetime.now(timezone.utc)
    reg, attended, checked = _counts()
    live = select(Events, reg, attended, checked).where(_of_club(club_id), Events.is_deleted == False, Events.lifecycle != EventStatus.archived)  # noqa: E712
    rows = (await session.execute(live.options(joinedload(Events.category)))).all()
    regs_of = {e.id: r for e, r, _a, _c in rows}
    checked_of = {e.id: c for e, _r, _a, c in rows}
    upcoming = [(e, r) for e, r, _a, _c in rows if ends_at(e) > now and e.lifecycle is not EventStatus.draft]
    own_upcoming = [(e, r) for e, r in upcoming if e.club_id == club_id]
    money = await _per_event(session, [e.id for e, _ in own_upcoming])
    next_event = min((e for e, _ in upcoming), key=lambda e: e.event_datetime, default=None)
    closing_soon = [e for e, r in upcoming if e.reg_enddate and now < e.reg_enddate <= now + CLOSING_SOON and registration_open(e, r, now)]
    doors_open = [e for e, _r in upcoming if door_is_open(e, now)]
    unmarked = [e for e, r, a, c in rows if ends_at(e) <= now and r > 0 and a == 0 and c == 0 and e.lifecycle is not EventStatus.draft]
    stale_drafts = [e for e, *_ in rows if e.lifecycle is EventStatus.draft and e.event_datetime <= now + timedelta(days=7)]
    from app.api.approvals import service as approvals

    # Batch 8: each open door's name -- the event's first active door (by its
    # order), all of them in `doors`; one query over ix doors.event_id.
    door_names: dict = {}
    if doors_open:
        from app.api.checkins.models import Doors

        for event_id, name in (await session.execute(
            select(Doors.event_id, Doors.name).where(Doors.event_id.in_([e.id for e in doors_open]), Doors.active == True)  # noqa: E712
            .order_by(Doors.event_id, Doors.sort_order, Doors.created_at)
        )).all():
            door_names.setdefault(event_id, []).append(name)
    asked = await approvals.totals(session, [e.id for e, *_ in rows])
    waiting = {e: t["pending"] for e, t in asked.items() if t["pending"]}
    return {
        "upcoming": len(upcoming),
        "next_event": {"id": next_event.id, "name": next_event.name, "starts_at": next_event.event_datetime} if next_event else None,
        "registered": sum(r for _, r in upcoming),
        # Registration requests on the events to come (app/api/approvals).
        "requires_approval": any(e.requires_approval for e, _ in upcoming),
        "requests_pending": sum(asked.get(e.id, {}).get("pending", 0) for e, _ in upcoming),
        "requests_total": sum(asked.get(e.id, {}).get("total", 0) for e, _ in upcoming),
        "capacity": sum(e.max_participants for e, _ in upcoming if e.max_participants) or None,
        "collected": float(sum((money[e.id]["tickets"] + money[e.id]["merch"] for e, _ in own_upcoming), 0)),
        "outstanding": float(sum((money[e.id]["outstanding"] for e, _ in own_upcoming), 0)),
        # Of the upcoming, those the club co-hosts (app/api/cohosts).
        "cohosted_upcoming": sum(1 for e, _ in upcoming if e.club_id != club_id),
        "attention": {
            # Detail lines (additive): taken of places, checked in of registered,
            # registered with nobody marked, what a draft lacks.
            "closing_soon": [{"id": e.id, "name": e.name, "at": e.reg_enddate, "registered": regs_of[e.id], "places": e.max_participants}
                             for e in sorted(closing_soon, key=lambda e: e.reg_enddate)],
            "doors_open": [{"id": e.id, "name": e.name, "checked_in": checked_of[e.id], "registered": regs_of[e.id],
                            "door": (door_names.get(e.id) or [None])[0], "doors": door_names.get(e.id, [])} for e in doors_open],
            "unmarked": [{"id": e.id, "name": e.name, "registered": regs_of[e.id]} for e in sorted(unmarked, key=lambda e: e.event_datetime, reverse=True)],
            "stale_drafts": [{"id": e.id, "name": e.name, "at": e.event_datetime, "missing": draft_missing(e)} for e in stale_drafts],
            # Registration requests waiting for the club (app/api/approvals).
            "requests_pending": [
                {"id": e.id, "name": e.name, "count": waiting[e.id]} for e, *_ in rows if waiting.get(e.id)
            ],
        },
        "past": sum(1 for e, *_ in rows if ends_at(e) <= now and e.lifecycle is not EventStatus.draft),
        "drafts": sum(1 for e, *_ in rows if e.lifecycle is EventStatus.draft),
        "generated_at": now,
    }


__all__ = ["list_events", "figures", "SCOPES", "SORTS", "ROLES"]
