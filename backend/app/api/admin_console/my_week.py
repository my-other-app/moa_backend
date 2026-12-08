"""My day's "This week" (G5, D8) for the signed-in admin: cases solved, first
reply median, follow-ups done x of y, leads moved; and the same for last
week. The week starts Monday 00:00 India time (support.hours.IST).

Each figure is one aggregate on an index led by the admin's id (migration
b3_my_week_ix), over one or two weeks of their own rows:
- solved: support_cases resolved_at in the week, assignee = me;
- first_reply_median_h: cases I own whose first reply was in the week;
- follow-ups: mine due in the week, and of those done;
- leads_moved: lead_activities kind stage_change I wrote in the week.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import and_, func, select

from app.api.support import hours


def week_bounds(now: Optional[datetime] = None) -> tuple[datetime, datetime]:
    start_today, _ = hours.today_bounds(now)
    local = (now or datetime.now(timezone.utc)).astimezone(hours.ZoneInfo(hours.IST))
    start = start_today - timedelta(days=local.weekday())
    return start, start + timedelta(days=7)


async def _figures(session, admin_id: int, lo: datetime, hi: datetime) -> dict:
    from app.api.leads.models import FollowUps, LeadActivities
    from app.api.support.models import SupportCases as C

    solved = await session.scalar(select(func.count()).select_from(C).where(
        C.assignee_id == admin_id, C.resolved_at >= lo, C.resolved_at < hi))
    median = await session.scalar(select(
        func.percentile_cont(0.5).within_group(func.extract("epoch", C.first_replied_at - C.created_at))
    ).where(C.assignee_id == admin_id, C.first_replied_at >= lo, C.first_replied_at < hi))
    F = FollowUps
    fu = (await session.execute(select(func.count(), func.count().filter(F.done.is_(True))).where(
        F.owner_id == admin_id, F.due_at >= lo, F.due_at < hi))).one()
    L = LeadActivities
    moved = await session.scalar(select(func.count()).select_from(L).where(
        and_(L.author_id == admin_id, L.kind == "stage_change", L.occurred_at >= lo, L.occurred_at < hi)))
    return {
        "cases_solved": int(solved or 0),
        "first_reply_median_h": None if median is None else round(float(median) / 3600.0, 2),
        "follow_ups": {"done": int(fu[1] or 0), "of": int(fu[0] or 0)},
        "leads_moved": int(moved or 0),
    }


async def my_week(session, admin_id: int, now: Optional[datetime] = None) -> dict:
    lo, hi = week_bounds(now)
    return {
        "from": lo.isoformat(), "to": hi.isoformat(),
        "this_week": await _figures(session, admin_id, lo, hi),
        "last_week": await _figures(session, admin_id, lo - timedelta(days=7), lo),
    }
