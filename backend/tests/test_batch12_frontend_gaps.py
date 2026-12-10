"""Batch 12 item 3: the small fields the frontends still waited on.

- club F5.x: a door volunteer's `invited_at` on GET .../team;
- club F1.3: `qa.waiting` (Q&A questions waiting) on GET /events/{id}/summary;
- admin D2: `check_ins_same_day_last_week` on GET /admin/overview `today`;
- admin D14: GET /admin/support/cases?user_id= (one person's cases).
"""
from datetime import datetime, timedelta, timezone

from app.api.events.volunteer.models import Volunteer
from app.api.live.models import LiveQuestions, QuestionStatus
from app.api.users.models import AdminRoles
from tests.conftest import auth_header
from tests.support_desk_helpers import (  # noqa: F401 - fixtures
    API, _reference_fresh, ask, desk, desk_files, outbox, pushes,
)


async def _event(session, make_club, make_event, mint_token):
    owner, club = await make_club(name="Gap Club", email="gap-club@example.com")
    event = await make_event(club=club, created_by=owner, name="Gap Night", event_datetime=datetime.now(timezone.utc) + timedelta(days=2))
    await session.commit()
    return event, auth_header(await mint_token(owner))


async def test_volunteer_invited_at_and_qa_waiting(client, session, make_club, make_event, mint_token):
    event, h = await _event(session, make_club, make_event, mint_token)
    session.add(Volunteer(event_id=event.id, email="door-helper@example.com", is_approved=False))
    for status in (QuestionStatus.pending, QuestionStatus.pending, QuestionStatus.approved):
        session.add(LiveQuestions(event_id=event.id, text="When is lunch?", author_key="k", status=status))
    await session.commit()

    team = (await client.get(f"{API}/events/{event.id}/team", headers=h)).json()
    v = next(v for v in team["volunteers"] if v["email"] == "door-helper@example.com")
    assert v["invited_at"]

    summary = await client.get(f"{API}/events/{event.id}/summary", headers=h)
    assert summary.status_code == 200, summary.text
    assert summary.json()["qa"] == {"waiting": 2}


async def test_check_ins_same_day_last_week(client, session, make_admin, mint_token):
    admin = await make_admin(email="gap-admin@example.com", role=AdminRoles.owner)
    await session.commit()
    today = (await client.get(f"{API}/admin/overview", headers=auth_header(await mint_token(admin)))).json()["today"]
    assert today["check_ins_same_day_last_week"] == 0


async def test_cases_for_one_person(client, session, desk):  # noqa: F811
    mine = await ask(client, headers=desk.h["person"], subject="Mine")
    assert mine.status_code in (200, 201), mine.text
    assert (await ask(client, subject="A guest's")).status_code in (200, 201)
    url = f"{API}/admin/support/cases?tab=all"
    every = (await client.get(url, headers=desk.h["owner"])).json()
    theirs = (await client.get(f"{url}&user_id={desk.person.id}", headers=desk.h["owner"])).json()
    assert every["total"] >= 2
    assert theirs["total"] == 1 and theirs["items"][0]["subject"] == "Mine"
