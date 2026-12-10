"""Batch 13 item 5 (club F8.4): a ticket type's "Sell at the door" switch;
walk-ups at the gate get that type."""
import uuid
from datetime import datetime, timedelta, timezone

from app.api.events.models import EventRegistrationsLink
from app.api.ticketing.models import TicketTypes
from tests.conftest import auth_header

API = "/api/v1"


async def _world(session, make_club, make_event, mint_token, *, door=True):
    owner, club = await make_club(name="Walk Club", email="walk-club@example.com")
    event = await make_event(club=club, created_by=owner, name="Walk Night", has_fee=True, reg_fee=299,
                             event_datetime=datetime.now(timezone.utc) + timedelta(minutes=10))
    general = TicketTypes(event_id=event.id, name="General", price=299, sort_order=0, is_default=True)
    at_door = TicketTypes(event_id=event.id, name="At the door", price=399, sort_order=1, sell_at_door=door)
    session.add_all([general, at_door])
    await session.commit()
    return event, general, at_door, auth_header(await mint_token(owner))


async def _walkup(client, event, h, **extra):
    return await client.post(f"{API}/events/{event.id}/gate/walkup", headers=h,
                             json={"name": "Walk In", "email": f"w{uuid.uuid4().hex[:6]}@example.com", "client_ref": uuid.uuid4().hex, **extra})


async def test_a_walkup_gets_the_door_type(client, session, make_club, make_event, mint_token):
    event, general, at_door, h = await _world(session, make_club, make_event, mint_token)
    ctx = (await client.get(f"{API}/events/{event.id}/gate/context", headers=h)).json()
    assert ctx["door_ticket_types"] == [{"id": at_door.id, "name": "At the door", "price": 399.0}]

    r = await _walkup(client, event, h)
    assert r.status_code == 200, r.text
    assert r.json()["outcome"] == "REGISTERED"
    reg = await session.get(EventRegistrationsLink, uuid.UUID(r.json()["attendee"]["id"]))
    await session.refresh(reg)
    assert reg.ticket_type_id == at_door.id and float(reg.actual_amount) == 399.0 and reg.is_paid

    refused = await _walkup(client, event, h, ticket_type_id=general.id)
    assert refused.status_code == 422 and refused.json()["error_code"] == "TICKET_TYPE_NOT_AT_DOOR"


async def test_with_no_door_type_a_walkup_is_as_before(client, session, make_club, make_event, mint_token):
    event, general, _, h = await _world(session, make_club, make_event, mint_token, door=False)
    ctx = (await client.get(f"{API}/events/{event.id}/gate/context", headers=h)).json()
    assert ctx["door_ticket_types"] == []
    r = await _walkup(client, event, h)
    assert r.status_code == 200, r.text
    reg = await session.get(EventRegistrationsLink, uuid.UUID(r.json()["attendee"]["id"]))
    await session.refresh(reg)
    assert reg.ticket_type_id == general.id
