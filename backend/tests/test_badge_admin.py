"""Tests for the badge admin endpoints.

Badges was the most complete admin module -- create, update, recipients,
stats, manual award and revoke all existed. Two things were wrong:

- There was no way to delete a badge definition, only to edit it.
- /recipients and /stats fetched the badge with session.get and passed the
  result straight to BadgeDefinitionResponse.model_validate, so a badge id
  that did not exist produced a ValidationError and a 500 rather than a 404.
"""

import pytest

from tests.conftest import auth_header


@pytest.fixture
async def badge(session):
    from app.api.badges.models import BadgeDefinitions, BadgeType

    row = BadgeDefinitions(
        slug="test-badge",
        name="Test Badge",
        description="Awarded in tests",
        emoji="🏅",
        badge_type=BadgeType.user,
        trigger_metric="events_attended",
        threshold=1,
    )
    session.add(row)
    await session.flush()
    return row


@pytest.mark.asyncio
async def test_stats_for_a_missing_badge_is_a_404(client, make_admin, mint_token):
    admin = await make_admin()
    token = await mint_token(admin)

    response = await client.get(
        "/api/v1/badges/admin/999999/stats", headers=auth_header(token)
    )

    assert response.status_code == 404, response.text


@pytest.mark.asyncio
async def test_recipients_for_a_missing_badge_is_a_404(client, make_admin, mint_token):
    admin = await make_admin()
    token = await mint_token(admin)

    response = await client.get(
        "/api/v1/badges/admin/999999/recipients", headers=auth_header(token)
    )

    assert response.status_code == 404, response.text


@pytest.mark.asyncio
async def test_stats_for_a_real_badge_still_work(
    client, make_admin, mint_token, badge
):
    admin = await make_admin()
    token = await mint_token(admin)

    response = await client.get(
        f"/api/v1/badges/admin/{badge.id}/stats", headers=auth_header(token)
    )

    assert response.status_code == 200, response.text
    assert response.json()["badge"]["slug"] == "test-badge"


@pytest.mark.asyncio
async def test_award_then_list_recipients(
    client, make_admin, make_user, mint_token, badge
):
    admin = await make_admin()
    holder = await make_user(email="badgeholder@example.com")
    token = await mint_token(admin)

    award = await client.post(
        f"/api/v1/badges/admin/{badge.id}/award",
        headers=auth_header(token),
        json={"entity_id": holder.id, "reason": "  Ran the DevFest help desk  "},
    )
    assert award.status_code == 200, award.text
    assert award.json()["reason"] == "Ran the DevFest help desk" and award.json()["awarded_by"] == admin.id

    recipients = await client.get(
        f"/api/v1/badges/admin/{badge.id}/recipients", headers=auth_header(token)
    )
    assert recipients.status_code == 200, recipients.text
    body = recipients.json()
    assert body["total"] == 1
    assert body["recipients"][0]["entity_id"] == holder.id
    # D27: why it was given, on the list.
    assert body["recipients"][0]["reason"] == "Ran the DevFest help desk"
    paged = (await client.get(f"/api/v1/badges/admin/{badge.id}/recipients?offset=1", headers=auth_header(token))).json()
    assert paged["total"] == 1 and paged["recipients"] == []


@pytest.mark.asyncio
async def test_revoke_removes_the_award(
    client, make_admin, make_user, mint_token, badge
):
    admin = await make_admin()
    holder = await make_user(email="revokee@example.com")
    token = await mint_token(admin)

    await client.post(
        f"/api/v1/badges/admin/{badge.id}/award",
        headers=auth_header(token),
        json={"entity_id": holder.id, "reason": "Helped out"},
    )
    revoke = await client.delete(
        f"/api/v1/badges/admin/{badge.id}/revoke/{holder.id}",
        headers=auth_header(token),
    )
    assert revoke.status_code == 200, revoke.text

    recipients = await client.get(
        f"/api/v1/badges/admin/{badge.id}/recipients", headers=auth_header(token)
    )
    assert recipients.json()["total"] == 0


@pytest.mark.asyncio
async def test_delete_removes_the_badge_and_reports_the_fallout(
    client, make_admin, make_user, mint_token, badge
):
    """The award rows reference the definition, so they have to go with it."""
    admin = await make_admin()
    holder = await make_user(email="losesbadge@example.com")
    token = await mint_token(admin)

    await client.post(
        f"/api/v1/badges/admin/{badge.id}/award",
        headers=auth_header(token),
        json={"entity_id": holder.id, "reason": "Helped out"},
    )

    response = await client.delete(
        f"/api/v1/badges/admin/{badge.id}", headers=auth_header(token)
    )
    assert response.status_code == 200, response.text
    assert response.json()["revoked_from"] == 1

    gone = await client.get(
        f"/api/v1/badges/admin/{badge.id}/stats", headers=auth_header(token)
    )
    assert gone.status_code == 404


@pytest.mark.asyncio
async def test_deleting_a_badge_nobody_holds_reports_zero(
    client, make_admin, mint_token, badge
):
    admin = await make_admin()
    token = await mint_token(admin)

    response = await client.delete(
        f"/api/v1/badges/admin/{badge.id}", headers=auth_header(token)
    )

    assert response.status_code == 200, response.text
    assert response.json()["revoked_from"] == 0


@pytest.mark.asyncio
async def test_deleting_a_missing_badge_is_a_404(client, make_admin, mint_token):
    admin = await make_admin()
    token = await mint_token(admin)

    response = await client.delete(
        "/api/v1/badges/admin/999999", headers=auth_header(token)
    )

    assert response.status_code == 404, response.text


@pytest.mark.asyncio
async def test_a_non_admin_cannot_delete_a_badge(
    client, make_user, mint_token, badge
):
    nosy = await make_user(email="notadmin@example.com")
    token = await mint_token(nosy)

    response = await client.delete(
        f"/api/v1/badges/admin/{badge.id}", headers=auth_header(token)
    )

    assert response.status_code in (401, 403), response.text


@pytest.mark.asyncio
async def test_admin_badge_list_still_resolves(client, make_admin, mint_token, badge):
    """`/admin` must not be swallowed by `/admin/{badge_id}`."""
    admin = await make_admin()
    token = await mint_token(admin)

    response = await client.get("/api/v1/badges/admin", headers=auth_header(token))

    assert response.status_code == 200, response.text
    assert any(b["slug"] == "test-badge" for b in response.json())


@pytest.mark.asyncio
async def test_a_hand_award_needs_a_reason_and_the_list_counts_recent_ones(
    client, session, make_admin, make_user, mint_token, badge
):
    from datetime import datetime, timedelta, timezone
    from app.api.badges.models import UserBadges

    admin = await make_admin()
    holder = await make_user(email="recentbadge@example.com")
    old = await make_user(email="oldbadge@example.com")
    token = await mint_token(admin)

    blank = await client.post(f"/api/v1/badges/admin/{badge.id}/award", headers=auth_header(token),
                              json={"entity_id": holder.id, "reason": "  "})
    assert blank.status_code == 422 and blank.json()["error_code"] == "REASON_REQUIRED"
    ok = await client.post(f"/api/v1/badges/admin/{badge.id}/award", headers=auth_header(token),
                           json={"entity_id": holder.id, "reason": "Ran the door"})
    assert ok.status_code == 200, ok.text
    session.add(UserBadges(user_id=old.id, badge_id=badge.id, awarded_at=datetime.now(timezone.utc) - timedelta(days=20)))
    await session.commit()

    row = next(b for b in (await client.get("/api/v1/badges/admin", headers=auth_header(token))).json() if b["id"] == badge.id)
    assert (row["claimed_count"], row["given_last_7_days"], row["given_last_30_days"]) == (2, 1, 2)

    mine = (await client.get("/api/v1/badges/me", headers=auth_header(await mint_token(holder)))).json()
    assert [b["reason"] for b in mine["badges"] if b["badge"]["id"] == badge.id] == ["Ran the door"]
