"""Turn a shared-inbox mail thread or a WhatsApp chat into a support case (G6).

The case is opened with the support desk's own `open_case` (timers, number,
assignee, audit), its first message the thread's last few messages from the
person (MAX_LINES, oldest first), and the thread keeps the case's id
(`support_case_id`), so a second click opens the same case rather than a
duplicate: the row is locked while this runs. A case that was merged is
followed to the one it went into. The case's `context` says where it came
from ({source, thread_id | conversation_id, mailbox}).

The person: the mail's sender (or the chat's profile name), matched to an
account by address when one exists (indexed on lower(btrim(email))).
WhatsApp chats open as channel "manual" (the desk's channels are app, web,
dashboard, email and manual).
"""
from __future__ import annotations

from typing import Optional

import sqlalchemy as sa
from sqlalchemy import select

from app.api.support import cases, teams, text
from app.response import CustomHTTPException

MAX_LINES = 10
MAX_BODY = 20000


async def _existing(session, case_id: Optional[int]):
    if not case_id:
        return None
    case = await session.get(cases.SupportCases, case_id)
    return await cases.follow_merges(session, case) if case is not None else None


async def _user_by_email(session, email: Optional[str]):
    from app.api.users.models import Users

    if not email:
        return None
    return await session.scalar(select(Users).where(
        sa.func.lower(sa.func.btrim(Users.email)) == email.strip().lower(), Users.is_deleted == False  # noqa: E712
    ).limit(1))


async def from_mail(session, admin, thread_id: int, *, topic: Optional[str], priority: Optional[str], request=None) -> tuple:
    from app.api.platform_mail.models import PlatformMailMessages, PlatformMailThreads

    rights = await teams.rights_of(session, admin)
    rights.require("log a case", support=True)
    thread = await session.scalar(select(PlatformMailThreads).where(PlatformMailThreads.id == thread_id).with_for_update())
    if thread is None:
        raise CustomHTTPException(404, message="There's no such mail thread.", error_code="THREAD_NOT_FOUND")
    found = await _existing(session, thread.support_case_id)
    if found is not None:
        return found, False
    rows = list(reversed((await session.scalars(
        select(PlatformMailMessages).where(PlatformMailMessages.thread_id == thread.id, PlatformMailMessages.direction == "in")
        .order_by(PlatformMailMessages.id.desc()).limit(MAX_LINES)
    )).all()))
    if not rows:
        raise CustomHTTPException(409, message="This thread has no mail from anyone to turn into a case.", error_code="NOTHING_INBOUND")
    last = rows[-1]
    body = "\n\n---\n\n".join(
        f"From {m.from_name or m.from_address or 'unknown'} ({(m.created_at.isoformat() if m.created_at else '')}):\n"
        f"{(m.text_body or m.snippet or '').strip()}" for m in rows)[:MAX_BODY]
    user = await _user_by_email(session, last.from_address)
    requester = (cases.Requester(kind="user", user_id=user.id, email=user.email, name=last.from_name or user.full_name)
                 if user else cases.Requester(kind="guest", email=(last.from_address or "").lower() or None,
                                               name=last.from_name or last.from_address or "Unknown"))
    case, _ = await cases.open_case(
        session, requester=requester, topic=topic, subject=thread.subject, body_text=text.mask_cards(body), channel="email",
        priority=priority, links={"user_id": user.id} if user else {}, actor=admin,
        context={"source": "platform_mail", "thread_id": thread.id, "mailbox": thread.mailbox},
        assignee_id=admin.id if rights.support else None, assign=not rights.support, topic_required=False,
    )
    thread.support_case_id = case.id
    await cases.audit(session, admin, "case.from_mail", case, f"Case #{case.number} from {thread.mailbox}@ thread #{thread.id}",
                      request=request)
    return case, True


async def from_whatsapp(session, admin, conversation_id: int, *, topic: Optional[str], priority: Optional[str], request=None) -> tuple:
    from app.api.platform_whatsapp.models import PlatformWaConversations, PlatformWaMessages

    rights = await teams.rights_of(session, admin)
    rights.require("log a case", support=True)
    conv = await session.scalar(select(PlatformWaConversations).where(PlatformWaConversations.id == conversation_id).with_for_update())
    if conv is None:
        raise CustomHTTPException(404, message="There's no such chat.", error_code="CHAT_NOT_FOUND")
    found = await _existing(session, conv.support_case_id)
    if found is not None:
        return found, False
    rows = list(reversed((await session.scalars(
        select(PlatformWaMessages).where(PlatformWaMessages.conversation_id == conv.id, PlatformWaMessages.direction == "in")
        .order_by(PlatformWaMessages.at.desc(), PlatformWaMessages.id.desc()).limit(MAX_LINES)
    )).all()))
    if not rows:
        raise CustomHTTPException(409, message="This chat has no message from them to turn into a case.", error_code="NOTHING_INBOUND")
    who = conv.profile_name or conv.wa_id or "WhatsApp contact"
    body = "\n".join(f"[{m.at.isoformat() if m.at else ''}] {(m.body or f'({m.type})').strip()}" for m in rows)[:MAX_BODY]
    links = {}
    if conv.about_club_id:
        links["club_id"] = conv.about_club_id
    if conv.about_event_id:
        links["event_id"] = conv.about_event_id
    case, _ = await cases.open_case(
        session, requester=cases.Requester(kind="guest", name=who), topic=topic, subject=f"WhatsApp from {who}",
        body_text=text.mask_cards(body), channel="manual", priority=priority, links=links, actor=admin,
        context={"source": "platform_whatsapp", "conversation_id": conv.id, "wa_id": conv.wa_id},
        assignee_id=admin.id if rights.support else None, assign=not rights.support, topic_required=False,
    )
    conv.support_case_id = case.id
    await cases.audit(session, admin, "case.from_whatsapp", case, f"Case #{case.number} from WhatsApp chat #{conv.id}", request=request)
    return case, True
