""""Email owner" from the plans page (batch 4 G, M3/G12)."""
from sqlalchemy import select

from app.api.audit.models import AdminAuditLogs
from app.api.users.models import AdminRoles
from tests.conftest import auth_header


async def test_support_or_finance_email_a_clubs_owner(client, session, make_club, make_admin, mint_token, monkeypatch):
    from app.api.subscriptions import notices
    from app.core.rate_limit import limiter

    monkeypatch.setattr(limiter, "enabled", False)
    sent: list = []
    monkeypatch.setattr(notices, "send", lambda to, subject, paragraphs, button, footer: sent.append((to, subject, paragraphs, footer)))
    _, club = await make_club(name="Plan Club", email="plan-owner@example.com")
    await session.commit()
    url = f"/api/v1/admin/clubs/{club.id}/email-owner"
    body = {"subject": "Your Pro trial", "message": "Hi there,\n\nYour trial ends Friday.\n\n"}
    hdr = {}
    for role in (AdminRoles.viewer, AdminRoles.support, AdminRoles.finance):
        hdr[role] = auth_header(await mint_token(await make_admin(email=f"eo-{role.value}@example.com", role=role)))

    refused = await client.post(url, json=body, headers=hdr[AdminRoles.viewer])
    assert (refused.status_code, refused.json()["error_code"]) == (403, "INSUFFICIENT_ADMIN_ROLE")
    assert (await client.post(url, json={**body, "message": "\n\n"}, headers=hdr[AdminRoles.support])).status_code == 422
    assert (await client.post("/api/v1/admin/clubs/999999/email-owner", json=body, headers=hdr[AdminRoles.finance])).status_code == 404
    r = await client.post(url, json=body, headers=hdr[AdminRoles.finance])
    assert r.status_code == 200, r.text
    assert r.json() == {"club_id": club.id, "to": "plan-owner@example.com", "queued": True}
    assert [(t, s, p) for t, s, p, _ in sent] == [("plan-owner@example.com", "Your Pro trial", ["Hi there,", "Your trial ends Friday."])]
    logged = await session.scalar(select(AdminAuditLogs).where(AdminAuditLogs.action == "club.email_owner"))
    assert logged.details["subject"] == "Your Pro trial" and "trial ends" not in str(logged.details)
