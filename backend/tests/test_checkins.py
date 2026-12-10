"""The door: every admission recorded with where, how and by whom, whatever
way the guest came in -- a scan on a gate link, the volunteer app, by hand
from the attendees page, or a walk-up registered on the spot."""
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import text

from app.api.checkins import service
from app.api.deliveries import service as deliveries
from app.api.events.volunteer.models import Volunteer
from app.core.email import email as email_mod
from app.core.layout.model import TicketLayoutFields, dump
from tests.legacy_layouts import ticket_starter
from tests.conftest import auth_header

START = datetime(2026, 11, 20, 18, 0, tzinfo=timezone.utc)


@pytest.fixture
def outbox(monkeypatch):
    sent: list[dict] = []
    monkeypatch.setattr(email_mod, "send_email", lambda **kw: (sent.append(kw), {"MessageId": f"ses-{len(sent)}"})[1])
    monkeypatch.setattr(email_mod, "send_email_with_attachment", lambda **kw: (sent.append(kw), {"MessageId": f"plain-{len(sent)}"})[1])
    return sent


@pytest.fixture
def background(monkeypatch, session):
    @asynccontextmanager
    async def scope():
        yield session

    monkeypatch.setattr(deliveries, "session_scope", scope)


@pytest.fixture
async def world(client, session, make_club, make_event, make_user, make_registration, mint_token):
    owner, club = await make_club(name="Yukthi", email="doors@example.com")
    event = await make_event(club=club, created_by=owner, name="Build Night", event_datetime=START, duration=3.0, location_name="Innovation Hall")
    other = await make_event(club=club, created_by=owner, name="Demo Day", event_datetime=START + timedelta(days=7), duration=2.0)
    a = await make_user(email="ananya-d@example.com")
    b = await make_user(email="bala-d@example.com")
    c = await make_user(email="chitra-d@example.com")
    r_a = await make_registration(event=event, user=a, full_name="Ananya Iyer")
    r_b = await make_registration(event=event, user=b, full_name="Bala Krishnan")
    r_c = await make_registration(event=other, user=c, full_name="Chitra Nair")
    vol_user = await make_user(email="vani-d@example.com")
    vol_user.full_name = "Vani Rao"
    volunteer = Volunteer(email=vol_user.email, event_id=event.id, user_id=vol_user.id, is_approved=True)
    session.add(volunteer)
    await session.commit()
    headers = auth_header(await mint_token(owner))
    st = ticket_starter("classic")
    r = await client.put(f"/api/v1/events/{event.id}/designs/ticket/layout", json=dump(TicketLayoutFields(canvas=st["canvas"], layers=st["layers"], page=st["page"])), headers=headers)
    assert r.status_code == 200, r.text
    return {"event": event, "other": other, "a": r_a, "b": r_b, "c": r_c, "club": headers, "volunteer": volunteer, "vol": auth_header(await mint_token(vol_user)), "guest": auth_header(await mint_token(a))}


def _url(world, path=""):
    return f"/api/v1/events/{world['event'].id}{path}"


def _scan(code, door="Gate A", ref=None):
    return {"code": code, "door": door, "scanned_at": datetime.now(timezone.utc).isoformat(), "client_ref": ref or uuid.uuid4().hex}


async def test_every_outcome_the_door_can_answer(client, world):
    h = world["club"]
    ok = await client.post(_url(world, "/gate/scan"), json=_scan(world["a"].ticket_id), headers=h)
    assert ok.status_code == 200, ok.text
    assert ok.json()["outcome"] == "CHECKED_IN"
    assert ok.json()["attendee"]["name"] == "Ananya Iyer"
    assert ok.json()["replayed"] is False

    again = await client.post(_url(world, "/gate/scan"), json=_scan(world["a"].ticket_id.lower(), door="Gate B"), headers=h)
    assert again.json()["outcome"] == "ALREADY_CHECKED_IN"
    assert again.json()["checked_in_by"]["door"] == "Gate A"

    wrong = await client.post(_url(world, "/gate/scan"), json=_scan(world["c"].ticket_id), headers=h)
    assert wrong.json()["outcome"] == "WRONG_EVENT"
    assert wrong.json()["other_event"]["name"] == "Demo Day"

    assert (await client.post(_url(world, "/gate/scan"), json=_scan("MOA-NOPE-00000"), headers=h)).json()["outcome"] == "INVALID"

    assert (await client.post(_url(world, f"/tickets/{world['b'].id}/revoke"), json={}, headers=h)).status_code == 200
    revoked = await client.post(_url(world, "/gate/scan"), json=_scan(world["b"].ticket_id), headers=h)
    assert revoked.json()["outcome"] == "REVOKED" and revoked.json()["attendee"]["name"] == "Bala Krishnan"
    assert (await client.post(_url(world, f"/tickets/{world['b'].id}/reinstate"), headers=h)).status_code == 200

    closed = await client.patch(_url(world, "/gate-settings"), json={"door_mode": "closed"}, headers=h)
    assert closed.status_code == 200 and closed.json()["door_mode"] == "closed"
    assert (await client.post(_url(world, "/gate/scan"), json=_scan(world["b"].ticket_id), headers=h)).json()["outcome"] == "EVENT_NOT_OPEN"
    assert (await client.patch(_url(world, "/gate-settings"), json={"door_mode": "open"}, headers=h)).status_code == 200

    # The same scan sent twice -- a retry -- admits once and says so.
    ref = uuid.uuid4().hex
    first = await client.post(_url(world, "/gate/scan"), json=_scan(world["b"].ticket_id, ref=ref), headers=h)
    second = await client.post(_url(world, "/gate/scan"), json=_scan(world["b"].ticket_id, ref=ref), headers=h)
    assert first.json()["outcome"] == "CHECKED_IN" and second.json()["outcome"] == "CHECKED_IN" and second.json()["replayed"] is True

    ctx = await client.get(_url(world, "/gate/context"), headers=h)
    assert ctx.json()["counters"] == {"registered": 2, "checked_in": 2}
    assert ctx.json()["permissions"]["full"] is True
    # Doors are made by admissions, so the refused re-scan at "Gate B" made none.
    assert [d["name"] for d in ctx.json()["doors"]] == ["Gate A"]


async def test_a_gate_link_opens_the_console_on_one_door(client, world):
    h = world["club"]
    door = await client.post(_url(world, "/doors"), json={"name": "Loading bay", "kind": "door"}, headers=h)
    assert door.status_code == 200, door.text
    link = await client.post(_url(world, f"/doors/{door.json()['id']}/link"), json={"can_walkup": False}, headers=h)
    assert link.status_code == 200, link.text
    assert link.json()["url"].startswith("https://club-dashboard.myotherapp.in/gate/")
    key = link.json()["key"]

    ctx = await client.get(_url(world, "/gate/context"), headers={"X-Gate-Key": key})
    assert ctx.status_code == 200, ctx.text
    assert ctx.json()["permissions"] == {"check_in": True, "walkup": False, "merch": False, "full": False, "let_in_again": False}
    assert ctx.json()["expected_door_id"] == door.json()["id"]
    assert ctx.json()["me"] == {"name": "Loading bay", "kind": "door"}

    scan = await client.post(_url(world, "/gate/scan"), json={"code": world["a"].ticket_id, "client_ref": uuid.uuid4().hex}, headers={"X-Gate-Key": key})
    assert scan.json()["outcome"] == "CHECKED_IN"
    log = await client.get(_url(world, "/check-ins"), headers=h)
    (row,) = log.json()["items"]
    assert row["door"]["name"] == "Loading bay" and row["via"] == "gate" and row["by"]["kind"] == "NOBODY"

    walk = await client.post(_url(world, "/gate/walkup"), json={"name": "X", "client_ref": uuid.uuid4().hex}, headers={"X-Gate-Key": key})
    assert walk.status_code == 403
    assert (await client.delete(_url(world, f"/gate/check-in/{world['a'].id}"), headers={"X-Gate-Key": key})).status_code == 403

    assert (await client.delete(_url(world, f"/doors/{door.json()['id']}/link"), headers=h)).status_code == 200
    assert (await client.get(_url(world, "/gate/context"), headers={"X-Gate-Key": key})).status_code == 403
    assert (await client.get(_url(world, "/gate/context"))).status_code == 401
    assert (await client.get(_url(world, "/gate/context"), headers=world["guest"])).status_code == 403

    # A door someone was admitted at is retired, not deleted.
    assert (await client.delete(_url(world, f"/doors/{door.json()['id']}"), headers=h)).status_code == 409
    second = await client.post(_url(world, "/doors"), json={"name": "Gate B"}, headers=h)
    retired = await client.patch(_url(world, f"/doors/{door.json()['id']}"), json={"active": False}, headers=h)
    assert retired.json()["active"] is False
    assert (await client.delete(_url(world, f"/doors/{second.json()['id']}"), headers=h)).status_code == 200
    assert (await client.post(_url(world, "/doors"), json={"name": "loading BAY"}, headers=h)).status_code == 409


async def test_the_volunteer_app_and_the_attendees_page_record_the_same_way(client, session, world):
    from doth import application

    h = world["club"]
    app_path = application.url_path_for("checkin_participant", event_id=world["event"].id)
    r = await client.post(app_path, json={"ticket_id": world["a"].ticket_id}, headers=world["vol"])
    assert r.status_code == 200, r.text
    r = await client.post(app_path, json={"ticket_id": world["a"].ticket_id}, headers=world["vol"])
    assert r.status_code == 400 and r.json().get("error_code", r.json().get("errorCode")) in ("TICKET_ALREADY_USED", None)

    by_hand = application.url_path_for("mark_attendance", event_id=world["event"].id, registration_id=str(world["b"].id))
    r = await client.post(by_hand, json={"is_attended": True}, headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["is_attended"] is True

    log = await client.get(_url(world, "/check-ins"), headers=h)
    rows = {x["name"]: x for x in log.json()["items"]}
    assert rows["Ananya Iyer"]["via"] == "app" and rows["Ananya Iyer"]["by"]["name"] == "Vani Rao"
    assert rows["Bala Krishnan"]["via"] == "desk" and rows["Bala Krishnan"]["door"]["name"] == "Desk"
    assert log.json()["facets"]["total"] == 2
    assert {m["via"]: m["count"] for m in log.json()["facets"]["methods"]} == {"app": 1, "desk": 1}
    assert [s["name"] for s in log.json()["facets"]["staff"]][0] in ("Vani Rao", "Test User")

    # Undone from the page: the row goes and the mirror follows.
    r = await client.post(by_hand, json={"is_attended": False}, headers=h)
    assert r.status_code == 200 and r.json()["is_attended"] is False
    log = await client.get(_url(world, "/check-ins"), params={"via": "desk"}, headers=h)
    assert log.json()["items"] == [] and log.json()["facets"]["total"] == 1

    # The volunteer's own switches and door, from the team page.
    team = await client.get(_url(world, "/team"), headers=h)
    assert team.status_code == 200, team.text
    (v,) = [x for x in team.json()["volunteers"] if x["email"] == "vani-d@example.com"]
    assert v["can_check_in"] is True and v["can_walkup"] is False and v["check_ins"] == 1
    door = await client.post(_url(world, "/doors"), json={"name": "Gate A"}, headers=h)
    upd = await client.patch(_url(world, f"/team/{v['id']}"), json={"can_walkup": True, "door_id": door.json()["id"]}, headers=h)
    (v2,) = [x for x in upd.json()["volunteers"] if x["id"] == v["id"]]
    assert v2["can_walkup"] is True and v2["door_id"] == door.json()["id"]
    gate_a = next(d for d in upd.json()["doors"] if d["id"] == door.json()["id"])
    assert gate_a["volunteers"] == [{"id": v["id"], "name": "Vani Rao"}]
    ctx = await client.get(_url(world, "/gate/context"), headers=world["vol"])
    assert ctx.json()["permissions"]["walkup"] is True and ctx.json()["expected_door_id"] == door.json()["id"]
    assert ctx.json()["walkup_roles"] == ["attendee"]


async def test_a_walk_up_is_registered_admitted_and_sent_their_ticket(client, world, outbox, background):
    h = world["club"]
    walk = await client.post(_url(world, "/gate/walkup"), json={"name": "Devika Menon", "email": "devika-d@example.com", "door": "Gate A", "client_ref": uuid.uuid4().hex}, headers=h)
    assert walk.status_code == 200, walk.text
    assert walk.json()["outcome"] == "REGISTERED" and walk.json()["checked_in"] is True and walk.json()["ticket_sent"] is True
    assert walk.json()["attendee"]["ticket_id"].startswith("MOA-")
    assert len(outbox) == 1 and outbox[0]["recipients"] == ["devika-d@example.com"]

    # The same address again is the same person; a namesake with no contact is asked about.
    dup = await client.post(_url(world, "/gate/walkup"), json={"name": "Devika M", "email": "devika-d@example.com", "client_ref": uuid.uuid4().hex}, headers=h)
    assert dup.json()["outcome"] == "DUPLICATE" and dup.json()["duplicate_by"] == "CONTACT"
    namesake = await client.post(_url(world, "/gate/walkup"), json={"name": "ananya iyer", "client_ref": uuid.uuid4().hex}, headers=h)
    assert namesake.json()["outcome"] == "DUPLICATE" and namesake.json()["duplicate_by"] == "NAME"
    confirmed = await client.post(_url(world, "/gate/walkup"), json={"name": "Ananya Iyer", "confirm_new": True, "client_ref": uuid.uuid4().hex}, headers=h)
    assert confirmed.json()["outcome"] == "REGISTERED" and confirmed.json()["ticket_sent"] is False

    ctx = await client.get(_url(world, "/gate/context"), headers=h)
    assert ctx.json()["counters"] == {"registered": 4, "checked_in": 2}
    found = await client.get(_url(world, "/gate/search"), params={"q": "devika"}, headers=h)
    assert found.json()[0]["name"] == "Devika Menon" and found.json()[0]["checked_in_at"] is not None

    # By hand from the console, for a guest who left the phone at home.
    hand = await client.post(_url(world, f"/gate/check-in/{world['b'].id}"), json={"door": "Gate A"}, headers=h)
    assert hand.json()["outcome"] == "CHECKED_IN"
    log = await client.get(_url(world, "/check-ins"), headers=h)
    assert {(x["name"], x["via"]) for x in log.json()["items"]} == {("Devika Menon", "desk"), ("Ananya Iyer", "desk"), ("Bala Krishnan", "desk")}


async def test_the_offline_queue_drains_idempotently(client, world):
    h = world["club"]
    ref = uuid.uuid4().hex
    earlier = (datetime.now(timezone.utc) - timedelta(minutes=30)).isoformat()
    batch = {"scans": [
        {"code": world["a"].ticket_id, "door": "Gate C", "scanned_at": earlier, "client_ref": ref},
        {"code": world["a"].ticket_id, "door": "Gate C", "scanned_at": earlier, "client_ref": ref},
        {"code": world["c"].ticket_id, "door": "Gate C", "scanned_at": earlier, "client_ref": uuid.uuid4().hex},
    ]}
    r = await client.post(_url(world, "/gate/scan-batch"), json=batch, headers=h)
    assert r.status_code == 200, r.text
    outcomes = [x["response"]["outcome"] for x in r.json()["results"]]
    assert outcomes == ["CHECKED_IN", "CHECKED_IN", "WRONG_EVENT"]
    assert r.json()["results"][1]["response"]["replayed"] is True
    log = await client.get(_url(world, "/check-ins"), headers=h)
    (row,) = log.json()["items"]
    # Admitted when the phone scanned them, not when the queue drained.
    assert row["via"] == "offline_sync"
    assert abs((datetime.fromisoformat(row["checked_in_at"]) - datetime.fromisoformat(earlier)).total_seconds()) < 60


# --- an offline batch with a scan that fails --------------------------------------


def _fail_once(monkeypatch, module, name, when, *, broken_statement=True):
    """`module.name` fails the first time `when(*args)` holds: with a broken
    statement (the transaction is aborted, as on a dropped connection or a
    bad row, and must be rolled back), or else an error in Python. Returns
    the calls it failed, at most one."""
    real = getattr(module, name)
    failed: list = []

    async def failing(*args, **kwargs):
        if not failed and when(*args):
            failed.append(args)
            await args[0].execute(text("SELECT 1/0"))
        return await real(*args, **kwargs)

    def failing_sync(*args, **kwargs):
        if not failed and when(*args, **kwargs):
            failed.append(args)
            raise RuntimeError("the card could not be worked out")
        return real(*args, **kwargs)

    monkeypatch.setattr(module, name, failing if broken_statement else failing_sync)
    return failed


async def _third_guest(world, make_user, make_registration):
    d = await make_user(email="devi-d@example.com")
    return await make_registration(event=world["event"], user=d, full_name="Devi Menon")


async def test_a_scan_that_fails_mid_batch_is_asked_for_again_and_the_rest_land(client, world, make_user, make_registration, monkeypatch):
    h = world["club"]
    d = await _third_guest(world, make_user, make_registration)
    codes, d_id = [world["a"].ticket_id, d.ticket_id, world["b"].ticket_id], d.id
    failed = _fail_once(monkeypatch, service, "admit", lambda session, event, reg: reg.id == d_id)
    batch = {"scans": [{"code": c, "door": "Gate C", "scanned_at": datetime.now(timezone.utc).isoformat(), "client_ref": uuid.uuid4().hex} for c in codes]}

    r = await client.post(_url(world, "/gate/scan-batch"), json=batch, headers=h)
    assert r.status_code == 200, r.text
    assert len(failed) == 1
    results = [x["response"] for x in r.json()["results"]]
    assert [x["outcome"] for x in results] == ["CHECKED_IN", "INVALID", "CHECKED_IN"]
    # Not an answer about the ticket: the console keeps it and sends it again.
    assert results[1]["retry"] is True and results[1]["attendee"] is None
    assert "retry" not in results[0] and "retry" not in results[2]
    log = await client.get(_url(world, "/check-ins"), headers=h)
    assert {x["name"] for x in log.json()["items"]} == {"Ananya Iyer", "Bala Krishnan"}

    # Sent again, the whole batch: the two already in are replays, and the
    # one asked for again is admitted, once.
    again = await client.post(_url(world, "/gate/scan-batch"), json=batch, headers=h)
    results = [x["response"] for x in again.json()["results"]]
    assert [x["outcome"] for x in results] == ["CHECKED_IN", "CHECKED_IN", "CHECKED_IN"]
    assert [x["replayed"] for x in results] == [True, False, True]
    assert not any(x.get("retry") for x in results)
    log = await client.get(_url(world, "/check-ins"), headers=h)
    assert sorted(x["name"] for x in log.json()["items"]) == ["Ananya Iyer", "Bala Krishnan", "Devi Menon"]
    assert {x["via"] for x in log.json()["items"]} == {"offline_sync"}


async def test_a_scan_that_fails_after_it_was_recorded_replays_as_admitted(client, world, make_user, make_registration, monkeypatch):
    """The admission committed, then the answer failed: the transaction since
    is rolled back, which expires every row the session holds; the scans
    after it still land, here on a gate link's door."""
    from app.api.idcards import service as idcards

    h = world["club"]
    door = await client.post(_url(world, "/doors"), json={"name": "Loading bay", "kind": "door"}, headers=h)
    key = (await client.post(_url(world, f"/doors/{door.json()['id']}/link"), json={"can_walkup": False}, headers=h)).json()["key"]
    d = await _third_guest(world, make_user, make_registration)
    codes, d_id = [world["a"].ticket_id, d.ticket_id, world["b"].ticket_id], d.id
    failed = _fail_once(monkeypatch, idcards, "badge_for_scan", lambda event, reg, actor, admitted: admitted and reg.id == d_id, broken_statement=False)
    scans = [{"code": c, "scanned_at": datetime.now(timezone.utc).isoformat(), "client_ref": uuid.uuid4().hex} for c in codes]

    r = await client.post(_url(world, "/gate/scan-batch"), json={"scans": scans}, headers={"X-Gate-Key": key})
    assert r.status_code == 200, r.text
    assert len(failed) == 1
    results = [x["response"] for x in r.json()["results"]]
    assert [x["outcome"] for x in results] == ["CHECKED_IN", "INVALID", "CHECKED_IN"]
    assert results[1]["retry"] is True
    log = await client.get(_url(world, "/check-ins"), headers=h)
    assert {(x["name"], x["door"]["name"]) for x in log.json()["items"]} == {("Ananya Iyer", "Loading bay"), ("Devi Menon", "Loading bay"), ("Bala Krishnan", "Loading bay")}

    replay = await client.post(_url(world, "/gate/scan-batch"), json={"scans": [scans[1]]}, headers={"X-Gate-Key": key})
    (only,) = replay.json()["results"]
    assert only["response"]["outcome"] == "CHECKED_IN" and only["response"]["replayed"] is True
    assert len((await client.get(_url(world, "/check-ins"), headers=h)).json()["items"]) == 3


async def test_a_ticket_of_a_deleted_event_is_not_a_ticket(client, session, world):
    """Its event is hidden once deleted: the door answers INVALID (the app's
    old scanner REGISTRATION_NOT_FOUND), never a 500, and the offline queue
    is not asked to send it again for ever."""
    h = world["club"]
    code, event_id, guest = world["c"].ticket_id, world["event"].id, world["a"].ticket_id
    world["other"].soft_delete()
    await session.commit()
    # As in a fresh request: nothing already loaded holds the deleted event.
    session.expire_all()

    live = await client.post(f"/api/v1/events/{event_id}/gate/scan", json=_scan(code), headers=h)
    assert live.status_code == 200, live.text
    assert live.json()["outcome"] == "INVALID" and live.json()["other_event"] is None

    batch = await client.post(f"/api/v1/events/{event_id}/gate/scan-batch", json={"scans": [_scan(code), _scan(guest)]}, headers=h)
    assert batch.status_code == 200, batch.text
    results = [x["response"] for x in batch.json()["results"]]
    assert [x["outcome"] for x in results] == ["INVALID", "CHECKED_IN"]
    assert not results[0].get("retry")

    old = await client.post(f"/api/v1/events/volunteer/checkin/{event_id}", json={"ticket_id": code}, headers=world["vol"])
    assert old.status_code == 400 and old.json()["error_code"] == "REGISTRATION_NOT_FOUND"


async def test_an_offline_scan_time_without_an_offset_is_read_as_utc(client, world):
    h = world["club"]
    earlier = (datetime.now(timezone.utc) - timedelta(minutes=30)).replace(tzinfo=None, microsecond=0)
    batch = {"scans": [
        {"code": world["a"].ticket_id, "door": "Gate C", "scanned_at": earlier.isoformat(), "client_ref": uuid.uuid4().hex},
        {"code": world["b"].ticket_id, "door": "Gate C", "scanned_at": None, "client_ref": uuid.uuid4().hex},
    ]}
    assert "+" not in batch["scans"][0]["scanned_at"] and not batch["scans"][0]["scanned_at"].endswith("Z")
    r = await client.post(_url(world, "/gate/scan-batch"), json=batch, headers=h)
    assert r.status_code == 200, r.text
    assert [x["response"]["outcome"] for x in r.json()["results"]] == ["CHECKED_IN", "CHECKED_IN"]
    log = await client.get(_url(world, "/check-ins"), headers=h)
    row = next(x for x in log.json()["items"] if x["name"] == "Ananya Iyer")
    assert abs((datetime.fromisoformat(row["checked_in_at"]) - earlier.replace(tzinfo=timezone.utc)).total_seconds()) < 2

    # The live scan reads it the same way.
    live = await client.post(_url(world, "/gate/scan"), json={"code": world["a"].ticket_id, "scanned_at": earlier.isoformat(), "client_ref": uuid.uuid4().hex}, headers=h)
    assert live.status_code == 200 and live.json()["outcome"] == "ALREADY_CHECKED_IN"


async def test_the_check_in_log_exports_every_row_from_the_server(client, session, world):
    from doth import application

    h = world["club"]
    for reg in (world["a"], world["b"]):
        path = application.url_path_for("mark_attendance", event_id=world["event"].id, registration_id=str(reg.id))
        assert (await client.post(path, json={"is_attended": True}, headers=h)).status_code == 200
    # Paged one at a time, both rows come back once.
    ids = []
    for page in (1, 2):
        ids += [x["id"] for x in (await client.get(_url(world, "/check-ins"), params={"page": page, "page_size": 1}, headers=h)).json()["items"]]
    assert len(set(ids)) == 2

    r = await client.get(_url(world, "/check-ins/export.csv"), headers=h)
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv") and r.headers["cache-control"] == "no-store"
    lines = r.text.lstrip("﻿").splitlines()
    assert lines[0].startswith("name,email,ticket_id") and len(lines) == 3
    one = (await client.get(_url(world, "/check-ins/export.csv"), params={"q": "Ananya"}, headers=h)).text.lstrip("﻿").splitlines()
    assert len(one) == 2 and one[1].startswith("Ananya Iyer")
    assert (await client.get(_url(world, "/check-ins/export.csv"), params={"q": "100%"}, headers=h)).text.lstrip("﻿").splitlines()[1:] == []


async def test_the_auto_door_opens_at_the_events_own_time(client, session, world):
    """Batch 3: an `auto` door opens `open_before_minutes` before the start
    (30 for a new event; events from before keep a day, set by the migration)."""
    from app.api.checkins.models import DoorMode

    event, h = world["event"], world["club"]
    got = await client.patch(_url(world, "/gate-settings"), json={"door_mode": "auto"}, headers=h)
    assert got.status_code == 200 and got.json()["open_before_minutes"] == 30
    start = event.event_datetime
    assert event.door_mode is DoorMode.auto
    assert service.door_open(event, start - timedelta(minutes=29))
    assert not service.door_open(event, start - timedelta(minutes=31))

    got = await client.patch(_url(world, "/gate-settings"), json={"open_before_minutes": 1440}, headers=h)
    assert got.json()["open_before_minutes"] == 1440 and got.json()["door_mode"] == "auto"
    assert service.door_open(event, start - timedelta(hours=23))
    assert not service.door_open(event, start - timedelta(hours=25))
    assert (await client.patch(_url(world, "/gate-settings"), json={"open_before_minutes": -1}, headers=h)).status_code == 422
    assert (await client.patch(_url(world, "/gate-settings"), json={"open_before_minutes": 60 * 24 * 8}, headers=h)).status_code == 422


async def test_the_auto_door_shuts_at_the_events_own_time(client, world):
    """Batch 3: a new event's door shuts 30 minutes after the end; 0 = at the end."""
    event, h = world["event"], world["club"]
    got = await client.patch(_url(world, "/gate-settings"), json={"door_mode": "auto"}, headers=h)
    assert got.json()["close_after_minutes"] == 30
    end = event.event_datetime + timedelta(hours=event.duration)
    assert service.door_open(event, end + timedelta(minutes=29))
    assert not service.door_open(event, end + timedelta(minutes=31))
    got = await client.patch(_url(world, "/gate-settings"), json={"close_after_minutes": 0}, headers=h)
    assert got.json()["close_after_minutes"] == 0
    assert not service.door_open(event, end + timedelta(minutes=1))


async def test_walk_ups_have_a_chip_a_filter_and_a_source(client, session, world):
    h = world["club"]
    r = await client.post(_url(world, "/gate/walkup"), json={"name": "Door Guest", "email": "door-guest@example.com", "phone": "9876500011", "client_ref": uuid.uuid4().hex}, headers=h)
    assert r.status_code == 200, r.text
    counts = (await client.get(f"/api/v1/events/registration/{world['event'].id}/counts", headers=h)).json()
    assert counts["walk_ups"] == 1 and counts["total"] == 3
    base = f"/api/v1/events/registration/{world['event'].id}/list"
    only = (await client.get(base, params={"walk_up": "true"}, headers=h)).json()
    items = only.get("items") or only.get("data") or only.get("results")
    assert [(i["email"], i["source"]) for i in items] == [("door-guest@example.com", "Walk-up at the door")]
    rest = (await client.get(base, params={"walk_up": "false"}, headers=h)).json()
    assert len(rest.get("items") or rest.get("data") or rest.get("results")) == 2
