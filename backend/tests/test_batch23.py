"""Batch 23: the app's and admin's further asks (docs/scale/BATCH23.md)."""
from __future__ import annotations

import uuid

from tests.test_topics_discover import scene  # noqa: F401  (fixture)

DISCOVER = "/api/v1/discover"


async def test_events_take_several_topics(client, scene):  # noqa: F811
    e = scene["e"]
    names = lambda body: sorted(i["name"] for i in body["items"])  # noqa: E731
    dev, arts = scene["dev"].slug, scene["arts"].slug
    one = (await client.get(f"{DISCOVER}/events", params={"topic": arts})).json()
    assert names(one) == sorted([e["sketch"].name, e["mixed"].name])
    both = (await client.get(f"{DISCOVER}/events", params={"topic": f"{dev},{arts}"})).json()
    repeated = (await client.get(f"{DISCOVER}/events", params=[("topic", dev), ("topic", arts)])).json()
    want = sorted([e["hack"].name, e["ctf"].name, e["sketch"].name, e["mixed"].name])
    assert names(both) == want and names(repeated) == want


async def test_club_cards_say_if_the_reader_follows(client, session, make_club, make_user, mint_token):
    from app.api.clubs.models import ClubUsersLink
    from tests.conftest import auth_header

    _, a = await make_club(name="Followed B23", email=f"f23-{uuid.uuid4().hex[:6]}@example.com")
    _, b = await make_club(name="Not Followed B23", email=f"n23-{uuid.uuid4().hex[:6]}@example.com")
    reader = await make_user(email=f"r23-{uuid.uuid4().hex[:6]}@example.com")
    session.add(ClubUsersLink(club_id=a.id, user_id=reader.id, is_following=True))
    await session.commit()
    body = (await client.get(f"{DISCOVER}/clubs", params={"radius_km": 0}, headers=auth_header(await mint_token(reader)))).json()
    got = {i["id"]: i["is_following"] for i in body["items"]}
    assert got[a.id] is True and got[b.id] is False
    out = (await client.get(f"{DISCOVER}/clubs", params={"radius_km": 0})).json()
    assert all(i["is_following"] is None for i in out["items"])


async def test_saved_search_alerts(client, session, scene, make_user, mint_token, monkeypatch):  # noqa: F811
    from sqlalchemy import select

    from app.api.notifications.models import Notifications
    from app.api.saved_searches import service as saved
    from app.api.saved_searches.models import SavedSearches
    from tests.conftest import auth_header

    reader = await make_user(email=f"ss-{uuid.uuid4().hex[:6]}@example.com")
    h = auth_header(await mint_token(reader))
    base = "/api/v1/saved-searches"
    assert (await client.post(base, json={"q": "hack"}, headers=h)).json()["error_code"] == "TOPIC_OR_PLACE_REQUIRED"
    assert (await client.post(base, json={"topics": ["nope-topic"]}, headers=h)).status_code == 422
    mine = await client.post(base, json={"topics": [scene["dev"].slug], "q": "capture", "price": "free"}, headers=h)
    assert mine.status_code == 201, mine.text
    other = await client.post(base, json={"topics": [scene["arts"].slug]}, headers=h)
    assert other.status_code == 201
    assert len((await client.get(base, headers=h)).json()["items"]) == 2

    ctf = scene["e"]["ctf"]
    assert await saved.match_event(session, ctf.id) == 1
    lines = (await session.scalars(select(Notifications).where(Notifications.user_id == reader.id, Notifications.type == "saved_search"))).all()
    assert len(lines) == 1 and lines[0].event_id == ctf.id
    # Idempotent, and at most one a day per search.
    assert await saved.match_event(session, ctf.id) == 0
    assert await saved.match_event(session, scene["e"]["hack"].id) == 0  # "capture" not in it; and the dev search was told today
    row = await session.scalar(select(SavedSearches).where(SavedSearches.id == uuid.UUID(mine.json()["id"])))
    assert row.last_event_id == ctf.id

    monkeypatch.setattr(saved, "MAX_PER_USER", 2)
    assert (await client.post(base, json={"topics": [scene["dev"].slug]}, headers=h)).status_code == 409
    assert (await client.delete(f"{base}/{mine.json()['id']}", headers=h)).status_code == 200
    assert (await client.delete(f"{base}/{mine.json()['id']}", headers=h)).status_code == 404
