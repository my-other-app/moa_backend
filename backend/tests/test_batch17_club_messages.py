"""Batch 17 (docs/scale/BATCH17.md): the club dashboard redesign's message
figures (F4.1, F4.4), volunteers' invited_at, decide_by after the start,
store piece names in for_label, and the online event card."""
import json
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from app.api.emails import figures
from app.api.events import online
from app.api.payments import admin_rows
from tests.admin_ops_support import captured_payment
from tests.conftest import auth_header

NOW = datetime.now(timezone.utc)
IST = timezone(timedelta(hours=5, minutes=30))


async def _world(session, make_club, make_event, make_user, make_registration, name="B17"):
    owner, club = await make_club(name=f"{name} Club", email=f"{name.lower()}-{uuid.uuid4().hex[:6]}@example.com")
    event = await make_event(club=club, created_by=owner, name=f"{name} Night", event_datetime=NOW - timedelta(days=2), duration=3.0)
    regs = []
    for i in range(4):
        u = await make_user(email=f"{name.lower()}-g{i}-{uuid.uuid4().hex[:6]}@example.com")
        regs.append(await make_registration(event=event, user=u))
    await session.commit()
    return owner, club, event, regs


def _tpl(club, event, stage, name, mode="MANUAL"):
    from app.api.emails.models import EmailStage, EmailTemplates

    return EmailTemplates(club_id=club.id, event_id=event.id, stage=EmailStage(stage), name=name, subject=name,
                          design={}, attachments={}, audience={"who": "ALL"}, trigger={"mode": mode}, channels=["email"], enabled=True)


# ─── F4.1: stage, triggerMode, summary, thisMonth ──────────────────────────


async def test_the_message_list_has_stage_trigger_mode_summary_and_this_month(
    client, session, make_club, make_event, make_user, make_registration, mint_token,
):
    from app.api.club_whatsapp.reach_models import ClubWhatsAppBroadcastRecipients as R, ClubWhatsAppBroadcasts as B
    from app.api.deliveries.models import DeliveryChannel as C, DeliveryOutcome as O, DeliveryStatus as S
    from app.api.emails.models import MessageDeliveries as D, MessageKind, Messages
    from app.api.notifications.models import NotificationStatus, Notifications

    owner, club, event, regs = await _world(session, make_club, make_event, make_user, make_registration)
    poster = _tpl(club, event, "CUSTOM", "Make your poster", mode="BEFORE_START")
    session.add(poster)
    await session.flush()
    typed = Messages(event_id=event.id, kind=MessageKind.BROADCAST, subject="Seats are limited", body="x", recipients=3, sent_count=3)
    sent_tpl = Messages(event_id=event.id, kind=MessageKind.TEMPLATE, template_id=poster.id, subject="Poster", body="", recipients=2, sent_count=1, failed_count=1)
    test = Messages(event_id=event.id, kind=MessageKind.TEST, subject="Test", body="", recipients=1, sent_count=1)
    session.add_all([typed, sent_tpl, test])
    await session.flush()
    session.add_all([
        D(message_id=typed.id, registration_id=regs[0].id, channel=C.email, status=S.sent, outcome=O.read),
        D(message_id=typed.id, registration_id=regs[1].id, channel=C.email, status=S.sent, outcome=O.delivered),
        D(message_id=typed.id, registration_id=regs[2].id, channel=C.email, status=S.sent, outcome=O.bounced),
        D(message_id=sent_tpl.id, registration_id=regs[0].id, channel=C.email, status=S.sent, outcome=O.delivered),
        D(message_id=sent_tpl.id, registration_id=regs[3].id, channel=C.email, status=S.failed),
    ])
    # App: 3 pushes about the event, 2 read; another kind is left out.
    for i, status in enumerate((NotificationStatus.read, NotificationStatus.read, NotificationStatus.unread)):
        session.add(Notifications(user_id=regs[i].user_id, title="Hall B", description="x", type="event_live_update", event_id=event.id, status=status))
    session.add(Notifications(user_id=regs[3].user_id, title="Ticket", description="x", type="ticket", event_id=event.id, status=NotificationStatus.read))
    # WhatsApp: a broadcast about the event, 2 reached (1 read), 1 still queued.
    b = B(club_id=club.id, kind="event_update", template_name="update", template_language="en", category="UTILITY", event_id=event.id, status="done", variables={})
    session.add(b)
    await session.flush()
    session.add_all([
        R(broadcast_id=b.id, club_id=club.id, wa_id="919000000001", status="read", sent_at=NOW),
        R(broadcast_id=b.id, club_id=club.id, wa_id="919000000002", status="delivered", sent_at=NOW),
        R(broadcast_id=b.id, club_id=club.id, wa_id="919000000003", status="queued"),
    ])
    await session.commit()

    h = auth_header(await mint_token(owner))
    r = await client.get(f"/api/v1/events/{event.id}/messages", headers=h)
    assert r.status_code == 200, r.text
    body = r.json()
    by_subject = {m["subject"]: m for m in body["items"]}
    assert by_subject["Seats are limited"]["stage"] is None and by_subject["Seats are limited"]["triggerMode"] is None
    assert by_subject["Poster"]["stage"] == "CUSTOM" and by_subject["Poster"]["triggerMode"] == "BEFORE_START"
    s = body["summary"]
    # 2 messages (the test send left out), 5 sends, 4 guests; delivered 3 of 4 reported; failed: a bounce + a failure.
    assert (s["messages"], s["sends"], s["guests"], s["deliveredPct"], s["failed"]) == (2, 5, 4, 75, 2)
    # Read: app 2 of 3 + WhatsApp 1 of 2 = 3 of 5.
    assert s["readPct"] == 60
    assert s["reads"] == {"app": {"reached": 3, "read": 2}, "whatsapp": {"reached": 2, "read": 1}, "email": {"delivered": 3, "opened": 1}}
    m = body["thisMonth"]
    assert m["month"] == NOW.astimezone(IST).strftime("%Y-%m")
    assert m["messages"] == 2 and m["readPct"] == 60

    # A message from last month is in the event's summary, not in this month's.
    old = Messages(event_id=event.id, kind=MessageKind.BROADCAST, subject="Old", body="", recipients=7, sent_count=7)
    session.add(old)
    await session.flush()
    old.created_at = figures.month_bounds()[0] - timedelta(days=2)
    await session.commit()
    body = (await client.get(f"/api/v1/events/{event.id}/messages", headers=h)).json()
    assert body["summary"]["messages"] == 3 and body["summary"]["sends"] == 12
    assert body["thisMonth"]["messages"] == 2 and body["thisMonth"]["sends"] == 5


async def test_nothing_sent_gives_zeros_and_no_read_pct(client, session, make_club, make_event, make_user, make_registration, mint_token):
    owner, club, event, _ = await _world(session, make_club, make_event, make_user, make_registration, name="B17Empty")
    body = (await client.get(f"/api/v1/events/{event.id}/messages", headers=auth_header(await mint_token(owner)))).json()
    s = body["summary"]
    assert (s["messages"], s["sends"], s["guests"], s["deliveredPct"], s["failed"], s["readPct"]) == (0, 0, 0, 0, 0, None)
    assert body["thisMonth"]["readPct"] is None


def test_month_bounds_are_the_india_calendar_month():
    # 31 Dec 20:00 UTC is 1 Jan 01:30 in India.
    start, end = figures.month_bounds(datetime(2026, 12, 31, 20, 0, tzinfo=timezone.utc))
    assert start == datetime(2027, 1, 1, tzinfo=IST) and end == datetime(2027, 2, 1, tzinfo=IST)


# ─── F4.4: after the event ────────────────────────────────────────────────


async def test_after_the_event_has_drafts_replies_recommend_score_and_unsubscribes(
    client, session, make_club, make_event, make_user, make_registration, mint_token,
):
    from app.api.club_whatsapp.inbox_models import ClubWhatsAppOptOuts
    from app.api.deliveries.models import DeliveryChannel as C, DeliveryOutcome as O, DeliveryStatus as S
    from app.api.emails.models import MessageDeliveries as D, MessageKind, Messages
    from app.api.live.models import FeedbackResponses, FeedbackSurveys

    owner, club, event, regs = await _world(session, make_club, make_event, make_user, make_registration, name="B17After")
    thanks_tpl = _tpl(club, event, "POST_EVENT", "Thank you")
    draft = _tpl(club, event, "CUSTOM", "Recording and slides")
    used = _tpl(club, event, "CUSTOM", "Poster")
    session.add_all([thanks_tpl, draft, used])
    await session.flush()
    thanks = Messages(event_id=event.id, kind=MessageKind.TEMPLATE, template_id=thanks_tpl.id, subject="Thanks", body="", recipients=4, sent_count=4)
    poster = Messages(event_id=event.id, kind=MessageKind.TEMPLATE, template_id=used.id, subject="Poster", body="", recipients=4, sent_count=4)
    session.add_all([thanks, poster])
    await session.flush()
    thanks.created_at = NOW - timedelta(days=1)
    poster.created_at = NOW - timedelta(days=3)
    session.add_all([
        D(message_id=thanks.id, registration_id=regs[0].id, channel=C.email, status=S.sent, outcome=O.complained, outcome_at=NOW - timedelta(hours=5)),
        D(message_id=poster.id, registration_id=regs[1].id, channel=C.email, status=S.sent, outcome=O.complained, outcome_at=NOW - timedelta(days=2)),
    ])
    session.add_all([
        ClubWhatsAppOptOuts(club_id=club.id, wa_id="919100000001", scope="all", source="keyword", at=NOW - timedelta(hours=2)),
        ClubWhatsAppOptOuts(club_id=club.id, wa_id="919100000002", scope="all", source="keyword", at=NOW - timedelta(days=5)),  # before
        ClubWhatsAppOptOuts(club_id=club.id, wa_id="919100000003", scope="marketing", source="user_preferences", at=NOW),  # marketing only
    ])
    survey = FeedbackSurveys(event_id=event.id, auto_send=False, delay_minutes=0, sent_at=NOW - timedelta(days=1), sent_count=4,
                             questions=[{"key": "overall", "kind": "rating", "label": "Overall"}, {"key": "nps", "kind": "nps", "label": "Recommend?"}])
    session.add(survey)
    await session.flush()
    for reg, nps in zip(regs, ("10", "9", "7", "3")):
        session.add(FeedbackResponses(survey_id=survey.id, registration_id=reg.id, answers={"overall": "5", "nps": nps}))
    await session.commit()

    r = await client.get(f"/api/v1/events/{event.id}/messages/after", headers=auth_header(await mint_token(owner)))
    assert r.status_code == 200, r.text
    a = r.json()
    assert a["thankYou"]["messageId"] == str(thanks.id) and a["thankYou"]["recipients"] == 4
    assert [d["name"] for d in a["drafts"]] == ["Recording and slides"] and a["draftsTotal"] == 1
    assert a["drafts"][0]["triggerMode"] == "MANUAL"
    assert a["replies"] == 4
    # 2 promoters, 1 passive, 1 detractor of 4: +25; 50% would recommend.
    assert a["recommend"] == {"score": 25, "wouldRecommendPct": 50, "passivesPct": 25, "detractorsPct": 25, "answers": 4}
    assert a["unsubscribed"] == 2 and a["unsubscribedBy"] == {"whatsapp": 1, "emailComplaints": 1, "email": 0}
    assert a["checkedIn"] == 0

    # Another club can't read it.
    other, _ = await make_club(name="B17 Other", email="b17-other@example.com")
    assert (await client.get(f"/api/v1/events/{event.id}/messages/after", headers=auth_header(await mint_token(other)))).status_code == 403


async def test_after_the_event_with_nothing_yet(client, session, make_club, make_event, make_user, make_registration, mint_token):
    owner, club, event, _ = await _world(session, make_club, make_event, make_user, make_registration, name="B17Quiet")
    a = (await client.get(f"/api/v1/events/{event.id}/messages/after", headers=auth_header(await mint_token(owner)))).json()
    assert a["thankYou"] is None and a["drafts"] == [] and a["replies"] == 0 and a["recommend"] is None
    assert a["unsubscribed"] == 0 and a["unsubscribedSince"] is not None  # from the event's end


# ─── Volunteers: invited_at ───────────────────────────────────────────────


async def test_volunteers_say_when_they_were_invited(client, session, make_club, make_event, mint_token):
    from app.api.events.volunteer.models import Volunteer

    owner, club = await make_club(name="B17 Vol Club", email="b17-vol@example.com")
    event = await make_event(club=club, created_by=owner, name="B17 Vol Night", event_datetime=NOW + timedelta(days=3))
    v = Volunteer(email="helper@example.com", event_id=event.id, is_approved=False)
    session.add(v)
    await session.commit()
    h = auth_header(await mint_token(owner))
    r = await client.get(f"/api/v1/events/volunteer/list/{event.id}", headers=h)
    assert r.status_code == 200, r.text
    assert r.json()[0]["invited_at"] is not None
    team = await client.get(f"/api/v1/events/{event.id}/team", headers=h)
    assert team.status_code == 200, team.text
    assert team.json()["volunteers"][0]["invited_at"] is not None


# ─── decide_by after the start ────────────────────────────────────────────


async def test_decide_by_after_the_start_is_refused(client, session, make_club, mint_token):
    from app.api.events.models import EventCategories

    owner, club = await make_club(name="B17 Decide Club", email="b17-decide@example.com")
    cat = EventCategories(name="B17 Decide")
    session.add(cat)
    await session.commit()
    h = auth_header(await mint_token(owner))
    starts = (NOW + timedelta(days=20)).replace(microsecond=0)
    form = {"name": "B17 Review", "event_datetime": starts.isoformat(), "duration": "2", "has_fee": "false", "status": "published",
            "category_id": str(cat.id), "location_name": "Hall", "requires_approval": "true", "additional_details": json.dumps([])}
    r = await client.post("/api/v1/events/create", data={**form, "decide_by": (starts + timedelta(hours=1)).isoformat()}, headers=h)
    assert r.status_code == 422 and r.json()["error_code"] == "DECIDE_BY_AFTER_START", r.text
    assert "before the event starts" in r.json()["message"] or "after the event starts" in r.json()["message"]
    # At the start is allowed.
    made = await client.post("/api/v1/events/create", data={**form, "decide_by": starts.isoformat()}, headers=h)
    assert made.status_code in (200, 201), made.text
    event_id = made.json()["id"]
    # Moving the start before the saved date: the same date re-sent still saves; a new later one does not.
    earlier = starts - timedelta(days=1)
    r = await client.put(f"/api/v1/events/update/{event_id}", data={**form, "event_datetime": earlier.isoformat(), "decide_by": starts.isoformat()}, headers=h)
    assert r.status_code == 200, r.text
    r = await client.put(f"/api/v1/events/update/{event_id}", data={**form, "event_datetime": earlier.isoformat(), "decide_by": (starts + timedelta(hours=2)).isoformat()}, headers=h)
    assert r.status_code == 422 and r.json()["error_code"] == "DECIDE_BY_AFTER_START"
    # A naive time is IST: 10:00 IST on the start day is before a 12:00 IST start.
    start_ist = earlier.astimezone(IST).replace(hour=12, minute=0, second=0)
    naive_ok = start_ist.replace(hour=10, tzinfo=None)
    r = await client.put(f"/api/v1/events/update/{event_id}", data={**form, "event_datetime": start_ist.isoformat(), "decide_by": naive_ok.isoformat()}, headers=h)
    assert r.status_code == 200, r.text


# ─── for_label names the store pieces ─────────────────────────────────────


async def test_store_payments_name_their_pieces(client, session, make_club, make_event, make_user, make_registration, make_admin, mint_token):
    from app.api.store.models import EventStoreItems, EventStoreOrderLines, EventStoreOrders

    assert admin_rows.pieces_label(["T-shirt"]) == "T-shirt"
    assert admin_rows.pieces_label(["T-shirt", "Stickers", "T-shirt"]) == "T-shirt + Stickers"
    assert admin_rows.pieces_label(["T-shirt", "Stickers", "Mug"]) == "T-shirt + 2 more"
    assert admin_rows.pieces_label([]) is None

    owner, club = await make_club(name="B17 Store Club", email="b17-store@example.com")
    ev = await make_event(club=club, created_by=owner, name="Pitch Night 5", has_fee=True, reg_fee=300.0)
    item = EventStoreItems(club_id=club.id, event_id=ev.id, name="T-shirt", price=Decimal("400"))
    session.add(item)
    await session.flush()

    async def paid(amount, merch, ticket):
        _, reg, _, log = await captured_payment(session, make_user=make_user, make_event=make_event, make_registration=make_registration,
                                                club=club, club_user=owner, amount=amount, event=ev)
        log.merch_amount, log.ticket_amount = Decimal(str(merch)), Decimal(str(ticket))
        order = EventStoreOrders(event_id=ev.id, registration_id=reg.id, status="paid", total=Decimal(str(merch)))
        session.add(order)
        await session.flush()
        session.add(EventStoreOrderLines(order_id=order.id, item_id=item.id, item_name="T-shirt", qty=1, unit_price=Decimal("400"), line_total=Decimal("400")))
        return log

    store_only = await paid(400, 400, 0)
    both = await paid(700, 400, 300)
    _, _, _, ticket_only = await captured_payment(session, make_user=make_user, make_event=make_event, make_registration=make_registration,
                                                 club=club, club_user=owner, amount=300, event=ev)
    await session.commit()
    h = auth_header(await mint_token(await make_admin(email="b17-store-admin@example.com")))
    r = await client.get("/api/v1/payments/admin/list", params={"limit": 50}, headers=h)
    assert r.status_code == 200, r.text
    rows = {i["id"]: i for i in r.json()["items"]}
    assert rows[str(store_only.id)]["for_label"] == "Pitch Night 5 · T-shirt"
    assert rows[str(both.id)]["for_label"] == "Pitch Night 5 · ticket + T-shirt"
    assert rows[str(ticket_only.id)]["for_label"] == "Pitch Night 5 · ticket"


# ─── The online card ──────────────────────────────────────────────────────


def test_the_platform_comes_from_the_links_host():
    assert online.platform_of("https://meet.google.com/abc-defg-hij") == "Google Meet"
    assert online.platform_of("https://us02web.zoom.us/j/123") == "Zoom"
    assert online.platform_of("teams.microsoft.com/l/meetup-join/x") == "Microsoft Teams"
    assert online.platform_of("https://www.youtube.com/live/x") == "YouTube"
    assert online.platform_of("https://youtu.be/x") == "YouTube"
    assert online.platform_of("https://example.com/meet.google.com") is None
    assert online.platform_of("https://notzoom.us/x") is None
    assert online.platform_of("") is None and online.platform_of(None) is None


async def test_the_public_payloads_name_the_platform_never_the_link_and_holders_get_it_15_minutes_before(
    client, session, make_club, make_event, make_user, make_registration, mint_token,
):
    from app.api.closeout.models import EventStatus
    from app.core.mail import links

    owner, club = await make_club(name="B17 Online Club", email="b17-online@example.com")
    link = "https://meet.google.com/abc-defg-hij"
    ev = await make_event(club=club, created_by=owner, name="B17 Online Talk", is_online=True, url=link, location_link=link,
                          event_datetime=NOW + timedelta(minutes=30), duration=1.0, lifecycle=EventStatus.published)
    guest = await make_user(email="b17-online-guest@example.com")
    reg = await make_registration(event=ev, user=guest)
    await session.commit()

    info = (await client.get(f"/api/v1/events/info/{ev.id}")).json()
    assert info["online_platform"] == "Google Meet"
    assert info["url"] is None and info["location_link"] is None
    assert link not in json.dumps(info)
    page = (await client.get(f"/api/v1/discover/events/{ev.slug}")).json()
    assert page["event"]["online_platform"] == "Google Meet" and link not in json.dumps(page)
    # The club's own edit form still gets it.
    own = (await client.get(f"/api/v1/events/info/{ev.id}", headers=auth_header(await mint_token(owner)))).json()
    assert own["url"] == link

    gh = auth_header(await mint_token(guest))
    j = (await client.get(f"/api/v1/events/tickets/{reg.ticket_id}/join", headers=gh)).json()
    assert j["online"] is True and j["status"] == "not_yet" and j["join_url"] is None and j["platform"] == "Google Meet"
    # Strangers: 404; the emailed link's signature works.
    assert (await client.get(f"/api/v1/events/tickets/{reg.ticket_id}/join")).status_code == 404
    assert (await client.get(f"/api/v1/events/tickets/{reg.ticket_id}/join", headers=auth_header(await mint_token(owner)))).status_code == 404
    s = links.file_token("ticket", reg.ticket_id)
    assert (await client.get(f"/api/v1/events/tickets/{reg.ticket_id}/join", params={"s": s})).json()["status"] == "not_yet"
    assert (await client.get(f"/api/v1/events/tickets/{reg.ticket_id}/join", params={"s": "bad"})).status_code == 404

    # 10 minutes before the start: open.
    ev.event_datetime = NOW + timedelta(minutes=10)
    await session.commit()
    j = (await client.get(f"/api/v1/events/tickets/{reg.ticket_id}/join", params={"s": s})).json()
    assert j["status"] == "open" and j["join_url"] == link
    t = (await client.get(f"/api/v1/events/tickets/{reg.ticket_id}", headers=gh)).json()
    assert t["online_join"]["join_url"] == link

    # Revoked: no link.
    reg.ticket_revoked_at = NOW
    await session.commit()
    assert (await client.get(f"/api/v1/events/tickets/{reg.ticket_id}/join", params={"s": s})).json()["status"] == "unavailable"


def test_join_state_rules():
    from types import SimpleNamespace

    ev = SimpleNamespace(is_online=True, url="https://zoom.us/j/1", event_datetime=NOW + timedelta(hours=1), duration=2.0,
                         has_fee=True, is_deleted=False, lifecycle=None)
    reg = SimpleNamespace(is_deleted=False, ticket_revoked_at=None, is_paid=False)
    assert online.join_state(reg, ev)["status"] == "unavailable"  # unpaid on a paid event
    reg.is_paid = True
    assert online.join_state(reg, ev)["status"] == "not_yet"
    assert online.join_state(reg, ev, now=ev.event_datetime - timedelta(minutes=15))["status"] == "open"
    assert online.join_state(reg, ev, now=ev.event_datetime + timedelta(hours=2))["status"] == "ended"
    ev.url = ""
    assert online.join_state(reg, ev, now=ev.event_datetime)["status"] == "no_link"
    ev.is_online = False
    assert online.join_state(reg, ev) is None
