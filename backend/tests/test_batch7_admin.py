"""Batch 7 (H1): admin Home's week figures, the queues' top reason and job
name, payouts to record, and mail / push today on the health panel."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from app.api import hot_reads
from app.api.admin_console import needs_you
from app.api.users.models import AdminRoles
from tests.conftest import auth_header


async def test_home_today_has_the_week_and_the_money_split_flat(client, session, make_admin, make_user, make_event, make_registration,
                                                                 make_club, mint_token):
    from app.api import admin_overview
    from app.api.subscriptions.models import SubscriptionCharges
    from tests.admin_ops_support import captured_payment

    admin_overview.reset_cache()
    club_user, club = await make_club(name="B7 Home Club", email="b7-home@example.com")
    _, reg, _, log = await captured_payment(session, make_user=make_user, make_event=make_event, make_registration=make_registration,
                                            club=club, club_user=club_user, amount=300)
    reg.attended_on = datetime.now(timezone.utc) - timedelta(days=3)
    session.add(SubscriptionCharges(club_id=club.id, amount_paise=49900, razorpay_payment_id="pay_b7plan", status="captured",
                                    charged_at=datetime.now(timezone.utc)))
    await session.commit()
    h = auth_header(await mint_token(await make_admin(email="b7-home-admin@example.com", role=AdminRoles.owner)))
    today = (await client.get("/api/v1/admin/overview", headers=h)).json()["today"]
    assert today["check_ins_last_week"] >= 1 and today["check_ins"] == 0
    assert today["new_users_week"] >= 2  # the club's account and the payer
    assert Decimal(str(today["collected_tickets"])) == Decimal("300") and Decimal(str(today["collected_plans"])) == Decimal("499")


async def test_needs_you_names_the_top_reason_the_job_and_payouts_to_record(client, session, make_admin, make_user, make_club, mint_token):
    from app.api.admin_ops.models import ClubPayouts
    from app.api.reports.models import ContentReports
    from app.core.jobs import Jobs

    hot_reads.forget(needs_you.KEY)
    reporter = await make_user(email="b7-ny-reporter@example.com")
    for target, reason in (("1", "spam"), ("2", "spam"), ("3", "harassment")):
        session.add(ContentReports(reporter_id=reporter.id, target_type="user", target_id=target, reason=reason))
    session.add(Jobs(name="b7.stuck_job", payload={}, run_at=datetime.now(timezone.utc) - timedelta(hours=1)))
    _, club = await make_club(name="B7 Owed Club", email="b7-owed@example.com")
    session.add(ClubPayouts(club_id=club.id, amount=Decimal("120.50"), status="due", origin="run",
                            run_on=datetime.now(timezone.utc).date()))
    await session.commit()
    admin = await make_admin(email="b7-ny-admin@example.com", role=AdminRoles.viewer)
    body = (await client.get("/api/v1/admin/needs-you", headers=auth_header(await mint_token(admin)))).json()
    queues = {q["key"]: q for q in body["queues"]}
    assert queues["flagged_content"]["top_reason"] == "spam"
    assert queues["jobs_stuck"]["job_name"] == "b7.stuck_job"
    assert queues["payouts_due"]["count"] == 1 and queues["payouts_due"]["oldest_at"]
    assert "top_reason" in queues["refunds_failed"]
    hot_reads.forget(needs_you.KEY)


async def test_health_has_mail_today_and_pushes_sent_today(client, make_admin, mint_token):
    admin = await make_admin(email="b7-hl-admin@example.com", role=AdminRoles.finance)
    body = (await client.get("/api/v1/admin/health", headers=auth_header(await mint_token(admin)))).json()
    assert body["mail"]["today"]["attempted"] == 0 and body["mail"]["today"]["delivered_pct"] is None
    assert body["push"]["sent_today"] == 0 and body["push"]["limit_per_day"] >= 0
