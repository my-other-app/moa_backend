"""The admin's announcements list (batch 4 E, CA1/D32): club id, opened %,
reported, at limit, big sends."""
from types import SimpleNamespace

from app.api.audit import notifications as audit
from app.api.notifications.models import NotificationStatus, Notifications
from app.api.reports.models import ContentReports
from app.api.users.models import AdminRoles
from tests.conftest import auth_header


async def test_each_send_says_its_club_reach_reports_and_limit(client, session, make_club, make_event, make_user, make_admin,
                                                                mint_token, monkeypatch):
    from app.api.subscriptions import gates

    owner, club = await make_club(name="Loud Club", email="loud-club@example.com")
    event = await make_event(club=club, created_by=owner, name="Loud Night")
    people = [await make_user(email=f"loud-{i}@example.com", username=f"loud{i}") for i in range(4)]
    for i, p in enumerate(people):
        session.add(Notifications(user_id=p.id, title="Doors at 6", description="Bring your ticket", type="club_announcement",
                                  from_club_id=club.id, event_id=event.id,
                                  status=NotificationStatus.read if i < 3 else NotificationStatus.unread))
    session.add(ContentReports(reporter_id=people[0].id, target_type="club", target_id=str(club.id), reason="spam",
                               club_id=club.id, target_author_id=owner.id))
    await session.commit()
    h = auth_header(await mint_token(await make_admin(email="ann-viewer@example.com", role=AdminRoles.viewer)))

    async def entitlements(_session, club_id):
        return SimpleNamespace(limit=lambda key: 1 if key == "announcements_per_month" else None)

    monkeypatch.setattr(gates, "entitlements", entitlements)
    (row,) = (await client.get("/api/v1/admin/notifications", headers=h)).json()["items"]
    assert row["club_id"] == club.id and row["club_name"] == "Loud Club"
    assert (row["sent_count"], row["read_count"], row["opened_pct"]) == (4, 3, 75.0)
    assert row["reported"] == 1 and row["at_limit"] is True and row["big"] is False

    monkeypatch.setattr(audit, "BIG_SEND", 4)
    assert (await client.get("/api/v1/admin/notifications?big=true", headers=h)).json()["items"][0]["big"] is True
    monkeypatch.setattr(audit, "BIG_SEND", 5)
    assert (await client.get("/api/v1/admin/notifications?big=true", headers=h)).json()["items"] == []
    assert len((await client.get("/api/v1/admin/notifications?big=false", headers=h)).json()["items"]) == 1
