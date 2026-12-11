"""Referrals (batch 24): attribution, the rules, the board, the prize, the
optional credit and the checks against abuse. See models.py and
docs/scale/BATCH24_REFERRALS.md.

Every change to a registration reaches `on_registration_change` from the
webhooks' choke points (webhooks_out.signals: created, updated, paid or
refunded in full, cancelled), in the writer's transaction under a SAVEPOINT:
a referral's trouble never refuses a registration.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import re
import uuid
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
from typing import Optional

import sqlalchemy as sa
from sqlalchemy import func, select

from app.api.events.models import EventRegistrationsLink as Reg
from app.api.events.models import Events, ends_at_sql
from app.api.referrals import wallet
from app.api.referrals.models import (
    CONFIRMED,
    CREDIT,
    PENDING,
    PENDING_REVIEW,
    REJECTED,
    REVERSED,
    TAKEN_BACK,
    VOID,
    ReferralRewards,
    Referrals,
    ReferralSettings,
)
from app.response import CustomHTTPException

logger = logging.getLogger(__name__)

DAILY_CAP = 50
IP_CLUSTER = 5
IP_WINDOW = timedelta(minutes=10)
REF_RATE = "20/hour"
LIVE = (PENDING, CONFIRMED, PENDING_REVIEW)

#: Set by the register route for this request: {"device": hash, "ip": hash}.
context: ContextVar[Optional[dict]] = ContextVar("referral_context", default=None)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def keyed_hash(value: Optional[str]) -> Optional[str]:
    """A device id or an address, never kept as it came."""
    from app.config import settings

    text = (value or "").strip()
    if not text:
        return None
    return hmac.new(settings.SECRET_KEY.encode(), f"referral:{text}".encode(), hashlib.sha256).hexdigest()[:48]


def email_key(email: Optional[str]) -> str:
    """Lower case; for gmail.com/googlemail.com the dots and a +tag go."""
    local, _, domain = (email or "").strip().lower().partition("@")
    if domain in ("gmail.com", "googlemail.com"):
        local = local.split("+", 1)[0].replace(".", "")
        domain = "gmail.com"
    return f"{local}@{domain}"[:120]


def phone_key(phone: Optional[str]) -> Optional[str]:
    digits = re.sub(r"\D", "", phone or "")
    return digits[-10:] if len(digits) >= 10 else None


# ─── Settings ────────────────────────────────────────────────────────────


async def settings_of(session, event_id: int) -> Optional[ReferralSettings]:
    return await session.get(ReferralSettings, event_id)


def is_on(row: Optional[ReferralSettings]) -> bool:
    return row is not None and bool(row.enabled)


def event_end(event) -> Optional[datetime]:
    if event is None or event.event_datetime is None:
        return None
    return event.event_datetime + timedelta(hours=float(event.duration or 0))


def ends_at(row: ReferralSettings, event) -> Optional[datetime]:
    """When the board freezes: the club's time, else the event's end."""
    return row.ends_at if row is not None and row.ends_at is not None else event_end(event)


def open_now(row: Optional[ReferralSettings], event, now: Optional[datetime] = None) -> bool:
    """New referrals are taken: on, not frozen, before the board's end."""
    if not is_on(row) or row.winners_frozen_at is not None:
        return False
    end = ends_at(row, event)
    return end is None or (now or _now()) < end


def settings_out(row: Optional[ReferralSettings], event_id: int) -> dict:
    return {
        "event_id": event_id, "enabled": bool(row and row.enabled), "reward_text": row.reward_text if row else None,
        "top_n": row.top_n if row else 3, "merch_item_id": str(row.merch_item_id) if row and row.merch_item_id else None,
        "credit_paise": row.credit_paise if row else 0, "credit_cap_paise": row.credit_cap_paise if row else 0,
        "ends_at": row.ends_at.isoformat() if row and row.ends_at else None,
        "winners_frozen_at": row.winners_frozen_at.isoformat() if row and row.winners_frozen_at else None,
    }


async def put_settings(session, event, body: dict, user) -> dict:
    """Fields sent are set; the rest kept. 409 FROZEN once the winners are frozen."""
    from app.api.merch.models import MerchItems

    row = await session.scalar(select(ReferralSettings).where(ReferralSettings.event_id == event.id).with_for_update())
    if row is not None and row.winners_frozen_at is not None:
        raise CustomHTTPException(409, message="The winners are frozen; the programme can't change now.", error_code="REFERRALS_FROZEN")
    if row is None:
        row = ReferralSettings(event_id=event.id, enabled=False, top_n=3, credit_paise=0, credit_cap_paise=0)
        session.add(row)
    if body.get("merch_item_id"):
        try:
            mid = uuid.UUID(str(body["merch_item_id"]))
        except ValueError:
            mid = None
        item = await session.get(MerchItems, mid) if mid else None
        if item is None or item.event_id != event.id:
            raise CustomHTTPException(422, message="That merch item isn't this event's.", error_code="UNKNOWN_MERCH_ITEM",
                                      errors={"merch_item_id": "Not this event's."})
        body["merch_item_id"] = mid
    for key in ("enabled", "reward_text", "top_n", "merch_item_id", "credit_paise", "credit_cap_paise", "ends_at"):
        if key in body:
            setattr(row, key, body[key])
    if row.credit_cap_paise and row.credit_paise and row.credit_cap_paise < row.credit_paise:
        raise CustomHTTPException(422, message="The cap is less than one friend's credit.", error_code="CAP_BELOW_CREDIT",
                                  errors={"credit_cap_paise": "At least credit_paise, or 0 for no cap."})
    row.updated_by = getattr(user, "id", None)
    row.updated_at = _now()
    await session.commit()
    return settings_out(row, event.id)


# ─── The hook ────────────────────────────────────────────────────────────


async def on_registration_change(session, registration, *, cancelled: bool = False) -> None:
    """A registration was made or changed: its referral made, counted, held
    or taken back, and (taken off the list) the credit it used given back.
    Never raises."""
    if isinstance(registration, Reg) and registration.tracking_link_id is None and not (cancelled or registration.is_deleted):
        # Neither referred nor paid with credit: nothing to do (most registrations).
        return
    try:
        async with session.begin_nested():
            reg = registration
            if not isinstance(reg, Reg):
                rid = reg if isinstance(reg, uuid.UUID) else uuid.UUID(str(reg))
                reg = await session.scalar(select(Reg).where(Reg.id == rid).execution_options(include_deleted=True))
            if reg is None:
                return
            if cancelled or reg.is_deleted:
                await wallet.give_back(session, reg)
            await _sync(session, reg)
    except Exception:  # noqa: BLE001 - a referral never refuses a registration
        logger.exception("referrals: registration %s could not be counted", getattr(registration, "id", registration))


def _confirmable(reg, event) -> bool:
    return not reg.is_deleted and (not event.has_fee or bool(reg.is_paid))


def _staff(reg) -> bool:
    role = getattr(reg.role, "value", reg.role) if getattr(reg, "role", None) is not None else "attendee"
    return role in ("staff", "speaker")


async def _volunteer(session, event, reg) -> bool:
    """A volunteer of this event, or of its club (club-wide)."""
    from app.api.events.volunteer.models import Volunteer

    who = [func.lower(Volunteer.email) == (reg.email or "").strip().lower()]
    if reg.user_id:
        who.append(Volunteer.user_id == reg.user_id)
    where = sa.or_(Volunteer.event_id == event.id, sa.and_(Volunteer.event_id.is_(None), Volunteer.club_id == event.club_id))
    return bool(await session.scalar(select(Volunteer.id).where(
        where, Volunteer.is_deleted == False, sa.or_(*who)).limit(1)))  # noqa: E712


async def _sync(session, reg) -> None:
    ref = await session.scalar(select(Referrals).where(Referrals.referred_registration_id == reg.id).with_for_update())
    if ref is None:
        if reg.is_deleted or reg.tracking_link_id is None:
            return
        ref = await _attribute(session, reg)
        if ref is None:
            return
    await _settle(session, ref, reg)


async def _referrer_of(session, reg):
    """The guest whose poster link this registration came with, or None."""
    from app.api.guest_posters.links import GUEST
    from app.api.guest_posters.models import GuestPosters
    from app.api.links.models import TrackingLinks

    link = await session.get(TrackingLinks, reg.tracking_link_id)
    if link is None or link.kind != GUEST or link.event_id != reg.event_id:
        return None, None
    rid = await session.scalar(select(GuestPosters.registration_id).where(GuestPosters.tracking_link_id == link.id).limit(1))
    if rid is None or rid == reg.id:
        return None, None
    referrer = await session.scalar(select(Reg).where(Reg.id == rid, Reg.is_deleted == False))  # noqa: E712
    return referrer, link


async def _attribute(session, reg) -> Optional[Referrals]:
    event = await session.get(Events, reg.event_id)
    row = await settings_of(session, reg.event_id)
    if event is None or not open_now(row, event):
        return None
    referrer, link = await _referrer_of(session, reg)
    if referrer is None:
        return None
    key = email_key(reg.email)
    taken = [Referrals.referred_email_key == key]
    if reg.user_id:
        taken.append(Referrals.referred_user_id == reg.user_id)
    if await session.scalar(select(Referrals.id).where(Referrals.event_id == reg.event_id, sa.or_(*taken)).limit(1)):
        return None
    ctx = context.get() or {}
    device, ip = ctx.get("device"), ctx.get("ip")
    status, reason = PENDING, None
    if reg.user_id and reg.user_id == referrer.user_id:
        status, reason = REJECTED, "self"
    elif key == email_key(referrer.email):
        status, reason = REJECTED, "same_email"
    elif phone_key(reg.phone) and phone_key(reg.phone) == phone_key(referrer.phone):
        status, reason = REJECTED, "same_phone"
    elif device and device == await _referrer_device(session, referrer):
        status, reason = REJECTED, "same_device"
    elif _staff(reg) or await _volunteer(session, event, reg):
        status, reason = REJECTED, "staff"
    elif device and await session.scalar(select(Referrals.id).where(
            Referrals.event_id == reg.event_id, Referrals.referrer_registration_id == referrer.id,
            Referrals.device_hash == device).limit(1)):
        status, reason = PENDING_REVIEW, "device_cluster"
    elif ip and int(await session.scalar(select(func.count()).select_from(Referrals).where(
            Referrals.event_id == reg.event_id, Referrals.ip_hash == ip,
            Referrals.created_at >= _now() - IP_WINDOW)) or 0) >= IP_CLUSTER - 1:
        status, reason = PENDING_REVIEW, "ip_cluster"
    ref = Referrals(
        event_id=reg.event_id, referrer_registration_id=referrer.id, referred_registration_id=reg.id, tracking_link_id=link.id,
        referrer_user_id=referrer.user_id, referred_user_id=reg.user_id, referred_email_key=key, status=status, reason=reason,
        device_hash=device, ip_hash=ip, created_at=_now(),
    )
    session.add(ref)
    await session.flush()
    return ref


async def _referrer_device(session, referrer) -> Optional[str]:
    from app.api.guest_posters.models import GuestPosters

    return await session.scalar(select(GuestPosters.device_hash).where(GuestPosters.registration_id == referrer.id))


async def _settle(session, ref: Referrals, reg) -> None:
    """The referral as the registration stands now."""
    if ref.status in (REJECTED, VOID, REVERSED):
        return
    event = await session.get(Events, ref.event_id)
    gone = reg.is_deleted or (ref.status == CONFIRMED and not _confirmable(reg, event))
    if gone:
        await _reverse(session, ref, event)
        return
    if ref.reviewed_at is None and (_staff(reg)):
        ref.status, ref.reason = REJECTED, "staff"
        return
    if ref.status == PENDING and _confirmable(reg, event):
        await _confirm(session, ref, event)


async def _confirm(session, ref: Referrals, event) -> None:
    from app.api.support.hours import today_bounds

    now = _now()
    if ref.reviewed_at is None:
        start, _end = today_bounds(now)
        today = int(await session.scalar(select(func.count()).select_from(Referrals).where(
            Referrals.event_id == ref.event_id, Referrals.referrer_registration_id == ref.referrer_registration_id,
            Referrals.status == CONFIRMED, Referrals.confirmed_at >= start)) or 0)
        if today >= DAILY_CAP:
            ref.status, ref.reason = PENDING_REVIEW, "daily_cap"
            return
    ref.status, ref.confirmed_at = CONFIRMED, now
    await _credit(session, ref, event)


async def _credit(session, ref: Referrals, event) -> None:
    row = await settings_of(session, ref.event_id)
    if row is None or not row.credit_paise or not ref.referrer_user_id:
        return
    amount = int(row.credit_paise)
    if row.credit_cap_paise:
        had = int(await session.scalar(select(func.coalesce(func.sum(Referrals.credit_paise), 0)).where(
            Referrals.event_id == ref.event_id, Referrals.referrer_registration_id == ref.referrer_registration_id,
            Referrals.id != ref.id)) or 0)
        amount = min(amount, max(0, int(row.credit_cap_paise) - had))
    if amount <= 0:
        return
    ref.credit_paise = amount
    await wallet.add(session, ref.referrer_user_id, event.club_id, CREDIT, amount, referral_id=ref.id, event_id=ref.event_id)


async def _take_back(session, ref: Referrals, event) -> None:
    if ref.credit_paise and ref.referrer_user_id:
        await wallet.add(session, ref.referrer_user_id, event.club_id, TAKEN_BACK, -int(ref.credit_paise), referral_id=ref.id,
                         event_id=ref.event_id)
        ref.credit_paise = 0


async def _reverse(session, ref: Referrals, event) -> None:
    await _take_back(session, ref, event)
    ref.status, ref.reversed_at = REVERSED, _now()


# ─── The club's review and the admin's void ──────────────────────────────


async def referral_of(session, event_id: int, referral_id) -> Referrals:
    try:
        rid = uuid.UUID(str(referral_id))
    except ValueError:
        rid = None
    ref = await session.scalar(select(Referrals).where(Referrals.id == rid, Referrals.event_id == event_id).with_for_update()) if rid else None
    if ref is None:
        raise CustomHTTPException(404, message="That referral could not be found.", error_code="REFERRAL_NOT_FOUND")
    return ref


async def review(session, event, referral_id, *, confirm: bool, user) -> dict:
    """The club confirms or rejects a referral held for review. 409
    NOT_IN_REVIEW for any other."""
    ref = await referral_of(session, event.id, referral_id)
    if ref.status != PENDING_REVIEW:
        raise CustomHTTPException(409, message="This referral isn't waiting for review.", error_code="NOT_IN_REVIEW",
                                  errors={"status": ref.status})
    ref.reviewed_at, ref.reviewed_by = _now(), getattr(user, "id", None)
    if confirm:
        ref.status, ref.reason = PENDING, None
        reg = await session.scalar(select(Reg).where(Reg.id == ref.referred_registration_id).execution_options(include_deleted=True))
        await _settle(session, ref, reg)
    else:
        ref.status, ref.reason = REJECTED, "club"
    await session.commit()
    return referral_out(ref)


async def void(session, referral_id, *, reason: str, admin, request=None) -> dict:
    from app.api.audit import service as audit

    try:
        rid = uuid.UUID(str(referral_id))
    except ValueError:
        rid = None
    ref = await session.scalar(select(Referrals).where(Referrals.id == rid).with_for_update()) if rid else None
    if ref is None:
        raise CustomHTTPException(404, message="That referral could not be found.", error_code="REFERRAL_NOT_FOUND")
    if ref.status == VOID:
        return referral_out(ref)
    was = ref.status
    event = await session.get(Events, ref.event_id)
    await _take_back(session, ref, event)
    ref.status, ref.reason, ref.note = VOID, "admin", reason[:300]
    ref.reviewed_at, ref.reviewed_by = _now(), getattr(admin, "id", None)
    await audit.record(session, actor=admin, action="referral.void", entity_type="referral", entity_id=str(ref.id),
                       summary=f"Voided a referral at event #{ref.event_id}", details={"reason": reason, "was": was},
                       request=request)
    await session.commit()
    return referral_out(ref)


def referral_out(ref: Referrals) -> dict:
    iso = lambda v: v.isoformat() if v else None  # noqa: E731
    return {"id": str(ref.id), "event_id": ref.event_id, "status": ref.status, "reason": ref.reason,
            "referrer_registration_id": str(ref.referrer_registration_id),
            "referred_registration_id": str(ref.referred_registration_id), "credit_paise": ref.credit_paise,
            "created_at": iso(ref.created_at), "confirmed_at": iso(ref.confirmed_at), "reversed_at": iso(ref.reversed_at)}


# ─── The board ───────────────────────────────────────────────────────────


async def board(session, event_id: int, limit: Optional[int] = None, offset: int = 0) -> list[dict]:
    """[{rank, registration_id, confirmed, reached_at}] by confirmed, ties to
    who reached their count first. One grouped read on ix_referrals_event_status."""
    q = (
        select(Referrals.referrer_registration_id, func.count().label("n"), func.max(Referrals.confirmed_at).label("at"))
        .where(Referrals.event_id == event_id, Referrals.status == CONFIRMED)
        .group_by(Referrals.referrer_registration_id)
        .order_by(sa.desc("n"), sa.asc("at"), Referrals.referrer_registration_id)
    )
    if limit is not None:
        q = q.limit(limit).offset(offset)
    rows = (await session.execute(q)).all()
    return [{"rank": offset + i + 1, "registration_id": r[0], "confirmed": int(r[1]), "reached_at": r[2]} for i, r in enumerate(rows)]


async def rank_of(session, event_id: int, registration_id) -> Optional[int]:
    mine = (await session.execute(select(func.count(), func.max(Referrals.confirmed_at)).where(
        Referrals.event_id == event_id, Referrals.referrer_registration_id == registration_id, Referrals.status == CONFIRMED))).one()
    n, at = int(mine[0] or 0), mine[1]
    if not n:
        return None
    per = (select(Referrals.referrer_registration_id.label("rid"), func.count().label("n"), func.max(Referrals.confirmed_at).label("at"))
           .where(Referrals.event_id == event_id, Referrals.status == CONFIRMED)
           .group_by(Referrals.referrer_registration_id).subquery())
    ahead = await session.scalar(select(func.count()).select_from(per).where(sa.or_(
        per.c.n > n, sa.and_(per.c.n == n, per.c.at < at), sa.and_(per.c.n == n, per.c.at == at, per.c.rid < registration_id))))
    return int(ahead or 0) + 1


async def _names(session, reg_ids: list) -> dict:
    from app.api.users.models import Users
    from app.core.public_names import board_name

    if not reg_ids:
        return {}
    rows = (await session.execute(
        select(Reg.id, Reg.full_name, Reg.email, Users.leaderboard_hidden).outerjoin(Users, Users.id == Reg.user_id)
        .where(Reg.id.in_(reg_ids)).execution_options(include_deleted=True)
    )).all()
    return {r[0]: {"name": board_name(r[1], bool(r[3])), "full_name": r[1], "email": r[2]} for r in rows}


# ─── The guest's page (W12.4) ────────────────────────────────────────────


async def link_for(session, registration):
    """The guest's share link (their poster link), made the first time."""
    from app.api.guest_posters import links as poster_links
    from app.api.guest_posters.service import poster_row

    row = await poster_row(session, registration, create=True)
    link = await poster_links.guest_link(session, registration.event, row, registration.full_name)
    return link, row


async def guest_page(session, registration, *, device_id: Optional[str] = None) -> dict:
    from app.api.guest_posters import links as poster_links
    from app.api.links.models import TrackingClicks

    event = registration.event
    row = await settings_of(session, event.id)
    link, poster = await link_for(session, registration)
    device = keyed_hash(device_id)
    if device and poster.device_hash != device:
        poster.device_hash = device
    url = poster_links.short_url(link)
    base = {"event": {"id": event.id, "slug": event.slug, "name": event.name}, "link": url, "code": link.code}
    if not is_on(row):
        await session.commit()
        return {"enabled": False, **base, "headline": None, "reward_text": None, "top_n": None, "mine": None, "leaders": [],
                "ends_at": None, "frozen": False}
    counts = dict((await session.execute(select(Referrals.status, func.count()).where(
        Referrals.event_id == event.id, Referrals.referrer_registration_id == registration.id).group_by(Referrals.status))).all())
    credit = int(await session.scalar(select(func.coalesce(func.sum(Referrals.credit_paise), 0)).where(
        Referrals.event_id == event.id, Referrals.referrer_registration_id == registration.id)) or 0)
    clicks = int(await session.scalar(select(func.count()).select_from(TrackingClicks).where(TrackingClicks.link_id == link.id)) or 0)
    top = await board(session, event.id, limit=row.top_n)
    names = await _names(session, [t["registration_id"] for t in top])
    reward = row.reward_text or "a prize"
    end = ends_at(row, event)
    await session.commit()
    return {
        "enabled": True, **base,
        "headline": f"Share your poster — anyone who signs up from it is credited to you. Top {row.top_n} sharers get {reward}.",
        "reward_text": row.reward_text, "top_n": row.top_n,
        "mine": {"clicks": clicks, "confirmed": int(counts.get(CONFIRMED, 0)),
                 "pending": int(counts.get(PENDING, 0)) + int(counts.get(PENDING_REVIEW, 0)),
                 "reversed": int(counts.get(REVERSED, 0)), "rank": await rank_of(session, event.id, registration.id),
                 "credit_paise": credit},
        "leaders": [{"rank": t["rank"], "name": names.get(t["registration_id"], {}).get("name", "A guest"),
                     "confirmed": t["confirmed"], "me": t["registration_id"] == registration.id} for t in top],
        "ends_at": end.isoformat() if end else None, "frozen": row.winners_frozen_at is not None,
    }


# ─── The club's page ─────────────────────────────────────────────────────


async def totals(session, event_ids: Optional[list] = None, club_id: Optional[int] = None) -> dict:
    from app.api.guest_posters.links import GUEST
    from app.api.links.models import TrackingClicks, TrackingLinks

    where = []
    if event_ids is not None:
        where.append(Referrals.event_id.in_(event_ids))
    if club_id is not None:
        where.append(Referrals.event_id.in_(select(Events.id).where(Events.club_id == club_id)))
    by = dict((await session.execute(select(Referrals.status, func.count()).where(*where).group_by(Referrals.status))).all())
    credit = int(await session.scalar(select(func.coalesce(func.sum(Referrals.credit_paise), 0)).where(*where)) or 0)
    lw = [TrackingLinks.kind == GUEST]
    if event_ids is not None:
        lw.append(TrackingLinks.event_id.in_(event_ids))
    if club_id is not None:
        lw.append(TrackingLinks.club_id == club_id)
    links = int(await session.scalar(select(func.count()).select_from(TrackingLinks).where(*lw)) or 0)
    clicks = int(await session.scalar(select(func.count()).select_from(TrackingClicks).join(
        TrackingLinks, TrackingLinks.id == TrackingClicks.link_id).where(*lw)) or 0)
    return {"links": links, "clicks": clicks, **{s: int(by.get(s, 0)) for s in ("confirmed", "pending", "pending_review", "reversed",
                                                                               "rejected", "void")},
            "credit_paise": credit}


PAGE = 50


async def club_list(session, event, cursor: Optional[str] = None, limit: int = PAGE) -> dict:
    """Every referrer with a confirmed, pending or reversed referral, by rank
    (those with none confirmed after, by name). `next_cursor`: the next page."""
    from app.api.guest_posters.models import GuestPosters
    from app.api.links.models import TrackingClicks

    offset = int(cursor) if (cursor or "").isdigit() else 0
    per = (
        select(
            Referrals.referrer_registration_id.label("rid"),
            func.count().filter(Referrals.status == CONFIRMED).label("confirmed"),
            func.count().filter(Referrals.status.in_((PENDING, PENDING_REVIEW))).label("pending"),
            func.count().filter(Referrals.status == REVERSED).label("reversed"),
            func.max(Referrals.confirmed_at).filter(Referrals.status == CONFIRMED).label("at"),
        ).where(Referrals.event_id == event.id).group_by(Referrals.referrer_registration_id).subquery()
    )
    rows = (await session.execute(
        select(per).order_by(per.c.confirmed.desc(), per.c.at.asc().nulls_last(), per.c.rid).limit(limit + 1).offset(offset)
    )).all()
    more = len(rows) > limit
    rows = rows[:limit]
    ids = [r.rid for r in rows]
    names = await _names(session, ids)
    links = dict((await session.execute(select(GuestPosters.registration_id, GuestPosters.tracking_link_id).where(
        GuestPosters.registration_id.in_(ids)))).all()) if ids else {}
    link_ids = [v for v in links.values() if v]
    clicks = dict((await session.execute(select(TrackingClicks.link_id, func.count()).where(
        TrackingClicks.link_id.in_(link_ids)).group_by(TrackingClicks.link_id))).all()) if link_ids else {}
    items = []
    for i, r in enumerate(rows):
        n = names.get(r.rid, {})
        items.append({
            "referrer": {"registration_id": str(r.rid), "name": n.get("full_name"), "email": n.get("email")},
            "clicks": int(clicks.get(links.get(r.rid), 0)), "confirmed": int(r.confirmed), "pending": int(r.pending),
            "reversed": int(r.reversed), "rank": offset + i + 1 if r.confirmed else None,
        })
    return {"totals": await totals(session, [event.id]), "items": items, "next_cursor": str(offset + limit) if more else None}


async def review_queue(session, event) -> dict:
    rows = list((await session.scalars(select(Referrals).where(
        Referrals.event_id == event.id, Referrals.status == PENDING_REVIEW).order_by(Referrals.created_at).limit(500))).all())
    names = await _names(session, list({r.referrer_registration_id for r in rows} | {r.referred_registration_id for r in rows}))
    out = []
    for r in rows:
        a, b = names.get(r.referrer_registration_id, {}), names.get(r.referred_registration_id, {})
        out.append({**referral_out(r), "referrer": {"name": a.get("full_name"), "email": a.get("email")},
                    "referred": {"name": b.get("full_name"), "email": b.get("email")}})
    return {"items": out}


# ─── Winners ─────────────────────────────────────────────────────────────


WINNER_TYPE = "referral_winner"


async def freeze(session, event, *, now: Optional[datetime] = None) -> dict:
    """The top N now become the winners (each with at least one confirmed):
    reward rows, an email and an inbox line each. Once; 409 ALREADY_FROZEN.
    Commits."""
    from app.api.webhooks_out import alerts as wh_alerts
    from app.config import settings as app_settings
    from app.core import jobs
    from app.core.notifications import fanout

    now = now or _now()
    row = await session.scalar(select(ReferralSettings).where(ReferralSettings.event_id == event.id).with_for_update())
    if not is_on(row):
        raise CustomHTTPException(409, message="Referrals aren't on for this event.", error_code="REFERRALS_OFF")
    if row.winners_frozen_at is not None:
        raise CustomHTTPException(409, message="The winners are already frozen.", error_code="ALREADY_FROZEN")
    top = await board(session, event.id, limit=row.top_n)
    for t in top:
        session.add(ReferralRewards(event_id=event.id, registration_id=t["registration_id"], rank=t["rank"], confirmed=t["confirmed"],
                                    reward_text=row.reward_text, merch_item_id=row.merch_item_id, created_at=now))
    row.winners_frozen_at = now
    await session.flush()
    regs = {r.id: r for r in (await session.scalars(select(Reg).where(Reg.id.in_([t["registration_id"] for t in top])))).all()} if top else {}
    reward = row.reward_text or "a prize"
    ticket_base = (app_settings.PUBLIC_SITE_URL or "").rstrip("/")
    for t in top:
        reg = regs.get(t["registration_id"])
        if reg is None:
            continue
        if reg.email:
            await jobs.enqueue(session, wh_alerts.MAIL_JOB, {
                "to": reg.email, "subject": f"You're one of the top sharers for {event.name}",
                "paragraphs": [f"Hi {(reg.full_name or '').split(' ')[0] or 'there'},",
                               f"You came #{t['rank']} with {t['confirmed']} friends signed up from your poster. "
                               f"Collect {reward} at the swag desk: show your ticket there."],
                "button": ["See your ticket", f"{ticket_base}/tickets/{reg.ticket_id}"],
            }, dedupe_key=f"referral-winner:{event.id}:{reg.id}")
    users = [regs[t["registration_id"]].user_id for t in top if regs.get(t["registration_id"]) and regs[t["registration_id"]].user_id]
    if users:
        from app.api.users.models import Users

        key = fanout.line_key(WINNER_TYPE, event.id)
        title, body = "You're a top sharer", f"Collect {reward} at {event.name}'s swag desk."
        await fanout.insert_for_audience(session, select(Users.id).where(Users.id.in_(users)), title=title, description=body,
                                         type=WINNER_TYPE, data={"event_id": event.id}, from_club_id=event.club_id,
                                         event_id=event.id, once=True, line_key=key)
        await fanout.enqueue_push(session, type=WINNER_TYPE, event_id=event.id, title=title, body=body,
                                  data=fanout.with_line({"type": WINNER_TYPE, "event_id": str(event.id)}, key))
    await session.commit()
    return {"winners_frozen_at": now.isoformat(), "winners": await winners(session, event)}


async def winners(session, event) -> list[dict]:
    rows = list((await session.scalars(select(ReferralRewards).where(ReferralRewards.event_id == event.id)
                                       .order_by(ReferralRewards.rank))).all())
    names = await _names(session, [r.registration_id for r in rows])
    return [{"rank": r.rank, "registration_id": str(r.registration_id), "name": names.get(r.registration_id, {}).get("full_name"),
             "email": names.get(r.registration_id, {}).get("email"), "confirmed": r.confirmed, "reward_text": r.reward_text,
             "merch_item_id": str(r.merch_item_id) if r.merch_item_id else None,
             "collected_at": r.collected_at.isoformat() if r.collected_at else None} for r in rows]


async def collected(session, event, registration_id, user, *, undo: bool = False) -> dict:
    try:
        rid = uuid.UUID(str(registration_id))
    except ValueError:
        rid = None
    row = await session.scalar(select(ReferralRewards).where(ReferralRewards.event_id == event.id,
                                                             ReferralRewards.registration_id == rid).with_for_update()) if rid else None
    if row is None:
        raise CustomHTTPException(404, message="That guest isn't a winner here.", error_code="NOT_A_WINNER")
    if undo:
        row.collected_at = row.collected_by = None
    elif row.collected_at is None:
        row.collected_at, row.collected_by = _now(), getattr(user, "id", None)
    await session.commit()
    return {"registration_id": str(row.registration_id), "collected_at": row.collected_at.isoformat() if row.collected_at else None}


async def sweep(session, now: Optional[datetime] = None) -> dict:
    """The minute's work: boards whose time is up frozen, and credit past its
    12 months expired."""
    now = now or _now()
    end = ends_at_sql()
    due = list((await session.scalars(
        select(ReferralSettings.event_id).join(Events, Events.id == ReferralSettings.event_id).where(
            ReferralSettings.enabled == True, ReferralSettings.winners_frozen_at.is_(None),  # noqa: E712
            sa.or_(ReferralSettings.ends_at <= now, sa.and_(ReferralSettings.ends_at.is_(None), end <= now)),
        ).limit(50)
    )).all())
    frozen = 0
    for event_id in due:
        try:
            await freeze(session, await session.get(Events, event_id), now=now)
            frozen += 1
        except Exception:  # noqa: BLE001
            await session.rollback()
            logger.exception("referrals: event %s could not be frozen", event_id)
    expired = await wallet.expire(session, now=now)
    await session.commit()
    return {"frozen": frozen, "wallets_expired": expired}
