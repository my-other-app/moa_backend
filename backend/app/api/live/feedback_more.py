"""Feedback, batch 3: choice questions, quotes with who and which session,
reviews a club shows on its page, and the results as CSV / XLSX.

- A "choice" question has 2-10 `options`; `multiple` lets a guest pick
  several (the answer is then a list). Counted per option in SQL, one short
  GROUP BY per choice question (a survey has at most 12 questions).
- A question may name an agenda session of the event (`session_id`); each
  quote carries it ({id, title}). Batch 8 (owner, 8 Dec): feedback is
  anonymous to clubs, so a quote carries the guest's name ("Asha K.") only
  when they ticked "show my name" (`show_name`, default off); else null.
- A club marks a response "show on club page" (`show_on_club_page`, with the
  text answer to quote, `shown_key`); GET /clubs/{id}/reviews lists the
  marked ones, newest marked first, keyset on (shown_at, id), on the partial
  index ix_feedback_responses_shown. Publicly a guest is "A guest", or
  "Asha K." when they chose to show their name.
- The export streams the responses off a server-side cursor (EXPORT_BATCH a
  fetch) into a temp file: no response list is held in memory.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy import func, select

from app.api.events.models import EventRegistrationsLink, Events
from app.api.live.models import FeedbackResponses, FeedbackSurveys
from app.response import CustomHTTPException

EXPORT_BATCH = 1000
QUOTE_CHARS = 300


def _now() -> datetime:
    return datetime.now(timezone.utc)


def short_name(full: Optional[str]) -> str:
    parts = (full or "").split()
    if not parts:
        return "A guest"
    return parts[0] if len(parts) == 1 else f"{parts[0]} {parts[-1][0].upper()}."


def shown_name(full: Optional[str]) -> Optional[str]:
    """A guest who chose to show their name: "Asha K."; None without one."""
    name = short_name(full)
    return None if name == "A guest" else name


def _answer(key: str):
    return func.nullif(func.json_extract_path_text(FeedbackResponses.answers, key), "")


async def check_sessions(session, event: Events, questions: list) -> None:
    """Every session a question names is one of this event's agenda items."""
    from app.api.agenda.models import AgendaItems

    ids = {q["session_id"] for q in questions if q.get("session_id")}
    if not ids:
        return
    found = set(str(i) for i in (await session.scalars(select(AgendaItems.id).where(
        AgendaItems.event_id == event.id, AgendaItems.id.in_([UUID(i) for i in ids])))).all())
    if found != ids:
        raise CustomHTTPException(422, message="A question names a session that is not on this event's agenda.",
                                  error_code="UNKNOWN_SESSION")


async def _sessions(session, questions: list) -> dict[str, dict]:
    from app.api.agenda.models import AgendaItems

    ids = [UUID(q["session_id"]) for q in questions if isinstance(q, dict) and q.get("session_id")]
    if not ids:
        return {}
    rows = (await session.execute(select(AgendaItems.id, AgendaItems.title).where(AgendaItems.id.in_(ids)))).all()
    return {str(i): {"id": str(i), "title": t} for i, t in rows}


async def choice_counts(session, survey_id, q: dict) -> dict:
    """{key, label, multiple, options[{option, count}], answered}: one GROUP BY."""
    raw = FeedbackResponses.answers.op("->")(q["key"])
    if q.get("multiple"):
        elem = func.json_array_elements_text(raw).table_valued("value").render_derived()
        rows = (await session.execute(
            select(elem.c.value, func.count()).select_from(FeedbackResponses).join(elem, sa.true())
            .where(FeedbackResponses.survey_id == survey_id, func.json_typeof(raw) == "array")
            .group_by(elem.c.value))).all()
        answered = int(await session.scalar(select(func.count()).select_from(FeedbackResponses).where(
            FeedbackResponses.survey_id == survey_id, func.json_typeof(raw) == "array")) or 0)
    else:
        v = _answer(q["key"])
        rows = (await session.execute(
            select(v, func.count()).where(FeedbackResponses.survey_id == survey_id, v.isnot(None)).group_by(v))).all()
        answered = sum(int(n) for _, n in rows)
    got = {str(o): int(n) for o, n in rows}
    return {"key": q["key"], "label": q.get("label"), "multiple": bool(q.get("multiple")), "answered": answered,
            "options": [{"option": o, "count": got.get(o, 0)} for o in (q.get("options") or [])]}


def _text_keys(questions: list) -> list[dict]:
    return [q for q in questions if isinstance(q, dict) and q.get("kind") == "text" and q.get("key")]


async def latest_quotes(session, survey: FeedbackSurveys, limit: int, offset: int = 0, key: Optional[str] = None) -> list[dict]:
    """The latest text answers as quotes: [{response_id, key, text, name, session, submitted_at, show_on_club_page}]."""
    questions = list(survey.questions or [])
    texts = [q for q in _text_keys(questions) if key is None or q["key"] == key]
    if not texts:
        return []
    sessions = await _sessions(session, questions)
    out = []
    for q in texts:
        v = _answer(q["key"])
        rows = (await session.execute(
            select(FeedbackResponses.id, func.left(v, QUOTE_CHARS if key is None else 2000), FeedbackResponses.submitted_at,
                   FeedbackResponses.show_on_club_page, FeedbackResponses.shown_key, EventRegistrationsLink.full_name,
                   FeedbackResponses.show_name, FeedbackResponses.themes)
            .join(EventRegistrationsLink, EventRegistrationsLink.id == FeedbackResponses.registration_id)
            .where(FeedbackResponses.survey_id == survey.id, v.isnot(None))
            .order_by(FeedbackResponses.submitted_at.desc(), FeedbackResponses.id.desc()).offset(offset).limit(limit)
        )).all()
        for rid, text, at, shown, shown_key, name, show_name, themes in rows:
            out.append({"response_id": str(rid), "key": q["key"], "text": text,
                        "name": shown_name(name) if show_name else None, "name_shown": bool(show_name),
                        "session": sessions.get(q.get("session_id")) if q.get("session_id") else None,
                        "submitted_at": at, "show_on_club_page": bool(shown) and (shown_key or q["key"]) == q["key"],
                        # Batch 13 (F1.4): the answer's theme (feedback_themes), null until labelled.
                        "theme": (themes or {}).get(q["key"]) if isinstance(themes, dict) else None})
    out.sort(key=lambda x: x["submitted_at"], reverse=True)
    return out[:limit]


async def set_shown(session, event: Events, response_id: UUID, *, show: bool, key: Optional[str]) -> dict:
    from app.api.live.service import survey_of

    survey = await survey_of(session, event)
    r = await session.scalar(select(FeedbackResponses).where(
        FeedbackResponses.id == response_id, FeedbackResponses.survey_id == survey.id).with_for_update())
    if r is None:
        raise CustomHTTPException(404, message="No such response on this event's survey.", error_code="RESPONSE_NOT_FOUND")
    texts = [q["key"] for q in _text_keys(list(survey.questions or [])) if (r.answers or {}).get(q["key"])]
    if show:
        pick = key or (texts[0] if texts else None)
        if pick is None or pick not in texts:
            raise CustomHTTPException(422, message="Only a written answer can be shown on the club page.", error_code="NOTHING_TO_QUOTE")
        r.show_on_club_page, r.shown_key, r.shown_at = True, pick, _now()
    else:
        r.show_on_club_page, r.shown_key, r.shown_at = False, None, None
    await session.commit()
    return {"response_id": str(r.id), "show_on_club_page": r.show_on_club_page, "key": r.shown_key,
            "shown_at": r.shown_at}


def _cursor(before: Optional[str]):
    if not before:
        return None
    try:
        at, _, ident = before.replace(" ", "+").rpartition("|")
        return datetime.fromisoformat(at), UUID(ident)
    except ValueError:
        raise CustomHTTPException(422, message="before is the next_before of the last page.", error_code="INVALID_CURSOR") from None


async def club_reviews(session, club_id: int, *, before: Optional[str], limit: int) -> dict:
    """The reviews a club chose to show, newest chosen first."""
    from app.api.closeout.models import EventStatus

    R = FeedbackResponses
    where = [Events.club_id == club_id, Events.is_deleted == False, R.show_on_club_page == True,  # noqa: E712
             sa.or_(Events.lifecycle.is_(None), Events.lifecycle.notin_([EventStatus.draft, EventStatus.cancelled]))]
    cur = _cursor(before)
    if cur:
        where.append(sa.tuple_(R.shown_at, R.id) < sa.tuple_(sa.literal(cur[0]), sa.literal(cur[1])))
    rows = (await session.execute(
        select(R.id, R.answers, R.shown_key, R.shown_at, EventRegistrationsLink.full_name, Events.id, Events.name, Events.slug,
               FeedbackSurveys.questions, R.show_name)
        .join(FeedbackSurveys, FeedbackSurveys.id == R.survey_id).join(Events, Events.id == FeedbackSurveys.event_id)
        .join(EventRegistrationsLink, EventRegistrationsLink.id == R.registration_id)
        .where(*where).order_by(R.shown_at.desc(), R.id.desc()).limit(limit + 1)
    )).all()
    more = len(rows) > limit
    rows = rows[:limit]
    items = []
    for rid, answers, key, at, name, eid, ename, eslug, questions, show_name in rows:
        answers = answers or {}
        qs = [q for q in (questions or []) if isinstance(q, dict)]
        q = next((q for q in qs if q.get("key") == key), {})
        rating = next((answers.get(x["key"]) for x in qs if x.get("kind") == "rating" and isinstance(answers.get(x["key"]), int)), None)
        sessions = await _sessions(session, [q]) if q.get("session_id") else {}
        items.append({"id": str(rid), "quote": str(answers.get(key) or "")[:1000], "rating": rating,
                      "name": short_name(name) if show_name else "A guest",
                      "event": {"id": eid, "name": ename, "slug": eslug},
                      "session": sessions.get(q.get("session_id")) if q.get("session_id") else None, "shown_at": at})
    nxt = f"{rows[-1][3].isoformat()}|{rows[-1][0]}" if more and rows else None
    return {"items": items, "next_before": nxt}


async def export(session, event: Events, fmt: str):
    """(path, filename, kind): every response, one row each, streamed to a temp file."""
    from app.api.live.service import survey_of
    from app.core.utils import spreadsheet
    from app.core.utils.csv_export import write_csv

    survey = await survey_of(session, event)
    questions = [q for q in (survey.questions or []) if isinstance(q, dict) and q.get("key")]
    sessions = await _sessions(session, questions)

    def label(q):
        s = sessions.get(q.get("session_id")) if q.get("session_id") else None
        return f"{q.get('label')} ({s['title']})" if s else q.get("label")

    # Anonymous to clubs (batch 8): no email; a name only where the guest chose to show it.
    headers = ["Submitted at", "Name (if shared)"] + [label(q) for q in questions]

    async def rows():
        stmt = (select(FeedbackResponses.submitted_at, EventRegistrationsLink.full_name, FeedbackResponses.show_name,
                       FeedbackResponses.answers)
                .join(EventRegistrationsLink, EventRegistrationsLink.id == FeedbackResponses.registration_id)
                .where(FeedbackResponses.survey_id == survey.id)
                .order_by(FeedbackResponses.submitted_at, FeedbackResponses.id)
                .execution_options(yield_per=EXPORT_BATCH))
        result = await session.stream(stmt)
        async for at, name, show_name, answers in result:
            answers = answers or {}
            cells = []
            for q in questions:
                v = answers.get(q["key"])
                cells.append("; ".join(map(str, v)) if isinstance(v, list) else v)
            yield [at, (shown_name(name) if show_name else None), *cells]

    stem = f"feedback-{event.id}-{_now().date().isoformat()}"
    if fmt == "xlsx":
        path = await spreadsheet.write_xlsx(rows(), title="Feedback", headers=headers)
        return path, f"{stem}.xlsx", "xlsx"
    path = await write_csv(rows(), headers=headers, prefix="feedback-")
    return path, f"{stem}.csv", "csv"
