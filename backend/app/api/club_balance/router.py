"""Payout runs and club balances: the admin's M1 tiles, the M4 payouts list
with mark sent / failed, the MS1 balance lines, and the club's own Payouts
section (batch 7). Reading is for every admin; marking needs MANAGE_MONEY
and is audited. The club reads its own, on the money page's routes."""
from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Literal, Optional

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select, text

from app.api.admin_ops.models import ClubPayouts
from app.api.admin_ops import payout_notice
from app.api.audit import service as audit
from app.api.club_balance import service
from app.api.club_balance.models import KINDS, ClubBalanceEntries as E, ClubBalanceOpen as O
from app.api.clubs.models import Clubs
from app.api.discover import cursor as cursors
from app.api.events.models import Events
from app.api.users.models import Users
from app.core.auth.dependencies import AdminAuth, ClubAuth
from app.core.auth.permissions import ManageAdminsAuth, MoneyAuth
from app.core.utils.db_fields import IST
from app.db.core import SessionDep
from app.response import CustomHTTPException

admin_router = APIRouter(prefix="/admin/payouts", tags=["admin-payouts"])
club_router = APIRouter(tags=["finance"])

STATUSES = ("due", "sent", "failed", "returned", "void")


async def _names(session, ids: set) -> dict:
    ids = {i for i in ids if i}
    if not ids:
        return {}
    return dict((await session.execute(select(Users.id, Users.full_name).where(Users.id.in_(ids)).execution_options(include_deleted=True))).all())


async def _clubs(session, ids: set) -> dict:
    ids = {i for i in ids if i}
    if not ids:
        return {}
    return {c.id: c for c in (await session.scalars(select(Clubs).where(Clubs.id.in_(ids)).execution_options(include_deleted=True))).all()}


async def _out(session, rows: list[ClubPayouts], *, with_club: bool = True) -> list[dict]:
    names = await _names(session, {u for p in rows for u in (p.created_by, p.sent_by, p.failed_by)})
    clubs = await _clubs(session, {p.club_id for p in rows}) if with_club else {}
    return [service.payout_out(p, names, clubs) for p in rows]


def _filter(q, status: Optional[str]):
    if status == "void":
        return q.where(ClubPayouts.voided_at.isnot(None))
    if status:
        return q.where(ClubPayouts.status == status, ClubPayouts.voided_at.is_(None))
    return q


async def _page(session, q, limit: int, after: Optional[str], kind: str):
    if after:
        start = cursors.decode(after, kind, ["dt", "int"])
        q = q.where(cursors.after([(ClubPayouts.created_at, True), (ClubPayouts.id, True)], start))
    got = list((await session.scalars(q.order_by(ClubPayouts.created_at.desc(), ClubPayouts.id.desc()).limit(limit + 1))).all())
    rows, more = got[:limit], len(got) > limit
    return rows, (cursors.encode(kind, [rows[-1].created_at, rows[-1].id]) if more and rows else None)


# ─── Admin: M1 tiles ─────────────────────────────────────────────────────


@admin_router.get("/summary", summary="Owed to clubs, held, paid out this month, next payout run (admin, M1/M4 tiles)")
async def payouts_summary(session: SessionDep, user: AdminAuth) -> dict:
    """In paise and rupees. `available` is money past its hold not in a payout
    yet: positive until the next run takes it, negative for clubs whose
    refunds after a payout are carried forward."""
    figures = service.figures_out(await service.figures(session))
    nxt = await service.next_run_at(session)
    negative = int(await session.scalar(select(func.count()).select_from(
        select(O.club_id).group_by(O.club_id).having(func.sum(O.amount_paise) < 0).subquery())) or 0)
    return {
        **figures,
        "clubs_carrying_negative": negative,
        "next_payout_run_at": nxt.isoformat() if nxt else None,
        "runs_on": service.runs_on(),
        "hold_days": service.hold_days(),
        # Batch 8: the plans that carry a commission (null while none does).
        "commission": await _commission_plans(session),
        # Batch 13 (admin D18/G19); definitions in docs/scale/BATCH13.md.
        **await _platform_fees_and_disputes(session),
        # Batch 16 (admin M4 tiles): payouts marked sent this India month (the
        # count behind paid_out_this_month), Razorpay's fees this month in
        # rupees, and how often the run makes payouts (once a day, RUN_HOUR IST).
        "payouts_this_month": int(figures.get("paid_out_this_month_payouts") or 0),
        "fees_this_month": await _fees_this_month(session),
        "run_cadence": "daily",
        # Batch 20 (admin M1 "Clubs owed over ₹X"): the run makes a payout for
        # any club owed above zero; there is no minimum, so null until the
        # owner sets one (docs/scale/BATCH21.md, owner questions).
        "record_over": None,
    }


async def _fees_this_month(session, now: Optional[datetime] = None) -> float:
    """Razorpay's fees (GST included) on the platform's sales this India
    month, in rupees: the ledger's fee lines (an estimate until the real fee
    is read), by when the sale was paid, and their corrections, by when
    Razorpay's real fee was read (each line's occurred_at); test events
    left out, as the platform fees are. One range read on
    ix_club_balance_entries_fee (b16_admin_ix)."""
    from app.api.club_balance.models import FEE, FEE_ADJUST
    from app.api.events.test_events import not_test

    now = now or datetime.now(timezone.utc)
    start = now.astimezone(IST).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    total = -int(await session.scalar(
        select(func.coalesce(func.sum(E.amount_paise), 0))
        # Written out, not bound, so a cached generic plan still matches the
        # partial index's predicate.
        .where(text(f"club_balance_entries.kind IN ('{FEE}', '{FEE_ADJUST}')"), E.occurred_at >= start, not_test(E.event_id))
    ) or 0)
    return round(total / 100, 2)


#: A dispute Razorpay has not settled yet (ix_payment_disputes_open's statuses).
DISPUTE_OPEN = ("open", "under_review", "action_required")


async def _platform_fees_and_disputes(session, now: Optional[datetime] = None) -> dict:
    """"Platform fees" this month (India): commission kept on ticket sales
    (club_balance commission lines, net of any reversal, test events left out)
    plus plan revenue (subscription charges not failed, less refunds).
    "Disputed money held back": the open disputes' amounts; every recorded
    dispute is on a platform-gateway payment (only the platform's Razorpay
    sends the webhook)."""
    from app.api.admin_ops.models import PaymentDisputes
    from app.api.club_balance.models import COMMISSION
    from app.api.events.test_events import not_test
    from app.api.subscriptions.models import SubscriptionCharges as C

    now = now or datetime.now(timezone.utc)
    local = now.astimezone(IST)
    start = local.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    commission = -int(await session.scalar(
        select(func.coalesce(func.sum(E.amount_paise), 0))
        .where(E.kind == COMMISSION, E.occurred_at >= start, not_test(E.event_id))
    ) or 0)
    plans = int(await session.scalar(
        select(func.coalesce(func.sum(C.amount_paise - C.refunded_paise), 0))
        .where(C.status != "failed", C.charged_at >= start)
    ) or 0)
    held, count, deducted = (await session.execute(
        select(func.coalesce(func.sum(PaymentDisputes.amount_paise), 0), func.count(),
               func.coalesce(func.sum(PaymentDisputes.amount_deducted_paise), 0))
        .where(PaymentDisputes.status.in_(DISPUTE_OPEN))
    )).one()
    fees = commission + plans
    return {
        "platform_fees": {"month_start": start.isoformat(), "paise": fees, "rupees": round(fees / 100, 2),
                          "commission_paise": commission, "plans_paise": plans},
        "disputes_held": {"paise": int(held), "rupees": round(int(held) / 100, 2), "count": int(count),
                          "deducted_paise": int(deducted)},
    }


async def _commission_plans(session) -> Optional[dict]:
    from app.api.subscriptions.models import Plans

    rows = (await session.execute(
        select(Plans.id, Plans.key, Plans.name, Plans.commission_bps).where(Plans.commission_bps > 0, Plans.is_deleted == False)  # noqa: E712
        .order_by(Plans.sort_order, Plans.id)
    )).all()
    if not rows:
        return None
    return {"plans": [{"id": i, "key": k, "name": n, "commission_bps": int(b)} for i, k, n, b in rows]}


# ─── Admin: the first run review (batch 8) ───────────────────────────────


@admin_router.get("/first-run", summary="Before payout runs are switched on: what each club is owed, with its breakdown (admin)")
async def first_run_review(
    session: SessionDep, user: AdminAuth,
    limit: int = Query(50, ge=1, le=200), after: Optional[str] = Query(None, max_length=200),
) -> dict:
    """Owner decision (8 Dec): runs deploy OFF. Per club with anything on its
    balance, by club id (keyset on ix_club_balance_entries_club): each kind of
    entry summed, what is held / available now, payouts already recorded by
    hand, and `would_pay_paise` (what the first run would make due). The
    admin records past manual payments (POST /admin/payouts/clubs/{id}, by
    reference, idempotent), then turns runs on (POST /admin/payouts/runs)."""
    q = select(E.club_id).group_by(E.club_id)
    if after:
        q = q.where(E.club_id > cursors.decode(after, "first-run", ["int"])[0])
    ids = [c for c, in (await session.execute(q.order_by(E.club_id).limit(limit + 1))).all()]
    ids, more = ids[:limit], len(ids) > limit
    sums: dict = {}
    if ids:
        for club_id, kind, origin, total in (await session.execute(
            select(E.club_id, E.kind, ClubPayouts.origin, func.sum(E.amount_paise))
            .outerjoin(ClubPayouts, ClubPayouts.id == E.payout_id)
            .where(E.club_id.in_(ids)).group_by(E.club_id, E.kind, ClubPayouts.origin)
        )).all():
            key = f"{kind}_by_hand" if kind == "payout" and origin == "manual" else kind
            line = sums.setdefault(club_id, {})
            line[key] = line.get(key, 0) + int(total)
    clubs = await _clubs(session, set(ids))
    from app.api.payment_gateways import service as gateways

    items = []
    for club_id in ids:
        f = await service.figures(session, club_id)
        line = sums.get(club_id, {})
        breakdown = {k: line.get(k, 0) for k in (*KINDS, "payout_by_hand")}
        club = clubs.get(club_id)
        items.append({
            "club": {"id": club_id, "name": club.name if club else None, "slug": club.slug if club else None},
            "payments_to": await gateways.payments_to(session, club_id),
            "breakdown_paise": breakdown,
            "balance": service.figures_out(f),
            "would_pay_paise": max(f["available_paise"], 0),
            "would_pay": service.rupees(max(f["available_paise"], 0)),
        })
    total = service.figures_out(await service.figures(session))
    return {
        "runs_on": service.runs_on(), "hold_days": service.hold_days(),
        "totals": total, "items": items,
        "next": cursors.encode("first-run", [ids[-1]]) if more and ids else None, "limit": limit,
    }


class RunsIn(BaseModel):
    on: bool
    #: Turning runs on: the admin says the first run review is done.
    reviewed: bool = False
    note: Optional[str] = Field(None, max_length=300)


@admin_router.post("/runs", summary="Switch the daily payout run on or off (owner), audited with what is owed at that moment")
async def switch_runs(body: RunsIn, session: SessionDep, user: ManageAdminsAuth, request: Request) -> dict:
    """The same switch as the settings page's `payout_runs`, with the money
    snapshot in the audit entry. On needs `reviewed: true` (422
    FIRST_RUN_NOT_REVIEWED). The same value again answers as before."""
    from app.api.admin_ops import runtime

    if body.on and not body.reviewed:
        raise CustomHTTPException(422, message="Check what each club is owed (first run review) before turning runs on",
                                  error_code="FIRST_RUN_NOT_REVIEWED")
    before = service.runs_on()
    if before != body.on:
        snapshot = await service.figures(session)
        await runtime.write(session, "payout_runs", body.on, actor_id=user.id)
        await audit.record(
            session, actor=user, action="payout.runs_on" if body.on else "payout.runs_off", entity_type="platform_setting",
            entity_id="payout_runs", summary=f"Payout runs {'on' if body.on else 'off'}"[:255],
            details={"from": before, "to": body.on, "note": (body.note or "").strip() or None, "at_switch": snapshot},
            request=request,
        )
        await session.commit()
        await runtime.load(session)
    nxt = await service.next_run_at(session)
    return {"runs_on": service.runs_on(), "next_payout_run_at": nxt.isoformat() if nxt else None}


@admin_router.get("/negative", summary="Clubs carrying a negative balance, longest first (admin, Needs you)")
async def negative_balances(
    session: SessionDep, user: AdminAuth,
    days: int = Query(service.NEGATIVE_FLAG_DAYS, ge=0, le=3650, description="Only clubs negative at least this many days"),
    limit: int = Query(50, ge=1, le=200), after: Optional[str] = Query(None, max_length=200),
) -> dict:
    """Batch 8: a negative balance carries forward; after 30 days the club is
    flagged. Keyset on (since, club_id) over ix_club_balance_negative_since."""
    from datetime import timedelta

    from app.api.club_balance.models import ClubBalanceNegative as Neg

    now = datetime.now(timezone.utc)
    q = select(Neg).where(Neg.since <= now - timedelta(days=days))
    if after:
        start = cursors.decode(after, "negative", ["dt", "int"])
        q = q.where(cursors.after([(Neg.since, False), (Neg.club_id, False)], start))
    got = list((await session.scalars(q.order_by(Neg.since, Neg.club_id).limit(limit + 1))).all())
    rows, more = got[:limit], len(got) > limit
    clubs = await _clubs(session, {r.club_id for r in rows})
    return {
        "items": [{
            "club": {"id": r.club_id, "name": getattr(clubs.get(r.club_id), "name", None), "slug": getattr(clubs.get(r.club_id), "slug", None)},
            "amount_paise": int(r.amount_paise), "amount": service.rupees(r.amount_paise),
            "negative_since": service._aware(r.since).isoformat(), "days": (now - service._aware(r.since)).days,
        } for r in rows],
        "next": cursors.encode("negative", [rows[-1].since, rows[-1].club_id]) if more and rows else None,
        "limit": limit, "flag_days": service.NEGATIVE_FLAG_DAYS,
    }


# ─── Admin: M4 payouts list ──────────────────────────────────────────────


@admin_router.get("/records", summary="Every payout, newest first: due, sent, failed, returned (admin, M4)")
async def payout_records(
    session: SessionDep, user: AdminAuth,
    status: Optional[Literal["due", "sent", "failed", "returned", "void"]] = None,
    club_id: Optional[int] = Query(None, ge=1),
    origin: Optional[Literal["run", "manual"]] = None,
    limit: int = Query(50, ge=1, le=200),
    after: Optional[str] = Query(None, max_length=300),
) -> dict:
    """Keyset by (created_at, id) descending, on ix_club_payouts_created or
    ix_club_payouts_status_created. `counts` is one grouped count."""
    q = _filter(select(ClubPayouts), status)
    if club_id is not None:
        q = q.where(ClubPayouts.club_id == club_id)
    if origin is not None:
        q = q.where(ClubPayouts.origin == origin)
    rows, nxt = await _page(session, q, limit, after, "payout-records")
    counts = {s: 0 for s in STATUSES}
    cq = select(ClubPayouts.voided_at.isnot(None), ClubPayouts.status, func.count(), func.coalesce(func.sum(ClubPayouts.amount), 0)).group_by(
        ClubPayouts.voided_at.isnot(None), ClubPayouts.status)
    if club_id is not None:
        cq = cq.where(ClubPayouts.club_id == club_id)
    due_amount = 0.0
    for voided, st, n, amount in (await session.execute(cq)).all():
        key = "void" if voided else st
        counts[key] = counts.get(key, 0) + int(n)
        if key == "due":
            due_amount = float(amount)
    return {"items": await _out(session, rows), "next": nxt, "limit": limit, "counts": counts, "due_amount": due_amount}


async def _payout(session, payout_id: int, *, lock: bool = False) -> ClubPayouts:
    q = select(ClubPayouts).where(ClubPayouts.id == payout_id)
    if lock:
        q = q.with_for_update()
    p = await session.scalar(q.execution_options(populate_existing=True))
    if p is None:
        raise CustomHTTPException(404, message="No such payout", error_code="PAYOUT_NOT_FOUND")
    return p


@admin_router.get("/records/{payout_id}", summary="One payout: what it took, per event, and what carried forward (admin, MS1)")
async def payout_record(payout_id: int, session: SessionDep, user: AdminAuth) -> dict:
    p = await _payout(session, payout_id)
    return {"payout": (await _out(session, [p]))[0], **await service.payout_lines(session, payout_id)}


class SentIn(BaseModel):
    reference: str = Field(..., min_length=1, max_length=120)
    #: India date it was paid; left out, today.
    paid_on: Optional[date] = None
    note: Optional[str] = Field(None, max_length=500)


class FailedIn(BaseModel):
    reason: str = Field(..., min_length=3, max_length=300)
    #: "failed": it never went. "returned": it went and the bank sent it back.
    outcome: Literal["failed", "returned"] = "failed"


def _today() -> date:
    from app.api.admin_ops import payouts

    return payouts._today()


@admin_router.post("/{payout_id}/sent", summary="Mark a due payout paid, with the bank reference (money)")
async def mark_sent(payout_id: int, body: SentIn, session: SessionDep, user: MoneyAuth, request: Request) -> dict:
    """Idempotent: sent again with the same reference answers as before;
    with another, 409 PAYOUT_ALREADY_SENT."""
    p = await _payout(session, payout_id, lock=True)
    ref = body.reference.strip()
    if p.voided_at is not None:
        raise CustomHTTPException(409, message="That payout is void", error_code="PAYOUT_VOID")
    if p.status == "sent":
        await session.commit()
        if (p.reference or "") == ref:
            return (await _out(session, [p]))[0]
        raise CustomHTTPException(409, message=f"Already marked paid ({p.reference})", error_code="PAYOUT_ALREADY_SENT")
    if p.status != "due":
        raise CustomHTTPException(409, message=f"A {p.status} payout can't be marked paid; the next run pays it again",
                                  error_code="PAYOUT_NOT_DUE")
    paid_on = body.paid_on or _today()
    if paid_on > _today():
        raise CustomHTTPException(422, message="A payout can't be dated in the future", error_code="PAYOUT_IN_FUTURE")
    p.status, p.reference, p.paid_on = "sent", ref, paid_on
    p.note = (body.note or "").strip() or p.note
    p.sent_at, p.sent_by = datetime.now(timezone.utc), user.id
    await audit.record(
        session, actor=user, action="payout.sent", entity_type="club", entity_id=p.club_id,
        summary=f"Marked a payout of ₹{p.amount} paid ({ref})"[:255],
        details={"payout_id": p.id, "amount": str(p.amount), "reference": ref, "paid_on": paid_on.isoformat()}, request=request,
    )
    # Batch 18: the club is emailed (a job after the commit).
    await payout_notice.enqueue(session, p.id)
    await session.commit()
    return (await _out(session, [p]))[0]


@admin_router.post("/{payout_id}/failed", summary="Mark a payout failed or returned: its money goes back on the club's balance (money)")
async def mark_failed(payout_id: int, body: FailedIn, session: SessionDep, user: MoneyAuth, request: Request) -> dict:
    """due → failed; sent → failed or returned. The amount is posted back to
    the club's balance once (payout_back), so the next run pays it again.
    The same outcome again answers as before."""
    p = await _payout(session, payout_id, lock=True)
    if p.voided_at is not None:
        raise CustomHTTPException(409, message="That payout is void", error_code="PAYOUT_VOID")
    if p.status == body.outcome:
        await session.commit()
        return (await _out(session, [p]))[0]
    if p.status not in ("due", "sent") or (body.outcome == "returned" and p.status != "sent"):
        raise CustomHTTPException(409, message=f"A {p.status} payout can't be marked {body.outcome}", error_code="PAYOUT_STATE")
    before = p.status
    p.status, p.failure_reason = body.outcome, body.reason.strip()
    p.failed_at, p.failed_by = datetime.now(timezone.utc), user.id
    await service.post(session, [service.payout_back_entry(p, at=p.failed_at, note=p.failure_reason)])
    await audit.record(
        session, actor=user, action=f"payout.{body.outcome}", entity_type="club", entity_id=p.club_id,
        summary=f"Payout of ₹{p.amount} {body.outcome}: {p.failure_reason}"[:255],
        details={"payout_id": p.id, "amount": str(p.amount), "from": before, "reason": p.failure_reason}, request=request,
    )
    await session.commit()
    return (await _out(session, [p]))[0]


# ─── Admin: MS1 balance lines ────────────────────────────────────────────


async def _entries(session, club_id: int, *, limit: int, after: Optional[str], kind: Optional[str], payout_id: Optional[int] = None) -> dict:
    q = (
        select(E, O.entry_id.isnot(None).label("open"), Events.name)
        .outerjoin(O, O.entry_id == E.id).outerjoin(Events, Events.id == E.event_id)
        .where(E.club_id == club_id).execution_options(include_deleted=True)
    )
    if kind:
        q = q.where(E.kind == kind)
    if after:
        start = cursors.decode(after, "balance-entries", ["int"])
        q = q.where(E.id < start[0])
    got = (await session.execute(q.order_by(E.id.desc()).limit(limit + 1))).all()
    rows, more = got[:limit], len(got) > limit
    return {
        "items": [{
            "id": e.id, "kind": e.kind, "amount_paise": int(e.amount_paise), "amount": service.rupees(e.amount_paise),
            "event": {"id": e.event_id, "name": name} if e.event_id else None, "payout_id": e.payout_id,
            "razorpay_payment_id": e.razorpay_payment_id, "occurred_at": service._aware(e.occurred_at).isoformat(),
            "in_payout": not is_open, "note": e.note,
        } for e, is_open, name in rows],
        "next": cursors.encode("balance-entries", [rows[-1][0].id]) if more and rows else None,
        "limit": limit,
    }


@admin_router.get("/clubs/{club_id}/balance", summary="A club's balance: held, available, owed, paid out, next payout, and its lines (admin, MS1)")
async def club_balance(
    club_id: int, session: SessionDep, user: AdminAuth,
    kind: Optional[str] = Query(None, description="One of sale, fee, fee_adjust, refund, chargeback, payout, payout_back"),
    limit: int = Query(50, ge=1, le=200), after: Optional[str] = Query(None, max_length=200),
) -> dict:
    if kind and kind not in KINDS:
        raise CustomHTTPException(422, message="Unknown kind")
    club = await session.scalar(select(Clubs).where(Clubs.id == club_id).execution_options(include_deleted=True))
    if club is None:
        raise CustomHTTPException(404, message="No such club", error_code="CLUB_NOT_FOUND")
    from app.api.payment_gateways import service as gateways

    return {
        "club": {"id": club.id, "name": club.name, "slug": club.slug},
        "payments_to": await gateways.payments_to(session, club_id),
        "balance": service.figures_out(await service.figures(session, club_id)),
        "next_payout": await service.next_payout(session, club_id),
        "lines": await _entries(session, club_id, limit=limit, after=after, kind=kind),
    }


# ─── The club's own Payouts section ──────────────────────────────────────


async def _my_club(session, user) -> Clubs:
    club = await session.scalar(select(Clubs).where(Clubs.user_id == user.id, Clubs.is_deleted == False))  # noqa: E712
    if club is None:
        raise CustomHTTPException(404, message="No club for this account")
    return club


@club_router.get("/clubs/finance/payouts", summary="The club's payouts from MyOtherApp: balance, next payout, history")
async def my_payouts(
    session: SessionDep, user: ClubAuth,
    limit: int = Query(20, ge=1, le=100), after: Optional[str] = Query(None, max_length=300),
) -> dict:
    """`payments_to`: "platform" (MyOtherApp's Razorpay takes the club's
    sales and pays the club out) or "club" (its own Razorpay; nothing is
    owed for those sales). History is every payout, newest first, keyset."""
    from app.api.payment_gateways import service as gateways

    club = await _my_club(session, user)
    rows, nxt = await _page(session, select(ClubPayouts).where(ClubPayouts.club_id == club.id), limit, after, "my-payouts")
    items = await _out(session, rows, with_club=False)
    for item in items:
        # Who at MyOtherApp did it is not the club's business.
        item.pop("created_by"), item.pop("sent_by"), item.pop("failed_by"), item.pop("club")
    return {
        "payments_to": await gateways.payments_to(session, club.id),
        "balance": service.figures_out(await service.figures(session, club.id)),
        "next_payout": await service.next_payout(session, club.id),
        "hold_days": service.hold_days(),
        "items": items, "next": nxt, "limit": limit,
    }


@club_router.get("/clubs/finance/payouts/{payout_id}", summary="One payout to the club: per event, and what carried forward")
async def my_payout(payout_id: int, session: SessionDep, user: ClubAuth) -> dict:
    club = await _my_club(session, user)
    p = await session.scalar(select(ClubPayouts).where(ClubPayouts.id == payout_id, ClubPayouts.club_id == club.id))
    if p is None:
        raise CustomHTTPException(404, message="No such payout", error_code="PAYOUT_NOT_FOUND")
    out = (await _out(session, [p], with_club=False))[0]
    for k in ("created_by", "sent_by", "failed_by", "club"):
        out.pop(k)
    return {"payout": out, **await service.payout_lines(session, payout_id)}
