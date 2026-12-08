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
        "w.last_success_at FROM webhook_endpoints w LEFT JOIN clubs c ON c.id = w.club_id "
        "WHERE w.failing_since IS NOT NULL AND w.enabled ORDER BY w.failing_since LIMIT :n"), {"n": FAILING_MAX})).mappings().all()
    iso = lambda v: v.isoformat() if v else None  # noqa: E731
    return {"total": total, "items": [{
        "id": str(r["id"]), "club": {"id": r["club_id"], "name": r["club_name"]}, "url": r["url"],
        "failing_since": iso(r["failing_since"]), "consecutive_failures": int(r["consecutive_failures"] or 0),
        "last_failure_at": iso(r["last_failure_at"]), "last_success_at": iso(r["last_success_at"])} for r in rows]}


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
    }
