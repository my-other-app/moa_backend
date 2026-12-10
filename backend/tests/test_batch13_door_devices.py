"""Batch 13 item 4: "door mode on N phones" (club F2.x) from the gate's own
requests (checkins/devices.py), and the test scans left out of the door's
figures (club F5.4)."""
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select

from app.api.analytics import service as analytics
from app.api.checkins.models import CheckIns, GateDevices
from tests.conftest import auth_header

API = "/api/v1"
NOW = datetime.now(timezone.utc)


async def test_phones_with_the_console_open_are_counted(client, session, make_club, make_event, mint_token):
    owner, club = await make_club(name="Door Club", email="door-club@example.com")
    event = await make_event(club=club, created_by=owner, name="Door Night", event_datetime=NOW + timedelta(hours=1))
    await session.commit()
    h = auth_header(await mint_token(owner))
    for device in ("phone-a", "phone-b", "phone-a"):
        r = await client.get(f"{API}/events/{event.id}/gate/context", headers={**h, "X-Gate-Device": device})
        assert r.status_code == 200, r.text
    assert await session.scalar(select(func.count()).select_from(GateDevices)) == 2

    got = (await client.get(f"{API}/events/{event.id}/door-devices", headers=h)).json()
    assert got["counts"]["phones"] == 2 and got["counts"]["kiosks"] == 0
    assert len(got["items"]) == 2 and all(i["active"] and i["kind"] == "web" for i in got["items"])
    summary = (await client.get(f"{API}/events/{event.id}/summary", headers=h)).json()
    assert summary["door_devices"]["phones"] == 2

    # A phone not seen for a few minutes is off.
    await session.execute(GateDevices.__table__.update().values(last_seen_at=NOW - timedelta(minutes=5)))
    await session.commit()
    assert (await client.get(f"{API}/events/{event.id}/door-devices", headers=h)).json()["counts"]["phones"] == 0


async def test_early_admissions_count_as_admissions(session, make_club, make_event, make_user, make_registration):
    """Batch 14 replaced "before the doors open = a test scan" with the
    door's explicit test mode: every check-in is a real admission."""
    owner, club = await make_club(name="Scan Club", email="scan-club@example.com")
    start = NOW - timedelta(hours=1)
    event = await make_event(club=club, created_by=owner, name="Scan Night", event_datetime=start, open_before_minutes=30)
    times = [start - timedelta(days=1), start - timedelta(hours=2), start - timedelta(minutes=10), start + timedelta(minutes=5)]
    for i, at in enumerate(times):
        reg = await make_registration(event=event, user=await make_user(email=f"scan-{i}@example.com"), is_attended=True)
        session.add(CheckIns(event_id=event.id, registration_id=reg.id, checked_in_at=at))
    await session.commit()
    figures = await analytics.figures(session, event, NOW)
    assert figures["total_admitted"] == 4
    assert figures["test_scans"]["count"] == 0 and figures["test_scans"]["source"] == "test_mode"
    assert figures["timing"]["first_admit_at"] == times[0].isoformat()
