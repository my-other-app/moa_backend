"""Batch 8, app gaps: D9 the attended recap on /events/info, D11 "What stood
out?" chips on ratings, and the native feedback form (E15-E18) for a
signed-in app user, choice questions included."""
from datetime import datetime, timedelta, timezone

import pytest

from app.api.checkins.models import CheckIns
from app.api.club_ops.models import CompetitionPlacings
from app.api.competitions.models import CompetitionTeamMembers, CompetitionTeams, Competitions
from app.api.live.models import FeedbackResponses, FeedbackSurveys
from tests.conftest import auth_header

API = "/api/v1"


@pytest.fixture
async def past(session, make_club, make_event, make_user, make_registration, mint_token):
    owner, club = await make_club(name="Recap Club", email="recap-club@example.com")
    club.listed = True
    event = await make_event(club=club, created_by=owner, name="Hack Night", event_datetime=datetime.now(timezone.utc) - timedelta(days=2),
                             duration=3.0)
    me, other = await make_user(email="recap-me@example.com"), await make_user(email="recap-other@example.com")
    at = event.event_datetime + timedelta(minutes=20)
    mine = await make_registration(event=event, user=me, is_paid=True, is_attended=True, attended_on=at)
    theirs = await make_registration(event=event, user=other, is_paid=True, is_attended=True, attended_on=at)
    for reg in (mine, theirs):
        session.add(CheckIns(event_id=event.id, registration_id=reg.id, checked_in_at=at))
    comp = Competitions(event_id=event.id, enabled=True)
    session.add(comp)
    await session.flush()
    bots, owls = CompetitionTeams(competition_id=comp.id, name="Bots"), CompetitionTeams(competition_id=comp.id, name="Owls")
    session.add_all([bots, owls])
    await session.flush()
    session.add(CompetitionTeamMembers(competition_id=comp.id, team_id=bots.id, registration_id=mine.id))
    session.add(CompetitionPlacings(competition_id=comp.id, team_id=owls.id, position=1))
    session.add(CompetitionPlacings(competition_id=comp.id, team_id=bots.id, position=2))
    await session.commit()
    return {"event": event, "mine": mine, "h": auth_header(await mint_token(me)), "owner_h": auth_header(await mint_token(owner)),
            "other_h": auth_header(await mint_token(other)), "bots": bots, "owner": owner}


async def test_d9_recap_and_d11_chips_on_a_past_event(client, session, past):
    body = (await client.get(f"{API}/events/info/{past['event'].id}", headers=past["h"])).json()
    recap = body["recap"]
    assert recap["checked_in_at"] and recap["team"] == {"id": past["bots"].id, "name": "Bots"} and recap["show_ups"] == 2
    assert [(w["position"], w["team"]["name"], w["yours"]) for w in recap["winners"]] == [(1, "Owls", False), (2, "Bots", True)]
    assert "published_at" in body  # batch 8, item 11
    assert body["rating_chips"][:3] == ["Problem statements", "Mentors", "Judging"]  # a competition: the hackathon list
    assert (await client.get(f"{API}/events/info/{past['event'].id}")).json()["recap"] is None  # nobody signed in

    bad = await client.post(f"{API}/events/rate/{past['event'].id}", json={"rating": 5, "tags": ["Free beer"]}, headers=past["h"])
    assert bad.status_code == 422
    ok = await client.post(f"{API}/events/rate/{past['event'].id}", json={"rating": 5, "tags": ["Judging", "Mentors"]}, headers=past["h"])
    assert ok.status_code == 200, ok.text
    assert ok.json()["tags"] == ["Mentors", "Judging"]
    await client.post(f"{API}/events/rate/{past['event'].id}", json={"rating": 4, "tags": ["Mentors"]}, headers=past["other_h"])
    counts = (await client.get(f"{API}/events/ratings/{past['event'].id}/chips", headers=past["owner_h"])).json()["chips"]
    assert {c["chip"]: c["count"] for c in counts}["Mentors"] == 2 and {c["chip"]: c["count"] for c in counts}["Judging"] == 1
    assert (await client.get(f"{API}/events/ratings/{past['event'].id}/chips", headers=past["h"])).status_code in (401, 403)


async def test_the_app_reads_and_answers_its_own_feedback_form(client, session, past):
    eid = past["event"].id
    assert (await client.get(f"{API}/events/{eid}/my-feedback", headers=past["h"])).status_code == 404  # no survey yet
    survey = FeedbackSurveys(event_id=eid, auto_send=True, delay_minutes=0, questions=[
        {"key": "overall", "kind": "rating", "label": "Overall?"},
        {"key": "nps", "kind": "nps", "label": "Recommend?"},
        {"key": "liked", "kind": "choice", "label": "Liked?", "options": ["Food", "Talks"], "multiple": True},
        {"key": "said", "kind": "text", "label": "Anything else?"},
    ])
    session.add(survey)
    await session.commit()
    assert (await client.get(f"{API}/events/{eid}/my-feedback")).status_code == 401
    form = (await client.get(f"{API}/events/{eid}/my-feedback", headers=past["h"])).json()
    assert [q["kind"] for q in form["questions"]] == ["rating", "nps", "choice", "text"]
    assert form["submitted"] is False and form["show_name"] is False and form["registration_id"] == str(past["mine"].id)
    r = await client.post(f"{API}/events/{eid}/my-feedback", json={"answers": {"overall": 5, "nps": 9, "liked": ["Talks", "Nope"],
                                                                               "said": "Great"}}, headers=past["h"])
    assert r.status_code == 200, r.text
    row = (await session.execute(FeedbackResponses.__table__.select().where(FeedbackResponses.registration_id == past["mine"].id))).one()
    assert row.answers == {"overall": 5, "nps": 9, "liked": ["Talks"], "said": "Great"} and row.show_name is False
    again = (await client.get(f"{API}/events/{eid}/my-feedback", headers=past["h"])).json()
    assert again["submitted"] is True and again["answers"]["liked"] == ["Talks"]


async def test_events_info_carries_published_at(client, session, make_club, make_event):
    owner, club = await make_club(name="Pub Club", email="b8-pub@example.com")
    event = await make_event(club=club, created_by=owner, name="Pub Night")
    await session.commit()
    await session.refresh(event)
    body = (await client.get(f"{API}/events/info/{event.id}")).json()
    assert body["published_at"] and body["published_at"][:10] == event.published_at.isoformat()[:10]


async def test_season_figures_name_the_open_door(client, session, make_club, make_event, mint_token):
    from app.api.checkins.models import Doors

    owner, club = await make_club(name="Door Club", email="b8-door@example.com")
    event = await make_event(club=club, created_by=owner, name="Door Night", event_datetime=datetime.now(timezone.utc) + timedelta(minutes=20))
    session.add_all([Doors(event_id=event.id, name="Gate B", sort_order=2), Doors(event_id=event.id, name="Gate A", sort_order=1),
                     Doors(event_id=event.id, name="Old", sort_order=0, active=False)])
    await session.commit()
    f = (await client.get(f"{API}/clubs/events/figures", headers=auth_header(await mint_token(owner)))).json()
    (row,) = [d for d in f["attention"]["doors_open"] if d["id"] == event.id]
    assert row["door"] == "Gate A" and row["doors"] == ["Gate A", "Gate B"]
