"""Decisions per day and "For next time" (batch 13, club F3.5).

A request counts on the day (India) it was decided (`decided_at`): as
declined when its status is declined, else as confirmed (approved, and what
an approval became: lapsed, withdrawn or closed). A decision kept but not
sent yet (Events.hold_review_outcomes: `decision` on a pending request)
counts as `held` on the day it was made (`decision_at`). Two grouped reads.
"""
from datetime import date, datetime, timedelta
from typing import Optional

from sqlalchemy import Date, and_, case, cast, func, select

from app.api.approvals.models import DECLINED, PENDING, RegistrationRequests
from app.api.events.models import Events

TZ = "Asia/Kolkata"
#: "Decisions left late": the share made in the last days before the event.
LATE_DAYS = 4


def _day(col):
    return cast(func.timezone(TZ, col), Date)


async def by_day(session, event: Events) -> dict:
    R = RegistrationRequests
    declined = R.status == DECLINED
    decided = (await session.execute(
        select(_day(R.decided_at).label("d"),
               func.count().filter(~declined), func.count().filter(declined))
        .where(R.event_id == event.id, R.decided_at.is_not(None))
        .group_by("d")
    )).all()
    held = (await session.execute(
        select(_day(R.decision_at).label("d"), func.count())
        .where(R.event_id == event.id, R.status == PENDING, R.decision.is_not(None), R.decision_at.is_not(None))
        .group_by("d")
    )).all()
    days: dict[date, dict] = {}
    for d, c, x in decided:
        days.setdefault(d, {"confirmed": 0, "declined": 0, "held": 0}).update(confirmed=int(c), declined=int(x))
    for d, n in held:
        days.setdefault(d, {"confirmed": 0, "declined": 0, "held": 0})["held"] = int(n)
    series = [{"day": d.isoformat(), **v} for d, v in sorted(days.items())]

    hours = func.extract("epoch", R.decided_at - R.submitted_at) / 3600.0
    start = event.event_datetime
    late = (and_(R.decided_at >= start - timedelta(days=LATE_DAYS), R.decided_at < start)) if start else None
    row = (await session.execute(
        select(func.count(), func.percentile_cont(0.5).within_group(hours), func.percentile_cont(0.9).within_group(hours),
               func.count().filter(late) if late is not None else func.count().filter(False))
        .where(R.event_id == event.id, R.decided_at.is_not(None), R.decided_at >= R.submitted_at)
    )).one()
    return {"series": series, "insight": _insight(series, int(row[0]), row[1], row[2], int(row[3]))}


def _insight(series: list, timed: int, median: Optional[float], p90: Optional[float], late: int) -> dict:
    total = sum(s["confirmed"] + s["declined"] for s in series)
    busiest = max(series, key=lambda s: (s["confirmed"] + s["declined"], s["day"]), default=None)
    if busiest is not None and busiest["confirmed"] + busiest["declined"] == 0:
        busiest = None
    late_pct = round(100 * late / timed) if timed else None
    out = {
        "decisions": total,
        "busiest_day": {"day": busiest["day"], "decisions": busiest["confirmed"] + busiest["declined"]} if busiest else None,
        "median_hours": round(float(median), 1) if median is not None else None,
        "p90_hours": round(float(p90), 1) if p90 is not None else None,
        "late_days": LATE_DAYS,
        "late_share_pct": late_pct,
        "text": None,
    }
    if total:
        parts = []
        if busiest:
            parts.append(f"Most decisions came on {datetime.fromisoformat(busiest['day']).strftime('%-d %b')} ({out['busiest_day']['decisions']}).")
        if median is not None:
            parts.append(f"Half the requests were decided within {_span(float(median))}.")
        if late_pct is not None and late_pct >= 50:
            parts.append(f"{late_pct}% were left to the last {LATE_DAYS} days: deciding as they come in gives people longer to plan.")
        out["text"] = " ".join(parts)
    return out


def _span(hours: float) -> str:
    if hours < 1:
        return f"{max(1, round(hours * 60))} minutes"
    if hours < 48:
        return f"{round(hours)} hour{'s' if round(hours) != 1 else ''}"
    return f"{round(hours / 24)} days"
