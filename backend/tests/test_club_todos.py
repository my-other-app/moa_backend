"""The overview's to-dos (club O5): door volunteers confirmed, reminder scheduled."""
from datetime import datetime, timedelta, timezone

import pytest

from app.api.emails.models import EmailStage, EmailTemplates, MessageKind, Messages
from app.api.events.volunteer.models import Volunteer
from tests.conftest import auth_header

NOW = datetime.now(timezone.utc)


@pytest.fixture
async def world(session, make_club, make_event, make_user, mint_token):
    owner, club = await make_club(name="Todo Club", email="todo-club@example.com")
    event = await make_event(club=club, created_by=owner, name="Todo Night", event_datetime=NOW + timedelta(days=3), duration=3.0)
    vani = await make_user(email="vani-todo@example.com")
    ravi = await make_user(email="ravi-todo@example.com")
    stranger = await make_user(email="stranger-todo@example.com")
    session.add(Volunteer(email=vani.email, user_id=vani.id, event_id=event.id, is_approved=True, can_check_in=True))
    session.add(Volunteer(email=ravi.email, user_id=ravi.id, event_id=event.id, is_approved=True, can_check_in=True))
    # Merch only: not a door volunteer, not counted.
    session.add(Volunteer(email="merch-todo@example.com", event_id=event.id, is_approved=True, can_check_in=False, can_merch=True))
    await session.commit()
    return {
        "event": event, "club": auth_header(await mint_token(owner)),
        "vani": auth_header(await mint_token(vani)), "stranger": auth_header(await mint_token(stranger)),
    }


async def _summary(client, world):
    response = await client.get(f"/api/v1/events/{world['event'].id}/summary", headers=world["club"])
    assert response.status_code == 200, response.text
    return response.json()


async def test_volunteers_confirm_and_the_overview_counts_them(client, world):
    event_id = world["event"].id
    assert (await _summary(client, world))["volunteers"] == {"needed": 2, "confirmed": 0}

    ok = await client.post(f"/api/v1/events/volunteer/confirm/{event_id}", headers=world["vani"])
    assert ok.status_code == 200, ok.text
    # The confirm drops the overview's 5 s copy: the count moves at once.
    assert (await _summary(client, world))["volunteers"] == {"needed": 2, "confirmed": 1}

    nope = await client.post(f"/api/v1/events/volunteer/confirm/{event_id}", headers=world["stranger"])
    assert nope.status_code == 404 and nope.json()["error_code"] == "NOT_A_VOLUNTEER"

    listed = await client.get(f"/api/v1/events/volunteer/list/{event_id}", headers=world["club"])
    confirmed = {v["email"]: v["confirmed_at"] for v in listed.json()}
    assert confirmed["vani-todo@example.com"] and confirmed["ravi-todo@example.com"] is None

    back = await client.delete(f"/api/v1/events/volunteer/confirm/{event_id}", headers=world["vani"])
    assert back.status_code == 200


async def test_counts_without_the_cache(session, world):
    from app.api.events.volunteer import service

    assert await service.set_confirmed(session, world["event"].id, (await _user(session, "vani-todo@example.com")).id, True) == 1
    await session.commit()
    assert await service.door_volunteer_counts(session, world["event"].id) == {"needed": 2, "confirmed": 1}


async def _user(session, email):
    from sqlalchemy import select

    from app.api.users.models import Users

    return await session.scalar(select(Users).where(Users.email == email))


async def test_reminder_scheduled_until_it_is_sent(session, world):
    from app.api.analytics.service import _next_reminder

    event = world["event"]
    assert await _next_reminder(session, event, NOW) is None
    template = EmailTemplates(
        club_id=event.club_id, event_id=event.id, stage=EmailStage.REMINDER, name="Reminder", subject="Tomorrow",
        trigger={"mode": "BEFORE_START", "minutes": 1440}, enabled=True,
    )
    session.add(template)
    await session.commit()
    due = await _next_reminder(session, event, NOW)
    assert due is not None and due["scheduled_at"].startswith((event.event_datetime - timedelta(days=1)).strftime("%Y-%m-%d"))

    session.add(Messages(event_id=event.id, kind=MessageKind.TEMPLATE, template_id=template.id, body=""))
    await session.commit()
    assert await _next_reminder(session, event, NOW) is None


async def test_no_door_volunteers_is_null(session, make_club, make_event):
    from app.api.events.volunteer import service

    owner, club = await make_club(name="Empty Club", email="empty-todo@example.com")
    event = await make_event(club=club, created_by=owner, name="Quiet", event_datetime=NOW + timedelta(days=3), duration=1.0)
    assert await service.door_volunteer_counts(session, event.id) is None
