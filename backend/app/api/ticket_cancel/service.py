"""“Can't come? Give your ticket back”: the link in a guest's ticket emails
(feature-register/ticket-self-cancel-contract.md).

The link (`cancel_ticket_url`, https://myotherapp.in/tickets/cancel?t=…)
carries the registration's id and an HMAC of it under the link-signing key
(app/core/mail/links.py, which rotates), for this purpose only
(`ticket-cancel:`): no login, no expiry before the event starts, and in
effect single use (a second press finds the ticket given back already).

Only a free ticket, before the event starts, not checked in, on an event
whose club leaves "Let guests give their ticket back" on
(events.allow_self_cancel). Anything paid -- the ticket, a payment on it, a
store order -- is refused as `paid` and the page names the organiser's
email, UNLESS the club turned on paid self-cancel for the event (batch 4,
events.paid_self_cancel, until paid_self_cancel_until or the start): then a
ticket paid on the club's own Razorpay, with no store pieces on it, is
refunded in full less the gateway's fee, through that account, as a club
refund (club_ops.refunds, source self_cancel), and taken off the list.

Giving it back takes the guest off the list exactly as the club's "Take
someone off the list" does (registration.service.take_off_list): the
registration is soft deleted and its place is free (the waiting list's
sweep offers it within the minute, as after the club's removal). The club's bell says so, the guest gets a short email, and the
club sees it in the event's list of tickets given back.
"""
from __future__ import annotations

import asyncio
import html as html_mod
import logging
import uuid
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import func, select
from sqlalchemy.orm import joinedload

from app.api.closeout.models import EventStatus
from app.api.events.models import Events, EventRegistrationsLink
from app.api.ticket_cancel.models import TicketCancellations
from app.core import jobs, public_urls
from app.core.mail import links
from app.response import CustomHTTPException

logger = logging.getLogger(__name__)

PURPOSE = "ticket-cancel"
EMAIL_JOB = "tickets.cancelled_email"
REASON_MAX = 300

PAID, STARTED, CHECKED_IN, ALREADY_CANCELLED, NOT_ALLOWED, INVALID, DEADLINE, TRANSFERRED_PAID = (
    "paid", "started", "checked_in", "already_cancelled", "not_allowed", "invalid", "deadline", "transferred_paid",
)
REASONS = (PAID, STARTED, CHECKED_IN, ALREADY_CANCELLED, NOT_ALLOWED, INVALID, DEADLINE, TRANSFERRED_PAID)
#: When the fee Razorpay took is not known (not on the payment, and Razorpay
#: did not say): 2% and GST on it, in basis points of the amount.
FEE_ESTIMATE_BPS = 236
#: The 409's message for each refusal (the website words its own).
MESSAGES = {
    PAID: "This ticket was paid for, so it can't be cancelled here. Write to the organiser for a refund.",
    STARTED: "The event has started, so this ticket can't be given back now.",
    CHECKED_IN: "This ticket was used at the door already.",
    ALREADY_CANCELLED: "This ticket was given back already.",
    NOT_ALLOWED: "The organiser doesn't take tickets back here. Write to them if you can't come.",
    INVALID: "This link is not valid.",
    DEADLINE: "The last day to cancel this paid ticket has passed. Write to the organiser if you can't come.",
    # Batch 14 (owner, 10 Dec): a refund goes back to whoever paid, not to
    # the person the ticket was transferred to, so only the club cancels it.
    TRANSFERRED_PAID: "This paid ticket was transferred, so it can't be cancelled here. The organiser can cancel it for you: write to them.",
}
#: An event in one of these no longer takes changes from its guests.
_SETTLED = (EventStatus.cancelled, EventStatus.closed, EventStatus.archived)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def token_for(registration_id, version: int = 0) -> str:
    """The cancel link's token. A ticket that changed holders (batch 14,
    app/api/ticket_transfer) signs its holder_version too, so the old
    holder's link stops working; a never-moved ticket's token is as before."""
    rid = uuid.UUID(str(registration_id)).hex
    if version:
        return f"{rid}.v{int(version)}.{links.sign(f'{PURPOSE}:{rid}:v{int(version)}')}"
    return f"{rid}.{links.sign(f'{PURPOSE}:{rid}')}"


def url_for(registration_id, version: int = 0) -> str:
    return public_urls.site_url(f"/tickets/cancel?t={token_for(registration_id, version)}")


def parse_token(token: Optional[str]) -> tuple[Optional[uuid.UUID], int]:
    """(the registration a well-signed token names, the holder version it
    was signed for); (None, 0) for anything else."""
    parts = (token or "").split(".")
    version = 0
    if len(parts) == 3 and parts[1][:1] == "v" and parts[1][1:].isdigit():
        version = int(parts[1][1:])
        rid, sig = parts[0], parts[2]
    elif len(parts) == 2:
        rid, sig = parts
    else:
        return None, 0
    if len(rid) != 32 or not sig:
        return None, 0
    try:
        parsed = uuid.UUID(hex=rid)
    except ValueError:
        return None, 0
    message = f"{PURPOSE}:{parsed.hex}:v{version}" if version else f"{PURPOSE}:{parsed.hex}"
    return (parsed, version) if links.verify(message, sig) else (None, 0)


def registration_id_of(token: Optional[str]) -> Optional[uuid.UUID]:
    """The registration a well-signed token names; None for anything else."""
    return parse_token(token)[0]


def mask_code(code: Optional[str]) -> Optional[str]:
    """The ticket code with its middle hidden: enough to tell two tickets apart, not to use one."""
    if not code:
        return None
    if len(code) <= 4:
        return "•" * len(code)
    if len(code) <= 8:
        return f"{code[:1]}{'•' * (len(code) - 3)}{code[-2:]}"
    return f"{code[:4]}{'•' * (len(code) - 8)}{code[-4:]}"


async def _load(session, token: str, *, lock: bool = False):
    rid, version = parse_token(token)
    return _current(await _load_id(session, rid, lock=lock), version)


def _current(found: tuple, version: Optional[int]) -> tuple:
    """Nothing for a link signed for an earlier holder of the ticket (batch 14)."""
    reg, event = found
    if reg is not None and version is not None and int(getattr(reg, "holder_version", 0) or 0) != int(version):
        return None, None
    return reg, event


async def _load_id(session, rid, *, lock: bool = False):
    if rid is None:
        return None, None
    q = (
        select(EventRegistrationsLink).where(EventRegistrationsLink.id == rid)
        .options(joinedload(EventRegistrationsLink.event).joinedload(Events.club))
        .execution_options(include_deleted=True, populate_existing=True)
    )
    if lock:
        q = q.with_for_update(of=EventRegistrationsLink)
    reg = await session.scalar(q)
    if reg is None or reg.event is None or reg.event.is_deleted:
        return None, None
    return reg, reg.event


async def _store_money(session, reg: EventRegistrationsLink) -> bool:
    from app.api.store.models import EventStoreOrders

    return bool(await session.scalar(
        select(func.count()).select_from(EventStoreOrders)
        .where(EventStoreOrders.registration_id == reg.id, EventStoreOrders.status.in_(("pending", "paid")))
    ))


async def _captured(session, reg: EventRegistrationsLink) -> list:
    """The captured payments on the ticket's receipt, with their orders."""
    from app.api.payments.models import PaymentLogs, PaymentOrders, PaymentStatus

    if not reg.payment_receipt:
        return []
    return list((await session.execute(
        select(PaymentLogs, PaymentOrders).join(PaymentOrders, PaymentOrders.id == PaymentLogs.order_id)
        .where(PaymentOrders.receipt == reg.payment_receipt, PaymentLogs.status == PaymentStatus.captured,
               PaymentLogs.is_deleted == False)  # noqa: E712
    )).all())


async def _paid_refusal(session, reg, event, now: datetime) -> Optional[str]:
    """For a paid ticket: None when the guest may give it back for a refund."""
    if not getattr(event, "paid_self_cancel", False) or (event.lifecycle or EventStatus.published) in _SETTLED:
        return PAID
    until = event.paid_self_cancel_until
    if until is not None and now > until:
        return DEADLINE
    if not reg.is_paid or await _store_money(session, reg):
        # Not paid yet (nothing to give back), or store pieces ride on it.
        return PAID
    paid = await _captured(session, reg)
    if not paid or any(order.payment_gateway_id is None for _log, order in paid):
        # Only money the club's own Razorpay took is given back here.
        return PAID
    return None


async def _fee_paise(session, log, order) -> int:
    """What Razorpay kept on this payment: as it said at capture, else asked
    now through the account that took it, else estimated."""
    from app.core import money

    fee = (log.payment_details or {}).get("fee") if isinstance(log.payment_details, dict) else None
    if fee is None:
        try:
            from app.api.payment_gateways import service as gateways
            from app.api.payments import rzp

            account = await gateways.for_order(session, order)
            fetched = await rzp.call(account.client.payment.fetch, log.razorpay_payment_id) or {}
            fee = fetched.get("fee")
        except Exception:  # noqa: BLE001 - an estimate is better than no refund
            fee = None
    amount = money.to_paise(log.amount)
    if fee is None:
        fee = (amount * FEE_ESTIMATE_BPS + 9999) // 10000
    return max(0, min(int(fee), amount))


def _rupees(paise: int) -> str:
    whole, part = divmod(int(paise), 100)
    return f"₹{whole:,}" + (f".{part:02d}" if part else "")


def fee_note(fee_paise: int, refund_paise: int) -> str:
    """The line both the page and the app show under a paid ticket's refund."""
    if fee_paise <= 0:
        return f"{_rupees(refund_paise)} comes back to the account you paid from."
    return (f"{_rupees(refund_paise)} comes back to the account you paid from. "
            f"The payment gateway's fee of {_rupees(fee_paise)} is kept: it is not returned by the gateway.")


async def refund_quote(session, reg) -> Optional[dict]:
    """What a paid self-cancel gives back: paid, the fee kept, the refund
    (rupees), and the "gateway fee kept" line (`note`, batch 10)."""
    from app.core import money

    paid = await _captured(session, reg)
    if not paid:
        return None
    total = sum(money.to_paise(log.amount) for log, _o in paid)
    fee = 0
    for log, order in paid:
        fee += await _fee_paise(session, log, order)
    back = max(0, total - fee)
    # Batch 23 (W12.2): how it was paid, as Razorpay names it (upi, card,
    # netbanking, wallet, emi...): the refund goes back the same way. The
    # latest payment's; null when Razorpay didn't say.
    method = next((str(log.payment_method).lower() for log, _o in reversed(paid) if log.payment_method), None)
    return {"paid": float(money.from_paise(total)), "fee": float(money.from_paise(fee)),
            "refund": float(money.from_paise(back)), "note": fee_note(fee, back), "method": method}


async def _paid(session, reg: EventRegistrationsLink) -> bool:
    """Any money on it: the ticket, a payment made or started for it, or a store order."""
    from app.api.store.models import EventStoreOrders

    if reg.is_paid or (reg.paid_amount or 0) > 0 or (reg.actual_amount or 0) > 0 or reg.payment_receipt:
        return True
    orders = await session.scalar(
        select(func.count()).select_from(EventStoreOrders)
        .where(EventStoreOrders.registration_id == reg.id, EventStoreOrders.status.in_(("pending", "paid")))
    )
    return bool(orders)


async def _checked_in(session, reg: EventRegistrationsLink) -> bool:
    from app.api.checkins.models import CheckIns

    if reg.is_attended:
        return True
    return bool(await session.scalar(select(func.count()).select_from(CheckIns).where(CheckIns.registration_id == reg.id)))


async def refusal(session, reg: Optional[EventRegistrationsLink], event: Optional[Events], now: Optional[datetime] = None) -> Optional[str]:
    """Why this ticket can't be given back now, or None when it can."""
    now = now or _now()
    if reg is None or event is None:
        return INVALID
    if reg.is_deleted or reg.ticket_revoked_at is not None:
        return ALREADY_CANCELLED
    if await _checked_in(session, reg):
        return CHECKED_IN
    if event.event_datetime is not None and now >= event.event_datetime:
        return STARTED
    if await _paid(session, reg):
        if reg.transferred_at is not None or int(getattr(reg, "holder_version", 0) or 0) > 0:
            return TRANSFERRED_PAID
        return await _paid_refusal(session, reg, event, now)
    if not getattr(event, "allow_self_cancel", True) or (event.lifecycle or EventStatus.published) in _SETTLED:
        return NOT_ALLOWED
    return None


def _organiser_email(event: Optional[Events]) -> Optional[str]:
    if event is None:
        return None
    from app.api.emails import service as emails_service

    return emails_service.organiser_email(event) or None


def _poster(event: Events) -> Optional[str]:
    p = event.poster if isinstance(event.poster, dict) else None
    return (p or {}).get("medium") or (p or {}).get("original")


def cancel_deadline(reg, event) -> Optional[datetime]:
    """The last moment this ticket may be given back: a paid one's club
    deadline when set (it is before the start), else the event's start."""
    if event is None:
        return None
    if reg is not None and reg.is_paid and event.paid_self_cancel and event.paid_self_cancel_until is not None:
        return event.paid_self_cancel_until
    return event.event_datetime


async def preview(session, token: str) -> dict:
    reg, event = await _load(session, token)
    return await _preview(session, reg, event)


async def _ticket_label(session, reg) -> Optional[str]:
    """The stored ticket_label, else the ticket type's name; null for an event without types."""
    if reg is None:
        return None
    if getattr(reg, "ticket_label", None):
        return reg.ticket_label
    if getattr(reg, "ticket_type_id", None) is None:
        return None
    from app.api.ticketing.models import TicketTypes

    return await session.scalar(select(TicketTypes.name).where(TicketTypes.id == reg.ticket_type_id))


async def _preview(session, reg, event) -> dict:
    reason = await refusal(session, reg, event)
    deadline = cancel_deadline(reg, event) if reason is None else None
    return {
        "event": {
            "id": event.id, "name": event.name, "slug": event.slug,
            "starts_at": event.event_datetime.isoformat() if event.event_datetime else None, "poster": _poster(event),
        } if event is not None else None,
        "attendee_name": reg.full_name if reg is not None else None,
        # Batch 23 (W12.2 "· Student ticket"): the type as the ticket prints it.
        "ticket_label": await _ticket_label(session, reg),
        "ticket_code_masked": mask_code(reg.ticket_id) if reg is not None else None,
        "cancellable": reason is None,
        "reason": reason,
        # A paid ticket given back: what comes back, after the gateway's fee.
        "refund": await refund_quote(session, reg) if reason is None and reg is not None and reg.is_paid else None,
        "paid_cancel_until": event.paid_self_cancel_until.isoformat()
        if event is not None and event.paid_self_cancel and event.paid_self_cancel_until else None,
        "cancel_deadline": deadline.isoformat() if deadline else None,
        "organiser_email": _organiser_email(event),
    }


async def cancel(session, token: str, reason_text: Optional[str]) -> dict:
    """Give the ticket back, or 409 with why not (the reason code as error_code)."""
    rid, version = parse_token(token)
    return await cancel_registration(session, rid, reason_text, version=version)


async def cancel_registration(session, rid, reason_text: Optional[str], *, version: Optional[int] = None) -> dict:
    """The link's cancel and the signed-in owner's, one path (batch 10)."""
    from app.api.club_alerts import service as club_alerts
    from app.api.events.registration import service as registrations

    reg, event = _current(await _load_id(session, rid, lock=True), version)
    reason = await refusal(session, reg, event)
    if reason is not None:
        raise CustomHTTPException(
            409, message=MESSAGES[reason], error_code=reason,
            errors={"reason": reason, "organiser_email": _organiser_email(event)} if reason in (PAID, TRANSFERRED_PAID) else {"reason": reason},
        )
    note = (reason_text or "").strip()[:REASON_MAX] or None
    refunded = None
    if reg.is_paid:
        refunded = await _refund_paid(session, reg, event, note)
        reg, event = await _load_id(session, rid, lock=True)
    session.add(TicketCancellations(
        registration_id=reg.id, event_id=event.id, user_id=reg.user_id, full_name=reg.full_name, email=reg.email,
        ticket_id=reg.ticket_id, reason=note, cancelled_at=_now(),
    ))
    await club_alerts.notify(
        session, event.club_id, "ticket_cancelled", title=f"{reg.full_name} gave their ticket back"[:200],
        body=f"{event.name}" + (f" — “{note}”" if note else ""), link=f"/events/{event.id}/registrations",
        data={"event_id": event.id, "registration_id": str(reg.id)}, dedupe_key=f"ticket_cancelled:{reg.id}",
    )
    await jobs.enqueue(session, EMAIL_JOB, {
        "to": reg.email, "name": reg.full_name, "event_name": event.name,
        "org": event.club.name if event.club is not None else "The organisers",
        "organiser_email": _organiser_email(event), "idempotency_key": f"ticket-cancelled-{reg.id}",
    }, dedupe_key=f"tickets:cancelled:{reg.id}")
    # Off the list exactly as the club's "Take someone off the list" takes them (commits).
    await registrations.take_off_list(session, reg)
    logger.info("registration %s given back by its guest (event %s)", reg.id, event.id)
    return {"cancelled": True, **({"refund": refunded} if refunded is not None else {})}


async def _refund_paid(session, reg, event, note: Optional[str]) -> dict:
    """Each captured payment on the ticket refunded, less its fee, through
    the account that took it (club_ops.refunds: a club refund with source
    self_cancel, so the club sees it in its refunds). 502 REFUND_FAILED, and
    the ticket kept, when Razorpay refuses."""
    from types import SimpleNamespace

    from app.api.club_ops import refunds as club_refunds
    from app.api.club_ops.models import FAILED, SELF_CANCEL
    from app.core import money

    guest = SimpleNamespace(
        user=None, user_id=reg.user_id, member_id=None, impersonated_by=None,
        name=f"{reg.full_name} (guest)"[:120], details=lambda: {"self_cancel": True, "registration_id": str(reg.id)},
    )
    paid = await _captured(session, reg)
    plan = []
    for log, order in paid:
        fee = await _fee_paise(session, log, order)
        plan.append((log.id, money.to_paise(log.amount) - fee, fee))
    await session.commit()
    back = kept = 0
    for log_id, want, fee in plan:
        kept += fee
        if want <= 0:
            continue
        r = await club_refunds.request_refund(
            session, event, log_id, amount=money.from_paise(want), reason=("Guest cancelled: " + (note or ""))[:500].strip(),
            actor=guest, client_ref=uuid.uuid5(uuid.NAMESPACE_URL, f"self-cancel:{reg.id}:{log_id}"), source=SELF_CANCEL,
        )
        if r.status == FAILED:
            raise CustomHTTPException(
                502, message="The refund didn't go through. Your ticket is still yours; try again in a while.",
                error_code="REFUND_FAILED",
            )
        back += want
        from app.api.payments.models import PaymentLogs

        log = await session.get(PaymentLogs, log_id)
        if log is not None and log.refund_method is None:
            log.refund_method = "self_cancel"
            await session.commit()
    return {"refund": float(money.from_paise(back)), "fee": float(money.from_paise(kept))}


async def owned_registration_id(session, user_id: int, ticket_code: str):
    """The signed-in caller's own ticket by its code (given back ones
    included, so a second press says so); 404 for anyone else's, so a code
    tells a stranger nothing."""
    rid = await session.scalar(
        select(EventRegistrationsLink.id)
        .where(EventRegistrationsLink.ticket_id == (ticket_code or "").strip()[:60],
               EventRegistrationsLink.user_id == user_id)
        .execution_options(include_deleted=True).limit(1)
    )
    if rid is None:
        raise CustomHTTPException(404, message="Ticket not found", error_code="TICKET_NOT_FOUND")
    return rid


async def preview_mine(session, user_id: int, ticket_code: str) -> dict:
    reg, event = await _load_id(session, await owned_registration_id(session, user_id, ticket_code))
    return await _preview(session, reg, event)


async def cancel_mine(session, user_id: int, ticket_code: str, reason_text: Optional[str]) -> dict:
    return await cancel_registration(session, await owned_registration_id(session, user_id, ticket_code), reason_text)


async def owner_flags(session, reg, event) -> dict:
    """`can_cancel` / `cancel_deadline` / `cancel_refusal` for the ticket's
    own page (GET /events/tickets/{code}, the owner only)."""
    reason = await refusal(session, reg, event)
    deadline = cancel_deadline(reg, event) if reason is None else None
    return {"can_cancel": reason is None, "cancel_deadline": deadline, "cancel_refusal": reason}


async def given_back(session, event_id: int, *, limit: int = 500) -> list[dict]:
    """The event's tickets given back by their guests, newest first."""
    rows = (await session.scalars(
        select(TicketCancellations).where(TicketCancellations.event_id == event_id)
        .order_by(TicketCancellations.cancelled_at.desc()).limit(limit)
    )).all()
    return [
        {"registration_id": str(r.registration_id), "full_name": r.full_name, "email": r.email, "ticket_id": r.ticket_id,
         "reason": r.reason, "cancelled_at": r.cancelled_at.isoformat() if r.cancelled_at else None, "cancelled_by": "attendee"}
        for r in rows
    ]


# ─── The guest's email ───────────────────────────────────────────────────


@jobs.handler(EMAIL_JOB, max_attempts=4, timeout=60.0, priority=jobs.HIGH)
async def _email_job(p: dict) -> None:
    await asyncio.to_thread(send_cancelled_email, p)


def send_cancelled_email(p: dict) -> None:
    from app.core.email import email as email_mod

    name = (p.get("name") or "").split(" ")[0] or "there"
    event, org = p.get("event_name") or "the event", p.get("org") or "The organisers"
    contact = p.get("organiser_email")
    write = f" If that wasn't you, write to {contact}." if contact else ""
    text = (
        f"Hi {name},\n\nYour ticket for {event} is cancelled, as you asked. Your place goes to someone else, "
        f"and {org} has been told.{write}\n\nThanks for letting them know.\n"
    )
    safe = html_mod.escape
    html = (
        f"<p>Hi {safe(name)},</p><p>Your ticket for <strong>{safe(event)}</strong> is cancelled, as you asked. "
        f"Your place goes to someone else, and {safe(org)} has been told.{safe(write)}</p><p>Thanks for letting them know.</p>"
    )
    email_mod.send_email(recipients=[p["to"]], subject=f"Your ticket for {event} is cancelled", text=text, html=html,
                         idempotency_key=p.get("idempotency_key"))
