"""Batch 8: a speaker's rating (session feedback, else event ratings; hidden
under 3) and "Message the speaker" into the hosting club's inbox."""
from sqlalchemy import func, select

from app.api.agenda.models import AgendaItems
from app.api.club_mailbox.models import ClubMailMessages, ClubMailThreads
from app.api.events.models import EventRatingsLink, Events
from app.api.live.models import FeedbackResponses, FeedbackSurveys
from tests.test_speakers import API, _create, _days, _info, world  # noqa: F401  (fixture)


async def _past(session, event_id):
    e = await session.get(Events, event_id)
    e.event_datetime = _days(-3)
    await session.commit()
    return e


async def test_a_speakers_rating_comes_from_their_sessions_and_hides_under_three(client, session, world, make_user, make_registration):  # noqa: F811
    eid = await _create(client, world, [{"name": "Dr. Rao"}, {"name": "Meera Iyer"}])
    info = await _info(client, eid)
    rao, meera = info["Dr. Rao"]["profile_slug"], info["Meera Iyer"]["profile_slug"]
    e = await _past(session, eid)
    talk = AgendaItems(event_id=eid, starts_at=e.event_datetime, title="Robots", speaker="  dr.  RAO ")
    session.add(talk)
    await session.flush()
    survey = FeedbackSurveys(event_id=eid, questions=[
        {"key": "overall", "kind": "rating", "label": "Overall?"},
        {"key": "robots", "kind": "rating", "label": "The robots talk?", "session_id": str(talk.id)},
    ])
    session.add(survey)
    await session.flush()
    regs = []
    for n in range(3):
        u = await make_user(email=f"b8-spk-{n}@example.com")
        regs.append((u, await make_registration(event=e, user=u, is_paid=True)))
    session.add(FeedbackResponses(survey_id=survey.id, registration_id=regs[0][1].id, answers={"robots": 5, "overall": 1}))
    session.add(FeedbackResponses(survey_id=survey.id, registration_id=regs[1][1].id, answers={"robots": 4}))
    await session.commit()
    page = (await client.get(f"{API}/speakers/{rao}")).json()
    assert page["rating"] is None and page["can_message"] is True  # two ratings: hidden
    session.add(FeedbackResponses(survey_id=survey.id, registration_id=regs[2][1].id, answers={"robots": 3}))
    await session.commit()
    assert (await client.get(f"{API}/speakers/{rao}")).json()["rating"] == {"average": 4.0, "count": 3, "source": "sessions"}

    # Meera has no rated session: the event's star ratings stand in.
    for u, _ in regs:
        session.add(EventRatingsLink(event_id=eid, user_id=u.id, rating=4.0))
    await session.commit()
    assert (await client.get(f"{API}/speakers/{meera}")).json()["rating"] == {"average": 4.0, "count": 3, "source": "events"}


async def test_message_the_speaker_lands_in_the_clubs_inbox_tagged_and_rate_limited(client, session, world):  # noqa: F811
    eid = await _create(client, world, [{"name": "Dr. Rao"}])
    rao = await _info(client, eid)
    slug, pid = rao["Dr. Rao"]["profile_slug"], rao["Dr. Rao"]["speaker_profile_id"]
    body = {"message": "Could you share your slides?", "subject": "Slides"}
    assert (await client.post(f"{API}/speakers/{slug}/message", json=body)).status_code == 401
    r = await client.post(f"{API}/speakers/{slug}/message", json=body, headers=world.fan_h)
    assert r.status_code == 200, r.text
    assert r.json()["club"]["id"] == world.club_a.id and r.json()["event_id"] == eid
    t = await session.scalar(select(ClubMailThreads).where(ClubMailThreads.speaker_profile_id == pid))
    assert t.club_id == world.club_a.id and t.folder == "inbox" and t.unread_count == 1 and "Slides" in t.subject
    m = await session.scalar(select(ClubMailMessages).where(ClubMailMessages.thread_id == t.id))
    assert m.reply_to == "spk-fan@example.com" and "slides" in m.text_body
    wrong = await client.post(f"{API}/speakers/{slug}/message", json={**body, "event_id": eid + 999}, headers=world.fan_h)
    assert wrong.status_code == 404
    codes = [(await client.post(f"{API}/speakers/{slug}/message", json=body, headers=world.fan_h)).status_code for _ in range(5)]
    assert 429 in codes
    n = await session.scalar(select(func.count()).select_from(ClubMailThreads).where(ClubMailThreads.speaker_profile_id == pid))
    assert n <= 5
