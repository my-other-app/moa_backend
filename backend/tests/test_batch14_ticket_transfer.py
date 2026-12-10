"""Batch 14: ticket transfer (app/api/ticket_transfer). A holder hands their
ticket to someone else once, before the cutoff, by email; the recipient
accepts by the signed link; the ticket moves with a fresh code."""
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.api.audit.models import AdminAuditLogs
from app.api.checkins.models import CheckIns
from app.api.ticket_cancel import service as ticket_cancel
from app.api.ticket_transfer import service as transfer
from app.api.ticket_transfer.models import TicketTransfers
from app.core.email import email as email_mod
from app.core.mail import links
from app.core.rate_limit import limiter
from tests.conftest import auth_header

API = "/api/v1"
NOW = datetime.now(timezone.utc)
QUESTIONS = [{"key": "college", "label": "College", "field_type": "text", "required": True}]


@pytest.fixture(autouse=True)
def _quiet(monkeypatch):
    sent: list = []
    monkeypatch.setattr(email_mod, "send_email", lambda **kw: (sent.append(kw), {"MessageId": f"ses-{len(sent)}"})[1])
    monkeypatch.setattr(email_mod, "send_email_with_attachment", lambda **kw: (sent.append(kw), {"MessageId": f"att-{len(sent)}"})[1])
    limiter.reset()
    return sent


@pytest.fixture
async def world(session, make_club, make_event, make_user, make_registration, mint_token):
    owner, club = await make_club(name="Transfer Club", email="transfer-club@example.com")
    event = await make_event(club=club, created_by=owner, name="Transfer Night", event_datetime=NOW + timedelta(days=5), additional_details=QUESTIONS)
    holder = await make_user(email="holder@example.com")
    reg = await make_registration(event=event, user=holder, full_name="Hari Holder", additional_details={"college": "CET"})
    await session.commit()
    return {"owner": owner, "club": club, "event": event, "holder": holder, "reg": reg, "h": auth_header(await mint_token(holder))}


def _token_of(row) -> str:
    return transfer.token_for(row)


async def test_offer_accept_moves_the_ticket(client, session, world):
    event, reg, h = world["event"], world["reg"], world["h"]
    old_code, rid, holder_id = reg.ticket_id, reg.id, world["holder"].id
    old_cancel = ticket_cancel.token_for(rid)

    # The ticket's own page says it can be transferred, and that it isn't checked in.
    page = (await client.get(f"{API}/events/tickets/{old_code}", headers=h)).json()
    assert page["transfer"]["can_transfer"] is True and page["transfer"]["pending"] is None
    assert page["checked_in"] is False and page["checked_in_at"] is None

    body = {"to_email": "Nila@example.com", "to_name": "Nila", "client_ref": "offer-ref-001"}
    r = await client.post(f"{API}/tickets/transfer/mine/{old_code}", json=body, headers=h)
    assert r.status_code == 201, r.text
    # Retried: the same transfer, not a second one.
    again = await client.post(f"{API}/tickets/transfer/mine/{old_code}", json={"to_email": "nila@example.com"}, headers=h)
    assert again.status_code == 200 and again.json()["transfer"]["id"] == r.json()["transfer"]["id"]
    other = await client.post(f"{API}/tickets/transfer/mine/{old_code}", json={"to_email": "someone@example.com"}, headers=h)
    assert other.status_code == 409 and other.json()["error_code"] == "TRANSFER_PENDING"
    state = (await client.get(f"{API}/tickets/transfer/mine/{old_code}", headers=h)).json()
    assert state["can_transfer"] is False and state["refusal"] == "transfer_pending" and state["pending"]["to_email_masked"].startswith("N")

    row = await session.scalar(select(TicketTransfers))
    token = _token_of(row)
    preview = (await client.get(f"{API}/tickets/transfer/accept/{token}")).json()
    assert preview["acceptable"] is True and preview["answers_required"] is True and preview["from_name"] == "Hari"
    assert [q["key"] for q in preview["questions"]] == ["college"]
    # The event asks questions: the new holder answers them.
    missing = await client.post(f"{API}/tickets/transfer/accept/{token}", json={"full_name": "Nila Nair"})
    assert missing.status_code == 400
    ok = await client.post(f"{API}/tickets/transfer/accept/{token}", json={"full_name": "Nila Nair", "phone": "9876543210", "additional_details": {"college": "MEC"}})
    assert ok.status_code == 200, ok.text
    got = ok.json()
    assert got["accepted"] is True and got["ticket_id"] != old_code and got.get("auth_token")
    replay = await client.post(f"{API}/tickets/transfer/accept/{token}", json={"full_name": "Nila Nair", "additional_details": {"college": "MEC"}})
    assert replay.status_code == 200 and replay.json()["replayed"] is True

    session.expire_all()
    from app.api.events.models import EventRegistrationsLink

    moved = await session.get(EventRegistrationsLink, rid)
    assert moved.full_name == "Nila Nair" and moved.email.lower() == "nila@example.com" and moved.phone == "9876543210"
    assert moved.ticket_id == got["ticket_id"] and moved.user_id != holder_id
    assert moved.additional_details == {"college": "MEC"} and moved.holder_version == 1 and moved.transferred_at is not None
    row = await session.scalar(select(TicketTransfers).execution_options(populate_existing=True))
    assert row.status == "accepted" and row.from_email == "holder@example.com" and row.from_ticket_id == old_code and row.from_answers == {"college": "CET"}
    actions = set((await session.scalars(select(AdminAuditLogs.action))).all())
    assert {"ticket.transfer.start", "ticket.transfer.accept"} <= actions

    # The old holder's cancel link no longer works; the old ticket page is gone for them.
    assert (await ticket_cancel.preview(session, old_cancel))["reason"] == "invalid"
    assert (await client.get(f"{API}/events/tickets/{old_code}", headers=h)).status_code in (403, 404)
    # The new holder's cancel link (version 1) does.
    assert (await ticket_cancel.preview(session, ticket_cancel.token_for(rid, 1)))["cancellable"] is True
    # Once only.
    assert (await transfer.refusal(session, moved, moved.event)) == "already_transferred"


async def test_the_old_code_is_refused_at_the_door(client, session, world, mint_token):
    reg = world["reg"]
    old_code = reg.ticket_id
    r = await client.post(f"{API}/tickets/transfer/mine/{old_code}", json={"to_email": "door@example.com"}, headers=world["h"])
    row = await session.scalar(select(TicketTransfers))
    ok = await client.post(f"{API}/tickets/transfer/accept/{_token_of(row)}", json={"full_name": "Dora", "additional_details": {"college": "X"}})
    assert r.status_code == 201 and ok.status_code == 200
    oh = auth_header(await mint_token(world["owner"]))
    scan = await client.post(f"{API}/events/{world['event'].id}/gate/scan", json={"code": old_code, "client_ref": "old-code-0001"}, headers=oh)
    assert scan.json()["outcome"] == "INVALID"
    scan = await client.post(f"{API}/events/{world['event'].id}/gate/scan", json={"code": ok.json()["ticket_id"], "client_ref": "new-code-0001"}, headers=oh)
    assert scan.json()["outcome"] == "CHECKED_IN"


async def test_refusals_cancel_and_expiry(client, session, world, mint_token):
    event, reg, h = world["event"], world["reg"], world["h"]
    code = reg.ticket_id
    url = f"{API}/tickets/transfer/mine/{code}"
    # The sender cancels a pending transfer; its link dies.
    assert (await client.post(url, json={"to_email": "a1@example.com"}, headers=h)).status_code == 201
    row = await session.scalar(select(TicketTransfers))
    token = _token_of(row)
    assert (await client.delete(url, headers=h)).json()["cancelled"] is True
    assert (await client.delete(url, headers=h)).json()["cancelled"] is False
    r = await client.post(f"{API}/tickets/transfer/accept/{token}", json={"full_name": "A", "additional_details": {"college": "X"}})
    assert r.status_code == 409 and r.json()["error_code"] == "TRANSFER_CANCELLED"
    # Expired after its time.
    assert (await client.post(url, json={"to_email": "a2@example.com"}, headers=h)).status_code == 201
    row = await session.scalar(select(TicketTransfers).where(TicketTransfers.status == "pending"))
    row.expires_at = NOW - timedelta(minutes=1)
    await session.commit()
    r = await client.post(f"{API}/tickets/transfer/accept/{_token_of(row)}", json={"full_name": "A", "additional_details": {"college": "X"}})
    assert r.status_code == 409 and r.json()["error_code"] == "TRANSFER_EXPIRED"
    # Own address, and the club's account address, refused.
    assert (await client.post(url, json={"to_email": "holder@example.com"}, headers=h)).json()["error_code"] == "SAME_HOLDER"
    # The club turns it off; then the cutoff.
    oh = auth_header(await mint_token(world["owner"]))
    s = await client.put(f"{API}/events/registration/{event.id}/transfers/settings", json={"enabled": False, "cutoff_hours": 24}, headers=oh)
    assert s.status_code == 200 and s.json()["enabled"] is False
    assert (await client.post(url, json={"to_email": "a3@example.com"}, headers=h)).json()["error_code"] == "NOT_ALLOWED"
    await client.put(f"{API}/events/registration/{event.id}/transfers/settings", json={"enabled": True, "cutoff_hours": 24 * 6}, headers=oh)
    assert (await client.post(url, json={"to_email": "a3@example.com"}, headers=h)).json()["error_code"] == "CUTOFF"
    listed = (await client.get(f"{API}/events/registration/{event.id}/transfers", headers=oh)).json()
    assert listed["settings"]["cutoff_hours"] == 144 and {i["status"] for i in listed["items"]} == {"cancelled", "expired"}


async def test_checked_in_and_unpaid_are_refused(session, world):
    event, reg = world["event"], world["reg"]
    session.add(CheckIns(event_id=event.id, registration_id=reg.id, checked_in_at=NOW))
    await session.commit()
    assert await transfer.refusal(session, reg, event) == "checked_in"
    paid_event = event
    paid_event.has_fee = True
    reg.is_paid = False
    await session.execute(CheckIns.__table__.delete())
    await session.commit()
    assert await transfer.refusal(session, reg, paid_event) == "pending_payment"


async def test_offer_by_the_tickets_own_link(client, session, world):
    code = world["reg"].ticket_id
    s = links.file_token("ticket", code)
    assert (await client.get(f"{API}/tickets/transfer/ticket/{code}", params={"s": "bad"})).status_code == 404
    state = (await client.get(f"{API}/tickets/transfer/ticket/{code}", params={"s": s})).json()
    assert state["can_transfer"] is True and state["enabled"] is True
    r = await client.post(f"{API}/tickets/transfer/ticket/{code}", params={"s": s}, json={"to_email": "linked@example.com"})
    assert r.status_code == 201
    row = await session.scalar(select(TicketTransfers))
    assert row.started_via == "link"
    assert (await client.delete(f"{API}/tickets/transfer/ticket/{code}", params={"s": s})).json()["cancelled"] is True


async def _move(client, session, world, to_email="moved@example.com"):
    code = world["reg"].ticket_id
    r = await client.post(f"{API}/tickets/transfer/mine/{code}", json={"to_email": to_email}, headers=world["h"])
    assert r.status_code == 201, r.text
    row = await session.scalar(select(TicketTransfers).where(TicketTransfers.status == "pending"))
    ok = await client.post(f"{API}/tickets/transfer/accept/{_token_of(row)}", json={"full_name": "Moved Person", "additional_details": {"college": "X"}})
    assert ok.status_code == 200, ok.text
    return ok.json()


async def test_a_transferred_paid_ticket_is_never_self_cancelled(client, session, world):
    """Owner, 10 Dec: the refund would go to whoever paid, so the club cancels it."""
    from app.response import CustomHTTPException

    event, reg = world["event"], world["reg"]
    event.has_fee, event.paid_self_cancel = True, True
    reg.is_paid = True
    await session.commit()
    rid = reg.id
    got = await _move(client, session, world)
    session.expire_all()
    from app.api.events.models import EventRegistrationsLink

    moved = await session.get(EventRegistrationsLink, rid)
    for attempt in (
        lambda: ticket_cancel.cancel_mine(session, moved.user_id, got["ticket_id"], None),
        lambda: ticket_cancel.cancel(session, ticket_cancel.token_for(rid, 1), None),
    ):
        with pytest.raises(CustomHTTPException) as err:
            await attempt()
        assert err.value.status_code == 409 and err.value.error_code == "transferred_paid"
    preview = await ticket_cancel.preview(session, ticket_cancel.token_for(rid, 1))
    assert preview["cancellable"] is False and preview["reason"] == "transferred_paid"


async def test_survey_and_missing_answers_links_follow_the_holder(client, session, world):
    from app.api.live import service as live
    from app.api.missing_answers import people as people_mod
    from app.api.missing_answers import service as missing

    event_id, rid = world["event"].id, world["reg"].id
    survey_old = live._survey_token(rid)
    answers_old = people_mod.signature(event_id, str(rid))
    # Never moved: the links already sent work as before.
    assert live._survey_token_ok(rid, survey_old, 0) and people_mod.signature_ok(event_id, str(rid), answers_old, 0)
    await _move(client, session, world)
    # Moved: the old holder's links stop working; the new holder's do.
    assert not live._survey_token_ok(rid, survey_old, 1)
    assert live._survey_token_ok(rid, live._survey_token(rid, 1), 1)
    from app.response import CustomHTTPException

    with pytest.raises(CustomHTTPException):
        await missing.resolve(session, event_id, str(rid), answers_old)
    assert (await missing.resolve(session, event_id, str(rid), people_mod.signature(event_id, str(rid), 1)))[2] == rid
