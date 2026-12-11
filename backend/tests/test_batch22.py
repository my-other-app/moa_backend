"""Batch 22: the admin redesign's last fields (M5, RV1, the coordinator's
additions), the app's Explore counts and the club redesign's asks."""
from __future__ import annotations

import time
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from app.api.admin_ops.models import PaymentDisputes
from app.api.payments.service import handle_razorpay_webhook
from tests.admin_ops_support import captured_payment, role_headers

API = "/api/v1"


def _dispute(name, *, dispute_id, payment_id, status, last4=None):
    payment = {"id": payment_id, "amount": 50000}
    if last4:
        payment["card"] = {"last4": last4, "network": "Visa"}
    return {
        "entity": "event", "event": name, "contains": ["payment", "dispute"],
        "payload": {
            "payment": {"entity": payment},
            "dispute": {"entity": {
                "id": dispute_id, "entity": "dispute", "payment_id": payment_id, "amount": 50000, "currency": "INR",
                "amount_deducted": 0, "reason_code": "fraud", "reason_description": "I didn't authorise this charge",
                "respond_by": int(time.time()) + 5 * 86400, "status": status, "phase": "chargeback",
                "created_at": int(time.time()),
            }},
        },
    }


# ─── 1. M5 disputes ──────────────────────────────────────────────────────


async def test_disputes_views_counts_and_the_readers_facts(client, session, make_admin, mint_token, make_user, make_club,
                                                            make_event, make_registration):
    club_user, club = await make_club(name="Dispute Views Club", email=f"dv-{uuid.uuid4().hex[:6]}@example.com")
    logs = []
    for _ in range(3):
        _, _, _, log = await captured_payment(session, make_user=make_user, make_event=make_event,
                                              make_registration=make_registration, club=club, club_user=club_user)
        logs.append(log)
    first = _dispute("payment.dispute.created", dispute_id="disp_v1", payment_id=logs[0].razorpay_payment_id,
                     status="open", last4="4410")
    first["payload"]["dispute"]["entity"]["created_at"] = int(time.time()) - 86400
    await handle_razorpay_webhook(session, first, event_id="evt_v1", signature="sig")
    await handle_razorpay_webhook(session, _dispute("payment.dispute.created", dispute_id="disp_v2",
                                                    payment_id=logs[1].razorpay_payment_id, status="open"),
                                  event_id="evt_v2", signature="sig")
    await handle_razorpay_webhook(session, _dispute("payment.dispute.under_review", dispute_id="disp_v2",
                                                    payment_id=logs[1].razorpay_payment_id, status="under_review"),
                                  event_id="evt_v3", signature="sig")
    await handle_razorpay_webhook(session, _dispute("payment.dispute.created", dispute_id="disp_v3",
                                                    payment_id=logs[2].razorpay_payment_id, status="open"),
                                  event_id="evt_v4", signature="sig")
    await handle_razorpay_webhook(session, _dispute("payment.dispute.closed", dispute_id="disp_v3",
                                                    payment_id=logs[2].razorpay_payment_id, status="closed"),
                                  event_id="evt_v5", signature="sig")

    h = await role_headers(make_admin, mint_token)
    answer = (await client.get(f"{API}/admin/disputes", params={"status": "open", "state": "answer"}, headers=h["viewer"])).json()
    assert answer["counts"] == {"answer": 1, "waiting": 1, "won": 0, "lost": 1}
    assert [i["razorpay_dispute_id"] for i in answer["items"]] == ["disp_v1"] and answer["total"] == 1
    item = answer["items"][0]
    assert item["state"] == "answer" and item["payer_says"] == "I didn't authorise this charge"
    assert item["card_last4"] == "4410" and item["card_owner"]["role"] == "guest" and item["card_owner"]["name"]
    assert item["charged_at"] is not None and item["earlier_disputes"] == 0
    assert item["club"]["plan_name"] == "Free" and item["club"]["plan_since"] is None
    assert item["plan_name"] is None and item["charge_for"] is None

    waiting = (await client.get(f"{API}/admin/disputes", params={"state": "waiting"}, headers=h["viewer"])).json()
    assert [i["razorpay_dispute_id"] for i in waiting["items"]] == ["disp_v2"]
    assert waiting["items"][0]["earlier_disputes"] == 1 and waiting["items"][0]["card_last4"] is None
    lost = (await client.get(f"{API}/admin/disputes", params={"state": "lost"}, headers=h["viewer"])).json()
    assert [i["state"] for i in lost["items"]] == ["lost"]
    assert (await client.get(f"{API}/admin/disputes", params={"state": "nope"}, headers=h["viewer"])).status_code == 422
    row = await session.scalar(select(PaymentDisputes).where(PaymentDisputes.razorpay_dispute_id == "disp_v1"))
    one = (await client.get(f"{API}/admin/disputes/{row.id}", headers=h["viewer"])).json()
    assert one["card_last4"] == "4410" and one["state"] == "answer"


async def test_a_subscription_dispute_names_the_plan_month_and_owner(session, make_club):
    from app.api.admin_ops import disputes
    from app.api.subscriptions.models import Plans, SubscriptionCharges

    owner, club = await make_club(name="Sub Dispute Club", email=f"sd-{uuid.uuid4().hex[:6]}@example.com")
    plan = Plans(key=f"pro{uuid.uuid4().hex[:4]}", name="Pro", price_monthly_paise=149900, price_yearly_paise=1499000)
    session.add(plan)
    await session.flush()
    charge = SubscriptionCharges(club_id=club.id, plan_id=plan.id, cycle="monthly", amount_paise=149900,
                                 razorpay_payment_id="pay_sub_d1",
                                 charged_at=datetime(2026, 12, 5, 4, 30, tzinfo=timezone.utc))
    session.add(charge)
    await session.commit()
    row = PaymentDisputes(razorpay_dispute_id="disp_sub1", razorpay_payment_id="pay_sub_d1", subscription_charge_id=charge.id,
                          club_id=club.id, status="open", notes=[], opened_at=datetime.now(timezone.utc))
    session.add(row)
    await session.commit()
    extra = await disputes._extras(session, [row])
    mine = extra["rows"][row.id]
    assert mine["plan_name"] == "Pro" and mine["charge_for"] == "December"
    assert mine["card_owner"] == {"name": owner.full_name, "role": "club owner"}
    assert disputes._charge_for(datetime(2026, 12, 5, tzinfo=timezone.utc), "yearly") == "the year from Dec 2026"


# ─── 2. RV1 revenue ──────────────────────────────────────────────────────


async def test_the_ledger_mrr_at_a_moment(session, make_club):
    from app.api.message_quota.models import MessageCreditPurchases
    from app.api.subscriptions import revenue
    from app.api.subscriptions.models import SubscriptionCharges

    _, club = await make_club(name="Ledger MRR Club", email=f"lm-{uuid.uuid4().hex[:6]}@example.com")
    at = datetime(2026, 11, 30, 18, 29, tzinfo=timezone.utc)
    for rid, pid, cycle, amount, refunded, status, ago in (
        ("sub_m", "p1", "monthly", 1000, 0, "captured", 40),     # older payment of sub_m: not counted
        ("sub_m", "p2", "monthly", 1000, 0, "captured", 10),     # its latest: 1000
        ("sub_y", "p3", "yearly", 12000, 0, "captured", 200),    # a twelfth: 1000
        ("sub_r", "p4", "monthly", 900, 400, "partially_refunded", 5),  # kept: 500
        ("sub_f", "p5", "monthly", 7000, 0, "failed", 3),        # never
        ("sub_o", "p6", "monthly", 3000, 0, "captured", 50),     # lapsed: not counted
    ):
        session.add(SubscriptionCharges(club_id=club.id, cycle=cycle, amount_paise=amount, refunded_paise=refunded,
                                        status=status, razorpay_payment_id=f"pay_lm_{pid}", razorpay_subscription_id=rid,
                                        charged_at=at - timedelta(days=ago)))
    session.add(MessageCreditPurchases(club_id=club.id, channel="email", quantity=1000, amount_paise=50000,
                                       refunded_paise=10000, status="paid", razorpay_order_id="order_lm_pack",
                                       paid_at=datetime(2026, 11, 3, tzinfo=timezone.utc)))
    await session.commit()
    assert await revenue.ledger_mrr_at(session, at) == 2500
    assert await revenue.ledger_mrr_at(session, at - timedelta(days=400)) == 0
    series = {row["month"]: row for row in await revenue.series(session, 3, datetime(2026, 12, 1, tzinfo=timezone.utc))}
    assert series["2026-11"]["credits_paise"] == 40000 and series["2026-12"]["credits_paise"] == 0
