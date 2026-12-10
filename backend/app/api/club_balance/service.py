"""A club's balance with MyOtherApp, and the payout run (batch 7).

Owner decision of 8 Dec: a club without its own Razorpay keys sells through
the platform's Razorpay, and MyOtherApp pays it out, per event, once the
event ended `payout_hold_days` (7) ago. Refunds made after a payout come off
the next one; a negative balance carries forward. Money a club's own
Razorpay took is the club's already and never enters here (decided per
payment, by the order's `payment_gateway_id`, as app.api.admin_ops.payouts).

What moves a club's balance (models.KINDS), in integer paise:

    sale         + a payment captured on the platform's account for the club's
                   event (ticket and store picks on it)
    fee          - Razorpay's fee on it: read (payment_fees) or estimated at
                   payouts.ESTIMATED_FEE_RATE, as the payout statement does
    fee_adjust   +/- the read fee less the estimate, once "Fetch fees" reads it
    refund       - money given back: a club's refund, an admin's, or the rest
                   of a payment refunded in full (Razorpay's dashboard, the sweep)
    chargeback   - a dispute the platform lost
    payout       - a payout: made by the run (taken at once) or recorded by hand
    payout_back  + a payout that failed, came back or was voided

    commission   - MyOtherApp's commission (batch 8): the rate stamped on the
                   order (`payment_orders.commission_bps`, the club's plan's
                   rate when the order was made; null = none) on the sale less
                   Razorpay's fee as posted with it. Not given back on a refund,
                   and not recomputed when a read fee replaces an estimate.

Razorpay's fee comes off the club's payout (owner, 8 Dec): the `fee` line.

How entries get here: `sync` walks each source table from a watermark (kept
in scheduled_runs `club_balance.sync`, re-reading LOOKBACK behind it so a
transaction that committed late is still seen) and posts what is missing.
Every entry has a unique key, so walking a row twice posts nothing. Payouts
and their reversals are posted where they happen, and the sync posts them too.

The run (`run_if_due`): once a day after RUN_HOUR India time, under the
runtime switch `payout_runs`. For each club whose released open entries sum
above zero, in one transaction: a `club_payouts` row (status due, origin
run, one per club and day), its payout entry, the items it took, and their
open rows deleted. A club at zero or below gets nothing; its entries stay
open and carry forward. No money moves: an admin pays the club and marks the
payout sent with the bank reference, or failed / returned (its money comes
back to the balance and the next run pays it again).
"""
from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import date, datetime, time as dtime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from typing import Optional

from sqlalchemy import and_, case, func, literal_column, or_, select, text, tuple_
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.api.admin_ops.models import ClubPayouts, PaymentDisputes, PaymentFees, PaymentRefunds
from app.api.club_balance.models import (
    CHARGEBACK,
    COMMISSION,
    FEE,
    FEE_ADJUST,
    PAYOUT,
    PAYOUT_BACK,
    REFUND,
    SALE,
    ClubBalanceEntries as E,
    ClubBalanceNegative as Neg,
    ClubBalanceOpen as O,
    ClubPayoutItems as Items,
)
from app.api.events.models import EventRegistrationsLink as Reg, Events
from app.api.payments.models import PaymentLogs, PaymentOrders, PaymentStatus
from app.core import money
from app.db import lock_keys

logger = logging.getLogger(__name__)

IST = timezone(timedelta(hours=5, minutes=30))
#: The run's hour, India time.
RUN_HOUR = 6
SYNC_JOB = "club_balance.sync"
RUN_JOB = "club_balance.run"
#: Rows each step of a sync reads at a time, and batches a pass reads at most.
BATCH = 1000
MAX_BATCHES = 20
#: How far behind its watermark a step reads again (a late commit).
LOOKBACK = timedelta(minutes=15)
LOOP_SECONDS = 300
TAKEN = (PaymentStatus.captured, PaymentStatus.refunded, PaymentStatus.disputed)
SYNC_LOCK = lock_keys.CLUB_BALANCE_SYNC
RUN_LOCK = lock_keys.PAYOUT_RUN
#: A club negative this long is flagged in admin Needs you (owner, 8 Dec).
NEGATIVE_FLAG_DAYS = 30


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(at: Optional[datetime]) -> Optional[datetime]:
    if at is None:
        return None
    return at if at.tzinfo else at.replace(tzinfo=timezone.utc)


def paise(value) -> int:
    return money.to_paise(value)


def rupees(p) -> float:
    return float(money.from_paise(int(p or 0)))


def estimated_fee(gross_paise: int) -> int:
    from app.api.admin_ops.payouts import ESTIMATED_FEE_RATE

    return int((Decimal(gross_paise) * ESTIMATED_FEE_RATE).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def commission_of(gross_paise: int, fee_paise: int, bps: Optional[int]) -> int:
    """The commission on a sale: `bps` of what is left after Razorpay's fee,
    rounded half up to the paisa. Never below zero."""
    if not bps:
        return 0
    base = max(int(gross_paise) - int(fee_paise), 0)
    return int((Decimal(base) * Decimal(int(bps)) / Decimal(10000)).quantize(Decimal(1), rounding=ROUND_HALF_UP))


async def commission_rate(session, club_id: int) -> int:
    """The club's plan's commission now, in basis points (0 with no plan)."""
    from app.api.subscriptions import service as subs

    plan = (await subs.resolve_entitlements(session, club_id)).plan
    return int(getattr(plan, "commission_bps", 0) or 0)


def hold_days() -> int:
    from app.api.admin_ops import runtime

    return int(runtime.switch("payout_hold_days"))


def runs_on() -> bool:
    from app.api.admin_ops import runtime

    return bool(runtime.switch("payout_runs"))


def release_of(hold: Optional[int] = None):
    """SQL: when an event's money may be paid out (its end, plus the hold)."""
    hold = hold_days() if hold is None else hold
    return (
        Events.event_datetime
        + Events.duration * literal_column("INTERVAL '1 hour'")
        + func.make_interval(0, 0, 0, hold)
    )


def event_release(event: Events, hold: Optional[int] = None) -> datetime:
    hold = hold_days() if hold is None else hold
    start = _aware(event.event_datetime)
    return start + timedelta(hours=float(event.duration or 0)) + timedelta(days=hold)


def _released(now: datetime, hold: Optional[int] = None):
    """SQL over club_balance_open outer-joined to events: may be paid out now."""
    return and_(O.not_before <= now, or_(O.event_id.is_(None), Events.id.is_(None), release_of(hold) <= now))


# ─── Posting ─────────────────────────────────────────────────────────────


#: Every column a posting may leave out (a multi-row insert needs the same keys in each).
_BLANK = {"event_id": None, "payout_id": None, "payment_log_id": None, "razorpay_payment_id": None, "note": None, "not_before": None}


async def post(session, rows: list[dict], *, open_: bool = True) -> list[int]:
    """Inserts entries; a key already there is skipped. Each new entry is put
    on the open list unless `open_` is False. Returns the new ids."""
    if not rows:
        return []
    rows = [{**_BLANK, **r} for r in rows]
    for r in rows:
        r["not_before"] = r["not_before"] or r["occurred_at"]
    stmt = (
        pg_insert(E.__table__).values(rows).on_conflict_do_nothing(index_elements=["entry_key"])
        .returning(E.id, E.club_id, E.event_id, E.amount_paise, E.not_before)
    )
    got = (await session.execute(stmt)).all()
    if open_ and got:
        await session.execute(pg_insert(O.__table__).values([
            {"entry_id": g.id, "club_id": g.club_id, "event_id": g.event_id, "amount_paise": g.amount_paise, "not_before": g.not_before}
            for g in got
        ]).on_conflict_do_nothing(index_elements=["entry_id"]))
    return [g.id for g in got]


def _event_of_order():
    """The event an order paid for: its registration's (deleted ones too),
    one index lookup per order on ix_registrations_payment_receipt -- not the
    whole table grouped, as the payout statement's read does."""
    return (
        select(func.min(Reg.event_id)).where(Reg.payment_receipt == PaymentOrders.receipt)
        .correlate(PaymentOrders).scalar_subquery()
    )


def _platform_payments():
    """Payments on the platform's account for a club's event."""
    return (
        select(
            PaymentLogs.id.label("log_id"), PaymentLogs.razorpay_payment_id.label("pid"), PaymentLogs.status.label("status"),
            PaymentLogs.amount.label("amount"), PaymentLogs.created_at.label("paid_at"), PaymentLogs.updated_at.label("updated_at"),
            Events.id.label("event_id"), Events.club_id.label("club_id"),
            PaymentOrders.commission_bps.label("commission_bps"),
        )
        .join(PaymentOrders, PaymentOrders.id == PaymentLogs.order_id)
        .join(Events, Events.id == _event_of_order())
        .where(PaymentOrders.payment_gateway_id.is_(None), Events.club_id.isnot(None))
        .execution_options(include_deleted=True)
    )


async def _partials(session, log_ids: list) -> dict:
    """Parts given back on each payment: the club's (succeeded) and an admin's."""
    from app.api.club_ops.models import SUCCEEDED, ClubRefunds

    if not log_ids:
        return {}
    out: dict = {}
    for log_id, total in (await session.execute(
        select(ClubRefunds.payment_log_id, func.sum(ClubRefunds.amount))
        .where(ClubRefunds.payment_log_id.in_(log_ids), ClubRefunds.status == SUCCEEDED).group_by(ClubRefunds.payment_log_id)
    )).all():
        out[log_id] = out.get(log_id, 0) + paise(total)
    for log_id, total in (await session.execute(
        select(PaymentRefunds.payment_log_id, func.sum(PaymentRefunds.amount))
        .where(PaymentRefunds.payment_log_id.in_(log_ids), PaymentRefunds.razorpay_refund_id.isnot(None))
        .group_by(PaymentRefunds.payment_log_id)
    )).all():
        out[log_id] = out.get(log_id, 0) + paise(total)
    return out


async def _post_payments(session, rows) -> int:
    """A sale, its fee and (refunded in full) the rest given back."""
    if not rows:
        return 0
    pids = [r.pid for r in rows]
    fees = dict((await session.execute(
        select(PaymentFees.razorpay_payment_id, PaymentFees.fee_paise).where(PaymentFees.razorpay_payment_id.in_(pids))
    )).all())
    parts = await _partials(session, [r.log_id for r in rows if r.status == PaymentStatus.refunded])
    out: list[dict] = []
    for r in rows:
        if r.status not in TAKEN:
            continue
        gross = paise(r.amount)
        paid_at = _aware(r.paid_at)
        base = {"club_id": r.club_id, "event_id": r.event_id, "payment_log_id": r.log_id, "razorpay_payment_id": r.pid,
                "source": "payment_logs", "source_id": str(r.log_id)}
        out.append({**base, "entry_key": f"sale:{r.log_id}", "kind": SALE, "amount_paise": gross, "occurred_at": paid_at})
        known = fees.get(r.pid)
        fee = int(known) if known is not None else estimated_fee(gross)
        if fee:
            out.append({**base, "entry_key": f"fee:{r.log_id}", "kind": FEE, "amount_paise": -fee, "occurred_at": paid_at,
                        "note": None if known is not None else "estimated"})
        cut = commission_of(gross, fee, r.commission_bps)
        if cut:
            out.append({**base, "entry_key": f"commission:{r.log_id}", "kind": COMMISSION, "amount_paise": -cut,
                        "occurred_at": paid_at, "note": f"{int(r.commission_bps)} bps"})
        if r.status == PaymentStatus.refunded:
            rest = gross - parts.get(r.log_id, 0)
            if rest > 0:
                at = _aware(r.updated_at) or paid_at
                out.append({**base, "entry_key": f"refund:rest:{r.log_id}", "kind": REFUND, "amount_paise": -rest, "occurred_at": at})
    return len(await post(session, out))


def _admin_refunds_query():
    """An admin's refunds that Razorpay took, of payments on the platform's account for a club's event."""
    return (
        select(PaymentRefunds.id, PaymentRefunds.amount, PaymentRefunds.created_at, PaymentRefunds.payment_log_id,
               PaymentRefunds.razorpay_payment_id, Events.id.label("event_id"), Events.club_id,
               PaymentRefunds.created_at.label("wm_at"), PaymentRefunds.id.label("wm_id"))
        .join(PaymentLogs, PaymentLogs.id == PaymentRefunds.payment_log_id)
        .join(PaymentOrders, PaymentOrders.id == PaymentLogs.order_id)
        .join(Events, Events.id == _event_of_order())
        .where(PaymentRefunds.razorpay_refund_id.isnot(None), PaymentOrders.payment_gateway_id.is_(None), Events.club_id.isnot(None))
        .execution_options(include_deleted=True)
    )


async def _post_admin_refunds(session, rows) -> int:
    return len(await post(session, [{
        "entry_key": f"refund:admin:{r.id}", "kind": REFUND, "amount_paise": -paise(r.amount), "club_id": r.club_id,
        "event_id": r.event_id, "payment_log_id": r.payment_log_id, "razorpay_payment_id": r.razorpay_payment_id,
        "source": "payment_refunds", "source_id": str(r.id), "occurred_at": _aware(r.created_at),
    } for r in rows if paise(r.amount) > 0]))


async def post_payment_now(session, log_id) -> int:
    """Batch 9: an admin's refund comes off the club's balance at once, not
    at the next 5-minute sync. Posts what the sync would for this one
    payment (its sale, fee and commission if not yet there, the admin's
    refunds of it, and the rest when it is refunded in full), under the same
    keys, so the sync posting it again adds nothing. Platform payments only:
    a club's own-key payment matches nothing. The caller commits."""
    rows = (await session.execute(_platform_payments().where(PaymentLogs.id == log_id))).all()
    n = await _post_payments(session, rows)
    n += await _post_admin_refunds(session, (await session.execute(
        _admin_refunds_query().where(PaymentRefunds.payment_log_id == log_id))).all())
    return n


async def _walk(session, state: dict, key: str, query, at_col, id_col, id_kind: str, handle, now: datetime) -> int:
    """Reads `query` past the step's watermark in (at, id) order, BATCH rows
    at a time, and hands each batch to `handle`. Caught up, it reads again
    from LOOKBACK behind; behind, it walks on by keyset."""
    mark = state.get(key) or {}
    posted = 0
    for _ in range(MAX_BATCHES):
        q = query
        at = datetime.fromisoformat(mark["at"]) if mark.get("at") else None
        if at is not None and mark.get("caught_up", True):
            q = q.where(at_col >= at - LOOKBACK)
        elif at is not None:
            last = uuid.UUID(mark["id"]) if id_kind == "uuid" else int(mark["id"]) if id_kind == "int" else mark["id"]
            q = q.where(tuple_(at_col, id_col) > tuple_(at, last))
        rows = (await session.execute(q.order_by(at_col, id_col).limit(BATCH))).all()
        posted += await handle(rows)
        await session.commit()
        if len(rows) == BATCH:
            last_row = rows[-1]
            mark = {"at": _aware(last_row._mapping["wm_at"]).isoformat(), "id": str(last_row._mapping["wm_id"]), "caught_up": False}
            continue
        if rows:
            newest = max(_aware(r._mapping["wm_at"]) for r in rows)
            if at is None or newest > at:
                at = newest
        mark = {"at": at.isoformat() if at else None, "caught_up": True}
        break
    state[key] = mark
    return posted


async def sync(session, now: Optional[datetime] = None) -> dict:
    """Posts what each source has that the balance has not. Safe to run
    twice, or on two workers: every entry is keyed."""
    from app.api.club_ops.models import SUCCEEDED, ClubRefunds
    from app.api.models import ScheduledRuns

    now = now or _now()
    row = await session.scalar(select(ScheduledRuns).where(ScheduledRuns.name == SYNC_JOB))
    state = dict((row.result or {}) if row is not None else {})
    await session.commit()
    done: dict = {}

    # Payments: sales, fees, and refunds in full.
    pq = _platform_payments().add_columns(PaymentLogs.updated_at.label("wm_at"), PaymentLogs.id.label("wm_id"))
    done["payments"] = await _walk(session, state, "payments", pq, PaymentLogs.updated_at, PaymentLogs.id, "uuid",
                                   lambda rows: _post_payments(session, rows), now)

    # A club's refunds that went through.
    crq = (
        select(ClubRefunds.id, ClubRefunds.amount, ClubRefunds.processed_at, ClubRefunds.payment_log_id, PaymentLogs.razorpay_payment_id,
               Events.id.label("event_id"), Events.club_id, ClubRefunds.processed_at.label("wm_at"), ClubRefunds.id.label("wm_id"))
        .join(PaymentLogs, PaymentLogs.id == ClubRefunds.payment_log_id)
        .join(PaymentOrders, PaymentOrders.id == PaymentLogs.order_id)
        .join(Events, Events.id == ClubRefunds.event_id)
        .where(ClubRefunds.status == SUCCEEDED, ClubRefunds.processed_at.isnot(None), PaymentOrders.payment_gateway_id.is_(None),
               Events.club_id.isnot(None))
        .execution_options(include_deleted=True)
    )

    async def club_refunds(rows):
        return len(await post(session, [{
            "entry_key": f"refund:club:{r.id}", "kind": REFUND, "amount_paise": -paise(r.amount), "club_id": r.club_id,
            "event_id": r.event_id, "payment_log_id": r.payment_log_id, "razorpay_payment_id": r.razorpay_payment_id,
            "source": "club_refunds", "source_id": str(r.id), "occurred_at": _aware(r.processed_at),
        } for r in rows if paise(r.amount) > 0]))

    done["club_refunds"] = await _walk(session, state, "club_refunds", crq, ClubRefunds.processed_at, ClubRefunds.id, "uuid",
                                       club_refunds, now)

    # An admin's refunds (in part, and since batch 9 the rest in full too).
    async def admin_refunds(rows):
        return await _post_admin_refunds(session, rows)

    arq = _admin_refunds_query()
    done["admin_refunds"] = await _walk(session, state, "admin_refunds", arq, PaymentRefunds.created_at, PaymentRefunds.id, "int",
                                        admin_refunds, now)

    # Chargebacks lost.
    dq = (
        select(PaymentDisputes.id, PaymentDisputes.amount_paise, PaymentDisputes.closed_at, PaymentDisputes.updated_at,
               PaymentLogs.id.label("log_id"), PaymentLogs.razorpay_payment_id, Events.id.label("event_id"), Events.club_id,
               PaymentDisputes.updated_at.label("wm_at"), PaymentDisputes.id.label("wm_id"))
        .join(PaymentLogs, PaymentLogs.razorpay_payment_id == PaymentDisputes.razorpay_payment_id)
        .join(PaymentOrders, PaymentOrders.id == PaymentLogs.order_id)
        .join(Events, Events.id == _event_of_order())
        .where(PaymentDisputes.status == "lost", PaymentOrders.payment_gateway_id.is_(None), Events.club_id.isnot(None))
        .execution_options(include_deleted=True)
    )

    async def disputes(rows):
        return len(await post(session, [{
            "entry_key": f"chargeback:{r.id}", "kind": CHARGEBACK, "amount_paise": -int(r.amount_paise), "club_id": r.club_id,
            "event_id": r.event_id, "payment_log_id": r.log_id, "razorpay_payment_id": r.razorpay_payment_id,
            "source": "payment_disputes", "source_id": str(r.id), "occurred_at": _aware(r.closed_at or r.updated_at),
        } for r in rows if int(r.amount_paise or 0) > 0]))

    done["chargebacks"] = await _walk(session, state, "chargebacks", dq, PaymentDisputes.updated_at, PaymentDisputes.id, "int",
                                      disputes, now)

    # Razorpay's fee read after an estimate was posted.
    fq = (
        select(PaymentFees.razorpay_payment_id, PaymentFees.fee_paise, E.amount_paise.label("posted"), E.club_id, E.event_id,
               E.payment_log_id, PaymentFees.fetched_at.label("wm_at"), PaymentFees.razorpay_payment_id.label("wm_id"))
        .join(E, and_(E.razorpay_payment_id == PaymentFees.razorpay_payment_id, E.kind == FEE, E.note == "estimated"))
    )

    async def fee_reads(rows):
        return len(await post(session, [{
            "entry_key": f"fee_adjust:{r.payment_log_id}", "kind": FEE_ADJUST, "amount_paise": -int(r.fee_paise) - int(r.posted),
            "club_id": r.club_id, "event_id": r.event_id, "payment_log_id": r.payment_log_id,
            "razorpay_payment_id": r.razorpay_payment_id, "source": "payment_fees", "source_id": r.razorpay_payment_id,
            "occurred_at": now, "note": "Razorpay's fee read",
        } for r in rows if -int(r.fee_paise) != int(r.posted)]))

    done["fees"] = await _walk(session, state, "fees", fq, PaymentFees.fetched_at, PaymentFees.razorpay_payment_id, "str",
                               fee_reads, now)

    # Payouts recorded by hand, and every payout voided, failed or returned.
    done["payouts"] = await _sync_payouts(session)

    done["negative"] = await mark_negative(session, now)

    stmt = pg_insert(ScheduledRuns.__table__).values(name=SYNC_JOB, started_at=now, finished_at=_now(), result=state)
    await session.execute(stmt.on_conflict_do_update(index_elements=["name"], set_={"started_at": now, "finished_at": _now(), "result": state}))
    await session.commit()
    return done


async def mark_negative(session, now: Optional[datetime] = None) -> int:
    """Keeps club_balance_negative: every club whose released open entries
    sum below zero, with the day it first went below (kept while it stays
    there) and the amount now. Open entries are the unpaid ones, a short
    list; the clubs negative are a handful. Returns how many are negative."""
    now = now or _now()
    hold = hold_days()
    rows = (await session.execute(
        select(O.club_id, func.sum(O.amount_paise)).outerjoin(Events, Events.id == O.event_id).where(_released(now, hold))
        .group_by(O.club_id).having(func.sum(O.amount_paise) < 0).execution_options(include_deleted=True)
    )).all()
    negative = {c: int(a) for c, a in rows}
    if negative:
        stmt = pg_insert(Neg.__table__).values([
            {"club_id": c, "since": now, "amount_paise": a, "checked_at": now} for c, a in negative.items()
        ])
        await session.execute(stmt.on_conflict_do_update(
            index_elements=["club_id"], set_={"amount_paise": stmt.excluded.amount_paise, "checked_at": now}))
        await session.execute(Neg.__table__.delete().where(Neg.club_id.notin_(list(negative))))
    else:
        await session.execute(Neg.__table__.delete())
    await session.commit()
    return len(negative)


def payout_entry(p: ClubPayouts, *, at: Optional[datetime] = None) -> dict:
    at = at or _aware(p.created_at) or _now()
    return {"entry_key": f"payout:{p.id}", "kind": PAYOUT, "amount_paise": -paise(p.amount), "club_id": p.club_id,
            "payout_id": p.id, "source": "club_payouts", "source_id": str(p.id), "occurred_at": at}


def payout_back_entry(p: ClubPayouts, *, at: Optional[datetime] = None, note: Optional[str] = None) -> dict:
    at = at or _now()
    return {"entry_key": f"payout_back:{p.id}", "kind": PAYOUT_BACK, "amount_paise": paise(p.amount), "club_id": p.club_id,
            "payout_id": p.id, "source": "club_payouts", "source_id": str(p.id), "occurred_at": at, "note": (note or "")[:200] or None}


async def _sync_payouts(session) -> int:
    """Hand-recorded payouts not posted yet, and reversals not posted yet
    (payouts are few: read whole, anti-joined on their keys)."""
    n = 0
    manual = (await session.scalars(
        select(ClubPayouts).where(ClubPayouts.origin == "manual")
        .where(~select(E.id).where(E.entry_key == func.concat("payout:", ClubPayouts.id)).exists())
    )).all()
    for p in manual:
        paid = p.paid_on or (_aware(p.created_at) or _now()).astimezone(IST).date()
        n += len(await post(session, [payout_entry(p, at=datetime.combine(paid, dtime(12), IST))]))
    gone = (await session.scalars(
        select(ClubPayouts).where(or_(ClubPayouts.voided_at.isnot(None), ClubPayouts.status.in_(("failed", "returned"))))
        .where(~select(E.id).where(E.entry_key == func.concat("payout_back:", ClubPayouts.id)).exists())
    )).all()
    for p in gone:
        # A run's payout never posted (made before this code ran) has nothing to undo.
        if p.origin == "run" and not await session.scalar(select(E.id).where(E.entry_key == f"payout:{p.id}")):
            continue
        n += len(await post(session, [payout_back_entry(p, at=_aware(p.voided_at or p.failed_at) or _now(),
                                                        note=p.void_reason or p.failure_reason)]))
    await session.commit()
    return n


# ─── The run ─────────────────────────────────────────────────────────────


def run_day(now: datetime) -> date:
    return now.astimezone(IST).date()


async def _last_run_day(session) -> Optional[date]:
    from app.api.models import ScheduledRuns

    started = await session.scalar(select(ScheduledRuns.started_at).where(ScheduledRuns.name == RUN_JOB))
    return _aware(started).astimezone(IST).date() if started else None


async def next_run_at(session, now: Optional[datetime] = None) -> Optional[datetime]:
    """When the next run makes payouts: today at RUN_HOUR unless it has run
    today, else tomorrow's. None while runs are off."""
    if not runs_on():
        return None
    now = now or _now()
    today = run_day(now)
    last = await _last_run_day(session)
    day = today if last is None or last < today else today + timedelta(days=1)
    return datetime.combine(day, dtime(RUN_HOUR), IST)


def first_run_after(at: datetime) -> date:
    local = at.astimezone(IST)
    return local.date() if local.time() <= dtime(RUN_HOUR) else local.date() + timedelta(days=1)


async def run(session, now: Optional[datetime] = None, *, actor=None, request=None) -> dict:
    """One payout per club with a positive balance to pay now. Each club in
    its own transaction; a club already paid by today's run is skipped."""
    from app.api.audit import service as audit

    now = now or _now()
    hold = hold_days()
    day = run_day(now)
    clubs = [c for c, in (await session.execute(
        select(O.club_id).outerjoin(Events, Events.id == O.event_id).where(_released(now, hold))
        .group_by(O.club_id).having(func.sum(O.amount_paise) > 0).execution_options(include_deleted=True)
    )).all()]
    await session.commit()
    made, total = [], 0
    for club_id in clubs:
        try:
            rows = (await session.execute(
                select(O.entry_id, O.amount_paise).outerjoin(Events, Events.id == O.event_id)
                .where(O.club_id == club_id, _released(now, hold)).with_for_update(of=O)
                .execution_options(include_deleted=True)
            )).all()
            amount = sum(int(r.amount_paise) for r in rows)
            if amount <= 0:
                await session.commit()
                continue
            ins = (
                pg_insert(ClubPayouts.__table__)
                .values(club_id=club_id, amount=money.from_paise(amount), status="due", origin="run", run_on=day, created_at=now)
                .on_conflict_do_nothing(index_elements=["club_id", "run_on"], index_where=text("origin = 'run'"))
                .returning(ClubPayouts.id)
            )
            payout_id = await session.scalar(ins)
            if payout_id is None:
                await session.commit()
                continue
            p = await session.get(ClubPayouts, payout_id)
            mine = await post(session, [payout_entry(p, at=now)], open_=False)
            ids = [r.entry_id for r in rows] + mine
            await session.execute(pg_insert(Items.__table__).values([{"entry_id": i, "payout_id": payout_id} for i in ids]))
            await session.execute(O.__table__.delete().where(O.entry_id.in_([r.entry_id for r in rows])))
            await audit.record(
                session, actor=actor, action="payout.run", entity_type="club", entity_id=club_id,
                summary=f"Payout run: ₹{money.from_paise(amount)} due to club {club_id}",
                details={"payout_id": payout_id, "amount_paise": amount, "entries": len(rows), "run_on": day.isoformat()},
                request=request,
            )
            await session.commit()
            made.append(payout_id)
            total += amount
        except Exception:  # noqa: BLE001 - one club failing leaves the others
            logger.exception("payout run: club %s failed", club_id)
            await session.rollback()
    return {"payouts": len(made), "amount_paise": total, "ids": made, "run_on": day.isoformat()}


async def run_if_due(session, now: Optional[datetime] = None) -> Optional[dict]:
    """The day's run, once, after RUN_HOUR India time, on one worker."""
    from app.api.models import ScheduledRuns

    now = now or _now()
    if not runs_on() or now.astimezone(IST).time() < dtime(RUN_HOUR):
        return None
    if not await session.scalar(text("SELECT pg_try_advisory_xact_lock(:k)"), {"k": RUN_LOCK}):
        await session.commit()
        return None
    last = await _last_run_day(session)
    if last is not None and last >= run_day(now):
        await session.commit()
        return None
    stmt = pg_insert(ScheduledRuns.__table__).values(name=RUN_JOB, started_at=now, finished_at=None)
    await session.execute(stmt.on_conflict_do_update(index_elements=["name"], set_={"started_at": now, "finished_at": None}))
    await session.commit()
    done = await run(session, now)  # the pass synced just before (pass_once)
    stmt = pg_insert(ScheduledRuns.__table__).values(name=RUN_JOB, started_at=now, finished_at=_now(), result=done)
    await session.execute(stmt.on_conflict_do_update(index_elements=["name"], set_={"finished_at": _now(), "result": done}))
    await session.commit()
    return done


async def pass_once(session, now: Optional[datetime] = None) -> Optional[dict]:
    """The sync, then the day's run if due, unless another worker holds the
    lock (on a connection of its own: the session's goes back to the pool
    at every commit)."""
    from sqlalchemy.ext.asyncio import AsyncEngine

    bind = session.bind
    if isinstance(bind, AsyncEngine):
        async with bind.connect() as lock_conn:
            return await _locked(lock_conn, session, now)
    return await _locked(bind, session, now)


async def _locked(conn, session, now) -> Optional[dict]:
    if not await conn.scalar(text(f"SELECT pg_try_advisory_lock({SYNC_LOCK})")):
        return None
    try:
        return {"sync": await sync(session, now), "run": await run_if_due(session, now)}
    finally:
        await conn.scalar(text(f"SELECT pg_advisory_unlock({SYNC_LOCK})"))


async def loop(interval: int = LOOP_SECONDS) -> None:
    """Every five minutes on one process: the sync, then the day's run if due."""
    from app.api.deliveries import service as deliveries

    await asyncio.sleep(61)
    while True:
        try:
            async with deliveries.session_scope() as session:
                done = await pass_once(session)
                if done and done.get("run"):
                    logger.warning("payout run: %s", {k: v for k, v in done["run"].items() if k != "ids"})
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            logger.exception("club balance loop failed")
        await asyncio.sleep(interval)


# ─── Reading ─────────────────────────────────────────────────────────────


def _month_start(now: datetime) -> date:
    local = now.astimezone(IST)
    return date(local.year, local.month, 1)


async def figures(session, club_id: Optional[int] = None, now: Optional[datetime] = None) -> dict:
    """held (not paid out yet: events not past the hold), available (may be
    paid at the next run; below zero, carried forward), owed (payouts due,
    not sent) and paid out this month (sent, India month). In paise."""
    now = now or _now()
    hold = hold_days()
    released = _released(now, hold)
    q = select(
        func.coalesce(func.sum(case((released, O.amount_paise), else_=0)), 0),
        func.coalesce(func.sum(case((released, 0), else_=O.amount_paise)), 0),
    ).select_from(O).outerjoin(Events, Events.id == O.event_id).execution_options(include_deleted=True)
    if club_id is not None:
        q = q.where(O.club_id == club_id)
    available, held = (await session.execute(q)).one()
    live = ClubPayouts.voided_at.is_(None)
    oq = select(func.coalesce(func.sum(ClubPayouts.amount), 0), func.count(), func.count(func.distinct(ClubPayouts.club_id))).where(
        ClubPayouts.status == "due", live)
    sq = select(func.coalesce(func.sum(ClubPayouts.amount), 0), func.count()).where(
        ClubPayouts.status == "sent", live, ClubPayouts.paid_on >= _month_start(now))
    if club_id is not None:
        oq, sq = oq.where(ClubPayouts.club_id == club_id), sq.where(ClubPayouts.club_id == club_id)
    owed, owed_n, owed_clubs = (await session.execute(oq)).one()
    paid, paid_n = (await session.execute(sq)).one()
    return {
        "held_paise": int(held), "available_paise": int(available), "owed_paise": paise(owed),
        "paid_out_this_month_paise": paise(paid), "owed_payouts": int(owed_n), "owed_clubs": int(owed_clubs),
        "paid_out_this_month_payouts": int(paid_n),
    }


def figures_out(f: dict) -> dict:
    """The same in rupees, beside the paise."""
    out = dict(f)
    for k in ("held", "available", "owed", "paid_out_this_month"):
        out[k] = rupees(f[f"{k}_paise"])
    return out


async def next_payout(session, club_id: int, now: Optional[datetime] = None) -> Optional[dict]:
    """The club's next payout: the day and about how much (what is
    available, plus held money released by then). None when nothing
    positive is in sight, or runs are off."""
    now = now or _now()
    nxt = await next_run_at(session, now)
    if nxt is None:
        return None
    hold = hold_days()
    released = _released(now, hold)
    available = int(await session.scalar(
        select(func.coalesce(func.sum(O.amount_paise), 0)).select_from(O).outerjoin(Events, Events.id == O.event_id)
        .where(O.club_id == club_id, released).execution_options(include_deleted=True)
    ) or 0)
    if available > 0:
        return {"on": nxt.date().isoformat(), "amount_paise": available, "amount": rupees(available)}
    rel = func.greatest(O.not_before, func.coalesce(release_of(hold), O.not_before))
    groups = (await session.execute(
        select(rel.label("at"), func.sum(O.amount_paise)).select_from(O).outerjoin(Events, Events.id == O.event_id)
        .where(O.club_id == club_id, ~released).group_by(rel).order_by(rel).execution_options(include_deleted=True)
    )).all()
    running = available
    for at, amount in groups:
        running += int(amount)
        if running > 0:
            day = max(first_run_after(_aware(at)), nxt.date())
            return {"on": day.isoformat(), "amount_paise": running, "amount": rupees(running)}
    return None


async def payments_to(session, club_id: int) -> str:
    """"platform" or "club": where the club's new sales go."""
    from app.api.payment_gateways import service as gateways

    return await gateways.payments_to(session, club_id)


async def event_paid_out_line(session, event: Events, now: Optional[datetime] = None) -> dict:
    """For a refund preview: whether money given back on this event's
    platform payments comes off the club's next payout (the event is past
    its hold, so its money is paid or about to be), or off what is still
    held for it."""
    now = now or _now()
    released = event_release(event) <= now
    nxt = await next_payout(session, event.club_id, now) if event.club_id else None
    return {
        "event_released": released,
        "release_at": event_release(event).isoformat(),
        "from_next_payout": released,
        "next_payout_on": nxt["on"] if nxt else None,
        "line": "taken_from_next_payout" if released else "comes_off_this_event_payout",
    }


async def payout_lines(session, payout_id: int) -> dict:
    """What a run's payout took: per event its sales, fees, refunds and
    chargebacks; and what carried forward into it -- money from events an
    earlier payout had paid (refunds after the payout), payouts made by hand,
    payouts that came back, fee corrections."""
    p = await session.get(ClubPayouts, payout_id)
    rows = (await session.execute(
        select(E.event_id, E.kind, func.sum(E.amount_paise), func.count())
        .join(Items, Items.entry_id == E.id).where(Items.payout_id == payout_id, E.payout_id.is_distinct_from(payout_id))
        .group_by(E.event_id, E.kind)
    )).all()
    # Events an earlier payout already took a sale of.
    event_ids = {r[0] for r in rows if r[0] is not None}
    earlier: set = set()
    if event_ids:
        earlier = {e for e, in (await session.execute(
            select(E.event_id).join(Items, Items.entry_id == E.id)
            .where(E.event_id.in_(event_ids), E.kind == SALE, Items.payout_id < payout_id).distinct()
        )).all()}
    names = dict((await session.execute(
        select(Events.id, Events.name).where(Events.id.in_(event_ids)).execution_options(include_deleted=True)
    )).all()) if event_ids else {}
    events: dict = {}
    carried = {"refunds_after_payout_paise": 0, "payouts_by_hand_paise": 0, "payouts_back_paise": 0, "fee_corrections_paise": 0}
    for event_id, kind, amount, n in rows:
        amount = int(amount)
        if kind == PAYOUT:
            carried["payouts_by_hand_paise"] += amount
            continue
        if kind == PAYOUT_BACK:
            carried["payouts_back_paise"] += amount
            continue
        if kind == FEE_ADJUST:
            carried["fee_corrections_paise"] += amount
            continue
        if event_id in earlier:
            carried["refunds_after_payout_paise"] += amount
        line = events.setdefault(event_id, {"event": {"id": event_id, "name": names.get(event_id)}, "paid_before": event_id in earlier,
                                            "sales_paise": 0, "sales": 0, "fees_paise": 0, "commission_paise": 0, "refunds_paise": 0,
                                            "chargebacks_paise": 0})
        if kind == SALE:
            line["sales_paise"] += amount
            line["sales"] += int(n)
        elif kind == FEE:
            line["fees_paise"] += amount
        elif kind == COMMISSION:
            line["commission_paise"] += amount
        elif kind == REFUND:
            line["refunds_paise"] += amount
        elif kind == CHARGEBACK:
            line["chargebacks_paise"] += amount
    out_events = []
    for line in events.values():
        line["net_paise"] = (line["sales_paise"] + line["fees_paise"] + line["commission_paise"] + line["refunds_paise"]
                             + line["chargebacks_paise"])
        for k in ("sales", "fees", "commission", "refunds", "chargebacks", "net"):
            line[f"{k}_amount"] = rupees(line[f"{k}_paise"])
        out_events.append(line)
    out_events.sort(key=lambda x: (x["paid_before"], -(x["net_paise"])))
    carried_total = sum(carried.values())
    return {
        "payout_id": payout_id,
        "amount_paise": paise(p.amount) if p else 0,
        "events": out_events,
        "carried_forward": {**carried, "total_paise": carried_total, "total": rupees(carried_total)},
    }


def payout_out(p: ClubPayouts, names: Optional[dict] = None, clubs: Optional[dict] = None) -> dict:
    names = names or {}

    def iso(at):
        return None if at is None else (_aware(at).isoformat() if isinstance(at, datetime) else at.isoformat())

    def who(uid):
        return {"id": uid, "name": names.get(uid)} if uid else None

    club = (clubs or {}).get(p.club_id)
    return {
        "id": p.id, "club_id": p.club_id,
        "club": {"id": club.id, "name": club.name, "slug": club.slug} if club is not None else None,
        "amount": float(money.rupees(p.amount)), "amount_paise": paise(p.amount),
        "status": "void" if p.voided_at is not None else p.status, "origin": p.origin,
        "run_on": iso(p.run_on), "due_since": iso(p.created_at) if p.origin == "run" else None,
        "paid_on": iso(p.paid_on), "reference": p.reference, "note": p.note,
        "sent_at": iso(p.sent_at), "sent_by": who(p.sent_by),
        "failed_at": iso(p.failed_at), "failed_by": who(p.failed_by), "failure_reason": p.failure_reason,
        "voided_at": iso(p.voided_at), "void_reason": p.void_reason,
        "created_at": iso(p.created_at), "created_by": who(p.created_by),
        # Batch 18: "email" once the payout notice went (admin_ops/payout_notice.py).
        "notify": p.notify, "notified_at": iso(p.notified_at),
    }
