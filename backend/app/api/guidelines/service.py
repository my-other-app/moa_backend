"""Per-event guidelines with an "I agree" step at registration (batch 4).

An event with `guidelines_agreement` on and guidelines written asks every
registration (and registration request) to tick "I agree"
(`agrees_to_guidelines`); without it, 422 GUIDELINES_NOT_AGREED. Each
agreement is kept with its time and a hash of the text agreed to. A request
confirmed later carries its agreement to the registration it becomes.
"""
from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import and_, or_, select, update
from sqlalchemy.dialects.postgresql import insert

from app.api.guidelines.models import GuidelineAgreements
from app.response import CustomHTTPException


def required(event) -> bool:
    return bool(getattr(event, "guidelines_agreement", False)) and bool((getattr(event, "event_guidelines", None) or "").strip())


def text_hash(event) -> str:
    return hashlib.sha256((event.event_guidelines or "").strip().encode("utf-8")).hexdigest()[:16]


def check(event, agreed: bool) -> None:
    if required(event) and not agreed:
        raise CustomHTTPException(
            422, message="Please read and agree to the event's guidelines to register.",
            error_code="GUIDELINES_NOT_AGREED", errors={"agrees_to_guidelines": "required"},
        )


async def record(session, event, *, email: str, user_id: Optional[int] = None, registration_id=None, request_id=None) -> None:
    """Kept once per registration or request (a form sent again keeps the first). Commits."""
    if not required(event) or (registration_id is None and request_id is None):
        return
    import uuid

    registration_id = uuid.UUID(str(registration_id)) if registration_id is not None else None
    request_id = uuid.UUID(str(request_id)) if request_id is not None else None
    stmt = insert(GuidelineAgreements).values(
        event_id=event.id, registration_id=registration_id, request_id=request_id, user_id=user_id,
        email=(email or "").strip().lower()[:100], guidelines_hash=text_hash(event), agreed_at=datetime.now(timezone.utc),
    )
    if registration_id is not None:
        stmt = stmt.on_conflict_do_nothing(index_elements=["registration_id"], index_where=GuidelineAgreements.registration_id.isnot(None))
    else:
        stmt = stmt.on_conflict_do_nothing(index_elements=["request_id"], index_where=GuidelineAgreements.request_id.isnot(None))
    await session.execute(stmt)
    await session.commit()


async def carry_to_registration(session, request_id, registration_id) -> None:
    """A confirmed request's agreement is its registration's. Flushed; the caller commits."""
    if request_id is None or registration_id is None:
        return
    await session.execute(
        update(GuidelineAgreements).where(
            GuidelineAgreements.request_id == request_id, GuidelineAgreements.registration_id.is_(None),
        ).values(registration_id=registration_id).execution_options(synchronize_session=False)
    )


def _cursor(at: datetime, rid) -> str:
    return f"{at.isoformat()}|{rid}"


async def agreements(session, event_id: int, *, after: Optional[str], limit: int) -> dict:
    q = select(GuidelineAgreements).where(GuidelineAgreements.event_id == event_id)
    if after:
        try:
            at, rid = after.replace(" ", "+").rsplit("|", 1)
            at_dt = datetime.fromisoformat(at)
        except ValueError:
            raise CustomHTTPException(422, message="That page link is not valid.", error_code="BAD_CURSOR") from None
        q = q.where(or_(GuidelineAgreements.agreed_at < at_dt,
                        and_(GuidelineAgreements.agreed_at == at_dt, GuidelineAgreements.id < rid)))
    rows = list((await session.scalars(
        q.order_by(GuidelineAgreements.agreed_at.desc(), GuidelineAgreements.id.desc()).limit(limit + 1)
    )).all())
    more = len(rows) > limit
    rows = rows[:limit]
    return {
        "items": [
            {"id": r.id, "registration_id": r.registration_id, "request_id": r.request_id, "email": r.email,
             "guidelines_hash": r.guidelines_hash, "agreed_at": r.agreed_at}
            for r in rows
        ],
        "next": _cursor(rows[-1].agreed_at, rows[-1].id) if more and rows else None,
    }
