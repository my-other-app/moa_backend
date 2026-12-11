from datetime import datetime, timedelta, timezone
import io
import logging
from types import SimpleNamespace
from typing import Optional
from fastapi import Request, UploadFile
from sqlalchemy import and_, delete, exists, null, select, func
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload, joinedload
from sqlalchemy.dialects.postgresql import INTERVAL

from app.response import CustomHTTPException
from app.api.events import questions
from app.api.events import reschedule_mail  # noqa: F401 (registers its job, batch 6 A2)
from app.api.events.access import ensure_event_access
from app.api.events.schemas import (
    EventAdditionalDetail,
    EventCategoryCreate,
    EventEdit,
    EventSpeakerCreate,
)
from app.api.events.models import (
    MAX_EVENT_HOURS,
    EventCategories,
    EventFiles,
    EventInterestsLink,
    EventRegistrationsLink,
    Events,
    EventRatingsLink,
    EventSpeakers,
    ends_at_sql,
)
from app.api.closeout.models import LOCKED_STATUSES, EventStatus
from app.api.discover import geo
from app.api.clubs.models import ClubUsersLink, Clubs
from app.api.users.models import Users, UserProfiles
from app.core.validations.schema import validate_relations
from app.api.interests.models import Interests
from app.core import public_urls
from app.core.utils.keys import generate_slug
from app.api.slugs.service import event_slug_matches
from app.core.notifications.triggers import (
    notify_followers_of_new_event,
    notify_users_by_interest,
)


async def _tell_speaker_followers(session, event_id: int) -> None:
    """The people following one of the event's speakers hear of it once it
    is published (a job; once per event and person). Never in the way of the save."""
    from app.api.speakers import notify as speaker_notify

    try:
        await speaker_notify.queue_event(session, event_id)
    except Exception:  # noqa: BLE001 - the event is saved; telling followers is extra
        logging.getLogger(__name__).exception("queueing the speaker followers' push for event %s failed", event_id)


async def _republish_site(session, event_id: int) -> None:
    """A club with a published website gets it remade when an event changes; never in the way of the save."""
    from app.api.sites import service as sites

    await sites.republish_for_event(session, event_id)


def _ist(value: datetime) -> datetime:
    """A naive time read as IST, as every TZAwareDateTime column stores it."""
    from app.core.utils.db_fields import IST

    return value.replace(tzinfo=IST) if value.tzinfo is None else value


def check_decide_by(decide_by: Optional[datetime], starts: Optional[datetime], *, was: Optional[datetime] = None) -> None:
    """Batch 17: 422 for a "decide by" date later than the event's start
    (at the start is allowed). A date already saved (`was`) and sent again
    unchanged passes, so an old form re-sent after the start moved earlier
    still saves; a new date must be on or before the start."""
    if decide_by is None or starts is None:
        return
    if was is not None and _ist(decide_by) == _ist(was):
        return
    if _ist(decide_by) > _ist(starts):
        raise CustomHTTPException(
            422, message="The “decide by” date can't be after the event starts. Pick a time on or before the start.",
            error_code="DECIDE_BY_AFTER_START",
            errors={"decide_by": "Must be on or before the event's start."},
        )


def check_duration(duration: Optional[float], *, was: Optional[float] = None) -> None:
    """422 for an event that would run longer than MAX_EVENT_HOURS. One saved
    before the limit (`was`, its length now) keeps that length through an
    edit that leaves it alone; changing it must bring it within the limit."""
    if duration is None or float(duration) <= MAX_EVENT_HOURS:
        return
    if was is not None and float(duration) == float(was):
        return
    raise CustomHTTPException(
        422, message="Invalid request",
        errors={"duration": f"An event can run for at most {MAX_EVENT_HOURS} hours. For something longer, make one event a day."},
    )


def ensure_paid_events_allowed() -> None:
    """422 PAID_EVENTS_OFF while the platform's switch (Settings: paid_events,
    batch 3) is off. Asked only when an event becomes paid: one already paid
    keeps selling."""
    from app.api.admin_ops import runtime

    if not runtime.switch("paid_events"):
        raise CustomHTTPException(422, message="Paid events are switched off on the platform for now.", error_code="PAID_EVENTS_OFF")


#: A start moved by less than this is a correction, not a new date.
RESCHEDULE_MIN = timedelta(minutes=5)


def note_reschedule(db_event, new_start, now: Optional[datetime] = None) -> bool:
    """Batch 5, item 10: a published event's start moved to a new date keeps
    the first date it had (`rescheduled_from`, "Was: Sat 23 Jan") and when
    it moved; moved back to that date, the notice goes. Drafts and events
    already under way are not "rescheduled". True when the guests should be
    told (batch 6, A2: a move either way, back to the first date included)."""
    from app.api.closeout.models import EventStatus

    old = db_event.event_datetime
    now = now or datetime.now(timezone.utc)
    if old is None or new_start is None or db_event.lifecycle in (EventStatus.draft, EventStatus.cancelled):
        return False
    old, new_start = _utc(old), _utc(new_start)
    if abs(new_start - old) < RESCHEDULE_MIN or old <= now:
        return False
    first = _utc(db_event.rescheduled_from) if db_event.rescheduled_from else old
    if abs(new_start - first) < RESCHEDULE_MIN:
        db_event.rescheduled_from = db_event.rescheduled_at = None
    else:
        db_event.rescheduled_from, db_event.rescheduled_at = first, now
    return True


def _utc(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _venue_text(value, most: int):
    """A venue line as kept: spaces tidied, at most `most` characters; blank is None."""
    text = " ".join(str(value or "").split())
    return text[:most] or None


async def create_event(
    session: AsyncSession,
    user_id: int,
    name: str,
    event_datetime: datetime,
    duration: float,
    category_id: int,
    poster: UploadFile | None = None,
    has_fee: bool = False,
    reg_fee: Optional[float] = None,
    location_name: Optional[str] = None,
    location_link: Optional[str] = None,
    has_prize: bool = False,
    prize_amount: Optional[float] = None,
    is_online: bool = False,
    merch_enabled: bool = False,
    swag_enabled: bool = False,
    store_item_ids: Optional[list] = None,
    reg_startdate: datetime = datetime.now(timezone.utc),
    reg_enddate: Optional[datetime] = None,
    images: Optional[list[str]] = None,
    about: Optional[str] = None,
    contact_name: Optional[str] = None,
    contact_phone: Optional[str] = None,
    contact_email: Optional[str] = None,
    url: Optional[str] = None,
    additional_details: Optional[list[EventAdditionalDetail]] = None,
    interest_ids: Optional[list[int]] = None,
    max_participants: Optional[int] = None,
    event_guidelines: Optional[str] = None,
    event_tag: Optional[str] = None,
    ticket_template_id: Optional[int] = None,
    certificate_template_id: Optional[int] = None,

    speakers: Optional[list[EventSpeakerCreate]] = None,
    speaker_photos: Optional[list[UploadFile]] = None,
    status: Optional[str] = None,
    pin: Optional[tuple[float, float]] = None,
    *args,
    **kwargs,
):
    check_duration(duration)
    check_decide_by(kwargs.get("decide_by"), event_datetime)
    if has_fee:
        ensure_paid_events_allowed()
    await validate_relations(
        session,
        {
            "category": (EventCategories, category_id),
            "user": (Users, user_id),
        },
    )
    user = await session.execute(
        select(Users).filter(Users.id == user_id).options(selectinload(Users.club))
    )
    user = user.scalar()

    if not user.club:
        raise CustomHTTPException(403, message="Not authorized to create event")
    # Speakers picked from the directory: checked before anything is saved.
    from app.api.speakers import links as speaker_links

    await speaker_links.check_picks(session, user.club.id, speakers or [])
    additional_details = additional_details or []
    # A choice question needs its options; the same check runs on every update.
    questions.check_options(additional_details)
    # Conditions between questions (show_if): rules R1-R6 (app/api/events/questions.py).
    questions.check_form(additional_details)
    slug = generate_slug(name)
    db_event = Events(
        name=name,
        slug=slug,
        event_datetime=event_datetime,
        duration=duration,
        category_id=category_id,
        has_fee=has_fee,
        reg_fee=reg_fee,
        location_name=location_name,
        has_prize=has_prize,
        prize_amount=prize_amount,
        is_online=is_online,
        merch_enabled=bool(merch_enabled),
        swag_enabled=bool(swag_enabled),
        reg_startdate=reg_startdate,
        reg_enddate=reg_enddate,
        images=images or [],
        about=about,
        contact_name=contact_name,
        contact_phone=contact_phone,
        contact_email=contact_email,
        url=url,
        club_id=user.club.id,
        max_participants=max_participants,
        additional_details=[x.to_store() for x in additional_details],
        event_guidelines=event_guidelines,
        event_tag=event_tag,
        ticket_template_id=ticket_template_id,
        certificate_template_id=certificate_template_id,
        requires_approval=bool(kwargs.get("requires_approval")),
        hold_review_outcomes=kwargs.get("hold_review_outcomes") is not False,
        high_demand_label=bool(kwargs.get("high_demand_label")),
        decide_by=kwargs.get("decide_by"),
        allow_self_cancel=kwargs.get("allow_self_cancel") is not False,
        guidelines_agreement=bool(kwargs.get("guidelines_agreement")),
        external_payments_allowed=bool(kwargs.get("external_payments_allowed")),
        venue_address=_venue_text(kwargs.get("venue_address"), 300),
        venue_notes=_venue_text(kwargs.get("venue_notes"), 500),
        entry_point=_venue_text(kwargs.get("entry_point"), 80),
        city_name=_venue_text(kwargs.get("city_name"), 80),
    )
    if status:
        from app.api.closeout.models import EventStatus

        db_event.lifecycle = EventStatus(status)
    # The venue's point: the pin when one came, else read from its map link
    # now when the link holds one; a short link is followed, or the venue's
    # words geocoded, after the save (see the router).
    geo.apply_place(db_event, link=location_link, manual=pin)
    if poster:
        content = io.BytesIO(await poster.read())
        db_event.poster = {
            "bytes": content,
            "filename": poster.filename,
        }
    session.add(db_event)
    await session.commit()
    await session.refresh(db_event)
    event_id = db_event.id

    if store_item_ids:
        # Checked by the caller (store.service.check_offers): the club's items, within the plan.
        from app.api.store import service as store

        await store.write_offers(session, event_id, store_item_ids)
        await session.commit()

    if interest_ids:
        for interest_id in interest_ids:
            interest_exists = await session.scalar(
                select(exists().where(Interests.id == interest_id))
            )
            if interest_exists:
                link = EventInterestsLink(event_id=event_id, interest_id=interest_id)
                session.add(link)

        await session.commit()
    
    # Add speakers/guests if provided
    if speakers:
        pairs = []
        for idx, speaker in enumerate(speakers):
            db_speaker = EventSpeakers(
                event_id=event_id,
                name=speaker.name,
                designation=speaker.designation,
                bio=speaker.bio,
                link=speaker.link,
                display_order=idx,
            )
            pairs.append((db_speaker, speaker))
            
            # Handle photo upload
            # Handle photo upload
            if speaker.photo_index is not None and speaker_photos:
                try:
                    p_index = int(speaker.photo_index)
                    if len(speaker_photos) > p_index:
                        photo_file = speaker_photos[p_index]
                        await photo_file.seek(0)
                        content = io.BytesIO(await photo_file.read())
                        db_speaker.photo = {
                            "bytes": content,
                            "filename": photo_file.filename,
                        }
                except (ValueError, TypeError):
                    pass
            elif speaker.photo_url:
                # If photo_url is provided (e.g. from existing speaker), we might want to handle it.
                # But S3ImageField expects upload. If it's a string, it might be ignored or cause issues depending on implementation.
                # Assuming for now we only handle new uploads or leave as None if not provided.
                pass

            session.add(db_speaker)
        # Each row to its profile in the speakers directory (app/api/speakers).
        from app.api.speakers import service as speaker_service

        await speaker_links.link_event_speakers(
            session, event_id=event_id, club_id=user.club.id, pairs=pairs, actor=speaker_service.club_actor(user, user.club.id),
        )
        await session.commit()
    
    db_event = await session.execute(
        select(Events)
        .filter(Events.id == event_id)
        .options(
            joinedload(Events.category),
            joinedload(Events.club),
            selectinload(Events.interests).joinedload(Interests.category),
            selectinload(Events.speakers),
        )
        .limit(1)
    )
    created_event = db_event.scalar_one()
    
    # Batch 23: saved searches it fits (the job checks it is public).
    from app.api.saved_searches import service as saved_searches

    await saved_searches.enqueue_match(session, created_event.id)
    await session.commit()

    # Send push notifications for new event
    try:
        # Trigger 1: Notify followers of the club
        await notify_followers_of_new_event(
            session=session,
            club_id=created_event.club.id,
            club_name=created_event.club.name,
            event_id=created_event.id,
            event_name=created_event.name,
        )
        
        # Trigger 2: people who picked an interest under the event's topics
        # (not its followers). By topic, not by the event's type: the type's
        # id used to be matched against topic ids, so a Workshop reached
        # whoever had picked an interest under the topic sharing its number.
        topics = created_event.topics
        if topics:
            await notify_users_by_interest(
                session=session,
                category_id=[t["id"] for t in topics],
                category_name=topics[0]["name"],
                club_id=created_event.club.id,
                event_id=created_event.id,
                event_name=created_event.name,
            )
    except Exception as e:
        # Don't fail event creation if notification fails
        import logging
        logging.getLogger(__name__).error(f"Failed to send new event notifications: {e}")
    # Followers of its speakers, once it is out (app/api/speakers/notify.py).
    await _tell_speaker_followers(session, created_event.id)

    await _republish_site(session, created_event.id)
    # Published at once: its "on publish" social posts and the team's share kit (app/api/social).
    from app.api.social import hooks as social
    from app.api.social.scheduler import is_published
    # Webhooks (app/api/webhooks_out): made, and published at once when it is.
    from app.api.webhooks_out import signals as webhooks

    await webhooks.event_created(session, created_event)
    if is_published(created_event):
        await webhooks.event_published(session, created_event)
    await session.commit()
    if is_published(created_event):
        await social.event_published(session, created_event)
        await session.commit()
    return created_event


async def update_event(
    session: AsyncSession, 
    event: EventEdit, 
    user_id: int, 
    event_id: int,
    speaker_photos: Optional[list[UploadFile]] = None,
    as_admin: bool = False,
    actor=None,
    member_id: Optional[int] = None,
):
    db_event = await session.execute(
        select(Events)
        .options(joinedload(Events.club))
        .filter(Events.id == event_id, Events.is_deleted == False)
    )
    db_event = db_event.scalar()
    if db_event is None:
        raise CustomHTTPException(404, message="Event not found")
    ensure_event_access(
        db_event, user_id, as_admin, message="Not authorized to update this event"
    )
    check_duration(event.duration, was=db_event.duration)
    if "decide_by" not in (getattr(event, "clear_fields", None) or set()):
        check_decide_by(getattr(event, "decide_by", None), event.event_datetime, was=db_event.decide_by)
    if (db_event.lifecycle or EventStatus.published) is EventStatus.cancelled:
        raise CustomHTTPException(409, message="This event was cancelled, so it can't be changed.", error_code="EVENT_CANCELLED")
    if (db_event.lifecycle or EventStatus.published) in LOCKED_STATUSES:
        raise CustomHTTPException(409, message="This event is closed, so its settings are read-only. Move its status back to Live on the closeout page to change them.", error_code="EVENT_LOCKED")
    # The questions about to be saved. A question an editor sent under a new
    # key but with the label of a stored one whose key is gone keeps the
    # stored key, so the answers people gave stay its answers (stored answers
    # are never rewritten here; feature-register/missing-answers-contract.md §1.1).
    form_before = list(db_event.additional_details or [])
    form_after = questions.keep_keys([x.to_store() for x in event.additional_details], form_before)
    # A choice question needs its options, on an update as on a create.
    questions.check_options(form_after)
    # The form's conditions (show_if), against the form as it was: an option a
    # condition uses can't be removed from under it (app/api/events/questions.py).
    questions.check_form(form_after, before=form_before)
    # The club's plan: free to paid needs tickets; the store and swag switched
    # on need theirs. Not for a grandfathered event, judged by its new date.
    if event.has_fee and not db_event.has_fee:
        ensure_paid_events_allowed()
    from app.api.subscriptions import gates

    await gates.check_event_update(
        session, db_event, has_fee=event.has_fee, merch_enabled=getattr(event, "merch_enabled", None),
        swag_enabled=getattr(event, "swag_enabled", None), event_datetime=event.event_datetime, actor=actor,
    )
    event.max_participants = await gates.check_event_size(
        session, db_event.club_id, event.max_participants, before=db_event.max_participants, creating=False, actor=actor,
    )
    # The club's store items it offers, when the form sends them: checked
    # before anything changes, against the event as it will be (its new date).
    store_item_ids = None
    if getattr(event, "store_item_ids", None) is not None:
        from types import SimpleNamespace

        from app.api.store import service as store

        scope = SimpleNamespace(id=db_event.id, club_id=db_event.club_id, created_at=db_event.created_at, event_datetime=event.event_datetime)
        store_item_ids = await store.check_offers(
            session, scope, event.store_item_ids, actor=actor, current=await store.offered_ids(session, db_event),
        )

    # What social posts may say about it, before the change (app/api/social).
    from app.api.social import hooks as social

    social_before = social.snapshot(db_event)
    # The event as webhooks saw it, to say what changed (app/api/webhooks_out).
    from app.api.webhooks_out import signals as webhooks

    webhooks_before = await webhooks.event_before(session, db_event)
    if event.poster:
        content = io.BytesIO(await event.poster.read())
        db_event.poster = {
            "bytes": content,
            "filename": event.poster.filename,
        }

    await session.execute(
        delete(EventInterestsLink).where(EventInterestsLink.event_id == event_id)
    )
    # Every interest removed is an empty list: the links above are cleared and none added.
    for interest_id in event.interest_ids or []:
        interest_exists = await session.scalar(
            select(exists().where(Interests.id == interest_id))
        )
        if interest_exists:
            link = EventInterestsLink(event_id=event_id, interest_id=interest_id)
            session.add(link)
    db_event.name = event.name
    moved = note_reschedule(db_event, event.event_datetime)
    db_event.event_datetime = event.event_datetime
    db_event.duration = event.duration
    db_event.category_id = event.category_id
    db_event.has_fee = event.has_fee
    db_event.reg_fee = event.reg_fee
    db_event.is_online = event.is_online
    # The place, by geo.apply_place's precedence (a pin, then the map link,
    # then the venue's words). The map link: a new one moves a derived point, a
    # removal clears both, nothing sent keeps them. A pin stays until new pin
    # values come or clear_point drops it.
    if getattr(event, "clear_location_link", False):
        map_link = None
    elif getattr(event, "location_link", None) is not None:
        map_link = event.location_link
    else:
        map_link = geo.KEEP
    geo.apply_place(
        db_event, link=map_link, venue=event.location_name,
        manual=getattr(event, "pin", None), clear_point=bool(getattr(event, "clear_point", False)),
    )
    db_event.has_prize = event.has_prize
    db_event.prize_amount = event.prize_amount
    if getattr(event, "merch_enabled", None) is not None:
        db_event.merch_enabled = event.merch_enabled
    if getattr(event, "swag_enabled", None) is not None:
        db_event.swag_enabled = event.swag_enabled
    review_on = False
    if getattr(event, "requires_approval", None) is not None:
        # Off again: new people register directly; registrations under review stay for the club.
        review_on = bool(event.requires_approval) and not bool(db_event.requires_approval)
        db_event.requires_approval = bool(event.requires_approval)
    if getattr(event, "high_demand_label", None) is not None:
        db_event.high_demand_label = bool(event.high_demand_label)
    if getattr(event, "allow_self_cancel", None) is not None:
        db_event.allow_self_cancel = bool(event.allow_self_cancel)
    if getattr(event, "guidelines_agreement", None) is not None:
        db_event.guidelines_agreement = bool(event.guidelines_agreement)
    if getattr(event, "external_payments_allowed", None) is not None:
        db_event.external_payments_allowed = bool(event.external_payments_allowed)
    # Batch 5: omitted leaves each as it is; named in clear_fields empties it
    # (a form cannot send an empty value apart from a missing one).
    cleared = getattr(event, "clear_fields", None) or set()
    # Batch 15: when applicants hear back; the same omitted/cleared rule.
    if "decide_by" in cleared:
        db_event.decide_by = None
    elif getattr(event, "decide_by", None) is not None:
        db_event.decide_by = event.decide_by
    for field, most in (("venue_address", 300), ("venue_notes", 500), ("city_name", 80), ("entry_point", 80)):
        if field in cleared:
            setattr(db_event, field, None)
        elif getattr(event, field, None) is not None:
            setattr(db_event, field, _venue_text(getattr(event, field), most))
    db_event.reg_startdate = event.reg_startdate
    db_event.reg_enddate = event.reg_enddate
    db_event.about = event.about
    db_event.contact_name = event.contact_name
    db_event.contact_phone = event.contact_phone
    db_event.contact_email = event.contact_email
    db_event.additional_details = form_after
    db_event.event_guidelines = event.event_guidelines
    # The label was written on create only, so an edit to it was lost. Like
    # every field here it is assigned as sent: the form leaves an emptied one
    # out, which clears it.
    db_event.event_tag = (getattr(event, "event_tag", None) or "").strip() or None
    db_event.url = event.url
    db_event.max_participants = event.max_participants
    db_event.ticket_template_id = getattr(event, "ticket_template_id", None)
    db_event.certificate_template_id = getattr(event, "certificate_template_id", None)
    
    # Update speakers
    if event.speakers is not None:
        # Get existing speakers
        existing_speakers = await session.execute(
            select(EventSpeakers).where(EventSpeakers.event_id == event_id)
        )
        existing_speakers_map = {s.id: s for s in existing_speakers.scalars().all()}
        
        speakers_data = [
            EventSpeakerCreate(**s) if isinstance(s, dict) else s 
            for s in event.speakers
        ]
        # Speakers picked from the directory: checked before anything changes.
        from app.api.speakers import links as speaker_links

        await speaker_links.check_picks(
            session, db_event.club_id, speakers_data,
            existing={i: s.speaker_profile_id for i, s in existing_speakers_map.items()},
        )
        
        # Track IDs to keep
        keep_ids = set()
        pairs = []
        # Rows as they were, for the profiles that follow the club's edits.
        edited = []
        
        for idx, speaker in enumerate(speakers_data):
            if speaker.id and speaker.id in existing_speakers_map:
                # Update existing speaker
                db_speaker = existing_speakers_map[speaker.id]
                edited.append((db_speaker, speaker_links.snapshot(db_speaker)))
                db_speaker.name = speaker.name
                db_speaker.designation = speaker.designation
                # Only when sent: a client that predates them would otherwise wipe them.
                for field in ("bio", "link"):
                    if field in speaker.model_fields_set:
                        setattr(db_speaker, field, getattr(speaker, field))
                db_speaker.display_order = idx
                keep_ids.add(speaker.id)
                pairs.append((db_speaker, speaker))
                
                # Update photo if provided
                if speaker.photo_index is not None and speaker_photos:
                    try:
                        p_index = int(speaker.photo_index)
                        if len(speaker_photos) > p_index:
                            photo_file = speaker_photos[p_index]
                            await photo_file.seek(0)
                            content = io.BytesIO(await photo_file.read())
                            db_speaker.photo = {
                                "bytes": content,
                                "filename": photo_file.filename,
                            }
                    except (ValueError, TypeError):
                        pass
            else:
                # Create new speaker
                db_speaker = EventSpeakers(
                    event_id=event_id,
                    name=speaker.name,
                    designation=speaker.designation,
                    bio=speaker.bio,
                    link=speaker.link,
                    display_order=idx,
                )
                
                # Handle photo upload for new speaker
                if speaker.photo_index is not None and speaker_photos:
                    try:
                        p_index = int(speaker.photo_index)
                        if len(speaker_photos) > p_index:
                            photo_file = speaker_photos[p_index]
                            await photo_file.seek(0)
                            content = io.BytesIO(await photo_file.read())
                            db_speaker.photo = {
                                "bytes": content,
                                "filename": photo_file.filename,
                            }
                    except (ValueError, TypeError):
                        pass
                
                session.add(db_speaker)
                pairs.append((db_speaker, speaker))
        
        # Delete removed speakers
        for speaker_id, db_speaker in existing_speakers_map.items():
            if speaker_id not in keep_ids:
                await session.delete(db_speaker)

        # Each row to its profile in the speakers directory (app/api/speakers).
        from app.api.speakers import service as speaker_service

        speaker_actor = speaker_service.club_actor(actor or SimpleNamespace(id=user_id), db_event.club_id)
        await speaker_links.link_event_speakers(
            session, event_id=event_id, club_id=db_event.club_id, pairs=pairs, actor=speaker_actor,
        )
        # A profile that is the club's alone shows what the club just changed.
        await speaker_links.follow_club_edits(
            session, event_id=event_id, club_id=db_event.club_id, edited=edited, actor=speaker_actor,
        )

    if store_item_ids is not None:
        await store.write_offers(session, event_id, store_item_ids)

    if review_on:
        # Review just went on: the people in the event's waiting list become
        # registrations under review, each told once, in this transaction.
        # The event's row is written first (the flush), so a join racing the
        # switch either finishes before these are read or sees the switch
        # (waitlist.join re-reads it under a share lock).
        from app.api.approvals import service as approvals

        await session.flush()
        await approvals.from_waiting_list(session, db_event)

    # A new version of the questions, with what it did to the people signed
    # up, when they changed (app/api/missing_answers).
    from app.api.missing_answers import service as missing_answers

    await missing_answers.record_revision(
        session, db_event, form_before, form_after,
        user_id=getattr(actor, "id", None) or user_id, member_id=member_id,
    )
    # Social posts follow a new date, and pause when they mention what changed (app/api/social).
    await social.event_changed(session, db_event, social_before)
    await webhooks.event_updated(session, db_event, webhooks_before)
    if moved:
        # The confirmed guests get one email for this move (batch 6, A2).
        from app.api.events import reschedule_mail

        await reschedule_mail.enqueue(session, event_id, event.event_datetime, getattr(actor, "id", None) or user_id)
    await session.commit()
    await _tell_speaker_followers(session, event_id)
    await _republish_site(session, event_id)
    db_event = await session.execute(
        select(Events)
        .filter(Events.id == event_id)
        .options(
            joinedload(Events.category),
            joinedload(Events.club),
            selectinload(Events.interests).joinedload(Interests.category),
        )
        .limit(1)
    )
    return db_event.scalar_one()


async def get_event(session: AsyncSession, event_id: str | int, user_id: int | None = None):
    is_event_id = (isinstance(event_id, str) and event_id.isdigit()) or isinstance(
        event_id, int
    )
    if is_event_id:
        event_id = int(event_id)
    
    # Create correlated subqueries for event-specific ratings
    rating_avg_subquery = (
        select(func.coalesce(func.avg(EventRatingsLink.rating), 0.0))
        .where(
            EventRatingsLink.event_id == Events.id,
            EventRatingsLink.is_deleted == False,
        )
        .correlate(Events)
        .scalar_subquery()
    )
    
    rating_count_subquery = (
        select(func.coalesce(func.count(EventRatingsLink.id), 0))
        .where(
            EventRatingsLink.event_id == Events.id,
            EventRatingsLink.is_deleted == False,
        )
        .correlate(Events)
        .scalar_subquery()
    )
    
    # The viewer's own rating, in the same statement (it was one of its own).
    own_rating = (
        select(EventRatingsLink.rating)
        .where(
            EventRatingsLink.event_id == Events.id,
            EventRatingsLink.user_id == user_id,
            EventRatingsLink.is_deleted == False,
        )
        .correlate(Events)
        .limit(1)
        .scalar_subquery()
        if user_id
        else null()
    )

    db_event = await session.execute(
        select(
            Events,
            rating_avg_subquery.label("rating"),
            rating_count_subquery.label("total_rating"),
            own_rating.label("own_rating"),
        )
        .filter(
            Events.is_deleted == False,
            # A slug it has now or had once (app/api/slugs): the answer carries the current one.
            Events.id == event_id if is_event_id else event_slug_matches(event_id)
        )
        .options(
            selectinload(Events.category),
            selectinload(Events.club),
            selectinload(Events.interests).options(joinedload(Interests.category)),
            selectinload(Events.files),  # Load event files for downloads
            selectinload(Events.speakers),
        )
    )
    db_event = db_event.first()

    if db_event is None:
        raise CustomHTTPException(404, message="Event not found")


    event = db_event[0]
    # A copy: writing the response's speakers and downloads into the instance's
    # own __dict__ swapped its speakers collection for a plain list, and the
    # next flush of that instance in the same session failed on it.
    data = dict(event.__dict__)
    data["rating"] = db_event[1]
    data["total_rating"] = db_event[2]
    data["topics"] = event.topics
    # The status clock as plain strings: `status` is a property the dict
    # cannot see, and the retention column is an enum the response reads as text.
    data["status"] = event.status
    data["retention_mode"] = getattr(event.retention_mode, "value", event.retention_mode) or "keep"
    # Whether the plan's event-scoped locks pass this event by; the dashboard
    # reads this one flag rather than working the rule out itself.
    from app.api.subscriptions import gates

    data["plan_grandfathered"] = await gates.plan_grandfathered(session, event)
    from app.api.payment_gateways import service as payment_gateways

    data["payments_to"] = await payment_gateways.payments_to(session, event.club_id)
    # The club as the response shows it, and whether the registration form
    # offers "Get updates from <club> on WhatsApp" (club_whatsapp.consent.offered).
    if event.club is not None:
        from app.api.club_whatsapp import consent

        data["club"] = {
            "id": event.club.id, "name": event.club.name, "slug": event.club.slug, "logo": event.club.logo,
            "whatsapp_updates": await consent.offered(session, event.club_id),
        }

    # Get event files (downloads) - available to all users
    data["downloads"] = [
        {"name": f.name, "url": f.file} 
        for f in event.files if not f.is_deleted
    ] if event.files else []

    # Get speakers, each with its profile in the speakers directory (app/api/speakers).
    from app.api.speakers import links as speaker_links

    data["speakers"] = await speaker_links.speakers_out(session, event.speakers or [])

    # Its own sponsors and partners, each in its order (app/api/event_partners).
    from app.api.event_partners import service as event_partners

    data.update(await event_partners.split(session, event.id))
    # The clubs co-hosting it, in the order they accepted (app/api/cohosts).
    from app.api.cohosts import access as cohost_access

    data["cohosts"] = await cohost_access.refs_for(session, event.id)
    # Batch 8: when it was first published (null for a draft), as on event cards.
    data["published_at"] = event.published_at

    # User-specific data (only if user is authenticated)
    if user_id:
        from app.api.live import service as live
        from app.api.live.models import FeedbackSurveys

        # Check registration status, and the event's feedback survey in the
        # same statement (live.SURVEY_STATE): null columns when it has none.
        row = (await session.execute(
            select(EventRegistrationsLink, *live.SURVEY_STATE)
            .outerjoin(FeedbackSurveys, FeedbackSurveys.event_id == EventRegistrationsLink.event_id)
            .where(
                EventRegistrationsLink.event_id == event.id,
                EventRegistrationsLink.user_id == user_id,
                EventRegistrationsLink.is_deleted == False,
            )
        )).first()
        registration = row[0] if row else None
        if registration:
            data["is_registered"] = True
            # What the door checks: a ticket for a paid event is refused
            # (FEE_UNPAID) until it is paid. Null for someone not registered.
            data["is_paid"] = (not event.has_fee) or bool(registration.is_paid)
            # The registration to pay for when it is not paid yet
            # (POST /payments/orders), so the app can finish a payment
            # without sending the form again.
            data["registration_id"] = str(registration.id)
            data["is_attended"] = registration.is_attended
            data["ticket_id"] = registration.ticket_id
            data["user_position"] = registration.position
            # The public site's ticket page, by ticket id (only its holder's
            # session opens it); the certificate's goes by its public id.
            data["ticket_url"] = public_urls.ticket_url(registration.ticket_id)
            # By the rule the PDF and the image follow, so the app lists and
            # opens exactly the certificates the server will hand over.
            from app.api.events.certificates import availability

            held = availability(registration, event)
            data["has_certificate"] = held.available
            data["certificate_revoked"] = held.reason == "revoked"
            # Batch 9: issued, and unlocked by sending the feedback ("finishing unlocks your certificate").
            data["certificate_waits_for_feedback"] = held.reason == "feedback_needed"
            if held.available:
                # By the certificate's own public id, and its own number:
                # neither gives away the ticket id the door scans.
                from app.api.events.certificates import number_of, public_url_of

                data["certificate_url"] = public_url_of(registration)
                data["certificate_no"] = number_of(registration) or None
            # The feedback survey, as emailed to whoever was there, for the
            # app's own survey screen: this registration's link only, and
            # only while the survey is open to it (live.feedback_url).
            data["feedback_url"] = live.feedback_url(event, registration, row if row.survey_id is not None else None)
            # People Like You, for the event page's card: on when the club's
            # plan has it. Asked only for someone registered, who can use it.
            data["networking"] = await gates.allows(session, event.club_id, "networking", event=event)
            # Position label based on position
            if registration.position:
                if registration.position == 1:
                    data["position_label"] = "Winner"
                elif registration.position == 2:
                    data["position_label"] = "First Runner Up"
                elif registration.position == 3:
                    data["position_label"] = "Second Runner Up"
                else:
                    data["position_label"] = f"{registration.position}th Place"
        
        # The user's rating for this event, read with the event (never null when there is one).
        if db_event[3] is not None:
            data["user_rating"] = db_event[3]

    # Batch 8: once the event is over, the rating's chips (D11) and, for a
    # guest, the recap (D9).
    from app.api.events import recap as event_recap

    if event_recap.is_over(event):
        from app.api.events import rating_chips

        data["rating_chips"] = await rating_chips.chips_for(session, event)
        if user_id and registration is not None:
            data["recap"] = await event_recap.recap(session, event, registration)

    # Its tickets: the types on sale with what is left, and the waiting list
    # (app/api/ticketing, docs/TICKETING.md). Its default type is made here
    # the first time an event is shown without one.
    from app.api.ticketing import views as ticketing_views

    viewer = await session.get(Users, user_id) if user_id else None
    data["ticketing"] = await ticketing_views.public(session, event, viewer=viewer)
    await session.commit()
    return data


LIST_CURSOR_ASC = "events-list-asc"
LIST_CURSOR_DESC = "events-list-desc"


def list_cursor(event, is_ended: bool | None) -> str | None:
    """The cursor that starts /events/list's next page after this event
    (None when the event has no time to order it by)."""
    from app.api.discover import cursor as cursors

    if getattr(event, "event_datetime", None) is None:
        return None
    return cursors.encode(LIST_CURSOR_DESC if is_ended else LIST_CURSOR_ASC, [event.event_datetime, event.id])


async def list_events(
    session: AsyncSession,
    user_id: int | None = None,
    limit: int = 10,
    offset: int = 0,
    is_following: bool | None = None,
    is_registered: bool | None = None,
    is_ended: bool | None = None,
    interest_ids: list[int] | None = None,
    search: str | None = None,
    after: str | None = None,
):
    """List events with filters and search. `after` (a cursor from
    `list_cursor`) starts after an event in the list's own order -- event
    time then id, newest first for ended events, soonest first otherwise --
    and offset is then ignored: a deep page is a range, not a skip."""
    from app.api.discover import cursor as cursors

    kind = LIST_CURSOR_DESC if is_ended else LIST_CURSOR_ASC
    start = cursors.decode(after, kind, ["dt", "int"]) if after else None
    if start is not None:
        offset = 0

    # Base query - filter out soft-deleted events. Narrow: the page is chosen
    # on ids and dates, then only its events are read in full (below), rather
    # than sorting thousands of whole rows with their club and category.
    query = select(Events.id).where(Events.is_deleted == False)

    # Words: every word somewhere the event is found by (its name, place,
    # club, category, interests and topics), as discover's search matches
    # them: one trigram-indexed column, events.search_text. With Meilisearch
    # on and well, a search here with nothing of the person's own to filter
    # by asks it instead (app.api.search.engine), with the same rules.
    if search and search.strip():
        from app.api.discover import service as discover
        from app.api.search import engine
        from app.api.search import text as stext

        if start is None and is_following is None and is_registered is None and offset + limit <= engine.MAX_HITS:
            found = await engine.list_events(session, search, limit=limit, offset=offset, is_ended=is_ended, interest_ids=interest_ids)
            if found is not None:
                return found
        query = query.filter(discover._event_words(await stext.normalise(session, search)))

    # Filter by interests: an event with any of them, once. A semi-join
    # (EXISTS) rather than a join and DISTINCT: DISTINCT over every column of
    # events cannot compare additional_details (json[]), which made this
    # filter fail outright, and it would sort every row to de-duplicate.
    if interest_ids:
        query = query.filter(
            exists(
                select(EventInterestsLink.id).where(
                    EventInterestsLink.event_id == Events.id,
                    EventInterestsLink.interest_id.in_(interest_ids),
                    EventInterestsLink.is_deleted == False,
                )
            )
        )

    # Filter by following clubs
    if is_following and user_id:
        query = (
            query.join(Clubs)
            .join(ClubUsersLink)
            .filter(
                ClubUsersLink.user_id == user_id,
                ClubUsersLink.is_following == True,
                ClubUsersLink.is_deleted == False,
            )
        )

    # Filter by registration status
    if is_registered is not None and user_id:
        if is_registered:
            query = query.join(EventRegistrationsLink).filter(
                EventRegistrationsLink.user_id == user_id,
                EventRegistrationsLink.is_deleted == False,
            )
        else:
            query = query.outerjoin(
                EventRegistrationsLink,
                and_(
                    EventRegistrationsLink.event_id == Events.id,
                    EventRegistrationsLink.user_id == user_id,
                    EventRegistrationsLink.is_deleted == False,
                ),
            ).filter(EventRegistrationsLink.id == None)

    # Archived events leave the public lists; a guest's own registrations still
    # show them. So do drafts and the events of clubs the public may not see
    # (unverified, deleted, under a blocked organisation): every public rule
    # is clubs.listed, as on the discover site.
    if not is_registered:
        query = query.filter(
            Events.lifecycle.notin_((EventStatus.archived, EventStatus.draft)),
            Events.club_id.isnot(None),
            Events.club_id.notin_(select(Clubs.id).where(Clubs.listed == False)),  # noqa: E712
            Events.hidden_from_discovery == False,  # noqa: E712  (batch 3)
        )

    # event_end_time = event_datetime + duration hours
    if is_ended is not None:
        # event_end_time = event_datetime + duration * 1 hour, in the form
        # ix_events_ends_at indexes (see ends_at_sql).
        event_end_time = ends_at_sql(Events)
        if is_ended:
            # Past events: event has ended (end_time < now)
            query = query.filter(event_end_time < func.now())
        else:
            # Upcoming/ongoing events: event hasn't ended yet (end_time >= now),
            # and so started at most the longest an event runs ago: the walk in
            # date order then starts near now (discover.upcoming).
            from app.api.discover import upcoming

            floor = await upcoming.hours(session, datetime.now(timezone.utc))
            query = query.filter(event_end_time >= func.now(), Events.event_datetime >= func.now() - timedelta(hours=floor))

    # Order by event_datetime instead of created_at
    # Past events: most recently ended first
    # Upcoming events: soonest first
    # The id settles ties, so a page boundary cannot fall between two events
    # at the same instant differently from one request to the next.
    if start is not None:
        query = query.filter(Events.event_datetime.isnot(None), cursors.after([(Events.event_datetime, bool(is_ended)), (Events.id, bool(is_ended))], start))
    if is_ended:
        query = query.order_by(Events.event_datetime.desc(), Events.id.desc())
    else:
        query = query.order_by(Events.event_datetime.asc(), Events.id.asc())

    query = query.limit(limit).offset(offset)
    ids = list(dict.fromkeys((await session.scalars(query)).all()))
    if not ids:
        return []
    loaded = await session.scalars(
        select(Events).where(Events.id.in_(ids)).options(
            joinedload(Events.category),
            joinedload(Events.club),
        )
    )
    by_id = {e.id: e for e in loaded.unique().all()}
    return [by_id[i] for i in ids if i in by_id]


async def create_event_category(
    session: AsyncSession, category: EventCategoryCreate, user_id: int
):
    db_category = EventCategories(**category.model_dump(), created_by_id=user_id)
    session.add(db_category)
    await session.commit()
    await session.refresh(db_category)
    return db_category


async def list_event_categories(session: AsyncSession):
    result = await session.execute(select(EventCategories))
    return result.scalars().all()


async def rate_event(
    session: AsyncSession,
    event_id: int,
    user_id: int,
    rating: float,
    review: str | None = None,
    show_name: bool = False,
    tags: list[str] | None = None,
) -> EventRatingsLink:
    """Rate an event and update the corresponding club's rating."""
    # Validate rating is between 0 and 5
    if rating < 0 or rating > 5:
        raise CustomHTTPException(400, message="Rating must be between 0 and 5")
    
    await validate_relations(
        session,
        {
            "event": (Events, event_id),
            "user": (Users, user_id),
        },
    )

    # Get event and club
    event = await session.scalar(
        select(Events)
        .where(Events.id == event_id, Events.is_deleted == False)
        .options(joinedload(Events.club))
    )
    if not event:
        raise CustomHTTPException(404, "Event not found")

    if not event.club:
        raise CustomHTTPException(400, "Event not associated with a club")
    
    # Check if event has ended
    from datetime import timedelta
    event_end_time = event.event_datetime + timedelta(hours=event.duration) if event.duration else event.event_datetime
    # Handle both timezone-aware and timezone-naive datetimes
    now = datetime.now(timezone.utc)
    if event_end_time.tzinfo is None:
        # Event datetime is naive, assume UTC
        event_end_time = event_end_time.replace(tzinfo=timezone.utc)
    if now < event_end_time:
        raise CustomHTTPException(400, message="You can only rate events after they have ended")
    
    # Check if user was registered for the event
    user_registration = await session.scalar(
        select(EventRegistrationsLink).where(
            EventRegistrationsLink.event_id == event_id,
            EventRegistrationsLink.user_id == user_id,
            EventRegistrationsLink.is_deleted == False,
        )
    )
    if not user_registration:
        raise CustomHTTPException(400, message="You must be registered for this event to rate it")
    
    # For paid events, check if user has paid
    if event.has_fee and not user_registration.is_paid:
        raise CustomHTTPException(400, message="You must complete payment to rate this event")

    from app.api.events import rating_chips

    picked = rating_chips.clean(tags, await rating_chips.chips_for(session, event)) if tags else []

    # Check if user has already rated
    existing_rating = await session.scalar(
        select(EventRatingsLink).where(
            EventRatingsLink.event_id == event_id,
            EventRatingsLink.user_id == user_id,
            EventRatingsLink.is_deleted == False,
        )
    )

    if existing_rating:
        event_rating = existing_rating
        event_rating.rating = rating
        event_rating.review = review
        event_rating.show_name = bool(show_name)
        event_rating.tags = picked or None
    else:
        # Create rating
        event_rating = EventRatingsLink(
            event_id=event_id,
            user_id=user_id,
            rating=rating,
            review=review,
            show_name=bool(show_name),
            tags=picked or None,
        )
        session.add(event_rating)

    # Flush to ensure the rating is in the transaction before counting
    await session.flush()

    # Update club rating
    club = event.club
    total_ratings = await session.scalar(
        select(func.count()).where(
            EventRatingsLink.event_id.in_(
                select(Events.id).where(
                    Events.club_id == club.id,
                    Events.is_deleted == False
                )
            ),
            EventRatingsLink.is_deleted == False,
        )
    )
    avg_rating = await session.scalar(
        select(func.avg(EventRatingsLink.rating)).where(
            EventRatingsLink.event_id.in_(
                select(Events.id).where(
                    Events.club_id == club.id,
                    Events.is_deleted == False
                )
            ),
            EventRatingsLink.is_deleted == False,
        )
    )

    club.total_ratings = total_ratings if total_ratings else 0
    club.rating = avg_rating if avg_rating else 0

    await session.commit()
    await session.refresh(event_rating)

    # Check for new badges after rating
    try:
        from app.api.badges.service import check_and_award_user_badges, check_and_award_club_badges
        await check_and_award_user_badges(session, user_id=user_id, event_id=event.id)
        await check_and_award_club_badges(session, club_id=event.club.id, event_id=event.id)
    except Exception as e:
        logging.getLogger(__name__).error(f"Badge check failed after rating: {e}")

    return event_rating
    
    
async def list_event_ratings(
    session: AsyncSession,
    event_id: int,
    user_id: int,
    limit: int = 10,
    offset: int = 0,
    as_admin: bool = False,
):
    """List detailed ratings for an event (Club Admin only)."""
    # Verify event ownership
    event = await session.scalar(
        select(Events)
        .where(Events.id == event_id, Events.is_deleted == False)
        .options(joinedload(Events.club))
    )
    if not event:
        raise CustomHTTPException(404, "Event not found")
    
    ensure_event_access(
        event, user_id, as_admin, message="Not authorized to view ratings for this event"
    )
        
    query = (
        select(EventRatingsLink)
        .where(
            EventRatingsLink.event_id == event_id,
            EventRatingsLink.is_deleted == False,
        )
        .options(
            joinedload(EventRatingsLink.user).options(
                joinedload(Users.profile).options(
                    joinedload(UserProfiles.avatar),
                    joinedload(UserProfiles.org)
                )
            )
        )
        .order_by(EventRatingsLink.created_at.desc())
        .limit(limit)
        .offset(offset)
    )
    
    result = await session.execute(query)
    ratings = result.scalars().all()
    
    # Manually serialize to avoid Pydantic validation errors with nested SQLAlchemy models
    serialized_ratings = []
    for rating in ratings:
        try:
            # Serialize user profile
            user_data = None
            if rating.user:
                profile_data = None
                if rating.user.profile:
                    org_data = None
                    if rating.user.profile.org:
                        org_data = {
                            "id": rating.user.profile.org.id,
                            "name": rating.user.profile.org.name,
                            "type": rating.user.profile.org.type.value if hasattr(rating.user.profile.org.type, 'value') else str(rating.user.profile.org.type),
                        }
                    
                    avatar_data = None
                    if rating.user.profile.avatar:
                        # UserAvatars has 'image' S3ImageField which is a dict with variations
                        avatar_image = rating.user.profile.avatar.image
                        if avatar_image and isinstance(avatar_image, dict):
                            avatar_data = avatar_image
                        else:
                            avatar_data = {"id": rating.user.profile.avatar.id}
                    
                    profile_data = {
                        "full_name": rating.user.profile.full_name or "",
                        "avatar": avatar_data,
                        # The photo they uploaded, which wins over the avatar
                        # (reports.avatar). It was left out, so a reviewer
                        # with a photo showed as initials.
                        "profile_pic": rating.user.profile.profile_pic,
                        "org": org_data,
                    }
                
                user_data = {
                    "id": rating.user.id,
                    "username": rating.user.username or rating.user.email or "",
                    "email": rating.user.email or "",
                    "full_name": rating.user.profile.full_name if rating.user.profile else "",
                    "profile": profile_data,
                }
            
            # Anonymous to clubs (owner, 8 Dec, batch 8): only an admin sees
            # the rater; a club sees a name only when the guest chose to show it.
            from app.api.live.feedback_more import shown_name

            serialized_ratings.append({
                "id": str(rating.id),
                "rating": float(rating.rating),
                "review": rating.review,
                "user": user_data if as_admin else None,
                "name": shown_name(rating.user.full_name if rating.user else None) if rating.show_name else None,
                "name_shown": bool(rating.show_name),
                "tags": list(rating.tags or []),
                "created_at": rating.created_at.isoformat() if rating.created_at else None,
            })
        except Exception as e:
            logging.error(f"Error serializing rating {rating.id}: {e}")
            continue
    
    return serialized_ratings


async def get_ticket_details(session: AsyncSession, ticket_id: str | int):
    is_ticket_id = (isinstance(ticket_id, str) and ticket_id.isdigit()) or isinstance(
        ticket_id, int
    )
    if is_ticket_id:
        ticket_id = int(ticket_id)
    registration = await session.execute(
        select(EventRegistrationsLink)
        .filter(
            EventRegistrationsLink.is_deleted == False,
            EventRegistrationsLink.id == ticket_id
            if is_ticket_id
            else EventRegistrationsLink.ticket_id == ticket_id
        )
        .options(
            joinedload(EventRegistrationsLink.event).options(
                # Its co-hosts: the ticket prints "hosted by" (app/api/cohosts).
                joinedload(Events.club), joinedload(Events.category), selectinload(Events.cohost_clubs)
            ),
            joinedload(EventRegistrationsLink.user),
        )
    )
    registration = registration.scalar()
    if registration is None:
        raise CustomHTTPException(404, "Ticket not found")
    return registration


async def list_deleted_events(session: AsyncSession, limit: int = 20, offset: int = 0):
    """Soft-deleted events, so a deletion can be found and undone."""
    # include_deleted on each: the session hides deleted rows from every ORM
    # query (app.db.listeners), so without it this finds none.
    total = await session.scalar(
        select(func.count(Events.id)).where(Events.is_deleted == True).execution_options(include_deleted=True)
    )
    rows = await session.scalars(
        select(Events)
        .where(Events.is_deleted == True)
        .execution_options(include_deleted=True)
        # interests included: the response model reads it, and a lazy load
        # during serialisation happens outside the async context and raises
        # MissingGreenlet.
        .options(
            selectinload(Events.category),
            selectinload(Events.club),
            selectinload(Events.interests).joinedload(Interests.category),
        )
        .order_by(Events.deleted_at.desc().nulls_last(), Events.id.desc())
        .limit(limit)
        .offset(offset)
    )
    return list(rows), (total or 0)


async def restore_event(session: AsyncSession, event_id: int):
    event = await session.scalar(
        select(Events)
        .where(Events.id == event_id, Events.is_deleted == True)
        .execution_options(include_deleted=True)
        .options(
            selectinload(Events.category),
            selectinload(Events.club),
            selectinload(Events.interests).joinedload(Interests.category),
        )
    )
    if not event:
        raise CustomHTTPException(404, "No deleted event with that id")

    from app.api.webhooks_out import signals as webhooks

    webhooks_before = await webhooks.event_before(session, event)
    event.is_deleted = False
    event.deleted_at = None
    await webhooks.event_updated(session, event, webhooks_before)
    await session.commit()
    return event


async def delete_event(
    session: AsyncSession, event_id: int, user_id: int, as_admin: bool = False
):
    db_event = await session.execute(
        select(Events).filter(Events.id == event_id).options(joinedload(Events.club))
    )
    db_event = db_event.scalar()
    if db_event is None:
        raise CustomHTTPException(404, message="Event not found")
    ensure_event_access(
        db_event, user_id, as_admin, message="Not authorized to delete this event"
    )
    registration_count = await session.scalar(
        select(func.count()).filter(
            EventRegistrationsLink.event_id == event_id,
            EventRegistrationsLink.is_deleted == False,
        )
    )
    if registration_count > 0:
        raise CustomHTTPException(400, message="Cannot delete event with registrations")
    # Requests are not registrations: the event goes, and those still waiting
    # (or holding a place they have not paid for) close with it, their people
    # told nobody could confirm them (app/api/approvals). Before the event's
    # row is written, in the same transaction.
    from app.api.approvals import service as approvals

    await approvals.close_for_deleted_event(session, event_id)
    from app.api.webhooks_out.objects import event_status

    was = event_status(db_event)
    db_event.soft_delete()
    from app.api.social import hooks as social
    from app.api.webhooks_out import signals as webhooks

    await social.event_stopped(session, db_event, "event_deleted")
    await webhooks.event_cancelled(session, db_event, was=was)
    await session.commit()
    return None


async def increment_event_page_view(
    session: AsyncSession,
    request: Request,
    event_id: int | str,
    user_id: int | None = None,
):
    """Count a look at the event's page: once per visitor a day, the club's
    own looks not at all, written in batches (app/api/events/views.py).
    404 for no such event."""
    from app.api.events import views

    await views.record(session, request, event_id, user_id)
    return None
