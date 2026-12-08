""""Email owner" from the admin's plans page (batch 4 G, M3/G12): a plain
mail from the team to the address a club's owner signs in with.

A job (`admin.owner_mail`), written with the audit line, so a provider
outage is retried and nothing goes for a request rolled back. The audit keeps
the subject and the length, never the words.
"""
from __future__ import annotations

import asyncio
import uuid

from app.core import jobs
from app.core.auth.permissions import MANAGE_MONEY, MODERATE, can
from app.response import CustomHTTPException

MAIL_JOB = "admin.owner_mail"


def ensure_may(admin) -> None:
    """Anyone who moderates (Support, Content) or moves money (Finance): the
    plans page is their work. A viewer reads it only."""
    if not (can(admin, MODERATE) or can(admin, MANAGE_MONEY)):
        raise CustomHTTPException(403, message="Your admin role cannot email clubs", error_code="INSUFFICIENT_ADMIN_ROLE")


def paragraphs(message: str) -> list[str]:
    return [p.strip() for p in message.replace("\r\n", "\n").split("\n\n") if p.strip()]


async def email_owner(session, admin, club_id: int, *, subject: str, message: str, request=None) -> dict:
    """The caller commits."""
    from app.api.audit import service as audit
    from app.api.clubs.models import Clubs
    from app.api.subscriptions.notices import owner_address
    from sqlalchemy import select

    ensure_may(admin)
    subject, parts = subject.strip(), paragraphs(message)
    if not subject or not parts:
        raise CustomHTTPException(422, message="Write a subject and a message.", error_code="EMPTY_MESSAGE")
    name = await session.scalar(select(Clubs.name).where(Clubs.id == club_id, Clubs.is_deleted == False))  # noqa: E712
    if name is None:
        raise CustomHTTPException(404, message="Club not found", error_code="CLUB_NOT_FOUND")
    to = await owner_address(session, club_id)
    if not to:
        raise CustomHTTPException(409, message="This club's owner has no email address.", error_code="NO_OWNER_EMAIL")
    ref = uuid.uuid4().hex
    await jobs.enqueue(session, MAIL_JOB, {
        "to": to, "subject": subject, "paragraphs": parts,
        "footer": f"Sent by {admin.full_name or 'the MyOtherApp team'} from the MyOtherApp team. Reply to this mail to answer.",
    }, dedupe_key=f"admin-owner-mail:{ref}")
    await audit.record(session, actor=admin, action="club.email_owner", entity_type="club", entity_id=club_id,
                       summary=f"Emailed the owner of {name}: {subject}"[:255],
                       details={"subject": subject, "chars": len(message), "ref": ref}, request=request)
    return {"club_id": club_id, "to": to, "queued": True}


@jobs.handler(MAIL_JOB, max_attempts=6, timeout=60.0, priority=jobs.HIGH)
async def _mail(payload: dict) -> None:
    from app.api.subscriptions import notices

    await asyncio.to_thread(notices.send, payload["to"], payload["subject"], list(payload.get("paragraphs") or []),
                            None, payload.get("footer"))
