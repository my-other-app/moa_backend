"""Saved events (batch 4): save, unsave, and my saved events a page at a time."""
from datetime import datetime, timedelta, timezone

from app.api.closeout.models import EventStatus
from tests.conftest import auth_header

API = "/api/v1"


async def test_save_unsave_and_page_my_saved_events(client, session, make_club, make_event, make_user, mint_token):
    owner, club = await make_club(name="Saver Club", email="saver-club@example.com")
    events = [
        await make_event(club=club, created_by=owner, name=f"Night {i}", event_datetime=datetime.now(timezone.utc) + timedelta(days=i + 1))
        for i in range(3)
    ]
    draft = await make_event(club=club, created_by=owner, name="Not yet")
    draft.lifecycle = EventStatus.draft
    me = await make_user(email="saver@example.com", username="saver")
    other = await make_user(email="other-saver@example.com", username="othersaver")
    await session.commit()
    h, oh = auth_header(await mint_token(me)), auth_header(await mint_token(other))

    for e in events:
        r = await client.put(f"{API}/events/{e.id}/save", headers=h)
        assert r.status_code == 200 and r.json() == {"event_id": e.id, "saved": True}
    # Again: still once.
    assert (await client.put(f"{API}/events/{events[0].id}/save", headers=h)).status_code == 200
    assert (await client.put(f"{API}/events/{draft.id}/save", headers=h)).status_code == 404
    assert (await client.put(f"{API}/events/999999/save", headers=h)).status_code == 404
    assert (await client.put(f"{API}/events/{events[0].id}/save")).status_code in (401, 403)

    first = (await client.get(f"{API}/users/me/saved-events", params={"limit": 2}, headers=h)).json()
    assert len(first["items"]) == 2 and first["next"]
    rest = (await client.get(f"{API}/users/me/saved-events", params={"limit": 2, "after": first["next"]}, headers=h)).json()
    seen = [i["event"]["id"] for i in first["items"] + rest["items"]]
    assert sorted(seen) == sorted(e.id for e in events) and len(set(seen)) == 3 and rest["next"] is None
    assert first["items"][0]["event"]["club"]["name"] == "Saver Club"
    # Someone else's list is their own.
    assert (await client.get(f"{API}/users/me/saved-events", headers=oh)).json()["items"] == []

    ids = (await client.get(f"{API}/users/me/saved-events/ids", params={"event_ids": [events[0].id, draft.id]}, headers=h)).json()
    assert ids == {"saved": [events[0].id]}
    assert (await client.delete(f"{API}/events/{events[0].id}/save", headers=h)).json() == {"event_id": events[0].id, "saved": False}
    assert (await client.delete(f"{API}/events/{events[0].id}/save", headers=h)).status_code == 200
    after = (await client.get(f"{API}/users/me/saved-events", headers=h)).json()["items"]
    assert events[0].id not in [i["event"]["id"] for i in after]
    # A soft-deleted event drops out of the list.
    events[1].is_deleted = True
    await session.commit()
    assert [i["event"]["id"] for i in (await client.get(f"{API}/users/me/saved-events", headers=h)).json()["items"]] == [events[2].id]
    assert (await client.get(f"{API}/users/me/saved-events", params={"after": "nonsense"}, headers=h)).status_code == 422
