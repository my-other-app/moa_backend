"""Writing and reading the admin audit log."""

import logging
from typing import Any

from fastapi import Request
from sqlalchemy import func, literal_column, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from app.api.audit.models import AdminAuditLogs, search_sql

#: At most this many words in a search, each at most SEARCH_WORD_MAX long.
SEARCH_WORDS_MAX = 8
SEARCH_WORD_MAX = 60

logger = logging.getLogger(__name__)


def _client_ip(request: Request | None) -> str | None:
    if request is None:
        return None
    # The caller as app.core.net reads it: the forwarded headers only from
    # our own proxy, right to left, so a client cannot write its own.
    from app.core.net import client_address

    return client_address(request)[:45] or None


async def record(
    session: AsyncSession,
    *,
    actor,
    action: str,
    entity_type: str | None = None,
    entity_id: Any = None,
    summary: str | None = None,
    details: dict | None = None,
    request: Request | None = None,
) -> AdminAuditLogs | None:
    """
    Append one entry. Returns it (flushed, with its id), or None when it
    could not be written.

    Never raises, and never leaves the session unusable. An audit write that
    fails must not fail the action it is describing -- an admin blocked from
    approving a club because the log was unavailable is a worse outcome than a
    missing line.

    The caller commits. Writing in the same transaction as the change means
    the log and the change land together or not at all; a separate commit
    here could record something that was then rolled back.
    """
    try:
        # A SAVEPOINT, not a bare flush. Catching the exception is not enough
        # on its own: a failed flush marks the whole transaction as needing a
        # rollback, so the caller's own commit would then fail with
        # PendingRollbackError -- the action would be lost because its audit
        # line could not be written, which is the opposite of the intent.
        # Rolling back to the savepoint discards only the log row.
        name = getattr(actor, "full_name", None)
        async with session.begin_nested():
            entry = AdminAuditLogs(
                actor_id=getattr(actor, "id", None),
                actor_email=getattr(actor, "email", None),
                actor_name=str(name)[:100] if name else None,
                action=action,
                entity_type=entity_type,
                entity_id=None if entity_id is None else str(entity_id)[:64],
                summary=summary[:255] if summary else None,
                details=details,
                ip_address=_client_ip(request),
            )
            session.add(entry)
        return entry
    except Exception:
        logger.exception("Failed to write audit log for action %s", action)
        return None


def search_words(q: str | None) -> list[str]:
    """The words of a search: split on spaces, each kept whole, at most
    SEARCH_WORDS_MAX of them. Empty when there is nothing to look for."""
    words = (q or "").split()
    return [w[:SEARCH_WORD_MAX] for w in words[:SEARCH_WORDS_MAX]]


def _like(word: str) -> str:
    """A word as an ILIKE pattern that finds it anywhere, its own % and _
    taken literally."""
    escaped = word.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _audit_order(sort: str | None, order: str | None) -> tuple:
    A = AdminAuditLogs
    if sort == "action":
        return (A.action.desc(), A.id.desc()) if order == "desc" else (A.action.asc(), A.created_at.desc(), A.id.desc())
    return (A.created_at.asc(), A.id.asc()) if order == "asc" else (A.created_at.desc(), A.id.desc())


def entry_filters(
    *,
    action: str | None = None,
    entity_type: str | None = None,
    entity_id: str | None = None,
    actor_id: int | None = None,
    q: str | None = None,
    since=None,
) -> list:
    """The WHERE clauses of the log, shared by the page and its export (so
    an export is exactly what the page shows). `since`: rows at or after
    that moment (the page's "last N days"), a range on ix_audit_created_at."""
    filters = []
    haystack = literal_column(search_sql(AdminAuditLogs.__tablename__))
    for word in search_words(q):
        filters.append(haystack.ilike(_like(word), escape="\\"))
    if action:
        filters.append(AdminAuditLogs.action == action)
    if entity_type:
        filters.append(AdminAuditLogs.entity_type == entity_type)
    if entity_id:
        filters.append(AdminAuditLogs.entity_id == str(entity_id))
    if actor_id:
        filters.append(AdminAuditLogs.actor_id == actor_id)
    if since is not None:
        filters.append(AdminAuditLogs.created_at >= since)
    return filters


async def list_entries(
    session: AsyncSession,
    *,
    action: str | None = None,
    entity_type: str | None = None,
    entity_id: str | None = None,
    actor_id: int | None = None,
    q: str | None = None,
    limit: int = 20,
    offset: int = 0,
    sort: str | None = None,
    order: str | None = None,
    since=None,
):
    """A page of the log, newest first (or `order=asc`; `sort=action` for
    the action's name), and how many rows match in all.

    `q`: every word must appear, in any case, somewhere in who acted (name or
    address), the summary, the record ("club #12") or the reason given --
    on the trigram index ix_audit_search_trgm.
    """
    filters = entry_filters(action=action, entity_type=entity_type, entity_id=entity_id, actor_id=actor_id, q=q, since=since)

    total = await session.scalar(
        select(func.count(AdminAuditLogs.id)).where(*filters)
    )
    from app.api.reports.service import picture_options

    rows = await session.scalars(
        select(AdminAuditLogs)
        .where(*filters)
        # With what the actor's picture needs (reports.avatar), loaded for
        # the whole page at once rather than per row.
        .options(joinedload(AdminAuditLogs.actor).options(*picture_options()))
        .order_by(*_audit_order(sort, order))
        .limit(limit)
        .offset(offset)
    )
    return list(rows), total or 0


async def per_day(session: AsyncSession, *, since, **f) -> list[dict]:
    """Batch 21 (admin S2): how many rows match on each India day since
    `since`, newest first: one grouped count on ix_admin_audit_logs_created_at's range."""
    if since is None:
        return []
    filters = entry_filters(since=since, **f)
    day = func.date(func.timezone("Asia/Kolkata", AdminAuditLogs.created_at)).label("day")
    rows = (await session.execute(select(day, func.count()).where(*filters).group_by(day).order_by(day.desc()))).all()
    return [{"day": d.isoformat(), "count": int(n)} for d, n in rows]


_LABELS = {"club": "Club", "user": "Person", "event": "Event", "payment": "Payment", "support_case": "Case", "organisation": "Organisation",
           "org": "Organisation", "subscription": "Subscription", "payout": "Payout", "report": "Report", "dispute": "Dispute"}


async def entity_labels(session: AsyncSession, rows) -> dict:
    """Batch 21 (admin S2): {row id: "Club · Kochi Devs"}: the record's kind
    and its name, one keyed read per kind on the page (clubs, people,
    events, cases); other kinds read "Payment #101"."""
    from app.api.clubs.models import Clubs
    from app.api.events.models import Events
    from app.api.support.models import SupportCases
    from app.api.users.models import Users

    ids: dict[str, set] = {}
    for r in rows:
        if r.entity_type and r.entity_id and str(r.entity_id).isdigit():
            ids.setdefault(r.entity_type, set()).add(int(r.entity_id))
    names: dict = {}
    reads = {"club": (Clubs.id, Clubs.name), "user": (Users.id, Users.full_name), "event": (Events.id, Events.name)}
    for kind, (col_id, col_name) in reads.items():
        if ids.get(kind):
            for i, n in (await session.execute(select(col_id, col_name).where(col_id.in_(ids[kind])).execution_options(include_deleted=True))).all():
                names[(kind, i)] = n
    if ids.get("support_case"):
        for i, num, subj in (await session.execute(select(SupportCases.id, SupportCases.number, SupportCases.subject).where(SupportCases.id.in_(ids["support_case"])))).all():
            names[("support_case", i)] = f"#{num} {subj or ''}".strip()
    out = {}
    for r in rows:
        kind = r.entity_type or ""
        label = _LABELS.get(kind, kind.replace("_", " ").capitalize() or "Record")
        key = (kind, int(r.entity_id)) if r.entity_id and str(r.entity_id).isdigit() else None
        name = names.get(key) if key else None
        out[r.id] = f"{label} · {name}" if name else (f"{label} #{r.entity_id}" if r.entity_id else label)
    return out


EXPORT_HEADERS = ("id", "when", "actor_id", "actor_name", "actor_email", "action", "entity_type", "entity_id", "summary",
                  "reason", "ip_address")
EXPORT_BATCH = 2000


async def export_rows(session: AsyncSession, *, sort: str | None = None, order: str | None = None, **f):
    """Every matching row as CSV cells, read off a server-side cursor
    EXPORT_BATCH at a time (stored names: no join to users)."""
    A = AdminAuditLogs
    stmt = (select(A.id, A.created_at, A.actor_id, A.actor_name, A.actor_email, A.action, A.entity_type, A.entity_id,
                   A.summary, A.details, A.ip_address)
            .where(*entry_filters(**f)).order_by(*_audit_order(sort, order))
            .execution_options(yield_per=EXPORT_BATCH))
    result = await session.stream(stmt)
    async for r in result:
        reason = (r.details or {}).get("reason") if isinstance(r.details, dict) else None
        yield [r.id, r.created_at, r.actor_id, r.actor_name, r.actor_email, r.action, r.entity_type, r.entity_id,
               r.summary, reason, r.ip_address]


async def distinct_actions(session: AsyncSession) -> list[str]:
    """Powers the filter dropdown without hard-coding a list that drifts."""
    rows = await session.scalars(
        select(AdminAuditLogs.action).distinct().order_by(AdminAuditLogs.action)
    )
    return list(rows)
