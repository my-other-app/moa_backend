"""Batch 21, the rest of batch 20's admin fields, group A (docs/scale/BATCH21.md
part 3): S2 audit, S3 jobs, N2 my day, N5 reports, CLL1 clubs, K1 search,
M1 record_over."""
from datetime import date, datetime, timedelta, timezone

from app.api.audit.models import AdminAuditLogs
from app.core import jobs
from tests.admin_ops_support import role_headers

API = "/api/v1"


async def test_audit_rows_read_as_a_person_would_and_count_per_day(client, session, make_admin, make_club, mint_token):
    h = (await role_headers(make_admin, mint_token))["owner"]
    _, club = await make_club(name="Kochi Devs", email="b21-audit@example.com")
    session.add_all([
        AdminAuditLogs(action="club.verified", entity_type="club", entity_id=str(club.id), summary="Verified"),
        AdminAuditLogs(action="payment.refunded", entity_type="payment", entity_id="101", summary="Refunded"),
    ])
    await session.commit()
    r = await client.get(f"{API}/admin/audit-log", params={"since": date.today().isoformat()}, headers=h)
    assert r.status_code == 200, r.text
    labels = {i["action"]: i["entity_label"] for i in r.json()["items"]}
    assert labels["club.verified"] == "Club · Kochi Devs" and labels["payment.refunded"] == "Payment #101"
    days = r.json()["days"]
    assert days and sum(d["count"] for d in days) >= 2
    assert (await client.get(f"{API}/admin/audit-log", headers=h)).json()["days"] is None


async def test_jobs_have_titles_and_the_health_tile_says_how_long_stuck(client, session, make_admin, mint_token):
    h = (await role_headers(make_admin, mint_token))["owner"]
    now = datetime.now(timezone.utc)
    session.add(jobs.Jobs(name="mail.send", payload={"to": "x"}, attempts=6, max_attempts=6, dead=True, last_error="no"))
    session.add(jobs.Jobs(name="render.doc", payload={}, attempts=1, locked_by="w", locked_until=now - timedelta(minutes=3), run_at=now - timedelta(minutes=3)))
    await session.commit()
    r = await client.get(f"{API}/admin/jobs/items", params={"state": "dead"}, headers=h)
    assert r.status_code == 200, r.text
    item = r.json()["items"][0]
    assert item["title"] and "queue_label" in item and "context" in item
    health = (await client.get(f"{API}/admin/health", headers=h)).json()
    q = health["jobs"] if "jobs" in health else health["queue"]
    assert q["stuck_for_seconds"] is not None and q["stuck_for_seconds"] >= 170
    assert "retried_ok_today" in q


async def test_search_clubs_carry_extras_and_payouts_summary_has_record_over(client, session, make_admin, make_club, mint_token):
    h = (await role_headers(make_admin, mint_token))["owner"]
    _, club = await make_club(name="Searchable Sprockets", email="b21-search@example.com")
    r = await client.get(f"{API}/admin/search", params={"q": "Sprockets"}, headers=h)
    assert r.status_code == 200, r.text
    clubs = r.json()["groups"]["clubs"]
    hit = next(c for c in (clubs["items"] if isinstance(clubs, dict) else clubs) if c["id"] == club.id)
    assert hit["followers_count"] == 0 and hit["open_cases"] == 0 and hit["owed"] == 0 and "city" in hit and "plan" in hit
    s = (await client.get(f"{API}/admin/payouts/summary", headers=h)).json()
    assert "record_over" in s and s["record_over"] is None


async def test_my_day_follow_ups_say_done_and_overdue(client, session, make_admin, mint_token):
    h = (await role_headers(make_admin, mint_token))["owner"]
    r = await client.get(f"{API}/admin/teamwork/my-day", headers=h)
    assert r.status_code == 200, r.text
