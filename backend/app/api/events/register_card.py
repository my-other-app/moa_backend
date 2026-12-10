"""The three lines of the website's "Needs approval" register card (batch 15):

- `decide_by`: when applicants hear back ("You'll hear by Mon 25 Jan"), the
  club's own setting (events.decide_by); null when the club set none.
- `team_max`: the most people on a team ("team of up to 4"). Teams exist
  only through the event's competition (app/api/competitions), so this is
  `competitions.team_max` while the competition is enabled; null otherwise
  (no competition, or switched off). Nothing else in the schema has a team size.
- `questions_count`: how many registration questions an applicant sees when
  the form opens ("3 short questions"). The rule: the questions shown with
  no answers given yet, by the same visibility the form itself uses
  (questions.visibility with no answers). A question with `show_if` is
  hidden until its parent is answered a certain way, so it is never
  counted; every question without one is, whatever its type and whether or
  not it is required.

Sent on GET /events/info/{id} (the app, and the website's register form) and
GET /discover/events/{ref} (the website's event page)."""
from __future__ import annotations

from typing import Optional

from sqlalchemy import select

from app.api.events import questions


def questions_count(form) -> int:
    """The questions an applicant sees at the start (see the module's rule)."""
    return sum(1 for shown in questions.visibility(form or [], {}).values() if shown)


async def team_max(session, event_id: Optional[int]) -> Optional[int]:
    """The enabled competition's team size cap, or None."""
    if event_id is None:
        return None
    from app.api.competitions.models import Competitions

    return await session.scalar(
        select(Competitions.team_max).where(Competitions.event_id == int(event_id), Competitions.enabled == True)  # noqa: E712
    )


async def fields(session, event_id: Optional[int], decide_by, form) -> dict:
    """{decide_by, team_max, questions_count} for one event."""
    return {
        "decide_by": decide_by,
        "team_max": await team_max(session, event_id),
        "questions_count": questions_count(form),
    }
