"""Batch 16: the optional fields the admin redesign reads
(docs/scale/BATCH16.md; shapes from moa_web admin-redesign's e2e fixtures)."""
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from app.api.payments import admin_rows
from tests.admin_ops_support import captured_payment, role_headers
from tests.conftest import auth_header
from tests.support_desk_helpers import (  # noqa: F401 - fixtures
    API,
    desk,
    desk_files,
    outbox,
    pushes,
)

NOW = datetime.now(timezone.utc)
IST = timezone(timedelta(hours=5, minutes=30))


# ─── Support: counts.overdue and the channel filter ──────────────────────


async def test_the_support_list_counts_overdue_cases_and_filters_by_channel(client, session, desk):
    from app.api.support.models import SupportCases

    def case(n, channel, status="open", due=None, tags=None):
        return SupportCases(
            number=90000 + n, subject=f"B16 case {n}", status=status, priority="normal", topic="payments", channel=channel,
            requester_kind="guest", requester_email=f"b16-{n}@example.org", requester_name=f"Guest {n}",
            first_reply_due=due, tags=tags or [], flags=[],
        )

    session.add_all([
        case(1, "email", due=NOW - timedelta(hours=1)),                       # overdue
        case(2, "web", due=NOW - timedelta(minutes=5)),                       # overdue
        case(3, "email", due=NOW + timedelta(hours=1)),                       # not yet
        case(4, "email", due=NOW - timedelta(hours=2), tags=["spam"]),        # spam: left out
        case(5, "app", status="resolved", due=NOW - timedelta(days=1)),        # resolved: not overdue
    ])
    await session.commit()

    r = await client.get(f"{API}/admin/support/cases", params={"tab": "all"}, headers=desk.h["owner"])
    assert r.status_code == 200, r.text
    assert r.json()["counts"]["overdue"] == 2
    rows = {i["number"]: i for i in r.json()["items"]}
    assert rows[90001]["overdue"] is True and rows[90003]["overdue"] is False

    r = await client.get(f"{API}/admin/support/cases", params={"tab": "all", "channel": "email"}, headers=desk.h["owner"])
    assert r.status_code == 200, r.text
    assert sorted(i["number"] for i in r.json()["items"]) == [90001, 90003] and r.json()["total"] == 2
    assert {i["channel"] for i in r.json()["items"]} == {"email"}
    r = await client.get(f"{API}/admin/support/cases", params={"channel": "fax"}, headers=desk.h["owner"])
    assert r.status_code == 422


# ─── Payouts: month figures, cadence, notify ─────────────────────────────


async def test_the_payouts_summary_has_the_months_payouts_fees_and_cadence(client, session, make_club, make_event, make_admin, mint_token):
    from app.api.admin_ops.models import ClubPayouts
    from app.api.club_balance.models import ClubBalanceEntries

    owner, club = await make_club(name="B16 Payout Club", email="b16-payout@example.com")
    real = await make_event(club=club, created_by=owner, name="B16 Real")
    test = await make_event(club=club, created_by=owner, name="B16 Test")
    test.is_test = True
    month_start = NOW.astimezone(IST).replace(day=1, hour=0, minute=0, second=0, microsecond=0)

    def entry(key, event, kind, paise, at):
        return ClubBalanceEntries(entry_key=key, club_id=club.id, event_id=event.id, kind=kind, amount_paise=paise,
                                  source="test", source_id=key, occurred_at=at, not_before=at)

    today = NOW.astimezone(IST).date()
    session.add_all([
        entry("b16f1", real, "fee", -2360, NOW),
        entry("b16f2", real, "fee_adjust", 100, NOW),                     # the real fee came in lower
        entry("b16f3", test, "fee", -9999, NOW),                          # a test event: left out
        entry("b16f4", real, "fee", -5000, month_start - timedelta(days=3)),  # last month
        entry("b16s1", real, "sale", 100000, NOW),
        ClubPayouts(club_id=club.id, amount=500, paid_on=today, reference="UTR-B16-1", status="sent"),
        ClubPayouts(club_id=club.id, amount=300, paid_on=today, reference="UTR-B16-2", status="sent"),
        ClubPayouts(club_id=club.id, amount=200, paid_on=today, reference="UTR-B16-3", status="sent",
                    voided_at=NOW, void_reason="typo"),
    ])
    await session.commit()

    h = await role_headers(make_admin, mint_token)
    s = (await client.get("/api/v1/admin/payouts/summary", headers=h["viewer"])).json()
    assert s["payouts_this_month"] == 2 and s["paid_out_this_month"] == 800
    assert s["fees_this_month"] == 22.6
    assert s["run_cadence"] == "daily"

    r = await client.get("/api/v1/admin/payouts", headers=h["viewer"])
    assert r.status_code == 200, r.text
    # Batch 18: "email" for a club the payout notice can write to (its owner account).
    assert r.json()["items"] and all("notify" in i and i["notify"] == "email" for i in r.json()["items"])


# ─── Badges: created_at, event_name ──────────────────────────────────────


async def test_recent_awards_name_the_event_that_earned_them(client, session, make_club, make_event, make_user, make_admin, mint_token):
    from app.api.badges.models import BadgeDefinitions, BadgeType, UserBadges
    from app.api.badges.service import check_and_award_user_badges, manual_award_badge

    owner, club = await make_club(name="B16 Badge Club", email="b16-badge@example.com")
    ev = await make_event(club=club, created_by=owner, name="B16 Build Day")
    badge = BadgeDefinitions(slug="b16-first", name="B16 First", description="d", emoji="🏅", badge_type=BadgeType.user,
                             trigger_metric="events_registered", threshold=0)
    session.add(badge)
    earner, given = await make_user(email="b16-earner@example.com"), await make_user(email="b16-given@example.com")
    await session.commit()
    await check_and_award_user_badges(session, earner.id, event_id=ev.id)
    award = await session.scalar(select(UserBadges).where(UserBadges.user_id == earner.id, UserBadges.badge_id == badge.id))
    assert award is not None and award.event_id == ev.id
    await manual_award_badge(session, badge.id, given.id, reason="Ran the door", awarded_by=None)
    await session.commit()

    admin = await make_admin(email="b16-badges@example.com")
    r = await client.get(f"/api/v1/badges/admin/{badge.id}/stats", headers=auth_header(await mint_token(admin)))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["badge"]["created_at"]
    names = {a["entity_id"]: a["event_name"] for a in body["recent_awards"]}
    assert names == {earner.id: "B16 Build Day", given.id: None}


# ─── Users: events_attended ──────────────────────────────────────────────


async def test_the_user_list_counts_events_attended(client, session, make_club, make_event, make_user, make_registration, make_admin, mint_token):
    owner, club = await make_club(name="B16 Users Club", email="b16-users@example.com")
    e1, e2, e3 = [await make_event(club=club, created_by=owner, name=f"B16 U{i}") for i in range(3)]
    p = await make_user(email="b16-attender@example.com")
    await make_registration(event=e1, user=p, is_attended=True)
    await make_registration(event=e2, user=p, is_attended=True)
    await make_registration(event=e3, user=p, is_attended=False)
    gone = await make_registration(event=e3, user=await make_user(email="b16-gone@example.com"), is_attended=True)
    gone.is_deleted = True
    await session.commit()

    admin = await make_admin(email="b16-users-admin@example.com")
    r = await client.get("/api/v1/user/admin/list", params={"search": "b16-", "limit": 50}, headers=auth_header(await mint_token(admin)))
    assert r.status_code == 200, r.text
    rows = {i["email"]: i for i in r.json()["items"]}
    assert rows["b16-attender@example.com"]["events_attended"] == 2
    assert rows["b16-gone@example.com"]["events_attended"] == 0


# ─── Admins: total and by_role ───────────────────────────────────────────


async def test_the_admins_list_has_a_total_and_a_count_per_role(client, make_admin, mint_token):
    from app.api.users.models import AdminRoles

    me = await make_admin(email="b16-owner@example.com", role=AdminRoles.owner)
    await make_admin(email="b16-sup1@example.com", role=AdminRoles.support)
    await make_admin(email="b16-sup2@example.com", role=AdminRoles.support)
    await make_admin(email="b16-fin@example.com", role=AdminRoles.finance)
    r = await client.get("/api/v1/admin/admins", headers=auth_header(await mint_token(me)))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["total"] == len(body["items"])
    assert set(body["by_role"]) == {role.value for role in AdminRoles}
    assert sum(body["by_role"].values()) == body["total"]
    assert body["by_role"]["support"] >= 2 and body["by_role"]["finance"] >= 1


# ─── Payments: for_label, club, kind, refund_to, since ───────────────────


async def test_refund_to_names_where_a_refund_goes():
    assert admin_rows.refund_to("upi", {"vpa": "arjun21@okaxis"}) == "UPI · ••21"
    assert admin_rows.refund_to("upi", {}) is None
    assert admin_rows.refund_to("card", {"card": {"last4": "4242", "network": "Visa"}}) == "Card · ••4242"
    assert admin_rows.refund_to("netbanking", {"bank": "HDFC"}) == "Net banking · HDFC"
    assert admin_rows.refund_to("wallet", {"wallet": "paytm"}) == "Wallet · paytm"
    assert admin_rows.refund_to(None, None) is None
    assert admin_rows.kind_of(None, None, 500) == "ticket"
    assert admin_rows.kind_of(0, 300, 300) == "store"
    assert admin_rows.kind_of(200, 300, 500) == "ticket_and_store"


async def test_payment_rows_say_what_they_bought_and_for_whom_and_since_filters(
    client, session, make_club, make_event, make_user, make_registration, make_admin, mint_token,
):
    owner, club = await make_club(name="B16 Pay Club", email="b16-pay@example.com")
    ev = await make_event(club=club, created_by=owner, name="B16 Flutter Forward", has_fee=True, reg_fee=799.0)
    _, _, _, log = await captured_payment(session, make_user=make_user, make_event=make_event, make_registration=make_registration,
                                          club=club, club_user=owner, amount=799, event=ev)
    log.payment_method, log.payment_details = "upi", {"vpa": "arjun21@okaxis"}
    _, _, _, old = await captured_payment(session, make_user=make_user, make_event=make_event, make_registration=make_registration,
                                          club=club, club_user=owner, amount=500, event=ev)
    old.created_at = NOW - timedelta(days=40)
    await session.commit()

    h = auth_header(await mint_token(await make_admin(email="b16-pay-admin@example.com")))
    r = await client.get("/api/v1/payments/admin/list", params={"limit": 50}, headers=h)
    assert r.status_code == 200, r.text
    rows = {i["id"]: i for i in r.json()["items"]}
    row = rows[str(log.id)]
    assert row["for_label"] == "B16 Flutter Forward · ticket" and row["kind"] == "ticket"
    assert row["club"] == {"id": club.id, "name": "B16 Pay Club"}
    assert row["refund_to"] == "UPI · ••21"
    assert rows[str(old.id)]["refund_to"] is None

    since = (NOW - timedelta(days=30)).astimezone(IST).date().isoformat()
    r = await client.get("/api/v1/payments/admin/list", params={"limit": 50, "since": since}, headers=h)
    assert r.status_code == 200, r.text
    ids = {i["id"] for i in r.json()["items"]}
    assert str(log.id) in ids and str(old.id) not in ids
    assert r.json()["total"] == len(ids)
    assert (await client.get("/api/v1/payments/admin/list", params={"since": "not-a-day"}, headers=h)).status_code == 422
