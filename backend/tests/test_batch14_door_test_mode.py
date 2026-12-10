"""Batch 14: the door's explicit test mode (checkins/test_mode.py). Only
scans sent with test_mode (or X-Gate-Test-Mode) are tests: they admit
nobody, are recorded apart, and are left out of every figure."""
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select

from app.api.analytics import service as analytics
from app.api.checkins.models import CheckIns, DoorTestScans
from tests.conftest import auth_header

API = "/api/v1"
NOW = datetime.now(timezone.utc)


async def test_a_test_scan_admits_nobody_and_is_counted_apart(client, session, make_club, make_event, make_user, make_registration, mint_token):
    owner, club = await make_club(name="Test Door Club", email="test-door@example.com")
    event = await make_event(club=club, created_by=owner, name="Test Door Night", event_datetime=NOW + timedelta(days=2))
    reg = await make_registration(event=event, user=await make_user(email="tm-guest@example.com"))
    await session.commit()
    h = auth_header(await mint_token(owner))
    url = f"{API}/events/{event.id}/gate/scan"

    r = await client.post(url, json={"code": reg.ticket_id, "client_ref": "test-ref-0001", "test_mode": True}, headers=h)
    assert r.status_code == 200, r.text
    got = r.json()
    assert got["test_mode"] is True and got["outcome"] == "CHECKED_IN" and got["replayed"] is False
    # The ticket is good: it would admit whenever the door is open.
    assert got["test"]["would_admit"] == got["test"]["door_open"]
    # A retry is recorded once; the header works as the body does.
    r = await client.post(url, json={"code": reg.ticket_id, "client_ref": "test-ref-0001"}, headers={**h, "X-Gate-Test-Mode": "1"})
    assert r.json()["replayed"] is True
    r = await client.post(url, json={"code": "MOA-NOPE-NOPE", "client_ref": "test-ref-0002", "test_mode": True}, headers=h)
    assert r.json()["outcome"] == "INVALID" and r.json()["test_mode"] is True
    # The offline queue's test scans too.
    r = await client.post(f"{API}/events/{event.id}/gate/scan-batch", json={"scans": [{"code": reg.ticket_id, "client_ref": "test-ref-0003", "test_mode": True}]}, headers=h)
    assert r.json()["results"][0]["response"]["test_mode"] is True
    # By hand, in test mode.
    r = await client.post(f"{API}/events/{event.id}/gate/check-in/{reg.id}", json={"test_mode": True}, headers=h)
    assert r.status_code == 200 and r.json()["test_mode"] is True

    assert await session.scalar(select(func.count()).select_from(CheckIns)) == 0
    await session.refresh(reg)
    assert reg.is_attended is False
    assert await session.scalar(select(func.count()).select_from(DoorTestScans)) == 4

    figures = await analytics.figures(session, event, NOW)
    assert figures["total_admitted"] == 0
    assert figures["test_scans"]["count"] == 4 and figures["test_scans"]["source"] == "test_mode"
    summary = (await client.get(f"{API}/events/{event.id}/summary", headers=h)).json()
    assert summary["test_scans"]["count"] == 4


async def test_a_real_scan_still_admits(client, session, make_club, make_event, make_user, make_registration, mint_token):
    owner, club = await make_club(name="Real Door Club", email="real-door@example.com")
    event = await make_event(club=club, created_by=owner, name="Real Door Night", event_datetime=NOW + timedelta(minutes=10))
    reg = await make_registration(event=event, user=await make_user(email="real-guest@example.com"))
    await session.commit()
    h = auth_header(await mint_token(owner))
    r = await client.post(f"{API}/events/{event.id}/gate/scan", json={"code": reg.ticket_id, "client_ref": "real-ref-0001"}, headers=h)
    assert r.json()["outcome"] == "CHECKED_IN" and r.json()["test_mode"] is False
    # An admission before the start is a real one now.
    figures = await analytics.figures(session, event, datetime.now(timezone.utc))
    assert figures["total_admitted"] == 1 and figures["test_scans"]["count"] == 0
    # A test scan of an admitted ticket says so, and changes nothing.
    r = await client.post(f"{API}/events/{event.id}/gate/scan", json={"code": reg.ticket_id, "client_ref": "test-ref-0009", "test_mode": True}, headers=h)
    assert r.json()["outcome"] == "ALREADY_CHECKED_IN" and r.json()["test"]["would_admit"] is False
    assert await session.scalar(select(func.count()).select_from(CheckIns)) == 1
