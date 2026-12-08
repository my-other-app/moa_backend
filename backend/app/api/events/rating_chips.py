""""What stood out?" chips on an event's star rating (batch 8, D11).

Nothing like it existed (event_ratings_link had a rating and a review only).
A fixed list per kind of event is enough (owner, 8 Dec): an event with a
competition (hackathon), an online event, a workshop (its category's name),
or any other. The rater picks up to MAX_PICKS of its event's list; the
picks are kept on the rating (`tags`), and a club sees only their counts.
"""
from __future__ import annotations

from typing import Optional

MAX_PICKS = 5

COMPETITION = ("Problem statements", "Mentors", "Judging", "Organisation", "Venue", "Food", "Prizes")
ONLINE = ("Speakers", "Content", "Organisation", "Audio & video", "Q&A", "Networking")
WORKSHOP = ("Trainer", "Hands-on", "Content", "Pace", "Materials", "Venue")
DEFAULT = ("Speakers", "Content", "Organisation", "Venue", "Networking", "Food", "Swag")


def kind_of(*, is_online: bool, category: Optional[str], has_competition: bool) -> str:
    if has_competition:
        return "competition"
    if is_online:
        return "online"
    if category and "workshop" in category.lower():
        return "workshop"
    return "default"


CHIPS = {"competition": COMPETITION, "online": ONLINE, "workshop": WORKSHOP, "default": DEFAULT}


async def chips_for(session, event) -> list[str]:
    from sqlalchemy import select

    from app.api.competitions.models import Competitions
    from app.api.events.models import EventCategories

    category = await session.scalar(select(EventCategories.name).where(EventCategories.id == event.category_id)) \
        if getattr(event, "category_id", None) else None
    has_competition = bool(await session.scalar(
        select(Competitions.id).where(Competitions.event_id == event.id, Competitions.enabled == True)))  # noqa: E712
    return list(CHIPS[kind_of(is_online=bool(getattr(event, "is_online", False)), category=category, has_competition=has_competition)])


def clean(picked: Optional[list], allowed: list[str]) -> list[str]:
    """The picks on the event's list, in its order, at most MAX_PICKS; 422 for one not on it."""
    from app.response import CustomHTTPException

    picked = [" ".join(str(p).split()) for p in (picked or []) if str(p).strip()]
    unknown = [p for p in picked if p not in allowed]
    if unknown:
        raise CustomHTTPException(422, message=f"Not one of this event's choices: {', '.join(unknown[:3])}", error_code="UNKNOWN_CHIP")
    out = [c for c in allowed if c in picked]
    if len(out) > MAX_PICKS:
        raise CustomHTTPException(422, message=f"Pick at most {MAX_PICKS}.", error_code="TOO_MANY_CHIPS")
    return out
