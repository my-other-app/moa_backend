"""People list (PL1): joined-since filter (h) and every view's count in one call (i, D17)."""
from datetime import datetime, timedelta, timezone

import pytest

from app.api.users.models import UserTypes
from tests.conftest import auth_header

NOW = datetime.now(timezone.utc)


@pytest.mark.asyncio
async def test_joined_since_and_the_counts(client, session, make_admin, make_user, make_club, mint_token):
    from app.api import hot_reads

    hot_reads.forget(("admin-user-counts",))
    admin = await make_admin(email="pc-admin@example.com")
    old = await make_user(email="pc-old@example.com")
    old.created_at = NOW - timedelta(days=30)
    gone = await make_user(email="pc-suspended@example.com")
    gone.is_active = False
    await make_user(email="pc-guest@example.com", user_type=UserTypes.guest)
    await make_club(name="PC Club", email="pc-club@example.com")
    await session.commit()
    h = auth_header(await mint_token(admin))

    since = (NOW - timedelta(days=7)).isoformat()
    rows = (await client.get("/api/v1/user/admin/list", params={"joined_since": since, "limit": 50}, headers=h)).json()
    emails = {r["email"] for r in rows["items"]}
    assert "pc-old@example.com" not in emails and "pc-suspended@example.com" in emails

    counts = (await client.get("/api/v1/user/admin/counts", headers=h)).json()
    everyone = (await client.get("/api/v1/user/admin/list", params={"limit": 1}, headers=h)).json()["total"]
    assert counts["all"] == everyone
    assert counts["suspended"] == 1 and counts["admins"] == 1 and counts["clubs"] == 1 and counts["guests"] == 1
    assert counts["joined_this_week"] == counts["all"] - 1
    assert {"joined_since", "generated_at", "app_users"} <= set(counts)

    hot_reads.forget(("admin-user-counts",))


@pytest.mark.asyncio
async def test_counts_are_for_admins(client, make_user, mint_token):
    app_user = await make_user(email="pc-nope@example.com")
    response = await client.get("/api/v1/user/admin/counts", headers=auth_header(await mint_token(app_user)))
    assert response.status_code == 403
