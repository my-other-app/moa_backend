"""Designed emails: a club designs once, every event starts from it, and
each send is a message that remembers who it reached.

The sends go through a fake SES; the tests read back what the messages,
the journey and the guests' inboxes say.
"""
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

import pytest

from app.api.deliveries import pipeline
from app.api.deliveries import service as deliveries
from app.api.emails import service
from app.core import jobs
from app.core.email import email as email_mod
from app.core.layout.model import TicketLayoutFields, dump
from tests.legacy_layouts import ticket_starter
from app.core.mail import links
from tests.conftest import auth_header

#: The event starts a week from whenever the suite runs (18:00 UTC), so its
#: timed emails are always still to go. A fixed date here passed on 20 Nov
#: 2026 and took the overview's queue with it.
START = (datetime.now(timezone.utc) + timedelta(days=7)).replace(hour=18, minute=0, second=0, microsecond=0)


@pytest.fixture
def outbox(monkeypatch):
    """Every designed mail handed to SES; the plain sender must not be used."""
    sent: list[dict] = []
    plain: list[dict] = []
    state = {"refuse": None}

    def send(**kwargs):
        if state["refuse"]:
            raise RuntimeError(state["refuse"])
        sent.append(kwargs)
        return {"MessageId": f"ses-{len(sent)}"}

    def send_plain(**kwargs):
        plain.append(kwargs)
        return {"MessageId": f"plain-{len(plain)}"}

    monkeypatch.setattr(email_mod, "send_email", send)
    monkeypatch.setattr(email_mod, "send_email_with_attachment", send_plain)
    return {"sent": sent, "plain": plain, "state": state}


@pytest.fixture
def background(monkeypatch, session):
    @asynccontextmanager
    async def scope():
        yield session

    monkeypatch.setattr(deliveries, "session_scope", scope)


@pytest.fixture(autouse=True)
async def jobs_finished(session):
    """Sends the sweep starts run beside it, on the test's session: every one
    is finished before that session goes."""
    pipeline.reset_for_tests()
    yield
    await pipeline.drain(timeout=30)


@pytest.fixture
async def world(client, session, make_club, make_event, make_user, make_registration, mint_token):
    owner, club = await make_club(name="Yukthi", email="emails@example.com")
    event = await make_event(
        club=club, created_by=owner, name="Build Night", event_datetime=START, duration=3.0,
        location_name="Innovation Hall", contact_email="hello@yukthi.in",
    )
    a = await make_user(email="ananya-e@example.com")
    b = await make_user(email="bala-e@example.com")
    c = await make_user(email="chitra-e@example.com")
    s = await make_user(email="sita-e@example.com")
    r_a = await make_registration(event=event, user=a, full_name="Ananya Iyer", is_attended=True)
    r_b = await make_registration(event=event, user=b, full_name="Bala Krishnan")
    r_c = await make_registration(event=event, user=c, full_name="Chitra Nair", email="")
    r_s = await make_registration(event=event, user=s, full_name="Sita Raman", is_attended=True, role="speaker")
    other_owner, _ = await make_club(name="Other", email="other-e@example.com")
    await session.commit()
    headers = auth_header(await mint_token(owner))
    st = ticket_starter("classic")
    r = await client.put(
        f"/api/v1/events/{event.id}/designs/ticket/layout",
        json=dump(TicketLayoutFields(canvas=st["canvas"], layers=st["layers"], page=st["page"])),
        headers=headers,
    )
    assert r.status_code == 200, r.text
    return {
        "event": event, "club_row": club, "owner": owner, "a": r_a, "b": r_b, "c": r_c, "s": r_s, "club": headers,
        "other": auth_header(await mint_token(other_owner)),
    }


def _url(world, path=""):
    return f"/api/v1/events/{world['event'].id}/emails{path}"


async def _journey(client, world) -> dict:
    r = await client.get(_url(world), headers=world["club"])
    assert r.status_code == 200, r.text
    return r.json()


def _stage(journey: dict, stage: str) -> dict:
    return next(s for s in journey["journey"] if s["stage"] == stage)


async def test_an_event_starts_with_the_four_journey_emails_from_the_club_library(client, world):
    first = await _journey(client, world)
    assert [s["stage"] for s in first["journey"]] == ["INVITE", "PRE_EVENT", "REMINDER", "POST_EVENT"]
    assert first["custom"] == []
    invite = _stage(first, "INVITE")["template"]
    assert invite["eventId"] == world["event"].id
    assert invite["subject"] == "Your ticket for {{event_name}}"
    assert invite["attachments"]["ticketPdf"] is True
    assert invite["design"]["blocks"][0]["kind"] == "heading"

    library = await client.get("/api/v1/clubs/me/emails", headers=world["club"])
    assert library.status_code == 200, library.text
    # The four journey emails, then the six an event that reviews registrations sends.
    assert [t["stage"] for t in library.json()] == [
        "INVITE", "PRE_EVENT", "REMINDER", "POST_EVENT",
        "REQUEST_RECEIVED", "REQUEST_APPROVED", "REQUEST_APPROVED_PAY", "REQUEST_DECLINED", "REQUEST_LAPSED", "REQUEST_UNANSWERED",
    ]
    assert all(t["eventId"] is None for t in library.json())
    assert invite["sourceId"] == next(t["id"] for t in library.json() if t["stage"] == "INVITE")

    # Asking again creates nothing more.
    second = await _journey(client, world)
    assert [s["template"]["id"] for s in second["journey"]] == [s["template"]["id"] for s in first["journey"]]
    assert (await client.get(_url(world), headers=world["other"])).status_code == 403


async def test_saving_checks_the_template_and_bumps_the_version(client, world):
    invite = _stage(await _journey(client, world), "INVITE")["template"]
    body = {k: v for k, v in invite.items() if k in ("name", "subject", "design", "attachments", "audience", "trigger", "channels", "enabled")}

    same = await client.put(_url(world, f"/{invite['id']}"), json=body, headers=world["club"])
    assert same.status_code == 200, same.text
    assert same.json()["version"] == 1

    body["subject"] = "See you at {{event_name}}, {{first_name}}"
    changed = await client.put(_url(world, f"/{invite['id']}"), json=body, headers=world["club"])
    assert changed.json()["version"] == 2

    body["subject"] = "Your {{tikcet_url}}"
    bad = await client.put(_url(world, f"/{invite['id']}"), json=body, headers=world["club"])
    assert bad.status_code == 422, bad.text
    assert bad.json()["errors"]["fields"]["design"][0].startswith("subject:")

    body["subject"] = "Fine"
    body["design"]["blocks"].append({"kind": "image", "id": "im1", "source": "upload", "imageKey": "uploads/events/999/layout/image-x.png"})
    foreign = await client.put(_url(world, f"/{invite['id']}"), json=body, headers=world["club"])
    assert foreign.status_code == 422
    assert "another event" in foreign.json()["message"]

    # A journey email cannot be deleted, only switched off.
    assert (await client.delete(_url(world, f"/{invite['id']}"), headers=world["club"])).status_code == 422


async def test_preview_shows_a_sample_guest_or_a_real_one(client, world):
    invite = _stage(await _journey(client, world), "INVITE")["template"]
    sample = await client.post(_url(world, "/preview"), json={"subject": invite["subject"], "design": invite["design"]}, headers=world["club"])
    assert sample.status_code == 200, sample.text
    assert sample.json()["subject"] == "Your ticket for Build Night"
    assert "Ananya" in sample.json()["html"]
    assert 'src="data:image/png;base64,' in sample.json()["html"]
    assert sample.json()["problems"] == []

    real = await client.post(
        _url(world, "/preview"), json={"subject": invite["subject"], "design": invite["design"], "registrationId": str(world["b"].id)}, headers=world["club"]
    )
    assert "Bala" in real.json()["html"] and "Ananya" not in real.json()["html"]
    assert world["b"].ticket_id in real.json()["html"]
    assert f"/api/v1/files/tickets/{world['b'].ticket_id}.pdf?s=" in real.json()["html"]

    ctx = await client.get(_url(world, "/context"), headers=world["club"])
    assert ctx.status_code == 200
    assert any(t["key"] == "ticket_url" for t in ctx.json()["tokens"])
    assert ctx.json()["sampleValues"]["event_name"] == "Build Night"
    assert ctx.json()["sampleValues"]["organiser_email"] == "hello@yukthi.in"


async def test_sending_a_journey_email_reaches_everyone_with_an_address(client, session, world, outbox, background):
    reminder = _stage(await _journey(client, world), "REMINDER")["template"]
    # The reminder starter goes to guests not yet inside; here, to everyone.
    assert reminder["audience"]["who"] == "NOT_CHECKED_IN"
    body = {k: v for k, v in reminder.items() if k in ("name", "subject", "design", "attachments", "audience", "trigger", "channels", "enabled")}
    body["audience"] = {"who": "ALL", "roles": []}
    assert (await client.put(_url(world, f"/{reminder['id']}"), json=body, headers=world["club"])).status_code == 200
    sent = await client.post(_url(world, f"/{reminder['id']}/send"), headers=world["club"])
    assert sent.status_code == 200, sent.text
    assert sent.json()["recipients"] == 4
    assert sent.json()["kind"] == "TEMPLATE"

    history = await client.get(f"/api/v1/events/{world['event'].id}/messages", headers=world["club"])
    assert history.status_code == 200, history.text
    (msg,) = history.json()["items"]
    assert (msg["status"], msg["sentCount"], msg["skippedCount"], msg["failedCount"]) == ("SENT", 3, 1, 0)
    assert msg["scheduled"] is False
    assert (msg["deliveredCount"], msg["bouncedCount"]) == (0, 0)
    # E4: what the providers said, on the list.
    from sqlalchemy import select as _select, update as _update
    from app.api.emails.models import MessageDeliveries
    from app.api.deliveries.models import DeliveryOutcome, DeliveryStatus

    ids = (await session.scalars(
        _select(MessageDeliveries.id).where(MessageDeliveries.status == DeliveryStatus.sent).order_by(MessageDeliveries.id)
    )).all()
    assert len(ids) == 3
    await session.execute(_update(MessageDeliveries).where(MessageDeliveries.id.in_(ids[:2])).values(outcome=DeliveryOutcome.delivered))
    await session.execute(_update(MessageDeliveries).where(MessageDeliveries.id == ids[2]).values(outcome=DeliveryOutcome.bounced))
    await session.commit()
    again = (await client.get(f"/api/v1/events/{world['event'].id}/messages", headers=world["club"])).json()["items"][0]
    assert (again["deliveredCount"], again["bouncedCount"]) == (2, 1)

    detail = await client.get(f"/api/v1/events/{world['event'].id}/messages/{msg['id']}", headers=world["club"])
    rows = {d["name"]: d for d in detail.json()["deliveries"]}
    assert rows["Chitra Nair"]["status"] == "skipped" and rows["Chitra Nair"]["error"] == "no email address"
    assert rows["Ananya Iyer"]["status"] == "sent"

    assert len(outbox["sent"]) == 3 and outbox["plain"] == []
    by_to = {m["recipients"][0]: m for m in outbox["sent"]}
    ananya = by_to["ananya-e@example.com"]
    assert "Build Night" in ananya["subject"]
    assert "Ananya" in ananya["html"] and "Ananya" in ananya["text"]
    assert ananya["sender_name"] == "Yukthi"
    # A refused send is a failed row, and the journey shows the last message.
    outbox["state"]["refuse"] = "SES said no"
    again = await client.post(_url(world, f"/{reminder['id']}/send"), headers=world["club"])
    assert again.status_code == 200
    journey = await _journey(client, world)
    last = _stage(journey, "REMINDER")["lastMessage"]
    assert (last["failedCount"], last["sentCount"]) == (3, 0)


async def test_a_ticket_send_uses_the_designed_invite_once_it_exists(client, world, outbox, background):
    invite = _stage(await _journey(client, world), "INVITE")["template"]
    r = await client.post(f"/api/v1/events/{world['event'].id}/tickets/send", json={"only": "unsent"}, headers=world["club"])
    assert r.status_code == 200, r.text
    assert r.json()["queued"] == 4
    assert outbox["plain"] == []
    assert len(outbox["sent"]) == 3
    mail = next(m for m in outbox["sent"] if m["recipients"] == ["ananya-e@example.com"])
    assert mail["subject"] == "Your ticket for Build Night"
    names = [a["filename"] for a in mail["attachments"]]
    assert f"ticket-{world['a'].ticket_id}.pdf" in names
    qr = next(a for a in mail["attachments"] if a.get("content_id") == "ticket-qr")
    assert qr["content"][:8] == b"\x89PNG\r\n\x1a\n"
    assert 'src="cid:ticket-qr"' in mail["html"]
    assert world["a"].ticket_id in mail["text"]

    # Switched off, the plain ticket email is back.
    body = {k: v for k, v in invite.items() if k in ("name", "subject", "design", "attachments", "audience", "trigger", "channels", "enabled")}
    body["enabled"] = False
    assert (await client.put(_url(world, f"/{invite['id']}"), json=body, headers=world["club"])).status_code == 200
    r = await client.post(f"/api/v1/events/{world['event'].id}/tickets/{world['a'].id}/send", headers=world["club"])
    assert r.status_code == 200
    assert len(outbox["plain"]) == 1 and len(outbox["sent"]) == 3


async def test_a_timed_email_goes_out_once_when_due(client, session, world, outbox, background):
    pre = _stage(await _journey(client, world), "PRE_EVENT")["template"]
    body = {k: v for k, v in pre.items() if k in ("name", "subject", "design", "attachments", "audience", "trigger", "channels", "enabled")}
    body["trigger"] = {"mode": "BEFORE_START", "minutes": 24 * 60}
    saved = await client.put(_url(world, f"/{pre['id']}"), json=body, headers=world["club"])
    assert saved.status_code == 200, saved.text
    due = _stage(await _journey(client, world), "PRE_EVENT")["dueAt"]
    assert due is not None and due.startswith((START - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M"))

    assert await service.sweep(session, now=START - timedelta(hours=25)) == 0
    assert await service.sweep(session, now=START - timedelta(hours=23)) == 1
    # The sweep only queues: the sending is a job after its commit.
    assert outbox["sent"] == []
    await jobs.settle()
    await pipeline.drain()
    assert await service.sweep(session, now=START - timedelta(hours=22)) == 0
    assert len(outbox["sent"]) == 3

    history = await client.get(f"/api/v1/events/{world['event'].id}/messages", headers=world["club"])
    (msg,) = history.json()["items"]
    assert msg["scheduled"] is True and msg["sentCount"] == 3
    assert _stage(await _journey(client, world), "PRE_EVENT")["dueAt"] is None

    # Long past its time -- a reminder for an event that already happened
    # is not sent on the day the timer is switched on.
    post = _stage(await _journey(client, world), "POST_EVENT")["template"]
    body = {k: v for k, v in post.items() if k in ("name", "subject", "design", "attachments", "audience", "trigger", "channels", "enabled")}
    body["trigger"] = {"mode": "AFTER_END", "minutes": 60}
    assert (await client.put(_url(world, f"/{post['id']}"), json=body, headers=world["club"])).status_code == 200
    assert await service.sweep(session, now=START + timedelta(days=10)) == 0
    # Five hours after the start, two have come due: this one and the
    # reminder the starter times for just before the doors open.
    assert await service.sweep(session, now=START + timedelta(hours=5)) == 2
    await jobs.settle()
    await pipeline.drain()
    assert await service.sweep(session, now=START + timedelta(hours=6)) == 0


async def test_a_timed_email_that_cannot_be_queued_holds_up_none_after_it(client, session, world, outbox, background, fail_once):
    post = _stage(await _journey(client, world), "POST_EVENT")["template"]
    body = {k: v for k, v in post.items() if k in ("name", "subject", "design", "attachments", "audience", "trigger", "channels", "enabled")}
    body["trigger"] = {"mode": "AFTER_END", "minutes": 60}
    assert (await client.put(_url(world, f"/{post['id']}"), json=body, headers=world["club"])).status_code == 200
    now = START + timedelta(hours=5)

    # The first one due fails with a broken statement; the ones after it go.
    failed = fail_once(service, "send_template")
    first = await service.sweep(session, now=now)
    assert len(failed) == 1 and first >= 1
    # Next minute, the one that failed goes, and only it.
    assert await service.sweep(session, now=now) == 1
    assert await service.sweep(session, now=now) == 0
    await jobs.settle()
    await pipeline.drain()


async def test_a_broadcast_is_sent_once_per_client_ref(client, world, outbox, background):
    count = await client.post(_url(world, "/audience"), json={"who": "CHECKED_IN", "roles": []}, headers=world["club"])
    assert {k: count.json()[k] for k in ("recipients", "withoutEmail")} == {"recipients": 2, "withoutEmail": 0}
    count = await client.post(_url(world, "/audience"), json={"who": "ALL", "roles": ["speaker"]}, headers=world["club"])
    assert {k: count.json()[k] for k in ("recipients", "withoutEmail")} == {"recipients": 1, "withoutEmail": 0}

    ref = "6f1b9b2e-5a0e-4b2a-9c4e-9a3c2d1e0f11"
    body = {
        "subject": "Doors at six, {{first_name}}", "body": "Hello **{{first_name}}**,\n\nParking is behind the hall. See [the map](https://maps.example/hall).",
        "audience": {"who": "CHECKED_IN", "roles": []}, "clientRef": ref,
    }
    first = await client.post(f"/api/v1/events/{world['event'].id}/messages", json=body, headers=world["club"])
    assert first.status_code == 200, first.text
    assert first.json()["recipients"] == 2 and first.json()["kind"] == "BROADCAST"
    second = await client.post(f"/api/v1/events/{world['event'].id}/messages", json=body, headers=world["club"])
    assert second.json()["id"] == first.json()["id"]
    assert len(outbox["sent"]) == 2
    mail = next(m for m in outbox["sent"] if m["recipients"] == ["sita-e@example.com"])
    assert mail["subject"] == "Doors at six, Sita"
    assert "<strong>Sita</strong>" in mail["html"]
    assert 'href="https://maps.example/hall"' in mail["html"]
    assert "the map (https://maps.example/hall)" in mail["text"]

    empty = await client.post(f"/api/v1/events/{world['event'].id}/messages", json={"subject": "x", "body": "  ", "audience": {"who": "ALL"}}, headers=world["club"])
    assert empty.status_code == 422


async def test_the_link_in_the_email_opens_the_guests_ticket(client, world):
    url = links.file_url("ticket", world["a"].ticket_id)
    assert url.startswith("https://api.myotherapp.in/api/v1/files/tickets/")
    parsed = urlparse(url)
    good = await client.get(f"{parsed.path}?{parsed.query}")
    assert good.status_code == 200, good.text
    assert good.headers["content-type"].startswith("application/pdf")
    assert good.content[:5] == b"%PDF-"

    assert (await client.get(f"{parsed.path}?s=deadbeef")).status_code == 403
    assert (await client.get(parsed.path)).status_code == 403
    # A certificate link is by the certificate's public id: one by a ticket
    # id, however well signed, finds no certificate.
    cert = urlparse(links.file_url("certificate", world["b"].ticket_id))
    assert (await client.get(f"{cert.path}?{cert.query}")).status_code == 404

    revoked = await client.post(f"/api/v1/events/{world['event'].id}/tickets/{world['a'].id}/revoke", json={}, headers=world["club"])
    assert revoked.status_code == 200
    assert (await client.get(f"{parsed.path}?{parsed.query}")).status_code == 410


async def test_save_to_library_then_a_new_event_starts_from_it(client, session, world, make_event):
    invite = _stage(await _journey(client, world), "INVITE")["template"]
    body = {k: v for k, v in invite.items() if k in ("name", "subject", "design", "attachments", "audience", "trigger", "channels", "enabled")}
    body["subject"] = "Welcome to {{event_name}}"
    assert (await client.put(_url(world, f"/{invite['id']}"), json=body, headers=world["club"])).status_code == 200
    kept = await client.post(_url(world, f"/{invite['id']}/save-to-library"), headers=world["club"])
    assert kept.status_code == 200, kept.text
    assert kept.json()["eventId"] is None and kept.json()["subject"] == "Welcome to {{event_name}}"
    assert kept.json()["version"] == 2

    second = await make_event(club=world["club_row"], created_by=world["owner"], name="Demo Day", event_datetime=START + timedelta(days=30), duration=2.0)
    await session.commit()
    j = await client.get(f"/api/v1/events/{second.id}/emails", headers=world["club"])
    assert j.status_code == 200, j.text
    new_invite = _stage(j.json(), "INVITE")["template"]
    assert new_invite["subject"] == "Welcome to {{event_name}}"
    assert new_invite["sourceId"] == kept.json()["id"]

    # Editing the new event's copy, then resetting it, returns to the library's.
    body["subject"] = "Something else"
    assert (await client.put(f"/api/v1/events/{second.id}/emails/{new_invite['id']}", json=body, headers=world["club"])).status_code == 200
    back = await client.post(f"/api/v1/events/{second.id}/emails/{new_invite['id']}/reset", headers=world["club"])
    assert back.json()["subject"] == "Welcome to {{event_name}}"

    # A custom email: made, duplicated, deleted.
    custom = await client.post(_url(world), json={**body, "name": "Sponsors", "subject": "A word from our sponsors"}, headers=world["club"])
    assert custom.status_code == 200, custom.text
    assert custom.json()["stage"] == "CUSTOM"
    copy = await client.post(_url(world, f"/{custom.json()['id']}/duplicate"), headers=world["club"])
    assert copy.json()["name"] == "Copy of Sponsors"
    assert len((await _journey(client, world))["custom"]) == 2
    assert (await client.delete(_url(world, f"/{copy.json()['id']}"), headers=world["club"])).status_code == 200
    assert len((await _journey(client, world))["custom"]) == 1


async def test_a_guest_who_registers_gets_the_designed_invite_with_the_ticket(client, world, outbox, background):
    """The invite is the ticket email: registering sends it, through the same
    queue as Send tickets, without the club ever opening the emails page."""
    r = await client.post(
        f"/api/v1/events/registration/{world['event'].id}/register",
        json={"full_name": "Devika Menon", "email": "devika-e@example.com", "phone": "9999999999"},
    )
    assert r.status_code == 200, r.text
    assert outbox["plain"] == []
    (mail,) = outbox["sent"]
    assert mail["recipients"] == ["devika-e@example.com"]
    assert mail["subject"] == "Your ticket for Build Night"
    assert "Devika" in mail["html"]
    assert any(a["filename"].startswith("ticket-") for a in mail["attachments"])
    assert any(a.get("content_id") == "ticket-qr" for a in mail["attachments"])

    log = await client.get(f"/api/v1/events/{world['event'].id}/deliveries", params={"kind": "ticket"}, headers=world["club"])
    rows = {x["name"]: x for x in log.json()["items"]}
    assert rows["Devika Menon"]["status"] == "sent"
    # Registering forked the journey from the club's library on the way.
    journey = await _journey(client, world)
    assert _stage(journey, "INVITE")["template"]["sourceId"] is not None

    # Switched off, a guest who registers gets the plain ticket email instead.
    invite = _stage(journey, "INVITE")["template"]
    body = {k: v for k, v in invite.items() if k in ("name", "subject", "design", "attachments", "audience", "trigger", "channels", "enabled")}
    body["enabled"] = False
    assert (await client.put(_url(world, f"/{invite['id']}"), json=body, headers=world["club"])).status_code == 200
    r = await client.post(
        f"/api/v1/events/registration/{world['event'].id}/register",
        json={"full_name": "Eshan Pillai", "email": "eshan-e@example.com", "phone": "9999999998"},
    )
    assert r.status_code == 200, r.text
    assert len(outbox["sent"]) == 1 and len(outbox["plain"]) == 1
    assert outbox["plain"][0]["recipients"] == ["eshan-e@example.com"]
    assert outbox["plain"][0]["attachment_filename"].startswith("ticket-")


async def test_the_invite_goes_out_with_the_tickets_and_nothing_else(client, world):
    invite = _stage(await _journey(client, world), "INVITE")["template"]
    body = {k: v for k, v in invite.items() if k in ("name", "subject", "design", "attachments", "audience", "trigger", "channels", "enabled")}
    body["trigger"] = {"mode": "BEFORE_START", "minutes": 60}
    timed = await client.put(_url(world, f"/{invite['id']}"), json=body, headers=world["club"])
    assert timed.status_code == 422
    assert "goes out with the tickets" in timed.json()["message"]
    sent = await client.post(_url(world, f"/{invite['id']}/send"), headers=world["club"])
    assert sent.status_code == 422
    assert "Send tickets" in sent.json()["message"]


async def test_the_delivery_log_lists_messages_beside_tickets(client, world, outbox, background):
    assert (await client.post(f"/api/v1/events/{world['event'].id}/tickets/send", json={"only": "unsent"}, headers=world["club"])).status_code == 200
    body = {"subject": "Parking at {{venue}}", "body": "Behind the hall, {{first_name}}.", "audience": {"who": "ALL", "roles": []}}
    assert (await client.post(f"/api/v1/events/{world['event'].id}/messages", json=body, headers=world["club"])).status_code == 200

    everything = await client.get(f"/api/v1/events/{world['event'].id}/deliveries", headers=world["club"])
    assert everything.status_code == 200, everything.text
    kinds = {(x["name"], x["kind"]) for x in everything.json()["items"]}
    assert ("Ananya Iyer", "ticket") in kinds and ("Ananya Iyer", "message") in kinds
    # Four guests, two sends each: three reached and one skipped per send.
    assert everything.json()["total"] == 8
    assert everything.json()["tally"]["sent"] == 6 and everything.json()["tally"]["skipped"] == 2

    messages = await client.get(f"/api/v1/events/{world['event'].id}/deliveries", params={"kind": "message"}, headers=world["club"])
    rows = messages.json()["items"]
    # The subject as the club typed it: the same words the messages page shows.
    assert len(rows) == 4 and all(r["what"] == "Parking at {{venue}}" for r in rows)
    assert messages.json()["tally"]["sent"] == 3
    problems = await client.get(f"/api/v1/events/{world['event'].id}/deliveries", params={"problem": "true"}, headers=world["club"])
    assert problems.json()["items"] == [] and problems.json()["tally"]["skipped"] == 2


async def test_the_library_overview_knows_use_results_and_what_goes_out_next(client, session, world):
    h = world["club"]
    # The event's copies exist once its emails were looked at; the pre-event one is timed.
    journey = (await client.get(f"/api/v1/events/{world['event'].id}/emails", headers=h)).json()
    pre = next(s for s in journey["journey"] if s["stage"] == "PRE_EVENT")
    # Send the reminder by hand, so there is a message with recipients.
    inv = next(s for s in journey["journey"] if s["stage"] == "REMINDER")
    sent = await client.post(f"/api/v1/events/{world['event'].id}/emails/{inv['template']['id']}/send", headers=h)
    assert sent.status_code == 200, sent.text

    o = (await client.get("/api/v1/clubs/me/emails/overview", headers=h)).json()
    assert o["figures"]["messages"] == 1 and o["figures"]["recipients"] >= 1  # the reminder goes to guests not yet inside
    assert o["all_time"]["messages"] == 1
    by = {t["stage"]: t for t in o["templates"]}
    assert set(by) >= {"INVITE", "PRE_EVENT", "REMINDER", "POST_EVENT"}
    assert by["REMINDER"]["usage"]["events"] == 1 and by["REMINDER"]["usage"]["sends"] == 1 and by["REMINDER"]["usage"]["last_sent_at"]
    assert by["PRE_EVENT"]["usage"]["sends"] == 0 and by["INVITE"]["label"] == "Invite" and by["INVITE"]["usage"]["events"] == 1
    # The pre-event email is due a day before the start, and has not gone.
    q = next((x for x in o["queue"] if x["stage"] == "PRE_EVENT"), None)
    assert q is not None and q["event"]["name"] == "Build Night" and q["template_id"] == pre["template"]["id"]
    assert o["recent"][0]["stage"] == "REMINDER" and o["recent"][0]["recipients"] >= 1
    assert o["attention"]["disabled_stages"] == [] and o["delta"]["messages"] == 1
    assert (await client.get("/api/v1/clubs/me/emails/overview", headers=world["other"])).json()["templates"][0]["usage"]["events"] == 0


async def test_the_invite_names_the_ticket_code_and_keeps_the_admission_number_small(client, session, world, outbox, background):
    """Only the ticket code checks anyone in at the gate now; the admission
    number stays on the card, as a line for the organisers' records."""
    a = world["a"]
    a.admission_no = "ADM-0007"
    await session.commit()
    r = await client.post(f"/api/v1/events/{world['event'].id}/tickets/{a.id}/send", headers=world["club"])
    assert r.status_code == 200, r.text
    (mail,) = outbox["sent"]
    assert f"Ticket code: {a.ticket_id}" in mail["text"] and "(Admission no. ADM-0007)" in mail["text"]
    assert "Ticket code" in mail["html"] and a.ticket_id in mail["html"] and "Admission no. ADM-0007" in mail["html"]
    # The starter's details row names the ticket code too; the admission
    # number appears once, as the card's small line.
    assert f"Ticket: Attendee · {a.ticket_id}" in mail["text"]
    assert mail["text"].count("ADM-0007") == 1
    ctx = (await client.get(_url(world, "/context"), headers=world["club"])).json()
    assert any(t["key"] == "ticket_code" for t in ctx["tokens"])


async def test_an_email_picture_is_stored_off_the_event_loop(client, world, monkeypatch):
    """Decoding, shrinking and the S3 upload block; on the loop they held
    every other request of the worker until they were done."""
    import threading

    from app.api.emails import router as emails_router

    threads: list = []

    def store(raw, prefix, *, max_width, name="image"):
        threads.append(threading.current_thread())
        return {"key": f"{prefix}email.png", "url": "https://example.test/email.png", "width": 10, "height": 10}

    monkeypatch.setattr(emails_router, "store_image", store)
    png = {"file": ("a.png", b"\x89PNG\r\n\x1a\n", "image/png")}
    assert (await client.post(_url(world, "/images"), files=png, headers=world["club"])).status_code == 200
    assert (await client.post("/api/v1/clubs/me/emails/images", files=png, headers=world["club"])).status_code == 200
    assert len(threads) == 2 and all(t is not threading.main_thread() for t in threads)


# --- uploaded pictures: only the club's and the event's own ----------------------

PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 16


@pytest.fixture
def bucket_reads(monkeypatch):
    """Every key the email code signs or reads, without S3."""
    from app.core.storage import objects

    seen = {"signed": [], "read": []}

    def sign(key, expires=3600):
        seen["signed"].append(key)
        return f"https://store.test/{key}?sig=1"

    def read(key):
        seen["read"].append(key)
        return PNG

    monkeypatch.setattr(objects, "presigned_url", sign)
    monkeypatch.setattr(objects, "get_bytes", read)
    return seen


def _picture_keys(world):
    event, club = world["event"], world["club_row"]
    own = [f"{service.image_prefix(event_id=event.id)}email-own.png", f"{service.image_prefix(club_id=club.id)}email-lib.png"]
    other = [
        f"{service.image_prefix(club_id=club.id + 1000)}email-x.png",
        f"{service.image_prefix(event_id=event.id + 1000)}email-y.png",
        "docs/ticket/1/0-abc.pdf",
        f"{service.image_prefix(event_id=event.id)}../../../docs/ticket/1/0-abc.pdf",
    ]
    return own, other


def _design_with(design: dict, keys: list[str]) -> dict:
    out = dict(design)
    out["blocks"] = list(design["blocks"]) + [
        {"kind": "image", "id": f"pic{i}", "source": "upload", "imageKey": k} for i, k in enumerate(keys)
    ]
    return out


async def test_previews_and_test_sends_show_only_the_clubs_own_pictures(client, world, outbox, bucket_reads):
    invite = _stage(await _journey(client, world), "INVITE")["template"]
    own, other = _picture_keys(world)
    design = _design_with(invite["design"], own + other)

    preview = await client.post(_url(world, "/preview"), json={"subject": "Hi", "design": design}, headers=world["club"])
    assert preview.status_code == 200, preview.text
    assert bucket_reads["signed"] == own
    html = preview.json()["html"]
    assert all(f"https://store.test/{k}" in html for k in own)
    assert not any(k in html for k in other)

    test = await client.post(_url(world, "/test"), json={"subject": "Hi", "design": design, "to": "me@example.com"}, headers=world["club"])
    assert test.status_code == 200, test.text
    assert bucket_reads["read"] == own
    (mail,) = outbox["sent"]
    pictures = [a for a in mail["attachments"] if str(a.get("content_id", "")).startswith("img-")]
    assert len(pictures) == 2
    assert mail["html"].count('src="cid:img-') == 2


async def test_the_library_preview_shows_only_the_clubs_own_pictures(client, world, bucket_reads):
    library = await client.get("/api/v1/clubs/me/emails", headers=world["club"])
    assert library.status_code == 200, library.text
    design = library.json()[0]["design"]
    own, other = _picture_keys(world)
    club_key, event_key = own[1], own[0]
    body = {"subject": "Hi", "design": _design_with(design, [club_key, event_key] + other)}
    r = await client.post("/api/v1/clubs/me/emails/preview", json=body, headers=world["club"])
    assert r.status_code == 200, r.text
    # The library has no event: only the club's own email folder.
    assert bucket_reads["signed"] == [club_key]
    assert event_key not in r.json()["html"] and not any(k in r.json()["html"] for k in other)


async def test_a_broadcast_carries_only_the_events_own_pictures(client, world, outbox, background, bucket_reads):
    invite = _stage(await _journey(client, world), "INVITE")["template"]
    own, other = _picture_keys(world)
    body = {
        "subject": "Doors at six", "body": "", "design": _design_with(invite["design"], own + other),
        "audience": {"who": "CHECKED_IN", "roles": []},
    }
    r = await client.post(f"/api/v1/events/{world['event'].id}/messages", json=body, headers=world["club"])
    assert r.status_code == 200, r.text
    assert len(outbox["sent"]) == 2
    assert set(bucket_reads["read"]) == set(own)
    for mail in outbox["sent"]:
        assert len([a for a in mail["attachments"] if str(a.get("content_id", "")).startswith("img-")]) == 2


async def test_a_kept_template_sends_its_pictures(client, session, world, outbox, background, bucket_reads):
    """A template kept by the club (a copied event's, say, whose pictures
    are in the first event's folder) was checked when it was saved, and
    sends as it is."""
    from app.api.emails.models import EmailTemplates

    reminder = _stage(await _journey(client, world), "REMINDER")["template"]
    copied = f"{service.image_prefix(event_id=world['event'].id - 1)}email-earlier.png"
    row = await session.get(EmailTemplates, reminder["id"])
    row.design = _design_with(reminder["design"], [copied])
    row.audience = {"who": "ALL", "roles": []}
    await session.commit()
    sent = await client.post(_url(world, f"/{reminder['id']}/send"), headers=world["club"])
    assert sent.status_code == 200, sent.text
    assert set(bucket_reads["read"]) == {copied} and len(outbox["sent"]) == 3


def test_own_design_keeps_the_club_and_event_folders_only():
    ev, club, other = service.image_prefix(event_id=7), service.image_prefix(club_id=3), service.image_prefix(club_id=4)
    keys = [f"{ev}a.png", f"{club}b.png", f"{other}c.png", f"{ev}../../8/layout/d.png"]
    blocks = [{"kind": "image", "id": f"b{i}", "source": "upload", "imageKey": k} for i, k in enumerate(keys)]
    design = service.EmailDesign.model_validate({"blocks": blocks + [{"kind": "image", "id": "logo", "source": "org_logo"}]})

    def kept(d):
        return [b.image_key for b in d.blocks if b.kind == "image" and b.source == "upload"]

    assert kept(service.own_design(design, event_id=7, club_id=3)) == [f"{ev}a.png", f"{club}b.png", None, None]
    assert kept(service.own_design(design, event_id=None, club_id=3)) == [None, f"{club}b.png", None, None]
    assert kept(service.own_design(design, event_id=0, club_id=None)) == [None, None, None, None]
    # The design asked about is left as it was.
    assert kept(design) == keys


async def test_a_message_can_go_to_one_picked_guest(client, world, outbox, background):
    """The guest profile's "Message": one person, whatever else the audience says."""
    b = world["b"]
    count = await client.post(_url(world, "/audience"), json={"who": "ALL", "roles": [], "registrationIds": [str(b.id)]}, headers=world["club"])
    assert {k: count.json()[k] for k in ("recipients", "withoutEmail")} == {"recipients": 1, "withoutEmail": 0}
    body = {"subject": "A note for you, {{first_name}}", "body": "Your table is 4.", "audience": {"who": "ALL", "registrationIds": [str(b.id)]}}
    r = await client.post(f"/api/v1/events/{world['event'].id}/messages", json=body, headers=world["club"])
    assert r.status_code == 200, r.text
    assert r.json()["recipients"] == 1 and r.json()["audience"] == "PICKED"
    assert [m["recipients"] for m in outbox["sent"]] == [[b.email]]
    assert outbox["sent"][0]["subject"] == "A note for you, Bala"

    # Another event's guest is never reached through this one.
    from uuid import uuid4

    stray = await client.post(_url(world, "/audience"), json={"who": "ALL", "registrationIds": [str(uuid4())]}, headers=world["club"])
    assert stray.json()["recipients"] == 0


async def test_the_message_history_pages_and_filters_by_kind(client, session, world):
    import uuid
    from datetime import datetime, timedelta, timezone

    from app.api.emails.models import MessageKind, Messages, MessageStatus

    ev = world["event"].id
    t0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
    kinds = [MessageKind.BROADCAST, MessageKind.TEMPLATE, MessageKind.TEST, MessageKind.BROADCAST, MessageKind.TEMPLATE]
    for i, k in enumerate(kinds):
        session.add(Messages(id=uuid.uuid4(), event_id=ev, kind=k, subject=f"m{i}", status=MessageStatus.SENT, created_at=t0 + timedelta(minutes=i)))
    await session.commit()
    url = f"/api/v1/events/{ev}/messages"
    seen = []
    for page in (1, 2):
        body = (await client.get(url, params={"page": page, "page_size": 2}, headers=world["club"])).json()
        assert body["total"] == 4
        seen += [m["subject"] for m in body["items"]]
    assert seen == ["m4", "m3", "m1", "m0"]  # the test send never listed
    only = (await client.get(url, params={"kind": "TEMPLATE"}, headers=world["club"])).json()
    assert only["total"] == 2 and [m["subject"] for m in only["items"]] == ["m4", "m1"]
    assert (await client.get(url, params={"kind": "TEST"}, headers=world["club"])).status_code == 422


async def test_confirmed_and_review_queue_audiences(client, session, world, outbox, background):
    """Batch 3: CONFIRMED = holding the place (a free event, or paid);
    WAITING_FOR_REVIEW = pending registration requests: counted, not sent."""
    import secrets

    from app.api.approvals.models import RegistrationRequests

    event = world["event"]
    count = await client.post(_url(world, "/audience"), json={"who": "CONFIRMED"}, headers=world["club"])
    assert {k: count.json()[k] for k in ("recipients", "withoutEmail")} == {"recipients": 3, "withoutEmail": 1}  # free: everyone holds the place
    event.has_fee = True
    world["a"].is_paid = True
    await session.commit()
    count = await client.post(_url(world, "/audience"), json={"who": "CONFIRMED"}, headers=world["club"])
    assert {k: count.json()[k] for k in ("recipients", "withoutEmail")} == {"recipients": 1, "withoutEmail": 0}

    for n in range(2):
        session.add(RegistrationRequests(event_id=event.id, full_name=f"Q{n}", email=f"q{n}@example.com", token=secrets.token_hex(16)))
    session.add(RegistrationRequests(event_id=event.id, full_name="Done", email="d@example.com", token=secrets.token_hex(16), status="declined"))
    await session.commit()
    count = await client.post(_url(world, "/audience"), json={"who": "WAITING_FOR_REVIEW"}, headers=world["club"])
    assert {k: count.json()[k] for k in ("recipients", "withoutEmail")} == {"recipients": 2, "withoutEmail": 0}
    send = await client.post(f"/api/v1/events/{event.id}/messages",
                             json={"subject": "Hi {{first_name}}", "body": "We are still reviewing, {{first_name}}.", "audience": {"who": "WAITING_FOR_REVIEW"}},
                             headers=world["club"])
    assert send.status_code == 200, send.text  # batch 4: sendable
    assert send.json()["recipients"] == 2 and send.json()["audience"] == "WAITING_FOR_REVIEW"
    got = sorted(m["recipients"][0] for m in outbox["sent"])
    assert got == ["q0@example.com", "q1@example.com"] and outbox["sent"][0]["subject"].startswith("Hi Q")
    rows = (await client.get(f"/api/v1/events/{event.id}/messages/{send.json()['id']}", headers=world["club"])).json()
    assert {d["requestId"] is not None and d["registrationId"] is None for d in rows["deliveries"]} == {True}
    assert (await client.post(_url(world, "/audience"), json={"who": "SOMEONE"}, headers=world["club"])).status_code == 422


def test_the_audience_names_are_exact():
    from app.core.mail.schema import EmailAudience

    assert EmailAudience(who="CONFIRMED").who == "CONFIRMED"
    assert EmailAudience(who="WAITING_FOR_REVIEW").who == "WAITING_FOR_REVIEW"
