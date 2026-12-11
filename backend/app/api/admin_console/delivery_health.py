"""Delivery health (G18, D31, O2): the four KPIs and the failing webhooks.

- email: delivered % over 7 days (mail_stats: index-only counts on the
  email partial indexes, kept 5 minutes);
- blocked addresses: the do-not-mail list, all and added in 7 days
  (kept COUNTS_SECONDS: the list only grows);
- WhatsApp templates approved: from the templates page's cache; null until
  it was read (GET /admin/whatsapp/templates?refresh=true asks Meta again);
- club webhooks failing: enabled endpoints with failing_since set
  (ix_webhook_endpoints_failing), the oldest failing first, at most FAILING_MAX.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import sqlalchemy as sa

from app.api import hot_reads

COUNTS_SECONDS = 300.0
FAILING_MAX = 20


async def _blocked(session) -> dict:
    row = (await session.execute(sa.text(
        "SELECT count(*) AS all_, count(*) FILTER (WHERE created_at >= statement_timestamp() - interval '7 days') AS week "
        "FROM email_suppressions"))).mappings().one()
    return {"total": int(row["all_"]), "last_7_days": int(row["week"])}


async def _failing(session) -> dict:
    total = int(await session.scalar(sa.text(
        "SELECT count(*) FROM webhook_endpoints WHERE failing_since IS NOT NULL AND enabled")) or 0)
    rows = (await session.execute(sa.text(
        "SELECT w.id, w.club_id, c.name AS club_name, w.url, w.failing_since, w.consecutive_failures, w.last_failure_at, "
        "w.last_success_at, w.club_told_at FROM webhook_endpoints w LEFT JOIN clubs c ON c.id = w.club_id "
        "WHERE w.failing_since IS NOT NULL AND w.enabled ORDER BY w.failing_since LIMIT :n"), {"n": FAILING_MAX})).mappings().all()
    iso = lambda v: v.isoformat() if v else None  # noqa: E731
    # Batch 23 (O2): each failing endpoint's latest error, one LATERAL read a
    # row on ix_webhook_deliveries_endpoint (at most FAILING_MAX rows).
    errors = {}
    ids = [r["id"] for r in rows]
    if ids:
        errors = {str(k): v for k, v in (await session.execute(sa.text(
            "SELECT e.id, d.error FROM unnest(CAST(:ids AS uuid[])) AS e(id) CROSS JOIN LATERAL ("
            "SELECT error FROM webhook_deliveries WHERE endpoint_id = e.id AND error IS NOT NULL "
            "ORDER BY created_at DESC LIMIT 1) d"), {"ids": ids})).all()}
    return {"total": total, "items": [{
        "id": str(r["id"]), "club": {"id": r["club_id"], "name": r["club_name"]}, "url": r["url"],
        "failing_since": iso(r["failing_since"]), "consecutive_failures": int(r["consecutive_failures"] or 0),
        "last_failure_at": iso(r["last_failure_at"]), "last_success_at": iso(r["last_success_at"]),
        "club_told_at": iso(r["club_told_at"]), "last_error": errors.get(str(r["id"]))} for r in rows]}


async def _endpoints_total(session) -> int:
    """Club webhook endpoints switched on (O2's "of N endpoints")."""
    return int(await session.scalar(sa.text("SELECT count(*) FROM webhook_endpoints WHERE enabled")) or 0)


TELL_EVERY = timedelta(days=1)


async def tell_club(session, admin, endpoint_id: str, *, request=None) -> dict:
    """"Tell the club" (batch 4 F, G18/D31): a notice in the club's bell and a
    mail to its owner that one of its webhook endpoints keeps failing. Once a
    day per endpoint; audited. The caller commits."""
    import uuid

    from app.api.audit import service as audit
    from app.api.club_alerts import service as club_alerts
    from app.api.subscriptions.notices import owner_address
    from app.api.webhooks_out import alerts as wh_alerts
    from app.api.webhooks_out.models import WebhookEndpoints
    from app.config import settings
    from app.core import jobs
    from app.response import CustomHTTPException

    try:
        key = uuid.UUID(endpoint_id)
    except ValueError:
        raise CustomHTTPException(404, message="Endpoint not found", error_code="ENDPOINT_NOT_FOUND") from None
    ep = await session.scalar(sa.select(WebhookEndpoints).where(WebhookEndpoints.id == key).with_for_update())
    if ep is None:
        raise CustomHTTPException(404, message="Endpoint not found", error_code="ENDPOINT_NOT_FOUND")
    if ep.failing_since is None or not ep.enabled:
        raise CustomHTTPException(409, message="This endpoint is not failing.", error_code="NOT_FAILING")
    now = datetime.now(timezone.utc)
    if ep.club_told_at is not None and now - ep.club_told_at < TELL_EVERY:
        raise CustomHTTPException(409, message="The club was told about this endpoint in the last day.", error_code="TOLD_RECENTLY",
                                  errors={"club_told_at": ep.club_told_at.isoformat()})
    host = wh_alerts._where(ep.url)
    since = ep.failing_since.date().isoformat()
    title = f"Webhooks to {host} are failing"
    body = (f"Deliveries to {ep.url} have failed {int(ep.consecutive_failures or 0)} times in a row since {since}. "
            "MyOtherApp turns an endpoint off after three days of failures. Check the endpoint, then look at its log in "
            "Settings -> Integrations; failed deliveries can be sent again from there.")
    await club_alerts.notify(session, ep.club_id, "webhook_failing", title=title, body=body, link=wh_alerts.SETTINGS_PATH,
                             data={"endpoint_id": str(ep.id), "url": ep.url, "failing_since": since},
                             dedupe_key=f"webhook_failing:{ep.id}:{now.date().isoformat()}")
    to = await owner_address(session, ep.club_id)
    if to:
        await jobs.enqueue(session, wh_alerts.MAIL_JOB, {
            "to": to, "subject": title, "paragraphs": [body],
            "button": ["Open MyOtherApp", f"{settings.PUBLIC_WEB_URL.rstrip('/')}{wh_alerts.SETTINGS_PATH}"],
        }, dedupe_key=f"webhook-failing-mail:{ep.id}:{now.date().isoformat()}")
    ep.club_told_at = now
    await audit.record(session, actor=admin, action="delivery_health.tell_club", entity_type="webhook_endpoint", entity_id=str(ep.id),
                       summary=f"Told club #{ep.club_id} its webhook to {host} is failing"[:255],
                       details={"club_id": ep.club_id, "mailed": bool(to)}, request=request)
    return {"endpoint_id": str(ep.id), "club_id": ep.club_id, "mailed": bool(to), "club_told_at": now.isoformat()}


async def delivery_health(session) -> dict:
    from app.api.admin_console import health, mail_stats

    email = await mail_stats.email_stats(session, hours=24 * 7)
    blocked = await hot_reads.kept(("admin-blocked-counts",), COUNTS_SECONDS, lambda: _blocked(session))
    templates = health._whatsapp_templates()
    failing = await _failing(session)
    return {
        "kpis": {
            "email_delivered_pct_7d": email["delivered_pct"],
            "blocked_addresses": blocked["total"],
            "whatsapp_templates_approved": None if templates is None else {"approved": templates["approved"], "total": templates["total"]},
            "club_webhooks_failing": failing["total"],
        },
        "email_7d": email, "blocked": blocked, "whatsapp_templates": templates, "webhooks_failing": failing,
        # Batch 23 (O2's captions).
        "endpoints_total": await hot_reads.kept(("admin-webhook-endpoints",), COUNTS_SECONDS, lambda: _endpoints_total(session)),
        "templates_rejected": None if templates is None else templates.get("rejected"),
    }
