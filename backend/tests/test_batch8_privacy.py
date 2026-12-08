"""Batch 8: ratings and feedback anonymous to clubs everywhere (owner, 8 Dec):
the ratings list, the MCP tool, and a name only when the guest opts in."""
from sqlalchemy import select

from app.api.events.models import EventRatingsLink
from tests.conftest import auth_header
from tests.test_mcp import call, connect, mcp_on, world  # noqa: F401  (fixtures)


async def test_the_mcp_tool_never_names_a_rater_unless_they_chose_to(client, session, world):  # noqa: F811
    rating = await session.scalar(select(EventRatingsLink).where(EventRatingsLink.review.like("Great talks%")))
    c = await connect(client, "robotics@example.com", scopes=["events:read"])
    got = await call(client, c.access_token, "list_feedback", {"event_id": rating.event_id})
    assert got["reviews"] and all(r["by"] is None for r in got["reviews"]) and "Asha" not in str(got)
    rating.show_name = True
    await session.commit()
    got = await call(client, c.access_token, "list_feedback", {"event_id": rating.event_id})
    assert [r["by"] for r in got["reviews"]] == ["Asha K."]


async def test_a_rating_with_show_my_name_shows_a_short_name_to_the_club(client, session, make_club, make_event, make_user,
                                                                         make_registration, mint_token):
    from datetime import datetime, timedelta, timezone

    owner, club = await make_club(name="Anon Club", email="anon-club@example.com")
    event = await make_event(club=club, created_by=owner, event_datetime=datetime.now(timezone.utc) - timedelta(days=2), duration=2.0)
    a, b = await make_user(email="rater-a@example.com"), await make_user(email="rater-b@example.com")
    a.full_name, b.full_name = "Meera Nair", "Kiran Das"
    for u in (a, b):
        await make_registration(event=event, user=u, is_paid=True)
    await session.commit()
    assert (await client.post(f"/api/v1/events/rate/{event.id}", json={"rating": 5, "review": "Superb", "show_name": True},
                              headers=auth_header(await mint_token(a)))).status_code == 200
    assert (await client.post(f"/api/v1/events/rate/{event.id}", json={"rating": 3, "review": "Fine"},
                              headers=auth_header(await mint_token(b)))).status_code == 200
    items = (await client.get(f"/api/v1/events/ratings/{event.id}", headers=auth_header(await mint_token(owner)))).json()["items"]
    assert {i["review"]: i["name"] for i in items} == {"Superb": "Meera N.", "Fine": None}
    assert all(i["user"] is None for i in items) and "rater-" not in str(items) and "Kiran" not in str(items)
