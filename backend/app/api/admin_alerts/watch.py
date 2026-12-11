"""Batch 20 group B: the alerts nothing else raises (admin NT1/NT2 kinds).

One loop, every five minutes on one process (a leader lock), checks three
things and tells the admins through `notify`. Each alert is said once per
thing, however many passes see it (`_said`: the same kind with the same key
in its data within the window), so the bell is never filled by repeats.

- `job_stuck`: a background job stuck (a lease that ran out, or due and not
  taken) for STUCK_ALERT_AFTER or more. Once per job (window a day). Data:
  job_id, name, stuck_minutes. Title "“Send certificate emails” has been
  stuck for 40 minutes"; body the job's context ("DevFest Kochi · 1,204
  people"), as the S3 page names it.
- `webhook_failing`: a club's or a partner's webhook endpoint, still on,
  failing for WEBHOOK_ALERT_AFTER or more (webhooks_out keeps failing_since
  and consecutive_failures). Once per failing run (key: endpoint and its
  failing_since; window 30 days). The three-day switch-off has its own
  alert (`webhook_endpoint_disabled`).
- `daily_takings`: yesterday's money (India day), sent once after 08:00
  IST: ticket and store payments captured, plan charges and credit packs,
  gross, then that day's refunds and the net (batch 22). Once per day (key:
  the day). Nothing taken and nothing refunded: nothing sent.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Optional

import sqlalchemy as sa
from sqlalchemy import func, select

from app.api.admin_alerts.models import AdminNotifications
from app.api.admin_alerts.service import notify
from app.db import lock_keys
from app.db.locks import singleton

logger = logging.getLogger(__name__)

IST = timezone(timedelta(hours=5, minutes=30))
WATCH_INTERVAL = 300
WATCH_LOCK = lock_keys.ADMIN_WATCH
STUCK_ALERT_AFTER = timedelta(minutes=30)
WEBHOOK_ALERT_AFTER = timedelta(hours=1)
TAKINGS_AFTER_HOUR = 8
#: At most this many of each per pass: a flood is one look at S3, not fifty alerts.
PER_PASS = 10


def _now() -> datetime:
    return datetime.now(timezone.utc)


async def _said(session, kind: str, key: str, value, within: timedelta, now: datetime) -> bool:
    """Whether this kind was raised about this thing within the window
    (ix_admin_notifications_dedupe narrows to the kind and the window)."""
    return bool(await session.scalar(select(AdminNotifications.id).where(
        AdminNotifications.kind == kind, AdminNotifications.created_at >= now - within,
        AdminNotifications.data[key].as_string() == str(value)).limit(1)))


def _minutes(delta: timedelta) -> str:
    m = max(1, int(delta.total_seconds() // 60))
    if m < 120:
        return f"{m} minute{'s' if m != 1 else ''}"
    return f"{m // 60} hours"


async def stuck_jobs(session, now: datetime) -> int:
    from app.api.admin_ops import job_labels
    from app.core import jobs

    J = jobs.Jobs
    since = func.coalesce(J.locked_until, J.run_at + sa.text("interval '10 minutes'"))
    rows = list((await session.scalars(select(J).where(
        J.finished_at.is_(None), J.dead == False,  # noqa: E712
        sa.or_(sa.and_(J.locked_until.isnot(None), J.locked_until <= now - STUCK_ALERT_AFTER),
               sa.and_(J.locked_until.is_(None), J.run_at <= now - STUCK_ALERT_AFTER - timedelta(minutes=10))),
    ).order_by(since).limit(PER_PASS))).all())
    contexts = await job_labels.contexts(session, rows) if rows else {}
    told = 0
    for row in rows:
        if await _said(session, "job_stuck", "job_id", row.id, timedelta(days=1), now):
            continue
        stuck_since = row.locked_until or (row.run_at + timedelta(minutes=10))
        if await notify(
            session, "job_stuck",
            title=f"“{job_labels.title(row.name)}” has been stuck for {_minutes(now - stuck_since)}",
            body=contexts.get(row.id) or job_labels.queue_label(row.name),
            data={"job_id": row.id, "name": row.name, "stuck_minutes": int((now - stuck_since).total_seconds() // 60)},
            dedupe=False,
        ):
            told += 1
    return told


async def failing_webhooks(session, now: datetime) -> int:
    from urllib.parse import urlsplit

    from app.api.webhooks_out.models import WebhookEndpoints as W

    rows = (await session.execute(select(W.id, W.club_id, W.url, W.failing_since, W.consecutive_failures).where(
        W.failing_since.isnot(None), W.failing_since <= now - WEBHOOK_ALERT_AFTER, W.enabled == True,  # noqa: E712
    ).order_by(W.failing_since).limit(PER_PASS))).all()
    told = 0
    for eid, club_id, url, since, failures in rows:
        key = f"{eid}@{since.isoformat()}"
        if await _said(session, "webhook_failing", "run", key, timedelta(days=30), now):
            continue
        host = urlsplit(url).hostname or url
        if await notify(
            session, "webhook_failing",
            title=f"Webhooks to {host} are failing",
            body=f"For {_minutes(now - since)}, {int(failures or 0)} in a row. It is turned off after three days.",
            club=club_id,
            data={"run": key, "endpoint_id": str(eid), "host": host, "failing_since": since.isoformat(),
                  "consecutive_failures": int(failures or 0)},
            dedupe=False,
        ):
            told += 1
    return told


def _rupees(paise: int) -> str:
    """₹1,23,450 (Indian grouping)."""
    whole = str(int(round(paise / 100)))
    head, tail = whole[:-3], whole[-3:]
    groups = []
    while len(head) > 2:
        groups.insert(0, head[-2:])
        head = head[:-2]
    if head:
        groups.insert(0, head)
    return "₹" + ",".join(groups + [tail]) if groups else f"₹{tail}"


async def takings(session, day_start: datetime, day_end: datetime) -> dict:
    """{tickets_paise, tickets_count, plans_paise, plans_count, credits_paise,
    credits_count} for one India day: three range reads, each on its table's
    time index (ix_payment_logs_created, subscription_charges.charged_at,
    ix_message_credit_purchases_paid)."""
    from app.api.message_quota.models import MessageCreditPurchases as P, PurchaseStatus
    from app.api.payments.models import PaymentLogs as L, PaymentStatus
    from app.api.subscriptions.ledger import MONEY
    from app.api.subscriptions.models import SubscriptionCharges as C

    t = (await session.execute(select(func.coalesce(func.sum(L.amount), 0), func.count()).where(
        L.created_at >= day_start, L.created_at < day_end, L.is_deleted == False,  # noqa: E712
        L.status.in_([PaymentStatus.captured, PaymentStatus.refunded, PaymentStatus.disputed])))).one()
    c = (await session.execute(select(func.coalesce(func.sum(C.amount_paise), 0), func.count()).where(
        C.charged_at >= day_start, C.charged_at < day_end, MONEY))).one()
    k = (await session.execute(select(func.coalesce(func.sum(P.amount_paise), 0), func.count()).where(
        P.paid_at >= day_start, P.paid_at < day_end, P.status.in_(PurchaseStatus.PAID_ONES)))).one()
    # Batch 22 (owner, 11 Dec): refunds made that day (ticket and store
    # refunds, payment_refunds on ix_payment_refunds_created). Plan and credit
    # refunds are kept on the payment they refund with no time of their own,
    # so they are not in a day's figure (RV1 shows them by the charge's month).
    from app.api.admin_ops.models import PaymentRefunds as R

    r = (await session.execute(select(func.coalesce(func.sum(R.amount), 0), func.count()).where(
        R.created_at >= day_start, R.created_at < day_end))).one()
    return {"tickets_paise": int(round(float(t[0]) * 100)), "tickets_count": int(t[1]),
            "plans_paise": int(c[0]), "plans_count": int(c[1]), "credits_paise": int(k[0]), "credits_count": int(k[1]),
            "refunds_paise": int(round(float(r[0]) * 100)), "refunds_count": int(r[1])}


async def daily_takings(session, now: datetime) -> bool:
    local = now.astimezone(IST)
    if local.hour < TAKINGS_AFTER_HOUR:
        return False
    today = datetime(local.year, local.month, local.day, tzinfo=IST)
    start, day = today - timedelta(days=1), (today - timedelta(days=1)).date().isoformat()
    if await _said(session, "daily_takings", "day", day, timedelta(days=2), now):
        return False
    got = await takings(session, start.astimezone(timezone.utc), today.astimezone(timezone.utc))
    total = got["tickets_paise"] + got["plans_paise"] + got["credits_paise"]
    count = got["tickets_count"] + got["plans_count"] + got["credits_count"]
    if count == 0 and got["refunds_count"] == 0:
        return False
    refunds = got["refunds_paise"]
    net = total - refunds
    parts = [f"{count} payment{'s' if count != 1 else ''}"]
    for label, key in (("tickets and store", "tickets"), ("plans", "plans"), ("credits", "credits")):
        if got[f"{key}_count"]:
            parts.append(f"{label} {_rupees(got[f'{key}_paise'])}")
    # Batch 22 (owner): gross, refunds and net.
    sign = "−" if net < 0 else ""
    parts.append(f"refunds {_rupees(refunds)} · net {sign}{_rupees(abs(net))}")
    return bool(await notify(
        session, "daily_takings",
        title=f"Yesterday's takings: {_rupees(total)}",
        body=" · ".join(parts),
        data={"day": day, "total_paise": total, "gross_paise": total, "net_paise": net, "count": count, **got},
        dedupe=False,
    ))


async def run(session, now: Optional[datetime] = None) -> Optional[dict]:
    async with singleton(session, WATCH_LOCK) as mine:
        if not mine:
            return None
        now = now or _now()
        done = {"job_stuck": await stuck_jobs(session, now), "webhook_failing": await failing_webhooks(session, now),
                "daily_takings": await daily_takings(session, now)}
        await session.commit()
        return done


async def watch_loop(interval: int = WATCH_INTERVAL) -> None:
    from app.api.deliveries import service as deliveries

    await asyncio.sleep(41)
    while True:
        try:
            async with deliveries.session_scope() as session:
                await run(session)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            logger.exception("admin alert watch failed")
        await asyncio.sleep(interval)
