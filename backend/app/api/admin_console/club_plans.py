"""The plan each club of an admin page is on now (batch 3, "paying clubs +
current plan"): one read of the page's subscriptions with their plans and
one of the Free plan, decided by the subscriptions service's own rules
(active_trial, is_entitled, paying) -- never a per-club round trip."""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import selectinload


async def current_plans(session, club_ids: list[int]) -> dict[int, dict]:
    from app.api.subscriptions import service
    from app.api.subscriptions.models import ClubSubscriptions as S

    if not club_ids:
        return {}
    now = datetime.now(timezone.utc)
    rows = (await session.scalars(select(S).where(S.club_id.in_(club_ids), S.is_deleted == False)  # noqa: E712
                                  .options(selectinload(S.plan), selectinload(S.trial_plan), selectinload(S.enterprise_trial_plan)))).all()
    free = await service.plan_by_key(session, service.DEFAULT_PLAN_KEY)

    def shape(plan, source, row=None, ends=None):
        return {"key": plan.key if plan else "free", "name": plan.name if plan else "Free", "source": source,
                "status": getattr(getattr(row, "status", None), "value", None), "paying": bool(row is not None and service.paying(row, now)),
                "mrr_paise": int(row.mrr_paise or 0) if row is not None else 0, "trial_ends_at": ends.isoformat() if ends else None,
                # Batch 21 (admin CLL1): monthly or yearly, for a paid plan.
                "cycle": getattr(getattr(row, "cycle", None), "value", None) if source in ("paid", "complimentary") else None}

    out = {i: shape(free, "free") for i in club_ids}
    for row in rows:
        trial = service.active_trial(row, now)
        if trial is not None:
            kind, _plan_id, ends = trial
            plan = row.enterprise_trial_plan if kind == "enterprise_trial" else row.trial_plan
            out[row.club_id] = shape(plan, kind, row, ends)
        elif service.is_entitled(row, now):
            out[row.club_id] = shape(row.plan, "complimentary" if row.complimentary else "paid", row)
        else:
            out[row.club_id] = shape(free, "free", row)
    return out
