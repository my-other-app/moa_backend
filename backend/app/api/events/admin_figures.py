"""The admin events pages' figures (batch 6, D15).

- figures: "Refunds this week" on E1: club refunds asked for in the last 7
  days (not failed) and the platform's own refunds, counted and summed on
  their created_at indexes (b6_refund_created_ix); kept 60 seconds.
- signups_by_day: E2's sign-ups per day, by India day, from the event's
  registrations not removed (ix_registrations_event_created).
"""
from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import func, select

from app.response import CustomHTTPException

IST = ZoneInfo("Asia/Kolkata")
KEEP = 60.0
_kept: dict = {}


def reset_cache() -> None:
    _kept.clear()


async def figures(session) -> dict:
    from app.api.admin_ops.models import PaymentRefunds
    from app.api.club_ops.models import FAILED, ClubRefunds

    hit = _kept.get("figures")
    if hit and time.monotonic() - hit[0] < KEEP:
        return hit[1]
    since = datetime.now(timezone.utc) - timedelta(days=7)
    club_n, club_sum = (await session.execute(
        select(func.count(), func.coalesce(func.sum(ClubRefunds.amount), 0)).where(ClubRefunds.created_at >= since, ClubRefunds.status != FAILED)
    )).one()
    platform_n, platform_sum = (await session.execute(
        select(func.count(), func.coalesce(func.sum(PaymentRefunds.amount), 0)).where(PaymentRefunds.created_at >= since)
    )).one()
    out = {
        "since": since.isoformat(),
        "refunds_this_week": {
            "count": int(club_n) + int(platform_n),
            "amount": Decimal(str(club_sum)) + Decimal(str(platform_sum)),
            "by_clubs": int(club_n), "by_platform": int(platform_n),
        },
    }
    _kept["figures"] = (time.monotonic(), out)
    return out


async def signups_by_day(session, event_id: int, days: int) -> dict:
    from app.api.events.models import EventRegistrationsLink as R, Events

    if await session.scalar(select(Events.id).where(Events.id == event_id)) is None:
        raise CustomHTTPException(404, message="Event not found", error_code="EVENT_NOT_FOUND")
    today = datetime.now(IST).date()
    first = today - timedelta(days=days - 1)
    start = datetime(first.year, first.month, first.day, tzinfo=IST)
    day = func.date(func.timezone("Asia/Kolkata", R.created_at))
    rows = dict((await session.execute(
        select(day, func.count()).where(R.event_id == event_id, R.is_deleted == False, R.created_at >= start)  # noqa: E712
        .group_by(day)
    )).all())
    series = [{"day": (first + timedelta(days=i)).isoformat(), "signups": int(rows.get(first + timedelta(days=i), 0))} for i in range(days)]
    total = int(await session.scalar(
        select(func.count()).select_from(R).where(R.event_id == event_id, R.is_deleted == False)  # noqa: E712
    ) or 0)
    return {"event_id": event_id, "days": days, "series": series, "in_range": sum(d["signups"] for d in series), "total": total}

