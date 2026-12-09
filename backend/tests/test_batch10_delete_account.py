"""Batch 10 item 4: the account's own deletion, as the app calls it
(settings_page.dart: DELETE {API_BASE_URL=/api/v1}/user/delete, signed in;
200 → sign out), and what goes with the account."""
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import select

from app.api.approvals.models import RegistrationRequests
from app.api.auth.sessions import UserSessions
from app.api.ticketing.models import TicketTypes, WaitlistEntries
from tests.conftest import auth_header

API = "/api/v1"


async def test_the_apps_call_deletes_the_account_and_its_open_places(client, session, make_club, make_event, make_user, mint_token):
    owner, club = await make_club(name="Del Club", email="b10-del-club@example.com")
    event = await make_event(club=club, created_by=owner, name="Del Night",
                             event_datetime=datetime.now(timezone.utc) + timedelta(days=3))
    me = await make_user(email="b10-del-me@example.com")
    other = await make_user(email="b10-del-other@example.com")
    tt = TicketTypes(event_id=event.id, name="General", price=Decimal("100"))
    session.add(tt)
    await session.flush()
    now = datetime.now(timezone.utc)
    offered = WaitlistEntries(event_id=event.id, ticket_type_id=tt.id, user_id=me.id, full_name="Me", email=me.email,
                              status="offered", offer_token="tok-" + uuid.uuid4().hex, offered_at=now,
                              offer_expires_at=now + timedelta(hours=2))
    theirs = WaitlistEntries(event_id=event.id, ticket_type_id=tt.id, user_id=other.id, full_name="Other", email=other.email,
                             status="waiting")
    request = RegistrationRequests(event_id=event.id, user_id=me.id, full_name="Me", email=me.email, token=secrets.token_hex(16))
    session.add_all([offered, theirs, request])
    await session.commit()
    h = auth_header(await mint_token(me))

    r = await client.delete(f"{API}/user/delete", headers=h)
    # The contract the app reads: 200 and a message (it signs out on 200).
    assert r.status_code == 200 and r.json() == {"message": "User deleted successfully."}, r.text
    # The token is dead at once: a second press, or the app's own sign-out call, is 401.
    assert (await client.delete(f"{API}/user/delete", headers=h)).status_code == 401
    # Signed out of every device.
    open_sessions = await session.scalars(select(UserSessions).where(UserSessions.user_id == me.id, UserSessions.revoked == False))  # noqa: E712
    assert open_sessions.all() == []

    for row in (offered, theirs, request):
        await session.refresh(row)
    assert (offered.status, offered.offer_token) == ("left", None) and offered.closed_at is not None
    assert request.status == "withdrawn"
    # Someone else's entry is not closed: the place the offer held moved on to them.
    assert theirs.status == "offered"


async def test_signed_out_it_is_refused(client, session):
    assert (await client.delete(f"{API}/user/delete")).status_code in (401, 403)
