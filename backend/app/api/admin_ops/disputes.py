"""Razorpay disputes and chargebacks on the platform's account.

Razorpay posts `payment.dispute.created`, `.under_review`,
`.action_required`, `.won`, `.lost` and `.closed` to the platform webhook
(payments.service._apply_platform_event hands them here, behind the same
once-per-event gate as every other event). Each is kept as one row per
dispute (`payment_disputes`), linked to the ticket payment or the
subscription charge it is about, and so to its club and event. A new
dispute, and one that is lost, alerts the admins (`payment_disputed`).

Nothing here moves money or answers Razorpay: the evidence is sent from
Razorpay's dashboard before `respond_by`. The page shows what is open and
when it is due, and keeps the admins' notes. A lost dispute comes off what
the club is owed (app.api.admin_ops.payouts).
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.orm import aliased

from app.api.admin_ops.models import PaymentDisputes
from app.api.audit import service as audit
from app.api.clubs.models import Clubs
from app.api.events.models import Events
from app.api.payments.models import PaymentLogs
from app.core import money
from app.core.auth.dependencies import AdminAuth
from app.core.auth.permissions import DisputesAuth
from app.core.validations.exceptions import RequestValidationError
from app.db.core import SessionDep
from app.response import CustomHTTPException

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/admin/disputes", tags=["admin-disputes"])

EVENTS = ("created", "under_review", "action_required", "won", "lost", "closed")
OPEN = ("open", "under_review", "action_required")
CLOSED = ("won", "lost", "closed")
NOTES_MAX = 200
#: Batch 22 (M5): the page's four views. "answer": Razorpay waits for our
#: evidence; "waiting": evidence sent, the bank decides; "lost" includes
#: `closed`, which Razorpay uses for a dispute the merchant accepted.
STATES = {
    "answer": ("open", "action_required"),
    "waiting": ("under_review",),
    "won": ("won",),
    "lost": ("lost", "closed"),
}
STATE_OF = {status: state for state, statuses in STATES.items() for status in statuses}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _at(unix) -> Optional[datetime]:
    try:
        return datetime.fromtimestamp(int(unix), tz=timezone.utc) if unix else None
    except (TypeError, ValueError, OSError):
        return None


def _iso(at) -> Optional[str]:
    return at.isoformat() if at else None


def _text(value, limit: int) -> Optional[str]:
    text = " ".join(str(value).split()) if value not in (None, "") else ""
    return text[:limit] or None


async def _link(session, row: PaymentDisputes) -> None:
    """The ticket payment or subscription charge the dispute is about, and its club and event."""
    from app.api.payments.handlers import registration_for_order
    from app.api.subscriptions.models import SubscriptionCharges

    pid = row.razorpay_payment_id
    if not pid:
        return
    log = await session.scalar(
        select(PaymentLogs).where(PaymentLogs.razorpay_payment_id == pid).execution_options(include_deleted=True)
    )
    if log is not None:
        row.payment_log_id = log.id
        from app.api.payments.models import PaymentOrders

        order = await session.get(PaymentOrders, log.order_id)
        reg = await registration_for_order(session, order, include_deleted=True) if order is not None else None
        if reg is not None:
            row.event_id = reg.event_id
            row.club_id = await session.scalar(
                select(Events.club_id).where(Events.id == reg.event_id).execution_options(include_deleted=True)
            )
        return
    charge = await session.scalar(select(SubscriptionCharges).where(SubscriptionCharges.razorpay_payment_id == pid))
    if charge is not None:
        row.subscription_charge_id = charge.id
        row.club_id = charge.club_id


async def apply_webhook(session, event_name: str, data: dict) -> None:
    """One `payment.dispute.*` event: the dispute's row brought up to date,
    and the admins told of a new one or a lost one."""
    from app.api.admin_alerts import notify

    payload = data.get("payload") or {}
    entity = (payload.get("dispute") or {}).get("entity") or {}
    dispute_id = entity.get("id")
    if not dispute_id:
        raise RequestValidationError(payload="Invalid dispute payload")
    suffix = event_name.rsplit(".", 1)[-1]
    status = _text(entity.get("status"), 30) or ("open" if suffix == "created" else suffix if suffix in EVENTS else "open")
    row = await session.scalar(
        select(PaymentDisputes).where(PaymentDisputes.razorpay_dispute_id == dispute_id).with_for_update()
    )
    new = row is None
    before = None if new else row.status
    if new:
        row = PaymentDisputes(razorpay_dispute_id=str(dispute_id)[:64], notes=[], created_at=_now())
        session.add(row)
    payment_id = entity.get("payment_id") or ((payload.get("payment") or {}).get("entity") or {}).get("id")
    if payment_id and not row.razorpay_payment_id:
        row.razorpay_payment_id = str(payment_id)[:64]
        await _link(session, row)
    if entity.get("amount") is not None:
        row.amount_paise = int(entity.get("amount") or 0)
    if entity.get("amount_deducted") is not None:
        row.amount_deducted_paise = int(entity.get("amount_deducted") or 0)
    row.currency = (entity.get("currency") or row.currency or "INR")[:3]
    row.reason_code = _text(entity.get("reason_code"), 80) or row.reason_code
    row.reason_description = _text(entity.get("reason_description"), 500) or row.reason_description
    row.phase = _text(entity.get("phase"), 40) or row.phase
    row.respond_by = _at(entity.get("respond_by")) or row.respond_by
    row.opened_at = row.opened_at or _at(entity.get("created_at")) or _now()
    row.status = status
    if status in CLOSED and row.closed_at is None:
        row.closed_at = _now()
    row.last_event = event_name[:60]
    card = ((payload.get("payment") or {}).get("entity") or {}).get("card") or {}
    last4 = "".join(ch for ch in str(card.get("last4") or "") if ch.isdigit())[-4:] if isinstance(card, dict) else ""
    if len(last4) == 4:
        row.card_last4 = last4
    row.updated_at = _now()
    await session.flush()

    amount = f"₹{money.from_paise(row.amount_paise)}"
    if new or (status == "lost" and before != "lost"):
        club_name = None
        if row.club_id:
            club_name = await session.scalar(select(Clubs.name).where(Clubs.id == row.club_id).execution_options(include_deleted=True))
        what = "ticket payment" if row.payment_log_id else "subscription charge" if row.subscription_charge_id else "payment"
        if status == "lost":
            title = f"A dispute of {amount} on a {what} was lost"
        else:
            title = f"A {what} of {amount} was disputed" + (f" ({club_name})" if club_name else "")
        due = f" Respond by {row.respond_by.strftime('%-d %b %Y')}." if row.respond_by and status != "lost" else ""
        await notify(
            session, "payment_disputed", title=title,
            body=f"Razorpay dispute {row.razorpay_dispute_id} on payment {row.razorpay_payment_id or 'unknown'}"
                 f" ({row.reason_code or 'no reason given'}).{due}",
            club=row.club_id,
            data={"dispute_id": row.razorpay_dispute_id, "payment_id": row.razorpay_payment_id, "status": status,
                  "amount_paise": row.amount_paise, "respond_by": _iso(row.respond_by), "id": row.id},
            dedupe_on={"dispute_id": row.razorpay_dispute_id, "status": status},
        )
    await session.commit()


# ─── The page ────────────────────────────────────────────────────────────


def _out(row: PaymentDisputes, clubs: dict[int, Clubs], events: dict[int, str], extra: Optional[dict] = None) -> dict:
    club = clubs.get(row.club_id) if row.club_id else None
    now = _now()
    extra = extra or {}
    club_out = None
    if club is not None:
        club_out = {"id": club.id, "name": club.name, "slug": club.slug}
        plan = (extra.get("plans") or {}).get(club.id)
        if plan is not None:
            club_out.update(plan)
    mine = (extra.get("rows") or {}).get(row.id) or {}
    return {
        "id": row.id,
        "razorpay_dispute_id": row.razorpay_dispute_id,
        "razorpay_payment_id": row.razorpay_payment_id,
        "payment_log_id": str(row.payment_log_id) if row.payment_log_id else None,
        "subscription_charge_id": row.subscription_charge_id,
        "kind": "ticket" if row.payment_log_id else "subscription" if row.subscription_charge_id else "unknown",
        "amount": float(money.from_paise(row.amount_paise)),
        "amount_deducted": float(money.from_paise(row.amount_deducted_paise)),
        "currency": row.currency,
        "reason_code": row.reason_code,
        "reason": row.reason_description,
        "phase": row.phase,
        "status": row.status,
        "is_open": row.status in OPEN,
        "respond_by": _iso(row.respond_by),
        "overdue": bool(row.respond_by and row.status in OPEN and row.respond_by < now),
        "opened_at": _iso(row.opened_at),
        "closed_at": _iso(row.closed_at),
        "updated_at": _iso(row.updated_at),
        "last_event": row.last_event,
        "club": club_out,
        "event": {"id": row.event_id, "name": events.get(row.event_id)} if row.event_id else None,
        "notes": list(row.notes or []),
        # Batch 22 (M5): the reader's facts.
        "state": STATE_OF.get(row.status),
        "payer_says": row.reason_description,
        "plan_name": mine.get("plan_name"),
        "charge_for": mine.get("charge_for"),
        "charged_at": _iso(mine.get("charged_at")),
        "card_last4": row.card_last4 or mine.get("card_last4"),
        "card_owner": mine.get("card_owner"),
        "earlier_disputes": int((extra.get("earlier") or {}).get(row.id, 0)),
    }


_MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September",
           "October", "November", "December")


def _charge_for(charged_at: Optional[datetime], cycle) -> Optional[str]:
    """"December" for a monthly charge (the India month it was taken in);
    "the year from Dec 2026" for a yearly one."""
    if charged_at is None:
        return None
    from datetime import timedelta

    local = charged_at.astimezone(timezone(timedelta(hours=5, minutes=30)))
    if getattr(cycle, "value", cycle) == "yearly":
        return f"the year from {_MONTHS[local.month - 1][:3]} {local.year}"
    return _MONTHS[local.month - 1]


async def _extras(session, rows: list[PaymentDisputes]) -> dict:
    """Batch 22 (M5): each row's charge, card and card owner, its club's plan,
    and how many disputes the club had before it. One keyed read per kind
    for the page, never a read per row."""
    from app.api.admin_console.club_plans import current_plans
    from app.api.payments.models import PaymentOrders
    from app.api.subscriptions.models import ClubSubscriptions, Plans, SubscriptionCharges
    from app.api.users.models import Users

    out: dict[int, dict] = {r.id: {} for r in rows}
    charge_ids = {r.subscription_charge_id for r in rows if r.subscription_charge_id}
    log_ids = {r.payment_log_id for r in rows if r.payment_log_id}
    club_ids = sorted({r.club_id for r in rows if r.club_id})

    charges = {}
    if charge_ids:
        charges = {cid: (at, cycle, name) for cid, at, cycle, name in (await session.execute(
            select(SubscriptionCharges.id, SubscriptionCharges.charged_at, SubscriptionCharges.cycle, Plans.name)
            .outerjoin(Plans, Plans.id == SubscriptionCharges.plan_id)
            .where(SubscriptionCharges.id.in_(charge_ids)).execution_options(include_deleted=True)
        )).all()}
    logs = {}
    if log_ids:
        logs = {lid: (at, method, details, name) for lid, at, method, details, name in (await session.execute(
            select(PaymentLogs.id, PaymentLogs.created_at, PaymentLogs.payment_method, PaymentLogs.payment_details, Users.full_name)
            .join(PaymentOrders, PaymentOrders.id == PaymentLogs.order_id)
            .outerjoin(Users, Users.id == PaymentOrders.user_id)
            .where(PaymentLogs.id.in_(log_ids)).execution_options(include_deleted=True)
        )).all()}
    owners = {}
    if club_ids:
        owners = dict((await session.execute(
            select(Clubs.id, Users.full_name).join(Users, Users.id == Clubs.user_id)
            .where(Clubs.id.in_(club_ids)).execution_options(include_deleted=True)
        )).all())

    for r in rows:
        mine = out[r.id]
        if r.subscription_charge_id in charges:
            at, cycle, name = charges[r.subscription_charge_id]
            mine.update(plan_name=name, charged_at=at, charge_for=_charge_for(at, cycle))
            if owners.get(r.club_id):
                mine["card_owner"] = {"name": owners[r.club_id], "role": "club owner"}
        elif r.payment_log_id in logs:
            at, method, details, name = logs[r.payment_log_id]
            mine["charged_at"] = at
            card = (details or {}).get("card") if isinstance(details, dict) else None
            last4 = str((card or {}).get("last4") or "") if isinstance(card, dict) else ""
            if method in ("card", "emi") and len(last4) == 4:
                mine["card_last4"] = last4
            if name:
                mine["card_owner"] = {"name": name, "role": "guest"}

    plans: dict[int, dict] = {}
    if club_ids:
        current = await current_plans(session, club_ids)
        since = {cid: (act, created, trial) for cid, act, created, trial in (await session.execute(
            select(ClubSubscriptions.club_id, ClubSubscriptions.activated_at, ClubSubscriptions.created_at,
                   ClubSubscriptions.trial_started_at)
            .where(ClubSubscriptions.club_id.in_(club_ids), ClubSubscriptions.is_deleted == False)  # noqa: E712
        )).all()}
        for cid in club_ids:
            plan = current.get(cid) or {}
            act, created, trial = since.get(cid, (None, None, None))
            source = plan.get("source")
            at = (act or created) if source in ("paid", "complimentary") else trial if source in ("trial", "enterprise_trial") else None
            plans[cid] = {"plan_name": plan.get("name"), "plan_since": _iso(at)}

    earlier: dict[int, int] = {}
    ids = [r.id for r in rows if r.club_id]
    if ids:
        later = aliased(PaymentDisputes)
        before = aliased(PaymentDisputes)
        earlier = {i: int(n) for i, n in (await session.execute(
            select(later.id, func.count(before.id))
            .join(before, (before.club_id == later.club_id) & (before.id != later.id)
                  & (func.coalesce(before.opened_at, before.created_at) < func.coalesce(later.opened_at, later.created_at)))
            .where(later.id.in_(ids)).group_by(later.id)
        )).all()}
    return {"rows": out, "plans": plans, "earlier": earlier}


async def _context(session, rows: list[PaymentDisputes]) -> tuple[dict, dict]:
    club_ids = {r.club_id for r in rows if r.club_id}
    event_ids = {r.event_id for r in rows if r.event_id}
    clubs = {c.id: c for c in (await session.scalars(
        select(Clubs).where(Clubs.id.in_(club_ids)).execution_options(include_deleted=True)
    )).all()} if club_ids else {}
    events = dict((await session.execute(
        select(Events.id, Events.name).where(Events.id.in_(event_ids)).execution_options(include_deleted=True)
    )).all()) if event_ids else {}
    return clubs, events


def _dispute_order(sort: Optional[str], order: Optional[str], status: str) -> tuple:
    """A column asked for, or the list's own: open ones by deadline, the rest latest first."""
    D = PaymentDisputes
    if sort is None:
        return (D.respond_by.asc().nulls_last() if status == "open" else D.updated_at.desc(), D.id.desc())
    column = {"deadline": D.respond_by, "amount": D.amount_paise, "status": D.status, "updated": D.updated_at}[sort]
    descending = order == "desc" if order in ("asc", "desc") else sort in ("amount", "updated")
    return (column.desc().nulls_last(), D.id.desc()) if descending else (column.asc().nulls_last(), D.id.asc())


@router.get("", summary="Razorpay disputes on the platform's account (admin)")
async def list_disputes(
    session: SessionDep,
    user: AdminAuth,
    status: str = Query("open", description="open, closed, or all"),
    state: Optional[str] = Query(None, pattern="^(answer|waiting|won|lost)$",
                                 description="Batch 22 (M5): answer, waiting, won or lost; overrides status"),
    q: Optional[str] = Query(None, max_length=80, description="A dispute or payment id"),
    offset: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200),
    sort: Optional[str] = Query(None, pattern="^(deadline|amount|status|updated)$", description="unset: open by deadline, others latest first"),
    order: Optional[str] = Query(None, pattern="^(asc|desc)$"),
) -> dict:
    where = []
    if state is not None:
        where.append(PaymentDisputes.status.in_(STATES[state]))
    elif status == "open":
        where.append(PaymentDisputes.status.in_(OPEN))
    elif status == "closed":
        where.append(PaymentDisputes.status.in_(CLOSED))
    elif status != "all":
        raise CustomHTTPException(422, message="status is open, closed or all")
    searched = []
    if q and q.strip():
        term = f"%{q.strip()}%"
        searched.append(or_(PaymentDisputes.razorpay_dispute_id.ilike(term), PaymentDisputes.razorpay_payment_id.ilike(term)))
    where += searched
    total = int(await session.scalar(select(func.count()).select_from(PaymentDisputes).where(*where)) or 0)
    rows = list((await session.scalars(
        select(PaymentDisputes).where(*where)
        .order_by(*_dispute_order(sort, order, status if state is None else "open" if state in ("answer", "waiting") else "closed"))
        .offset(offset).limit(limit)
    )).all())
    clubs, events = await _context(session, rows)
    extra = await _extras(session, rows)
    open_count = int(await session.scalar(select(func.count()).select_from(PaymentDisputes).where(PaymentDisputes.status.in_(OPEN))) or 0)
    # Batch 22 (M5): each view's count, the search applied, in one grouped read.
    counts = {name: 0 for name in STATES}
    for st, n in (await session.execute(
        select(PaymentDisputes.status, func.count()).where(*searched).group_by(PaymentDisputes.status)
    )).all():
        if st in STATE_OF:
            counts[STATE_OF[st]] += int(n)
    return {"items": [_out(r, clubs, events, extra) for r in rows], "total": total, "open": open_count,
            "counts": counts, "offset": offset, "limit": limit}


async def _row(session, dispute_id: int, *, lock: bool = False) -> PaymentDisputes:
    q = select(PaymentDisputes).where(PaymentDisputes.id == dispute_id)
    row = await session.scalar(q.with_for_update() if lock else q)
    if row is None:
        raise CustomHTTPException(404, message="No such dispute", error_code="DISPUTE_NOT_FOUND")
    return row


@router.get("/{dispute_id}", summary="One dispute (admin)")
async def get_dispute(dispute_id: int, session: SessionDep, user: AdminAuth) -> dict:
    row = await _row(session, dispute_id)
    clubs, events = await _context(session, [row])
    return _out(row, clubs, events, await _extras(session, [row]))


class NoteIn(BaseModel):
    text: str = Field(..., min_length=1, max_length=2000)


@router.post("/{dispute_id}/notes", summary="Add a note to a dispute (moderate)", status_code=201)
async def add_note(dispute_id: int, body: NoteIn, session: SessionDep, user: DisputesAuth, request: Request) -> dict:
    row = await _row(session, dispute_id, lock=True)
    notes = list(row.notes or [])
    if len(notes) >= NOTES_MAX:
        raise CustomHTTPException(409, message="This dispute has as many notes as it can hold", error_code="TOO_MANY_NOTES")
    text = body.text.strip()
    notes.append({"at": _now().isoformat(), "by_id": user.id, "by_name": user.full_name or user.email, "text": text})
    row.notes = notes
    row.updated_at = _now()
    await audit.record(session, actor=user, action="dispute.note", entity_type="dispute", entity_id=row.id,
                       summary=f"Noted on dispute {row.razorpay_dispute_id}: {text}"[:255], request=request)
    await session.commit()
    clubs, events = await _context(session, [row])
    return _out(row, clubs, events, await _extras(session, [row]))
