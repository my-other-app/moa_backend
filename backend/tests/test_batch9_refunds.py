"""Batch 9 (owner, 8-9 Dec): admins refund tickets paid through MyOtherApp's
Razorpay -- owner or finance only, with a reason, audited, and off the club's
next payout (the batch 7 balance, posted at once). A payment on the club's
own Razorpay stays the club's to refund: 403 CLUBS_REFUND for every admin.
Commission is kept on a refund and covers the whole payment, merch included."""
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy import func, select

from app.api.admin_ops import runtime
from app.api.admin_ops.models import PaymentRefunds
from app.api.audit.models import AdminAuditLogs
from app.api.club_balance import service as balance
from app.api.club_balance.models import ClubBalanceEntries
from app.api.payment_gateways.models import ClubPaymentGateways
from app.api.payments import service as payments_service
from app.api.payments.models import PaymentOrders
from app.api.store.models import EventStoreItems, EventStoreOrderLines, EventStoreOrders
from app.api.users.models import AdminRoles
from tests.admin_ops_support import FakeRefunds, captured_payment, role_headers
from tests.club_ops_helpers import acting_as
from tests.conftest import auth_header

API = "/api/v1"


@pytest.fixture
async def paid(session, make_user, make_club, make_event, make_registration):
    """A ₹700 payment on the platform's Razorpay (₹500 ticket + a ₹200 store
    order) for an event that ended 10 days ago, at 10% commission; and a ₹400
    payment on the club's own Razorpay."""
    club_user, club = await make_club(name="Nine Club", email=f"nine-{uuid.uuid4().hex[:6]}@example.com")
    event = await make_event(club=club, created_by=club_user, name="Nine Night", has_fee=True, reg_fee=500.0,
                             event_datetime=datetime.now(timezone.utc) - timedelta(days=10), duration=2.0)
    kw = dict(make_user=make_user, make_event=make_event, make_registration=make_registration, club=club, club_user=club_user)
    _, reg, order, log = await captured_payment(session, amount=700, ticket=500, event=event, **kw)
    order.commission_bps = 1000
    item = EventStoreItems(club_id=club.id, event_id=event.id, name="Tee", price=Decimal("100"), stock=10, sold_count=2)
    session.add(item)
    await session.flush()
    so = EventStoreOrders(event_id=event.id, registration_id=reg.id, user_id=reg.user_id, status="paid", total=Decimal("200"),
                          paid_at=datetime.now(timezone.utc))
    session.add(so)
    await session.flush()
    session.add(EventStoreOrderLines(order_id=so.id, item_id=item.id, item_name="Tee", qty=2, unit_price=Decimal("100"),
                                     line_total=Decimal("200")))
    gateway = ClubPaymentGateways(club_id=club.id, key_id="rzp_test_nine", webhook_secret_enc="x", webhook_token=uuid.uuid4().hex,
                                  status="active")
    session.add(gateway)
    await session.flush()
    _, own_reg, own_order, own = await captured_payment(session, amount=400, event=event, gateway_id=gateway.id, **kw)
    await session.commit()
    return {"club": club, "club_user": club_user, "event": event, "reg": reg, "order": order, "log": log, "own": own}


async def _heads(make_admin, mint_token) -> dict:
    h = await role_headers(make_admin, mint_token)
    for role in (AdminRoles.finance, AdminRoles.content):
        admin = await make_admin(email=f"{role.value}-{uuid.uuid4().hex[:8]}@example.com", role=role)
        h[role.value] = auth_header(await mint_token(admin))
    return h


async def _entries(session, log_id) -> dict:
    rows = (await session.execute(
        select(ClubBalanceEntries.kind, func.sum(ClubBalanceEntries.amount_paise))
        .where(ClubBalanceEntries.payment_log_id == log_id).group_by(ClubBalanceEntries.kind)
    )).all()
    return {k: int(v) for k, v in rows}


async def test_admin_refunds_default_on_and_the_switch_still_turns_them_off(session):
    assert runtime.SPECS["admin_ticket_refunds"].default is True


async def test_finance_refunds_part_of_a_platform_payment_with_a_reason_off_the_next_payout(
    client, session, make_admin, mint_token, paid, monkeypatch,
):
    h = await _heads(make_admin, mint_token)
    fake = FakeRefunds()
    monkeypatch.setattr(payments_service.razorpay_client.payment, "refund", fake)
    log = paid["log"]

    preview = (await client.get(f"{API}/admin/refunds/payments/{log.id}", headers=h["viewer"])).json()["admin_refund"]
    assert preview["allowed"] is True and preview["own_keys"] is False and preview["reason_required"] is True
    assert preview["payout"]["text"] == "Taken from the club's next payout"
    assert preview["payout"]["line"] == "taken_from_next_payout" and preview["payout"]["club_id"] == paid["club"].id

    body = {"kind": "ticket", "amount": "150", "reason": "Started an hour late"}
    for role in ("viewer", "support", "content"):
        r = await client.post(f"{API}/admin/refunds/payments/{log.id}", json=body, headers=h[role])
        assert r.status_code == 403, (role, r.text)
    assert (await client.post(f"{API}/admin/refunds/payments/{log.id}", json={**body, "reason": ""},
                              headers=h["finance"])).status_code == 422
    r = await client.post(f"{API}/admin/refunds/payments/{log.id}", json=body, headers=h["finance"])
    assert r.status_code == 200, r.text
    assert len(fake.calls) == 1 and fake.calls[0][1]["amount"] == 15000

    # On the club's balance at once, not at the next sync.
    got = await _entries(session, log.id)
    assert got["sale"] == 70000 and got["refund"] == -15000
    audit = await session.scalar(select(AdminAuditLogs).where(AdminAuditLogs.action == "payment.refund_part",
                                                              AdminAuditLogs.entity_id == str(log.id)))
    assert audit.details["reason"] == "Started an hour late" and audit.details["amount_paise"] == 15000
    assert audit.details["payout_line"] == "taken_from_next_payout"
    # The sync posts nothing twice.
    before = await session.scalar(select(func.count()).select_from(ClubBalanceEntries).where(ClubBalanceEntries.payment_log_id == log.id))
    await balance.sync(session)
    after = await session.scalar(select(func.count()).select_from(ClubBalanceEntries).where(ClubBalanceEntries.payment_log_id == log.id))
    assert before == after


async def test_the_same_client_ref_refunds_once(client, session, make_admin, mint_token, paid, monkeypatch):
    h = await _heads(make_admin, mint_token)
    fake = FakeRefunds()
    monkeypatch.setattr(payments_service.razorpay_client.payment, "refund", fake)
    log = paid["log"]
    body = {"kind": "ticket", "amount": "50", "reason": "Goodwill", "client_ref": "drawer-7f3a9c21"}
    first = await client.post(f"{API}/admin/refunds/payments/{log.id}", json=body, headers=h["owner"])
    again = await client.post(f"{API}/admin/refunds/payments/{log.id}", json=body, headers=h["owner"])
    assert first.status_code == again.status_code == 200, again.text
    assert len(fake.calls) == 1
    assert again.json()["payment"]["refunded"] == 50.0
    rows = (await session.scalars(select(PaymentRefunds).where(PaymentRefunds.payment_log_id == log.id))).all()
    assert len(rows) == 1 and rows[0].client_ref == "drawer-7f3a9c21" and rows[0].kind == "ticket"


async def test_razorpay_refusing_frees_the_amount_again(client, session, make_admin, mint_token, paid, monkeypatch):
    h = await _heads(make_admin, mint_token)
    monkeypatch.setattr(payments_service.razorpay_client.payment, "refund", FakeRefunds(fail=RuntimeError("down")))
    log = paid["log"]
    r = await client.post(f"{API}/admin/refunds/payments/{log.id}", json={"kind": "rest", "reason": "Cancelled"}, headers=h["owner"])
    assert r.status_code == 502
    assert await session.scalar(select(func.count()).select_from(PaymentRefunds).where(PaymentRefunds.payment_log_id == log.id)) == 0
    detail = (await client.get(f"{API}/admin/refunds/payments/{log.id}", headers=h["viewer"])).json()
    assert detail["payment"]["refundable"] == 700.0


async def test_own_key_payments_stay_the_clubs_on_every_admin_route(client, session, make_admin, mint_token, paid, monkeypatch):
    h = await _heads(make_admin, mint_token)
    fake = FakeRefunds()
    monkeypatch.setattr(payments_service.razorpay_client.payment, "refund", fake)
    own = paid["own"]
    preview = (await client.get(f"{API}/admin/refunds/payments/{own.id}", headers=h["viewer"])).json()["admin_refund"]
    assert preview == {**preview, "allowed": False, "own_keys": True, "refused": "CLUBS_REFUND", "gateway": "club", "payout": None}
    boss = await make_admin(email=f"boss-{uuid.uuid4().hex[:6]}@example.com")
    await session.commit()
    as_club = await acting_as(session, paid["club_user"], boss)
    for r in (
        await client.post(f"{API}/admin/refunds/payments/{own.id}", json={"kind": "rest", "reason": "Guest asked"}, headers=h["owner"]),
        await client.post(f"{API}/payments/logs/{own.id}/refund", json={"reason": "Guest asked"}, headers=h["finance"]),
        await client.post(f"{API}/events/{paid['event'].id}/payments/{own.id}/refund", json={"reason": "Guest asked"}, headers=as_club),
        await client.post(f"{API}/events/{paid['event'].id}/cancel", headers=as_club,
                          json={"reason": "Heavy rain", "expected_registrations": 2, "expected_refund_total": 1100.0}),
    ):
        assert (r.status_code, r.json()["error_code"]) == (403, "CLUBS_REFUND"), r.text
    assert fake.calls == []


async def test_full_refund_needs_a_reason_and_keeps_commission_on_the_whole_payment(
    client, session, make_admin, mint_token, paid, monkeypatch,
):
    """Owner, 8-9 Dec: the commission is not given back on a refund, and it
    is worked out on the whole payment -- the ₹200 of merch too."""
    h = await _heads(make_admin, mint_token)
    fake = FakeRefunds()
    monkeypatch.setattr(payments_service.razorpay_client.payment, "refund", fake)
    log = paid["log"]
    missing = await client.post(f"{API}/payments/logs/{log.id}/refund", headers=h["finance"])
    assert (missing.status_code, missing.json()["error_code"]) == (422, "REASON_REQUIRED")
    assert fake.calls == []
    r = await client.post(f"{API}/payments/logs/{log.id}/refund", json={"reason": "Event moved, guest can't come"}, headers=h["finance"])
    assert r.status_code == 200 and r.json()["payment_status"] == "refunded", r.text

    row = await session.scalar(select(PaymentRefunds).where(PaymentRefunds.payment_log_id == log.id))
    assert row.kind == "rest" and row.amount == Decimal("700") and row.reason == "Event moved, guest can't come"
    got = await _entries(session, log.id)
    fee = balance.estimated_fee(70000)
    cut = balance.commission_of(70000, fee, 1000)  # on all ₹700, the store order's ₹200 included
    assert got == {"sale": 70000, "fee": -fee, "commission": -cut, "refund": -70000}
    assert cut == 6835
    await balance.sync(session)
    assert await _entries(session, log.id) == got  # the sync agrees, nothing twice
    audit = await session.scalar(select(AdminAuditLogs).where(AdminAuditLogs.action == "payment.refund",
                                                              AdminAuditLogs.entity_id == str(log.id)))
    assert audit.details["reason"] == "Event moved, guest can't come"


async def test_an_admin_acting_as_the_club_may_refund_a_platform_payment(client, session, make_admin, mint_token, paid, monkeypatch):
    from app.api.security import service as security
    from app.core.rate_limit import limiter
    from tests.club_ops_helpers import FakeRazorpay

    monkeypatch.setattr(limiter, "enabled", False)

    async def no_lookup(ip):
        return None

    monkeypatch.setattr(security, "lookup_place", no_lookup)
    rz = FakeRazorpay()
    rz.holds(paid["log"])
    monkeypatch.setattr(payments_service, "razorpay_client", rz)
    boss = await make_admin(email=f"boss-{uuid.uuid4().hex[:6]}@example.com")
    await session.commit()
    as_club = await acting_as(session, paid["club_user"], boss)
    r = await client.post(f"{API}/events/{paid['event'].id}/payments/{paid['log'].id}/refund",
                          json={"amount": 10, "reason": "Support refund"}, headers=as_club)
    assert r.status_code == 200, r.text

