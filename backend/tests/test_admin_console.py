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
