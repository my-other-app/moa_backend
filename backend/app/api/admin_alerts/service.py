"""Telling the admins: a row for the bell, a mail, and a Discord post.

`notify` is the one call. It writes the row in the caller's transaction (so an
alert about a change that is rolled back never appears) and, once that
commits, mails ADMIN_ALERT_EMAILS and posts to ADMIN_ALERT_DISCORD_WEBHOOK in
the background. It never raises: an alert that cannot be written must not
fail the webhook or the request it describes.

Identical alerts -- the same kind about the same subscription (or, with none,
the same club) -- within ten minutes are one alert. Razorpay sends
`payment.failed` and `subscription.pending` for one failed charge, seconds
apart, and the admin needs to hear about it once. An alert about something
else names what it is about with `dedupe_on` (a reported comment: its type
and id), and the same kind about the same thing is one alert in the window.
"""
from __future__ import annotations

import logging
import threading
import time
import zlib
from collections import deque
from datetime import datetime, timedelta, timezone

import httpx
from sqlalchemy import func, select, text, update
from sqlalchemy.orm import joinedload

from app.api.admin_alerts.models import AdminNotifications
from app.config import settings
from app.core.after_commit import run_after_commit
from app.core.email import plain
from app.db import lock_keys

logger = logging.getLogger(__name__)

#: Every kind, and what it means. The admin app may group or colour by kind;
#: a new one is added here first.
KINDS: dict[str, str] = {
    "club_applied": "A club applied for an account",
    "subscription_trial_started": "A club's trial began",
    "subscription_activated": "A club's subscription was paid for the first time",
    "payment_received": "A renewal was paid",
    "payment_failed": "A charge failed",
    "subscription_past_due": "A subscription fell past due",
    "grace_started": "Razorpay stopped retrying; the club's grace began",
    "grace_ending": "A club's grace ends within two days",
    "subscription_downgraded": "A grace ran out and the club moved to Free",
    "subscription_paused": "A subscription was paused",
    "subscription_resumed": "A subscription was resumed",
    "subscription_cancelled": "A subscription was cancelled or completed",
    "plan_assigned": "An admin changed a club's plan (data.complimentary: given for nothing)",
    "comp_ending": "A club's complimentary plan ends within seven days",
    "comp_ended": "A club's complimentary plan ended; it is on Free or its earlier plan",
    "free_trial_ended": "A club's free Pro trial ended (data.outcome: free, or chosen_plan when it picked a paid plan)",
    "enterprise_trial_ending": "A club's Enterprise trial ends within three days",
    "enterprise_trial_ended": "A club's Enterprise trial ended; it is back on what it had",
    "payment_gateway_connected": "A club connected its own Razorpay account",
    "payment_gateway_failed": "A club's own Razorpay account stopped working, or a webhook for it had a bad signature",
    "payment_gateway_disconnected": "A club's own Razorpay account was disconnected or disabled",
    "club_whatsapp_connected": "A club connected its own WhatsApp Business number",
    "social_failures": "Social posts to one platform failed far more than they went out in a day (data: platform, posted, failed, waiting): the platform may have changed something (app/api/social)",
    "club_whatsapp_failed": "A club's own WhatsApp number stopped working (data.code: Meta's), or a webhook for it had a bad signature",
    "club_whatsapp_disconnected": "A club's own WhatsApp number was disconnected",
    "club_whatsapp_quality": "A club's own WhatsApp number's quality rating dropped (data: previous, rating, tier)",
    "club_domain_active": "A club's own domain was verified and its website is live there",
    "content_reported": "Someone reported a thread, a comment, a user or a club (data: target_type, target_id, reason, report_count)",
    "store_oversold": "A guest paid for store pieces that had sold out; the organiser hands something over anyway or refunds",
    "email_dead_letter": "Emails to guests failed on every retry and were given up (data: event, kind, count)",
    "payment_auto_refunded": "A payment was refunded on its own, through the account that took it (data.reason): the event filled while it was paid (event_full), it paid an order twice (duplicate), it paid another order of a registration already paid in full and bought nothing (already_paid), or its registration was taken off the list while it was paid (registration_removed)",
    "payment_overpaid": "A payment was applied and kept, but brought in more than its registration owed (data: payment_id, registration_id, amount, excess); refund the extra in part",
    "payment_refund_failed": "Razorpay did not take an automatic refund; the sweep keeps trying",
    "payment_disputed": "Razorpay opened a dispute (chargeback) on a platform payment, or one was lost (data: dispute_id, payment_id, status, amount_paise, respond_by)",
    "payment_unapplied": "A captured payment had not been applied to its registration; the repair sweep applied it, or could not (data.repaired)",
    "subscription_orphan_charged": "Razorpay charged a subscription no club row holds (a second checkout, or one made elsewhere); it was cancelled at Razorpay",
    "backup_failed": "The daily database backup (scripts/backup.py) could not dump the database or copy the dump off-site, or a scheduled backup or restore drill failed (ops/backup)",
    "webhook_endpoint_disabled": "A partner app's webhook endpoint failed for three days and was turned off, and the partner API does not say whom to tell (data: endpoint_id, partner_app_id, client_id, url; app/api/webhooks_out)",
    "job_stuck": "A background job has been stuck (its runner stopped, or nobody took it) for 30 minutes or more; once per job a day (data: job_id, name, stuck_minutes; app/api/admin_alerts/watch.py)",
    "webhook_failing": "A webhook endpoint has failed for an hour or more and is still on; once per run of failures (data: endpoint_id, host, failing_since, consecutive_failures; watch.py)",
    "daily_takings": "Yesterday's money (India day), after 08:00 IST: ticket and store payments, plan charges, credit packs; once a day, none when nothing was taken (data: day, total_paise, count and each part; watch.py)",
    "job_dead": "A background job (a mail, a fan-out, a retention run) failed on every try and was given up on (data: job_id, name, attempts, error)",
    "ledger_post_failed": "A money transition could not be written to the ledger; the daily ledger job posts it again (data: source, source_id, key)",
    "ledger_drift": "The ledger's monthly sums had drifted from its entries; the daily reconcile put them right (data: rows, clubs)",
    "ledger_unbalanced": "Ledger postings whose lines do not sum to zero (data: keys)",
    "ledger_mismatch": "Razorpay's payments or refunds for a day disagree with the ledger (data: day, gateway, and each mismatch)",
    "message_overage_charged": "(retired with overage billing) A month's extra messages were added to a club's next Razorpay invoice (data: period, amount_paise, addon_id)",
    "message_overage_failed": "(retired with overage billing) Razorpay did not take a month's extra-messages add-on; the sweep tries again, then gives up for an admin to invoice (data: period, error)",
    "message_overage_manual": "(retired with overage billing) A club went past its message limits on a plan nothing bills automatically (complimentary, Enterprise, a deal by hand, a subscription that ended): invoice it by hand (data: period, amount_paise)",
    "doc_cache_unknown": "The kept-documents sweep found objects under docs/ that are not kept documents, and left them alone (data: unknown, listed, percent, samples)",
    "owner_asked": "Someone on the desk asked you, an owner, about a support case (data: case_id, case_number, asked_by, asked_by_name); only you see it (batch 4 A)",
    "render_unavailable": "The render service (moa-render) did not draw a document: tickets and certificates fell back to the classic design, ID cards could not print (data: kind, error; app/api/doc_presets/engine.py)",
}

DEDUPE_WINDOW = timedelta(minutes=10)

#: First key of the advisory lock two alerts of one kind about one thing take.
_DEDUPE_LOCK = lock_keys.ADMIN_ALERT_DEDUPE


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _id(value) -> int | None:
    if value is None or isinstance(value, int):
        return value
    return getattr(value, "id", None)


def _lock_key(kind: str, subscription_id: int | None, club_id: int | None, dedupe_on: dict | None = None) -> int:
    about = ":".join(f"{k}={dedupe_on[k]}" for k in sorted(dedupe_on)) if dedupe_on else f"{subscription_id}:{club_id}"
    raw = zlib.crc32(f"{kind}:{about}".encode())
    return raw - 2**32 if raw >= 2**31 else raw


async def notify(
    session,
    kind: str,
    *,
    title: str,
    body: str = "",
    club=None,
    subscription=None,
    data: dict | None = None,
    dedupe: bool = True,
    dedupe_on: dict | None = None,
) -> AdminNotifications | None:
    """
    Record an alert and, after commit, mail and post it. Returns the row, or
    None when it was a duplicate or could not be written.

    `club` and `subscription` are rows or ids. `dedupe=False` is for an
    admin's own action: two deliberate changes ten minutes apart are two
    things that happened, not one said twice. `dedupe_on` names what the
    alert is about by keys of `data` (`{"target_type": "comment",
    "target_id": "…"}`): the same kind with the same values in its data is
    the duplicate, whatever club it names.
    """
    try:
        subscription_id = _id(subscription)
        club_id = _id(club) or getattr(subscription, "club_id", None)
        club_name = getattr(club, "name", None)
        now = _now()
        # Every statement inside a SAVEPOINT: one that fails rolls back only
        # the alert, and the caller's transaction carries on (audit.record).
        async with session.begin_nested():
            if club_name is None and club_id is not None:
                from app.api.clubs.models import Clubs

                club_name = await session.scalar(select(Clubs.name).where(Clubs.id == club_id))
            if dedupe:
                # Two webhooks about one failure arrive in the same second.
                # The one that cannot take the lock is the duplicate: the
                # other is writing the same alert right now.
                got = await session.scalar(
                    text("SELECT pg_try_advisory_xact_lock(:ns, :key)"),
                    {"ns": _DEDUPE_LOCK, "key": _lock_key(kind, subscription_id, club_id, dedupe_on)},
                )
                if not got:
                    return None
                same = [AdminNotifications.kind == kind, AdminNotifications.created_at >= now - DEDUPE_WINDOW]
                if dedupe_on:
                    same += [AdminNotifications.data[k].as_string() == str(v) for k, v in dedupe_on.items()]
                elif subscription_id is not None:
                    same.append(AdminNotifications.subscription_id == subscription_id)
                elif club_id is not None:
                    same += [AdminNotifications.subscription_id.is_(None), AdminNotifications.club_id == club_id]
                else:
                    same += [AdminNotifications.subscription_id.is_(None), AdminNotifications.club_id.is_(None),
                             AdminNotifications.title == title[:200]]
                if await session.scalar(select(AdminNotifications.id).where(*same).limit(1)):
                    return None
            row = AdminNotifications(
                kind=kind,
                title=title[:200],
                body=body or "",
                club_id=club_id,
                subscription_id=subscription_id,
                data=data or {},
                created_at=now,
            )
            session.add(row)
            await session.flush()
        run_after_commit(session, deliver, {
            "id": row.id, "kind": kind, "title": row.title, "body": row.body,
            "club_id": club_id, "club_name": club_name, "subscription_id": subscription_id,
            "data": data or {}, "created_at": now.isoformat(),
        })
        return row
    except Exception:  # noqa: BLE001
        logger.warning("admin alert %s could not be recorded", kind, exc_info=True)
        return None


# ─── Delivery, after commit ─────────────────────────────────────────────


class Throttle:
    """At most `limit` sends in any `per` seconds, in this process. Past it,
    the send is skipped and logged -- the row is still in the bell."""

    def __init__(self, limit: int, per: float):
        self.limit, self.per = limit, per
        self._sent: deque[float] = deque()
        self._lock = threading.Lock()

    def allow(self) -> bool:
        now = time.monotonic()
        with self._lock:
            while self._sent and self._sent[0] <= now - self.per:
                self._sent.popleft()
            if len(self._sent) >= self.limit:
                return False
            self._sent.append(now)
            return True

    def reset(self) -> None:
        with self._lock:
            self._sent.clear()


#: A run of failures (a Razorpay outage, a bad deploy) must not bury the inbox.
EMAIL_THROTTLE = Throttle(limit=20, per=600)
#: Discord allows 30 posts a minute per webhook; stay under it.
DISCORD_THROTTLE = Throttle(limit=20, per=60)


def reset_for_tests() -> None:
    EMAIL_THROTTLE.reset()
    DISCORD_THROTTLE.reset()


def recipients() -> list[str]:
    """ADMIN_ALERT_EMAILS as a list: trimmed, lower case, no blanks or repeats."""
    out: list[str] = []
    for part in (settings.ADMIN_ALERT_EMAILS or "").replace(";", ",").split(","):
        address = part.strip().lower()
        if address and "@" in address and address not in out:
            out.append(address)
    return out


def _lines(alert: dict) -> list[str]:
    lines = [alert["body"]] if alert.get("body") else []
    if alert.get("club_id"):
        name = alert.get("club_name")
        lines.append(f"Club: {name} (#{alert['club_id']})" if name else f"Club: #{alert['club_id']}")
    if alert.get("subscription_id"):
        lines.append(f"Subscription: #{alert['subscription_id']}")
    for key, value in (alert.get("data") or {}).items():
        if value not in (None, "", [], {}):
            lines.append(f"{key.replace('_', ' ').capitalize()}: {value}")
    return lines


def send_email(alert: dict) -> bool:
    """One mail to every address in ADMIN_ALERT_EMAILS. Never raises."""
    to = recipients()
    if not to:
        return False
    if not EMAIL_THROTTLE.allow():
        logger.warning("admin alert email throttled: %s", alert.get("title"))
        return False
    from app.core.email import email as email_mod

    subject = f"[{plain.brand()} admin] {alert['title']}"
    paragraphs = [alert["title"], *_lines(alert)]
    footer = f"Alert #{alert.get('id')} ({alert.get('kind')}). It is also in the admin dashboard's notifications."
    try:
        email_mod.send_email(
            recipients=to, subject=subject,
            text=plain.text(paragraphs, footer=footer), html=plain.render(paragraphs, footer=footer),
        )
        return True
    except Exception:  # noqa: BLE001
        logger.warning("admin alert email could not be sent", exc_info=True)
        return False


def post_discord(alert: dict, max_retries: int = 2, retry_delay: float = 1.0) -> bool:
    """The alert in the Discord channel, retried like the error webhook. Never raises."""
    url = settings.ADMIN_ALERT_DISCORD_WEBHOOK
    if not url:
        return False
    if not DISCORD_THROTTLE.allow():
        logger.warning("admin alert Discord post throttled: %s", alert.get("title"))
        return False
    content = "\n".join([f"**{alert['title']}**", *_lines(alert)])[:1900]
    payload = {"content": content, "allowed_mentions": {"parse": []}}
    for attempt in range(max_retries):
        try:
            with httpx.Client(timeout=10.0) as client:
                client.post(url, json=payload).raise_for_status()
            return True
        except Exception as e:  # noqa: BLE001
            logger.warning("admin alert Discord post attempt %d failed: %s", attempt + 1, e)
            if attempt < max_retries - 1:
                time.sleep(retry_delay * (2**attempt))
    return False


def deliver(alert: dict) -> None:
    send_email(alert)
    post_discord(alert)


# ─── The bell ───────────────────────────────────────────────────────────


def _filters(*, unread: bool | None, kind: str | None) -> list:
    # Alerts addressed to one admin stay in that admin's own bell.
    criteria = [AdminNotifications.for_admin_id.is_(None)]
    if unread:
        criteria.append(AdminNotifications.read_at.is_(None))
    if kind:
        criteria.append(AdminNotifications.kind == kind)
    return criteria


async def unread_count(session) -> int:
    return int(
        await session.scalar(select(func.count(AdminNotifications.id)).where(
            AdminNotifications.read_at.is_(None), AdminNotifications.for_admin_id.is_(None)))
        or 0
    )


async def list_alerts(session, *, unread: bool | None, kind: str | None, offset: int, limit: int) -> dict:
    criteria = _filters(unread=unread, kind=kind)
    total = await session.scalar(select(func.count(AdminNotifications.id)).where(*criteria))
    rows = (
        await session.execute(
            select(AdminNotifications)
            .where(*criteria)
            .options(joinedload(AdminNotifications.club))
            .order_by(AdminNotifications.created_at.desc(), AdminNotifications.id.desc())
            .offset(offset)
            .limit(limit)
        )
    ).scalars().all()
    return {
        "items": [to_dict(row) for row in rows],
        "total": int(total or 0),
        "unread": await unread_count(session),
    }


def to_dict(row: AdminNotifications) -> dict:
    club = row.club
    return {
        "id": row.id,
        "kind": row.kind,
        "title": row.title,
        "body": row.body or "",
        "club": {"id": club.id, "name": club.name, "slug": club.slug} if club is not None else None,
        "subscription_id": row.subscription_id,
        "data": row.data or {},
        "for_admin_id": row.for_admin_id,
        "created_at": row.created_at,
        "read_at": row.read_at,
    }


async def get_alert(session, alert_id: int) -> AdminNotifications | None:
    return await session.scalar(
        select(AdminNotifications)
        .where(AdminNotifications.id == alert_id)
        .options(joinedload(AdminNotifications.club))
    )


async def mark_read(session, row: AdminNotifications) -> None:
    """Read once; reading again keeps the first time."""
    if row.read_at is None:
        row.read_at = _now()


async def mark_all_read(session, *, kind: str | None = None) -> int:
    criteria = [AdminNotifications.read_at.is_(None), AdminNotifications.for_admin_id.is_(None)]
    if kind:
        criteria.append(AdminNotifications.kind == kind)
    result = await session.execute(
        update(AdminNotifications).where(*criteria).values(read_at=_now()).execution_options(synchronize_session=False)
    )
    return int(result.rowcount or 0)
