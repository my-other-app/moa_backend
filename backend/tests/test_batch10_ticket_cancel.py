"""Batch 10 item 1: the signed-in owner's "Cancel my ticket" (app ticket ⋮),
the link's logic by the ticket's code, and the ticket page's flags."""
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.api.events.models import EventRegistrationsLink
from tests.conftest import auth_header

API = "/api/v1"


def _soon(days: float = 5) -> datetime:
    return datetime.now(timezone.utc) + timedelta(days=days)


@pytest.fixture
def mail(monkeypatch):
    from app.core.email import email as email_mod

    sent = []
    monkeypatch.setattr(email_mod, "send_email", lambda **kw: sent.append(kw))
    return sent


@pytest.fixture
async def world(session, make_club, make_event, make_user, make_registration, mint_token):
    owner, club = await make_club(name="Mine Club", email="b10-club@example.com")
    club.contact_email = "hello@mine.example"
    event = await make_event(club=club, name="Free Mine", created_by=owner, event_datetime=_soon())
    guest = await make_user(email="b10-guest@example.com")
    stranger = await make_user(email="b10-stranger@example.com")
    reg = await make_registration(event=event, user=guest, full_name="Asha Mine")
    await session.commit()
    return SimpleNamespace(
        club=club, event=event, reg=reg, guest=guest, owner=owner,
        h=auth_header(await mint_token(guest)), stranger_h=auth_header(await mint_token(stranger)),
        club_h=auth_header(await mint_token(owner)),
    )


async def _reg(session, reg_id):
    return await session.scalar(
        select(EventRegistrationsLink).where(EventRegistrationsLink.id == reg_id)
        .execution_options(include_deleted=True, populate_existing=True)
    )


async def test_the_owner_previews_and_cancels_a_free_ticket_by_its_code(client, session, world, mail):
    url = f"{API}/tickets/cancel/mine/{world.reg.ticket_id}"
    page = (await client.get(url, headers=world.h)).json()
    assert page["cancellable"] is True and page["reason"] is None and page["refund"] is None
    assert page["event"]["id"] == world.event.id and page["cancel_deadline"]
    # No email token anywhere in what the app gets.
    assert "token" not in str(page).lower() and "?t=" not in str(page)

    ticket = (await client.get(f"{API}/events/tickets/{world.reg.ticket_id}", headers=world.h)).json()
    assert ticket["can_cancel"] is True and ticket["cancel_refusal"] is None and ticket["cancel_deadline"]

    r = await client.post(url, json={"reason": "Clash"}, headers=world.h)
    assert r.status_code == 200 and r.json() == {"cancelled": True}, r.text
    assert (await _reg(session, world.reg.id)).is_deleted
    # Pressed again: given back already.
    again = await client.post(url, headers=world.h)
    assert again.status_code == 409 and again.json()["error_code"] == "already_cancelled"
    assert (await client.get(url, headers=world.h)).json()["reason"] == "already_cancelled"


async def test_only_the_owner_signed_in(client, session, world):
    url = f"{API}/tickets/cancel/mine/{world.reg.ticket_id}"
    assert (await client.get(url)).status_code in (401, 403)
    assert (await client.post(url)).status_code in (401, 403)
    # Someone else's code, even the club's: 404, nothing moves.
    for h in (world.stranger_h, world.club_h):
        assert (await client.get(url, headers=h)).status_code == 404
        assert (await client.post(url, headers=h)).status_code == 404
    assert (await client.get(f"{API}/tickets/cancel/mine/MOA-NOPE0-NOPE0", headers=world.h)).status_code == 404
    assert not (await _reg(session, world.reg.id)).is_deleted
    # The club sees the ticket but not the holder's flags.
    club_view = (await client.get(f"{API}/events/tickets/{world.reg.ticket_id}", headers=world.club_h)).json()
    assert club_view["can_cancel"] is None and club_view["cancel_deadline"] is None


async def test_refusals_carry_their_code_on_both(client, session, world):
    world.reg.is_attended = True
    await session.commit()
    url = f"{API}/tickets/cancel/mine/{world.reg.ticket_id}"
    assert (await client.get(url, headers=world.h)).json()["reason"] == "checked_in"
    r = await client.post(url, headers=world.h)
    assert r.status_code == 409 and r.json()["error_code"] == "checked_in"
    ticket = (await client.get(f"{API}/events/tickets/{world.reg.ticket_id}", headers=world.h)).json()
    assert (ticket["can_cancel"], ticket["cancel_refusal"], ticket["cancel_deadline"]) == (False, "checked_in", None)


async def test_a_paid_ticket_is_refunded_less_the_fee_with_the_note(
    client, session, world, mail, make_user, make_registration, mint_token, monkeypatch,
):
    from app.api.payment_gateways import service as gateways
    from app.api.payment_gateways.models import ClubPaymentGateways
    from tests.club_ops_helpers import FakeRazorpay, captured

    gateway = ClubPaymentGateways(club_id=world.club.id, mode="keys", key_id="rzp_live_MineCancel01", key_secret_enc="x",
                                  status="active", webhook_token=uuid.uuid4().hex, webhook_secret_enc="x")
    session.add(gateway)
    until = _soon(2)
    world.event.has_fee, world.event.reg_fee = True, 500
    world.event.paid_self_cancel, world.event.paid_self_cancel_until = True, until
    await session.commit()
    own = FakeRazorpay()
    monkeypatch.setattr(gateways, "client_for", lambda g: own)

    pay = await captured(session, make_user, make_registration, world.event, amount=500.0, gateway_id=gateway.id)
    h = auth_header(await mint_token(pay.payer))
    pay.log.payment_details = {"fee": 1180}
    pay.log.payment_method = "upi"
    await session.commit()
    own.holds(pay.log)

    url = f"{API}/tickets/cancel/mine/{pay.reg.ticket_id}"
    view = (await client.get(url, headers=h)).json()
    assert view["cancellable"] is True
    assert {k: view["refund"][k] for k in ("paid", "fee", "refund")} == {"paid": 500.0, "fee": 11.8, "refund": 488.2}
    assert view["refund"]["method"] == "upi"
    assert "₹488.20" in view["refund"]["note"] and "fee of ₹11.80 is kept" in view["refund"]["note"]
    assert datetime.fromisoformat(view["cancel_deadline"]) == until

    ticket = (await client.get(f"{API}/events/tickets/{pay.reg.ticket_id}", headers=h)).json()
    assert ticket["can_cancel"] is True
    assert datetime.fromisoformat(ticket["cancel_deadline"].replace("Z", "+00:00")) == until

    done = await client.post(url, json={"reason": "Ill"}, headers=h)
    assert done.status_code == 200 and done.json()["refund"] == {"refund": 488.2, "fee": 11.8}, done.text
    assert own.refunds == [(pay.log.razorpay_payment_id, 48820)]
    assert (await client.post(url, headers=h)).status_code == 409 and len(own.refunds) == 1


async def test_the_fee_note_words(session):
    from app.api.ticket_cancel.service import fee_note

    assert fee_note(0, 50000) == "₹500 comes back to the account you paid from."
    assert "₹1,234.50" in fee_note(1180, 123450) and "₹11.80" in fee_note(1180, 123450)
