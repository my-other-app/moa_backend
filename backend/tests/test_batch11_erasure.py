"""Batch 11 item 1 (owner, 10 Dec): on account deletion, the person's
registrations, requests, places in line, guest records, payments' payer
details and the rest are anonymised; counts, amounts, check-ins and Razorpay
ids stay. Idempotent and audited, and an admin can run it on a DPDP request
(POST /admin/users/{id}/erase)."""
import secrets
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import select, text

from app.api.approvals.models import RegistrationRequests
from app.api.audit.models import AdminAuditLogs
from app.api.events.models import EventRegistrationsLink
from app.api.payments.models import PaymentLogs, PaymentOrders, PaymentStatus, RazorpayWebhookLogs
from app.api.ticketing.models import TicketTypes, WaitlistEntries
from app.api.users.models import UserTypes, Users
from tests.conftest import auth_header

API = "/api/v1"
FORM = [
    {"key": "year", "label": "Year", "field_type": "select", "required": True, "options": ["1st", "2nd", "3rd"]},
    {"key": "college", "label": "College", "field_type": "text", "required": True},
    {"key": "linkedin", "label": "LinkedIn", "field_type": "url", "required": False},
]


async def _setup(session, make_club, make_event, make_user, *, email):
    owner, club = await make_club(name=f"Er {email}", email=f"club-{email}")
    event = await make_event(club=club, created_by=owner, name=f"Er {email}", additional_details=FORM,
                             event_datetime=datetime.now(timezone.utc) + timedelta(days=3))
    me = await make_user(email=email)
    me.email_verified_at = datetime.now(timezone.utc)
    return owner, club, event, me


async def _paid_registration(session, event, user, *, name="Asha Rao", attended=True):
    reg = EventRegistrationsLink(
        event_id=event.id, user_id=user.id, full_name=name, email=user.email, phone="9876543210",
        ticket_id="T" + secrets.token_hex(6), admission_no="ADM" + secrets.token_hex(3),
        additional_details={"year": "2nd", "college": "Asha's College", "linkedin": "https://linkedin.com/in/asha"},
        is_attended=attended, is_paid=True, paid_amount=Decimal("500"), actual_amount=Decimal("500"),
    )
    session.add(reg)
    await session.flush()
    order = PaymentOrders(receipt="r" + secrets.token_hex(4), razorpay_order_id="order_" + secrets.token_hex(6),
                          amount=Decimal("500"), user_id=user.id, source="event_registration",
                          payload={"event_id": event.id, "event_registration_id": str(reg.id)})
    session.add(order)
    await session.flush()
    pid = "pay_" + secrets.token_hex(6)
    log = PaymentLogs(order_id=order.id, razorpay_payment_id=pid, status=PaymentStatus.captured, amount=Decimal("500"),
                      payment_method="upi", payment_details={"vpa": "asha@okaxis", "rrn": "123"})
    hook = RazorpayWebhookLogs(event_id="evt_" + secrets.token_hex(6), entity="event", event="payment.captured", signature="s",
                               payload={"payload": {"payment": {"entity": {"id": pid, "amount": 50000, "email": user.email,
                                                                           "contact": "+919876543210", "vpa": "asha@okaxis"}}}})
    session.add_all([log, hook])
    await session.flush()
    return reg, log, hook


async def test_self_deletion_anonymises_everything_that_names_them(client, session, make_club, make_event, make_user, mint_token):
    _, _, event, me = await _setup(session, make_club, make_event, make_user, email="b11-er-self@example.com")
    reg, log, hook = await _paid_registration(session, event, me)
    # A guest record under the same address (a merge archive), with its own registration.
    guest = Users(full_name="Asha Guest", username="g" + secrets.token_hex(4), email="B11-ER-SELF@example.com ",
                  user_type=UserTypes.guest, phone="9876500000")
    session.add(guest)
    await session.flush()
    guest.soft_delete()
    other_event = event
    greg = EventRegistrationsLink(event_id=other_event.id, user_id=guest.id, full_name="Asha Guest", email=guest.email,
                                  ticket_id="G" + secrets.token_hex(6), is_deleted=True)
    tt = TicketTypes(event_id=event.id, name="General", price=Decimal("100"))
    session.add_all([greg, tt])
    await session.flush()
    request = RegistrationRequests(event_id=event.id, user_id=me.id, full_name="Asha Rao", email=me.email, phone="98765",
                                   token=secrets.token_hex(16), team_note="Asha from CS", answers={"year": "3rd", "college": "X"})
    line = WaitlistEntries(event_id=event.id, ticket_type_id=tt.id, user_id=me.id, full_name="Asha Rao", email=me.email,
                           phone="98765", status="waiting")
    session.add_all([request, line])
    await session.commit()
    ids = (reg.id, greg.id, request.id, line.id, log.id, hook.id, guest.id)
    me_id = me.id

    r = await client.delete(f"{API}/user/delete", headers=auth_header(await mint_token(me)))
    assert r.status_code == 200, r.text

    session.expire_all()
    reg = await session.scalar(select(EventRegistrationsLink).where(EventRegistrationsLink.id == ids[0]).execution_options(include_deleted=True))
    assert (reg.full_name, reg.email, reg.phone, reg.admission_no) == ("Deleted user", "deleted@deleted.invalid", None, None)
    # Only the choice answer stays; the counts and money facts stay.
    assert reg.additional_details == {"year": "2nd"}
    assert reg.is_attended is True and reg.paid_amount == Decimal("500") and reg.ticket_id
    greg = await session.scalar(select(EventRegistrationsLink).where(EventRegistrationsLink.id == ids[1]).execution_options(include_deleted=True))
    assert greg.full_name == "Deleted user"
    request = await session.scalar(select(RegistrationRequests).where(RegistrationRequests.id == ids[2]))
    assert (request.full_name, request.phone, request.team_note, request.answers) == ("Deleted user", None, None, {"year": "3rd"})
    line = await session.scalar(select(WaitlistEntries).where(WaitlistEntries.id == ids[3]))
    assert (line.full_name, line.email, line.phone, line.status) == ("Deleted user", "deleted@deleted.invalid", None, "left")
    log = await session.scalar(select(PaymentLogs).where(PaymentLogs.id == ids[4]).execution_options(include_deleted=True))
    assert log.payment_details == {"rrn": "123"} and log.razorpay_payment_id.startswith("pay_") and log.amount == Decimal("500")
    hook = await session.scalar(select(RazorpayWebhookLogs).where(RazorpayWebhookLogs.id == ids[5]).execution_options(include_deleted=True))
    entity = hook.payload["payload"]["payment"]["entity"]
    assert entity == {"id": entity["id"], "amount": 50000}
    guest = await session.scalar(select(Users).where(Users.id == ids[6]).execution_options(include_deleted=True))
    assert guest.full_name == "Deleted user" and guest.email.endswith("@deleted.invalid") and guest.phone is None

    entry = await session.scalar(select(AdminAuditLogs).where(AdminAuditLogs.action == "user.anonymised", AdminAuditLogs.entity_id == str(me_id)))
    assert entry is not None and entry.actor_id is None and entry.details["by"] == "self"
    assert entry.details["changed"]["registrations"] == 2 and entry.details["guests"] == [ids[6]]
    # Nothing in the entry names them.
    assert "asha" not in str(entry.details).lower() and "b11-er-self" not in str(entry.details).lower()


async def test_the_admin_erases_on_a_dpdp_request_once(client, session, make_club, make_event, make_user, make_admin, mint_token):
    _, _, event, person = await _setup(session, make_club, make_event, make_user, email="b11-er-admin@example.com")
    reg, _, _ = await _paid_registration(session, event, person, name="Ravi K")
    admin = await make_admin(email="b11-er-owner@example.com")
    await session.commit()
    h = auth_header(await mint_token(admin))
    person_id, reg_id, admin_id = person.id, reg.id, admin.id

    assert (await client.post(f"{API}/admin/users/{person_id}/erase", json={}, headers=h)).status_code == 422
    r = await client.post(f"{API}/admin/users/{person_id}/erase", json={"reason": "DPDP-2026-014"}, headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["already"] is False and r.json()["changed"]["registrations"] == 1
    session.expire_all()
    person = await session.scalar(select(Users).where(Users.id == person_id).execution_options(include_deleted=True))
    assert person.is_deleted and person.full_name == "Deleted user"
    reg = await session.scalar(select(EventRegistrationsLink).where(EventRegistrationsLink.id == reg_id).execution_options(include_deleted=True))
    assert reg.full_name == "Deleted user" and reg.is_deleted

    # Again: nothing left to change, and audited again.
    r = await client.post(f"{API}/admin/users/{person_id}/erase", json={"reason": "DPDP-2026-014 retry"}, headers=h)
    assert r.status_code == 200 and r.json()["already"] is True and r.json()["changed"] == {}, r.text
    entries = (await session.scalars(select(AdminAuditLogs).where(
        AdminAuditLogs.action == "user.anonymised", AdminAuditLogs.entity_id == str(person_id)))).all()
    assert len(entries) == 2 and {e.actor_id for e in entries} == {admin_id}
    assert entries[0].details["reason"].startswith("DPDP-2026-014")


async def test_an_account_deleted_before_batch_11_has_its_leftovers_anonymised(client, session, make_club, make_event, make_user, make_admin, mint_token):
    _, _, event, person = await _setup(session, make_club, make_event, make_user, email="b11-er-old@example.com")
    reg, _, _ = await _paid_registration(session, event, person, name="Old Name")
    # As an admin's deletion (or an older self-deletion) left it.
    person.soft_delete()
    reg.soft_delete()
    admin = await make_admin(email="b11-er-owner2@example.com")
    await session.commit()
    person_id, reg_id = person.id, reg.id

    r = await client.post(f"{API}/admin/users/{person_id}/erase", json={"reason": "DPDP-old"}, headers=auth_header(await mint_token(admin)))
    assert r.status_code == 200, r.text
    assert r.json()["changed"]["account"] == 1 and r.json()["changed"]["registrations"] == 1
    session.expire_all()
    person = await session.scalar(select(Users).where(Users.id == person_id).execution_options(include_deleted=True))
    assert person.full_name == "Deleted user" and person.email.endswith("@deleted.invalid")
    reg = await session.scalar(select(EventRegistrationsLink).where(EventRegistrationsLink.id == reg_id).execution_options(include_deleted=True))
    assert (reg.full_name, reg.phone) == ("Deleted user", None)


async def test_refusals(client, session, make_club, make_user, make_admin, mint_token):
    from app.api.users.models import AdminRoles

    owner = await make_admin(email="b11-er-owner3@example.com")
    other_admin = await make_admin(email="b11-er-other-admin@example.com")
    support = await make_admin(email="b11-er-support@example.com", role=AdminRoles.support)
    club_user, _ = await make_club(name="Er Club", email="b11-er-club@example.com")
    person = await make_user(email="b11-er-p@example.com")
    await session.commit()
    h = auth_header(await mint_token(owner))
    body = {"reason": "DPDP-x"}

    r = await client.post(f"{API}/admin/users/{other_admin.id}/erase", json=body, headers=h)
    assert r.status_code == 409 and r.json()["error_code"] == "ADMIN_MUST_BE_REMOVED_FIRST", r.text
    r = await client.post(f"{API}/admin/users/{club_user.id}/erase", json=body, headers=h)
    assert r.status_code == 409 and r.json()["error_code"] == "CLUB_ACCOUNT", r.text
    assert (await client.post(f"{API}/admin/users/999999999/erase", json=body, headers=h)).status_code == 404
    # Only an owner (destroy).
    r = await client.post(f"{API}/admin/users/{person.id}/erase", json=body, headers=auth_header(await mint_token(support)))
    assert r.status_code == 403, r.text
    # An app user can't call it.
    r = await client.post(f"{API}/admin/users/{person.id}/erase", json=body, headers=auth_header(await mint_token(person)))
    assert r.status_code in (401, 403), r.text
    assert (await session.execute(text("select count(*) from admin_audit_logs where action = 'user.anonymised'"))).scalar() == 0
