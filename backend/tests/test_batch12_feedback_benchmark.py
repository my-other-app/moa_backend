"""Batch 12 item 1 (Figma F9.5): the feedback response rate against the
platform's median for events of the same kind, counted once a day
(live.feedback_benchmark) and read by GET .../live/feedback."""
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from app.api.checkins.models import CheckIns
from app.api.discover.stats import DiscoverStats
from app.api.live import feedback_benchmark as fb
from app.api.live.models import FeedbackResponses, FeedbackSurveys
from tests.conftest import auth_header

API = "/api/v1"
NOW = datetime.now(timezone.utc)


async def _event(session, make_event, club, owner, users, make_registration, *, checked_in: int, responded: int,
                 sent_days_ago: float, has_fee: bool = False, name="Bench"):
    event = await make_event(club=club, created_by=owner, name=name, has_fee=has_fee,
                             event_datetime=NOW - timedelta(days=sent_days_ago + 1), duration=2.0)
    survey = FeedbackSurveys(event_id=event.id, auto_send=False, delay_minutes=0, questions=[],
                             sent_at=NOW - timedelta(days=sent_days_ago))
    session.add(survey)
    await session.flush()
    for i in range(checked_in):
        reg = await make_registration(event=event, user=users[i], is_attended=True)
        session.add(CheckIns(event_id=event.id, registration_id=reg.id, checked_in_at=event.event_datetime))
        if i < responded:
            session.add(FeedbackResponses(survey_id=survey.id, registration_id=reg.id, answers={}))
    await session.flush()
    return event


async def _world(session, make_club, make_event, make_user, make_registration):
    owner, club = await make_club(name="Bench Club", email="bench-club@example.com")
    users = [await make_user(email=f"bench-{i}@example.com") for i in range(4)]
    mk = lambda **kw: _event(session, make_event, club, owner, users, make_registration, **kw)  # noqa: E731
    free = [
        await mk(checked_in=2, responded=1, sent_days_ago=10),    # 50 %
        await mk(checked_in=4, responded=1, sent_days_ago=30),    # 25 %
        await mk(checked_in=2, responded=2, sent_days_ago=200),   # 100 %
    ]
    await mk(checked_in=2, responded=0, sent_days_ago=400)        # closed over a year ago: out
    await mk(checked_in=2, responded=2, sent_days_ago=3)          # still open: out
    await mk(checked_in=0, responded=0, sent_days_ago=20)         # nobody checked in: out
    paid = await mk(checked_in=4, responded=3, sent_days_ago=15, has_fee=True)  # 75 %
    await session.commit()
    return owner, club, free, paid


async def test_compute_takes_closed_surveys_of_the_year_by_kind(session, make_club, make_event, make_user, make_registration):
    await _world(session, make_club, make_event, make_user, make_registration)
    found = await fb.compute(session, NOW)
    assert found["free"] == {"median_pct": 50.0, "sample": 3}
    assert found["paid"] == {"median_pct": 75.0, "sample": 1}


async def test_refresh_keeps_it_once_a_day_and_the_card_reads_it(client, session, make_club, make_event, make_user, make_registration,
                                                                  mint_token, monkeypatch):
    owner, _club, free, paid = await _world(session, make_club, make_event, make_user, make_registration)
    h = auth_header(await mint_token(owner))
    # Before the first run: no benchmark.
    body = (await client.get(f"{API}/events/{free[1].id}/live/feedback", headers=h)).json()
    assert body["benchmark"] is None

    assert await fb.refresh(session, NOW) is not None
    assert await fb.refresh(session, NOW + timedelta(hours=1)) is None          # fresh: not counted again
    assert await fb.refresh(session, NOW + timedelta(hours=25)) is not None     # a day on: counted again
    rows = dict((await session.execute(select(DiscoverStats.name, DiscoverStats.value)
                                       .where(DiscoverStats.name.like("fb_bench.%")))).all())
    assert rows["fb_bench.free.median"] == 500 and rows["fb_bench.free.sample"] == 3

    # Under 20 events: the median, but no verdict.
    body = (await client.get(f"{API}/events/{free[1].id}/live/feedback", headers=h)).json()
    assert body["benchmark"] == {"median_pct": 50.0, "kind": "free", "sample": 3, "rate_pct": 25.0, "verdict": None}

    monkeypatch.setattr(fb, "MIN_SAMPLE", 1)
    got = lambda e: client.get(f"{API}/events/{e.id}/live/feedback", headers=h)  # noqa: E731
    assert (await got(free[0])).json()["benchmark"]["verdict"] == "good"       # 50 vs 50
    assert (await got(free[1])).json()["benchmark"]["verdict"] == "low"        # 25 vs 50
    b = (await got(paid)).json()["benchmark"]
    assert b["kind"] == "paid" and b["median_pct"] == 75.0 and b["verdict"] == "good"


async def test_verdict_bands(session):
    assert fb.verdict(40.0, 40.0, 20) == "good"
    assert fb.verdict(30.0, 40.0, 20) == "average"
    assert fb.verdict(29.9, 40.0, 20) == "low"
    assert fb.verdict(90.0, 40.0, 19) is None
    assert fb.verdict(None, 40.0, 50) is None
    assert fb.verdict(10.0, None, 50) is None
