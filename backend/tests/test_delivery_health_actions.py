"""Delivery health's actions (batch 4 F, O2/G18/D31): "Ask Meta again" about
one template, and "Tell the club" its webhook endpoint keeps failing."""
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from app.api.audit.models import AdminAuditLogs
from app.api.club_alerts.models import ClubAlerts
from app.api.users.models import AdminRoles
from app.api.webhooks_out.models import WebhookEndpoints
from tests.conftest import auth_header

API = "/api/v1/admin"


async def test_tell_the_club_once_a_day(client, session, make_club, make_admin, mint_token, monkeypatch):
    from app.api.subscriptions import notices

    sent: list = []
    monkeypatch.setattr(notices, "send", lambda to, subject, paragraphs, button, footer: sent.append((to, subject)))
    owner, club = await make_club(name="Hook Club", email="hook-club@example.com")
    ep = WebhookEndpoints(club_id=club.id, url="https://hooks.example.org/in", secret_enc="x",
                          failing_since=datetime.now(timezone.utc) - timedelta(hours=30), consecutive_failures=9)
    ok = WebhookEndpoints(club_id=club.id, url="https://fine.example.org/in", secret_enc="x")
    session.add_all([ep, ok])
    await session.commit()
    ep_id, ok_id = str(ep.id), str(ok.id)
    viewer = auth_header(await mint_token(await make_admin(email="dh-v@example.com", role=AdminRoles.viewer)))
    support = auth_header(await mint_token(await make_admin(email="dh-s@example.com", role=AdminRoles.support)))
    url = f"{API}/delivery-health/webhooks/{ep_id}/tell-club"

    assert (await client.post(url, headers=viewer)).status_code == 403
    assert (await client.post(f"{API}/delivery-health/webhooks/{ok_id}/tell-club", headers=support)).json()["error_code"] == "NOT_FAILING"
    assert (await client.post(f"{API}/delivery-health/webhooks/nope/tell-club", headers=support)).status_code == 404
    told = await client.post(url, headers=support)
    assert told.status_code == 200, told.text
    assert told.json()["mailed"] is True
    assert sent == [("hook-club@example.com", "Webhooks to hooks.example.org are failing")]
    alert = await session.scalar(select(ClubAlerts).where(ClubAlerts.club_id == club.id, ClubAlerts.kind == "webhook_failing"))
    assert alert is not None and "9 times" in alert.body
    again = await client.post(url, headers=support)
    assert (again.status_code, again.json()["error_code"]) == (409, "TOLD_RECENTLY")
    health = (await client.get(f"{API}/delivery-health", headers=viewer)).json()
    assert health["webhooks_failing"]["items"][0]["club_told_at"] is not None
    logged = await session.scalar(select(AdminAuditLogs).where(AdminAuditLogs.action == "delivery_health.tell_club"))
    assert logged is not None and logged.entity_id == ep_id


async def test_ask_meta_again_about_one_template(client, session, make_admin, mint_token, monkeypatch):
    from app.api.admin_ops import whatsapp_templates as wt
    from app.api.club_whatsapp import graph
    from app.core import whatsapp

    wt.reset_for_tests()
    monkeypatch.setattr(whatsapp, "configured", lambda: True)

    async def waba():
        return "waba-1"

    asked: list = []

    async def list_templates(keys, *, name=None):
        asked.append(name)
        return [{"id": "1", "name": "event_reminder", "language": "en", "status": "APPROVED", "category": "UTILITY"}]

    monkeypatch.setattr(wt, "_waba_id", waba)
    monkeypatch.setattr(graph, "list_templates", list_templates)
    wt._cache.update(at=0.0, data={"templates": [{"name": "event_reminder", "language": "en", "status": "rejected", "expected": True}],
                                   "missing": []})
    h = auth_header(await mint_token(await make_admin(email="dh-meta@example.com", role=AdminRoles.viewer)))
    r = await client.post(f"{API}/whatsapp/templates/event_reminder/recheck", headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["found"] is True and r.json()["templates"][0]["status"] == "approved" and asked == ["event_reminder"]
    assert [t["status"] for t in wt._cache["data"]["templates"] if t["name"] == "event_reminder"] == ["approved"]
    soon = await client.post(f"{API}/whatsapp/templates/event_reminder/recheck", headers=h)
    assert (soon.status_code, soon.json()["error_code"]) == (429, "RECHECK_TOO_SOON")
    wt.reset_for_tests()
