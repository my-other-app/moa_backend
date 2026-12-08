"""What became of the platform's guest emails over a window: tickets and
certificates (deliveries) and club messages (message_deliveries).

Counted on the partial indexes ix_deliveries_email_created and
ix_message_deliveries_email_created ((created_at) INCLUDE (status, outcome)
WHERE channel = 'email'; migration b3_delivery_health_ix): a range over the
window's rows, read from the index alone once the visibility map is set,
never the history. Kept MAIL_STATS_SECONDS per window, as these are the
heaviest counts on Home and Delivery health.

- attempted: rows created in the window that reached an end (sent, failed,
  dead); pending/sending/skipped are left out;
- bounced: sent, and the provider later said bounced, complained or undelivered;
- delivered: sent and not bounced; `confirmed` of those the provider
  said delivered or read (zero until its webhook is wired);
- delivered_pct = delivered / attempted, null with nothing attempted.
"""
from __future__ import annotations

import sqlalchemy as sa

from app.api import hot_reads

MAIL_STATS_SECONDS = 300.0

_ONE = """
SELECT count(*) FILTER (WHERE status IN ('sent', 'failed', 'dead')) AS attempted,
       count(*) FILTER (WHERE status = 'sent') AS sent,
       count(*) FILTER (WHERE status IN ('failed', 'dead')) AS failed,
       count(*) FILTER (WHERE status = 'sent' AND outcome IN ('bounced', 'complained', 'undelivered')) AS bounced,
       count(*) FILTER (WHERE status = 'sent' AND outcome IN ('delivered', 'read')) AS confirmed
FROM {table}
WHERE channel = 'email' AND created_at >= statement_timestamp() - make_interval(hours => :hours)
"""


async def _build(session, hours: int) -> dict:
    total = {"attempted": 0, "sent": 0, "failed": 0, "bounced": 0, "confirmed": 0}
    for table in ("deliveries", "message_deliveries"):
        row = (await session.execute(sa.text(_ONE.format(table=table)), {"hours": int(hours)})).mappings().one()
        for k in total:
            total[k] += int(row[k] or 0)
    delivered = total["sent"] - total["bounced"]
    total["delivered"] = delivered
    total["delivered_pct"] = round(100.0 * delivered / total["attempted"], 1) if total["attempted"] else None
    total["hours"] = int(hours)
    return total


async def email_stats(session, *, hours: int) -> dict:
    return await hot_reads.kept(("admin-mail-stats", int(hours)), MAIL_STATS_SECONDS, lambda: _build(session, hours))
