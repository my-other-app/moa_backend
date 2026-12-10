"""Batch 13 item 1 (Figma F1.6): a club marks an event as a test, and the
platform's figures leave it out (app/api/events/test_events.py)."""
from datetime import datetime, timedelta, timezone

from app.api import admin_overview
from app.api.admin_insights import get_trends
from app.api.approvals import service as approvals
from app.api.approvals.models import RegistrationRequests
from app.api.checkins.models import CheckIns
from app.api.live import feedback_benchmark as fb
from app.api.live.models import FeedbackResponses, FeedbackSurveys
from app.api.users.models import AdminRoles
from tests.conftest import auth_header

API = "/api/v1"
NOW = datetime.now(timezone.utc)


async def _two_events(session, make_club, make_event, make_user, make_registration):
    owner, club = await make_club(name="Real Club", email="real-club@example.com")
    real = await make_event(club=club, created_by=owner, name="Real Night", event_datetime=NOW + timedelta(days=2))
    test = await make_event(club=club, created_by=owner, name="Dry Run", event_datetime=NOW + timedelta(days=2),
                            is_test=True, test_source="club")
    users = [await make_user(email=f"te-{i}@example.com") for i in range(3)]
    await make_registration(event=real, user=users[0])
    await make_registration(event=test, user=users[1])
    await make_registration(event=test, user=users[2])
    await session.commit()
    return owner, real, test


async def test_overview_and_trends_leave_test_events_out(session, make_club, make_event, make_user, make_registration):
    await _two_events(session, make_club, make_event, make_user, make_registration)
    admin_overview.reset_cache()
    data = await admin_overview._work_out(session, 30, "followers")
    assert data["totals"]["events"] == 1
    assert data["totals"]["registrations"] == 1
    assert data["today"]["registrations"] == 1
    assert [r["name"] for r in data["running"]] == ["Real Night"]
    trends = await get_trends(session, 7)
    assert trends["totals"]["events"] == 1 and trends["totals"]["registrations"] == 1


async def test_platform_requests_leave_test_events_out(session, make_club, make_event, make_user, make_registration):
    _, real, test = await _two_events(session, make_club, make_event, make_user, make_registration)
    for i, ev in enumerate((real, test, test)):
        session.add(RegistrationRequests(event_id=ev.id, full_name="Asker", email=f"asker{i}@example.com", token=f"tok{i}" * 6))
    await session.commit()
    assert (await approvals.platform_figures(session))["received"] == 1


async def test_benchmark_leaves_test_events_out(session, make_club, make_event, make_user, make_registration):
    owner, club = await make_club(name="Bench Test Club", email="bench-test@example.com")
    users = [await make_user(email=f"bt-{i}@example.com") for i in range(2)]
    for is_test in (False, True):
        ev = await make_event(club=club, created_by=owner, name="Bench", event_datetime=NOW - timedelta(days=11), is_test=is_test)
        survey = FeedbackSurveys(event_id=ev.id, auto_send=False, delay_minutes=0, questions=[], sent_at=NOW - timedelta(days=10))
        session.add(survey)
        await session.flush()
        for i, u in enumerate(users):
            reg = await make_registration(event=ev, user=u, is_attended=True)
            session.add(CheckIns(event_id=ev.id, registration_id=reg.id, checked_in_at=ev.event_datetime))
            if is_test or i == 0:
                session.add(FeedbackResponses(survey_id=survey.id, registration_id=reg.id, answers={}))
    await session.commit()
    assert (await fb.compute(session, NOW))["free"] == {"median_pct": 50.0, "sample": 1}


async def test_the_club_marks_it_and_the_summary_says_so(client, session, make_club, make_event, make_user, make_registration,
                                                         make_admin, mint_token):
    owner, real, _ = await _two_events(session, make_club, make_event, make_user, make_registration)
    h = auth_header(await mint_token(owner))
    r = await client.put(f"{API}/events/{real.id}/test", json={"is_test": True}, headers=h)
    assert r.status_code == 200, r.text
    assert r.json() == {"is_test": True, "test_source": "club"}
    summary = (await client.get(f"{API}/events/{real.id}/summary", headers=h)).json()
    assert summary["is_test"] is True and summary["test_source"] == "club"

    admin = await make_admin(email="te-admin@example.com", role=AdminRoles.owner)
    await session.commit()
    overview = (await client.get(f"{API}/admin/overview", headers=auth_header(await mint_token(admin)))).json()
    assert overview["totals"]["events"] == 0

    back = await client.put(f"{API}/events/{real.id}/test", json={"is_test": False}, headers=h)
    assert back.json() == {"is_test": False, "test_source": None}
