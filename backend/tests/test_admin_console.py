"""Admin redesign batch 3 (docs/scale/BATCH3.md): needs-you, health, search, ..."""
from datetime import datetime, timezone

import pytest

from app.api.users.models import AdminRoles
from tests.conftest import auth_header

NOW = datetime.now(timezone.utc)


@pytest.mark.asyncio
async def test_needs_you_counts_each_queue(client, session, make_admin, make_club, make_user, mint_token):
    from app.api.reports.models import ContentReports

    admin = await make_admin(email="ny-admin@example.com", role=AdminRoles.viewer)
    await make_club(name="NY Pending", email="ny-pending@example.com", is_verified=False)
    await make_club(name="NY Live", email="ny-live@example.com")
    reporter = await make_user(email="ny-reporter@example.com")
    session.add(ContentReports(reporter_id=reporter.id, target_type="user", target_id="1", reason="spam"))
    await session.commit()

    r = await client.get("/api/v1/admin/needs-you", headers=auth_header(await mint_token(admin)))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["counts"]["club_applications"] == 1
    assert body["counts"]["flagged_content"] == 1
    assert body["total"] == sum(q["count"] for q in body["queues"])
    clubs = next(q for q in body["queues"] if q["key"] == "club_applications")
    assert clubs["oldest_at"]


@pytest.mark.asyncio
async def test_needs_you_is_for_admins(client, make_user, mint_token):
    user = await make_user(email="ny-nope@example.com")
    r = await client.get("/api/v1/admin/needs-you", headers=auth_header(await mint_token(user)))
    assert r.status_code == 403


@pytest.mark.asyncio
async def test_health_panel_and_jobs_summary(client, make_admin, mint_token):
    admin = await make_admin(email="hl-admin@example.com", role=AdminRoles.support)
    h = auth_header(await mint_token(admin))
    r = await client.get("/api/v1/admin/health", headers=h)
    assert r.status_code == 200, r.text
    body = r.json()
    for part in ("api", "database", "queue", "mail", "whatsapp", "push", "payments", "webhooks"):
        assert body[part]["status"] in ("ok", "warn", "down", "off"), part
    assert body["database"]["status"] in ("ok", "warn")
    assert body["mail"]["last_24h"]["attempted"] == 0 and body["mail"]["last_24h"]["delivered_pct"] is None
    jobs = (await client.get("/api/v1/admin/jobs-summary", headers=h)).json()
    assert {"waiting", "running", "stuck", "failed_today", "queues"} <= set(jobs)


@pytest.mark.asyncio
async def test_jobs_summary_refuses_a_viewer(client, make_admin, mint_token):
    viewer = await make_admin(email="hl-viewer@example.com", role=AdminRoles.viewer)
    r = await client.get("/api/v1/admin/jobs-summary", headers=auth_header(await mint_token(viewer)))
    assert r.status_code == 403


@pytest.mark.asyncio
async def test_search_groups_and_caps(client, session, make_admin, make_club, make_user, make_event, mint_token):
    admin = await make_admin(email="sr-admin@example.com", role=AdminRoles.viewer)
    _, club = await make_club(name="Zephyrine Club", email="sr-club@example.com")
    for i in range(4):
        await make_user(email=f"zephyrine{i}@example.com")
    await make_event(club=club, name="Zephyrine Meetup", created_by=admin)
    await session.commit()
    h = auth_header(await mint_token(admin))

    r = await client.get("/api/v1/admin/search", params={"q": "zephyrine", "per_group": 3}, headers=h)
    assert r.status_code == 200, r.text
    g = r.json()["groups"]
    assert len(g["people"]) == 3
    assert [c["name"] for c in g["clubs"]] == ["Zephyrine Club"]
    assert [e["name"] for e in g["events"]] == ["Zephyrine Meetup"]
    assert g["payments"] == []

    short = (await client.get("/api/v1/admin/search", params={"q": "ze"}, headers=h)).json()
    assert short["short_query"] is True and short["groups"]["clubs"] == []

    only = (await client.get("/api/v1/admin/search", params={"q": "zephyrine", "groups": "clubs"}, headers=h)).json()
    assert set(only["groups"]) == {"clubs"}


@pytest.mark.asyncio
async def test_my_alerts_read_state_is_per_admin(client, session, make_admin, mint_token):
    from app.api.admin_alerts.models import AdminNotifications

    one = await make_admin(email="ma-one@example.com", role=AdminRoles.viewer)
    two = await make_admin(email="ma-two@example.com", role=AdminRoles.support)
    rows = [AdminNotifications(kind="payment_failed" if i % 2 else "club_applied", title=f"A{i}") for i in range(5)]
    session.add_all(rows)
    await session.commit()
    h1, h2 = auth_header(await mint_token(one)), auth_header(await mint_token(two))

    assert (await client.get("/api/v1/admin/my-alerts/unread-count", headers=h1)).json()["unread"] == 5
    first = (await client.get("/api/v1/admin/my-alerts", params={"limit": 2}, headers=h1)).json()
    assert len(first["items"]) == 2 and first["next_before"] == first["items"][-1]["id"]
    rest = (await client.get("/api/v1/admin/my-alerts", params={"limit": 10, "before": first["next_before"]}, headers=h1)).json()
    assert len(rest["items"]) == 3 and rest["next_before"] is None

    r = await client.post(f"/api/v1/admin/my-alerts/{rows[0].id}/read", headers=h1)
    assert r.json()["unread"] == 4
    assert (await client.get("/api/v1/admin/my-alerts/unread-count", headers=h2)).json()["unread"] == 5

    r = await client.post("/api/v1/admin/my-alerts/read-all", params={"kind": "payment_failed"}, headers=h1)
    assert r.json()["unread"] == 2
    r = await client.put("/api/v1/admin/my-alerts/prefs", json={"muted_kinds": ["club_applied"]}, headers=h2)
    assert r.status_code == 200 and r.json()["muted_kinds"] == ["club_applied"]
    assert (await client.get("/api/v1/admin/my-alerts/unread-count", headers=h2)).json()["unread"] == 2
    assert (await client.put("/api/v1/admin/my-alerts/prefs", json={"muted_kinds": ["nope"]}, headers=h2)).status_code == 422

    r = await client.post("/api/v1/admin/my-alerts/read-all", headers=h1)
    assert r.json()["unread"] == 0
    assert all(i["read"] for i in (await client.get("/api/v1/admin/my-alerts", headers=h1)).json()["items"])
    shared = await session.scalar(__import__("sqlalchemy").select(AdminNotifications.read_at).where(AdminNotifications.id == rows[0].id))
    assert shared is None
