"""Batch 13 (admin D18/G19): "Platform fees" this month and "Disputed money held back"."""
from datetime import datetime, timedelta, timezone

from app.api.admin_ops.models import PaymentDisputes
from app.api.club_balance.models import ClubBalanceEntries
from app.api.club_balance.router import _platform_fees_and_disputes
from app.api.subscriptions.models import SubscriptionCharges
from tests.admin_ops_support import role_headers

NOW = datetime.now(timezone.utc)


def _entry(key, club, event, kind, paise, at):
    return ClubBalanceEntries(entry_key=key, club_id=club.id, event_id=event.id if event else None, kind=kind, amount_paise=paise,
                              source="test", source_id=key, occurred_at=at, not_before=at)


async def test_fees_and_disputes(client, session, make_club, make_event, make_admin, mint_token):
    owner, club = await make_club(name="Fees Club", email="fees-owner@example.com")
    real = await make_event(club=club, created_by=owner, name="Real Night")
    test = await make_event(club=club, created_by=owner, name="Test Night")
    test.is_test = True
    month_start = NOW.astimezone(timezone(timedelta(hours=5, minutes=30))).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    session.add_all([
        _entry("c1", club, real, "commission", -3000, NOW),
        _entry("c2", club, real, "commission", 500, NOW),            # a reversal
        _entry("c3", club, test, "commission", -9999, NOW),          # a test event: left out
        _entry("c4", club, real, "commission", -7777, month_start - timedelta(days=2)),  # last month
        _entry("s1", club, real, "sale", 100000, NOW),
        SubscriptionCharges(club_id=club.id, amount_paise=49900, razorpay_payment_id="pay_b13_a", status="captured", charged_at=NOW),
        SubscriptionCharges(club_id=club.id, amount_paise=20000, razorpay_payment_id="pay_b13_b", status="partially_refunded",
                            refunded_paise=5000, charged_at=NOW),
        SubscriptionCharges(club_id=club.id, amount_paise=99900, razorpay_payment_id="pay_b13_c", status="failed", charged_at=NOW),
        PaymentDisputes(razorpay_dispute_id="disp_b13_1", amount_paise=50000, amount_deducted_paise=50000, status="open"),
        PaymentDisputes(razorpay_dispute_id="disp_b13_2", amount_paise=12000, status="under_review"),
        PaymentDisputes(razorpay_dispute_id="disp_b13_3", amount_paise=80000, status="won"),
    ])
    await session.commit()

    out = await _platform_fees_and_disputes(session)
    f = out["platform_fees"]
    assert f["commission_paise"] == 2500 and f["plans_paise"] == 64900 and f["paise"] == 67400 and f["rupees"] == 674.0
    assert out["disputes_held"] == {"paise": 62000, "rupees": 620.0, "count": 2, "deducted_paise": 50000}

    h = await role_headers(make_admin, mint_token)
    s = (await client.get("/api/v1/admin/payouts/summary", headers=h["viewer"])).json()
    assert s["platform_fees"]["paise"] == 67400 and s["disputes_held"]["count"] == 2
