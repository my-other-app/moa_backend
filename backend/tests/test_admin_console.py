"""Admin redesign batch 3 (docs/scale/BATCH3.md): needs-you, health, search, ..."""
from datetime import datetime, timezone

import pytest

from app.api.users.models import AdminRoles
from tests.conftest import auth_header

NOW = datetime.now(timezone.utc)


@pytest.mark.asyncio
async def test_needs_you_counts_each_queue(client, session, make_admin, make_club, make_user, mint_token):
    from app.api.reports.models import ContentReports

    admin = await make_admin(email="ny-admin@example.com", role=AdminRoles.viewer)
    await make_club(name="NY Pending", email="ny-pending@example.com", is_verified=False)
    await make_club(name="NY Live", email="ny-live@example.com")
    reporter = await make_user(email="ny-reporter@example.com")
    session.add(ContentReports(reporter_id=reporter.id, target_type="user", target_id="1", reason="spam"))
    await session.commit()

    r = await client.get("/api/v1/admin/needs-you", headers=auth_header(await mint_token(admin)))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["counts"]["club_applications"] == 1
    assert body["counts"]["flagged_content"] == 1
    assert body["total"] == sum(q["count"] for q in body["queues"])
    clubs = next(q for q in body["queues"] if q["key"] == "club_applications")
    assert clubs["oldest_at"]


@pytest.mark.asyncio
async def test_needs_you_is_for_admins(client, make_user, mint_token):
    user = await make_user(email="ny-nope@example.com")
    r = await client.get("/api/v1/admin/needs-you", headers=auth_header(await mint_token(user)))
    assert r.status_code == 403


@pytest.mark.asyncio
async def test_health_panel_and_jobs_summary(client, make_admin, mint_token):
    admin = await make_admin(email="hl-admin@example.com", role=AdminRoles.finance)  # support sees no System (batch 3 a)
    h = auth_header(await mint_token(admin))
    r = await client.get("/api/v1/admin/health", headers=h)
    assert r.status_code == 200, r.text
    body = r.json()
    for part in ("api", "database", "queue", "mail", "whatsapp", "push", "payments", "webhooks"):
        assert body[part]["status"] in ("ok", "warn", "down", "off"), part
    assert body["database"]["status"] in ("ok", "warn")
    assert body["mail"]["last_24h"]["attempted"] == 0 and body["mail"]["last_24h"]["delivered_pct"] is None
    jobs = (await client.get("/api/v1/admin/jobs-summary", headers=h)).json()
    assert {"waiting", "running", "stuck", "failed_today", "queues"} <= set(jobs)


@pytest.mark.asyncio
async def test_jobs_summary_refuses_a_viewer(client, make_admin, mint_token):
    viewer = await make_admin(email="hl-viewer@example.com", role=AdminRoles.viewer)
    r = await client.get("/api/v1/admin/jobs-summary", headers=auth_header(await mint_token(viewer)))
    assert r.status_code == 403


@pytest.mark.asyncio
async def test_search_groups_and_caps(client, session, make_admin, make_club, make_user, make_event, mint_token):
    admin = await make_admin(email="sr-admin@example.com", role=AdminRoles.viewer)
    _, club = await make_club(name="Zephyrine Club", email="sr-club@example.com")
    for i in range(4):
        await make_user(email=f"zephyrine{i}@example.com")
    await make_event(club=club, name="Zephyrine Meetup", created_by=admin)
    await session.commit()
    h = auth_header(await mint_token(admin))

    r = await client.get("/api/v1/admin/search", params={"q": "zephyrine", "per_group": 3}, headers=h)
    assert r.status_code == 200, r.text
    g = r.json()["groups"]
    assert len(g["people"]) == 3
    assert [c["name"] for c in g["clubs"]] == ["Zephyrine Club"]
    assert [e["name"] for e in g["events"]] == ["Zephyrine Meetup"]
    assert g["payments"] == []

    short = (await client.get("/api/v1/admin/search", params={"q": "ze"}, headers=h)).json()
    assert short["short_query"] is True and short["groups"]["clubs"] == []

    only = (await client.get("/api/v1/admin/search", params={"q": "zephyrine", "groups": "clubs"}, headers=h)).json()
    assert set(only["groups"]) == {"clubs"}


@pytest.mark.asyncio
async def test_my_alerts_read_state_is_per_admin(client, session, make_admin, mint_token):
    from app.api.admin_alerts.models import AdminNotifications

    one = await make_admin(email="ma-one@example.com", role=AdminRoles.viewer)
    two = await make_admin(email="ma-two@example.com", role=AdminRoles.support)
    rows = [AdminNotifications(kind="payment_failed" if i % 2 else "club_applied", title=f"A{i}") for i in range(5)]
    session.add_all(rows)
    await session.commit()
    h1, h2 = auth_header(await mint_token(one)), auth_header(await mint_token(two))

    assert (await client.get("/api/v1/admin/my-alerts/unread-count", headers=h1)).json()["unread"] == 5
    first = (await client.get("/api/v1/admin/my-alerts", params={"limit": 2}, headers=h1)).json()
    assert len(first["items"]) == 2 and first["next_before"] == first["items"][-1]["id"]
    rest = (await client.get("/api/v1/admin/my-alerts", params={"limit": 10, "before": first["next_before"]}, headers=h1)).json()
    assert len(rest["items"]) == 3 and rest["next_before"] is None

    r = await client.post(f"/api/v1/admin/my-alerts/{rows[0].id}/read", headers=h1)
    assert r.json()["unread"] == 4
    assert (await client.get("/api/v1/admin/my-alerts/unread-count", headers=h2)).json()["unread"] == 5

    r = await client.post("/api/v1/admin/my-alerts/read-all", params={"kind": "payment_failed"}, headers=h1)
    assert r.json()["unread"] == 2
    r = await client.put("/api/v1/admin/my-alerts/prefs", json={"muted_kinds": ["club_applied"]}, headers=h2)
    assert r.status_code == 200 and r.json()["muted_kinds"] == ["club_applied"]
    assert (await client.get("/api/v1/admin/my-alerts/unread-count", headers=h2)).json()["unread"] == 2
    assert (await client.put("/api/v1/admin/my-alerts/prefs", json={"muted_kinds": ["nope"]}, headers=h2)).status_code == 422

    r = await client.post("/api/v1/admin/my-alerts/read-all", headers=h1)
    assert r.json()["unread"] == 0
    assert all(i["read"] for i in (await client.get("/api/v1/admin/my-alerts", headers=h1)).json()["items"])
    shared = await session.scalar(__import__("sqlalchemy").select(AdminNotifications.read_at).where(AdminNotifications.id == rows[0].id))
    assert shared is None


@pytest.mark.asyncio
async def test_my_week_counts_my_own_work(client, session, make_admin, mint_token):
    from datetime import timedelta

    from app.api.admin_console.my_week import week_bounds
    from app.api.leads.models import FollowUps
    from app.api.support.models import SupportCases

    me = await make_admin(email="mw-me@example.com", role=AdminRoles.support)
    other = await make_admin(email="mw-other@example.com", role=AdminRoles.support)
    lo, _ = week_bounds()
    at = lo + timedelta(minutes=30)
    mine = SupportCases(subject="a", channel="manual", requester_kind="user", assignee_id=me.id, status="resolved",
                        created_at=lo, first_replied_at=at, resolved_at=at)
    session.add_all([mine, SupportCases(subject="b", channel="manual", requester_kind="user", assignee_id=other.id,
                                        status="resolved", created_at=lo, resolved_at=at)])
    await session.flush()
    session.add_all([
        FollowUps(kind="call", title="x", due_at=at, owner_id=me.id, done=True, done_at=at, case_id=mine.id),
        FollowUps(kind="call", title="y", due_at=at, owner_id=me.id, case_id=mine.id),
    ])
    await session.commit()
    body = (await client.get("/api/v1/admin/my-week", headers=auth_header(await mint_token(me)))).json()
    week = body["this_week"]
    assert week["cases_solved"] == 1 and week["first_reply_median_h"] == 0.5
    assert week["follow_ups"] == {"done": 1, "of": 2} and week["leads_moved"] == 0
    assert body["last_week"]["cases_solved"] == 0


@pytest.mark.asyncio
async def test_mail_and_whatsapp_into_a_case_once(client, session, make_admin, make_user, mint_token):
    from app.api.platform_mail.models import PlatformMailMessages, PlatformMailThreads
    from app.api.platform_whatsapp.models import PlatformWaConversations, PlatformWaMessages
    from app.api.support.models import AdminTeamMembers, AdminTeams

    admin = await make_admin(email="tc-admin@example.com", role=AdminRoles.support)
    person = await make_user(email="tc-person@example.com")
    if await session.get(AdminTeams, "support") is None:
        session.add(AdminTeams(key="support", label="Support"))
        await session.flush()
    session.add(AdminTeamMembers(user_id=admin.id, team="support"))
    thread = PlatformMailThreads(mailbox="info", subject="Refund please")
    conv = PlatformWaConversations(wa_id="919999999999", profile_name="Asha")
    session.add_all([thread, conv])
    await session.flush()
    session.add_all([
        PlatformMailMessages(thread_id=thread.id, mailbox="info", direction="in", status="received",
                             from_address="TC-Person@example.com", from_name="Tee", text_body="I paid twice"),
        PlatformWaMessages(conversation_id=conv.id, direction="in", type="text", body="hello", status="received"),
    ])
    await session.commit()
    h = auth_header(await mint_token(admin))

    r = await client.post(f"/api/v1/admin/mail/threads/{thread.id}/to-case", json={"priority": "high"}, headers=h)
    assert r.status_code == 200, r.text
    first = r.json()
    assert first["created"] is True and first["case"]["assignee_id"] == admin.id
    again = (await client.post(f"/api/v1/admin/mail/threads/{thread.id}/to-case", headers=h)).json()
    assert again["created"] is False and again["case"]["id"] == first["case"]["id"]
    from app.api.support.models import SupportCases

    case = await session.get(SupportCases, first["case"]["id"])
    await session.refresh(case)
    assert case.requester_user_id == person.id and case.priority == "high" and case.context["source"] == "platform_mail"

    r = await client.post(f"/api/v1/admin/whatsapp/inbox/{conv.id}/to-case", headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["case"]["subject"] == "WhatsApp from Asha"
    assert (await client.post("/api/v1/admin/whatsapp/inbox/999999/to-case", headers=h)).status_code == 404


@pytest.mark.asyncio
async def test_to_case_needs_the_support_team(client, session, make_admin, mint_token):
    from app.api.platform_mail.models import PlatformMailThreads

    viewer = await make_admin(email="tc-viewer@example.com", role=AdminRoles.viewer)
    thread = PlatformMailThreads(mailbox="info", subject="x")
    session.add(thread)
    await session.commit()
    r = await client.post(f"/api/v1/admin/mail/threads/{thread.id}/to-case", headers=auth_header(await mint_token(viewer)))
    assert r.status_code == 403


@pytest.mark.asyncio
async def test_club_application_checks(client, session, make_admin, make_club, mint_token):
    from datetime import datetime as dt

    admin = await make_admin(email="cc-admin@example.com", role=AdminRoles.viewer)
    owner_a, a = await make_club(name="Trivandrum Coders Guild", email="cc-a@example.com", is_verified=False)
    _, b = await make_club(name="Trivandrum Coders Guild Kochi", email="cc-b@example.com")
    _, c = await make_club(name="Quiet Garden Society", email="cc-c@example.com", is_verified=False)
    owner_a.email_verified_at = dt.now(timezone.utc)
    await session.commit()
    h = auth_header(await mint_token(admin))

    one = (await client.get(f"/api/v1/admin/clubs/{a.id}/checks", headers=h)).json()
    assert one["checks"]["email_confirmed"] is True
    assert one["checks"]["known_organisation"] is False
    assert one["checks"]["web_address_free"] is True
    assert one["checks"]["similar_name"] is False and one["similar_clubs"][0]["id"] == b.id
    assert one["all_clear"] is False

    many = (await client.get("/api/v1/admin/clubs/checks", params={"ids": f"{c.id},{a.id}"}, headers=h)).json()["items"]
    assert [x["club_id"] for x in many] == sorted([a.id, c.id])
    quiet = next(x for x in many if x["club_id"] == c.id)
    assert quiet["checks"]["similar_name"] is True and quiet["checks"]["email_confirmed"] is False
    assert (await client.get("/api/v1/admin/clubs/999999/checks", headers=h)).status_code == 404


@pytest.mark.asyncio
async def test_activity_log_days_filter_and_export(client, session, make_admin, mint_token):
    from datetime import timedelta

    from app.api.audit.models import AdminAuditLogs

    owner = await make_admin(email="al-owner@example.com", role=AdminRoles.owner)
    support = await make_admin(email="al-support@example.com", role=AdminRoles.support)
    session.add_all([
        AdminAuditLogs(actor_id=owner.id, actor_name="Owner", action="club.approve", summary="=cmd recent", details={"reason": "ok"}),
        AdminAuditLogs(actor_id=owner.id, actor_name="Owner", action="club.delete", summary="old one",
                       created_at=NOW - timedelta(days=40), updated_at=NOW - timedelta(days=40)),
    ])
    await session.commit()
    h = auth_header(await mint_token(owner))

    page = (await client.get("/api/v1/admin/audit-log", params={"days": 7}, headers=h)).json()
    assert [i["action"] for i in page["items"]] == ["club.approve"]
    r = await client.get("/api/v1/admin/audit-log/export.csv", params={"days": 7}, headers=h)
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    lines = r.text.lstrip("﻿").strip().splitlines()
    assert lines[0].startswith("id,when,actor_id") and len(lines) == 2
    assert "'=cmd recent" in lines[1] and ",ok," in lines[1]
    assert (await client.get("/api/v1/admin/audit-log/export.csv", headers=auth_header(await mint_token(support)))).status_code == 403


@pytest.mark.asyncio
async def test_platform_rules_settings(client, session, make_admin, mint_token):
    from app.api.admin_ops import runtime
    from app.api.events.service import ensure_paid_events_allowed
    from app.response import CustomHTTPException

    owner = await make_admin(email="st-owner@example.com", role=AdminRoles.owner)
    h = auth_header(await mint_token(owner))
    try:
        listed = {s["key"]: s for s in (await client.get("/api/v1/admin/settings", headers=h)).json()["settings"]}
        assert listed["push_per_day"]["kind"] == "int" and listed["push_per_day"]["value"] == 3
        assert listed["push_per_day"]["min"] == 0 and listed["push_per_day"]["max"] == 20
        assert {"clubs_need_approval", "paid_events", "waitlists"} <= set(listed)

        for bad in ("abc", 25, True):
            r = await client.put("/api/v1/admin/settings/push_per_day", json={"value": bad}, headers=h)
            assert r.status_code == 422, bad
        assert (await client.put("/api/v1/admin/settings/push_per_day", json={"value": "5"}, headers=h)).json()["value"] == 5
        assert runtime.switch("push_per_day") == 5

        ensure_paid_events_allowed()
        assert (await client.put("/api/v1/admin/settings/paid_events", json={"value": False}, headers=h)).status_code == 200
        with pytest.raises(CustomHTTPException):
            ensure_paid_events_allowed()
        await client.put("/api/v1/admin/settings/clubs_need_approval", json={"value": False}, headers=h)
        from app.api.clubs.service import _approval_needed

        assert _approval_needed() is False
    finally:
        runtime.reset_for_tests()


@pytest.mark.asyncio
async def test_avatars_hide_order_usage(client, session, make_admin, make_user, mint_token):
    from app.api.users.models import UserAvatars, UserProfiles

    content = await make_admin(email="av-content@example.com", role=AdminRoles.content)
    viewer = await make_admin(email="av-viewer@example.com", role=AdminRoles.viewer)
    base = UserAvatars.__table__.c["image"].type.base_path.rstrip("/")
    a, b, c = (UserAvatars(name=n, image=f"{base}/v-{n * 32}.png") for n in ("a", "b", "c"))
    session.add_all([a, b, c])
    await session.flush()
    person = await make_user(email="av-person@example.com")
    session.add(UserProfiles(user_id=person.id, full_name="P", avatar_id=b.id))
    await session.commit()
    a, b, c = (type("A", (), {"id": x.id}) for x in (a, b, c))
    session.expire_all()
    h = auth_header(await mint_token(content))

    assert (await client.put("/api/v1/admin/avatars/order", json={"ids": [c.id, a.id]}, headers=h)).json()["ordered"] == 2
    assert (await client.post(f"/api/v1/admin/avatars/{a.id}/hide", headers=h)).json()["is_hidden"] is True
    public = [x["id"] for x in (await client.get("/api/v1/user/avatar/list")).json()]
    assert public == [c.id, b.id]
    page = (await client.get("/api/v1/admin/avatars", headers=h)).json()
    assert [x["id"] for x in page["items"]] == [c.id, a.id, b.id]
    assert page["kpis"]["people_using_an_avatar"] == 1 and page["kpis"]["most_picked"]["id"] == b.id and page["kpis"]["hidden"] == 1
    vh = auth_header(await mint_token(viewer))
    assert (await client.post(f"/api/v1/admin/avatars/{a.id}/show", headers=vh)).status_code == 403
    assert (await client.put("/api/v1/admin/avatars/order", json={"ids": [999999]}, headers=h)).status_code == 422


@pytest.mark.asyncio
async def test_push_broadcast_dry_run_cap_and_roles(client, session, make_admin, make_user, mint_token, monkeypatch):
    from app.api.admin_ops import runtime
    from app.api.audit.models import AdminAuditLogs
    from app.api.users.models import UserDeviceTokens

    content = await make_admin(email="pu-content@example.com", role=AdminRoles.content)
    support = await make_admin(email="pu-support@example.com", role=AdminRoles.support)
    person = await make_user(email="pu-person@example.com")
    session.add(UserDeviceTokens(user_id=person.id, fcm_token="tok-" + "x" * 40, platform="android"))
    await session.commit()
    h = auth_header(await mint_token(content))
    body = {"title": "Hello", "body": "Big news", "link": "/events/abc"}

    assert (await client.post("/api/v1/admin/push/broadcast", json=body, headers=auth_header(await mint_token(support)))).status_code == 403
    dry = (await client.post("/api/v1/admin/push/broadcast", json={**body, "dry_run": True}, headers=h)).json()
    assert dry["reach"]["devices"] == 1 and dry["left_today"] == 3
    assert (await client.post("/api/v1/admin/push/broadcast", json={**body, "link": "javascript:x"}, headers=h)).status_code == 422

    runtime._apply_values({"push_per_day": 1})
    try:
        # A real send needs the typed word (batch 4 B); nothing is used up without it.
        for word in (None, "send", "SENT"):
            unconfirmed = await client.post("/api/v1/admin/push/broadcast", json={**body, "confirm": word}, headers=h)
            assert unconfirmed.status_code == 422 and unconfirmed.json()["error_code"] == "CONFIRM_REQUIRED"
        body = {**body, "confirm": "SEND"}
        sent = await client.post("/api/v1/admin/push/broadcast", json=body, headers=h)
        assert sent.status_code == 200, sent.text
        assert sent.json()["sent"] is True and sent.json()["left_today"] == 0
        again = await client.post("/api/v1/admin/push/broadcast", json=body, headers=h)
        assert again.status_code == 429 and again.json()["error_code"] == "PUSH_DAILY_LIMIT"
        summary = (await client.get("/api/v1/admin/push", headers=h)).json()
        assert summary["sent_today"] == 1 and summary["recent"][0]["link"] == "/events/abc"
        assert (summary["recent"][0]["reach"], summary["recent"][0]["opened"]) == (1, 0)

        # D30: the person taps it (twice: counted once) and turns platform pushes off.
        ph = auth_header(await mint_token(person))
        push_id = sent.json()["push_id"]
        assert (await client.post("/api/v1/notifications/push-opened", json={"push_id": push_id}, headers=ph)).json() == {"counted": True}
        assert (await client.post("/api/v1/notifications/push-opened", json={"push_id": push_id}, headers=ph)).json() == {"counted": False}
        assert (await client.post("/api/v1/notifications/push-opened", json={"push_id": "new_event:1"}, headers=ph)).json() == {"counted": False}
        assert (await client.patch("/api/v1/notifications/settings", json={"platform": False}, headers=ph)).status_code == 200
        assert (await client.patch("/api/v1/notifications/settings", json={"platform": True}, headers=ph)).status_code == 200
        assert (await client.patch("/api/v1/notifications/settings", json={"platform": False}, headers=ph)).status_code == 200
        row = (await client.get("/api/v1/admin/push", headers=h)).json()["recent"][0]
        assert (row["opened"], row["opened_pct"], row["turned_off"]) == (1, 100.0, 1)
    finally:
        runtime.reset_for_tests()
    logged = await session.scalar(__import__("sqlalchemy").select(AdminAuditLogs).where(AdminAuditLogs.action == "push.broadcast"))
    assert logged is not None and logged.actor_id == content.id


@pytest.mark.asyncio
async def test_delivery_health(client, session, make_admin, make_club, make_event, make_registration, make_user, mint_token):
    from app.api.deliveries.models import Deliveries, DeliveryChannel, DeliveryKind, DeliveryOutcome, DeliveryStatus
    from app.core.mail.suppression import EmailSuppressions

    admin = await make_admin(email="dh-admin@example.com", role=AdminRoles.viewer)
    _, club = await make_club(name="DH Club", email="dh-club@example.com")
    event = await make_event(club=club, name="DH Event", created_by=admin)
    guest = await make_user(email="dh-guest@example.com")
    reg = await make_registration(event=event, user=guest)
    session.add_all([
        Deliveries(event_id=event.id, registration_id=reg.id, kind=DeliveryKind.ticket, channel=DeliveryChannel.email,
                   status=DeliveryStatus.sent),
        Deliveries(event_id=event.id, registration_id=reg.id, kind=DeliveryKind.certificate, channel=DeliveryChannel.email,
                   status=DeliveryStatus.sent, outcome=DeliveryOutcome.bounced),
        Deliveries(event_id=event.id, registration_id=reg.id, kind=DeliveryKind.reminder, channel=DeliveryChannel.whatsapp,
                   status=DeliveryStatus.failed),
        EmailSuppressions(email="dead@example.com", reason="bounce"),
    ])
    await session.commit()
    body = (await client.get("/api/v1/admin/delivery-health", headers=auth_header(await mint_token(admin)))).json()
    assert body["email_7d"]["attempted"] == 2 and body["email_7d"]["bounced"] == 1
    assert body["kpis"]["email_delivered_pct_7d"] == 50.0
    assert body["kpis"]["blocked_addresses"] == 1 and body["kpis"]["club_webhooks_failing"] == 0


@pytest.mark.asyncio
async def test_trash_badges_and_speakers(client, session, make_admin, make_user, mint_token):
    from app.api.badges.models import BadgeDefinitions, BadgeType, UserBadges
    from app.api.speakers.models import SpeakerProfiles

    owner = await make_admin(email="tr-owner@example.com", role=AdminRoles.owner)
    content = await make_admin(email="tr-content@example.com", role=AdminRoles.content)
    person = await make_user(email="tr-person@example.com")
    badge = BadgeDefinitions(slug="tr-first", name="First", description="d", emoji="x", badge_type=BadgeType.user,
                             trigger_metric="events_attended", threshold=1)
    speaker = SpeakerProfiles(slug="tr-asha", name="Asha", name_key="asha")
    session.add_all([badge, speaker])
    await session.flush()
    session.add(UserBadges(user_id=person.id, badge_id=badge.id))
    await session.commit()
    bid, sid = badge.id, speaker.id
    h, ch = auth_header(await mint_token(owner)), auth_header(await mint_token(content))

    assert (await client.post(f"/api/v1/admin/trash/badges/{bid}", headers=ch)).status_code == 403
    r = await client.post(f"/api/v1/admin/trash/badges/{bid}", headers=h)
    assert r.status_code == 200 and r.json()["deleted_at"]
    mine = (await client.get(f"/api/v1/badges/user/{person.id}", headers=h))
    if mine.status_code == 200:
        assert all(b.get("slug") != "tr-first" for b in mine.json().get("badges", []))
    listed = (await client.get("/api/v1/admin/trash/badges", headers=h)).json()
    assert [i["id"] for i in listed["items"]] == [bid] and listed["items"][0]["deleted_by"]["id"] == owner.id
    assert (await client.post(f"/api/v1/admin/trash/badges/{bid}/restore", headers=ch)).status_code == 200
    assert (await client.get("/api/v1/admin/trash/badges", headers=h)).json()["items"] == []

    r = await client.post(f"/api/v1/admin/trash/speakers/{sid}", headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "hidden" and r.json()["status_before"] == "active"
    admin_list = (await client.get("/api/v1/admin/speakers", headers=h)).json()
    assert sid not in [i["id"] for i in admin_list.get("items", [])]
    assert [i["id"] for i in (await client.get("/api/v1/admin/trash/speakers", headers=h)).json()["items"]] == [sid]
    back = (await client.post(f"/api/v1/admin/trash/speakers/{sid}/restore", headers=h)).json()
    assert back["status"] == "active" and back["deleted_at"] is None
    assert (await client.post(f"/api/v1/admin/trash/speakers/{sid}/restore", headers=h)).status_code == 404


@pytest.mark.asyncio
async def test_club_states_paused_pushes_and_hidden_events(client, session, make_club, make_event, make_admin, mint_token):
    """Batch 3: warned (a note, still works), blocked (unlisted, no new events),
    clear; pushes paused for a while; an event hidden from discovery."""
    from datetime import timedelta

    from sqlalchemy import select

    from app.api.admin_console import club_moderation
    from app.api.clubs.models import Clubs
    from app.api.discover import service as discover
    from app.api.events.models import Events
    from app.api.subscriptions import gates
    from app.response import CustomHTTPException

    owner, club = await make_club(name="Mod Club", email="mod-club@example.com")
    event = await make_event(club=club, created_by=owner, name="Mod Night", event_datetime=datetime.now(timezone.utc) + timedelta(days=3), duration=2.0)
    await session.commit()
    mod = auth_header(await mint_token(await make_admin(email="mod-support@example.com", role=AdminRoles.support)))
    viewer = auth_header(await mint_token(await make_admin(email="mod-viewer@example.com", role=AdminRoles.viewer)))
    club_h = auth_header(await mint_token(owner))
    url = f"/api/v1/admin/clubs/{club.id}/moderation"

    assert (await client.put(url, json={"state": "warned", "note": "Spam"}, headers=viewer)).status_code == 403
    assert (await client.put(url, json={"state": "warned"}, headers=mod)).status_code == 422  # a note is needed
    w = await client.put(url, json={"state": "warned", "note": "Too many pushes last week"}, headers=mod)
    assert w.status_code == 200 and w.json()["state"] == "warned" and w.json()["listed"] is True
    seen = (await client.get("/api/v1/clubs/moderation", headers=club_h)).json()
    assert seen["state"] == "warned" and seen["note"] == "Too many pushes last week"

    listed = (await client.get("/api/v1/clubs/admin/list?moderation=warned", headers=viewer)).json()
    assert [(c["id"], c["moderation_state"], c["moderation_note"]) for c in listed["items"]] == [(club.id, "warned", "Too many pushes last week")]
    assert (await client.get("/api/v1/clubs/admin/list?moderation=blocked", headers=viewer)).json()["items"] == []
    assert (await client.get("/api/v1/clubs/admin/list?moderation=shady", headers=viewer)).status_code == 422

    b = (await client.put(url, json={"state": "blocked", "note": "Fraud reports"}, headers=mod)).json()
    assert b["state"] == "blocked" and b["listed"] is False
    blocked = (await client.get("/api/v1/clubs/admin/list?moderation=blocked", headers=viewer)).json()["items"]
    assert [c["id"] for c in blocked] == [club.id]
    with pytest.raises(CustomHTTPException) as refused:
        await gates.check_event_create(session, club.id, has_fee=False)
    assert refused.value.error_code == "CLUB_BLOCKED"
    c = (await client.put(url, json={"state": "ok"}, headers=mod)).json()
    assert c["state"] == "ok" and c["note"] is None and c["listed"] is True

    p = await client.post(f"/api/v1/admin/clubs/{club.id}/pushes/pause", json={"hours": 48, "note": "Cool off"}, headers=mod)
    assert p.status_code == 200 and p.json()["pushes_paused_until"]
    assert await club_moderation.club_pushes_paused(session, club.id) is True
    await client.post(f"/api/v1/admin/clubs/{club.id}/pushes/resume", headers=mod)
    assert await club_moderation.club_pushes_paused(session, club.id) is False

    now = datetime.now(timezone.utc)
    visible = select(Events.id).join(Clubs, Clubs.id == Events.club_id).where(*discover._visible_where(now, now - timedelta(days=1)))
    assert event.id in set((await session.scalars(visible)).all())
    hid = await client.put(f"/api/v1/admin/events/{event.id}/discovery", json={"hidden": True, "note": "Duplicate listing"}, headers=mod)
    assert hid.status_code == 200 and hid.json()["hidden_from_discovery"] is True
    assert event.id not in set((await session.scalars(visible)).all())
    await session.refresh(event)
    assert event.is_deleted is False
    await client.put(f"/api/v1/admin/events/{event.id}/discovery", json={"hidden": False}, headers=mod)
    assert event.id in set((await session.scalars(visible)).all())


@pytest.mark.asyncio
async def test_person_data_export_is_complete_secret_free_and_audited(client, session, make_user, make_club, make_event,
                                                                      make_registration, make_admin, mint_token):
    import json
    from datetime import timedelta

    from sqlalchemy import select

    from app.api.audit.models import AdminAuditLogs
    from app.api.checkins.models import CheckInVia, CheckIns

    person = await make_user(email="dpdp-person@example.com")
    other = await make_user(email="dpdp-other@example.com")
    owner, club = await make_club(name="DPDP Club", email="dpdp-club@example.com")
    event = await make_event(club=club, created_by=owner, name="DPDP Night", event_datetime=datetime.now(timezone.utc) + timedelta(days=1), duration=2.0)
    reg = await make_registration(event=event, user=person, full_name="Dee Pee")
    await make_registration(event=event, user=other, full_name="Someone Else")
    session.add(CheckIns(event_id=event.id, registration_id=reg.id, via=CheckInVia.gate, checked_in_at=datetime.now(timezone.utc)))
    await session.commit()
    viewer = auth_header(await mint_token(await make_admin(email="dpdp-viewer@example.com", role=AdminRoles.viewer)))
    owner_admin = auth_header(await mint_token(await make_admin(email="dpdp-owner@example.com")))
    url = f"/api/v1/admin/users/{person.id}/data-export"

    assert (await client.get(url, params={"reason": "DPDP-1"}, headers=viewer)).status_code == 403
    assert (await client.get(url, headers=owner_admin)).status_code == 422  # a reason is required
    assert (await client.get(f"/api/v1/admin/users/999999/data-export", params={"reason": "DPDP-1"}, headers=owner_admin)).status_code == 404
    r = await client.get(url, params={"reason": "DPDP-1"}, headers=owner_admin)
    assert r.status_code == 200 and "ndjson" in r.headers["content-type"]
    lines = [json.loads(x) for x in r.content.decode().splitlines()]
    assert lines[0]["kind"] == "meta" and lines[0]["user_id"] == person.id
    tables = {ln["table"] for ln in lines[1:]}
    assert {"users", "event_registrations_link", "check_ins"} <= tables
    regs = [ln["row"] for ln in lines if ln.get("table") == "event_registrations_link"]
    assert [x["full_name"] for x in regs] == ["Dee Pee"]  # nobody else's
    user_row = next(ln["row"] for ln in lines if ln.get("table") == "users")
    assert user_row["email"] == "dpdp-person@example.com" and not any("password" in k or "token" in k for k in user_row)
    logged = await session.scalar(select(AdminAuditLogs).where(AdminAuditLogs.action == "user.data_export"))
    assert logged is not None and logged.details["reason"] == "DPDP-1" and logged.details["tables"]["event_registrations_link"] == 1
