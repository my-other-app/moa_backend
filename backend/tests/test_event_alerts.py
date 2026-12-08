"""Event alerts (batch 5, items 8 and 10): double opt-in, digests on the job
queue, signed unsubscribe links, the club's next event."""
import uuid
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlparse

import pytest
from sqlalchemy import select

from app.api.closeout.models import EventStatus
from app.api.event_alerts import service
from app.api.event_alerts.models import EventAlerts
from tests.conftest import auth_header

API = "/api/v1"


@pytest.fixture
def mails(monkeypatch):
    from app.core.email import email as email_mod
    from app.core.rate_limit import limiter

    monkeypatch.setattr(limiter, "enabled", False)
    sent = []
    monkeypatch.setattr(email_mod, "send_email", lambda **kw: sent.append(kw))
    return sent


def _link(mail, action):
    for part in (mail["text"] or "").split():
        if f"/event-alerts/{action}?" in part:
            q = parse_qs(urlparse(part).query)
            return urlparse(part).path, q["a"][0], q["t"][0]
    raise AssertionError(f"no {action} link in the mail")


async def _due(session, alert_id):
    from app.core import jobs

    row = await session.scalar(select(EventAlerts).where(EventAlerts.id == alert_id))
    row.next_run_at = datetime.now(timezone.utc) - timedelta(minutes=1)
    row.watermark = datetime.now(timezone.utc) - timedelta(days=2)
    await session.commit()
    await service.hand_out(session)
    await jobs.settle()


async def test_a_stranger_confirms_by_mail_gets_a_digest_once_and_unsubscribes(client, session, mails, make_club, make_event):
    owner, club = await make_club(name="Alert Club", email="alert-club@example.com")
    await session.commit()
    body = {"email": "Reader@Example.com", "filters": {"q": "Robotics", "type": "in_person"}, "label": "Robotics events"}
    r = await client.post(f"{API}/event-alerts", json=body)
    assert r.status_code == 200, r.text
    assert r.json() == {"status": "confirm_sent", "kind": "search", "id": None, "label": None, "filters": None, "club_id": None,
                        "source_event_id": None, "created_at": None, "last_sent_at": None}
    assert len(mails) == 1 and mails[0]["recipients"] == ["reader@example.com"]
    # Asked again at once: the same answer, no second mail.
    assert (await client.post(f"{API}/event-alerts", json=body)).json()["status"] == "confirm_sent"
    assert len(mails) == 1
    path, a, t = _link(mails[0], "confirm")
    assert "t work</h1>" in (await client.get(path, params={"a": a, "t": "wrong"})).text
    assert "Turn it on" in (await client.get(path, params={"a": a, "t": t})).text  # a page; nothing changed yet
    row = await session.scalar(select(EventAlerts).where(EventAlerts.email == "reader@example.com"))
    assert row.confirmed_at is None
    assert "is on" in (await client.post(path, params={"a": a, "t": t})).text
    await session.refresh(row)
    assert row.confirmed_at is not None and row.next_run_at is not None

    now = datetime.now(timezone.utc)
    await make_event(club=club, created_by=owner, name="Robotics Night", event_datetime=now + timedelta(days=4),
                     lifecycle=EventStatus.published, location_name="Kochi")
    await make_event(club=club, created_by=owner, name="Pottery Night", event_datetime=now + timedelta(days=4), lifecycle=EventStatus.published)
    await session.commit()
    await _due(session, row.id)
    digest = [m for m in mails if m["subject"].startswith("This week: 1 new event")]
    assert len(digest) == 1 and "Robotics Night" in digest[0]["text"] and "Pottery" not in digest[0]["text"]
    assert digest[0]["headers"]["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"
    # Batch 7: the digest is weekly -- the next one a week on.
    await session.refresh(row)
    assert row.next_run_at - row.last_sent_at == timedelta(days=7)
    assert service.out(row)["frequency"] == "weekly"
    # Nothing newer: no second mail.
    await session.refresh(row)
    row.next_run_at = now - timedelta(minutes=1)
    await session.commit()
    await service.hand_out(session)
    from app.core import jobs

    await jobs.settle()
    assert len([m for m in mails if m["subject"].startswith("This week: 1 new event")]) == 1
    path, a, t = _link(digest[0], "unsubscribe")
    assert "stopped" in (await client.post(path, params={"a": a, "t": t})).text
    await session.refresh(row)
    assert row.ended_at is not None and row.end_reason == "unsubscribed"


async def test_a_verified_account_is_on_at_once_lists_and_stops_its_alerts(client, session, mails, make_user, mint_token):
    me = await make_user(email="alerts-me@example.com", username="alertsme")
    me.email_verified_at = datetime.now(timezone.utc)
    other = await make_user(email="alerts-other@example.com", username="alertsother")
    await session.commit()
    h = auth_header(await mint_token(me))
    first = (await client.post(f"{API}/event-alerts", json={"filters": {"price": "free"}}, headers=h)).json()
    assert first["status"] == "active" and first["filters"] == {"price": "free"} and mails == []
    second = (await client.post(f"{API}/event-alerts", json={"filters": {"q": "jazz", "lat": 9.98, "lng": 76.3}}, headers=h)).json()
    assert second["filters"] == {"q": "jazz", "lat": 9.98, "lng": 76.3, "radius_km": 50.0}
    page = (await client.get(f"{API}/user/event-alerts", params={"limit": 1}, headers=h)).json()
    assert [i["id"] for i in page["items"]] == [second["id"]] and page["next"]
    rest = (await client.get(f"{API}/user/event-alerts", params={"limit": 1, "after": page["next"]}, headers=h)).json()
    assert [i["id"] for i in rest["items"]] == [first["id"]] and rest["next"] is None
    oh = auth_header(await mint_token(other))
    assert (await client.delete(f"{API}/user/event-alerts/{first['id']}", headers=oh)).status_code == 404
    assert (await client.delete(f"{API}/user/event-alerts/{first['id']}", headers=h)).status_code == 200
    assert len((await client.get(f"{API}/user/event-alerts", headers=h)).json()["items"]) == 1
    # Another address from a signed-in account still needs confirming.
    assert (await client.post(f"{API}/event-alerts", json={"email": "elsewhere@example.com"}, headers=h)).json()["status"] == "confirm_sent"
    bad = await client.post(f"{API}/event-alerts", json={"email": "x@example.com", "filters": {"lat": 9.9}})
    assert bad.status_code == 422


async def test_tell_me_about_the_next_one_mails_once_when_the_club_publishes(client, session, mails, make_club, make_event, make_user, mint_token):
    owner, club = await make_club(name="Next Club", email="next-club@example.com")
    now = datetime.now(timezone.utc)
    closed = await make_event(club=club, created_by=owner, name="Last Year's Meetup", event_datetime=now - timedelta(days=30), lifecycle=EventStatus.closed)
    me = await make_user(email="next-me@example.com", username="nextme")
    me.email_verified_at = now
    await session.commit()
    h = auth_header(await mint_token(me))
    r = (await client.post(f"{API}/event-alerts", json={"kind": "club_next", "event_id": closed.id}, headers=h)).json()
    assert r["status"] == "active" and r["club_id"] == club.id and r["label"] == "The next event from Next Club"
    assert (await client.post(f"{API}/event-alerts", json={"kind": "club_next", "event_id": 999999}, headers=h)).status_code == 404
    await _due(session, r["id"])
    assert mails == []  # nothing new yet
    await make_event(club=club, created_by=owner, name="This Year's Meetup", event_datetime=now + timedelta(days=20), lifecycle=EventStatus.published)
    await session.commit()
    await _due(session, r["id"])
    assert len(mails) == 1 and mails[0]["subject"] == "Next Club announced its next event" and "This Year's Meetup" in mails[0]["text"]
    row = await session.get(EventAlerts, uuid.UUID(r["id"]))
    assert row.ended_at is not None and row.end_reason == "sent"


async def test_unconfirmed_alerts_go_after_a_week_and_the_cap_holds(client, session, mails, monkeypatch):
    r = await client.post(f"{API}/event-alerts", json={"email": "slow@example.com", "filters": {"q": "slow"}})
    assert r.status_code == 200
    row = await session.scalar(select(EventAlerts).where(EventAlerts.email == "slow@example.com"))
    row.created_at = datetime.now(timezone.utc) - timedelta(days=8)
    await session.commit()
    assert (await service.hand_out(session))["expired_unconfirmed"] == 1
    monkeypatch.setattr(service, "MAX_PER_EMAIL", 2)
    for q in ("a", "b"):
        assert (await client.post(f"{API}/event-alerts", json={"email": "cap@example.com", "filters": {"q": q}})).status_code == 200
    third = await client.post(f"{API}/event-alerts", json={"email": "cap@example.com", "filters": {"q": "c"}})
    assert third.status_code == 422 and third.json()["error_code"] == "TOO_MANY_ALERTS"
