"""Batch 7: club balances and the payout run (owner decision of 8 Dec).

Clubs without their own Razorpay keys sell through the platform's; their
money is held until 7 days after each event ends, then a daily run makes a
due payout an admin marks sent (or failed / returned). Refunds after a
payout come off the next one; a negative balance carries forward. Never
the real Razorpay; no money moves."""
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError

from app.api.admin_ops.models import ClubPayouts, PaymentFees
from app.api.audit.models import AdminAuditLogs
from app.api.club_balance import service as balance
from app.api.club_balance.models import ClubBalanceEntries, ClubBalanceOpen, ClubPayoutItems
from app.api.club_ops.models import SUCCEEDED, ClubRefunds
from app.api.payment_gateways.models import ClubPaymentGateways
from tests.admin_ops_support import captured_payment, role_headers
from tests.conftest import auth_header

API = "/api/v1"
#: Payments are made "now" (created_at); the run looks a few minutes later.
NOW = datetime.now(timezone.utc) + timedelta(minutes=5)


@pytest.fixture(autouse=True)
def runs_on(monkeypatch):
    """Runs default off since batch 8 (first run review); these tests are of runs that are on."""
    from app.api.admin_ops import runtime

    monkeypatch.setitem(runtime._state.values, "payout_runs", True)


@pytest.fixture
async def shop(session, make_user, make_club, make_event, make_registration, mint_token):
    """A club on the platform's Razorpay: an event that ended 10 days before
    NOW (₹500 with its fee read, ₹300) and one that ends tomorrow (₹200), and
    a ₹999 payment on its own Razorpay account (not owed)."""
    club_user, club = await make_club(name="Run Club", email=f"run-{uuid.uuid4().hex[:6]}@example.com")
    kw = dict(make_user=make_user, make_event=make_event, make_registration=make_registration, club=club, club_user=club_user)
    old = await make_event(club=club, created_by=club_user, name="Old Night", has_fee=True, reg_fee=500.0,
                           event_datetime=NOW - timedelta(days=10), duration=3.0)
    soon = await make_event(club=club, created_by=club_user, name="Soon Night", has_fee=True, reg_fee=200.0,
                            event_datetime=NOW + timedelta(days=1), duration=2.0)
    _, _, _, a = await captured_payment(session, amount=500, event=old, **kw)
    session.add(PaymentFees(razorpay_payment_id=a.razorpay_payment_id, fee_paise=1180, tax_paise=180))
    _, reg_b, _, b = await captured_payment(session, amount=300, event=old, **kw)
    _, _, _, c = await captured_payment(session, amount=200, event=soon, **kw)
    gateway = ClubPaymentGateways(club_id=club.id, key_id="rzp_test_own", webhook_secret_enc="x", webhook_token=uuid.uuid4().hex,
                                  status="disconnected")
    session.add(gateway)
    await session.flush()
    await captured_payment(session, amount=999, event=old, gateway_id=gateway.id, **kw)
    await session.commit()
    return {"club": club, "club_user": club_user, "old": old, "soon": soon, "a": a, "b": b, "c": c, "reg_b": reg_b,
            "h": auth_header(await mint_token(club_user))}


async def _sum(session, club_id, **where) -> int:
    q = select(func.coalesce(func.sum(ClubBalanceEntries.amount_paise), 0)).where(ClubBalanceEntries.club_id == club_id)
    for k, v in where.items():
        q = q.where(getattr(ClubBalanceEntries, k) == v)
    return int(await session.scalar(q))


async def test_the_sync_posts_platform_sales_and_fees_once_and_holds_until_seven_days_after(session, shop):
    await balance.sync(session, NOW)
    await balance.sync(session, NOW)  # again: nothing twice
    club_id = shop["club"].id
    assert await _sum(session, club_id, kind="sale") == 100000  # 500 + 300 + 200; the own-account 999 is not here
    # 11.80 read; 2.36% estimated on 300 (7.08) and 200 (4.72).
    assert await _sum(session, club_id, kind="fee") == -(1180 + 708 + 472)
    assert int(await session.scalar(select(func.count()).where(ClubBalanceEntries.club_id == club_id))) == 6
    f = await balance.figures(session, club_id, NOW)
    assert f["available_paise"] == 80000 - 1180 - 708 and f["held_paise"] == 20000 - 472
    assert f["owed_paise"] == 0


async def test_the_run_makes_one_due_payout_a_day_and_an_admin_marks_it_sent(client, session, shop, make_admin, mint_token):
    club_id = shop["club"].id
    await balance.sync(session, NOW)
    first = await balance.run(session, NOW)
    again = await balance.run(session, NOW + timedelta(hours=2))
    assert first["payouts"] == 1 and again["payouts"] == 0
    p = await session.scalar(select(ClubPayouts).where(ClubPayouts.club_id == club_id))
    assert p.status == "due" and p.origin == "run" and balance.paise(p.amount) == 80000 - 1180 - 708
    # The run took the old event's four entries (and its own); the soon one's stay open.
    assert int(await session.scalar(select(func.count()).where(ClubPayoutItems.payout_id == p.id))) == 5
    assert int(await session.scalar(select(func.count()).where(ClubBalanceOpen.club_id == club_id))) == 2
    assert await session.scalar(select(func.count()).where(AdminAuditLogs.action == "payout.run")) >= 1

    h = await role_headers(make_admin, mint_token)
    s = (await client.get(f"{API}/admin/payouts/summary", headers=h["viewer"])).json()
    assert s["owed_paise"] >= balance.paise(p.amount) and s["runs_on"] is True and s["hold_days"] == 7
    assert s["commission"] is None and "next_payout_run_at" in s
    lst = (await client.get(f"{API}/admin/payouts/records?status=due&club_id={club_id}", headers=h["viewer"])).json()
    assert [i["id"] for i in lst["items"]] == [p.id] and lst["counts"]["due"] == 1
    one = (await client.get(f"{API}/admin/payouts/records/{p.id}", headers=h["viewer"])).json()
    assert one["events"][0]["event"]["name"] == "Old Night" and one["events"][0]["sales"] == 2
    assert one["events"][0]["net_paise"] == balance.paise(p.amount) and one["carried_forward"]["total_paise"] == 0

    body = {"reference": "UTR-777"}
    assert (await client.post(f"{API}/admin/payouts/{p.id}/sent", json=body, headers=h["support"])).status_code == 403
    r = await client.post(f"{API}/admin/payouts/{p.id}/sent", json=body, headers=h["owner"])
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "sent" and r.json()["reference"] == "UTR-777"
    assert (await client.post(f"{API}/admin/payouts/{p.id}/sent", json=body, headers=h["owner"])).status_code == 200
    other = await client.post(f"{API}/admin/payouts/{p.id}/sent", json={"reference": "UTR-OTHER"}, headers=h["owner"])
    assert other.status_code == 409 and other.json()["error_code"] == "PAYOUT_ALREADY_SENT"
    f = await balance.figures(session, club_id)
    assert f["owed_paise"] == 0 and f["paid_out_this_month_paise"] == balance.paise(p.amount)


async def test_a_returned_payout_goes_back_on_the_balance_and_the_next_run_pays_it_again(client, session, shop, make_admin, mint_token):
    club_id = shop["club"].id
    await balance.sync(session, NOW)
    await balance.run(session, NOW)
    p = await session.scalar(select(ClubPayouts).where(ClubPayouts.club_id == club_id))
    h = await role_headers(make_admin, mint_token)
    bad = await client.post(f"{API}/admin/payouts/{p.id}/failed", json={"reason": "bank said no", "outcome": "returned"}, headers=h["owner"])
    assert bad.status_code == 409  # a due payout never went: it can fail, not come back
    r = await client.post(f"{API}/admin/payouts/{p.id}/failed", json={"reason": "wrong IFSC"}, headers=h["owner"])
    assert r.status_code == 200 and r.json()["status"] == "failed" and r.json()["failure_reason"] == "wrong IFSC"
    assert (await client.post(f"{API}/admin/payouts/{p.id}/failed", json={"reason": "wrong IFSC"}, headers=h["owner"])).status_code == 200
    assert await _sum(session, club_id, kind="payout_back") == balance.paise(p.amount)
    nxt = await balance.run(session, NOW + timedelta(days=1))
    assert nxt["payouts"] == 1 and nxt["amount_paise"] == balance.paise(p.amount)
    lines = await balance.payout_lines(session, nxt["ids"][0])
    assert lines["carried_forward"]["payouts_back_paise"] == balance.paise(p.amount)


async def test_a_refund_after_the_payout_comes_off_the_next_one_and_a_negative_balance_carries(session, shop, make_event):
    club_id = shop["club"].id
    await balance.sync(session, NOW)
    first = await balance.run(session, NOW)
    paid = first["amount_paise"]
    # The club gives the ₹300 guest everything back, after the payout.
    session.add(ClubRefunds(club_id=club_id, event_id=shop["old"].id, registration_id=shop["reg_b"].id, payment_log_id=shop["b"].id,
                            amount=Decimal("300"), reason="Asked", status=SUCCEEDED, processed_at=NOW + timedelta(hours=1)))
    await session.commit()
    later = NOW + timedelta(days=1)
    await balance.sync(session, later)
    f = await balance.figures(session, club_id, later)
    assert f["available_paise"] == -30000  # taken from the next payout
    assert (await balance.run(session, later))["payouts"] == 0  # nothing positive: carried forward
    # The soon event ends and its hold passes: its ₹200 (less its fee) pays, less the ₹300.
    when = NOW + timedelta(days=10)
    assert (await balance.run(session, when))["payouts"] == 0  # 195.28 - 300 is still below zero
    nxt = await balance.next_payout(session, club_id, when)
    assert nxt is None
    assert paid == 80000 - 1180 - 708


async def test_own_keys_money_is_never_owed_and_entries_cannot_be_changed(session, shop):
    await balance.sync(session, NOW)
    own = await session.scalar(select(func.count()).where(ClubBalanceEntries.amount_paise == 99900))
    assert own == 0
    with pytest.raises(DBAPIError):
        async with session.begin_nested():
            await session.execute(text("UPDATE club_balance_entries SET amount_paise = 1"))


async def test_a_payout_recorded_by_hand_comes_off_the_balance_and_its_void_puts_it_back(client, session, shop, make_admin, mint_token):
    h = await role_headers(make_admin, mint_token)
    club_id = shop["club"].id
    made = (await client.post(f"{API}/admin/payouts/clubs/{club_id}",
                              json={"amount": "100", "paid_on": "2026-12-01", "reference": "UTR-HAND"}, headers=h["owner"])).json()
    assert await _sum(session, club_id, kind="payout") == -10000
    await client.post(f"{API}/admin/payouts/{made['id']}/void", json={"reason": "wrong club"}, headers=h["owner"])
    assert await _sum(session, club_id, kind="payout_back") == 10000
    await balance.sync(session, NOW)  # the sync finds both posted already
    assert await _sum(session, club_id, kind="payout") == -10000


async def test_the_club_sees_its_payouts_and_the_refund_line(client, session, shop):
    await balance.sync(session, NOW)
    await balance.run(session, NOW)
    r = await client.get(f"{API}/clubs/finance/payouts", headers=shop["h"])
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["payments_to"] == "platform" and body["hold_days"] == 7
    assert body["balance"]["owed_paise"] == 80000 - 1180 - 708 and body["balance"]["held_paise"] >= 0
    assert len(body["items"]) == 1 and body["items"][0]["status"] == "due" and "sent_by" not in body["items"][0]
    one = await client.get(f"{API}/clubs/finance/payouts/{body['items'][0]['id']}", headers=shop["h"])
    assert one.status_code == 200 and one.json()["events"][0]["event"]["id"] == shop["old"].id
    # The refund dialog of the event past its hold: taken from the next payout.
    pays = (await client.get(f"{API}/events/{shop['old'].id}/payments", headers=shop["h"])).json()
    assert pays["payout"]["line"] == "taken_from_next_payout" and pays["payout"]["from_next_payout"] is True
    by_gateway = {i["gateway"]: i["from_next_payout"] for i in pays["items"]}
    assert by_gateway == {"platform": True, "club": False}
    soon = (await client.get(f"{API}/events/{shop['soon'].id}/payments", headers=shop["h"])).json()
    assert soon["payout"]["line"] == "comes_off_this_event_payout" and soon["items"][0]["from_next_payout"] is False


async def test_admin_balance_lines_page_by_keyset(client, session, shop, make_admin, mint_token):
    await balance.sync(session, NOW)
    h = await role_headers(make_admin, mint_token)
    url = f"{API}/admin/payouts/clubs/{shop['club'].id}/balance"
    first = (await client.get(f"{url}?limit=4", headers=h["viewer"])).json()
    assert first["payments_to"] == "platform" and len(first["lines"]["items"]) == 4 and first["lines"]["next"]
    rest = (await client.get(f"{url}?limit=4&after={first['lines']['next']}", headers=h["viewer"])).json()
    assert len(rest["lines"]["items"]) == 2 and rest["lines"]["next"] is None
    assert (await client.get(f"{url}?kind=nope", headers=h["viewer"])).status_code == 422
