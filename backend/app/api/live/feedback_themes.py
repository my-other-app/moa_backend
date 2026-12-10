"""A theme on each written survey answer (batch 13, Figma F1.4): "Schedule",
"Queues", "Food & breaks" and so on, for the results' grouped quotes.

A cheap keyword grouper, no AI call: each theme is a list of words; the
answer takes the theme with the most hits (ties to the earlier theme), and
"Praise" only when nothing else matched. An answer that matches nothing is
"Other". English only, and plain words: it is a first sort for the club, not
a judgement.

Kept on the response (`feedback_responses.themes`, {question key: label},
and `themes_at`):

- a new or changed answer is labelled where it is saved (service.save_answers);
- the answers from before (and any the save missed) are labelled by the
  feedback sweep, BACKLOG_BATCH at a time, oldest first, on
  ix_feedback_responses_unthemed;
- `themes_at` is set even when there is no written answer, so the backlog
  is read once.

`source` is "keywords" for all of them. A labeller that asks the club's AI
(its own Gemini key) can write "ai" later without a schema change; none does
in this batch.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import func, select, update

from app.api.live.models import FeedbackResponses, FeedbackSurveys

SOURCE = "keywords"
OTHER = "Other"
PRAISE = "Praise"
BACKLOG_BATCH = 200


def _w(*words: str) -> re.Pattern:
    return re.compile(r"\b(?:" + "|".join(words) + r")\b", re.IGNORECASE)


#: In order: a tie goes to the earlier theme.
THEMES: list[tuple[str, re.Pattern]] = [
    ("Schedule", _w(r"schedul\w*", r"timings?", r"delay\w*", "late", "on time", r"start(?:ed|ing|s)?", r"overr?an", "ran over",
                    "agenda", "too long", r"punctual\w*", "time management", r"end(?:ed|s)? late", r"lengthy")),
    ("Queues", _w(r"queues?", r"lines?", r"wait(?:ed|ing)?", "registration desk", r"check[- ]?ins?", "entry", "entrance",
                  r"crowd(?:ed|s)?", "rush", r"gates?")),
    ("Food & breaks", _w("food", "lunch", r"snacks?", "tea", "coffee", "water", r"meals?", "dinner", "breakfast",
                         r"refreshments?", r"breaks?")),
    ("Venue", _w("venue", r"halls?", r"rooms?", r"seats?", "seating", "ac", r"air ?con\w*", "hot", "cold", "parking",
                 r"washrooms?", r"toilets?", "wifi", "wi-fi", "internet", "space", r"chairs?")),
    ("Sound & screen", _w("sound", "audio", r"mics?", "microphone", "projector", r"screens?", r"slides?", "visible",
                          "hear", "audible", "volume")),
    ("Speakers", _w(r"speakers?", r"talks?", r"sessions?", r"keynotes?", r"panels?", r"presenters?", r"mentors?")),
    ("Content", _w("content", r"topics?", r"workshops?", r"hands[- ]on", "technical", r"beginners?", "advanced", "depth",
                   r"learn\w*", "practical", r"examples?", r"demos?")),
    ("Organisation", _w(r"organi[sz]\w*", r"volunteers?", r"communicat\w*", r"announc\w*", "information", "info",
                        r"emails?", r"updates?", r"coordinat\w*", "management", "managed", r"instructions?")),
    ("Networking", _w(r"network\w*", r"connect\w*", "meet", "meeting people", "people", "community", r"friends?")),
    ("Swag", _w("swag", "goodies", r"t-?shirts?", r"merch\w*", r"stickers?", r"certificates?", r"prizes?")),
]
_PRAISE = _w("great", "awesome", "amazing", r"lov(?:e|ed|ely)", "excellent", "fantastic", "wonderful", "good", "nice",
             "enjoyed", r"thanks?", "thank you", "superb", "best", "perfect", "well done")

LABELS = [name for name, _ in THEMES] + [PRAISE, OTHER]


def label(text: Optional[str]) -> Optional[str]:
    """The theme of one answer; None for no answer."""
    text = (text or "").strip()
    if not text:
        return None
    best, hits = None, 0
    for name, pattern in THEMES:
        n = len(pattern.findall(text))
        if n > hits:
            best, hits = name, n
    if best is not None:
        return best
    return PRAISE if _PRAISE.search(text) else OTHER


def text_keys(questions) -> list[str]:
    return [q["key"] for q in (questions or []) if isinstance(q, dict) and q.get("kind") == "text" and q.get("key")]


def themes_for(questions, answers: dict) -> dict:
    """{question key: theme} for the written answers in `answers`."""
    out = {}
    for key in text_keys(questions):
        value = (answers or {}).get(key)
        got = label(value if isinstance(value, str) else None)
        if got is not None:
            out[key] = got
    return out


def _now() -> datetime:
    return datetime.now(timezone.utc)


async def label_backlog(session, limit: int = BACKLOG_BATCH) -> int:
    """Label up to `limit` responses not labelled yet, oldest first. Commits.
    The feedback sweep calls it each minute, inside its singleton lock."""
    rows = (await session.execute(
        select(FeedbackResponses.id, FeedbackResponses.answers, FeedbackSurveys.questions)
        .join(FeedbackSurveys, FeedbackSurveys.id == FeedbackResponses.survey_id)
        .where(FeedbackResponses.themes_at.is_(None))
        .order_by(FeedbackResponses.submitted_at, FeedbackResponses.id)
        .limit(limit)
    )).all()
    if not rows:
        return 0
    now = _now()
    for rid, answers, questions in rows:
        await session.execute(
            update(FeedbackResponses).where(FeedbackResponses.id == rid, FeedbackResponses.themes_at.is_(None))
            .values(themes=themes_for(questions, answers or {}), themes_at=now)
        )
    await session.commit()
    return len(rows)


async def counts(session, survey_id, key: str) -> list[dict]:
    """[{label, count}] for one text question, the most common first."""
    theme = FeedbackResponses.themes[key].astext
    rows = (await session.execute(
        select(theme, func.count()).where(FeedbackResponses.survey_id == survey_id, theme.isnot(None))
        .group_by(theme).order_by(func.count().desc(), theme)
    )).all()
    return [{"label": t, "count": int(n)} for t, n in rows]
