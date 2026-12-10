"""Batch 21, the club redesign's asks (docs/scale/BATCH21.md part 2): the
daily push limit on live updates, read % on updates, WhatsApp on event
messages (G79), and checked in per ticket type (F8.5)."""
import pytest
from sqlalchemy import select

from app.api.club_ops.models import GuestNotices
from app.api.emails import whatsapp_channel
from app.config import settings
from app.core import whatsapp
from tests.test_batch13_update_channels import _base, world  # noqa: F401  (fixture)


async def test_the_daily_push_limit_refuses_the_next_update(client, session, world, monkeypatch):  # noqa: F811
    monkeypatch.setattr(settings, "LIVE_UPDATE_PUSHES_PER_DAY", 2)
    base, h = _base(world), world["h"]
    page = (await client.get(base, headers=h)).json()
    assert page["pushes_left_today"] == 2 and page["pushes_limit"] == 2
    for i in range(2):
        r = await client.post(base, json={"kind": "food", "text": f"Snacks round {i}", "audience": "registered"}, headers=h)
        assert r.status_code == 201, r.text
        assert "read_pct" in r.json()
    reach = (await client.get(f"{base}/reach?audience=registered", headers=h)).json()
    assert reach["pushes_left_today"] == 0 and reach["pushes_limit"] == 2
    third = await client.post(base, json={"kind": "general", "text": "One too many", "audience": "registered"}, headers=h)
    assert third.status_code == 429 and third.json()["error_code"] == "PUSH_LIMIT_REACHED"
    # A draft can still be saved, but not sent.
    d = await client.post(f"{base}/drafts", json={"kind": "general", "text": "Later then", "audience": "registered"}, headers=h)
    assert d.status_code == 201
    sent = await client.post(f"{base}/drafts/{d.json()['id']}/send", headers=h)
    assert sent.status_code == 429 and sent.json()["error_code"] == "PUSH_LIMIT_REACHED"
    page = (await client.get(base, headers=h)).json()
    assert page["pushes_left_today"] == 0 and len(page["items"]) == 2
    assert all(i["read_pct"] in (None, 0) for i in page["items"])


@pytest.fixture
def wa(monkeypatch):
    sent: list = []

    async def send(phone, template, meter=None):
        sent.append((phone, template, meter))
        return {"MessageId": f"wa-{len(sent)}"}

    monkeypatch.setattr(whatsapp, "configured", lambda: True)
    monkeypatch.setattr(whatsapp, "send", send)
    return sent


async def test_an_event_message_goes_on_whatsapp_too(client, session, world, wa, monkeypatch):  # noqa: F811
    from app.core.email import email as email_mod

    monkeypatch.setattr(email_mod, "send_email", lambda **kw: {"MessageId": "m"})
    regs = world["regs"]
    regs[0].phone, regs[0].whatsapp_opt_in = "9876543210", True
    regs[1].phone, regs[1].whatsapp_opt_in = "9876543211", False
    await session.commit()
    url = f"/api/v1/events/{world['event'].id}/messages"
    count = (await client.post(f"/api/v1/events/{world['event'].id}/emails/audience", json={"who": "ALL"}, headers=world["h"])).json()
    assert count["whatsapp"] == 1 and count["whatsappAvailable"] is True
    r = await client.post(url, json={"subject": "Parking", "body": "Hi {{first_name}}, park at **Gate 2**.", "channels": ["email", "whatsapp"]}, headers=world["h"])
    assert r.status_code == 200, r.text
    assert r.json()["channels"] == ["email", "whatsapp"]
    assert len(wa) == 1
    phone, template, meter = wa[0]
    assert phone == "9876543210" and meter["kind"] == "update"
    assert "Parking: Hi Guest, park at Gate 2." in str(template)
    rows = (await session.scalars(select(GuestNotices).where(GuestNotices.ref.like("message:%")))).all()
    assert [r.status for r in rows] == ["sent"]
    # A second run of the job sends nobody again.
    msg_id = r.json()["id"]
    await whatsapp_channel.send(session, {"message_id": msg_id, "event_id": world["event"].id, "audience": {"who": "ALL"}})
    assert len(wa) == 1
    listed = (await client.get(url, headers=world["h"])).json()["items"][0]
    assert listed["whatsapp"] == {"sent": 1, "failed": 0, "skipped": 0}


async def test_whatsapp_on_a_message_needs_the_sender(client, world, monkeypatch):  # noqa: F811
    monkeypatch.setattr(whatsapp, "configured", lambda: False)
    r = await client.post(f"/api/v1/events/{world['event'].id}/messages", json={"subject": "Hi", "body": "Hello", "channels": ["email", "whatsapp"]}, headers=world["h"])
    assert r.status_code == 422 and r.json()["error_code"] == "WHATSAPP_NOT_SET_UP"


def test_the_whatsapp_text_is_plain():
    assert whatsapp_channel.text_of("Food", "Hi {{first_name}}, [menu](https://x.y) at <b>1</b>. {{ticket_url}}", "Asha Rao") == "Food: Hi Asha, menu at 1."
    assert whatsapp_channel.clean(["whatsapp"]) == ["email", "whatsapp"] and whatsapp_channel.clean(None) == ["email"]


async def test_ticket_types_count_who_came(client, session, world):  # noqa: F811
    world["regs"][0].is_attended = True
    await session.commit()
    r = await client.get(f"/api/v1/events/{world['event'].id}/ticketing/sales", headers=world["h"])
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["totals"]["checked_in"] == 1 and sum(t["checked_in"] for t in body["types"]) == 1


async def test_past_tickets_carry_the_callers_own_rating(client, session, make_club, make_event, make_user, make_registration, mint_token):
    """App T5: each /events/list row says the caller's own stars, or null."""
    from datetime import datetime, timezone

    from app.api.events.models import EventRatingsLink
    from tests.conftest import auth_header

    owner, club = await make_club(name="Rated Club", email="t5-owner@example.com")
    when = datetime(2026, 9, 12, 18, 0, tzinfo=timezone.utc)
    rated = await make_event(club=club, created_by=owner, name="Rated night", event_datetime=when, duration=2.0)
    unrated = await make_event(club=club, created_by=owner, name="Unrated night", event_datetime=when, duration=2.0)
    me, other = await make_user(email="t5-me@example.com"), await make_user(email="t5-other@example.com")
    for ev in (rated, unrated):
        await make_registration(event=ev, user=me, full_name="Me Myself")
    await make_registration(event=unrated, user=other, full_name="Someone Else")
    session.add_all([
        EventRatingsLink(event_id=rated.id, user_id=me.id, rating=4.0),
        EventRatingsLink(event_id=unrated.id, user_id=other.id, rating=2.0),
    ])
    await session.commit()
    r = await client.get("/api/v1/events/list", params={"is_registered": "true"}, headers=auth_header(await mint_token(me)))
    assert r.status_code == 200, r.text
    got = {i["id"]: i["user_rating"] for i in r.json()["items"]}
    assert got == {rated.id: 4, unrated.id: None}
