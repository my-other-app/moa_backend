"""Ticket transfer (batch 14, website W12.3 and the app; owner decision 10 Dec).

A holder hands their ticket to someone else ONCE, before the event starts,
by email:

1. The holder starts it -- signed in (`/tickets/transfer/mine/{code}`) or by
   the ticket's own emailed link (`/tickets/transfer/ticket/{code}?s=`, the
   file link's signature, which dies with the ticket code). A pending row
   is written and the recipient gets an email with a signed accept link
   (`{transfer id}.{HMAC of id + nonce}`).
2. The recipient opens the link (preview) and accepts -- signed in with an
   account under that address, or as a guest. If the event asks questions,
   they answer them on accept; otherwise the answers move with the ticket.
3. On accept the registration moves: its name, email and phone become the
   new holder's, it gets a fresh ticket code (the old QR, file links and
   cancel link stop working: the door finds no ticket, holder_version moves
   on), and the new holder is emailed the ticket. The old holder is
   recorded on the transfer row and in the audit log, and told by email.

Rules: the club may turn transfers off per event (events.allow_transfer,
default on) and set the cutoff (events.transfer_cutoff_hours before the
start, default 24). Refused: checked-in, already transferred, cancelled or
revoked tickets, pending payments, speakers/staff, events called off or
closed. No money moves: a paid ticket stays paid, and its self-cancel refund
then belongs to the new holder (it goes back to the card that paid).

The sender may cancel a pending transfer. A pending transfer expires after
72 h, or at the cutoff if that comes first. Starts are rate-limited, a
retried start (same address, or the same client_ref) is answered with the
same transfer, and each step is audited.
"""
from __future__ import annotations

import asyncio
import html as html_mod
import logging
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError

from app.api.closeout.models import EventStatus
from app.api.events.models import EventRegistrationsLink, Events
from app.api.ticket_cancel import service as ticket_cancel
from app.api.ticket_transfer.models import ACCEPTED, CANCELLED, EXPIRED, PENDING, TicketTransfers
from app.api.users import service as user_service
from app.core import jobs, public_urls
from app.core.mail import links
from app.response import CustomHTTPException

logger = logging.getLogger(__name__)

PURPOSE = "ticket-transfer"
PENDING_HOURS = 72
DEFAULT_CUTOFF_HOURS = 24
MAX_CUTOFF_HOURS = 24 * 30
#: Transfers one ticket may start at all (cancelled and expired ones count):
#: enough for a typo or two, not for mailing strangers.
MAX_STARTS = 5
INVITE_JOB = "tickets.transfer_invite_email"
MOVED_JOB = "tickets.transfer_moved_email"

INVALID, NOT_ALLOWED, CUTOFF, STARTED, CHECKED_IN, ALREADY_TRANSFERRED, CANCELLED_TICKET, PENDING_PAYMENT, ROLE, TRANSFER_PENDING = (
    "invalid", "not_allowed", "cutoff", "started", "checked_in", "already_transferred", "cancelled", "pending_payment", "role", "transfer_pending",
)
MESSAGES = {
    INVALID: "This link is not valid.",
    NOT_ALLOWED: "The organiser doesn't allow tickets to be transferred for this event.",
    CUTOFF: "Transfers for this event have closed.",
    STARTED: "The event has started, so this ticket can't be transferred now.",
    CHECKED_IN: "This ticket was used at the door already.",
    ALREADY_TRANSFERRED: "This ticket was transferred once already, and can't be transferred again.",
    CANCELLED_TICKET: "This ticket was cancelled.",
    PENDING_PAYMENT: "This ticket isn't paid for yet, so it can't be transferred.",
    ROLE: "Speaker and team tickets can't be transferred. Write to the organiser.",
    TRANSFER_PENDING: "This ticket is already being transferred to someone else. Cancel that first.",
}
_SETTLED = (EventStatus.cancelled, EventStatus.closed, EventStatus.archived)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _refuse(reason: str, status: int = 409) -> CustomHTTPException:
    return CustomHTTPException(status, message=MESSAGES.get(reason, MESSAGES[INVALID]), error_code=reason.upper(), errors={"reason": reason})


def cutoff_at(event: Events) -> Optional[datetime]:
    if event is None or event.event_datetime is None:
        return None
    hours = event.transfer_cutoff_hours if getattr(event, "transfer_cutoff_hours", None) is not None else DEFAULT_CUTOFF_HOURS
    return event.event_datetime - timedelta(hours=int(hours))


def mask_email(email: Optional[str]) -> Optional[str]:
    if not email or "@" not in email:
        return None
    local, _, domain = email.partition("@")
    return f"{local[:1]}{'•' * max(1, min(len(local) - 1, 6))}@{domain}"


# ─── Links ───────────────────────────────────────────────────────────────


def token_for(row: TicketTransfers) -> str:
    tid = uuid.UUID(str(row.id)).hex
    return f"{tid}.{links.sign(f'{PURPOSE}:{tid}:{row.nonce}')}"


def accept_url(row: TicketTransfers) -> str:
    return public_urls.site_url(f"/tickets/transfer?t={token_for(row)}")


async def _by_token(session, token: Optional[str], *, lock: bool = False) -> Optional[TicketTransfers]:
    tid, _, sig = (token or "").partition(".")
    if len(tid) != 32 or not sig:
        return None
    try:
        parsed = uuid.UUID(hex=tid)
    except ValueError:
        return None
    q = select(TicketTransfers).where(TicketTransfers.id == parsed).execution_options(populate_existing=True)
    if lock:
        q = q.with_for_update()
    row = await session.scalar(q)
    if row is None or not links.verify(f"{PURPOSE}:{parsed.hex}:{row.nonce}", sig):
        return None
    return row


async def registration_by_ticket_link(session, ticket_code: str, s: Optional[str]):
    """The ticket the emailed file link names, proven by its signature (the
    link dies with the code, so an old holder's never reaches the new one)."""
    code = (ticket_code or "").strip()[:60]
    if not code or not links.file_token_ok("ticket", code, s or ""):
        raise CustomHTTPException(404, message="Ticket not found", error_code="TICKET_NOT_FOUND")
    rid = await session.scalar(select(EventRegistrationsLink.id).where(EventRegistrationsLink.ticket_id == code).execution_options(include_deleted=True).limit(1))
    if rid is None:
        raise CustomHTTPException(404, message="Ticket not found", error_code="TICKET_NOT_FOUND")
    return rid


# ─── Rules ───────────────────────────────────────────────────────────────


async def refusal(session, reg, event, now: Optional[datetime] = None) -> Optional[str]:
    """Why this ticket can't change holders now (a pending transfer aside), or None."""
    now = now or _now()
    if reg is None or event is None:
        return INVALID
    if reg.is_deleted or reg.ticket_revoked_at is not None:
        return CANCELLED_TICKET
    if reg.transferred_at is not None or int(reg.holder_version or 0) > 0:
        return ALREADY_TRANSFERRED
    if await ticket_cancel._checked_in(session, reg):
        return CHECKED_IN
    if event.event_datetime is not None and now >= event.event_datetime:
        return STARTED
    if not getattr(event, "allow_transfer", True) or (event.lifecycle or EventStatus.published) in _SETTLED:
        return NOT_ALLOWED
    cut = cutoff_at(event)
    if cut is not None and now >= cut:
        return CUTOFF
    if str(getattr(reg.role, "value", reg.role) or "attendee") != "attendee":
        return ROLE
    if event.has_fee and not reg.is_paid:
        return PENDING_PAYMENT
    from app.api.store.models import EventStoreOrders

    if await session.scalar(select(func.count()).select_from(EventStoreOrders).where(EventStoreOrders.registration_id == reg.id, EventStoreOrders.status == "pending")):
        return PENDING_PAYMENT
    return None


async def _expire(session, registration_id, now: datetime) -> None:
    await session.execute(
        update(TicketTransfers).where(TicketTransfers.registration_id == registration_id, TicketTransfers.status == PENDING, TicketTransfers.expires_at <= now)
        .values(status=EXPIRED, decided_at=now)
    )


async def _pending(session, registration_id, now: datetime) -> Optional[TicketTransfers]:
    return await session.scalar(
        select(TicketTransfers).where(TicketTransfers.registration_id == registration_id, TicketTransfers.status == PENDING, TicketTransfers.expires_at > now)
        .execution_options(populate_existing=True)
    )


def _out(row: TicketTransfers) -> dict:
    return {
        "id": str(row.id), "status": row.status, "to_email": row.to_email, "to_name": row.to_name,
        "created_at": row.created_at, "expires_at": row.expires_at, "decided_at": row.decided_at,
    }


async def state(session, reg, event) -> dict:
    """The ticket's transfer state, for its holder's page (`transfer` on
    GET /events/tickets/{code}): whether it can be transferred now, why not,
    until when, the pending transfer, and whether it came by transfer."""
    now = _now()
    reason = await refusal(session, reg, event, now)
    pending = await _pending(session, reg.id, now) if reg is not None else None
    if reason is None and pending is not None:
        reason = TRANSFER_PENDING
    cut = cutoff_at(event)
    return {
        "can_transfer": reason is None,
        "refusal": reason,
        "enabled": bool(getattr(event, "allow_transfer", True)) if event is not None else False,
        "cutoff_at": cut,
        "pending": {**_out(pending), "to_email_masked": mask_email(pending.to_email)} if pending is not None else None,
        "transferred_at": getattr(reg, "transferred_at", None),
        "received_by_transfer": bool(getattr(reg, "transferred_at", None)),
    }


# ─── Start / cancel (the holder) ───────────────────────────────────────


async def start(session, rid, *, to_email: str, to_name: Optional[str], client_ref: Optional[str], via: str, actor=None, request=None) -> tuple[dict, bool]:
    """(the transfer, whether it was made now). Idempotent: a pending one to
    the same address, or the same client_ref, is answered again."""
    from app.api.audit import service as audit
    from app.api.events.registration import service as registrations

    now = _now()
    reg, event = await ticket_cancel._load_id(session, rid, lock=True)
    if reg is None:
        raise CustomHTTPException(404, message="Ticket not found", error_code="TICKET_NOT_FOUND")
    await _expire(session, reg.id, now)
    to_email = (to_email or "").strip()
    to_name = (to_name or "").strip()[:100] or None
    if client_ref:
        again = await session.scalar(select(TicketTransfers).where(TicketTransfers.registration_id == reg.id, TicketTransfers.client_ref == client_ref))
        if again is not None:
            await session.commit()
            return _out(again), False
    pending = await _pending(session, reg.id, now)
    if pending is not None:
        await session.commit()
        if user_service.emails_match(pending.to_email, to_email):
            return _out(pending), False
        raise _refuse(TRANSFER_PENDING)
    reason = await refusal(session, reg, event, now)
    if reason is not None:
        await session.commit()
        raise _refuse(reason)
    if user_service.emails_match(to_email, reg.email):
        raise CustomHTTPException(422, message="That's your own address: send it to the person who'll come.", error_code="SAME_HOLDER", errors={"to_email": "your own"})
    if await user_service.email_has_club_account(session, to_email):
        raise CustomHTTPException(422, message="This email belongs to a club's account. Use the person's own email.", error_code="CLUB_EMAIL", errors={"to_email": "a club's"})
    if await registrations.live_registration_for_email(session, event.id, to_email) is not None:
        raise CustomHTTPException(409, message="That person already has a ticket for this event.", error_code="RECIPIENT_REGISTERED", errors={"to_email": "registered"})
    started = await session.scalar(select(func.count()).select_from(TicketTransfers).where(TicketTransfers.registration_id == reg.id))
    if int(started or 0) >= MAX_STARTS:
        raise CustomHTTPException(429, message="This ticket has been offered too many times. Write to the organiser.", error_code="TOO_MANY_TRANSFERS")
    expires = now + timedelta(hours=PENDING_HOURS)
    cut = cutoff_at(event)
    if cut is not None and cut < expires:
        expires = cut
    row = TicketTransfers(
        id=uuid.uuid4(), registration_id=reg.id, event_id=event.id, status=PENDING, nonce=secrets.token_hex(16), client_ref=client_ref, started_via=via,
        from_user_id=reg.user_id, from_name=reg.full_name, from_email=reg.email, from_phone=reg.phone, from_ticket_id=reg.ticket_id,
        to_email=to_email, to_name=to_name, created_at=now, expires_at=expires,
    )
    try:
        async with session.begin_nested():
            session.add(row)
            await session.flush()
    except IntegrityError:
        # Another start for this ticket won the race (one pending at a time).
        raise _refuse(TRANSFER_PENDING)
    await audit.record(
        session, actor=actor, action="ticket.transfer.start", entity_type="registration", entity_id=reg.id,
        summary=f"{reg.full_name} offered their ticket for {event.name} to {to_email}"[:255],
        details={"transfer_id": str(row.id), "event_id": event.id, "to_email": to_email, "via": via}, request=request,
    )
    await jobs.enqueue(session, INVITE_JOB, {
        "to": to_email, "to_name": to_name, "from_name": reg.full_name, "event_name": event.name,
        "org": event.club.name if event.club is not None else "The organisers", "url": accept_url(row),
        "expires_at": expires.isoformat(), "idempotency_key": f"ticket-transfer-invite-{row.id}",
    }, dedupe_key=f"tickets:transfer:invite:{row.id}")
    out = _out(row)
    await session.commit()
    logger.info("registration %s: transfer %s started (event %s)", reg.id, row.id, event.id)
    return out, True


async def cancel(session, rid, *, actor=None, request=None) -> dict:
    """The sender takes a pending transfer back. Idempotent: nothing pending is `cancelled: false`."""
    from app.api.audit import service as audit

    now = _now()
    reg, event = await ticket_cancel._load_id(session, rid, lock=True)
    if reg is None:
        raise CustomHTTPException(404, message="Ticket not found", error_code="TICKET_NOT_FOUND")
    await _expire(session, reg.id, now)
    row = await _pending(session, reg.id, now)
    if row is None:
        await session.commit()
        return {"cancelled": False, "transfer": None}
    row.status, row.decided_at = CANCELLED, now
    await audit.record(
        session, actor=actor, action="ticket.transfer.cancel", entity_type="registration", entity_id=reg.id,
        summary=f"{reg.full_name} took back the transfer of their ticket for {event.name}"[:255],
        details={"transfer_id": str(row.id), "event_id": event.id, "to_email": row.to_email}, request=request,
    )
    out = _out(row)
    await session.commit()
    return {"cancelled": True, "transfer": out}


# ─── Preview / accept (the recipient) ───────────────────────────────────


async def _row_state(session, row: Optional[TicketTransfers], now: datetime) -> str:
    if row is None:
        return INVALID
    if row.status == PENDING and row.expires_at <= now:
        row.status, row.decided_at = EXPIRED, now
        await session.commit()
    return row.status


async def preview(session, token: str, user=None) -> dict:
    from app.api.events import questions

    now = _now()
    row = await _by_token(session, token)
    status = await _row_state(session, row, now)
    if row is None:
        return {"status": INVALID, "acceptable": False, "reason": INVALID}
    reg, event = await ticket_cancel._load_id(session, row.registration_id)
    reason = None
    if status == PENDING:
        reason = await refusal(session, reg, event, now)
    form = (event.additional_details if event is not None else None) or []
    signed_in_as = None
    if user is not None and getattr(getattr(user, "user_type", None), "value", getattr(user, "user_type", None)) != "guest":
        signed_in_as = {"email": user.email, "matches": user_service.emails_match(user.email, row.to_email)}
    return {
        "status": status,
        "acceptable": status == PENDING and reason is None,
        "reason": reason if status == PENDING else status,
        "event": {
            "id": event.id, "name": event.name, "slug": event.slug, "starts_at": event.event_datetime,
            "poster": ticket_cancel._poster(event), "has_fee": bool(event.has_fee),
        } if event is not None else None,
        "from_name": (row.from_name or "").split(" ")[0] or None,
        "to_email": row.to_email,
        "to_name": row.to_name,
        "ticket_type": getattr(reg, "ticket_label", None) if reg is not None else None,
        "expires_at": row.expires_at,
        # The event's questions: answered on accept when there are any; else the answers move.
        "questions": questions.wire_all(form) if form else [],
        "answers_required": bool(form),
        "signed_in_as": signed_in_as,
    }


async def accept(session, token: str, *, user, full_name: str, phone: Optional[str], additional_details: Optional[dict], as_guest: bool, request=None) -> dict:
    from app.api.audit import service as audit
    from app.api.auth import service as auth_service
    from app.api.club_alerts import service as club_alerts
    from app.api.deliveries import service as deliveries
    from app.api.deliveries.models import DeliveryKind
    from app.api.events.registration import answers
    from app.api.events.registration import service as registrations
    from app.core.utils.keys import TICKET_ID_INDEX, generate_ticket_id, violated_constraint

    now = _now()
    row = await _by_token(session, token, lock=True)
    status = await _row_state(session, row, now)
    if row is None:
        raise _refuse(INVALID, 404)
    if status == ACCEPTED:
        mine = user is not None and row.to_user_id == user.id
        return {"accepted": True, "replayed": True, "event_id": row.event_id, "ticket_id": row.to_ticket_id if mine else None}
    if status != PENDING:
        raise CustomHTTPException(409, message="This transfer was cancelled." if status == CANCELLED else "This transfer has expired.", error_code=f"TRANSFER_{status.upper()}", errors={"reason": status})
    reg, event = await ticket_cancel._load_id(session, row.registration_id, lock=True)
    reason = await refusal(session, reg, event, now)
    if reason is not None:
        raise _refuse(reason)

    # Who takes it: an account under the address, else a fresh guest.
    kind = getattr(getattr(user, "user_type", None), "value", getattr(user, "user_type", None)) if user is not None else None
    recipient, fresh_guest = None, False
    if user is not None and kind != "guest":
        if user_service.emails_match(user.email, row.to_email):
            recipient = user
        elif not as_guest:
            raise CustomHTTPException(409, message=f"This ticket was sent to {row.to_email}. Sign in with that address, or accept as a guest.", error_code="SIGNED_IN_AS_OTHER")
    if await user_service.email_has_club_account(session, row.to_email):
        raise CustomHTTPException(422, message="This email belongs to a club's account.", error_code="CLUB_EMAIL")
    existing = await registrations.live_registration_for_email(session, event.id, row.to_email)
    if existing is None and recipient is not None:
        existing = await session.scalar(select(EventRegistrationsLink).where(EventRegistrationsLink.event_id == event.id, EventRegistrationsLink.user_id == recipient.id, EventRegistrationsLink.is_deleted == False))  # noqa: E712
    if existing is not None and existing.id != reg.id:
        raise CustomHTTPException(409, message="You already have a ticket for this event.", error_code="RECIPIENT_REGISTERED")

    form = event.additional_details or []
    old_answers = reg.additional_details
    new_answers = answers.check(form, additional_details) if form else old_answers
    name = (full_name or row.to_name or "").strip()[:100]
    if not name:
        raise CustomHTTPException(400, message="Your name is needed.", errors={"full_name": "required"})
    if recipient is None:
        recipient = await user_service.new_guest(session, full_name=name, email=row.to_email, phone=phone)
        fresh_guest = True

    old = {"user_id": reg.user_id, "name": reg.full_name, "email": reg.email, "phone": reg.phone, "ticket_id": reg.ticket_id}
    reg.user_id = recipient.id
    reg.full_name = name
    reg.email = recipient.email
    reg.phone = (phone or "").strip()[:15] or None
    reg.additional_details = new_answers
    reg.transferred_at = now
    reg.holder_version = int(reg.holder_version or 0) + 1
    # One person's consents and bounces are not the next one's.
    reg.whatsapp_opt_in, reg.whatsapp_opt_in_at = False, None
    reg.email_bounced_at = reg.email_bounce_reason = None
    reg.wa_bounced_at = reg.wa_bounce_reason = None
    reg.badge_printed_at = None
    reg.missing_form = None
    for attempt in range(5):
        reg.ticket_id = generate_ticket_id()
        try:
            async with session.begin_nested():
                await session.flush()
            break
        except IntegrityError as exc:
            if attempt == 4 or violated_constraint(exc) != TICKET_ID_INDEX:
                raise
    row.status, row.decided_at = ACCEPTED, now
    row.to_user_id, row.to_ticket_id = recipient.id, reg.ticket_id
    row.from_answers = old_answers if form else None
    await audit.record(
        session, actor=recipient, action="ticket.transfer.accept", entity_type="registration", entity_id=reg.id,
        summary=f"Ticket for {event.name} moved from {old['name']} to {name}"[:255],
        details={"transfer_id": str(row.id), "event_id": event.id, "from": {k: v for k, v in old.items() if k != "ticket_id"},
                 "from_ticket_id": old["ticket_id"], "to": {"user_id": recipient.id, "name": name, "email": reg.email}, "answers": "answered" if form else "moved"},
        request=request,
    )
    if event.club_id is not None:
        await club_alerts.notify(
            session, event.club_id, "ticket_transferred", title=f"{old['name']}'s ticket is now {name}'s"[:200], body=event.name,
            link=f"/events/{event.id}/registrations", data={"event_id": event.id, "registration_id": str(reg.id)}, dedupe_key=f"ticket_transferred:{row.id}",
        )
    # The new holder's ticket, through the usual queue (the attendee list shows it landing).
    await deliveries.queue(session, event, DeliveryKind.ticket, registration_ids=[reg.id], force=True, send=True, email_only=True)
    await jobs.enqueue(session, MOVED_JOB, {
        "to": old["email"], "name": old["name"], "new_name": name, "event_name": event.name,
        "org": event.club.name if event.club is not None else "The organisers", "organiser_email": ticket_cancel._organiser_email(event),
        "idempotency_key": f"ticket-transfer-moved-{row.id}",
    }, dedupe_key=f"tickets:transfer:moved:{row.id}")
    out = {"accepted": True, "replayed": False, "event_id": event.id, "registration_id": str(reg.id), "ticket_id": reg.ticket_id}
    await session.commit()
    if fresh_guest:
        out["auth_token"] = await auth_service.create_access_refresh_tokens(recipient)
    logger.info("registration %s moved by transfer %s (event %s)", reg.id, row.id, event.id)
    return out


# ─── The club ───────────────────────────────────────────────────────────


async def club_list(session, event: Events, *, limit: int = 500) -> dict:
    rows = (await session.scalars(
        select(TicketTransfers).where(TicketTransfers.event_id == event.id).order_by(TicketTransfers.created_at.desc()).limit(limit)
    )).all()
    now = _now()
    return {
        "settings": settings_of(event),
        "items": [{
            "id": str(r.id), "registration_id": str(r.registration_id),
            "status": EXPIRED if r.status == PENDING and r.expires_at <= now else r.status,
            "from": {"name": r.from_name, "email": r.from_email, "phone": r.from_phone, "ticket_id": r.from_ticket_id},
            "to": {"name": r.to_name, "email": r.to_email, "ticket_id": r.to_ticket_id},
            "created_at": r.created_at, "expires_at": r.expires_at, "decided_at": r.decided_at, "started_via": r.started_via,
        } for r in rows],
    }


def settings_of(event: Events) -> dict:
    hours = event.transfer_cutoff_hours if event.transfer_cutoff_hours is not None else DEFAULT_CUTOFF_HOURS
    return {"enabled": bool(event.allow_transfer), "cutoff_hours": int(hours), "cutoff_at": cutoff_at(event)}


# ─── Emails ──────────────────────────────────────────────────────────────


@jobs.handler(INVITE_JOB, max_attempts=4, timeout=60.0, priority=jobs.HIGH)
async def _invite_job(p: dict) -> None:
    await asyncio.to_thread(send_invite_email, p)


@jobs.handler(MOVED_JOB, max_attempts=4, timeout=60.0, priority=jobs.HIGH)
async def _moved_job(p: dict) -> None:
    await asyncio.to_thread(send_moved_email, p)


def send_invite_email(p: dict) -> None:
    from app.core.email import email as email_mod

    safe = html_mod.escape
    name = (p.get("to_name") or "").split(" ")[0] or "there"
    who, event, url = p.get("from_name") or "Someone", p.get("event_name") or "an event", p["url"]
    text = (
        f"Hi {name},\n\n{who} is giving you their ticket for {event}. Accept it here:\n{url}\n\n"
        f"The link works until {p.get('expires_at', '')[:16].replace('T', ' ')} UTC. If you weren't expecting this, ignore it.\n"
    )
    html = (
        f"<p>Hi {safe(name)},</p><p>{safe(who)} is giving you their ticket for <strong>{safe(event)}</strong>.</p>"
        f"<p><a href=\"{safe(url)}\">Accept the ticket</a></p><p>If you weren't expecting this, ignore it.</p>"
    )
    email_mod.send_email(recipients=[p["to"]], subject=f"{who} sent you a ticket for {event}", text=text, html=html, idempotency_key=p.get("idempotency_key"))


def send_moved_email(p: dict) -> None:
    from app.core.email import email as email_mod

    safe = html_mod.escape
    name = (p.get("name") or "").split(" ")[0] or "there"
    event, new_name = p.get("event_name") or "the event", p.get("new_name") or "the person you sent it to"
    contact = p.get("organiser_email")
    write = f" If that wasn't you, write to {contact}." if contact else ""
    text = f"Hi {name},\n\nYour ticket for {event} is now {new_name}'s: they accepted it. Your old ticket no longer works at the door.{write}\n"
    html = f"<p>Hi {safe(name)},</p><p>Your ticket for <strong>{safe(event)}</strong> is now {safe(new_name)}'s: they accepted it. Your old ticket no longer works at the door.{safe(write)}</p>"
    email_mod.send_email(recipients=[p["to"]], subject=f"Your ticket for {event} was transferred", text=text, html=html, idempotency_key=p.get("idempotency_key"))
