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
