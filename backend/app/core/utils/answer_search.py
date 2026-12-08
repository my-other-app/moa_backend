"""Searching a list by what people answered (batch 4, 3b).

One lower-cased text per row: the person's name, email, phone (and ticket
id) and the VALUES of their answers (not the question keys), indexed with a
trigram GIN index (ix_registration_requests_search_trgm,
ix_registrations_search_trgm). `q` matches it with LIKE '%q%', so the index
is used beside the event's own (a bitmap AND) instead of reading every row.

The expression here and the index's must stay the same text: Postgres uses
an expression index only for the identical expression.
"""
from __future__ import annotations

from typing import Optional

import sqlalchemy as sa

ANSWER_VALUES = "coalesce(jsonb_path_query_array({answers}, '$.*')::text, '')"


def _blob(cols: tuple[str, ...], answers: str) -> str:
    parts = [f"coalesce({c}, '')" for c in cols] + [ANSWER_VALUES.format(answers=answers)]
    return "lower(" + " || ' ' || ".join(parts) + ")"


#: registration_requests (answers jsonb).
REQUESTS_SQL = _blob(("full_name", "email", "phone"), "answers")
#: event_registrations_link (additional_details json).
REGISTRATIONS_SQL = _blob(("full_name", "email", "phone", "ticket_id"), "additional_details::jsonb")


def _qualified(sql: str, table: str, cols: tuple[str, ...]) -> str:
    out = sql
    for c in cols:
        out = out.replace(f"coalesce({c},", f"coalesce({table}.{c},")
    return out.replace("jsonb_path_query_array(answers,", f"jsonb_path_query_array({table}.answers,").replace(
        "jsonb_path_query_array(additional_details::jsonb,", f"jsonb_path_query_array({table}.additional_details::jsonb,"
    )


def pattern(q: Optional[str]) -> Optional[str]:
    q = (q or "").strip()[:100].lower()
    if not q:
        return None
    return "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def requests_match(q: Optional[str]):
    p = pattern(q)
    if p is None:
        return None
    expr = sa.literal_column(_qualified(REQUESTS_SQL, "registration_requests", ("full_name", "email", "phone")))
    return expr.like(p, escape="\\")


def registrations_match(q: Optional[str]):
    p = pattern(q)
    if p is None:
        return None
    expr = sa.literal_column(
        _qualified(REGISTRATIONS_SQL, "event_registrations_link", ("full_name", "email", "phone", "ticket_id"))
    )
    return expr.like(p, escape="\\")
