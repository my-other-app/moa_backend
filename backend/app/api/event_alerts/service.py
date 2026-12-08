"""Email alerts about new events (batch 5, items 8 and 10): see models.py.

The digest is built on the job queue (app.core.jobs): a leader-only sweep
(sweep.py) hands each due alert to the job `event_alerts.digest`, which
finds what is new for it and sends one mail through the platform mailer
(app.core.email.email.send_email, idempotent per alert and run). The
confirmation mail is the job `event_alerts.confirm_mail`.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import uuid
from datetime import datetime, timedelta, timezone
from typing import Optional
from urllib.parse import urlencode

from sqlalchemy import delete, func, select

from app.api.event_alerts.models import EventAlerts
from app.config import settings
from app.core import jobs, public_urls
from app.core.mail import links as signed
from app.response import CustomHTTPException

logger = logging.getLogger(__name__)

KINDS = ("search", "club_next")
CONFIRM_JOB = "event_alerts.confirm_mail"
DIGEST_JOB = "event_alerts.digest"
#: Live alerts one address may hold.
MAX_PER_EMAIL = 20
#: An unconfirmed alert is deleted after this.
CONFIRM_DAYS = 7
#: A confirmation mail is sent again for the same alert at most this often.
RESEND_AFTER = timedelta(minutes=10)
#: A search digest at most this often (weekly since batch 7: the owner's
#: decision, as Figma's box says); a club's next event is looked for this
#: often and told in a single mail of its own.
DIGEST_EVERY = timedelta(days=7)
FREQUENCY = "weekly"
CLUB_NEXT_EVERY = timedelta(hours=1)
#: "Tell me about the next one" gives up after a year without one.
CLUB_NEXT_LIFETIME = timedelta(days=365)
#: Events in one digest (a week's worth).
DIGEST_MAX = 12

FILTER_KEYS = {"q": str, "category": int, "topic": str, "interest": int, "type": str, "price": str, "lat": float, "lng": float, "radius_km": float}
TYPES, PRICES = ("any", "in_person", "online"), ("any", "free", "paid")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _refuse(status: int, message: str, code: str, **errors) -> CustomHTTPException:
    return CustomHTTPException(status, message=message, error_code=code, errors=errors or None)


def canonical(filters: Optional[dict]) -> dict:
    """The events list's filters an alert keeps, typed, defaults left out (so
    the same search is the same key whichever way it was written)."""
    out = {}
    for k, kind in FILTER_KEYS.items():
        v = (filters or {}).get(k)
        if v is None or v == "":
            continue
        try:
            v = kind(v)
        except (TypeError, ValueError):
            raise _refuse(422, f"{k} is not a {kind.__name__}.", "INVALID_FILTER", field=k)
        if kind is str:
            v = " ".join(v.split())[:100].lower() if k == "q" else v.strip()[:80]
            if not v:
                continue
        out[k] = v
    if out.get("type") not in (None, *TYPES) or out.get("price") not in (None, *PRICES):
        raise _refuse(422, "type is any, in_person or online; price is any, free or paid.", "INVALID_FILTER")
    for k, default in (("type", "any"), ("price", "any")):
        if out.get(k) == default:
            out.pop(k)
    if ("lat" in out) != ("lng" in out):
        raise _refuse(422, "Send lat and lng together.", "INVALID_FILTER", field="lat")
    if "lat" in out:
        if not (-90 <= out["lat"] <= 90 and -180 <= out["lng"] <= 180):
            raise _refuse(422, "That place is not on the map.", "INVALID_FILTER", field="lat")
        out["lat"], out["lng"] = round(out["lat"], 3), round(out["lng"], 3)
        out["radius_km"] = min(max(float(out.get("radius_km", 50)), 1.0), 500.0)
    else:
        out.pop("radius_km", None)
    return out


def key_of(kind: str, filters: dict, club_id: Optional[int]) -> str:
    raw = json.dumps([kind, club_id, filters], sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()


def _token(alert_id, action: str) -> str:
    return signed.sign(f"event-alert:{action}:{alert_id}")


def token_ok(alert_id, action: str, token: str) -> bool:
    return signed.verify(f"event-alert:{action}:{alert_id}", token or "")


def link(alert_id, action: str) -> str:
    """The mail's link to the API's page (confirm | unsubscribe): a page with
    a button, so a link scanner opening it changes nothing."""
    query = urlencode({"a": str(alert_id), "t": _token(alert_id, action)})
    return f"{settings.PUBLIC_API_URL.rstrip('/')}/api/v1/event-alerts/{action}?{query}"


def out(a: EventAlerts) -> dict:
    return {
        "id": str(a.id), "kind": a.kind, "label": a.label, "filters": a.filters or {}, "club_id": a.club_id,
        "source_event_id": a.source_event_id, "status": "active" if a.confirmed_at else "confirm_sent",
        "created_at": a.created_at.isoformat() if a.created_at else None,
        "last_sent_at": a.last_sent_at.isoformat() if a.last_sent_at else None,
        # Batch 7: a search alert is a weekly digest; "Tell me about the next one" is one mail.
        "frequency": FREQUENCY if a.kind == "search" else "once",
        "next_run_at": a.next_run_at.isoformat() if a.next_run_at and a.confirmed_at and not a.ended_at else None,
    }


async def _club_of_event(session, event_id: int) -> tuple[int, str]:
    """The club of an event whose page the public may open (cancelled and held ones included)."""
    from app.api.discover import service as discover

    found = await discover.public_event_ids(session, str(event_id))
    if found is None or found[1] is None:
        raise _refuse(404, "Event not found", "EVENT_NOT_FOUND")
    from app.api.clubs.models import Clubs

    name = await session.scalar(select(Clubs.name).where(Clubs.id == found[1]))
    return found[1], name or "the club"


async def subscribe(
    session, *, kind: str, email: Optional[str], user=None, filters: Optional[dict] = None,
    label: Optional[str] = None, event_id: Optional[int] = None,
) -> dict:
    """Make (or find) the alert. Signed in with a verified address and no
    other address given: active at once. Otherwise a confirmation mail goes
    (again at most once in RESEND_AFTER) and the answer says so -- the same
    answer whether or not the address already had the alert, so it tells a
    stranger nothing about anyone's alerts. The caller commits nothing."""
    if kind not in KINDS:
        raise _refuse(422, "kind is search or club_next.", "INVALID_KIND")
    own = (getattr(user, "email", None) or "").strip().lower() or None
    address = (email or "").strip().lower() or own
    if not address or "@" not in address or len(address) > 254:
        raise _refuse(422, "Give an email address.", "EMAIL_REQUIRED", field="email")
    club_id = source_event_id = None
    if kind == "search":
        filters = canonical(filters)
    else:
        if event_id is None:
            raise _refuse(422, "Say which event's club.", "EVENT_REQUIRED", field="event_id")
        club_id, club_name = await _club_of_event(session, event_id)
        filters, source_event_id = {}, event_id
        label = label or f"The next event from {club_name}"[:120]
    key = key_of(kind, filters, club_id)
    trusted = own is not None and address == own and bool(getattr(user, "email_verified", False))
    now = _now()
    row = await session.scalar(select(EventAlerts).where(EventAlerts.email == address, EventAlerts.filters_key == key, EventAlerts.ended_at.is_(None)))
    if row is None:
        live = int(await session.scalar(select(func.count()).select_from(EventAlerts).where(EventAlerts.email == address, EventAlerts.ended_at.is_(None))) or 0)
        if live >= MAX_PER_EMAIL:
            raise _refuse(422, f"An address may have {MAX_PER_EMAIL} alerts. Stop one first.", "TOO_MANY_ALERTS")
        row = EventAlerts(
            id=uuid.uuid4(), kind=kind, email=address, user_id=getattr(user, "id", None) if own == address else None,
            filters=filters, filters_key=key, label=(" ".join((label or "").split())[:120] or None),
            club_id=club_id, source_event_id=source_event_id, created_at=now,
        )
        session.add(row)
        await session.flush()
    if trusted and row.confirmed_at is None:
        _activate(row, now)
    elif row.confirmed_at is None and (row.confirm_sent_at is None or row.confirm_sent_at < now - RESEND_AFTER):
        row.confirm_sent_at = now
        await jobs.enqueue(session, CONFIRM_JOB, {"alert_id": str(row.id)}, dedupe_key=f"event-alert-confirm:{row.id}")
    await session.commit()
    if not trusted and own != address:
        # Never say more to someone who is not the address's own signed-in owner.
        return {"status": "confirm_sent", "kind": kind}
    return {**out(row), "status": "active" if row.confirmed_at else "confirm_sent"}


def _activate(row: EventAlerts, now: datetime) -> None:
    row.confirmed_at = now
    row.watermark = now
    row.next_run_at = now + (DIGEST_EVERY if row.kind == "search" else CLUB_NEXT_EVERY)


async def _by_id(session, alert_id) -> Optional[EventAlerts]:
    try:
        key = uuid.UUID(str(alert_id))
    except ValueError:
        return None
    return await session.scalar(select(EventAlerts).where(EventAlerts.id == key).with_for_update())


async def confirm(session, alert_id, token: str) -> Optional[EventAlerts]:
    """The confirmation link: None for a bad link or an ended alert. Idempotent."""
    if not token_ok(alert_id, "confirm", token):
        return None
    row = await _by_id(session, alert_id)
    if row is None or row.ended_at is not None:
        return None
    if row.confirmed_at is None:
        _activate(row, _now())
    await session.commit()
    return row


async def unsubscribe(session, alert_id, token: str) -> bool:
    """The mail's link (and one-click POST). False for a bad link. Idempotent."""
    if not token_ok(alert_id, "unsubscribe", token):
        return False
    row = await _by_id(session, alert_id)
    if row is None:
        return False
    _end(row, "unsubscribed")
    await session.commit()
    return True


def _end(row: EventAlerts, reason: str) -> None:
    if row.ended_at is None:
        row.ended_at, row.end_reason, row.next_run_at = _now(), reason, None


async def mine(session, user, *, after: Optional[str], limit: int) -> dict:
    """The signed-in person's live alerts, newest first (keyset on created_at, id)."""
    from app.api.discover import cursor as cursors

    start = cursors.decode(after, "event-alerts", ["dt", "uuid"])
    conds = [EventAlerts.user_id == user.id, EventAlerts.ended_at.is_(None)]
    if start is not None:
        conds.append(cursors.after([(EventAlerts.created_at, True), (EventAlerts.id, True)], start))
    rows = list((await session.scalars(
        select(EventAlerts).where(*conds).order_by(EventAlerts.created_at.desc(), EventAlerts.id.desc()).limit(limit + 1)
    )).all())
    more = len(rows) > limit
    rows = rows[:limit]
    return {"items": [out(r) for r in rows], "next": cursors.encode("event-alerts", [rows[-1].created_at, rows[-1].id]) if more and rows else None}


async def remove(session, user, alert_id) -> None:
    row = await _by_id(session, alert_id)
    if row is None or row.user_id != user.id or row.ended_at is not None:
        raise _refuse(404, "Alert not found", "ALERT_NOT_FOUND")
    _end(row, "removed")
    await session.commit()


# ─── The mails ──────────────────────────────────────────────────────────


def _what(row: EventAlerts) -> str:
    return row.label or ("new events like your search" if row.kind == "search" else "the club's next event")


async def send_confirm(session, alert_id) -> bool:
    from app.core.email import email as email_mod
    from app.core.email import plain

    row = await session.scalar(select(EventAlerts).where(EventAlerts.id == uuid.UUID(str(alert_id))))
    if row is None or row.confirmed_at is not None or row.ended_at is not None:
        return False
    subject = "Confirm your event alert"
    paragraphs = [
        f"You (or someone with your address) asked {plain.brand()} to email you about {_what(row)}.",
        "Confirm it and we will. If it wasn't you, ignore this mail: nothing is sent unless you confirm.",
    ]
    button = ("Confirm the alert", link(row.id, "confirm"))
    await asyncio.to_thread(
        email_mod.send_email, recipients=[row.email], subject=subject,
        text=plain.text(paragraphs, button=button), html=plain.render(paragraphs, button=button),
        idempotency_key=f"event-alert-confirm:{row.id}:{int(row.confirm_sent_at.timestamp()) if row.confirm_sent_at else 0}",
    )
    return True


def _published(card: dict) -> datetime | None:
    """A card's publish time (its made time on an answer from before batch 6)."""
    at = card.get("published_at") or card.get("created_at")
    return datetime.fromisoformat(at) if at else None


async def _search_hits(session, row: EventAlerts) -> list[dict]:
    from app.api.discover import service as discover

    f = row.filters or {}
    where = {"city": None, "region": None, "lat": f.get("lat"), "lng": f.get("lng"), "source": "browser" if "lat" in f else "none"}
    found = await discover.search_events(
        session, where, q=f.get("q"), when="any", category=f.get("category"), type_=f.get("type", "any"), price=f.get("price", "any"),
        radius_km=float(f.get("radius_km", 0)), sort="newest", offset=0, limit=DIGEST_MAX * 3,
        topic=f.get("topic"), interest=f.get("interest"),
    )
    mark = row.watermark or row.confirmed_at or row.created_at
    # "New" = published after the watermark (batch 6: a draft started weeks ago
    # and published today is new today), as sort=newest orders them.
    hits = [c for c in found["items"] if _published(c) and _published(c) > mark]
    return hits[:DIGEST_MAX]


async def _club_next_hit(session, row: EventAlerts, now: datetime) -> list[dict]:
    from app.api.discover import service as discover
    from app.api.events.models import Events

    mark = row.watermark or row.confirmed_at or row.created_at
    rows = await discover._rows(session, discover.filtered(now, await discover.upcoming.since(session, now), club_id=row.club_id)
                                .where(Events.published_at > mark, Events.id != (row.source_event_id or 0)).limit(1))
    return await discover.cards(session, rows, now) if rows else []


async def digest(session, alert_id) -> dict:
    """One run for one alert: what is new since its watermark, one mail if
    anything is, the next run set. Idempotent per run (the mail's key)."""
    from app.core.email import email as email_mod
    from app.core.email import plain

    row = await _by_id(session, alert_id)
    if row is None or row.ended_at is not None or row.confirmed_at is None:
        return {"sent": 0}
    now = _now()
    if row.kind == "club_next" and row.confirmed_at < now - CLUB_NEXT_LIFETIME:
        _end(row, "expired")
        await session.commit()
        return {"sent": 0}
    hits = await (_search_hits(session, row) if row.kind == "search" else _club_next_hit(session, row, now))
    row.next_run_at = now + (DIGEST_EVERY if row.kind == "search" else CLUB_NEXT_EVERY)
    if not hits:
        await session.commit()
        return {"sent": 0}
    unsubscribe_link = link(row.id, "unsubscribe")
    if row.kind == "search":
        subject = f"This week: {len(hits)} new event{'s' if len(hits) != 1 else ''} for {_what(row)}"[:150]
    else:
        subject = f"{hits[0]['club']['name'] if hits[0].get('club') else 'The club'} announced its next event"[:150]
    lines = [f"{c['name']} · {_when(c['starts_at'])}" + (f" · {c['club']['name']}" if c.get("club") else "") + f"\n{c['url']}" for c in hits]
    intro = f"New this week, for {_what(row)}:" if row.kind == "search" else f"New since we last wrote, for {_what(row)}:"
    paragraphs = [intro, *lines]
    footer = "You asked for these emails. Stop them with the link: " + unsubscribe_link
    button = ("See it" if len(hits) == 1 else "See them all", hits[0]["url"] if len(hits) == 1 else _list_url(row))
    await asyncio.to_thread(
        email_mod.send_email, recipients=[row.email], subject=subject,
        text=plain.text(paragraphs, button=button, footer=footer), html=plain.render(paragraphs, button=button, footer=footer),
        idempotency_key=f"event-alert:{row.id}:{row.sent_count + 1}",
        headers={"List-Unsubscribe": f"<{unsubscribe_link}>", "List-Unsubscribe-Post": "List-Unsubscribe=One-Click"},
    )
    row.last_sent_at, row.sent_count = now, row.sent_count + 1
    row.watermark = max(_published(c) for c in hits)
    if row.kind == "club_next":
        _end(row, "sent")
    await session.commit()
    return {"sent": len(hits)}


def _when(iso: str) -> str:
    """"Sun 20 Dec · 09:00" in India (the site's date format)."""
    from zoneinfo import ZoneInfo

    t = datetime.fromisoformat(iso).astimezone(ZoneInfo("Asia/Kolkata"))
    return t.strftime("%a %-d %b · %H:%M")


def _list_url(row: EventAlerts) -> str:
    f = {k: v for k, v in (row.filters or {}).items() if k in ("q", "category", "topic", "interest", "type", "price")}
    return public_urls.site_url("/events" + (f"?{urlencode(f)}" if f else ""))


# ─── The sweep's work (sweep.py) ────────────────────────────────────────

SWEEP_BATCH = 500
#: A due alert handed to a job is not handed out again for this long (the job sets the real next run).
LEASE = timedelta(minutes=30)


async def hand_out(session, now: Optional[datetime] = None) -> dict:
    """Due alerts to the digest job (a batch, oldest due first, on
    ix_event_alerts_due), and unconfirmed ones past CONFIRM_DAYS deleted."""
    now = now or _now()
    due = list((await session.scalars(
        select(EventAlerts).where(EventAlerts.ended_at.is_(None), EventAlerts.next_run_at.isnot(None), EventAlerts.next_run_at <= now)
        .order_by(EventAlerts.next_run_at, EventAlerts.id).limit(SWEEP_BATCH).with_for_update(skip_locked=True)
    )).all())
    for row in due:
        row.next_run_at = now + LEASE
        await jobs.enqueue(session, DIGEST_JOB, {"alert_id": str(row.id)}, dedupe_key=f"event-alert-digest:{row.id}")
    gone = await session.execute(delete(EventAlerts).where(
        EventAlerts.confirmed_at.is_(None), EventAlerts.ended_at.is_(None), EventAlerts.created_at < now - timedelta(days=CONFIRM_DAYS),
    ))
    await session.commit()
    return {"handed_out": len(due), "expired_unconfirmed": gone.rowcount or 0}


@jobs.handler(CONFIRM_JOB, max_attempts=6, timeout=60.0, priority=jobs.HIGH)
async def _confirm_job(payload: dict) -> None:
    async with jobs.scope() as session:
        await send_confirm(session, payload["alert_id"])


@jobs.handler(DIGEST_JOB, max_attempts=4, timeout=120.0, priority=jobs.LOW)
async def _digest_job(payload: dict) -> None:
    async with jobs.scope() as session:
        await digest(session, payload["alert_id"])

