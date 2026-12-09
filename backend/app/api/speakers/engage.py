"""A speaker's public page, batch 8 (owner decisions of 8 Dec):

- "Message the speaker": a signed-in app user writes; the message lands in
  the hosting club's inbox (club_mail_threads, folder inbox, tagged with
  `speaker_profile_id`) with the sender's address as reply-to, so the club
  answers from Mail as with any mail. The speaker's own address is never
  shown or used. Rate-limited per account at the route.
- The speaker's rating: the average of the 1-5 "rating" answers of the
  feedback questions tied to sessions they spoke at (agenda items of their
  events whose speaker is their name), else, when no session of theirs was
  rated, of the star ratings of the events they spoke at. With a count; not
  shown (null) under MIN_RATINGS.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import Float, cast, func, select

from app.response import CustomHTTPException

MIN_RATINGS = 3
_RATING_RE = "^[1-5]$"
#: Batch 9: speaker messages mailed to the owner of a club without Mail, at
#: most this many per club in 24 hours (the rest wait in the inbox).
OWNER_MAILS_PER_DAY = 10


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _names(profile, copies: list[str]) -> set[str]:
    return {" ".join(n.split()).lower() for n in [profile.name, *copies] if n and n.strip()}


async def rating(session, profile, talks: list[dict]) -> Optional[dict]:
    """{average, count, source: sessions|events} over the speaker's past
    public talks; None when fewer than MIN_RATINGS ratings."""
    from app.api.agenda.models import AgendaItems
    from app.api.events.models import EventRatingsLink, EventSpeakers
    from app.api.live.models import FeedbackResponses, FeedbackSurveys

    now = _now()
    event_ids = sorted({t["event_id"] for t in talks if t.get("ends_at") and t["ends_at"] <= now})
    if not event_ids:
        return None
    copies = [n for n, in (await session.execute(
        select(EventSpeakers.name).where(EventSpeakers.speaker_profile_id == profile.id, EventSpeakers.event_id.in_(event_ids),
                                         EventSpeakers.is_deleted == False)  # noqa: E712
    )).all()]
    names = _names(profile, copies)
    sessions = {str(i) for i, in (await session.execute(
        select(AgendaItems.id).where(AgendaItems.event_id.in_(event_ids),
                                     func.lower(func.regexp_replace(func.trim(AgendaItems.speaker), r"\s+", " ", "g")).in_(names))
    )).all()} if names else set()
    total, count = 0.0, 0
    if sessions:
        for survey_id, questions in (await session.execute(
            select(FeedbackSurveys.id, FeedbackSurveys.questions).where(FeedbackSurveys.event_id.in_(event_ids))
        )).all():
            keys = [q["key"] for q in (questions or []) if isinstance(q, dict) and q.get("kind") == "rating"
                    and q.get("session_id") in sessions and q.get("key")]
            for key in keys:
                v = func.json_extract_path_text(FeedbackResponses.answers, key)
                avg, n = (await session.execute(
                    select(func.avg(cast(v, Float)), func.count()).where(FeedbackResponses.survey_id == survey_id, v.op("~")(_RATING_RE))
                )).one()
                if n:
                    total += float(avg) * int(n)
                    count += int(n)
    source = "sessions"
    if not count:
        source = "events"
        avg, n = (await session.execute(
            select(func.avg(EventRatingsLink.rating), func.count())
            .where(EventRatingsLink.event_id.in_(event_ids), EventRatingsLink.is_deleted == False)  # noqa: E712
        )).one()
        total, count = (float(avg) * int(n) if n else 0.0), int(n or 0)
    if count < MIN_RATINGS:
        return None
    return {"average": round(total / count, 1), "count": count, "source": source}


async def message(session, profile, talks: list[dict], user, *, body: str, subject: Optional[str], event_id: Optional[int]) -> dict:
    """Keeps the message in the club's inbox and rings the club's bell.
    The club: the event named (one of the speaker's), else their latest."""
    from app.api.club_alerts.service import notify
    from app.api.club_mailbox import alerts, mail, sanitise, threads
    from app.api.club_mailbox.models import IN, INBOX, RECEIVED, ClubMailMessages, ClubMailThreads

    if event_id is not None:
        talk = next((t for t in talks if t["event_id"] == event_id), None)
        if talk is None:
            raise CustomHTTPException(404, message="This speaker isn't on that event.", error_code="SPEAKER_NOT_ON_EVENT")
    else:
        talk = talks[0] if talks else None
    if talk is None or not (talk.get("club") or {}).get("id"):
        raise CustomHTTPException(422, message="There is no club to pass this on to yet.", error_code="NO_HOSTING_CLUB")
    club_id = int(talk["club"]["id"])
    email = (getattr(user, "email", None) or "").strip()
    if not email:
        raise CustomHTTPException(422, message="Add an email to your account so the club can answer you.", error_code="EMAIL_NEEDED")
    sender = (getattr(user, "full_name", None) or "").strip() or email.split("@")[0]
    title = " ".join((subject or "").split())[:120] or f"A message for {profile.name}"
    subject_line = f"For {profile.name}: {title}"[:300]
    text = (body or "").strip()[:4000]
    lead = f"{sender} wrote to {profile.name} from the MyOtherApp app, about {talk.get('event_name') or 'their talk'}.\n\n"
    now = _now()
    thread = ClubMailThreads(club_id=club_id, folder=INBOX, subject=subject_line, subject_key=threads.subject_key(subject_line) or None,
                             participants=[email], speaker_profile_id=profile.id)
    session.add(thread)
    await session.flush()
    msg = ClubMailMessages(
        club_id=club_id, thread_id=thread.id, direction=IN, status=RECEIVED, provider="app",
        from_address=email, from_name=sender[:200], reply_to=email, to_addresses=[], subject=subject_line,
        text_body=lead + text, snippet=sanitise.snippet(lead + text) or None, unread=True, sent_at=now, created_at=now,
        verdicts={"source": "speaker_message", "speaker_profile_id": profile.id, "event_id": talk["event_id"], "user_id": user.id},
    )
    session.add(msg)
    await session.flush()
    await mail.recount(session, thread)
    await alerts.sync_thread(session, club_id, thread.id, arrived=True)
    await notify(session, club_id, "speaker_message", title=f"New message for {profile.name}"[:200], body=title,
                 link=f"/mail?speaker_id={profile.id}", data={"thread_id": thread.id, "speaker_profile_id": profile.id},
                 dedupe_key=f"speaker_message:{thread.id}")
    emailed = await email_owner_without_mail(session, club_id, thread.id, profile_name=profile.name, sender=sender, email=email,
                                             about=talk.get("event_name"), subject=title, text=text, now=now)
    if emailed:
        msg.verdicts = {**(msg.verdicts or {}), "owner_emailed": True}
    await session.commit()
    return {"sent": True, "club": {"id": club_id, "name": talk["club"].get("name")}, "event_id": talk["event_id"]}


async def club_has_mail(session, club_id: int) -> bool:
    """Whether the club can read its inbox: mailboxes are open and its plan has Mail."""
    from app.api.club_mailbox import service as mailbox

    return mailbox.on() and await mailbox.club_plan_allows(session, club_id)


async def email_owner_without_mail(session, club_id: int, thread_id: int, *, profile_name: str, sender: str, email: str,
                                   about: Optional[str], subject: str, text: str, now: datetime) -> bool:
    """Batch 9 (owner's call, 9 Dec): a club without Mail cannot read its
    inbox yet, so the message is also mailed to the club's owner, through the
    mail queue (`admin.owner_mail`, retried) -- at most OWNER_MAILS_PER_DAY a
    club in 24 hours, counted on ix_club_mail_threads_speaker. The thread is
    kept either way. The caller commits; True when a mail was queued."""
    from datetime import timedelta

    from app.api.admin_console.owner_mail import MAIL_JOB
    from app.api.club_mailbox.models import ClubMailThreads as T
    from app.api.subscriptions.notices import owner_address
    from app.core import jobs

    if await club_has_mail(session, club_id):
        return False
    recent = int(await session.scalar(
        select(func.count()).select_from(T).where(T.club_id == club_id, T.speaker_profile_id.isnot(None),
                                                  T.last_message_at >= now - timedelta(hours=24), T.id != thread_id)
    ) or 0)
    if recent >= OWNER_MAILS_PER_DAY:
        return False
    to = await owner_address(session, club_id)
    if not to:
        return False
    from app.config import settings

    paragraphs = [
        f"{sender} ({email}) wrote to {profile_name}, who spoke at {about or 'one of your events'}, from the MyOtherApp app:",
        text,
        f"To answer, reply to {email}. MyOtherApp never gives out the speaker's own address.",
    ]
    await jobs.enqueue(session, MAIL_JOB, {
        "to": to, "subject": f"A message for {profile_name}: {subject}"[:200], "paragraphs": paragraphs,
        "footer": ("You get these by email because your club has no Mail plan yet. With Mail they arrive in your club inbox "
                   f"({settings.PUBLIC_WEB_URL.rstrip('/')}/mail)."),
    }, dedupe_key=f"speaker-owner-mail:{thread_id}")
    return True

