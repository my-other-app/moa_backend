"""Batch 5: what the public website's event page and events list need
(docs/scale/BATCH5.md): city, Verified tag, "N from your college", FAQ,
venue address and notes, the organiser card, the list's pager."""
from datetime import datetime, timedelta, timezone

import pytest

from app.api.closeout.models import EventStatus
from app.core import cities
from tests.conftest import auth_header

API = "/api/v1/discover"


# ─── 1. City ─────────────────────────────────────────────────────────────


async def test_the_city_is_the_one_the_address_names_last_then_the_nearest(session):
    assert cities.of(location_name="Thuruthu Coworks, Panampilly Nagar, Kochi 682036")["slug"] == "kochi"
    assert cities.of(location_name="Govt College, Payyannur, Kannur 670309")["slug"] == "kannur"
    assert cities.of(location_name="Technopark Phase 3")["slug"] == "thiruvananthapuram"
    assert cities.of(location_name="Some hall", lat=12.93, lng=77.62)["slug"] == "bengaluru"
    assert cities.of(location_name="Somewhere", lat=1.0, lng=1.0) is None
    assert cities.of(location_name="Kochi", is_online=True) is None
    # Not part of a longer word.
    assert cities.of(location_name="Palakkadu Road") is None
    # The club's own city wins, by any name; one outside the list still shows, with no page.
    assert cities.of(city="Cochin", location_name="Bengaluru")["slug"] == "kochi"
    assert cities.of(city="Shillong") == {"slug": "shillong", "name": "Shillong", "state": None, "known": False}


@pytest.fixture
async def page_world(session, make_club, make_event):
    now = datetime.now(timezone.utc)
    owner, club = await make_club(name="B5 Circuit", email="b5-owner@example.com")
    e = await make_event(
        club=club, created_by=owner, name="B5 Hack Night", event_datetime=now + timedelta(days=5),
        location_name="Koramangala Hub, Bengaluru", lat=12.93, lng=77.62, lifecycle=EventStatus.published,
    )
    await session.commit()
    return dict(owner=owner, club=club, event=e, now=now)


async def test_the_event_page_and_its_card_carry_the_city(client, page_world):
    e = page_world["event"]
    r = await client.get(f"{API}/events/{e.slug}")
    assert r.status_code == 200, r.text
    assert r.json()["event"]["city"] == {"slug": "bengaluru", "name": "Bengaluru", "state": "Karnataka", "known": True}
    r = await client.get(f"{API}/events", params={"q": "B5 Hack"})
    card = next(i for i in r.json()["items"] if i["id"] == e.id)
    assert card["city"]["slug"] == "bengaluru"
