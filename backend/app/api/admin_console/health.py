"""Home's platform health panel (G2, D3) and the jobs page's figures (G29, D22).

Each part answers {status, ...}: status is "ok", "warn", "down" or "off"
(not set up on this server). Nothing here calls an outside service on the
request's path: Firebase is only asked whether it initialised (cached by
the push service), and WhatsApp templates are read from the templates
page's own cache (admin_ops.whatsapp_templates) when it has one.

The whole panel is kept HEALTH_SECONDS (hot_reads); the database ping is the
one part measured fresh each build.
"""
from __future__ import annotations

import time
from datetime import datetime, timezone

import sqlalchemy as sa

from app.api import hot_reads
from app.config import settings

HEALTH_SECONDS = 15.0
KEY = ("admin-health",)
#: Jobs waiting longer than this make the queue "warn".
QUEUE_WARN_SECONDS = 300.0
#: Below this delivered share (with enough mail to judge), mail is "warn".
MAIL_WARN_PCT = 95.0
MAIL_MIN_SAMPLE = 20

_JOBS_SQL = """
SELECT count(*) FILTER (WHERE locked_until IS NULL AND run_at <= statement_timestamp()) AS waiting,
       count(*) FILTER (WHERE locked_until IS NOT NULL AND locked_until > statement_timestamp()) AS running,
       count(*) FILTER (WHERE (locked_until IS NOT NULL AND locked_until <= statement_timestamp())
                           OR (locked_until IS NULL AND run_at <= statement_timestamp() - interval '10 minutes')) AS stuck,
       extract(epoch FROM statement_timestamp() - min(run_at) FILTER (WHERE locked_until IS NULL AND run_at <= statement_timestamp())) AS oldest_s
FROM jobs WHERE finished_at IS NULL AND NOT dead
"""


_JOBS_EXTRA_SQL = """
SELECT (SELECT extract(epoch FROM statement_timestamp() - min(coalesce(locked_until, run_at + interval '10 minutes')))
          FROM jobs WHERE finished_at IS NULL AND NOT dead
           AND ((locked_until IS NOT NULL AND locked_until <= statement_timestamp())
                OR (locked_until IS NULL AND run_at <= statement_timestamp() - interval '10 minutes'))) AS stuck_s,
       (SELECT count(*) FROM jobs WHERE attempts > 1 AND NOT dead
           AND finished_at >= date_trunc('day', statement_timestamp() AT TIME ZONE 'Asia/Kolkata') AT TIME ZONE 'Asia/Kolkata') AS retried_ok
"""


async def job_figures(session) -> dict:
    """D22: waiting (oldest), running, stuck, failed today, and per queue."""
    from app.core import jobs

    row = (await session.execute(sa.text(_JOBS_SQL))).mappings().one()
    failed_today = int(await session.scalar(sa.text(
        "SELECT count(*) FROM jobs WHERE dead AND updated_at >= statement_timestamp() - interval '24 hours'")) or 0)
    stats = await jobs.stats(session)
    oldest = float(row["oldest_s"]) if row["oldest_s"] is not None else None
    workers = stats.get("workers") or []
    # Batch 21 (admin S3): how long the oldest stuck job has been stuck, and
    # the jobs that failed at least once and then finished today (India).
    extra = (await session.execute(sa.text(_JOBS_EXTRA_SQL))).mappings().one()
    from app.api.admin_ops import job_labels

    queues = [{**q, "label": job_labels.queue_label(q.get("name") or "")} for q in (stats.get("queues") or [])]
    return {
        "waiting": int(row["waiting"] or 0), "running": int(row["running"] or 0), "stuck": int(row["stuck"] or 0),
        "failed_today": failed_today, "oldest_waiting_seconds": round(oldest, 1) if oldest is not None else None,
        "max_attempts_default": jobs.DEFAULT_MAX_ATTEMPTS,
        "queues": queues, "runners": len(workers),
        "stuck_for_seconds": round(float(extra["stuck_s"])) if extra["stuck_s"] is not None else None,
        "retried_ok_today": int(extra["retried_ok"] or 0),
        "mode": "worker" if settings.JOBS_WORKER else "in-process",
    }


async def _database(session) -> dict:
    started = time.perf_counter()
    try:
        await session.execute(sa.text("SELECT 1"))
    except Exception as exc:  # noqa: BLE001
        return {"status": "down", "error": exc.__class__.__name__}
    ms = round((time.perf_counter() - started) * 1000, 1)
    return {"status": "ok" if ms < 200 else "warn", "latency_ms": ms}


async def _redis() -> dict:
    from app.core import redis

    if not redis.configured():
        return {"status": "off"}
    try:
        return {"status": "ok" if await redis.ping() else "down"}
    except Exception:  # noqa: BLE001
        return {"status": "down"}


def _push() -> dict:
    has = bool(settings.FIREBASE_SERVICE_ACCOUNT_PATH or settings.FIREBASE_SERVICE_ACCOUNT_BASE64)
    if not has:
        return {"status": "off", "topics": bool(settings.PUSH_TOPICS)}
    try:
        from app.core.notifications import service as push

        ready = push.initialize_firebase() is not None
    except Exception:  # noqa: BLE001
        ready = False
    return {"status": "ok" if ready else "down", "topics": bool(settings.PUSH_TOPICS)}


async def _push_today(session) -> dict:
    """Batch 7 (H1): admin pushes sent today (India day) and the day's limit."""
    from app.api.admin_console import push

    return {"sent_today": await push.sent_today(session), "limit_per_day": push.daily_limit()}


def _whatsapp_templates() -> dict | None:
    """The templates page's cached answer, summarised; None until it was read."""
    from app.api.admin_ops import whatsapp_templates as wt

    data = wt._cache.get("data")
    if not data:
        return None
    rows = data.get("templates") or []
    return {
        "approved": sum(1 for t in rows if t.get("status") == "approved"),
        "total": len(rows),
        "missing": len(data.get("missing") or []),
        "rejected": sum(1 for t in rows if t.get("status") == "rejected"),
        "checked_at": data.get("checked_at"),
    }


async def _whatsapp(session) -> dict:
    from app.core import whatsapp

    if not whatsapp.configured():
        return {"status": "off"}
    templates = _whatsapp_templates()
    status = "ok"
    if templates and (templates["missing"] or templates["approved"] < templates["total"]):
        status = "warn"
    return {"status": status, "templates": templates}


async def _mail(session) -> dict:
    from app.api.admin_console import mail_stats

    provider = (getattr(settings, "MAIL_PROVIDER", "") or "ses").lower()
    stats = await mail_stats.email_stats(session, hours=24)
    pct = stats["delivered_pct"]
    status = "ok"
    if pct is not None and stats["attempted"] >= MAIL_MIN_SAMPLE and pct < MAIL_WARN_PCT:
        status = "warn"
    # Batch 7 (H1): since midnight in India, beside the 24 hours.
    today = await mail_stats.email_stats_today(session)
    return {"status": status, "provider": provider, "last_24h": stats, "today": today}


async def _payments(session) -> dict:
    key = str(getattr(settings, "RAZORPAY_KEY_ID", "") or "")
    if not key:
        return {"status": "off"}
    disputes = int(await session.scalar(sa.text(
        "SELECT count(*) FROM payment_disputes WHERE status IN ('open', 'under_review', 'action_required')")) or 0)
    refunds_failed = int(await session.scalar(sa.text("SELECT count(*) FROM club_refunds WHERE status = 'failed'")) or 0)
    mode = "live" if key.startswith("rzp_live_") else "test" if key.startswith("rzp_test_") else None
    return {"status": "warn" if refunds_failed else "ok", "mode": mode, "disputes_open": disputes, "refunds_failed": refunds_failed}


async def _webhooks(session) -> dict:
    failing = int(await session.scalar(sa.text(
        "SELECT count(*) FROM webhook_endpoints WHERE failing_since IS NOT NULL AND enabled")) or 0)
    return {"status": "warn" if failing else "ok", "failing": failing}


async def build(session) -> dict:
    from app.api.health import _short_revision

    queue = await job_figures(session)
    q_status = "ok"
    if queue["stuck"] or (queue["oldest_waiting_seconds"] or 0) > QUEUE_WARN_SECONDS or queue["failed_today"]:
        q_status = "warn"
    if settings.JOBS_WORKER and not queue["runners"]:
        q_status = "down"
    parts = {
        "api": {"status": "ok", "revision": _short_revision()},
        "database": await _database(session),
        "redis": await _redis(),
        "queue": {"status": q_status, **queue},
        "mail": await _mail(session),
        "whatsapp": await _whatsapp(session),
        "push": {**_push(), **await _push_today(session)},
        "payments": await _payments(session),
        "webhooks": await _webhooks(session),
    }
    order = {"down": 3, "warn": 2, "ok": 1, "off": 0}
    worst = max((p["status"] for p in parts.values()), key=lambda s: order.get(s, 0))
    return {"status": "ok" if worst == "off" else worst, **parts,
            "generated_at": datetime.now(timezone.utc).isoformat(), "cache_seconds": int(HEALTH_SECONDS)}


async def health(session) -> dict:
    return await hot_reads.kept(KEY, HEALTH_SECONDS, lambda: build(session))
