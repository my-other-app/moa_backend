"""Batch 20 (docs/scale/BATCH20.md): the optional fields the admin and club
redesigns read: N5 report outcome notes, the door's lost tickets and opening
time, my-alerts `total`."""
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from app.api.analytics import service as analytics
from app.api.checkins.models import CheckIns, CheckInVia, DoorMode, Doors
from app.api.notifications.models import Notifications
from app.api.reports import service as reports
from tests.test_reports import API, _report, world  # noqa: F401  (fixture)


async def test_acting_on_a_report_tells_the_author_the_rule_and_thanks_the_reporters(client, session, world):  # noqa: F811
    h, comment, people = world["h"], world["comment"], world["people"]
    a = (await _report(client, h["fan"], "comment", comment["id"], reason="spam")).json()
    await _report(client, h["fan2"], "comment", comment["id"], reason="spam")
    r = await client.post(f"{API}/admin/reports/{a['id']}/resolve", json={"action": "remove_content", "note": "internal only"}, headers=world["admin_h"])
    assert r.status_code == 200, r.text
    rows = (await session.scalars(select(Notifications).where(Notifications.type.in_(("report_outcome_author", "report_outcome_reporter"))))).all()
    by_user = {n.user_id: n for n in rows}
    author = by_user[people["writer"].id]
    assert author.title == "We removed your comment" and "our rule on spam" in author.description
    for fan in ("fan", "fan2"):
        n = by_user[people[fan].id]
        assert n.title == "Thanks, we acted on your report" and "we removed the comment" in n.description
    assert all("internal only" not in n.description for n in rows)
    assert len(rows) == 3


async def test_a_dismissed_report_tells_nobody(client, session, world):  # noqa: F811
    a = (await _report(client, world["h"]["fan"], "comment", world["comment"]["id"])).json()
    await client.post(f"{API}/admin/reports/{a['id']}/resolve", json={"action": "dismiss"}, headers=world["admin_h"])
    assert not (await session.scalars(select(Notifications.id).where(Notifications.type.like("report_outcome%")))).all()


def test_outcome_lines_for_a_suspension():
    lines = reports.outcome_lines("thread", "suspend_author", "hate")
    assert lines["author"][0] == "Your account was suspended" and "hate speech" in lines["author"][1]
    assert "suspended its author's account" in lines["reporter"][1]


async def test_the_door_counts_lost_tickets_and_says_when_it_opened(session, make_club, make_event, make_user, make_registration):
    owner, club = await make_club(name="B20 Door", email=f"b20d-{uuid.uuid4().hex[:6]}@example.com")
    now = datetime.now(timezone.utc)
    event = await make_event(club=club, created_by=owner, name="Door Night", event_datetime=now - timedelta(minutes=20), duration=3.0,
                             door_mode=DoorMode.auto, open_before_minutes=30)
    door = Doors(event_id=event.id, name="Help desk")
    session.add(door)
    await session.flush()
    for i, via in enumerate((CheckInVia.gate, CheckInVia.desk, CheckInVia.desk)):
        reg = await make_registration(event=event, user=await make_user(email=f"b20-{i}-{uuid.uuid4().hex[:6]}@example.com"))
        session.add(CheckIns(event_id=event.id, registration_id=reg.id, door_id=door.id, via=via, checked_in_at=now - timedelta(minutes=5 - i)))
    await session.commit()
    out = await analytics.figures(session, event, now)
    assert out["by_door"][0]["lost_tickets"] == 2 and out["by_door"][0]["admits"] == 3
    assert out["timing"]["door_opened_at"] == (event.event_datetime - timedelta(minutes=30)).isoformat()
    # A door opened by hand has no opening time to give.
    event.door_mode = DoorMode.open
    await session.commit()
    assert (await analytics.figures(session, event, now))["timing"]["door_opened_at"] is None


async def test_my_alerts_total(client, session, make_admin, mint_token):
    from app.api.admin_alerts import service as alerts
    from tests.conftest import auth_header

    admin = await make_admin(email=f"b20a-{uuid.uuid4().hex[:6]}@example.com")
    for i in range(3):
        await alerts.notify(session, "job_dead", title=f"Job {i}", body="", data={"i": i}, dedupe=False)
    await session.commit()
    r = await client.get(f"{API}/admin/my-alerts", params={"limit": 2}, headers=auth_header(await mint_token(admin)))
    assert r.status_code == 200, r.text
    body = r.json()
    assert len(body["items"]) == 2 and body["total"] >= 3
    nxt = await client.get(f"{API}/admin/my-alerts", params={"limit": 2, "before": body["next_before"]}, headers=auth_header(await mint_token(admin)))
    assert "total" not in nxt.json()


async def test_batch21_a_suspended_author_is_also_emailed_the_rule(client, session, world, monkeypatch):  # noqa: F811
    """Batch 21 (owner, 11 Dec): a suspended account can't open the app, so the author gets an email too."""
    from app.core.email import email as email_mod

    sent: list[dict] = []
    monkeypatch.setattr(email_mod, "send_email", lambda **kw: (sent.append(kw), {"MessageId": "m"})[1])
    a = (await _report(client, world["h"]["fan"], "comment", world["comment"]["id"], reason="harassment")).json()
    r = await client.post(f"{API}/admin/reports/{a['id']}/resolve", json={"action": "suspend_author", "note": "internal only"}, headers=world["admin_h"])
    assert r.status_code == 200, r.text
    mails = [m for m in sent if m["recipients"] == [world["people"]["writer"].email]]
    assert len(mails) == 1
    assert "suspended" in mails[0]["subject"] and "our rule on harassment" in mails[0]["text"] and "internal only" not in mails[0]["text"]
    assert mails[0]["idempotency_key"].startswith("report-suspended:")
    # A removal (no suspension) sends no email.
    sent.clear()
    b = (await _report(client, world["h"]["fan2"], "thread", world["thread"]["id"], reason="spam")).json()
    await client.post(f"{API}/admin/reports/{b['id']}/resolve", json={"action": "remove_content"}, headers=world["admin_h"])
    assert not [m for m in sent if m["recipients"] == [world["people"]["writer"].email] and "suspended" in m["subject"]]
