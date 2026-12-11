"""Batch 20 group B (docs/scale/BATCH20.md): the admin redesign's last
fields, the alert kinds' emitters, and the schedule shift's exemption from
the daily update push limit."""
from datetime import timedelta

from app.config import settings
from tests.test_batch13_update_channels import NOW, _base, world  # noqa: F401  (fixture)


async def test_a_schedule_shift_goes_past_the_push_limit_and_uses_none_of_it(client, session, world, monkeypatch):  # noqa: F811
    monkeypatch.setattr(settings, "LIVE_UPDATE_PUSHES_PER_DAY", 1)
    base, h = _base(world), world["h"]
    a_url = f"/api/v1/events/{world['event'].id}/agenda"
    item = await client.post(a_url, json={"starts_at": (NOW + timedelta(hours=1)).isoformat(), "title": "Keynote"}, headers=h)
    assert item.status_code == 201, item.text
    shift = f"/api/v1/events/{world['event'].id}/live/schedule/shift"

    # Before any update: the shift's notice is not counted.
    r = await client.post(shift, json={"item_id": item.json()["id"], "minutes": 10}, headers=h)
    assert r.status_code == 200, r.text
    assert (await client.get(base, headers=h)).json()["pushes_left_today"] == 1

    # The one update of the day, then a typed one is refused but a shift still goes.
    assert (await client.post(base, json={"kind": "general", "text": "Doors open", "audience": "registered"}, headers=h)).status_code == 201
    refused = await client.post(base, json={"kind": "schedule", "text": "Typed schedule note", "audience": "registered"}, headers=h)
    assert refused.status_code == 429 and refused.json()["error_code"] == "PUSH_LIMIT_REACHED"
    again = await client.post(shift, json={"item_id": item.json()["id"], "minutes": 5}, headers=h)
    assert again.status_code == 200, again.text
    assert "now starts at" in again.json()["update"]["text"]
    page = (await client.get(base, headers=h)).json()
    assert page["pushes_left_today"] == 0 and page["pushes_limit"] == 1


# ─── Organisations (OR1 / OR2) ───────────────────────────────────────────


async def test_organisations_carry_region_added_by_blocked_at_and_sort(client, session, make_admin, make_club, make_event, mint_token):
    from datetime import datetime, timezone

    from app.api.orgs.models import Organizations, OrgTypes
    from app.api.orgs.service import term_bounds
    from app.api.subscriptions.models import ClubSubscriptions, Plans, SubscriptionStatus
    from app.api.users.models import AdminRoles
    from tests.conftest import auth_header

    owner = await make_admin(email="org-owner@example.com", role=AdminRoles.owner)
    owner.full_name = "Nikhil Varma"
    await session.commit()
    h = auth_header(await mint_token(owner))
    made = await client.post("/api/v1/orgs/create", data={"name": "Model Engineering College", "type": "college", "city": "Kochi", "region": "Kerala"}, headers=h)
    assert made.status_code == 200, made.text
    mec = await session.get(Organizations, made.json()["id"])
    assert mec.created_by == owner.id and mec.region == "Kerala"
    small = Organizations(name="Small Arts College", type=OrgTypes.college)
    session.add(small)
    await session.flush()
    clubs = []
    for i in range(3):
        _, c = await make_club(name=f"MEC club {i}", email=f"mec{i}@example.com")
        c.org_id = mec.id
        clubs.append(c)
    _, c = await make_club(name="Arts club", email="arts@example.com")
    c.org_id = small.id
    plan = Plans(key="b20b-pro", name="Pro", price_monthly_paise=149900)
    session.add(plan)
    await session.flush()
    session.add(ClubSubscriptions(club_id=clubs[0].id, plan_id=plan.id, status=SubscriptionStatus.active, mrr_paise=149900))
    start, _end = term_bounds(datetime.now(timezone.utc))
    await make_event(club=clubs[1], created_by=owner, name="This term", event_datetime=start + timedelta(days=1))
    await make_event(club=clubs[1], created_by=owner, name="Last term", event_datetime=start - timedelta(days=1))
    await session.commit()

    one = (await client.get(f"/api/v1/orgs/{mec.id}", headers=h)).json()
    assert one["region"] == "Kerala" and one["created_by_name"] == "Nikhil Varma" and one["created_at"]
    a = (await client.get(f"/api/v1/orgs/admin/{mec.id}/analytics", headers=h)).json()
    assert a["paying_clubs"] == 1 and a["events_this_term"] == 1 and a["total_clubs"] == 3

    by_clubs = (await client.get("/api/v1/orgs/admin/list", params={"sort": "clubs"}, headers=h)).json()["items"]
    assert [o["id"] for o in by_clubs][:2] == [mec.id, small.id]
    assert by_clubs[0]["city"] == "Kochi" and by_clubs[0]["region"] == "Kerala" and by_clubs[0]["created_at"]
    asc = (await client.get("/api/v1/orgs/admin/list", params={"sort": "clubs", "order": "asc"}, headers=h)).json()["items"]
    assert [o["id"] for o in asc][-1] == mec.id
    named = (await client.get("/api/v1/orgs/admin/list", params={"sort": "name"}, headers=h)).json()["items"]
    assert [o["name"] for o in named] == sorted(o["name"] for o in named)
    assert (await client.get("/api/v1/orgs/admin/list", params={"sort": "created"}, headers=h)).status_code == 200
    assert (await client.get("/api/v1/orgs/admin/list", params={"sort": "bogus"}, headers=h)).status_code == 422

    assert (await client.put(f"/api/v1/orgs/block/{small.id}", json={"is_blocked": True}, headers=h)).status_code == 200
    rows = {o["id"]: o for o in (await client.get("/api/v1/orgs/admin/list", headers=h)).json()["items"]}
    assert rows[small.id]["blocked_at"] and rows[mec.id]["blocked_at"] is None
    await client.put(f"/api/v1/orgs/block/{small.id}", json={"is_blocked": False}, headers=h)
    await session.refresh(small)
    assert small.blocked_at is None

    r = await client.patch(f"/api/v1/orgs/admin/{small.id}/details", json={"region": "Tamil Nadu"}, headers=h)
    assert r.status_code == 200 and r.json()["region"] == "Tamil Nadu"


# ─── Club domains (CD1) and gateways (GW1) ───────────────────────────────


async def test_domains_say_when_they_began_failing_and_sort_problems_first(client, session, make_admin, make_club, mint_token):
    from datetime import datetime, timezone

    from app.api.club_domains import service as domains
    from app.api.club_domains.models import ACTIVE, FAILED, PENDING, ClubDomains
    from app.api.users.models import AdminRoles
    from tests.conftest import auth_header

    h = auth_header(await mint_token(await make_admin(email="cd1@example.com", role=AdminRoles.owner)))
    rows = {}
    for name, status in (("ok", ACTIVE), ("wait", PENDING), ("bad", FAILED)):
        _, club = await make_club(name=f"CD1 {name}", email=f"cd1-{name}@example.com")
        rows[name] = ClubDomains(club_id=club.id, host=f"{name}.example.org", status=status, records=[])
        session.add(rows[name])
    await session.flush()
    now = datetime.now(timezone.utc)
    live = {"id": "h1", "status": "active", "ssl": {"status": "active", "certificates": [{"expires_on": "2027-03-01T10:00:00Z"}]}}
    domains._apply(rows["ok"], live, now)
    assert rows["ok"].failing_since is None and rows["ok"].ssl_expires_at == datetime(2027, 3, 1, 10, tzinfo=timezone.utc)
    stuck = {"id": "h2", "status": "pending", "verification_errors": ["DNS points to the wrong place"], "ssl": {"status": "pending_validation"}}
    domains._apply(rows["wait"], stuck, now)
    assert rows["wait"].failing_since == now
    domains._apply(rows["wait"], stuck, now + timedelta(minutes=5))
    assert rows["wait"].failing_since == now  # kept from the first
    await domains._fail(rows["bad"], now - timedelta(days=1), "Never verified")
    assert rows["bad"].failing_since == now - timedelta(days=1)
    await session.commit()

    items = (await client.get("/api/v1/admin/club-domains", params={"sort": "problems"}, headers=h)).json()["items"]
    order = [i["host"] for i in items if i["host"].endswith(".example.org")]
    assert order == ["bad.example.org", "wait.example.org", "ok.example.org"]
    first = items[0]
    assert first["failing_since"] and "ssl_expires_at" in first
    domains._apply(rows["wait"], live, now)
    assert rows["wait"].failing_since is None


async def test_gateways_count_failures_name_who_disabled_and_sort_problems_first(client, session, make_admin, make_club, mint_token, monkeypatch):
    from app.api.payment_gateways import service as gw
    from app.api.payment_gateways.models import ACTIVE, ClubPaymentGateways
    from app.api.users.models import AdminRoles
    from tests.conftest import auth_header

    admin = await make_admin(email="gw1@example.com", role=AdminRoles.owner)
    admin.full_name = "Nikhil Varma"
    await session.commit()
    h = auth_header(await mint_token(admin))
    rows = {}
    for name in ("fine", "broken", "off"):
        _, club = await make_club(name=f"GW1 {name}", email=f"gw1-{name}@example.com")
        rows[name] = ClubPaymentGateways(club_id=club.id, key_id=f"rzp_live_{name}", webhook_secret_enc="x", webhook_token=f"tok{name}",
                                         status=ACTIVE)
        session.add(rows[name])
    await session.flush()
    await gw.mark_failed(session, rows["broken"], "Razorpay refused the keys", alert=False)
    first = rows["broken"].failing_since
    await gw.mark_failed(session, rows["broken"], "Razorpay refused the keys", alert=False)
    assert rows["broken"].failing_count == 2 and rows["broken"].failing_since == first
    await session.commit()
    r = await client.post(f"/api/v1/admin/payment-gateways/{rows['off'].club_id}/disable", headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["disabled_by"] == {"id": admin.id, "name": "Nikhil Varma"}

    items = (await client.get("/api/v1/admin/payment-gateways", params={"sort": "problems"}, headers=h)).json()["items"]
    mine = [i for i in items if i["key_id"].startswith("rzp_live_")]
    assert [i["key_id"] for i in mine] == ["rzp_live_broken", "rzp_live_off", "rzp_live_fine"]
    assert mine[0]["failing_count"] == 2 and mine[0]["failing_since"]
    assert mine[1]["disabled_by"]["name"] == "Nikhil Varma" and mine[2]["failing_count"] == 0

    async def keys_ok(key_id, secret):
        return None

    monkeypatch.setattr(gw, "check_keys", keys_ok)
    monkeypatch.setattr(gw.crypto, "decrypt", lambda v: "secret")
    assert await gw._recheck(session, rows["broken"]) == "ok"
    assert rows["broken"].failing_count == 0 and rows["broken"].failing_since is None


# ─── M3 subscriptions, N4 WhatsApp, N5 search, GM1 games ─────────────────


async def test_subscriptions_take_several_statuses_and_count_failed_attempts(client, session, make_admin, make_club, mint_token):
    from datetime import datetime, timezone

    from app.api.subscriptions.models import ClubSubscriptions, Plans, SubscriptionCharges, SubscriptionStatus
    from app.api.users.models import AdminRoles
    from tests.conftest import auth_header

    h = auth_header(await mint_token(await make_admin(email="m3@example.com", role=AdminRoles.owner)))
    plan = Plans(key="b20b-growth", name="Growth", price_monthly_paise=69900)
    session.add(plan)
    await session.flush()
    _, a = await make_club(name="M3 Active", email="m3a@example.com")
    _, b = await make_club(name="M3 Late", email="m3b@example.com")
    b.location_name = "Kakkanad"
    now = datetime.now(timezone.utc)
    sa_ = ClubSubscriptions(club_id=a.id, plan_id=plan.id, status=SubscriptionStatus.active, mrr_paise=69900, activated_at=now)
    sb = ClubSubscriptions(club_id=b.id, plan_id=plan.id, status=SubscriptionStatus.past_due, mrr_paise=69900,
                           activated_at=now - timedelta(days=90))
    session.add_all([sa_, sb])
    await session.flush()
    for i, (status, days) in enumerate((("captured", 40), ("failed", 3), ("failed", 1))):
        session.add(SubscriptionCharges(subscription_id=sb.id, club_id=b.id, plan_id=plan.id, amount_paise=69900,
                                        razorpay_payment_id=f"pay_m3_{i}", status=status, charged_at=now - timedelta(days=days)))
    await session.commit()

    r = await client.get("/api/v1/admin/subscriptions", params={"status": "active,past_due,trialing", "sort": "renews", "order": "asc"}, headers=h)
    assert r.status_code == 200, r.text
    rows = {i["club"]["id"]: i for i in r.json()["items"]}
    assert set(rows) >= {a.id, b.id}
    assert rows[b.id]["failed_attempts"] == 2 and rows[b.id]["last_attempt_at"] and rows[b.id]["club"]["city"] == "Kakkanad"
    assert rows[a.id]["failed_attempts"] == 0
    assert (await client.get("/api/v1/admin/subscriptions", params={"status": "bogus"}, headers=h)).status_code == 422
    t = (await client.get("/api/v1/admin/subscriptions/totals", headers=h)).json()
    assert t["new_this_month"] >= 1 and t["past_due_paise"] >= 69900 and t["needs_attention"] >= 1
    trials = (await client.get("/api/v1/admin/subscriptions/trials-ending", headers=h)).json()
    assert all("has_card" in i for i in trials["items"])


async def test_whatsapp_chats_name_the_account_the_case_and_count_stops(client, session, make_admin, make_user, mint_token):
    from datetime import datetime, timezone

    from app.api.platform_whatsapp.models import PlatformWaConversations
    from app.api.support.models import SupportCases
    from app.api.users.models import AdminRoles
    from tests.conftest import auth_header

    h = auth_header(await mint_token(await make_admin(email="n4@example.com", role=AdminRoles.owner)))
    person = await make_user(email="fathima-n4@example.com")
    person.phone = "+919712345118"
    from app.api.support import reference

    reference.reset_for_tests()
    await reference.ensure(session)
    case = SupportCases(subject="QR", status="open", priority="normal", topic="tickets", channel="email",
                        requester_kind="guest", requester_email="f@example.org", requester_name="Fathima", tags=[], flags=[])
    session.add(case)
    await session.flush()
    now = datetime.now(timezone.utc)
    session.add_all([
        PlatformWaConversations(wa_id="919712345118", profile_name="Fathima N.", last_message_at=now, support_case_id=case.id),
        PlatformWaConversations(wa_id="919800033344", profile_name="Ajay M.", last_message_at=now, opted_out_at=now),
    ])
    await session.commit()
    body = (await client.get("/api/v1/admin/whatsapp/inbox", headers=h)).json()
    rows = {i["wa_id"]: i for i in body["items"]}
    assert rows["919712345118"]["user_id"] == person.id and rows["919712345118"]["support_case_number"] == case.number
    assert rows["919800033344"]["user_id"] is None and rows["919800033344"]["support_case_number"] is None
    assert body["opted_out_conversations"] == 1
    assert (await client.get("/api/v1/admin/whatsapp/inbox/unread", headers=h)).json()["opted_out_conversations"] == 1


async def test_reports_are_searched_by_name_or_note(client, session, make_admin, make_user, mint_token):
    from app.api.reports.models import ContentReports
    from app.api.search import text as stext
    from app.api.users.models import AdminRoles, Users
    from tests.conftest import auth_header
    from sqlalchemy import update

    h = auth_header(await mint_token(await make_admin(email="n5q@example.com", role=AdminRoles.owner)))
    author = await make_user(email="arjun-n5@example.com")
    reporter = await make_user(email="meera-n5@example.com")
    await session.flush()
    for u, name in ((author, "Arjun Krishnan"), (reporter, "Meera Thomas")):
        await session.execute(update(Users).where(Users.id == u.id).values(full_name=name, search_text=await stext.normalise(session, name)))
    session.add_all([
        ContentReports(reporter_id=reporter.id, target_type="user", target_id=str(author.id), reason="spam", note="keeps posting links",
                       target_author_id=author.id),
        ContentReports(reporter_id=author.id, target_type="user", target_id=str(reporter.id), reason="harassment", note="rude replies",
                       target_author_id=reporter.id),
    ])
    await session.commit()

    def ids(r):
        assert r.status_code == 200, r.text
        return sorted(i["target_id"] for i in r.json()["items"])

    assert ids(await client.get("/api/v1/admin/reports", params={"q": "links"}, headers=h)) == [str(author.id)]
    # A name matches the reports on them and by them.
    assert ids(await client.get("/api/v1/admin/reports", params={"q": "krishnan"}, headers=h)) == sorted([str(author.id), str(reporter.id)])
    assert ids(await client.get("/api/v1/admin/reports", params={"q": "krishnan links"}, headers=h)) == [str(author.id)]
    assert ids(await client.get("/api/v1/admin/reports", params={"q": "rude"}, headers=h)) == [str(reporter.id)]
    assert ids(await client.get("/api/v1/admin/reports", params={"q": str(reporter.id)}, headers=h)) == [str(reporter.id)]
    assert ids(await client.get("/api/v1/admin/reports", params={"q": "nobody-here"}, headers=h)) == []


async def test_games_overview_sorts_by_players_and_has_the_kpis(client, session, make_admin, make_club, make_event, make_registration, make_user, mint_token):
    from app.api.games.models import GamePlayers, GameSettings
    from app.api.users.models import AdminRoles
    from tests.conftest import auth_header

    admin = await make_admin(email="gm1@example.com", role=AdminRoles.owner)
    h = auth_header(await mint_token(admin))
    owner, club = await make_club(name="GM1 Club", email="gm1-club@example.com")
    quiet = await make_event(club=club, created_by=owner, name="Quiet", event_datetime=NOW - timedelta(days=2))
    busy = await make_event(club=club, created_by=owner, name="Busy", event_datetime=NOW - timedelta(days=5))
    session.add_all([GameSettings(event_id=quiet.id, cards_on=True, hunt_on=False), GameSettings(event_id=busy.id, cards_on=True, hunt_on=True)])
    for i in range(2):
        reg = await make_registration(event=busy, user=await make_user(email=f"gm1-p{i}@example.com"))
        session.add(GamePlayers(event_id=busy.id, registration_id=reg.id, player_no=i + 1))
    await session.commit()
    r = await client.get("/api/v1/admin/games/overview", params={"sort": "players", "limit": 1}, headers=h)
    assert r.status_code == 200, r.text
    body = r.json()
    assert [row["event_id"] for row in body["rows"]] == [busy.id] and body["next_cursor"]
    nxt = (await client.get("/api/v1/admin/games/overview", params={"sort": "players", "limit": 1, "after": body["next_cursor"]}, headers=h)).json()
    assert [row["event_id"] for row in nxt["rows"]] == [quiet.id]
    t = body["totals"]
    assert t["clubs"] == 1 and t["clubs_both"] == 1 and t["events_in_range"] >= 2 and t["checkins"] == 0
    assert t["cards"]["prizes_claimed"] is None and t["hunt"]["started"] == 0 and t["hunt"]["avg_minutes"] is None
    assert t["hunt"]["connected_now"] == 0


# ─── The alert kinds' emitters (admin_alerts/watch.py) ───────────────────


async def test_the_watch_raises_each_alert_once(session, make_club, make_user, make_event, make_registration):
    from datetime import datetime, timezone

    from sqlalchemy import select

    from app.api.admin_alerts import watch
    from app.api.admin_alerts.models import AdminNotifications
    from app.api.payments.models import PaymentLogs, PaymentOrders, PaymentStatus
    from app.api.webhooks_out.models import WebhookEndpoints
    from app.core import jobs

    now = datetime(2026, 12, 11, 4, 0, tzinfo=timezone.utc)  # 09:30 IST
    stuck = jobs.Jobs(name="certificates.send", payload={}, locked_by="w1", locked_until=now - timedelta(minutes=40), run_at=now - timedelta(hours=1))
    fresh = jobs.Jobs(name="mail.send", payload={}, locked_by="w1", locked_until=now - timedelta(minutes=5), run_at=now - timedelta(minutes=6))
    session.add_all([stuck, fresh])
    owner, club = await make_club(name="Watch Club", email="watch@example.com")
    session.add(WebhookEndpoints(club_id=club.id, url="https://hooks.example.com/in", secret_enc="x", enabled=True,
                                 failing_since=now - timedelta(hours=2), consecutive_failures=14))
    session.add(WebhookEndpoints(club_id=club.id, url="https://ok.example.com/in", secret_enc="x", enabled=True,
                                 failing_since=now - timedelta(minutes=10), consecutive_failures=2))
    event = await make_event(club=club, created_by=owner, name="Paid Night")
    reg = await make_registration(event=event, user=await make_user(email="payer-watch@example.com"))
    order = PaymentOrders(user_id=reg.user_id, amount=799, status="paid", razorpay_order_id="order_watch", receipt="rcpt_watch",
                           source="event_registration", payload={})
    session.add(order)
    await session.flush()
    session.add(PaymentLogs(order_id=order.id, razorpay_payment_id="pay_watch", status=PaymentStatus.captured, amount=799,
                            created_at=now - timedelta(days=1)))
    await session.commit()

    done = await watch.run(session, now)
    assert done["job_stuck"] == 1 and done["webhook_failing"] == 1
    again = await watch.run(session, now + timedelta(minutes=5))
    # (The first pass's own mail jobs, queued at the real clock, can look old
    # to this fixed `now`; only the repeats matter here.)
    assert again["webhook_failing"] == 0 and again["daily_takings"] is False
    said = (await session.scalars(select(AdminNotifications).where(AdminNotifications.kind == "job_stuck"))).all()
    assert [a.data["job_id"] for a in said].count(stuck.id) == 1
    assert fresh.id not in [a.data["job_id"] for a in said]
    rows = {r.kind: r for r in (await session.scalars(select(AdminNotifications).order_by(AdminNotifications.id))).all()
            if r.kind != "job_stuck" or r.data["job_id"] == stuck.id}
    assert rows["job_stuck"].title.endswith("has been stuck for 40 minutes") and rows["job_stuck"].data["job_id"] == stuck.id
    assert rows["webhook_failing"].title == "Webhooks to hooks.example.com are failing" and rows["webhook_failing"].club_id == club.id
    assert done["daily_takings"] is True
    assert rows["daily_takings"].title == "Yesterday's takings: ₹799" and rows["daily_takings"].data["day"] == "2026-12-10"
    # Before 08:00 IST nothing is said about the day.
    assert await watch.daily_takings(session, datetime(2026, 12, 12, 1, 0, tzinfo=timezone.utc)) is False
    assert watch._rupees(12345000) == "₹1,23,450"
