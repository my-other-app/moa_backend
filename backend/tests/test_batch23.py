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
