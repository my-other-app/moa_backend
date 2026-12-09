"""Batch 10 item 3 (owner): the club sees the reason an admin gave when
refunding its guest's ticket, on the event's payments list, as a refund row
with source "admin" (never the admin's own name), counted in every sum."""
from sqlalchemy import select

from app.api.admin_ops.models import PaymentRefunds
from app.api.payments import service as payments_service
from tests.admin_ops_support import FakeRefunds
from tests.conftest import auth_header
from tests.test_batch9_refunds import API, _heads, paid  # noqa: F401  (the fixture)


async def test_the_club_sees_an_admins_part_refund_with_its_reason(client, session, make_admin, mint_token, paid, monkeypatch):  # noqa: F811
    h = await _heads(make_admin, mint_token)
    monkeypatch.setattr(payments_service.razorpay_client.payment, "refund", FakeRefunds())
    log = paid["log"]
    r = await client.post(f"{API}/admin/refunds/payments/{log.id}",
                          json={"kind": "ticket", "amount": "150", "reason": "Started an hour late"}, headers=h["finance"])
    assert r.status_code == 200, r.text

    club_h = auth_header(await mint_token(paid["club_user"]))
    body = (await client.get(f"{API}/events/{paid['event'].id}/payments", headers=club_h)).json()
    row = next(p for p in body["items"] if p["id"] == str(log.id))
    admin = [x for x in row["refunds"] if x["source"] == "admin"]
    assert len(admin) == 1, row
    assert admin[0]["reason"] == "Started an hour late" and admin[0]["amount"] == 150.0
    assert admin[0]["status"] == "succeeded" and admin[0]["by"] == "MyOtherApp support"
    # Counted: refunded, what is left, the status and the totals.
    assert row["refunded"] == 150.0 and row["refundable"] == 550.0 and row["status"] == "partially_refunded"
    assert body["totals"]["refunded"] == 150.0
    # On the Refunded tab.
    tab = (await client.get(f"{API}/events/{paid['event'].id}/payments?status=refunded", headers=club_h)).json()
    assert str(log.id) in {p["id"] for p in tab["items"]}

    # The club can no longer ask for more than is left after the admin's part.
    too_much = await client.post(f"{API}/events/{paid['event'].id}/payments/{log.id}/refund",
                                 json={"amount": 600, "reason": "All of it please"}, headers=club_h)
    assert too_much.status_code == 422 and too_much.json()["error_code"] == "AMOUNT_TOO_HIGH", too_much.text


async def test_a_refund_still_being_asked_reads_pending_and_a_dead_one_is_left_out(client, session, make_admin, mint_token, paid):  # noqa: F811
    from datetime import datetime, timedelta, timezone

    from app.api.club_ops.refunds import refunds_of

    log = paid["log"]
    now = datetime.now(timezone.utc)
    session.add(PaymentRefunds(payment_log_id=log.id, razorpay_payment_id=log.razorpay_payment_id, kind="asking",
                               amount=50, reason="In flight", created_at=now))
    session.add(PaymentRefunds(payment_log_id=log.id, razorpay_payment_id=log.razorpay_payment_id, kind="asking",
                               amount=60, reason="Dead worker", created_at=now - timedelta(minutes=30)))
    await session.commit()
    rows = (await refunds_of(session, [log.id]))[log.id]
    assert [(r.reason, r.status, r.source) for r in rows] == [("In flight", "pending", "admin")]
    left = await session.scalar(select(PaymentRefunds.id).where(PaymentRefunds.reason == "Dead worker"))
    assert left is not None


async def test_a_self_cancel_refund_no_longer_breaks_the_list(session):
    """Batch 4 wrote source "self_cancel", which the list's model refused (a 500 on the payments page)."""
    import uuid

    from app.api.club_ops.schemas import RefundOut

    for source in ("club", "cancellation", "self_cancel", "admin"):
        assert RefundOut(id=uuid.uuid4(), amount=1.0, reason="x", status="succeeded", source=source).source == source
