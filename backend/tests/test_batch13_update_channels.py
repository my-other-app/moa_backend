"""Batch 13 (club F4.x): Food & breaks, "not in yet", WhatsApp/email channels,
read rate and bounces per update, drafts, pushes left today, keyset pages."""
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.api.checkins.models import CheckInVia, CheckIns
from app.api.live import service as live
from app.api.live.models import LiveUpdates
from app.api.notifications.models import NotificationStatus, Notifications
from app.api.users.models import UserDeviceTokens
from tests.conftest import auth_header

NOW = datetime.now(timezone.utc)


@pytest.fixture
async def world(client, session, make_club, make_event, make_user, make_registration, mint_token, monkeypatch):
    import app.core.notifications.service as push_mod

    async def fake_push(*args, **kwargs):
        return len(kwargs.get("user_ids") or (args[1] if len(args) > 1 else []))

    monkeypatch.setattr(push_mod, "send_notification_to_users", fake_push)
    monkeypatch.setattr("app.core.notifications.triggers.send_notification_to_users", fake_push)
    owner, club = await make_club(name="Updates Club", email="upd-owner@example.com")
    event = await make_event(club=club, created_by=owner, name="Update Night", event_datetime=NOW + timedelta(hours=1), duration=3.0)
    users = [await make_user(email=f"u{i}-upd@example.com") for i in range(3)]
    regs = [await make_registration(event=event, user=u, full_name=f"Guest {i}") for i, u in enumerate(users)]
    session.add(CheckIns(event_id=event.id, registration_id=regs[0].id, via=CheckInVia.gate, checked_in_at=NOW, door_label="Gate A"))
    session.add(UserDeviceTokens(user_id=users[1].id, fcm_token="t1", platform="android"))
    await session.commit()
    return {"h": auth_header(await mint_token(owner)), "event": event, "users": users, "regs": regs}


def _base(world):
    return f"/api/v1/events/{world['event'].id}/live/updates"


async def test_food_to_not_in_yet_reaches_the_others_and_counts_reads(client, session, world):
    base, h = _base(world), world["h"]
    reach = (await client.get(f"{base}/reach?audience=not_checked_in&channels=push,email", headers=h)).json()
    assert reach["audience"] == "not_checked_in" and set(reach["channels"]) == {"push", "email"}
    assert sum(reach["reach"].values()) == 2  # the two not in yet, each on one channel

    r = await client.post(base, json={"kind": "food", "text": "Lunch is out in the hall", "audience": "not_checked_in",
                                       "channels": ["push", "email"]}, headers=h)
    assert r.status_code == 201, r.text
    out = r.json()
    assert out["kind"] == "food" and out["audience"] == "not_checked_in" and out["status"] == "sent"
    assert out["recipients"] == 2 and set(out["channels"]) == {"push", "email"} and sum(out["reach"].values()) == 2

    lines = list((await session.scalars(select(Notifications).where(Notifications.event_id == world["event"].id))).all())
    assert {n.user_id for n in lines} == {world["users"][1].id, world["users"][2].id}
    lines[0].status = NotificationStatus.read
    await session.commit()

    page = (await client.get(base, headers=h)).json()
    assert page["audience"]["not_checked_in"] == 2
    item = page["items"][0]
    assert item["app_lines"] == 2 and item["read"]["app"] == 1 and item["read"]["rate_pct"] == 50
    assert item["email"] is not None and item["bounced"] == 0
    assert page["pushes"]["per_day"] >= page["pushes"]["left_today"] >= 0 and page["drafts"] == []


async def test_old_shape_still_works(client, session, world):
    r = await client.post(_base(world), json={"kind": "room", "text": "Demos move to Lab 3B"}, headers=world["h"])
    assert r.status_code == 201 and r.json()["audience"] == "checked_in" and r.json()["channels"] == ["push"]
    assert (await client.post(_base(world), json={"kind": "lunch", "text": "nope"}, headers=world["h"])).status_code == 422


async def test_a_draft_is_kept_changed_sent_or_thrown_away(client, session, world):
    base, h = _base(world), world["h"]
    d = await client.post(f"{base}/drafts", json={"kind": "general", "text": "Raffle at 8", "audience": "registered"}, headers=h)
    assert d.status_code == 201 and d.json()["status"] == "draft" and d.json()["recipients"] == 0
    did = d.json()["id"]
    assert (await session.scalar(select(Notifications.id).where(Notifications.event_id == world["event"].id))) is None

    p = await client.patch(f"{base}/drafts/{did}", json={"kind": "food", "text": "Raffle and snacks at 8", "audience": "registered"}, headers=h)
    assert p.status_code == 200 and p.json()["kind"] == "food" and p.json()["text"] == "Raffle and snacks at 8"
    page = (await client.get(base, headers=h)).json()
    assert [x["id"] for x in page["drafts"]] == [did] and page["items"] == []
    feed = (await client.get(f"/api/v1/events/{world['event'].id}/live")).json()
    assert feed["banner"] is None and feed["updates"] == []

    s = await client.post(f"{base}/drafts/{did}/send", headers=h)
    assert s.status_code == 200 and s.json()["status"] == "sent" and s.json()["recipients"] == 3
    assert (await client.post(f"{base}/drafts/{did}/send", headers=h)).status_code == 404
    page = (await client.get(base, headers=h)).json()
    assert page["drafts"] == [] and [x["id"] for x in page["items"]] == [did]

    d2 = (await client.post(f"{base}/drafts", json={"text": "Not this one"}, headers=h)).json()["id"]
    assert (await client.delete(f"{base}/drafts/{d2}", headers=h)).status_code == 204
    assert (await session.get(LiveUpdates, __import__("uuid").UUID(d2))) is None


async def test_updates_page_by_keyset(client, session, world):
    for i in range(3):
        await live.push_update(session, world["event"], "general", f"Note number {i}", "checked_in")
    rows, nxt = await live.list_updates_page(session, world["event"], None, limit=2)
    assert len(rows) == 2 and nxt
    more, last = await live.list_updates_page(session, world["event"], nxt, limit=2)
    assert len(more) == 1 and last is None
    assert {r["id"] for r in rows}.isdisjoint({r["id"] for r in more})
    assert (await client.get(f"{_base(world)}?before=junk", headers=world["h"])).status_code == 422
