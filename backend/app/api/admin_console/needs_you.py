"""Home's "what needs you" (G1, D4, D5): every queue's waiting count with
its oldest (or most urgent) date, in one cached call.

One SQL statement of scalar subqueries, one round trip. Each subquery is a
count over a partial index of the rows still waiting (a few hundred at most
on a busy day), never a scan of the history:

- support: cases new/open (ix_support_cases_status_updated); late = past
  their first-reply time with no reply yet;
- club applications: clubs not listed and not deleted (ix_clubs_unlisted;
  a rejected club is deleted, so it is not counted);
- flagged content: open reports (ix_content_reports_queue), with the
  commonest reason as `top_reason` (batch 7);
- disputes: open/under review/action required (ix_payment_disputes_open);
  due = the soonest respond_by, due_soon = within 48 hours;
- refunds failed: club refunds Razorpay refused (ix_club_refunds_open),
  with the commonest error as `top_reason` (batch 7);
- payouts due (batch 7): the payout run's records not marked sent yet
  (ix_club_payouts_status_created);
- negative balances (batch 8): clubs whose released balance has been below
  zero for 30 days or more (club_balance_negative, ix_club_balance_negative_since),
  with the total owed back as `amount_paise`; the list is
  GET /admin/payouts/negative;
- mail: inbox threads with unread messages (ix_platform_mail_threads_unread);
- WhatsApp: chats with unread messages from people who did not write STOP
  (ix_platform_wa_conversations_unread);
- jobs: stuck (lease lapsed, or due 10 minutes with nothing taking it) and
  dead in the last 24 hours (ix_jobs_claim, ix_jobs_dead); `job_name` is
  the commonest name among them (batch 7);
- duplicate speakers: open merge pairs (ix_speaker_merge_candidates_open).

Kept 30 s (hot_reads, shared through Redis when it is set): the sidebar and
Home of every admin poll it.
"""
from __future__ import annotations

from datetime import datetime, timezone

import sqlalchemy as sa

from app.api import hot_reads

SECONDS = 30.0
KEY = ("admin-needs-you",)

#: Each queue: its key, and the SQL of (count, oldest[, extra]) as a row.
_SQL = """
SELECT
  (SELECT count(*) FROM support_cases
     WHERE status IN ('new', 'open') AND merged_into_id IS NULL AND NOT (tags @> '["spam"]'::jsonb)) AS support_n,
  (SELECT min(created_at) FROM support_cases
     WHERE status IN ('new', 'open') AND merged_into_id IS NULL AND NOT (tags @> '["spam"]'::jsonb)) AS support_oldest,
  (SELECT count(*) FROM support_cases
     WHERE status IN ('new', 'open') AND merged_into_id IS NULL AND NOT (tags @> '["spam"]'::jsonb)
       AND first_replied_at IS NULL AND first_reply_due < statement_timestamp()) AS support_late,
  (SELECT count(*) FROM clubs WHERE NOT listed AND NOT is_deleted AND NOT is_verified) AS clubs_n,
  (SELECT min(created_at) FROM clubs WHERE NOT listed AND NOT is_deleted AND NOT is_verified) AS clubs_oldest,
  (SELECT count(*) FROM content_reports WHERE status = 'open') AS reports_n,
  (SELECT min(created_at) FROM content_reports WHERE status = 'open') AS reports_oldest,
  (SELECT count(*) FROM payment_disputes WHERE status IN ('open', 'under_review', 'action_required')) AS disputes_n,
  (SELECT min(respond_by) FROM payment_disputes WHERE status IN ('open', 'under_review', 'action_required')) AS disputes_due,
  (SELECT count(*) FROM payment_disputes WHERE status IN ('open', 'under_review', 'action_required')
     AND respond_by < statement_timestamp() + interval '48 hours') AS disputes_due_soon,
  (SELECT count(*) FROM club_refunds WHERE status = 'failed') AS refunds_n,
  (SELECT min(created_at) FROM club_refunds WHERE status = 'failed') AS refunds_oldest,
  (SELECT count(*) FROM platform_mail_threads WHERE folder = 'inbox' AND unread_count > 0) AS mail_n,
  (SELECT min(last_message_at) FROM platform_mail_threads WHERE folder = 'inbox' AND unread_count > 0) AS mail_oldest,
  (SELECT count(*) FROM platform_wa_conversations WHERE unread_count > 0 AND opted_out_at IS NULL) AS wa_n,
  (SELECT min(last_inbound_at) FROM platform_wa_conversations WHERE unread_count > 0 AND opted_out_at IS NULL) AS wa_oldest,
  (SELECT count(*) FROM jobs WHERE finished_at IS NULL AND NOT dead AND (
       (locked_until IS NOT NULL AND locked_until <= statement_timestamp())
    OR (locked_until IS NULL AND run_at <= statement_timestamp() - interval '10 minutes'))) AS jobs_stuck,
  (SELECT min(run_at) FROM jobs WHERE finished_at IS NULL AND NOT dead AND (
       (locked_until IS NOT NULL AND locked_until <= statement_timestamp())
    OR (locked_until IS NULL AND run_at <= statement_timestamp() - interval '10 minutes'))) AS jobs_oldest,
  (SELECT count(*) FROM jobs WHERE dead AND updated_at >= statement_timestamp() - interval '24 hours') AS jobs_dead_today,
  (SELECT count(*) FROM speaker_merge_candidates WHERE status = 'open') AS speakers_n,
  (SELECT min(created_at) FROM speaker_merge_candidates WHERE status = 'open') AS speakers_oldest,
  (SELECT reason FROM content_reports WHERE status = 'open' GROUP BY reason ORDER BY count(*) DESC, reason LIMIT 1) AS reports_top_reason,
  (SELECT error FROM club_refunds WHERE status = 'failed' AND error IS NOT NULL
     GROUP BY error ORDER BY count(*) DESC, error LIMIT 1) AS refunds_top_reason,
  (SELECT name FROM (
     SELECT name FROM jobs WHERE finished_at IS NULL AND NOT dead AND (
          (locked_until IS NOT NULL AND locked_until <= statement_timestamp())
       OR (locked_until IS NULL AND run_at <= statement_timestamp() - interval '10 minutes'))
     UNION ALL
     SELECT name FROM jobs WHERE dead AND updated_at >= statement_timestamp() - interval '24 hours'
   ) j GROUP BY name ORDER BY count(*) DESC, name LIMIT 1) AS jobs_top_name,
  (SELECT count(*) FROM club_payouts WHERE status = 'due' AND voided_at IS NULL) AS payouts_n,
  (SELECT min(created_at) FROM club_payouts WHERE status = 'due' AND voided_at IS NULL) AS payouts_oldest,
  (SELECT count(*) FROM club_balance_negative WHERE since <= statement_timestamp() - interval '30 days') AS negative_n,
  (SELECT min(since) FROM club_balance_negative WHERE since <= statement_timestamp() - interval '30 days') AS negative_oldest,
  (SELECT coalesce(sum(amount_paise), 0) FROM club_balance_negative
     WHERE since <= statement_timestamp() - interval '30 days') AS negative_paise
"""


def _iso(at) -> str | None:
    return at.isoformat() if at else None


async def build(session) -> dict:
    r = (await session.execute(sa.text(_SQL))).mappings().one()
    queues = [
        {"key": "support", "label": "Support cases waiting", "count": int(r["support_n"]), "oldest_at": _iso(r["support_oldest"]),
         "late": int(r["support_late"])},
        {"key": "club_applications", "label": "Club applications", "count": int(r["clubs_n"]), "oldest_at": _iso(r["clubs_oldest"])},
        {"key": "flagged_content", "label": "Flagged content", "count": int(r["reports_n"]), "oldest_at": _iso(r["reports_oldest"]),
         "top_reason": r["reports_top_reason"]},
        {"key": "disputes", "label": "Disputes", "count": int(r["disputes_n"]), "due_at": _iso(r["disputes_due"]),
         "due_soon": int(r["disputes_due_soon"])},
        {"key": "refunds_failed", "label": "Refunds that failed", "count": int(r["refunds_n"]), "oldest_at": _iso(r["refunds_oldest"]),
         "top_reason": r["refunds_top_reason"]},
        {"key": "mail_unanswered", "label": "Mail unread", "count": int(r["mail_n"]), "oldest_at": _iso(r["mail_oldest"])},
        {"key": "whatsapp_unanswered", "label": "WhatsApp unread", "count": int(r["wa_n"]), "oldest_at": _iso(r["wa_oldest"])},
        {"key": "jobs_stuck", "label": "Stuck jobs", "count": int(r["jobs_stuck"]), "oldest_at": _iso(r["jobs_oldest"]),
         "dead_today": int(r["jobs_dead_today"]), "job_name": r["jobs_top_name"]},
        {"key": "payouts_due", "label": "Payouts to record", "count": int(r["payouts_n"]), "oldest_at": _iso(r["payouts_oldest"])},
        {"key": "negative_balances", "label": "Clubs negative 30+ days", "count": int(r["negative_n"]),
         "oldest_at": _iso(r["negative_oldest"]), "amount_paise": int(r["negative_paise"]),
         "amount": float(int(r["negative_paise"])) / 100},
        {"key": "duplicate_speakers", "label": "Possible duplicate speakers", "count": int(r["speakers_n"]),
         "oldest_at": _iso(r["speakers_oldest"])},
    ]
    return {
        "total": sum(q["count"] for q in queues),
        "queues": queues,
        "counts": {q["key"]: q["count"] for q in queues},
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "cache_seconds": int(SECONDS),
    }


async def needs_you(session) -> dict:
    return await hot_reads.kept(KEY, SECONDS, lambda: build(session))
