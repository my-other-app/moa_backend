"""Batch 18 (docs/scale/BATCH18.md): the online reminder an hour before,
the payout email, and unsubscribing from a club's marketing-style emails."""
import uuid
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlparse

import pytest
from sqlalchemy import func, select

from app.api.club_optouts import service as optouts
from app.api.club_optouts.models import ClubEmailOptOuts
from app.api.deliveries import pipeline
from app.api.emails import figures
from app.api.emails import service as emails
from app.api.emails.models import MessageDeliveries, Messages
from app.api.events import online_reminder
from app.api.notifications.models import Notifications
from app.core import jobs
from tests.admin_ops_support import captured_payment, role_headers
from tests.conftest import auth_header
from tests.test_emails import background, jobs_finished, outbox  # noqa: F401  (fixtures)

API = "/api/v1"
NOW = datetime.now(timezone.utc).replace(second=0, microsecond=0)


async def _settle():
    await jobs.settle()
    await pipeline.drain()


# ─── 1. The online reminder ──────────────────────────────────────────────


@pytest.fixture
async def online(session, make_club, make_event, make_user, make_registration):
    owner, club = await make_club(name="B18 Online", email=f"b18o-{uuid.uuid4().hex[:6]}@example.com")
    start = NOW + timedelta(minutes=50)
    event = await make_event(club=club, created_by=owner, name="Cloud Night", event_datetime=start, duration=2.0,
                             is_online=True, url="https://zoom.us/j/123456")
    good = await make_registration(event=event, user=await make_user(email=f"b18-good-{uuid.uuid4().hex[:6]}@example.com"), full_name="Ananya Iyer")
    revoked = await make_registration(event=event, user=await make_user(email=f"b18-rev-{uuid.uuid4().hex[:6]}@example.com"), full_name="Bala K")
    revoked.ticket_revoked_at = NOW - timedelta(days=1)
    gone = await make_registration(event=event, user=await make_user(email=f"b18-gone-{uuid.uuid4().hex[:6]}@example.com"), full_name="Chitra N")
    gone.is_deleted = True
    venue = await make_event(club=club, created_by=owner, name="Hall Night", event_datetime=start, duration=2.0, is_online=False)
    await make_registration(event=venue, user=await make_user(email=f"b18-venue-{uuid.uuid4().hex[:6]}@example.com"))
    later = await make_event(club=club, created_by=owner, name="Later Night", event_datetime=NOW + timedelta(hours=3), duration=2.0, is_online=True)
    await make_registration(event=later, user=await make_user(email=f"b18-later-{uuid.uuid4().hex[:6]}@example.com"))
    await session.commit()
    return {"event": event, "good": good, "revoked": revoked, "gone": gone, "venue": venue, "later": later, "start": start}


async def test_an_online_event_gets_one_online_reminder_an_hour_before(session, online, outbox, background):  # noqa: F811
    event, good = online["event"], online["good"]
    assert await online_reminder.sweep(session, NOW) == 1
    # Run again, and after a restart: nothing twice.
    assert await online_reminder.sweep(session, NOW + timedelta(minutes=1)) == 0
    await _settle()
    assert await online_reminder.sweep(session, NOW + timedelta(minutes=2)) == 0

    (mail,) = outbox["sent"]
    assert mail["recipients"] == [good.email]
    assert mail["subject"] == "Starting in an hour: Cloud Night"
    assert "online on Zoom" in mail["text"] and "15 minutes before" in mail["text"]
    # The button opens the guest's own ticket page, signed; the meeting link is not in the email.
    page = f"/tickets/{good.ticket_id}?s="
    assert page in mail["html"] and "zoom.us/j/123456" not in mail["html"] and "zoom.us/j/123456" not in mail["text"]
    assert not (mail.get("headers") or {}).get("List-Unsubscribe")

    msg = await session.scalar(select(Messages).where(Messages.event_id == event.id))
    assert msg.scheduled is True
    rows = (await session.execute(select(MessageDeliveries.registration_id, MessageDeliveries.status, MessageDeliveries.error)
                                  .where(MessageDeliveries.message_id == msg.id))).all()
    by_reg = {r[0]: r for r in rows}
    assert online["gone"].id not in by_reg
    assert by_reg[online["revoked"].id][1].value == "skipped" and "revoked" in by_reg[online["revoked"].id][2]

    # The push: one inbox line for the good ticket's person, none for the others.
    told = (await session.scalars(select(Notifications.user_id).where(Notifications.event_id == event.id, Notifications.type == "event_reminder"))).all()
    assert list(told) == [good.user_id]

    # The "doors are open" reminder is not sent for an online event; a venue event's still is.
    # (The day-before email, due long since, goes; the reminder does not go again.)
    from app.api.emails.models import EmailStage, EmailTemplates

    await emails.sweep(session, now=online["start"] - timedelta(minutes=25))
    reminders = await session.scalar(select(func.count()).select_from(Messages).join(EmailTemplates, EmailTemplates.id == Messages.template_id)
                                     .where(Messages.event_id == event.id, EmailTemplates.stage == EmailStage.REMINDER))
    assert reminders == 1
    await _settle()
    # The venue and the later online event were not reminded an hour before.
    assert not await session.scalar(select(Messages.id).where(Messages.event_id.in_([online["venue"].id, online["later"].id])))


async def test_a_switched_off_reminder_sends_no_online_reminder(session, client, online, outbox, background, make_club, mint_token):  # noqa: F811
    from app.api.emails.models import EmailStage, EmailTemplates

    tpls = await emails.ensure_event_templates(session, online["event"])
    reminder = next(t for t in tpls if t.stage is EmailStage.REMINDER)
    reminder.enabled = False
    await session.commit()
    assert await online_reminder.sweep(session, NOW) == 0
    assert not await session.scalar(select(EmailTemplates.id).join(Messages, Messages.template_id == EmailTemplates.id)
                                     .where(EmailTemplates.event_id == online["event"].id))
    # Once the start has passed, nothing goes either.
    reminder.enabled = True
    await session.commit()
    assert await online_reminder.sweep(session, online["start"] + timedelta(minutes=1)) == 0


async def test_unpaid_tickets_of_a_paid_online_event_are_not_reminded(session, make_club, make_event, make_user, make_registration, outbox, background):  # noqa: F811
    owner, club = await make_club(name="B18 Paid", email=f"b18p-{uuid.uuid4().hex[:6]}@example.com")
    event = await make_event(club=club, created_by=owner, name="Paid Cloud", event_datetime=NOW + timedelta(minutes=30), duration=1.0,
                             is_online=True, url="https://meet.google.com/abc-defg-hij", has_fee=True, reg_fee=100.0)
    paid = await make_registration(event=event, user=await make_user(email=f"b18-paid-{uuid.uuid4().hex[:6]}@example.com"), is_paid=True)
    await make_registration(event=event, user=await make_user(email=f"b18-unpaid-{uuid.uuid4().hex[:6]}@example.com"), is_paid=False)
    await session.commit()
    assert await online_reminder.sweep(session, NOW) == 1
    await _settle()
    assert [m["recipients"] for m in outbox["sent"]] == [[paid.email]]
    assert "online on Google Meet" in outbox["sent"][0]["text"]
    told = (await session.scalars(select(Notifications.user_id).where(Notifications.event_id == event.id, Notifications.type == "event_reminder"))).all()
    assert list(told) == [paid.user_id]


# ─── 3. Unsubscribe ──────────────────────────────────────────────────────


@pytest.fixture
async def club_world(client, session, make_club, make_event, make_user, make_registration, mint_token):
    owner, club = await make_club(name="B18 Club", email=f"b18c-{uuid.uuid4().hex[:6]}@example.com")
    event = await make_event(club=club, created_by=owner, name="Talk Night", event_datetime=NOW + timedelta(days=3), duration=2.0)
    a = await make_registration(event=event, user=await make_user(email=f"b18-a-{uuid.uuid4().hex[:6]}@example.com"), full_name="Asha R")
    b = await make_registration(event=event, user=await make_user(email=f"b18-b-{uuid.uuid4().hex[:6]}@example.com"), full_name="Bhanu S")
    await session.commit()
    return {"club": club, "event": event, "a": a, "b": b, "h": auth_header(await mint_token(owner))}


def _link(mail: dict) -> str:
    return mail["headers"]["List-Unsubscribe"].strip("<>")


async def test_an_announcement_carries_one_click_unsubscribe_and_later_ones_skip_that_person(client, session, club_world, outbox, background):  # noqa: F811
    w = club_world
    body = {"subject": "Hall B tonight", "body": "Hello {{first_name}}, see you there.", "audience": {"who": "ALL", "roles": []}, "clientRef": str(uuid.uuid4())}
    r = await client.post(f"{API}/events/{w['event'].id}/messages", json=body, headers=w["h"])
    assert r.status_code == 200, r.text
    await _settle()
    assert len(outbox["sent"]) == 2
    mail = next(m for m in outbox["sent"] if m["recipients"] == [w["a"].email])
    link = _link(mail)
    assert mail["headers"]["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"
    assert "Unsubscribe" in mail["html"] and link.replace("&", "&amp;") in mail["html"] and link in mail["text"]
    # No address in the link.
    assert w["a"].email not in link and "@" not in link

    u = urlparse(link)
    path = f"{u.path}?{u.query}"
    # Opening the page changes nothing (a link scanner).
    page = await client.get(path)
    assert page.status_code == 200 and "Stop emails from B18 Club?" in page.text
    assert not await session.scalar(select(ClubEmailOptOuts.id))
    # The mail app's one-click POST unsubscribes; again is the same row.
    for _ in range(2):
        done = await client.post(path, content="List-Unsubscribe=One-Click", headers={"content-type": "application/x-www-form-urlencoded"})
        assert done.status_code == 200 and "unsubscribed" in done.text
    rows = (await session.scalars(select(ClubEmailOptOuts).where(ClubEmailOptOuts.club_id == w["club"].id))).all()
    assert len(rows) == 1 and rows[0].source == "one_click" and rows[0].event_id == w["event"].id
    assert rows[0].email_hash == optouts.email_hash(w["a"].email.upper())

    # The next announcement skips them; the other guest still gets it.
    outbox["sent"].clear()
    body["clientRef"] = str(uuid.uuid4())
    r = await client.post(f"{API}/events/{w['event'].id}/messages", json=body, headers=w["h"])
    await _settle()
    assert [m["recipients"] for m in outbox["sent"]] == [[w["b"].email]]
    skipped = await session.scalar(select(MessageDeliveries.error).where(
        MessageDeliveries.message_id == uuid.UUID(r.json()["id"]), MessageDeliveries.registration_id == w["a"].id))
    assert skipped == optouts.SKIP_REASON

    # A journey email is transactional: it still goes to them, with no link.
    outbox["sent"].clear()
    journey = (await client.get(f"{API}/events/{w['event'].id}/emails", headers=w["h"])).json()
    pre = next(s for s in journey["journey"] if s["stage"] == "PRE_EVENT")["template"]
    sent = await client.post(f"{API}/events/{w['event'].id}/emails/{pre['id']}/send", json={}, headers=w["h"])
    assert sent.status_code == 200, sent.text
    await _settle()
    assert sorted(m["recipients"][0] for m in outbox["sent"]) == sorted([w["a"].email, w["b"].email])
    assert all(not (m.get("headers") or {}).get("List-Unsubscribe") for m in outbox["sent"])

    # Undo, from the page.
    undone = await client.post(f"{u.path}/undo?{u.query}")
    assert undone.status_code == 200 and "subscribed again" in undone.text
    assert not await session.scalar(select(ClubEmailOptOuts.id).where(ClubEmailOptOuts.club_id == w["club"].id))


async def test_an_altered_unsubscribe_link_does_nothing(client, session, club_world):
    w = club_world
    link = optouts.url(w["club"].id, w["a"].email, event_id=w["event"].id)
    u = urlparse(link)
    q = parse_qs(u.query)
    other = optouts.email_hash("someone-else@example.com")
    bad = f"{u.path}?c={q['c'][0]}&h={other}&e={q['e'][0]}&t={q['t'][0]}"
    r = await client.post(bad)
    assert r.status_code == 200 and "copied only in part" in r.text
    assert not await session.scalar(select(ClubEmailOptOuts.id))


async def test_after_the_event_counts_email_unsubscribes(session, make_club, make_event, make_user, make_registration):
    owner, club = await make_club(name="B18 After", email=f"b18a-{uuid.uuid4().hex[:6]}@example.com")
    event = await make_event(club=club, created_by=owner, name="Done Night", event_datetime=NOW - timedelta(days=2), duration=2.0)
    await session.commit()
    h = optouts.email_hash("x@example.com")
    assert await optouts.unsubscribe(session, club.id, h, event_id=event.id)
    # Before the event ended: not counted.
    early = ClubEmailOptOuts(club_id=club.id, email_hash=optouts.email_hash("y@example.com"), event_id=event.id,
                             created_at=NOW - timedelta(days=3))
    session.add(early)
    await session.commit()
    out = await figures.after_event(session, event)
    assert out["unsubscribed_by"]["email"] == 1 and out["unsubscribed"] == 1


# ─── 2. The payout email ─────────────────────────────────────────────────


@pytest.fixture
def mails(monkeypatch):
    from app.core.email import email as email_mod

    sent: list[dict] = []

    def send(**kw):
        sent.append(kw)
        return {"MessageId": f"m-{len(sent)}"}

    monkeypatch.setattr(email_mod, "send_email", send)
    return sent


async def test_recording_a_payout_emails_the_club_and_sets_notify(
    client, session, make_user, make_club, make_event, make_registration, make_admin, mint_token, mails,
):
    from app.api.admin_ops.models import ClubPayouts
    from app.api.club_access.models import ClubMembers
    from app.api.club_balance import service as balance

    club_user, club = await make_club(name="B18 Pay", email=f"b18pay-{uuid.uuid4().hex[:6]}@example.com")
    club.contact_email = "Money@B18pay.example"
    session.add(ClubMembers(club_id=club.id, email=f"b18-admin-{uuid.uuid4().hex[:6]}@example.com", role="admin", status="active"))
    session.add(ClubMembers(club_id=club.id, email=f"b18-editor-{uuid.uuid4().hex[:6]}@example.com", role="editor", status="active"))
    kw = dict(make_user=make_user, make_event=make_event, make_registration=make_registration, club=club, club_user=club_user)
    event = await make_event(club=club, created_by=club_user, name="Paid Gig", has_fee=True, reg_fee=500.0,
                             event_datetime=NOW - timedelta(days=10), duration=2.0)
    await captured_payment(session, amount=500, event=event, **kw)
    await session.commit()
    await balance.sync(session, NOW + timedelta(minutes=5))

    h = await role_headers(make_admin, mint_token)
    over = (await client.get(f"{API}/admin/payouts", headers=h["viewer"])).json()
    assert next(i for i in over["items"] if i["club"]["id"] == club.id)["notify"] == "email"

    r = await client.post(f"{API}/admin/payouts/clubs/{club.id}", headers=h["owner"],
                          json={"amount": "400.00", "paid_on": NOW.date().isoformat(), "reference": "UTR-B18", "force": True})
    assert r.status_code == 201, r.text
    await jobs.settle()
    p = await session.scalar(select(ClubPayouts).where(ClubPayouts.club_id == club.id).execution_options(populate_existing=True))
    assert p.notify == "email" and p.notified_at is not None
    to = sorted(m["recipients"][0] for m in mails)
    assert len(to) == 3 and "money@b18pay.example" in to and not any("editor" in a for a in to)
    mail = mails[0]
    assert mail["subject"] == "₹400.00 paid to B18 Pay · ref UTR-B18"
    assert "UTR-B18" in mail["text"] and "Paid Gig" in mail["text"] and "Razorpay fee" in mail["text"]
    st = (await client.get(f"{API}/admin/payouts/clubs/{club.id}", headers=h["viewer"])).json()
    assert st["payouts"][0]["notify"] == "email"

    # Sent once: asked again, nothing goes. Voiding sends nothing.
    assert await __import__("app.api.admin_ops.payout_notice", fromlist=["send"]).send(p.id, session) is False
    v = await client.post(f"{API}/admin/payouts/{p.id}/void", headers=h["owner"], json={"reason": "typo in amount"})
    assert v.status_code == 200, v.text
    await jobs.settle()
    assert len(mails) == 3


async def test_marking_a_run_payout_paid_emails_its_events(client, session, make_user, make_club, make_event, make_registration, make_admin, mint_token, mails, monkeypatch):
    from app.api.admin_ops import runtime
    from app.api.admin_ops.models import ClubPayouts
    from app.api.club_balance import service as balance

    monkeypatch.setitem(runtime._state.values, "payout_runs", True)
    club_user, club = await make_club(name="B18 Run", email=f"b18run-{uuid.uuid4().hex[:6]}@example.com")
    kw = dict(make_user=make_user, make_event=make_event, make_registration=make_registration, club=club, club_user=club_user)
    when = NOW + timedelta(minutes=5)
    event = await make_event(club=club, created_by=club_user, name="Old Gig", has_fee=True, reg_fee=300.0,
                             event_datetime=when - timedelta(days=10), duration=2.0)
    await captured_payment(session, amount=300, event=event, **kw)
    await session.commit()
    await balance.sync(session, when)
    await balance.run(session, when)
    p = await session.scalar(select(ClubPayouts).where(ClubPayouts.club_id == club.id))
    assert p.status == "due" and p.notify is None
    h = await role_headers(make_admin, mint_token)
    r = await client.post(f"{API}/admin/payouts/{p.id}/sent", json={"reference": "UTR-RUN"}, headers=h["owner"])
    assert r.status_code == 200, r.text
    await jobs.settle()
    assert len(mails) == 1 and "Events covered" in mails[0]["text"] and "Old Gig" in mails[0]["text"]
    one = (await client.get(f"{API}/admin/payouts/records/{p.id}", headers=h["viewer"])).json()
    assert one["payout"]["notify"] == "email"
