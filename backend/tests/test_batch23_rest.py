"""Batch 23 remainder: admin speakers/avatars/push/delivery/sent
notifications, the website's cancel preview and pending-request answers,
and the app's profile year, events attended, organisation place and
door-today."""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from app.core.auth.permissions import AdminRoles
from tests.conftest import auth_header

API = "/api/v1"
NOW = datetime.now(timezone.utc)


async def _admin(make_admin, mint_token, role=AdminRoles.owner):
    return auth_header(await mint_token(await make_admin(email=f"b23-{uuid.uuid4().hex[:8]}@example.com", role=role)))


# ─── Speakers ────────────────────────────────────────────────────────────


async def test_speaker_pronoun_term_talks_and_claimed_email(client, session, make_admin, mint_token, make_user, make_club, make_event):
    from app.api.events.models import EventSpeakers
    from app.api.speakers.models import SpeakerMergeCandidates, SpeakerProfiles

    claimer = await make_user(email=f"claim-{uuid.uuid4().hex[:6]}@example.com")
    a = SpeakerProfiles(slug=f"p-{uuid.uuid4().hex[:6]}", name="Diya M", name_key="diya m", claimed_by_user_id=claimer.id)
    b = SpeakerProfiles(slug=f"p-{uuid.uuid4().hex[:6]}", name="Diya Menon", name_key="diya menon")
    session.add_all([a, b])
    owner, club = await make_club(name="Pronoun Club", email=f"pc-{uuid.uuid4().hex[:6]}@example.com")
    now_event = await make_event(club=club, created_by=owner, name="This Term Talk", event_datetime=NOW + timedelta(hours=2))
    old_event = await make_event(club=club, created_by=owner, name="Old Talk", event_datetime=NOW - timedelta(days=400))
    await session.flush()
    for e in (now_event, old_event):
        session.add(EventSpeakers(event_id=e.id, name="Diya M", speaker_profile_id=a.id))
    session.add(SpeakerMergeCandidates(a_id=min(a.id, b.id), b_id=max(a.id, b.id), reason="similar_name", score=0.9))
    await session.commit()
    h = await _admin(make_admin, mint_token)

    r = await client.patch(f"{API}/admin/speakers/{a.id}", json={"pronoun": "her"}, headers=h)
    assert r.status_code == 200, r.text
    one = (await client.get(f"{API}/admin/speakers/{a.id}", headers=h)).json()
    assert one["pronoun"] == "her" and one["talks_count"] == 2 and one["talks_this_term"] == 1
    assert (await client.patch(f"{API}/admin/speakers/{a.id}", json={"pronoun": "xe"}, headers=h)).status_code == 422
    await client.patch(f"{API}/admin/speakers/{a.id}", json={"pronoun": ""}, headers=h)
    assert (await client.get(f"{API}/admin/speakers/{a.id}", headers=h)).json()["pronoun"] is None

    pairs = (await client.get(f"{API}/admin/speakers/duplicates", headers=h)).json()
    sides = {s["id"]: s for p in pairs for s in (p["a"], p["b"])}
    assert sides[a.id]["claimed_email"] == claimer.email and sides[b.id]["claimed_email"] is None


# ─── Avatars ─────────────────────────────────────────────────────────────


async def test_avatar_list_hidden_usage_and_the_user_routes(client, session, make_admin, make_user, mint_token):
    from app.api.users.models import UserAvatars, UserProfiles

    base = UserAvatars.__table__.c["image"].type.base_path.rstrip("/")
    a, b = (UserAvatars(name=n, image=f"{base}/b23-{n * 30}.png") for n in ("x", "y"))
    session.add_all([a, b])
    await session.flush()
    person = await make_user(email=f"avp-{uuid.uuid4().hex[:6]}@example.com")
    session.add(UserProfiles(user_id=person.id, full_name="P", avatar_id=b.id))
    await session.commit()
    a_id, b_id = a.id, b.id
    content = await _admin(make_admin, mint_token, AdminRoles.content)
    viewer = await _admin(make_admin, mint_token, AdminRoles.viewer)
    user_h = auth_header(await mint_token(person))

    assert (await client.post(f"{API}/user/avatar/reorder", json={"ids": [b_id, a_id]}, headers=content)).json()["ordered"] == 2
    hid = (await client.post(f"{API}/user/avatar/{a_id}/hide", headers=content)).json()
    assert hid["hidden"] is True
    assert (await client.post(f"{API}/user/avatar/{a_id}/unhide", headers=viewer)).status_code == 403

    public = (await client.get(f"{API}/user/avatar/list")).json()
    ids = [x["id"] for x in public]
    assert a_id not in ids and b_id in ids
    mine = next(x for x in public if x["id"] == b_id)
    assert mine["hidden"] is False and mine["sort_order"] == 1 and mine["users_count"] is None and mine["created_at"]
    assert (await client.get(f"{API}/user/avatar/list", params={"include_hidden": "true"}, headers=user_h)).status_code == 403

    from app.api import hot_reads
    from app.api.admin_console import avatars

    hot_reads.forget(avatars.USAGE_KEY)
    hot_reads.forget(avatars.PROFILES_KEY)
    cat = (await client.get(f"{API}/user/avatar/list", params={"include_hidden": "true"}, headers=viewer)).json()
    got = {x["id"]: x for x in cat["items"]}
    assert got[a_id]["hidden"] is True and got[a_id]["sort_order"] == 2 and got[b_id]["users_count"] == 1
    assert cat["people_using"] >= 1 and cat["profiles_total"] >= 1
    assert (await client.post(f"{API}/user/avatar/{a_id}/unhide", headers=content)).json()["hidden"] is False

    from app.api.audit.models import AdminAuditLogs as AdminAuditLog

    actions = set((await session.scalars(select(AdminAuditLog.action).where(AdminAuditLog.entity_type == "avatar"))).all())
    assert {"avatar.reorder", "avatar.hide", "avatar.show"} <= actions


# ─── Push summary and delivery health ────────────────────────────────────


async def test_push_health_and_delivery_captions(client, session, make_admin, make_user, mint_token, make_club):
    from app.api import hot_reads
    from app.api.notifications.models import NotificationSettings
    from app.api.webhooks_out.models import WebhookDeliveries, WebhookEndpoints, WebhookEvents

    hot_reads.forget(("admin-push-reach", "all"))
    hot_reads.forget(("admin-webhook-endpoints",))
    off = await make_user(email=f"off-{uuid.uuid4().hex[:6]}@example.com")
    session.add(NotificationSettings(user_id=off.id, platform=False))
    _, club = await make_club(name="Hook Club", email=f"hk-{uuid.uuid4().hex[:6]}@example.com")
    ep = WebhookEndpoints(club_id=club.id, url="https://hooks.example/x", secret_enc="x",
                          failing_since=NOW - timedelta(hours=3), consecutive_failures=4)
    ok = WebhookEndpoints(club_id=club.id, url="https://hooks.example/ok", secret_enc="x")
    session.add_all([ep, ok])
    await session.flush()
    ev = WebhookEvents(id=f"evt_{uuid.uuid4().hex[:12]}", club_id=club.id, type="registration.created",
                       object_type="registration", object_id="1")
    session.add(ev)
    await session.flush()
    session.add(WebhookDeliveries(event_id=ev.id, endpoint_id=ep.id, club_id=club.id, status="failed", error="Answered 401"))
    await session.commit()
    h = await _admin(make_admin, mint_token)

    push = (await client.get(f"{API}/admin/push", headers=h)).json()
    assert push["checked_at"] and push["turned_off_month"] >= 1 and "devices" in push["reach"]

    d = (await client.get(f"{API}/admin/delivery-health", headers=h)).json()
    assert d["endpoints_total"] >= 2 and "templates_rejected" in d
    item = next(i for i in d["webhooks_failing"]["items"] if i["id"] == str(ep.id))
    assert item["last_error"] == "Answered 401"


# ─── Sent notifications ──────────────────────────────────────────────────


async def test_sent_notifications_search_reported_and_summary(client, session, make_admin, mint_token, make_user, make_club, make_event):
    from app.api import hot_reads  # noqa: F401
    from app.api.notifications.models import NotificationStatus, Notifications
    from app.api.reports.models import ContentReports

    owner, loud = await make_club(name="Loud Robotics", email=f"lr-{uuid.uuid4().hex[:6]}@example.com")
    owner2, calm = await make_club(name="Calm Chess", email=f"cc-{uuid.uuid4().hex[:6]}@example.com")
    e1 = await make_event(club=loud, created_by=owner, name="Bot Night")
    e2 = await make_event(club=calm, created_by=owner2, name="Chess Night")
    people = [await make_user(email=f"np-{i}-{uuid.uuid4().hex[:6]}@example.com") for i in range(4)]
    when = NOW - timedelta(days=1)
    for i, p in enumerate(people):
        session.add(Notifications(user_id=p.id, type="club_announcement", title="Robots tonight", description="Come build",
                                  event_id=e1.id, from_club_id=loud.id, created_at=when,
                                  status=NotificationStatus.read if i < 2 else NotificationStatus.unread))
    for p in people[:2]:
        session.add(Notifications(user_id=p.id, type="club_announcement", title="Openings", description="e4 e5",
                                  event_id=e2.id, from_club_id=calm.id, created_at=when, status=NotificationStatus.unread))
    session.add(Notifications(user_id=people[0].id, type="club_announcement", title="Old", description="older",
                              event_id=e2.id, from_club_id=calm.id, created_at=NOW - timedelta(days=10)))
    session.add(ContentReports(reporter_id=people[3].id, club_id=loud.id, status="open", reason="spam", target_type="club",
                               target_id=str(loud.id)))
    await session.commit()
    h = await _admin(make_admin, mint_token)

    page = (await client.get(f"{API}/admin/notifications", params={"days": 7}, headers=h)).json()
    assert page["total"] == 2
    s = page["summary"]
    assert s["clubs"] == 2 and s["reached"] == 6 and s["limit_per_day"] is None
    assert s["opened_median_pct"] == 25.0  # 50 % and 0 %
    assert s["reached_change_pct"] == 500.0  # 1 in the 7 days before
    q = (await client.get(f"{API}/admin/notifications", params={"days": 7, "q": "robotics"}, headers=h)).json()
    assert [i["club_name"] for i in q["items"]] == ["Loud Robotics"]
    assert (await client.get(f"{API}/admin/notifications", params={"days": 7, "q": "e4"}, headers=h)).json()["total"] == 1
    rep = (await client.get(f"{API}/admin/notifications", params={"days": 7, "reported": "true"}, headers=h)).json()
    assert [i["title"] for i in rep["items"]] == ["Robots tonight"] and rep["summary"]["clubs"] == 1
    later = (await client.get(f"{API}/admin/notifications", params={"days": 7, "offset": 1, "limit": 1}, headers=h)).json()
    assert later["summary"] is None


# ─── Website: cancel preview ─────────────────────────────────────────────


async def test_cancel_preview_carries_the_ticket_label(client, session, make_club, make_event, make_user, make_registration, mint_token):
    owner, club = await make_club(name="Label Club", email=f"lc-{uuid.uuid4().hex[:6]}@example.com")
    event = await make_event(club=club, created_by=owner, event_datetime=NOW + timedelta(days=3))
    guest = await make_user(email=f"lg-{uuid.uuid4().hex[:6]}@example.com")
    reg = await make_registration(event=event, user=guest, full_name="Label Guest")
    reg.ticket_label = "Student"
    await session.commit()
    page = (await client.get(f"{API}/tickets/cancel/mine/{reg.ticket_id}", headers=auth_header(await mint_token(guest)))).json()
    assert page["ticket_label"] == "Student"


# ─── Website: a pending request's answers ────────────────────────────────


async def test_a_pending_request_answers_can_be_changed(client, session, make_club, make_event, make_user, mint_token, monkeypatch):
    from app.api.approvals.models import RegistrationRequests as R
    from app.core.email import email as email_mod

    monkeypatch.setattr(email_mod, "send_email", lambda **kw: None)
    owner, club = await make_club(name="Answers Club", email=f"ac-{uuid.uuid4().hex[:6]}@example.com")
    event = await make_event(
        club=club, created_by=owner, name="Answer Night", event_datetime=NOW + timedelta(days=5), requires_approval=True,
        additional_details=[{"key": "college", "label": "College", "field_type": "text", "required": True}],
    )
    await session.commit()
    body = {"full_name": "Asker Edit", "email": f"edit-{uuid.uuid4().hex[:6]}@example.com", "phone": "9876500001",
            "accepts_approval": True, "additional_details": {"college": "CET"}}
    r = await client.post(f"{API}/events/registration/{event.id}/register", json=body)
    assert r.status_code in (200, 201), r.text
    rid = r.json()["approval"]["id"]
    req = await session.scalar(select(R).where(R.id == uuid.UUID(rid)))
    token = req.token

    view = (await client.get(f"{API}/registration-requests/{token}")).json()
    assert view["answers_url"].endswith(f"/requests/{token}/answers")
    got = (await client.get(f"{API}/registration-requests/{token}/answers")).json()
    assert got["editable"] is True and got["answers"] == {"college": "CET"} and got["questions"]

    bad = await client.put(f"{API}/registration-requests/{token}/answers", json={"answers": {"college": ""}})
    assert bad.status_code in (400, 422)
    ok = await client.put(f"{API}/registration-requests/{token}/answers", json={"answers": {"college": "MEC"}})
    assert ok.status_code == 200 and ok.json()["answers"] == {"college": "MEC"}, ok.text

    # Signed in as the guest who made it: the same, by id; a stranger gets 404.
    guest_h = auth_header(await mint_token(await session.get(type(owner), req.user_id)))
    mine = await client.put(f"{API}/registration-requests/mine/{rid}/answers", json={"answers": {"college": "TKM"}}, headers=guest_h)
    assert mine.status_code == 200 and mine.json()["answers"] == {"college": "TKM"}, mine.text
    stranger = auth_header(await mint_token(await make_user(email=f"st-{uuid.uuid4().hex[:6]}@example.com")))
    assert (await client.get(f"{API}/registration-requests/mine/{rid}/answers", headers=stranger)).status_code == 404

    session.expire_all()
    req = await session.scalar(select(R).where(R.id == uuid.UUID(rid)))
    req.decision = "approve"
    await session.commit()
    closed = await client.put(f"{API}/registration-requests/{token}/answers", json={"answers": {"college": "X"}})
    assert closed.status_code == 409 and closed.json()["errors"]["reason"] == "decided"
    assert (await client.get(f"{API}/registration-requests/{token}")).json()["answers_url"] is None


# ─── App asks ────────────────────────────────────────────────────────────


async def test_profile_year_events_attended_org_place_and_door_today(
    client, session, make_user, mint_token, make_club, make_event, make_registration, make_admin,
):
    from app.api.events.volunteer.models import Volunteer
    from app.api.orgs.models import Organizations, OrgTypes

    person = await make_user(email=f"yr-{uuid.uuid4().hex[:6]}@example.com")
    org = Organizations(name="College of Engineering", type=list(OrgTypes)[0])
    session.add(org)
    owner, club = await make_club(name="Door Club", email=f"dc-{uuid.uuid4().hex[:6]}@example.com")
    past = await make_event(club=club, created_by=owner, name="Past One", event_datetime=NOW - timedelta(days=20))
    today = await make_event(club=club, created_by=owner, name="Today One", event_datetime=NOW + timedelta(minutes=30))
    later = await make_event(club=club, created_by=owner, name="Next Week", event_datetime=NOW + timedelta(days=7))
    await make_registration(event=past, user=person, is_attended=True)
    await session.flush()
    for e in (today, later):
        session.add(Volunteer(email=person.email, event_id=e.id, user_id=person.id, club_id=club.id, is_approved=True))
    await session.commit()
    h = auth_header(await mint_token(person))

    r = await client.post(f"{API}/user/profile/update", data={"full_name": "Year Person", "org_id": str(org.id), "year": "3"}, headers=h)
    assert r.status_code == 200, r.text
    session.expire_all()
    me = (await client.get(f"{API}/user/profile/me", headers=h)).json()
    assert me["profile"]["year"] == 3 and me["events_attended"] == 1

    admin_h = await _admin(make_admin, mint_token, AdminRoles.content)
    assert (await client.patch(f"{API}/orgs/admin/{org.id}/details", json={"lat": 9.9}, headers=admin_h)).status_code == 422
    put = (await client.patch(f"{API}/orgs/admin/{org.id}/details", json={"city": "Kochi", "lat": 9.98, "lng": 76.3}, headers=admin_h)).json()
    assert (put["lat"], put["lng"], put["city"]) == (9.98, 76.3, "Kochi")
    session.expire_all()
    me = (await client.get(f"{API}/user/profile/me", headers=h)).json()
    assert me["profile"]["org"]["lat"] == 9.98 and me["profile"]["org"]["city"] == "Kochi"

    door = (await client.get(f"{API}/events/volunteer/door-today", headers=h)).json()
    assert [i["event_id"] for i in door["items"]] == [today.id] and door["items"][0]["club"]["id"] == club.id
