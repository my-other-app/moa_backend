"""The club's events list: what a row carries, the scopes and sorts, and the season figures above it."""
from datetime import datetime, timedelta, timezone

import pytest

from app.api.checkins.models import CheckInVia, CheckIns
from app.api.closeout.models import EventStatus
from tests.conftest import auth_header

NOW = datetime.now(timezone.utc)


@pytest.fixture
async def world(client, session, make_club, make_event, make_user, make_registration, mint_token):
    owner, club = await make_club(name="Circuit Society", email="list@example.com")
    soon = await make_event(club=club, created_by=owner, name="Hack Night 04", event_datetime=NOW + timedelta(days=2), duration=3.0, location_name="Lab 3", has_fee=True, reg_fee=100)
    soon.max_participants = 3
    soon.reg_enddate = NOW + timedelta(hours=20)
    later = await make_event(club=club, created_by=owner, name="Annual Summit", event_datetime=NOW + timedelta(days=20), duration=6.0)
    draft = await make_event(club=club, created_by=owner, name="Sketch", event_datetime=NOW + timedelta(days=3), duration=2.0, lifecycle=EventStatus.draft)
    done = await make_event(club=club, created_by=owner, name="Hack Night 03", event_datetime=NOW - timedelta(days=30), duration=3.0)
    users = [await make_user(email=f"u{i}-list@example.com") for i in range(4)]
    for u in users[:2]:
        await make_registration(event=soon, user=u, full_name=u.email, is_paid=True, paid_amount=100, actual_amount=100)
    r3 = await make_registration(event=done, user=users[2], full_name="Came")
    await make_registration(event=done, user=users[3], full_name="Did not")
    session.add(CheckIns(event_id=done.id, registration_id=r3.id, via=CheckInVia.gate, checked_in_at=NOW - timedelta(days=30), door_label="Gate A"))
    soon.page_views = 50
    await session.commit()
    return {"h": auth_header(await mint_token(owner)), "soon": soon, "later": later, "draft": draft, "done": done}


async def test_a_row_carries_what_the_organiser_checks_it_for(client, world):
    rows = (await client.get("/api/v1/clubs/events/list?scope=upcoming", headers=world["h"])).json()["items"]
    assert [r["name"] for r in rows] == ["Hack Night 04", "Annual Summit"]  # soonest first, the draft left out
    soon = rows[0]
    assert soon["registration_count"] == 2 and soon["max_participants"] == 3 and soon["registration_open"] is True
    assert soon["collected"] == 200.0 and soon["outstanding"] == 0.0 and soon["checked_in"] == 0 and soon["door_open"] is False  # two days out: the gate is not open yet
    assert soon["ends_at"]

    past = (await client.get("/api/v1/clubs/events/list?scope=past", headers=world["h"])).json()["items"]
    assert [r["name"] for r in past] == ["Hack Night 03"]
    assert past[0]["checked_in"] == 1 and past[0]["registration_open"] is False and past[0]["door_open"] is False

    drafts = (await client.get("/api/v1/clubs/events/list?scope=draft", headers=world["h"])).json()["items"]
    assert [r["name"] for r in drafts] == ["Sketch"] and drafts[0]["registration_open"] is False

    everything = (await client.get("/api/v1/clubs/events/list?scope=all&sort=registered", headers=world["h"])).json()
    assert everything["total"] == 4 and [r["name"] for r in everything["items"]][:2] == ["Hack Night 04", "Hack Night 03"]
    viewed = (await client.get("/api/v1/clubs/events/list?scope=all&sort=viewed", headers=world["h"])).json()["items"]
    assert viewed[0]["name"] == "Hack Night 04"
    assert (await client.get("/api/v1/clubs/events/list?scope=whatever", headers=world["h"])).status_code == 422

    # The old switch still answers.
    assert [r["name"] for r in (await client.get("/api/v1/clubs/events/list?is_ended=true", headers=world["h"])).json()["items"]] == ["Hack Night 03"]
    found = (await client.get("/api/v1/clubs/events/list?scope=all&search=summit", headers=world["h"])).json()["items"]
    assert [r["name"] for r in found] == ["Annual Summit"]


async def test_the_figures_above_the_list(client, session, world):
    f = (await client.get("/api/v1/clubs/events/figures", headers=world["h"])).json()
    assert f["upcoming"] == 2 and f["next_event"]["name"] == "Hack Night 04"
    assert f["registered"] == 2 and f["capacity"] == 3 and f["collected"] == 200.0
    assert f["past"] == 1 and f["drafts"] == 1
    a = f["attention"]
    assert [x["name"] for x in a["closing_soon"]] == ["Hack Night 04"]
    assert [x["name"] for x in a["unmarked"]] == []  # someone was checked in
    assert [x["name"] for x in a["stale_drafts"]] == ["Sketch"]

    # Full up: registration shuts and the closing-soon note goes with it.
    world["soon"].max_participants = 2
    await session.commit()
    f = (await client.get("/api/v1/clubs/events/figures", headers=world["h"])).json()
    assert f["attention"]["closing_soon"] == []
    row = next(r for r in (await client.get("/api/v1/clubs/events/list?scope=upcoming", headers=world["h"])).json()["items"] if r["name"] == "Hack Night 04")
    assert row["registration_open"] is False


async def test_an_event_can_be_created_as_a_draft(client, world):
    body = {"name": "Not yet", "event_datetime": (NOW + timedelta(days=9)).isoformat(), "duration": "2", "category_id": str(world["soon"].category_id), "status": "draft", "location_name": "Lab 1"}
    r = await client.post("/api/v1/events/create", data=body, headers=world["h"])
    assert r.status_code == 200, r.text
    drafts = (await client.get("/api/v1/clubs/events/list?scope=draft", headers=world["h"])).json()["items"]
    assert "Not yet" in [d["name"] for d in drafts]
    assert "Not yet" not in [d["name"] for d in (await client.get("/api/v1/clubs/events/list?scope=upcoming", headers=world["h"])).json()["items"]]
    assert (await client.post("/api/v1/events/create", data={**body, "status": "closed"}, headers=world["h"])).status_code == 422
    plain = await client.post("/api/v1/events/create", data={k: v for k, v in body.items() if k != "status"} | {"name": "Straight out"}, headers=world["h"])
    assert plain.status_code == 200
    assert "Straight out" in [d["name"] for d in (await client.get("/api/v1/clubs/events/list?scope=upcoming", headers=world["h"])).json()["items"]]


async def test_the_list_pages_by_cursor_as_well_as_by_offset(client, session, make_club, make_event, make_user, make_registration, mint_token, monkeypatch):
    """`next_cursor` walks the list once in its order, the same rows as
    offset paging; a cursor page's `next` carries the cursor. The guest
    merge runs on a registered list's first page only."""
    owner, club = await make_club(name="Cursor Club", email="cursor@example.com")
    me = await make_user(email="walker@example.com")
    for i in range(5):
        ev = await make_event(club=club, created_by=owner, name=f"Ahead {i}", event_datetime=NOW + timedelta(days=10 + i), duration=2.0)
        await make_registration(event=ev, user=me, full_name="Walker")
    await session.commit()
    h = auth_header(await mint_token(me))
    from app.api.users import service as user_service

    calls = []
    real = user_service.merge_guests_now

    async def counted(session, user):
        calls.append(user.id)
        return await real(session, user)

    monkeypatch.setattr(user_service, "merge_guests_now", counted)
    base = {"is_registered": "true", "is_ended": "false", "limit": 2}
    by_offset = []
    for off in (0, 2, 4):
        by_offset += [e["name"] for e in (await client.get("/api/v1/events/list", params={**base, "offset": off}, headers=h)).json()["items"]]
    assert by_offset == [f"Ahead {i}" for i in range(5)]
    assert len(calls) == 1  # offset 0 only

    calls.clear()
    seen, after, pages = [], None, 0
    while True:
        body = (await client.get("/api/v1/events/list", params={**base, **({"after": after} if after else {})}, headers=h)).json()
        seen += [e["name"] for e in body["items"]]
        pages += 1
        if after:
            assert body["offset"] == 0 and (body["next"] is None or "after=" in body["next"])
        after = body["next_cursor"]
        if not after:
            break
    assert seen == by_offset and pages == 3 and len(calls) == 1
    # The other direction's cursor is refused.
    first = (await client.get("/api/v1/events/list", params={**base}, headers=h)).json()
    bad = await client.get("/api/v1/events/list", params={"is_registered": "true", "is_ended": "true", "after": first["next_cursor"]}, headers=h)
    assert bad.status_code == 422


async def test_each_row_carries_its_one_line_status(client, world):
    """Club O2: the hint under each row, from the page query (no query a row)."""
    rows = {r["name"]: r for r in (await client.get("/api/v1/clubs/events/list?scope=all", headers=world["h"])).json()["items"]}
    soon = rows["Hack Night 04"]["hint"]
    assert soon["kind"] == "closing_soon" and soon["count"] == 2 and soon["of"] == 3 and soon["at"]
    draft = rows["Sketch"]["hint"]
    assert draft["kind"] == "draft_missing" and "venue" in draft["missing"]
    assert rows["Annual Summit"]["hint"] is None
    assert rows["Hack Night 03"]["hint"] is None  # someone was checked in: attendance is marked


async def test_the_attention_items_carry_their_detail_lines(client, world):
    figures = (await client.get("/api/v1/clubs/events/figures", headers=world["h"])).json()["attention"]
    closing = figures["closing_soon"][0]
    assert closing["registered"] == 2 and closing["places"] == 3
    drafts = figures["stale_drafts"]
    assert drafts and "venue" in drafts[0]["missing"]


def test_the_hint_order():
    from app.api.clubs.events_list import row_hint
    from app.api.events.models import Events

    now = NOW
    base = dict(name="x", lifecycle=EventStatus.published, duration=2.0, is_online=False, location_name="Hall", about="a", poster=None, images=["p"])
    full = Events(**base, event_datetime=now + timedelta(days=5), max_participants=10)
    assert row_hint(full, 10, 0, 0, 0, now)["kind"] == "full"
    assert row_hint(full, 3, 0, 0, 2, now) == {"kind": "requests_waiting", "at": None, "count": 2, "of": None, "missing": None}
    from app.api.checkins.models import DoorMode

    soon = Events(**base, event_datetime=now + timedelta(minutes=20))  # a new event's door opens 30 min before (batch 3)
    assert row_hint(soon, 1, 0, 0, 0, now) == {"kind": "doors_open", "at": None, "count": 0, "of": 1, "missing": None}
    soon.door_mode = DoorMode.closed
    assert row_hint(soon, 1, 0, 0, 0, now)["kind"] == "starts_soon"
    past = Events(**base, event_datetime=now - timedelta(days=3))
    assert row_hint(past, 4, 0, 0, 0, now) == {"kind": "attendance_unmarked", "at": None, "count": 4, "of": None, "missing": None}
    ready = Events(**{**base, "lifecycle": EventStatus.draft}, event_datetime=now + timedelta(days=9))
    assert row_hint(ready, 0, 0, 0, 0, now)["kind"] == "draft_ready"
    cancelled = Events(**{**base, "lifecycle": EventStatus.cancelled}, event_datetime=now + timedelta(days=9))
    assert row_hint(cancelled, 0, 0, 0, 0, now) is None


async def test_an_event_past_its_end_but_not_closed_out_is_ended(client, session, world):
    """Batch 3: `stage` adds "ended" (end passed, status still published or
    live); `status` keeps its old values."""
    from app.api.closeout.service import stage

    rows = (await client.get("/api/v1/clubs/events/list?scope=all", headers=world["h"])).json()["items"]
    by = {r["name"]: r for r in rows}
    assert by["Hack Night 03"]["stage"] == "ended"
    assert by["Hack Night 04"]["stage"] == "published" and by["Sketch"]["stage"] == "draft"
    done = world["done"]
    done.lifecycle = EventStatus.closed
    await session.commit()
    assert stage(done) == "closed"
    done.lifecycle = EventStatus.live
    assert stage(done, done.event_datetime) == "live"
    summary = (await client.get(f"/api/v1/events/{world['soon'].id}/summary", headers=world["h"])).json()
    assert summary["stage"] == "published"
    settings = (await client.get(f"/api/v1/events/{world['soon'].id}/closeout/settings", headers=world["h"])).json()
    assert settings["stage"] == "published"
