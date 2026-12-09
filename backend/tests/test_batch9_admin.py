"""Batch 9, admin data: the person page (P1), the event page (E2) with its
guest fixes, and an organisation's short name and city (audited)."""
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import select

from app.api.admin_ops.models import PaymentRefunds
from app.api.audit.models import AdminAuditLogs
from app.api.clubs.models import ClubUsersLink
from app.api.orgs.models import Organizations, OrgTypes
from app.api.payments.models import OrderStatus, PaymentStatus
from app.api.ticketing.models import WaitlistEntries
from tests.admin_ops_support import captured_payment, role_headers

API = "/api/v1"


async def test_p1_person_stats_and_row_flags(client, session, make_user, make_club, make_event, make_registration, make_admin, mint_token):
    h = await role_headers(make_admin, mint_token)
    club_user, club = await make_club(name="P1 Club", email=f"p1-{uuid.uuid4().hex[:6]}@example.com")
    now = datetime.now(timezone.utc)
    past = await make_event(club=club, created_by=club_user, name="Past", event_datetime=now - timedelta(days=5), duration=2.0)
    past2 = await make_event(club=club, created_by=club_user, name="Past 2", event_datetime=now - timedelta(days=9), duration=2.0)
    soon = await make_event(club=club, created_by=club_user, name="Soon", event_datetime=now + timedelta(days=3), duration=2.0)
    paid_ev = await make_event(club=club, created_by=club_user, name="Paid", has_fee=True, reg_fee=300.0,
                               event_datetime=now + timedelta(days=4), duration=2.0)
    _, reg, order, log = await captured_payment(session, make_user=make_user, make_event=make_event,
                                                make_registration=make_registration, club=club, club_user=club_user,
                                                amount=300, event=paid_ev)
    person = await session.get(type(club_user), reg.user_id)
    await make_registration(event=past, user=person, is_attended=True)
    await make_registration(event=past2, user=person)
    await make_registration(event=soon, user=person)
    log.status, order.status = PaymentStatus.refunded, OrderStatus.refunded
    session.add(ClubUsersLink(club_id=club.id, user_id=person.id, is_following=True, followed_at=now - timedelta(days=1)))
    await session.commit()

    body = (await client.get(f"{API}/user/admin/{person.id}", headers=h["viewer"])).json()
    st = body["stats"]
    assert (st["events_upcoming"], st["events_past"], st["events_past_attended"]) == (2, 2, 1)
    assert (st["payments_count"], st["payments_refunded"]) == (1, 1)
    assert st["latest_follow"]["name"] == "P1 Club" and st["latest_follow"]["club_id"] == club.id

    rows = (await client.get(f"{API}/user/admin/{person.id}/events?limit=10", headers=h["viewer"])).json()["items"]
    by = {r["event"]["name"]: r for r in rows}
    assert by["Past"]["is_attended"] is True and by["Past 2"]["is_attended"] is False
    assert by["Paid"]["is_refunded"] is True and by["Soon"]["is_refunded"] is False
    assert by["Soon"]["event"]["status"] == "published"


async def test_e2_fields_for_admins_only_and_guest_fixes(client, session, make_user, make_club, make_event, make_registration,
                                                         make_admin, mint_token):
    h = await role_headers(make_admin, mint_token)
    club_user, club = await make_club(name="E2 Club", email=f"e2-{uuid.uuid4().hex[:6]}@example.com")
    club.verified_badge = True
    event = await make_event(club=club, created_by=club_user, name="E2 Night", has_fee=True, reg_fee=100.0)
    kw = dict(make_user=make_user, make_event=make_event, make_registration=make_registration, club=club, club_user=club_user)
    _, reg, _, log = await captured_payment(session, amount=100, event=event, **kw)
    session.add(PaymentRefunds(payment_log_id=log.id, razorpay_payment_id=log.razorpay_payment_id, razorpay_refund_id="rfnd_e2",
                               kind="ticket", registration_id=reg.id, club_id=club.id, amount=Decimal("40"), reason="Late"))
    session.add(Organizations(name="College of Engineering Trivandrum", short_name="CET", type=OrgTypes.college))
    a, b, c, d = [await make_user(email=f"e2-{i}-{uuid.uuid4().hex[:6]}@example.com") for i in range(4)]
    r1 = await make_registration(event=event, user=a, additional_details={"College Name": "cet"})
    r2 = await make_registration(event=event, user=b, additional_details={"College Name": "Nowhere Institute"})
    r3 = await make_registration(event=event, user=c, email="same@example.com")
    r4 = await make_registration(event=event, user=d, email="Same@example.com ")
    r1.email_bounced_at = datetime.now(timezone.utc)
    tt = None
    from app.api.ticketing.models import TicketTypes

    tt = TicketTypes(event_id=event.id, name="General", price=Decimal("100"))
    session.add(tt)
    await session.flush()
    session.add(WaitlistEntries(event_id=event.id, ticket_type_id=tt.id, full_name="W", email="w@example.com", status="waiting"))
    await session.commit()

    info = (await client.get(f"{API}/events/info/{event.id}", headers=h["viewer"])).json()
    assert info["waitlist_count"] == 1 and info["confirmed_count"] is not None
    assert info["refunds"]["count"] == 1 and info["refunds"]["amount_paise"] == 4000 and info["refunds"]["this_week"] == 1
    assert info["payments_to"] == "platform"
    assert info["hosts"][0]["club_id"] == club.id and info["hosts"][0]["role"] == "host" and info["hosts"][0]["verified"] is True
    public = (await client.get(f"{API}/events/info/{event.id}")).json()
    assert public["refunds"] is None and public["hosts"] is None and public["waitlist_count"] is None

    url = f"{API}/events/admin/{event.id}/guest-fixes"
    assert (await client.get(url, headers=h["owner"])).status_code == 200
    fixes = (await client.get(url, headers=h["viewer"])).json()
    kinds = {(i["kind"], i["registration_id"]) for i in fixes["items"]}
    assert ("bounced_email", str(r1.id)) in kinds and ("unknown_college", str(r2.id)) in kinds
    assert ("unknown_college", str(r1.id)) not in kinds  # "cet" is CET's short name
    dup = [i for i in fixes["items"] if i["kind"] == "duplicate"]
    assert {i["registration_id"] for i in dup} == {str(r3.id), str(r4.id)} and all(i["guests"] == 2 for i in dup)
    assert fixes["counts"] == {"bounced_email": 1, "unknown_college": 1, "duplicate": 2} and fixes["total"] == 4
    page = (await client.get(f"{url}?kind=duplicate&limit=1", headers=h["viewer"])).json()
    nxt = (await client.get(f"{url}?kind=duplicate&limit=1&after={page['next']}", headers=h["viewer"])).json()
    assert {page["items"][0]["registration_id"], nxt["items"][0]["registration_id"]} == {str(r3.id), str(r4.id)}
    assert (await client.get(f"{API}/events/admin/999999/guest-fixes", headers=h["viewer"])).status_code == 404


async def test_admins_set_an_orgs_short_name_and_city_audited(client, session, make_admin, mint_token):
    h = await role_headers(make_admin, mint_token)
    org = Organizations(name="Govt Engineering College Barton Hill", type=OrgTypes.college)
    session.add(org)
    await session.commit()
    url = f"{API}/orgs/admin/{org.id}/details"
    assert (await client.patch(url, json={"short_name": "GECB"}, headers=h["viewer"])).status_code == 403
    r = await client.patch(url, json={"short_name": " GECB ", "city": "Thiruvananthapuram"}, headers=h["owner"])
    assert r.status_code == 200, r.text
    assert r.json()["short_name"] == "GECB" and r.json()["city"] == "Thiruvananthapuram" and r.json()["changed"] == ["city", "short_name"]
    log = await session.scalar(select(AdminAuditLogs).where(AdminAuditLogs.action == "org.short_city", AdminAuditLogs.entity_id == str(org.id)))
    assert log.details["short_name"] == {"from": None, "to": "GECB"}
    same = await client.patch(url, json={"short_name": "GECB"}, headers=h["owner"])
    assert same.json()["changed"] == []
    cleared = await client.patch(url, json={"city": ""}, headers=h["owner"])
    assert cleared.json()["city"] is None and cleared.json()["short_name"] == "GECB"
