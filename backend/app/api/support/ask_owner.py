"""Ask an owner (batch 4 A): someone on the desk asks one admin owner about a
case. The owner hears in their own bell (an alert only they see) and by mail;
the case keeps the question as an internal note, and the audit log the ask.
"""
from __future__ import annotations

from app.api.admin_alerts.models import AdminNotifications
from app.api.support import cases, mail
from app.api.support.models import NOTE, SupportCases
from app.core import jobs
from app.core.auth.permissions import owners
from app.response import CustomHTTPException

KIND = "owner_asked"


async def ask(session, case: SupportCases, admin, owner_id: int, question: str, request=None) -> dict:
    question = question.strip()
    if not question:
        raise CustomHTTPException(422, message="Write the question first.", error_code="EMPTY_MESSAGE",
                                  errors={"field": "question"})
    owner = next((o for o in await owners(session) if o["id"] == owner_id), None)
    if owner is None:
        raise CustomHTTPException(422, message="That person is not an owner.", error_code="NOT_AN_OWNER",
                                  errors={"field": "owner_id"})
    if case.purged_at is not None:
        raise CustomHTTPException(409, message="This case's messages were deleted (retention); open a new one.",
                                  error_code="CASE_PURGED")
    note = await cases.add_message(
        session, case, NOTE, body_text=f"Asked {owner['name']}: {question}", author_user_id=admin.id,
        author_name=admin.full_name, touch_status=False,
    )
    alert = AdminNotifications(
        kind=KIND, title=f"{admin.full_name or 'The desk'} asked you about case #{case.number}"[:200],
        body=question, for_admin_id=owner["id"],
        data={"case_id": case.id, "case_number": case.number, "asked_by": admin.id, "asked_by_name": admin.full_name,
              "message_id": note.id},
    )
    session.add(alert)
    await session.flush()
    await jobs.enqueue(session, mail.ASK_OWNER_JOB, {
        "alert_id": alert.id, "owner_id": owner["id"], "case_id": case.id, "case_number": case.number,
        "subject": case.subject, "question": question, "asked_by_name": admin.full_name,
    }, dedupe_key=f"support-ask-owner:{alert.id}")
    # The audit keeps who asked whom, never the words (the case has them).
    await cases.audit(session, admin, "case.ask_owner", case, f"Asked {owner['name']} about case #{case.number}",
                      {"owner_id": owner["id"], "alert_id": alert.id, "message_id": note.id}, request=request)
    return {"alert_id": alert.id, "message_id": note.id, "owner": {"id": owner["id"], "name": owner["name"]}}
