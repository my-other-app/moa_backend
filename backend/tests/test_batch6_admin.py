"""Batch 6 admin gaps (docs/scale/BATCH6.md, part C)."""
from app.api.users.models import AdminRoles
from tests.conftest import auth_header


async def _desk(session, make_admin, team="support", email="b6-desk@example.com"):
    from app.api.support.models import AdminTeamMembers, AdminTeams

    admin = await make_admin(email=email, role=AdminRoles.support)
    if await session.get(AdminTeams, team) is None:
        session.add(AdminTeams(key=team, label=team.title()))
        await session.flush()
    session.add(AdminTeamMembers(user_id=admin.id, team=team))
    return admin


async def test_a_mail_sender_already_a_lead_and_a_mail_into_a_lead(client, session, make_admin, mint_token):
    """N3: 'already a lead' (D9) by contact address, then by domain; 'Turn
    into a lead' makes the thread's case once and the lead from it. D35: the
    lead's page names the organisation of the same name."""
    from app.api.leads.models import LeadContacts, Leads
    from app.api.orgs.models import Organizations, OrgTypes
    from app.api.platform_mail.models import PlatformMailMessages, PlatformMailThreads

    admin = await _desk(session, make_admin)
    lead = Leads(name="Acme Robotics", name_key="acme robotics", type="sponsor", email_domain="acme.example")
    other = Leads(name="Acme Labs", name_key="acme labs", type="sponsor", email_domain="acme.example")
    session.add_all([lead, other])
    await session.flush()
    session.add(LeadContacts(lead_id=lead.id, name="Ravi", email="Ravi@Acme.example"))
    session.add(Organizations(name="Acme Robotics", type=list(OrgTypes)[0]))
    thread = PlatformMailThreads(mailbox="info", subject="Sponsoring your hackathon")
    session.add(thread)
    await session.flush()
    session.add(PlatformMailMessages(thread_id=thread.id, mailbox="info", direction="in", status="received",
                                     from_address="ravi@acme.example", from_name="Ravi", text_body="We'd like to sponsor"))
    await session.commit()
    h = auth_header(await mint_token(admin))

    m = (await client.get(f"/api/v1/admin/mail/threads/{thread.id}/lead-match", headers=h)).json()
    assert m["email"] == "ravi@acme.example" and m["domain"] == "acme.example"
    assert m["leads"][0]["id"] == lead.id and m["leads"][0]["via"] == "contact"
    assert {x["id"]: x["via"] for x in m["leads"]}[other.id] == "domain"
    assert (await client.get("/api/v1/admin/mail/threads/999999/lead-match", headers=h)).status_code == 404

    r = await client.post(f"/api/v1/admin/mail/threads/{thread.id}/to-lead", json={"type": "sponsor", "name": "Acme Sponsorship", "force": True}, headers=h)
    assert r.status_code == 201, r.text
    made = r.json()
    case_id = (await client.post(f"/api/v1/admin/mail/threads/{thread.id}/to-case", headers=h)).json()["case"]["id"]
    assert made["case_id"] == case_id and made["name"] == "Acme Sponsorship"

    owner = auth_header(await mint_token(await make_admin(email="b6-owner@example.com", role=AdminRoles.owner)))
    r = await client.get(f"/api/v1/admin/leads/{lead.id}", headers=owner)
    assert r.status_code == 200, r.text
    orgs = r.json()["linked"]["organisations"]
    assert [o["name"] for o in orgs] == ["Acme Robotics"] and orgs[0]["via"] == "name"


async def test_the_whatsapp_inbox_has_a_wrote_stop_tab_and_the_window_end(client, session, make_admin, mint_token):
    from datetime import datetime, timedelta, timezone

    from app.api.platform_whatsapp.models import PlatformWaConversations

    admin = await make_admin(email="b6-wa@example.com", role=AdminRoles.owner)
    now = datetime.now(timezone.utc)
    stop = PlatformWaConversations(wa_id="919000000001", profile_name="Stopper", opted_out_at=now, last_message_at=now)
    talk = PlatformWaConversations(wa_id="919000000002", profile_name="Talker", last_message_at=now, last_inbound_at=now - timedelta(hours=1))
    session.add_all([stop, talk])
    await session.commit()
    h = auth_header(await mint_token(admin))
    stopped = (await client.get("/api/v1/admin/whatsapp/inbox", params={"opted_out": "true"}, headers=h)).json()
    assert [c["id"] for c in stopped["items"]] == [stop.id] and stopped["items"][0]["opted_out_at"]
    rest = (await client.get("/api/v1/admin/whatsapp/inbox", params={"opted_out": "false"}, headers=h)).json()
    one = next(c for c in rest["items"] if c["id"] == talk.id)
    assert stop.id not in {c["id"] for c in rest["items"]}
    assert datetime.fromisoformat(one["window_expires_at"]) == (now - timedelta(hours=1)) + timedelta(hours=24)


async def test_collected_today_is_split_into_tickets_store_plans_and_packs(client, session, make_admin, make_user, make_event,
                                                                           make_registration, make_club, mint_token):
    """D1: Home's 'Collected today · Tickets ₹… · plans ₹…'."""
    from datetime import datetime, timezone
    from decimal import Decimal

    from app.api import admin_overview
    from app.api.message_quota.models import MessageCreditPurchases
    from app.api.subscriptions.models import SubscriptionCharges
    from tests.admin_ops_support import captured_payment

    admin_overview.reset_cache()
    club_user, club = await make_club(name="B6 Money Club", email="b6-money@example.com")
    _, _, _, log = await captured_payment(session, make_user=make_user, make_event=make_event, make_registration=make_registration,
                                          club=club, club_user=club_user, amount=700)
    log.merch_amount, log.ticket_amount = Decimal("200"), Decimal("500")
    now = datetime.now(timezone.utc)
    session.add(SubscriptionCharges(club_id=club.id, amount_paise=99900, razorpay_payment_id="pay_b6plan", status="captured", charged_at=now))
    session.add(SubscriptionCharges(club_id=club.id, amount_paise=50000, razorpay_payment_id="pay_b6fail", status="failed", charged_at=now))
    session.add(MessageCreditPurchases(club_id=club.id, channel="email", quantity=1000, amount_paise=25000, status="paid",
                                       refunded_paise=0, razorpay_order_id="order_b6pack", paid_at=now))
    await session.commit()
    h = auth_header(await mint_token(await make_admin(email="b6-money-admin@example.com", role=AdminRoles.owner)))
    today = (await client.get("/api/v1/admin/overview", headers=h)).json()["today"]
    split = {k: float(v) for k, v in today["collected_split"].items()}
    assert float(today["collected"]) == 700
    assert split == {"tickets": 500.0, "store": 200.0, "plans": 999.0, "credit_packs": 250.0}


async def test_each_admin_shows_when_last_active_and_their_two_factor_due_date(client, session, make_admin, mint_token):
    """D21: S1's 'last active' and two-factor 'Due by'."""
    from app.api.auth.sessions import UserSessions

    owner = await make_admin(email="b6-s1-owner@example.com", role=AdminRoles.owner)
    other = await make_admin(email="b6-s1-other@example.com", role=AdminRoles.viewer)
    quiet = await make_admin(email="b6-s1-quiet@example.com", role=AdminRoles.viewer)
    from datetime import datetime, timedelta, timezone

    at = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)
    session.add_all([UserSessions(user_id=other.id, last_seen_at=at - timedelta(days=3)), UserSessions(user_id=other.id, last_seen_at=at)])
    await session.commit()
    h = auth_header(await mint_token(owner))
    body = (await client.get("/api/v1/admin/admins", headers=h)).json()
    rows = {i["id"]: i for i in body["items"]}
    assert {"last_active_at", "two_factor_due_by", "two_factor_blocked"} <= set(rows[other.id])
    assert datetime.fromisoformat(rows[other.id]["last_active_at"]) == at
    assert rows[quiet.id]["last_active_at"] is None


async def test_a_blocked_address_shows_the_providers_words(client, session, make_admin, mint_token):
    """D31 / BA1: the provider's message per blocked address; domain filter."""
    from app.core.mail import suppression

    await suppression.add(session, "dead@b6.example", suppression.BOUNCE, "smtp; 550 5.1.1 user unknown")
    await session.commit()
    h = auth_header(await mint_token(await make_admin(email="b6-ba1@example.com", role=AdminRoles.owner)))
    body = (await client.get("/api/v1/admin/mail/suppressions", params={"q": "dead@b6"}, headers=h)).json()
    assert body["items"][0]["provider_message"] == "smtp; 550 5.1.1 user unknown"
    assert (await client.get("/api/v1/admin/mail/suppressions", params={"reason": "domain"}, headers=h)).status_code == 200


async def test_a_club_application_keeps_why_and_its_team_for_the_admin(client, session, make_admin, mint_token):
    """D12 / C1: 'Why they want a club' and the team named at sign-up."""
    form = {"name": "B6 Robotics", "email": "b6-apply@example.com", "password": "Password123!",
            "application_reason": "  We run   weekly robot builds. ", "team_emails": "Asha@Example.com, ravi@example.com,asha@example.com"}
    r = await client.post("/api/v1/clubs/create", data=form)
    assert r.status_code == 200, r.text
    club_id = r.json()["id"]
    h = auth_header(await mint_token(await make_admin(email="b6-c1@example.com", role=AdminRoles.owner)))
    checks = (await client.get(f"/api/v1/admin/clubs/{club_id}/checks", headers=h)).json()
    assert checks["application"] == {"why": "We run weekly robot builds.", "team": ["asha@example.com", "ravi@example.com"]}
    bad = await client.post("/api/v1/clubs/create", data={**form, "email": "b6-apply2@example.com", "name": "B6 Other", "team_emails": "not-an-address"})
    assert bad.status_code == 422


async def test_event_signups_per_day_and_refunds_this_week(client, session, make_admin, make_club, make_event, make_user, make_registration, mint_token):
    """D15: E2's sign-ups per day; E1's refunds this week."""
    from datetime import datetime, timedelta, timezone

    from app.api.events import admin_figures
    from app.api.events.models import EventRegistrationsLink

    admin_figures.reset_cache()
    owner, club = await make_club(name="B6 Days Club", email="b6-days@example.com")
    event = await make_event(club=club, created_by=owner, name="B6 Days")
    regs = [await make_registration(event=event, user=await make_user(email=f"b6-days-{i}@example.com", username=f"b6days{i}")) for i in range(3)]
    await session.flush()
    regs[0].created_at = datetime.now(timezone.utc) - timedelta(days=2)
    await session.commit()
    h = auth_header(await mint_token(await make_admin(email="b6-days-admin@example.com", role=AdminRoles.viewer)))
    body = (await client.get(f"/api/v1/events/admin/{event.id}/signups-by-day", params={"days": 7}, headers=h)).json()
    assert len(body["series"]) == 7 and body["in_range"] == 3 == body["total"]
    assert body["series"][-1]["signups"] == 2
    assert (await client.get("/api/v1/events/admin/999999/signups-by-day", headers=h)).status_code == 404
    fig = (await client.get("/api/v1/events/admin/refunds-this-week", headers=h)).json()
    assert fig["refunds_this_week"]["count"] == 0
    assert EventRegistrationsLink is not None


async def test_an_organisation_counts_students_signed_in_with_its_college_email(client, session, make_admin, make_user, mint_token):
    """D16 / OR2."""
    from app.api.orgs.models import Organizations, OrgTypes
    from app.api.users.models import UserProfiles

    org = Organizations(name="B6 College", type=list(OrgTypes)[0], email="office@b6college.edu.in")
    session.add(org)
    await session.flush()
    for i, mail in enumerate(("a@b6college.edu.in", "b@cs.b6college.edu.in", "c@gmail.com")):
        u = await make_user(email=mail, username=f"b6stu{i}")
        session.add(UserProfiles(user_id=u.id, full_name=f"Student {i}", org_id=org.id))
    await session.commit()
    h = auth_header(await mint_token(await make_admin(email="b6-or2@example.com", role=AdminRoles.viewer)))
    body = (await client.get(f"/api/v1/orgs/admin/{org.id}/analytics", headers=h)).json()
    assert (body["students"], body["students_with_college_email"], body["college_domain"]) == (3, 2, "b6college.edu.in")


async def test_the_trash_says_who_deleted_a_club(client, session, make_admin, make_club, mint_token):
    """D23 / S5."""
    owner = await make_admin(email="b6-trash@example.com", role=AdminRoles.owner)
    owner.full_name = "Olive Owner"
    _, club = await make_club(name="B6 Trash Club", email="b6-trash-club@example.com")
    await session.commit()
    h = auth_header(await mint_token(owner))
    r = await client.delete(f"/api/v1/clubs/admin/{club.id}", headers=h)
    assert r.status_code == 200, r.text
    body = (await client.get("/api/v1/admin/trash/deleted-by", params={"kind": "club", "ids": f"{club.id},999999"}, headers=h)).json()
    first, missing = body["items"][0], body["items"][1]
    assert first["id"] == club.id and first["deleted_by"]["id"] == owner.id and first["deleted_at"] and first["removed_for_good_at"] is None
    assert missing["deleted_by"] is None
