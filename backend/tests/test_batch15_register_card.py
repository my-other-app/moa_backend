"""Batch 15: the website's "Needs approval" register card -- decide_by,
team_max and questions_count on the public event payloads
(app/api/events/register_card.py, docs/scale/BATCH15.md)."""
import json
from datetime import datetime, timedelta, timezone

from app.api.events import register_card
from tests.conftest import auth_header

API = "/api/v1/discover"

QUESTIONS = [
    {"key": "role", "label": "You are a", "field_type": "radio", "required": True, "options": ["Student", "Working"]},
    {"key": "college", "label": "College", "field_type": "select", "required": True, "options": ["CET", "TKM"], "show_if": {"key": "role", "any_of": ["Student"]}},
    {"key": "year", "label": "Year", "field_type": "select", "required": False, "options": ["1", "2"],
     "show_if": {"key": "college", "any_of": ["CET"]}},
    {"key": "github", "label": "GitHub", "field_type": "url", "required": False},
    {"key": "why", "label": "Why?", "field_type": "textarea", "required": True},
]


async def test_decide_by_is_set_shown_kept_and_cleared_and_the_card_lines_go_out(client, session, make_club, mint_token):
    from app.api.competitions.models import Competitions
    from app.api.events.models import EventCategories

    owner, club = await make_club(name="B15 Card Club", email="b15-card@example.com")
    cat = EventCategories(name="B15 Card")
    session.add(cat)
    await session.commit()
    h = auth_header(await mint_token(owner))
    starts = (datetime.now(timezone.utc) + timedelta(days=20)).replace(microsecond=0)
    form = {
        "name": "B15 Review Night", "event_datetime": starts.isoformat(), "duration": "2",
        "has_fee": "false", "status": "published", "category_id": str(cat.id), "location_name": "Thuruthu Coworks",
        "requires_approval": "true", "additional_details": json.dumps(QUESTIONS),
    }
    # Batch 17: on or before the start (a later one is a 422).
    decide = starts - timedelta(days=5)
    made = await client.post("/api/v1/events/create", data={**form, "decide_by": decide.isoformat()}, headers=h)
    assert made.status_code in (200, 201), made.text
    event_id, slug = made.json()["id"], made.json()["slug"]
    assert datetime.fromisoformat(made.json()["decide_by"]) == decide

    info = (await client.get(f"/api/v1/events/info/{event_id}")).json()
    assert datetime.fromisoformat(info["decide_by"]) == decide
    assert info["team_max"] is None and info["questions_count"] == 3
    page = (await client.get(f"{API}/events/{slug}")).json()["event"]
    assert datetime.fromisoformat(page["decide_by"]) == decide
    assert page["team_max"] is None and page["questions_count"] == 3

    # Teams: the competition's cap, only while it is enabled.
    comp = Competitions(event_id=event_id, enabled=False, team_max=4, requirements=[], rubric=[])
    session.add(comp)
    await session.commit()
    assert (await client.get(f"/api/v1/events/info/{event_id}")).json()["team_max"] is None
    comp.enabled = True
    await session.commit()
    assert (await client.get(f"/api/v1/events/info/{event_id}")).json()["team_max"] == 4
    assert (await client.get(f"{API}/events/{slug}")).json()["event"]["team_max"] == 4

    # Left out: kept. Moved: moved. Named in clear_fields: emptied.
    r = await client.put(f"/api/v1/events/update/{event_id}", data=form, headers=h)
    assert r.status_code == 200, r.text
    assert datetime.fromisoformat(r.json()["decide_by"]) == decide
    later = decide + timedelta(days=2)
    r = await client.put(f"/api/v1/events/update/{event_id}", data={**form, "decide_by": later.isoformat()}, headers=h)
    assert datetime.fromisoformat(r.json()["decide_by"]) == later
    r = await client.put(f"/api/v1/events/update/{event_id}", data={**form, "clear_fields": "decide_by"}, headers=h)
    assert r.json()["decide_by"] is None
    assert (await client.get(f"/api/v1/events/info/{event_id}")).json()["decide_by"] is None
    assert (await client.get(f"{API}/events/{slug}")).json()["event"]["decide_by"] is None


async def test_an_event_with_no_questions_and_no_date_sends_zero_and_nulls(client, session, make_club, make_event):
    from app.api.closeout.models import EventStatus

    owner, club = await make_club(name="B15 Plain Club", email="b15-plain@example.com")
    e = await make_event(club=club, created_by=owner, name="B15 Plain", event_datetime=datetime.now(timezone.utc) + timedelta(days=3),
                         lifecycle=EventStatus.published)
    await session.commit()
    info = (await client.get(f"/api/v1/events/info/{e.id}")).json()
    assert (info["decide_by"], info["team_max"], info["questions_count"]) == (None, None, 0)
    page = (await client.get(f"{API}/events/{e.slug}")).json()["event"]
    assert (page["decide_by"], page["team_max"], page["questions_count"]) == (None, None, 0)


async def test_questions_count_leaves_out_every_question_hidden_at_the_start():
    assert register_card.questions_count(QUESTIONS) == 3
    assert register_card.questions_count([]) == 0
    assert register_card.questions_count(None) == 0
    # Sent the wire way (required_when_shown) it counts the same.
    wired = [{**q, "required": False, "required_when_shown": True} if q.get("show_if") else q for q in QUESTIONS]
    assert register_card.questions_count(wired) == 3
