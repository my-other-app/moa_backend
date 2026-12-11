"""Push to everyone (G17, D30, O1): the real broadcast, replacing the portal's
use of POST /notifications/test/send-all (which stays, for old clients).

- Who: Content and Owner (BROADCAST); the route also takes PUSH_RATE per
  account per hour (slowapi), and at most `push_per_day` (Settings, default 3)
  broadcasts per India day across all admins, counted on
  ix_notification_broadcasts_type_created under an advisory lock so two
  admins at once cannot both take the last one.
- Audience: everyone, or up to 4 topics (FCM takes 5 topics a condition).
- `dry_run`: nothing is sent; answers how many devices (everyone) or people
  (topics) it would reach and how many pushes are left today.
- `test`: sent only to the acting admin's own devices; not counted.
- A real send needs `confirm` = "SEND", typed by the admin (batch 4 B).
- Each recent push shows its reach, opens (and opened %) and how many turned
  platform pushes off within a day of it (push_stats, D30).
- The send itself is the existing fan-out (app.core.notifications.fanout.
  announce): a broadcast row, then jobs of FCM_BATCH devices each (or one
  FCM topic send with PUSH_TOPICS), after the response. The deep link goes in
  the push's data as `link`.
- Every real send and every test is in the admin audit log, committed with
  the broadcast row.

Reach counts are kept REACH_SECONDS: counting every device of a crore is a
long index scan, and the composer asks on each audience change.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Optional

import sqlalchemy as sa
from sqlalchemy import func, select

from app.api import hot_reads
from app.db import lock_keys
from app.response import CustomHTTPException

KIND = "platform"
REACH_SECONDS = 300.0
MAX_TOPICS = 4
PUSH_RATE = "10/hour"
#: An advisory lock key for the daily cap's check-and-take.
_LOCK = lock_keys.ADMIN_PUSH_DAILY


def _today_start() -> datetime:
    from app.api.support import hours

    return hours.today_bounds()[0]


async def sent_today(session) -> int:
    from app.api.notifications.models import NotificationBroadcasts as B

    return int(await session.scalar(select(func.count()).select_from(B).where(
        B.type == KIND, B.created_at >= _today_start(), B.from_user_id.isnot(None))) or 0)


def daily_limit() -> int:
    from app.api.admin_ops import runtime

    return int(runtime.switch("push_per_day"))


async def _reach_everyone(session) -> int:
    from app.api.users.models import UserDeviceTokens
    from app.core.notifications import service as push

    return int(await session.scalar(select(func.count()).select_from(UserDeviceTokens).where(
        UserDeviceTokens.is_deleted == False, push.reachable(UserDeviceTokens.user_id))) or 0)  # noqa: E712


async def _reach_topics(session, topic_ids: list[int]) -> int:
    from app.core.notifications import fanout

    people = fanout.audience_users({"topics": topic_ids}).subquery()
    return int(await session.scalar(select(func.count()).select_from(people)) or 0)


async def reach(session, topic_ids: list[int]) -> dict:
    if topic_ids:
        key = ("admin-push-reach", tuple(sorted(topic_ids)))
        return {"people": await hot_reads.kept(key, REACH_SECONDS, lambda: _reach_topics(session, topic_ids)), "devices": None}
    health = await _health(session)
    return {"devices": health["devices"], "people": None}


async def _counted(session) -> dict:
    from app.api.notifications.models import NotificationSettings as N
    from app.api.subscriptions.service import month_start

    devices = await _reach_everyone(session)
    # Batch 23 (O1): people whose platform pushes are off and who changed a
    # switch this month (India): turned off this month and still off.
    off = int(await session.scalar(select(func.count()).select_from(N).where(
        N.platform == False, N.updated_at >= month_start())) or 0)  # noqa: E712
    return {"devices": devices, "turned_off_month": off, "checked_at": datetime.now(timezone.utc).isoformat()}


async def _health(session) -> dict:
    """Phones reachable and turned off this month, counted together and kept
    REACH_SECONDS; `checked_at` is when they were counted."""
    return await hot_reads.kept(("admin-push-reach", "all"), REACH_SECONDS, lambda: _counted(session))


async def _topics(session, topic_ids: list[int]):
    from app.api.interests.models import InterestCategory

    if not topic_ids:
        return []
    if len(set(topic_ids)) > MAX_TOPICS:
        raise CustomHTTPException(422, message=f"At most {MAX_TOPICS} topics in one push.", error_code="TOO_MANY_TOPICS")
    rows = (await session.scalars(select(InterestCategory).where(
        InterestCategory.id == sa.any_(sa.cast(sorted(set(topic_ids)), sa.ARRAY(sa.Integer))),
        InterestCategory.is_deleted == False))).all()  # noqa: E712
    if len(rows) != len(set(topic_ids)):
        raise CustomHTTPException(422, message="One of the topics does not exist.", error_code="UNKNOWN_TOPIC")
    return rows


async def summary(session) -> dict:
    from app.api.notifications.models import NotificationBroadcasts as B

    limit, sent = daily_limit(), await sent_today(session)
    from app.api.admin_console import push_stats

    recent = (await session.execute(select(B.id, B.title, B.description, B.audience, B.created_at, B.from_user_id, B.data, B.reach)
              .where(B.type == KIND, B.from_user_id.isnot(None)).order_by(B.created_at.desc()).limit(10))).all()
    stats = await push_stats.figures(session, [r.id for r in recent])
    health = await _health(session)
    from app.api.admin_console.health import _push as push_service

    return {
        "limit_per_day": limit, "sent_today": sent, "left_today": max(0, limit - sent),
        "reach": {"devices": health["devices"], "people": None},
        # Batch 23 (O1 Push health): when the figures were counted (kept
        # REACH_SECONDS), the push service's state now, and turn-offs this month.
        "checked_at": health["checked_at"], "turned_off_month": health["turned_off_month"],
        "service": push_service()["status"],
        "recent": [{"id": str(r.id), "title": r.title, "body": r.description, "audience": r.audience,
                    "link": (r.data or {}).get("link") if isinstance(r.data, dict) else None,
                    "created_at": r.created_at.isoformat() if r.created_at else None, "by_user_id": r.from_user_id,
                    # D30: opens (taps) and turn-offs within a day, each person once.
                    "reach": r.reach, "opened": stats.get(r.id, (0, 0))[0],
                    "opened_pct": push_stats.opened_pct(stats.get(r.id, (0, 0))[0], r.reach),
                    "turned_off": stats.get(r.id, (0, 0))[1]} for r in recent],
    }


#: What the admin types to send for real (batch 4 B).
CONFIRM_WORD = "SEND"


async def send(session, admin, *, title: str, body: str, link: Optional[str], topic_ids: list[int], dry_run: bool,
               test: bool, image_url: Optional[str] = None, request=None, confirm: Optional[str] = None) -> dict:
    from app.api.audit import service as audit
    from app.core.notifications import delivery, fanout
    from app.core.notifications import service as push

    topics = await _topics(session, topic_ids)
    limit = daily_limit()
    data = {"link": link} if link else {}
    if test:
        sent = await push.send_notification_to_user(session, admin.id, title, body, data={**data, "test": "1"})
        await audit.record(session, actor=admin, action="push.test", entity_type="notification",
                           summary=f"Sent a test push to myself: {title}"[:255], details={"title": title, "link": link}, request=request)
        await session.commit()
        return {"test": True, "sent": bool(sent)}
    if dry_run:
        used = await sent_today(session)
        return {"dry_run": True, "reach": await reach(session, [t.id for t in topics]), "limit_per_day": limit,
                "sent_today": used, "left_today": max(0, limit - used)}

    if (confirm or "").strip() != CONFIRM_WORD:
        raise CustomHTTPException(422, message=f"Type {CONFIRM_WORD} to send this push.", error_code="CONFIRM_REQUIRED",
                                  errors={"field": "confirm"})
    await session.execute(sa.text("SELECT pg_advisory_xact_lock(:k)"), {"k": _LOCK})
    used = await sent_today(session)
    if used >= limit:
        raise CustomHTTPException(429, message=f"Today's {limit} pushes to everyone are used up. More tomorrow.",
                                  error_code="PUSH_DAILY_LIMIT")
    ref = uuid.uuid4().hex
    who = {"topics": [t.id for t in topics]} if topics else {"everyone": True}
    reached = await reach(session, [t.id for t in topics])
    await audit.record(session, actor=admin, action="push.broadcast", entity_type="notification", entity_id=ref,
                       summary=f"Pushed to {'topics ' + ', '.join(t.name for t in topics) if topics else 'everyone'}: {title}"[:255],
                       details={"title": title, "body": body, "link": link, **who, "reach": reached}, request=request)
    b = fanout.Broadcast(kind=KIND, ref=ref, title=title, body=body, data=data or None, push_data=data, image_url=image_url,
                         from_user_id=admin.id, everyone=not topics, topic_ids=[t.id for t in topics])
    if topics:
        ok = await fanout.announce(session, b, condition=delivery.condition([delivery.topic_topic(t.slug) for t in topics]))
    else:
        ok = await fanout.announce(session, b, topic=delivery.ALL_TOPIC)
    if ok:
        from app.api.admin_console import push_stats

        await push_stats.keep_reach(session, b.push_id, reached.get("people") if topics else reached.get("devices"))
        await session.commit()
    return {"sent": bool(ok), "push_id": b.push_id, "reach": reached, "limit_per_day": limit, "sent_today": used + 1,
            "left_today": max(0, limit - used - 1), "at": datetime.now(timezone.utc).isoformat()}
