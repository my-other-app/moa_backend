"""Batch 21 (docs/scale/BATCH21.md): the owner's decisions of 11 Dec.

- Door re-entry: a guest already in is "Already in" to volunteers and gate
  links; only an organiser may "Let in again", recorded and counted.
- Cloudflare Turnstile before POST /auth/email/login-code.
- N5: a suspended author is also emailed.
"""
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.api.analytics import service as analytics
from app.api.checkins.gate_auth import GateActor
from app.api.checkins.models import CheckInReentries, CheckIns
from app.config import settings
from app.core import turnstile
from app.core.rate_limit import limiter
from tests.test_checkins import _scan, _url, background, outbox, world  # noqa: F401  (fixtures)

API = "/api/v1"


# --- door re-entry ------------------------------------------------------------------


@pytest.fixture
async def live(session, world):  # noqa: F811
    # The door is open (open mode) whatever the clock: the event is "on" now.
    world["event"].event_datetime = datetime.now(timezone.utc) - timedelta(minutes=10)
    await session.commit()
    return world


async def test_a_volunteer_sees_already_in_and_cannot_let_them_in_again(client, session, live):
    w = live
    assert (await client.post(_url(w, "/gate/scan"), json=_scan(w["a"].ticket_id), headers=w["vol"])).json()["outcome"] == "CHECKED_IN"
    ctx = await client.get(_url(w, "/gate/context"), headers=w["vol"])
    assert ctx.json()["permissions"]["let_in_again"] is False
    plain = (await client.post(_url(w, "/gate/scan"), json=_scan(w["a"].ticket_id), headers=w["vol"])).json()
    assert plain["outcome"] == "ALREADY_CHECKED_IN" and plain["again"] is False and plain["reentries"] == 0 and plain["may_let_in_again"] is False
    again = await client.post(_url(w, "/gate/scan"), json={**_scan(w["a"].ticket_id), "again": True}, headers=w["vol"])
    assert again.status_code == 403 and again.json()["error_code"] == "ORGANISER_ONLY"
    by_hand = await client.post(_url(w, f"/gate/check-in/{w['a'].id}"), json={"door": "Desk", "again": True}, headers=w["vol"])
    assert by_hand.status_code == 403 and by_hand.json()["error_code"] == "ORGANISER_ONLY"
    assert not (await session.scalars(select(CheckInReentries.id))).all()
    # The offline queue follows the same rule.
    batch = await client.post(_url(w, "/gate/scan-batch"), json={"scans": [{**_scan(w["a"].ticket_id), "again": True}]}, headers=w["vol"])
    res = batch.json()["results"][0]["response"]
    assert res["outcome"] == "ALREADY_CHECKED_IN" and res["again"] is False and "organiser" in res["error"]
    assert not (await session.scalars(select(CheckInReentries.id))).all()


async def test_an_organiser_lets_a_guest_in_again_recorded_and_counted(client, session, live):
    w = live
    h = w["club"]
    assert (await client.post(_url(w, "/gate/scan"), json=_scan(w["a"].ticket_id, door="Gate A"), headers=w["vol"])).json()["outcome"] == "CHECKED_IN"
    plain = await client.post(_url(w, "/gate/scan"), json=_scan(w["a"].ticket_id), headers=h)
    # Without the override even an organiser gets "Already in", with the button allowed.
    assert plain.json()["outcome"] == "ALREADY_CHECKED_IN" and plain.json()["again"] is False and plain.json()["may_let_in_again"] is True
    ref = uuid.uuid4().hex
    first = await client.post(_url(w, "/gate/scan"), json={**_scan(w["a"].ticket_id, door="Gate B", ref=ref), "again": True}, headers=h)
    assert first.status_code == 200, first.text
    assert first.json()["outcome"] == "CHECKED_IN" and first.json()["again"] is True and first.json()["reentries"] == 1
    # A retry of the same press counts once.
    retry = await client.post(_url(w, "/gate/scan"), json={**_scan(w["a"].ticket_id, door="Gate B", ref=ref), "again": True}, headers=h)
    assert retry.json()["replayed"] is True and retry.json()["reentries"] == 1
    # By hand at the desk, and from the offline queue.
    hand = await client.post(_url(w, f"/gate/check-in/{w['a'].id}"), json={"again": True, "door": "Desk"}, headers=h)
    assert hand.json()["again"] is True and hand.json()["reentries"] == 2
    batch = await client.post(_url(w, "/gate/scan-batch"), json={"scans": [{**_scan(w["a"].ticket_id, door="Gate B"), "again": True}]}, headers=h)
    assert batch.json()["results"][0]["response"]["reentries"] == 3

    rows = (await session.scalars(select(CheckInReentries).order_by(CheckInReentries.id))).all()
    assert len(rows) == 3 and {r.door_label for r in rows} == {"Gate B", "Desk"} and all(r.let_in_by is not None for r in rows)
    log = (await client.get(_url(w, "/check-ins"), headers=h)).json()
    (row,) = log["items"]
    assert row["again"] is True and row["re_entries"] == 3 and row["last_again_at"]
    assert log["facets"]["re_entries"] == 3 and log["facets"]["re_entered_guests"] == 1
    figures = await analytics.figures(session, w["event"])
    assert figures["re_entries"] == 3 and figures["total_admitted"] == 1
    assert sum(d["re_entries"] for d in figures["by_door"]) == 3
    # Who scanned at each door: the volunteer at Gate A.
    gate_a = next(d for d in figures["by_door"] if d["name"] == "Gate A")
    assert gate_a["scanners"] == [{"id": w["volunteer"].user_id, "name": "Vani Rao", "admits": 1}]

    # Undoing the check-in takes the re-entries with it.
    assert (await client.delete(_url(w, f"/gate/check-in/{w['a'].id}"), headers=h)).status_code == 200
    session.expire_all()
    assert not (await session.scalars(select(CheckInReentries.id))).all()


async def test_test_mode_says_would_be_refused_already_in_for_volunteers(client, session, live):
    w = live
    await client.post(_url(w, "/gate/scan"), json=_scan(w["a"].ticket_id), headers=w["club"])
    vol = await client.post(_url(w, "/gate/scan"), json={**_scan(w["a"].ticket_id), "test_mode": True}, headers=w["vol"])
    assert vol.json()["outcome"] == "ALREADY_CHECKED_IN"
    assert vol.json()["test"] == {"would_admit": False, "door_open": True, "refused": "ALREADY_IN"}
    org = await client.post(_url(w, "/gate/scan"), json={**_scan(w["a"].ticket_id), "test_mode": True, "again": True}, headers=w["club"])
    assert org.json()["outcome"] == "CHECKED_IN" and org.json()["again"] is True and org.json()["test_mode"] is True
    assert org.json()["test"]["would_admit"] is True and org.json()["test"]["let_in_again"] is True
    # A test writes no re-entry.
    assert (await session.scalar(select(CheckIns.reentry_count).where(CheckIns.registration_id == w["a"].id))) == 0


def test_door_role_members_and_gate_links_are_not_organisers():
    assert GateActor(kind="user", name="Owner", full=True).may_let_in_again is True
    assert GateActor(kind="user", name="Door member", full=True, organiser=False).may_let_in_again is False
    assert GateActor(kind="door", name="Gate A", can_check_in=True).may_let_in_again is False
    assert GateActor(kind="kiosk", name="Kiosk", full=True).may_let_in_again is False


# --- Turnstile ----------------------------------------------------------------------


@pytest.fixture
def no_limits(monkeypatch):
    monkeypatch.setattr(limiter, "enabled", False)


async def test_login_code_without_a_turnstile_key_works_as_before(client, monkeypatch, no_limits):
    monkeypatch.setattr(settings, "TURNSTILE_SECRET_KEY", "")
    monkeypatch.setattr("app.api.auth.login_code.request_code", lambda email: None)
    r = await client.post(f"{API}/auth/email/login-code", json={"email": "someone@example.com"})
    assert r.status_code == 204


async def test_login_code_checks_the_turnstile_token(client, monkeypatch, no_limits):
    monkeypatch.setattr(settings, "TURNSTILE_SECRET_KEY", "0x4AAA-secret")
    asked: list = []
    monkeypatch.setattr("app.api.auth.login_code.request_code", lambda email: asked.append(email))

    async def verify(secret, token, ip):
        assert secret == "0x4AAA-secret"
        return {"success": token == "good-token", "error-codes": [] if token == "good-token" else ["invalid-input-response"]}

    monkeypatch.setattr(turnstile, "_siteverify", verify)
    missing = await client.post(f"{API}/auth/email/login-code", json={"email": "someone@example.com"})
    assert missing.status_code == 400 and missing.json()["error_code"] == "CAPTCHA_REQUIRED"
    bad = await client.post(f"{API}/auth/email/login-code", json={"email": "someone@example.com", "turnstile_token": "forged"})
    assert bad.status_code == 400 and bad.json()["error_code"] == "CAPTCHA_FAILED"
    assert asked == []
    good = await client.post(f"{API}/auth/email/login-code", json={"email": "someone@example.com", "turnstile_token": "good-token"})
    assert good.status_code == 204 and asked == ["someone@example.com"]


async def test_a_cloudflare_outage_lets_the_request_through(monkeypatch):
    monkeypatch.setattr(settings, "TURNSTILE_SECRET_KEY", "0x4AAA-secret")

    async def down(*a):
        raise TimeoutError("cloudflare")

    monkeypatch.setattr(turnstile, "_siteverify", down)
    assert await turnstile.check("any", "1.2.3.4") is None


# --- N5: the suspended author's email -----------------------------------------------


def test_the_suspension_email_names_the_rule():
    from app.api.reports import service as reports

    mail = reports.suspension_mail("comment", "harassment", "Writer Person")
    assert mail["subject"].endswith("account was suspended")
    assert "Hi Writer," in mail["text"] and "our rule on harassment" in mail["text"] and settings.SUPPORT_FROM_ADDRESS in mail["text"]
