"""Batch 25: the website, club dashboard, admin and app asks (docs/scale/BATCH25.md)."""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.core.rate_limit import limiter
from tests.conftest import auth_header

API = "/api/v1"
NOW = datetime.now(timezone.utc)


@pytest.fixture(autouse=True)
def _no_limits(monkeypatch):
    monkeypatch.setattr(limiter, "enabled", False)


# ─── Website ───────────────────────────────────────────────────────────


async def test_entry_point_is_saved_shown_and_cleared(client, session, make_club, mint_token):
    from app.api.events.models import EventCategories

    owner, club = await make_club(name="B25 Entry Club", email="b25-entry@example.com")
    cat = EventCategories(name="B25 Entry")
    session.add(cat)
    await session.commit()
    h = auth_header(await mint_token(owner))
    form = {"name": "B25 Gate Night", "event_datetime": (NOW + timedelta(days=9)).isoformat(), "duration": "2", "has_fee": "false",
            "status": "published", "category_id": str(cat.id), "location_name": "Thuruthu Coworks"}
    made = await client.post(f"{API}/events/create", data={**form, "entry_point": "  Gate 2 "}, headers=h)
    assert made.status_code in (200, 201), made.text
    event_id, slug = made.json()["id"], made.json()["slug"]
    assert made.json()["entry_point"] == "Gate 2"
    assert (await client.get(f"{API}/events/info/{event_id}")).json()["entry_point"] == "Gate 2"
    assert (await client.get(f"{API}/discover/events/{slug}")).json()["event"]["entry_point"] == "Gate 2"
    r = await client.put(f"{API}/events/update/{event_id}", data={**form, "entry_point": "North gate"}, headers=h)
    assert r.status_code == 200 and r.json()["entry_point"] == "North gate"
    r = await client.put(f"{API}/events/update/{event_id}", data={**form, "clear_fields": "entry_point"}, headers=h)
    assert r.json()["entry_point"] is None


async def test_typical_openings_from_the_clubs_past_waiting_lists(session, make_club, make_event):
    from app.api.ticketing import types as types_mod
    from app.api.ticketing import views
    from app.api.ticketing.models import OFFERED, WaitlistEntries

    owner, club = await make_club(name="B25 Waitlist Club", email="b25-wl@example.com")
    now = event = await make_event(club=club, created_by=owner, name="B25 Next", event_datetime=NOW + timedelta(days=10))
    assert now is event
    pasts = []
    for i, opened in enumerate((2, 6, 4, 10)):
        start = NOW - timedelta(days=30 * (i + 1))
        past = await make_event(club=club, created_by=owner, name=f"B25 Past {i}", event_datetime=start)
        ttype = (await types_mod.ensure(session, past))[0]
        for k in range(opened + 1):
            # One more than `opened`: the last was offered on the day itself.
            at = start - timedelta(days=2) if k < opened else start + timedelta(minutes=5)
            session.add(WaitlistEntries(event_id=past.id, ticket_type_id=ttype.id, full_name=f"W{k}", email=f"w{i}-{k}@example.com",
                                        status=OFFERED, offered_at=at))
        pasts.append(past)
    await session.commit()
    out = await views.typical_openings(session, event)
    assert out == {"low": 4, "high": 7, "events": 4}

    owner2, club2 = await make_club(name="B25 New Club", email="b25-new@example.com")
    fresh = await make_event(club=club2, created_by=owner2, name="B25 Fresh", event_datetime=NOW + timedelta(days=3))
    await session.commit()
    assert await views.typical_openings(session, fresh) is None


async def test_register_says_until_when_an_offer_holds_the_place(client, session, make_club, make_event):
    from decimal import Decimal

    from app.api.events.registration.service import _hold_expires_at
    from app.api.ticketing import types as types_mod
    from app.api.ticketing.models import OFFERED, WaitlistEntries

    owner, club = await make_club(name="B25 Hold Club", email="b25-hold@example.com")
    paid = await make_event(club=club, created_by=owner, name="B25 Paid", event_datetime=NOW + timedelta(days=4),
                            has_fee=True, reg_fee=Decimal("300.00"))
    await session.commit()
    r = await client.post(f"{API}/events/registration/{paid.id}/register",
                          json={"full_name": "Hold Person", "email": "hold-b25@example.com", "phone": "9876512345"})
    assert r.status_code == 200, r.text
    assert r.json()["hold_expires_at"] is None and r.json()["wallet"] is None
    from app.api.events.models import EventRegistrationsLink as Reg

    reg = await session.scalar(select(Reg).where(Reg.id == r.json()["event_registration_id"]))
    ttype = (await types_mod.ensure(session, paid))[0]
    until = NOW + timedelta(hours=6)
    session.add(WaitlistEntries(event_id=paid.id, ticket_type_id=ttype.id, full_name="Hold Person", email="hold-b25@example.com",
                                status=OFFERED, offered_at=NOW, offer_expires_at=until, registration_id=reg.id))
    await session.commit()
    assert abs((await _hold_expires_at(session, paid, reg) - until).total_seconds()) < 1


async def test_agenda_links_poster_venue_recap_and_my_certificate(client, session, make_club, make_event, make_user, make_registration, mint_token):
    from app.api.competitions.models import CompetitionSubmissions, CompetitionTeamMembers, CompetitionTeams, Competitions
    from app.api.discover import recap as recap_mod
    from app.api.events.models import EventRatingsLink
    from app.api.guest_posters.service import _event_out

    owner, club = await make_club(name="B25 Recap Club", email="b25-recap@example.com")
    from app.api.closeout.models import EventStatus

    past = await make_event(club=club, created_by=owner, name="B25 Done", event_datetime=NOW - timedelta(days=2), duration=3.0,
                            location_name="Hall A", lifecycle=EventStatus.published)
    soon = await make_event(club=club, created_by=owner, name="B25 Soon", event_datetime=NOW + timedelta(days=2), duration=3.0,
                            lifecycle=EventStatus.published)
    users = [await make_user(email=f"b25-r{i}@example.com") for i in range(3)]
    regs = [await make_registration(event=past, user=u, full_name=n) for u, n in zip(users, ("Ananya Raghavan", "Bilal", "Chitra Nair"))]
    regs[0].is_attended = regs[1].is_attended = True
    regs[0].is_won, regs[0].position = True, 1
    regs[2].is_won, regs[2].position = True, 2
    regs[1].certificate_issued_at = NOW - timedelta(hours=1)
    comp = Competitions(event_id=past.id, enabled=True)
    session.add(comp)
    await session.flush()
    team = CompetitionTeams(competition_id=comp.id, name="Night Owls")
    session.add(team)
    await session.flush()
    session.add_all([
        CompetitionTeamMembers(competition_id=comp.id, team_id=team.id, registration_id=regs[0].id),
        CompetitionSubmissions(team_id=team.id, fields={}, completed_at=NOW - timedelta(days=1)),
        EventRatingsLink(event_id=past.id, user_id=users[0].id, rating=4.0),
        EventRatingsLink(event_id=past.id, user_id=users[1].id, rating=5.0),
    ])
    await session.commit()

    # Agenda links: https only, blank clears, shown on the public read.
    h = auth_header(await mint_token(owner))
    base = f"{API}/events/{past.id}/agenda"
    body = {"starts_at": (NOW - timedelta(days=2)).isoformat(), "title": "Keynote", "slides_url": "https://slides.example.com/k"}
    made = await client.post(base, json=body, headers=h)
    assert made.status_code == 201, made.text
    assert made.json()["slides_url"] == "https://slides.example.com/k" and made.json()["recording_url"] is None
    item = made.json()["id"]
    bad = await client.patch(f"{base}/{item}", json={"recording_url": "javascript:alert(1)"}, headers=h)
    assert bad.status_code == 422
    r = await client.patch(f"{base}/{item}", json={"recording_url": "https://video.example.com/k", "slides_url": ""}, headers=h)
    assert r.status_code == 200 and r.json()["slides_url"] is None and r.json()["recording_url"] == "https://video.example.com/k"

    # The poster read names the venue.
    assert _event_out(past)["venue"] == "Hall A"

    # The recap: once ended, public-safe only.
    page = await client.get(f"{API}/discover/events/{past.slug}")
    assert page.status_code == 200, page.text
    rc = page.json()["event"]["recap"]
    assert rc["attended_count"] == 2 and rc["demos_count"] == 1
    assert rc["rating_avg"] == 4.5 and rc["rating_count"] == 2
    assert rc["winners"] == [{"place": 1, "name": "Ananya R.", "team": "Night Owls"}, {"place": 2, "name": "Chitra N.", "team": None}]
    assert rc["photos"] == []
    assert page.json()["agenda"]["items"][0]["recording_url"] == "https://video.example.com/k"
    assert (await client.get(f"{API}/discover/events/{soon.slug}")).json()["event"]["recap"] is None
    assert recap_mod.public_name("Bilal") == "Bilal"

    # The reader's own certificate, on the viewer read.
    mine = await client.get(f"{API}/discover/events/{past.slug}/viewer", headers=auth_header(await mint_token(users[1])))
    await session.refresh(regs[1])
    assert mine.json()["certificate_url"] and mine.json()["certificate_url"].endswith(regs[1].certificate_public_id)
    other = await client.get(f"{API}/discover/events/{past.slug}/viewer", headers=auth_header(await mint_token(users[0])))
    assert other.json()["certificate_url"] is None


# ─── Club dashboard ─────────────────────────────────────────────────────


@pytest.fixture
async def club_world(session, make_club, make_event, make_user, make_registration, mint_token, monkeypatch):
    import app.core.notifications.service as push_mod

    async def fake_push(*args, **kwargs):
        return 0

    monkeypatch.setattr(push_mod, "send_notification_to_users", fake_push)
    owner, club = await make_club(name="B25 Day Club", email="b25-day@example.com")
    event = await make_event(club=club, created_by=owner, name="B25 Day", event_datetime=NOW - timedelta(minutes=30), duration=4.0)
    users = [await make_user(email=f"b25-u{i}@example.com") for i in range(2)]
    regs = [await make_registration(event=event, user=u, full_name=f"Guest {i}") for i, u in enumerate(users)]
    regs[0].is_attended, regs[0].attended_on = True, NOW - timedelta(minutes=10)
    await session.commit()
    return {"h": auth_header(await mint_token(owner)), "event": event, "users": users, "regs": regs, "club": club}


async def test_an_update_has_a_title(client, session, club_world):
    from app.api.notifications.models import Notifications

    base = f"{API}/events/{club_world['event'].id}/live/updates"
    r = await client.post(base, json={"kind": "food", "title": "  Lunch  is served ", "text": "In the main hall", "audience": "registered"},
                          headers=club_world["h"])
    assert r.status_code == 201, r.text
    assert r.json()["title"] == "Lunch is served"
    line = await session.scalar(select(Notifications).where(Notifications.event_id == club_world["event"].id))
    assert line.title == "B25 Day: Lunch is served"
    feed = (await client.get(f"{API}/events/{club_world['event'].id}/live")).json()
    assert feed["updates"][0]["title"] == "Lunch is served"
    plain = await client.post(base, json={"kind": "room", "text": "Talks move to Hall B", "audience": "registered"}, headers=club_world["h"])
    assert plain.json()["title"] is None


async def test_attended_on_on_the_list_and_door_phones(client, session, club_world):
    from app.api.checkins.models import GateDevices

    rows = (await client.get(f"{API}/events/registration/{club_world['event'].id}/list", headers=club_world["h"])).json()
    by = {r["full_name"]: r for r in rows["data"]} if "data" in rows else {r["full_name"]: r for r in rows["items"]}
    assert by["Guest 0"]["attended_on"] and by["Guest 1"]["attended_on"] is None

    ev = club_world["event"].id
    session.add_all([
        GateDevices(event_id=ev, device_key="a", actor_key="gate:user:1", last_seen_at=NOW - timedelta(minutes=1)),
        GateDevices(event_id=ev, device_key="b", actor_key="gate:user:2", last_seen_at=NOW - timedelta(minutes=8)),
        GateDevices(event_id=ev, device_key="c", actor_key="gate:user:3", last_seen_at=NOW - timedelta(minutes=30)),
    ])
    await session.commit()
    from app.api.analytics import service as analytics

    summary = await analytics.summary(session, club_world["event"], now=NOW)
    assert summary["door_phones"] == 2 and summary["door_devices"]["phones"] == 1


async def test_delivery_rows_say_whether_it_was_read_in_the_app(client, session, club_world):
    from app.api.deliveries.models import Deliveries, DeliveryChannel, DeliveryKind, DeliveryStatus
    from app.api.notifications.models import Notifications, NotificationStatus

    ev = club_world["event"]
    for reg in club_world["regs"]:
        session.add(Deliveries(event_id=ev.id, registration_id=reg.id, kind=DeliveryKind.ticket, channel=DeliveryChannel.email,
                               status=DeliveryStatus.sent, sent_at=NOW - timedelta(hours=1), attempts=1))
    session.add(Notifications(user_id=club_world["users"][0].id, title="t", description="d", type="event_update", event_id=ev.id,
                              status=NotificationStatus.read, created_at=NOW - timedelta(minutes=30), updated_at=NOW, is_deleted=False))
    await session.commit()
    page = (await client.get(f"{API}/events/{ev.id}/deliveries", headers=club_world["h"])).json()
    by = {i["name"]: i["read_in_app"] for i in page["items"]}
    assert by == {"Guest 0": True, "Guest 1": None}


# ─── Admin ─────────────────────────────────────────────────────────────

from tests.support_desk_helpers import _reference_fresh, desk, desk_files, outbox, pushes  # noqa: E402,F401


async def test_lead_values_rows_and_reports(client, session, desk):
    from app.api.leads.models import LeadActivities

    h = desk.h["sales"]
    a = (await client.post(f"{API}/admin/leads", json={"name": "B25 Guild", "type": "club", "value_inr": 12000, "value_period": "month"},
                           headers=h)).json()
    b = (await client.post(f"{API}/admin/leads", json={"name": "B25 Sponsor Co", "type": "sponsor", "value_inr": 50000}, headers=h)).json()
    assert a["timeline"][0]["kind"] == "created" and a["value_period"] == "month" and b["value_period"] == "year"
    r = await client.patch(f"{API}/admin/leads/{b['id']}", json={"stage": "won"}, headers=h)
    assert r.status_code == 200, r.text
    session.add(LeadActivities(lead_id=a["id"], kind="email", body="hi", occurred_at=NOW - timedelta(hours=2),
                               details={"direction": "in"}, author_name="Ananya"))
    await session.commit()
    page = (await client.get(f"{API}/admin/leads", headers=h)).json()
    assert page["value_by_stage"]["new"] == 12000 and page["value_by_stage"]["won"] == 50000
    assert page["open_value_inr"] == 12000
    rows = {x["id"]: x for x in page["items"]}
    assert rows[b["id"]]["closed_at"] and rows[a["id"]]["closed_at"] is None
    assert rows[a["id"]]["last_inbound_at"] and rows[b["id"]]["last_inbound_at"] is None
    assert rows[b["id"]]["last_activity_kind"] == "stage_change" and rows[a["id"]]["plan_name"] is None
    bad = await client.patch(f"{API}/admin/leads/{a['id']}", json={"value_period": "week"}, headers=h)
    assert bad.status_code == 422
    rep = (await client.get(f"{API}/admin/teamwork/reports", headers=desk.h["owner"])).json()
    assert rep["leads"]["won_value_inr"] == 50000 and "resolved" in rep["support"]


async def test_linked_organisations_count_clubs_and_followers(session, make_club, make_user):
    from app.api.clubs.models import ClubUsersLink
    from app.api.leads.service import _org_counts
    from app.api.orgs.models import Organizations, OrgTypes

    org = Organizations(name="B25 College", type=list(OrgTypes)[0], is_verified=True)
    session.add(org)
    await session.flush()
    _, c1 = await make_club(name="B25 C1", email="b25-c1@example.com")
    _, c2 = await make_club(name="B25 C2", email="b25-c2@example.com")
    c1.org_id = c2.org_id = org.id
    u1, u2 = await make_user(email="b25-f1@example.com"), await make_user(email="b25-f2@example.com")
    session.add_all([ClubUsersLink(club_id=c1.id, user_id=u1.id, is_following=True),
                     ClubUsersLink(club_id=c2.id, user_id=u1.id, is_following=True),
                     ClubUsersLink(club_id=c2.id, user_id=u2.id, is_following=True)])
    await session.flush()
    assert await _org_counts(session, [org.id]) == {org.id: {"clubs_count": 2, "followers_count": 2}}


async def test_desk_assignment_follows_the_setting(client, session, desk):
    from app.api.support import teams
    from app.api.support.models import SupportCases

    r = await client.get(f"{API}/admin/support/settings", headers=desk.h["owner"])
    assert r.json()["assign"] == "round_robin"
    bad = await client.put(f"{API}/admin/support/settings", json={"assign": "random"}, headers=desk.h["owner"])
    assert bad.status_code == 422
    # The first support member has two cases open; the second was given work a moment ago.
    from app.api.support.models import AdminTeamMembers
    from tests.support_desk_helpers import ask

    busy, idle = desk.sup.id, desk.sup2.id
    for _ in range(2):
        made = await ask(client, email=f"g{uuid.uuid4().hex[:5]}@example.org")
        assert made.status_code in (200, 201), made.text
    for c in (await session.scalars(select(SupportCases))).all():
        c.assignee_id = busy
    members = {m.user_id: m for m in (await session.scalars(select(AdminTeamMembers).where(AdminTeamMembers.team == "support"))).all()}
    members[busy].last_assigned_at = NOW - timedelta(days=2)
    members[idle].last_assigned_at = NOW
    await session.commit()
    # The default, round robin, goes by who was given work longest ago, whatever their load.
    made = await ask(client, email="rr-b25@example.org")
    assert made.status_code in (200, 201), made.text
    case = await session.scalar(select(SupportCases).order_by(SupportCases.id.desc()).limit(1))
    await session.refresh(case)
    assert case.assignee_id == busy
    # Switched to fewest open, the next goes to the one with less work, though
    # round robin would have chosen the busy one again.
    for m in (await session.scalars(select(AdminTeamMembers).where(AdminTeamMembers.team == "support"))).all():
        await session.refresh(m)
        m.last_assigned_at = NOW + timedelta(minutes=5) if m.user_id == idle else NOW - timedelta(days=3)
    await session.commit()
    r = await client.put(f"{API}/admin/support/settings", json={"assign": "fewest_open"}, headers=desk.h["owner"])
    assert r.status_code == 200 and r.json()["assign"] == "fewest_open"
    made = await ask(client, email="fo-b25@example.org")
    assert made.status_code in (200, 201), made.text
    case = await session.scalar(select(SupportCases).order_by(SupportCases.id.desc()).limit(1))
    await session.refresh(case)
    assert case.assignee_id == idle


# ─── App ───────────────────────────────────────────────────────────────

from tests.test_discover import background, net, world  # noqa: E402,F401  (fixtures)

DISCOVER = f"{API}/discover"


async def test_places_have_an_everywhere_total(client, session, world):
    from app.api.discover import cache

    cache.shared.forget(("places",))
    body = (await client.get(f"{DISCOVER}/places")).json()
    everything = (await client.get(f"{DISCOVER}/events")).json()["total"]
    assert body["everywhere"] == everything and body["everywhere_capped"] is False


async def test_relax_offers_this_month_and_the_interests_topic(client, session, world):
    from app.api.events.models import EventInterestsLink

    session.add(EventInterestsLink(event_id=world["e"]["near"].id, interest_id=world["interests"]["AI"].id))
    await session.commit()
    r = (await client.get(f"{DISCOVER}/events", params={"q": "Hack", "when": "today"})).json()
    assert r["total"] == 0
    relax = {x["drop"]: x for x in r["relax"]}
    month = (await client.get(f"{DISCOVER}/events", params={"q": "Hack", "when": "this_month"})).json()["total"]
    assert relax["when_month"]["total"] == month
    robotics = world["interests"]["Robotics"]
    r = (await client.get(f"{DISCOVER}/events", params={"interest": robotics.id})).json()
    assert r["total"] == 0
    relax = {x["drop"]: x for x in r["relax"]}
    assert relax["interest_to_topic"]["total"] == 1 and relax["interest_to_topic"]["topic_id"] == robotics.category_id
    assert "when_month" not in relax
