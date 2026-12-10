"""Batch 13 (club F3.5): decisions per day and "For next time"."""
from datetime import datetime, timedelta, timezone

from app.api.approvals import decisions
from app.api.approvals.models import APPROVED, DECLINED, LAPSED, PENDING, RegistrationRequests
from tests.conftest import auth_header

IST = timezone(timedelta(hours=5, minutes=30))


async def test_decisions_per_day_and_next_time(client, session, make_club, make_event, mint_token):
    owner, club = await make_club(name="Decide Club", email="decide-owner@example.com")
    start = datetime(2026, 12, 20, 18, 0, tzinfo=IST)
    event = await make_event(club=club, created_by=owner, name="Decide Night", event_datetime=start, duration=3.0)
    day1 = datetime(2026, 12, 10, 10, 0, tzinfo=IST)
    day2 = datetime(2026, 12, 18, 23, 30, tzinfo=IST)  # 18:00 UTC: still the 18th in India
    rows = [
        (APPROVED, day1, 2), (DECLINED, day1, 4), (LAPSED, day2, 30), (APPROVED, day2, 50), (DECLINED, day2, 6),
    ]
    for i, (status, at, hrs) in enumerate(rows):
        session.add(RegistrationRequests(event_id=event.id, full_name=f"P{i}", email=f"dec{i}@example.com", token=f"dtok{i}" * 6,
                                         status=status, submitted_at=at - timedelta(hours=hrs), decided_at=at))
    session.add(RegistrationRequests(event_id=event.id, full_name="Held", email="dec-held@example.com", token="dheld" * 8,
                                     status=PENDING, decision="approve", decision_at=day1))
    await session.commit()

    out = await decisions.by_day(session, event)
    assert out["series"] == [
        {"day": "2026-12-10", "confirmed": 1, "declined": 1, "held": 1},
        {"day": "2026-12-18", "confirmed": 2, "declined": 1, "held": 0},
    ]
    i = out["insight"]
    assert i["decisions"] == 5 and i["busiest_day"] == {"day": "2026-12-18", "decisions": 3}
    assert i["median_hours"] == 6.0 and i["late_share_pct"] == 60
    assert "18 Dec" in i["text"] and "6 hours" in i["text"] and "60%" in i["text"]

    r = await client.get(f"/api/v1/events/registration/{event.id}/requests/decisions", headers=auth_header(await mint_token(owner)))
    assert r.status_code == 200 and r.json()["series"][1]["confirmed"] == 2


async def test_no_decisions_yet(session, make_club, make_event):
    owner, club = await make_club(name="Quiet Club", email="quiet-owner@example.com")
    event = await make_event(club=club, created_by=owner, name="Quiet Night")
    out = await decisions.by_day(session, event)
    assert out["series"] == [] and out["insight"]["busiest_day"] is None and out["insight"]["text"] is None
