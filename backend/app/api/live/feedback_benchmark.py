"""How an event's feedback response rate compares (batch 12, Figma F9.5).

"121 of 288 · good for a free event": the event's response rate (responses
over guests checked in, as the results card counts them) against the
platform's median for events of the same kind -- free (`has_fee` off) or
paid -- whose survey closed in the last 12 months.

A survey "closes" SURVEY_OPEN_DAYS after it went out (the window batch 10's
certificate lock uses, certificates.feedback_lock). Only surveys that went
out (`sent_at`) to at least one checked-in guest count; a rate over 100 %
(answers from guests not checked in) counts as 100 %.

**Precomputed, not per request.** The median reads every closed survey of
the year, so it is counted once a day by the feedback sweep (it already runs
every minute under its own singleton lock: live.service.sweep_loop) and kept
in `discover_stats`, the one-row-per-number table (no migration):

- `fb_bench.free.median` / `fb_bench.paid.median`: the median, in tenths
  of a percent (412 = 41.2 %);
- `fb_bench.free.sample` / `fb_bench.paid.sample`: how many events it is of.

The results card reads those rows (primary-key lookups). Before the first
run, `benchmark` is null.

**Verdict.** `good` at or above the median, `average` from VERDICT_AVERAGE
of the median up to it, `low` below that. Null when the sample is under
MIN_SAMPLE events (too few to compare with), or the event has nobody
checked in yet.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import Float, case, cast, func, select
from sqlalchemy.dialects.postgresql import insert

from app.api.checkins.models import CheckIns
from app.api.discover.stats import DiscoverStats
from app.api.events.models import Events
from app.api.live.models import FeedbackResponses, FeedbackSurveys

logger = logging.getLogger(__name__)

#: Days a survey is open after it goes out (the same window as feedback_lock).
SURVEY_OPEN_DAYS = 7
#: Closed within this many days before the run.
LOOKBACK_DAYS = 365
#: Fewer events than this: no verdict.
MIN_SAMPLE = 20
#: At or above this share of the median (and under it): "average".
VERDICT_AVERAGE = 0.75
#: How old the kept numbers may get before the sweep counts again.
EVERY = timedelta(hours=24)
KINDS = ("free", "paid")


def _name(kind: str, what: str) -> str:
    return f"fb_bench.{kind}.{what}"


def kind_of(event: Events) -> str:
    return "paid" if getattr(event, "has_fee", False) else "free"


async def compute(session, now: datetime) -> dict[str, dict]:
    """The median rate and sample size of each kind, counted now:
    {"free": {"median_pct": 41.2, "sample": 37}, "paid": {...}}."""
    # Closed (sent_at + the window) between a year ago and now, said of sent_at.
    window = timedelta(days=SURVEY_OPEN_DAYS)
    latest, earliest = now - window, now - window - timedelta(days=LOOKBACK_DAYS)
    responses = (
        select(func.count()).select_from(FeedbackResponses)
        .where(FeedbackResponses.survey_id == FeedbackSurveys.id).correlate(FeedbackSurveys).scalar_subquery()
    )
    checked_in = (
        select(func.count()).select_from(CheckIns)
        .where(CheckIns.event_id == Events.id).correlate(Events).scalar_subquery()
    )
    per = (
        select(
            case((Events.has_fee == True, "paid"), else_="free").label("kind"),  # noqa: E712
            responses.label("responses"),
            checked_in.label("checked_in"),
        )
        .select_from(FeedbackSurveys)
        .join(Events, Events.id == FeedbackSurveys.event_id)
        .where(
            Events.is_deleted == False,  # noqa: E712
            Events.is_test == False,  # noqa: E712 - batch 13: test events are not a benchmark
            FeedbackSurveys.sent_at.isnot(None),
            FeedbackSurveys.sent_at <= latest, FeedbackSurveys.sent_at > earliest,
        )
        .subquery()
    )
    rate = func.least(cast(per.c.responses, Float) / cast(per.c.checked_in, Float), 1.0)
    rows = (await session.execute(
        select(per.c.kind, func.percentile_cont(0.5).within_group(rate), func.count())
        .where(per.c.checked_in > 0)
        .group_by(per.c.kind)
    )).all()
    out = {k: {"median_pct": None, "sample": 0} for k in KINDS}
    for kind, median, n in rows:
        out[kind] = {"median_pct": round(float(median) * 100, 1) if median is not None else None, "sample": int(n)}
    return out


async def refresh(session, now: Optional[datetime] = None, *, force: bool = False) -> Optional[dict]:
    """Count again and keep the numbers when they are older than EVERY (or
    `force`). Called by the feedback sweep, inside its singleton lock.
    Returns what was kept, or None when the kept numbers are fresh."""
    now = now or datetime.now(timezone.utc)
    if not force:
        at = await session.scalar(select(DiscoverStats.computed_at).where(DiscoverStats.name == _name("free", "sample")))
        if at is not None and at > now - EVERY:
            return None
    found = await compute(session, now)
    for kind, v in found.items():
        median = int(round(v["median_pct"] * 10)) if v["median_pct"] is not None else -1
        for what, value in (("median", median), ("sample", v["sample"])):
            await session.execute(
                insert(DiscoverStats).values(name=_name(kind, what), value=value, computed_at=now)
                .on_conflict_do_update(index_elements=[DiscoverStats.name], set_=dict(value=value, computed_at=now))
            )
    await session.commit()
    logger.info("feedback benchmark: %s", found)
    return found


async def stored(session, kind: str) -> Optional[dict]:
    """The kept {median_pct, sample, computed_at} of one kind, None before the first run."""
    rows = dict((await session.execute(
        select(DiscoverStats.name, DiscoverStats.value).where(DiscoverStats.name.in_([_name(kind, "median"), _name(kind, "sample")]))
    )).all())
    if _name(kind, "sample") not in rows:
        return None
    median = rows.get(_name(kind, "median"))
    return {"median_pct": (median / 10) if median is not None and median >= 0 else None, "sample": int(rows[_name(kind, "sample")])}


def verdict(rate_pct: Optional[float], median_pct: Optional[float], sample: int) -> Optional[str]:
    if rate_pct is None or median_pct is None or sample < MIN_SAMPLE:
        return None
    if rate_pct >= median_pct:
        return "good"
    if rate_pct >= median_pct * VERDICT_AVERAGE:
        return "average"
    return "low"


async def benchmark(session, event: Events, responses: int, checked_in: int) -> Optional[dict]:
    """The results card's `benchmark`: {median_pct, kind, verdict, sample,
    rate_pct}; None before the daily count first ran."""
    kind = kind_of(event)
    kept = await stored(session, kind)
    if kept is None:
        return None
    rate = round(min(responses / checked_in, 1.0) * 100, 1) if checked_in > 0 else None
    return {
        "median_pct": kept["median_pct"], "kind": kind, "sample": kept["sample"], "rate_pct": rate,
        "verdict": verdict(rate, kept["median_pct"], kept["sample"]),
    }

