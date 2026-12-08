"""Batch 8: payouts deploy OFF, the first run review, recording past manual
payments by reference, switching runs on (audited). Owner, 8 Dec."""
from datetime import timedelta

from sqlalchemy import func, select

from app.api.admin_ops import runtime
from app.api.admin_ops.models import ClubPayouts
from app.api.audit.models import AdminAuditLogs
from app.api.club_balance import service as balance
from tests.admin_ops_support import role_headers
from tests.test_batch7_payouts import API, NOW, shop  # noqa: F401  (the fixture)


async def test_runs_are_off_by_default_and_the_pass_makes_nothing(session, shop):  # noqa: F811
    assert runtime.SPECS["payout_runs"].default is False and balance.runs_on() is False
    assert await balance.run_if_due(session, NOW.replace(hour=3) + timedelta(days=1)) is None
    assert await balance.next_run_at(session, NOW) is None
    await balance.sync(session, NOW)
    assert int(await session.scalar(select(func.count()).select_from(ClubPayouts).where(ClubPayouts.club_id == shop["club"].id))) == 0


async def test_first_run_review_record_past_payment_then_switch_on(client, session, shop, make_admin, mint_token, monkeypatch):  # noqa: F811
    monkeypatch.setattr(runtime, "_state", runtime._State())
    club_id = shop["club"].id
    await balance.sync(session, NOW)
    h = await role_headers(make_admin, mint_token)
    r = await client.get(f"{API}/admin/payouts/first-run?limit=200", headers=h["viewer"])
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["runs_on"] is False
    mine = next(i for i in body["items"] if i["club"]["id"] == club_id)
    owed = 80000 - 1180 - 708
    assert mine["breakdown_paise"]["sale"] == 100000 and mine["would_pay_paise"] == owed
    assert mine["payments_to"] in ("platform", "club")

    # A payment the owner already made by hand: recorded once by its reference.
    rec = {"amount": "500.00", "paid_on": (NOW - timedelta(days=2)).date().isoformat(), "reference": "NEFT-OLD-1"}
    first = await client.post(f"{API}/admin/payouts/clubs/{club_id}", json=rec, headers=h["owner"])
    assert first.status_code == 201, first.text
    again = await client.post(f"{API}/admin/payouts/clubs/{club_id}", json=rec, headers=h["owner"])
    assert again.status_code == 201 and again.json()["id"] == first.json()["id"]
    other = await client.post(f"{API}/admin/payouts/clubs/{club_id}", json={**rec, "amount": "501.00"}, headers=h["owner"])
    assert other.status_code == 409 and other.json()["error_code"] == "PAYOUT_REFERENCE_USED"
    mine = next(i for i in (await client.get(f"{API}/admin/payouts/first-run?limit=200", headers=h["viewer"])).json()["items"]
                if i["club"]["id"] == club_id)
    assert mine["would_pay_paise"] == owed - 50000 and mine["breakdown_paise"]["payout_by_hand"] == -50000

    # On needs the review said done, and only an owner.
    assert (await client.post(f"{API}/admin/payouts/runs", json={"on": True}, headers=h["owner"])).status_code == 422
    assert (await client.post(f"{API}/admin/payouts/runs", json={"on": True, "reviewed": True}, headers=h["support"])).status_code == 403
    on = await client.post(f"{API}/admin/payouts/runs", json={"on": True, "reviewed": True}, headers=h["owner"])
    assert on.status_code == 200 and on.json()["runs_on"] is True and balance.runs_on() is True
    log = await session.scalar(select(AdminAuditLogs).where(AdminAuditLogs.action == "payout.runs_on"))
    assert log is not None and "at_switch" in log.details
    done = await balance.run(session, NOW)
    assert done["payouts"] == 1 and done["amount_paise"] == owed - 50000
