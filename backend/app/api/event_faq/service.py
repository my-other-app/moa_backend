"""An event's FAQ (batch 5, item 4). The club saves the whole ordered list
at once (PUT), as the dashboard edits it; at most MAX_ITEMS, so the list is
one bounded read (no paging needed: 30 rows at most)."""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import delete, select

from app.api.event_faq.models import EventFaqs

MAX_ITEMS = 30
MAX_QUESTION = 300
MAX_ANSWER = 3000


def out(r: EventFaqs) -> dict:
    return {"id": r.id, "question": r.question, "answer": r.answer}


async def list_for(session, event_id: int) -> list[dict]:
    rows = (await session.scalars(
        select(EventFaqs).where(EventFaqs.event_id == event_id).order_by(EventFaqs.position, EventFaqs.id).limit(MAX_ITEMS)
    )).all()
    return [out(r) for r in rows]


async def replace(session, event_id: int, items: list, *, actor=None) -> list[dict]:
    """The list as given, in that order; blank pairs dropped. The caller has checked the club's access."""
    now = datetime.now(timezone.utc)
    clean = []
    for it in items:
        q, a = " ".join((it.question or "").split()), (it.answer or "").strip()
        if q and a:
            clean.append((q[:MAX_QUESTION], a[:MAX_ANSWER]))
    await session.execute(delete(EventFaqs).where(EventFaqs.event_id == event_id))
    session.add_all([EventFaqs(event_id=event_id, position=i, question=q, answer=a, created_at=now, updated_at=now) for i, (q, a) in enumerate(clean)])
    await session.flush()
    result = await list_for(session, event_id)
    await session.commit()
    return result
