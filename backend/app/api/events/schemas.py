import enum
import json
from typing import Any, Optional
from urllib.parse import urlsplit
from uuid import UUID
from fastapi import File, Form, UploadFile
from pydantic import AwareDatetime, BaseModel, EmailStr, Field, ValidationError, field_validator, model_serializer, model_validator
from datetime import datetime, timezone
from fastapi.exceptions import RequestValidationError

from app.api.clubs.schemas import ClubPublicMin
from app.api.events import questions
from app.api.cohosts.schemas import CohostRef
from app.api.event_partners.schemas import EventPartnerOut
from app.api.users.schemas import UserPublic
from app.api.interests.schemas import InterestPublic, TopicRef
from app.response import CustomHTTPException
from app.core.response.base_model import CustomBaseModel
from app.api.auth.schemas import Token
from app.api.discover.geo import pin_from_form


class FieldTypes(enum.Enum):
    text = "text"
    number = "number"
    email = "email"
    url = "url"
    tel = "tel"
    date = "date"
    time = "time"
    datetime = "datetime"
    checkbox = "checkbox"
    radio = "radio"
    select = "select"
    textarea = "textarea"
    file = "file"
    image = "image"


class QuestionCondition(CustomBaseModel):
    """`show_if`: the question is shown only when the earlier question `key`
    was answered with one of `any_of` (app/api/events/questions.py)."""
    key: str
    any_of: list[str] = Field(default_factory=list)


class EventAdditionalDetail(CustomBaseModel):
    """One registration question. Sent (every response that carries a form)
    by questions.wire: one with `show_if` as `required: false` plus
    `required_when_shown`, which old apps ignore. Read from a client, a
    `required_when_shown` is the club's setting; kept, it is `required`
    (dump with context={"stored": True}; questions.stored)."""
    key: str
    label: str
    field_type: FieldTypes
    required: bool = True
    options: list[str] | None = None
    show_if: QuestionCondition | None = None

    @model_validator(mode="before")
    @classmethod
    def _required_when_shown(cls, data: Any) -> Any:
        if isinstance(data, dict) and data.get("required_when_shown") is not None:
            data = {**data, "required": data["required_when_shown"]}
        return data

    @model_serializer(mode="wrap")
    def _out(self, handler, info):
        data = handler(self)
        if not isinstance(data, dict):
            return data
        return questions.stored(data) if (info.context or {}).get("stored") else questions.wire(data)

    def to_store(self) -> dict:
        """The question as events.additional_details keeps it."""
        return self.model_dump(mode="json", context={"stored": True})


SPEAKER_BIO_MAX = 600
SPEAKER_LINK_MAX = 500


class EventSpeakerCreate(CustomBaseModel):
    """Schema for creating/updating event speakers."""
    name: str = Field(..., min_length=1, max_length=100)
    designation: str | None = Field(None, max_length=200)
    photo_url: str | None = Field(None)  # URL or base64 image data
    photo_index: int | None = Field(None) # Index in the uploaded files list
    id: int | None = Field(None) # ID for updating existing speakers
    # Left out, an existing speaker keeps theirs: older clients do not send these.
    bio: str | None = Field(None)
    link: str | None = Field(None)
    # The speakers directory (app/api/speakers, docs/SPEAKERS.md). A profile
    # picked from the club's past speakers (or a claimed one); left out, a
    # linked row keeps its profile and a new one is matched or made. The
    # talk's title, kept as sent; left out, the row keeps its own.
    speaker_profile_id: int | None = Field(None, ge=1)
    talk_title: str | None = Field(None)

    @field_validator("talk_title", mode="before")
    @classmethod
    def _talk_title(cls, v):
        from app.api.speakers.links import clean_title

        return clean_title(v)

    @field_validator("bio", mode="before")
    @classmethod
    def _bio(cls, v):
        if v is None:
            return None
        if not isinstance(v, str):
            raise ValueError("A speaker's bio must be text.")
        v = v.strip()
        if len(v) > SPEAKER_BIO_MAX:
            raise ValueError(f"A speaker's bio can be at most {SPEAKER_BIO_MAX} characters.")
        return v or None

    @field_validator("link", mode="before")
    @classmethod
    def _link(cls, v):
        if v is None:
            return None
        if not isinstance(v, str):
            raise ValueError("A speaker's link must be a web address.")
        v = v.strip()
        if not v:
            return None
        parts = urlsplit(v)
        if parts.scheme.lower() not in ("http", "https") or not parts.netloc or any(c.isspace() for c in v):
            raise ValueError("A speaker's link must be a web address starting with http:// or https://.")
        if len(v) > SPEAKER_LINK_MAX:
            raise ValueError(f"A speaker's link can be at most {SPEAKER_LINK_MAX} characters.")
        return v


class EventSpeakerPublic(CustomBaseModel):
    """Schema for event speaker response."""
    id: int
    name: str
    designation: str | None = None
    photo: dict | None = None
    bio: str | None = None
    link: str | None = None
    display_order: int = 0
    #: The speakers directory: the profile this row belongs to, what they
    #: talk about here, and the profile's public page (/speakers/{slug};
    #: null when the profile is hidden).
    speaker_profile_id: int | None = None
    talk_title: str | None = None
    profile_slug: str | None = None


class EventCategoryBase(CustomBaseModel):
    name: str = Field(...)
    icon: str | None = Field(None)
    icon_type: str | None = Field(None)


class EventCategoryPublic(EventCategoryBase):
    id: int = Field(...)


class EventCategoryCreate(EventCategoryBase):
    pass


class EventBaseMin(CustomBaseModel):
    name: str = Field(min_length=3, max_length=100)
    poster: dict | None = Field(None)
    event_datetime: AwareDatetime = Field(...)
    has_fee: bool = Field(False)
    reg_fee: float | None = Field(None)
    duration: float = Field(...)
    location_name: str | None = Field(None)
    has_prize: bool = Field(False)
    prize_amount: float | None = Field(None)
    merch_enabled: bool = Field(False)
    swag_enabled: bool = Field(False)
    is_online: bool | None = Field(False)
    reg_startdate: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    reg_enddate: datetime | None = Field(None)
    page_views: int = Field(0)
    status: str = Field(...)


class EventBase(EventBaseMin):
    images: list[str] = Field([])
    about: str | None = Field(None)
    contact_phone: str | None = Field(None)
    max_participants: int | None = Field(None)
    contact_email: str | None = Field(None)
    url: str | None = Field(None)


class EventPublicMin(EventBaseMin):
    id: int = Field(...)
    category: EventCategoryPublic = Field(...)
    club: ClubPublicMin | None = Field(None)
    interests: list[InterestPublic] | None = Field(None)


class Event(EventBase):
    id: int = Field(...)
    category_id: int = Field(...)
    club_id: int | None = Field(...)
    additional_details: list[EventAdditionalDetail] | None = Field(None)
    event_guidelines: str | None = Field(None)


#: The pin's form fields: range-checked here, paired by pin_from_form.
def _lat_form():
    return Form(None, ge=-90, le=90, description="The venue's latitude, from the dashboard's map; sent with lng")


def _lng_form():
    return Form(None, ge=-180, le=180, description="The venue's longitude, from the dashboard's map; sent with lat")


def parse_store_item_ids(raw: Optional[str]) -> Optional[list[str]]:
    """The form's `store_item_ids`: a JSON array of item ids, or None when
    the form did not send it (a form posts "" as omitted). Each id is checked
    against the club's store when it is used (store.service.check_offers)."""
    if raw is None or not raw.strip():
        return None
    try:
        value = json.loads(raw)
    except json.JSONDecodeError:
        value = None
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value) or len(value) > 200:
        raise CustomHTTPException(
            status_code=422,
            message="store_item_ids must be a JSON array of item ids",
            errors={"store_item_ids": "a JSON array of up to 200 item ids"},
        )
    return value


def parse_interest_ids(raw: Optional[str]) -> list[int]:
    """The form's `interest_ids`: comma-separated ids ("3,7"). A JSON array
    ("[3,7]") is read too, since the field's default always was "[]"; nothing,
    "" and "[]" are no interests. Never None: an edit that removed every
    interest is a list to save, not a missing one (the update loops over it)."""
    text = (raw or "").strip()
    if not text:
        return []
    try:
        if text.startswith("["):
            value = json.loads(text)
            if not isinstance(value, list):
                raise ValueError
            return [int(x) for x in value]
        return [int(x) for x in text.split(",") if x.strip()]
    except (ValueError, TypeError, json.JSONDecodeError):
        raise CustomHTTPException(
            status_code=400,
            message="Invalid interest_ids format, expected comma seperated integers",
        )


#: The events.event_tag column's width.
EVENT_TAG_MAX = 50


class EventCreate:
    def __init__(
        self,
        name: str = Form(..., min_length=3, max_length=100),
        poster: Optional[UploadFile] = File(None),
        event_datetime: datetime = Form(...),  # ISO format string
        has_fee: bool = Form(False),
        reg_fee: Optional[float] = Form(None),
        duration: float = Form(...),
        location_name: Optional[str] = Form(None),
        # A map link for the venue; a point is read from it for "near you".
        location_link: Optional[str] = Form(None, max_length=2000),
        # A pin from the dashboard's map: the point itself, above any link's.
        lat: Optional[float] = _lat_form(),
        lng: Optional[float] = _lng_form(),
        has_prize: bool = Form(False),
        prize_amount: Optional[float] = Form(None),
        is_online: bool = Form(False),
        merch_enabled: Optional[bool] = Form(None),
        swag_enabled: Optional[bool] = Form(None),
        # The club's store items the event offers, in order: a JSON array of
        # item ids ("[]" offers none). Omitted leaves the offers as they are.
        store_item_ids: Optional[str] = Form(None),
        reg_startdate: str = Form(
            default_factory=lambda: datetime.now(timezone.utc).isoformat()
        ),  # ISO string
        reg_enddate: Optional[str] = Form(None),  # ISO format string
        # images: Optional[str] = Form("[]"),  # JSON string
        about: Optional[str] = Form(None),
        contact_name: Optional[str] = Form(None),
        contact_phone: Optional[str] = Form(None),
        contact_email: Optional[str] = Form(None),
        url: Optional[str] = Form(None),
        category_id: int = Form(...),
        club_id: Optional[int] = Form(None),
        interest_ids: Optional[str] = Form(""),  # JSON string
        max_participants: Optional[int] = Form(None),
        additional_details: Optional[str] = Form("[]"),  # JSON string
        event_guidelines: Optional[str] = Form(None),
        event_tag: Optional[str] = Form(None, max_length=EVENT_TAG_MAX),  # Event tag like "Free", "Paid", etc.
        speakers: Optional[str] = Form("[]"),  # JSON array of speakers
        ticket_template_id: Optional[int] = Form(None),
        certificate_template_id: Optional[int] = Form(None),
        # Where the event starts on its status clock: a draft stays off the
        # app and refuses check-ins until it is published.
        status: Optional[str] = Form(None, pattern="^(draft|published)$"),
        # "Confirm each registration" (docs/APPROVALS.md). Omitted leaves it as it is.
        requires_approval: Optional[bool] = Form(None),
        # The public "High demand" label, instead of any request numbers. Omitted leaves it as it is.
        high_demand_label: Optional[bool] = Form(None),
        # Batch 15: when applicants hear back ("You'll hear by Mon 25 Jan"), for
        # the "Needs approval" card. Omitted: none on create; an edit leaves it
        # as it is, and clear_fields "decide_by" empties it.
        decide_by: Optional[datetime] = Form(None),
        # Guests may give a free ticket back by the link in their emails (app/api/ticket_cancel).
        # Omitted: on for a new event; an edit leaves it as it is.
        allow_self_cancel: Optional[bool] = Form(None),
        # "I agree to the guidelines" at registration (batch 4). Omitted: off for a new event.
        guidelines_agreement: Optional[bool] = Form(None),
        # "Accept registrations paid outside MyOtherApp" (Places and money; app/api/partner).
        # Omitted: off for a new event; an edit leaves it as it is.
        external_payments_allowed: Optional[bool] = Form(None),
        # Batch 5: the venue's address and a getting-there note, shown under
        # the map, and the city when the venue's words do not say it.
        # Omitted leaves them as they are; "" clears.
        venue_address: Optional[str] = Form(None, max_length=300),
        venue_notes: Optional[str] = Form(None, max_length=500),
        city_name: Optional[str] = Form(None, max_length=80),
        # Batch 25: which way in ("Gate 2"). Omitted leaves it as it is; clear with clear_fields.
        entry_point: Optional[str] = Form(None, max_length=80),
    ):
        self.venue_address = venue_address
        self.venue_notes = venue_notes
        self.city_name = city_name
        self.entry_point = entry_point
        self.name = name
        self.requires_approval = requires_approval
        self.high_demand_label = high_demand_label
        self.decide_by = decide_by
        self.allow_self_cancel = allow_self_cancel
        self.guidelines_agreement = guidelines_agreement
        self.external_payments_allowed = external_payments_allowed
        self.poster = poster
        self.status = status
        self.event_datetime = event_datetime
        self.has_fee = has_fee
        self.reg_fee = reg_fee
        self.duration = duration
        self.location_name = location_name
        self.location_link = location_link
        self.pin = pin_from_form(lat, lng)
        self.has_prize = has_prize
        self.prize_amount = prize_amount
        self.is_online = is_online
        self.merch_enabled = merch_enabled
        self.swag_enabled = swag_enabled
        self.store_item_ids = parse_store_item_ids(store_item_ids)
        self.reg_startdate = datetime.fromisoformat(reg_startdate)
        self.reg_enddate = datetime.fromisoformat(reg_enddate) if reg_enddate else None
        # self.images = json.loads(images)  # Convert JSON string to list
        self.about = about
        self.contact_name = contact_name
        self.contact_phone = contact_phone
        self.contact_email = contact_email
        self.url = url
        self.category_id = category_id
        self.club_id = club_id
        self.interest_ids = parse_interest_ids(interest_ids)
        self.max_participants = max_participants
        self.event_guidelines = event_guidelines
        self.event_tag = event_tag
        self.ticket_template_id = ticket_template_id
        self.certificate_template_id = certificate_template_id
        try:
            self.additional_details = [
                EventAdditionalDetail(**detail)
                for detail in json.loads(additional_details)
            ]
        except json.JSONDecodeError:
            raise CustomHTTPException(
                status_code=400,
                message="Invalid JSON format for additional_details",
            )
        except ValidationError as e:
            raise RequestValidationError(e.errors())
        
        # Parse speakers JSON
        try:
            speakers_data = json.loads(speakers) if speakers else []
            self.speakers = [
                EventSpeakerCreate(**speaker) if isinstance(speaker, dict) else speaker
                for speaker in speakers_data
            ]
        except json.JSONDecodeError:
            raise CustomHTTPException(
                status_code=400,
                message="Invalid JSON format for speakers",
            )
        except ValidationError as e:
            raise RequestValidationError(e.errors())


class EventEdit(EventCreate):

    def __init__(
        self,
        name: str = Form(..., min_length=3, max_length=100),
        poster: Optional[UploadFile] = File(None),
        event_datetime: datetime = Form(...),  # ISO format string
        has_fee: bool = Form(False),
        reg_fee: Optional[float] = Form(None),
        duration: float = Form(...),
        location_name: Optional[str] = Form(None),
        # A map link for the venue; a point is read from it for "near you". Omitted keeps the
        # link (a form posts "" as omitted), so removing it takes clear_location_link.
        location_link: Optional[str] = Form(None, max_length=2000),
        clear_location_link: bool = Form(False),
        # A pin from the dashboard's map. It stays through later saves and
        # link changes until new values replace it, or clear_point drops it
        # back to the point the link or the venue's words give.
        lat: Optional[float] = _lat_form(),
        lng: Optional[float] = _lng_form(),
        clear_point: bool = Form(False),
        has_prize: bool = Form(False),
        prize_amount: Optional[float] = Form(None),
        is_online: bool = Form(False),
        merch_enabled: Optional[bool] = Form(None),
        swag_enabled: Optional[bool] = Form(None),
        # The club's store items the event offers, in order: a JSON array of
        # item ids ("[]" offers none). Omitted leaves the offers as they are.
        store_item_ids: Optional[str] = Form(None),
        reg_startdate: str = Form(
            default_factory=lambda: datetime.now(timezone.utc).isoformat()
        ),  # ISO string
        reg_enddate: Optional[str] = Form(None),  # ISO format string
        # images: Optional[str] = Form("[]"),  # JSON string
        about: Optional[str] = Form(None),
        contact_name: Optional[str] = Form(None),
        contact_phone: Optional[str] = Form(None),
        contact_email: Optional[str] = Form(None),
        url: Optional[str] = Form(None),
        category_id: int = Form(...),
        club_id: Optional[int] = Form(None),
        interest_ids: Optional[str] = Form("[]"),  # JSON string
        additional_details: Optional[str] = Form("[]"),  # JSON string
        event_guidelines: Optional[str] = Form(None),
        max_participants: Optional[int] = Form(None),
        event_tag: Optional[str] = Form(None, max_length=EVENT_TAG_MAX),
        speakers: Optional[str] = Form("[]"),
        ticket_template_id: Optional[int] = Form(None),
        certificate_template_id: Optional[int] = Form(None),
        # "Confirm each registration" (docs/APPROVALS.md). Omitted leaves it as it is.
        requires_approval: Optional[bool] = Form(None),
        # The public "High demand" label. Omitted leaves it as it is.
        high_demand_label: Optional[bool] = Form(None),
        # Batch 15: when applicants hear back. Omitted leaves it as it is; clear_fields "decide_by" empties it.
        decide_by: Optional[datetime] = Form(None),
        # "Let guests give their ticket back". Omitted leaves it as it is.
        allow_self_cancel: Optional[bool] = Form(None),
        # "I agree to the guidelines" at registration. Omitted leaves it as it is.
        guidelines_agreement: Optional[bool] = Form(None),
        # "Accept registrations paid outside MyOtherApp". Omitted leaves it as it is.
        external_payments_allowed: Optional[bool] = Form(None),
        # Batch 5: venue address / notes, typed city. Omitted (or empty) leaves them as they are;
        # to empty one, name it in clear_fields ("venue_address,venue_notes,city_name").
        venue_address: Optional[str] = Form(None, max_length=300),
        venue_notes: Optional[str] = Form(None, max_length=500),
        city_name: Optional[str] = Form(None, max_length=80),
        clear_fields: Optional[str] = Form(None, max_length=200),
        entry_point: Optional[str] = Form(None, max_length=80),
    ):
        super().__init__(
            name=name,
            poster=poster,
            event_datetime=event_datetime,
            has_fee=has_fee,
            reg_fee=reg_fee,
            duration=duration,
            location_name=location_name,
            location_link=location_link,
            lat=lat,
            lng=lng,
            has_prize=has_prize,
            prize_amount=prize_amount,
            is_online=is_online,
            merch_enabled=merch_enabled,
            swag_enabled=swag_enabled,
            store_item_ids=store_item_ids,
            reg_startdate=reg_startdate,
            reg_enddate=reg_enddate,
            # images,
            about=about,
            contact_name=contact_name,
            contact_phone=contact_phone,
            contact_email=contact_email,
            url=url,
            category_id=category_id,
            club_id=club_id,
            interest_ids=interest_ids,
            additional_details=additional_details,
            max_participants=max_participants,
            event_guidelines=event_guidelines,
            event_tag=event_tag,
            speakers=speakers,
            ticket_template_id=ticket_template_id,
            certificate_template_id=certificate_template_id,
            requires_approval=requires_approval,
            high_demand_label=high_demand_label,
            decide_by=decide_by,
            allow_self_cancel=allow_self_cancel,
            guidelines_agreement=guidelines_agreement,
            external_payments_allowed=external_payments_allowed,
            venue_address=venue_address,
            venue_notes=venue_notes,
            city_name=city_name,
            entry_point=entry_point,
        )
        self.clear_fields = {f.strip() for f in (clear_fields or "").split(",") if f.strip()}
        self.clear_location_link = clear_location_link
        self.clear_point = clear_point


class EventRatingCreate(CustomBaseModel):
    rating: float = Field(..., ge=0, le=5)
    review: str | None = Field(None)
    #: "Show my name" with the review (batch 8). Off by default: ratings are anonymous to clubs.
    show_name: bool = False
    #: "What stood out?" (batch 8, D11): chips from the event's `rating_chips`, at most 5.
    tags: list[str] = Field(default_factory=list, max_length=10)


class EventRating(EventRatingCreate):
    id: UUID
    event_id: int
    user_id: int
    created_at: datetime

    @field_validator("tags", mode="before")
    @classmethod
    def _no_tags(cls, v):
        return [] if v is None else v
    
    
# RESPONSE MODELs


class EventCategoryResponse(CustomBaseModel):
    id: int
    name: str
    icon: str | None = None
    icon_type: str | None = None


class EventClubDetail(CustomBaseModel):
    id: int = Field(...)
    name: str = Field(...)
    slug: str = Field(...)
    logo: dict | None = Field(None)


class EventInfoClub(EventClubDetail):
    """The club on GET /events/info: as everywhere, and whether the
    registration form offers "Get updates from <club> on WhatsApp" (the club
    can broadcast from its own number: club_whatsapp.consent.offered)."""

    whatsapp_updates: bool = Field(False)


class EventInterestDetail(CustomBaseModel):
    id: int = Field(...)
    name: str = Field(...)
    icon: str | None = Field(None)
    icon_type: str | None = Field(None)
    # Its topic (GET /interests/list has the tree), and its address.
    category_id: int | None = Field(None)
    slug: str | None = Field(None)

    @field_validator("icon_type", mode="before")
    @classmethod
    def _extract_icon_type_value(cls, value):
        return value.value if hasattr(value, "value") else value


class EventCategoryDetail(CustomBaseModel):
    id: int = Field(...)
    name: str = Field(...)
    icon: str | None = Field(None)
    icon_type: str | None = Field(None)

    @field_validator("icon_type", mode="before")
    @classmethod
    def _extract_icon_type_value(cls, value):
        return value.value if hasattr(value, "value") else value


def _high_demand_from_label(cls, data):
    """`high_demand` from the event's own column, for a row handed over as a
    dict (jsonable_encoder leaves the model's properties out)."""
    if isinstance(data, dict) and "high_demand" not in data and "high_demand_label" in data:
        return {**data, "high_demand": bool(data["high_demand_label"])}
    return data


class EventCreateUpdateResponse(CustomBaseModel):
    id: int = Field(...)
    name: str = Field(...)
    slug: str = Field(...)
    poster: dict | None = Field(None)
    event_datetime: datetime = Field(...)
    duration: float = Field(...)
    location_name: str | None = Field(None)
    location_link: str | None = Field(None)
    # Batch 5: the venue's address and getting-there note, and the city the club typed (null: from the venue).
    venue_address: str | None = Field(None)
    venue_notes: str | None = Field(None)
    city_name: str | None = Field(None)
    #: Batch 25: which way in, e.g. "Gate 2".
    entry_point: str | None = Field(None)
    # The venue's point as it stands after the save, and where it came from:
    # 'manual' (a pin), 'link' (the map link) or 'geocoded' (the venue's
    # words). A point still to be found after the save is null here.
    lat: float | None = Field(None)
    lng: float | None = Field(None)
    geo_source: str | None = Field(None)
    has_fee: bool = Field(...)
    reg_fee: float | None = Field(None)
    has_prize: bool = Field(True)
    prize_amount: float | None = Field(None)
    is_online: bool | None = Field(False)
    reg_startdate: datetime = Field(...)
    reg_enddate: datetime | None = Field(None)
    created_at: datetime = Field(...)
    updated_at: datetime = Field(...)
    club: EventClubDetail | None = Field(None)
    category: EventCategoryDetail = Field(...)
    interests: list[EventInterestDetail] | None = Field(None)
    # The distinct topics of its interests, in topic order.
    topics: list[TopicRef] = Field(default_factory=list)
    additional_details: list[EventAdditionalDetail] | None = Field(None)
    event_guidelines: str | None = Field(None)
    max_participants: int | None = Field(None)
    #: "Confirm each registration": the form makes requests the club decides (docs/APPROVALS.md).
    requires_approval: bool = Field(False)
    #: The club's "High demand" label for the public page.
    high_demand_label: bool = Field(False)
    #: Batch 15: when applicants hear back ("You'll hear by Mon 25 Jan"); null: none set.
    decide_by: datetime | None = Field(None)
    #: Guests may give a free ticket back by their emails' link (app/api/ticket_cancel).
    allow_self_cancel: bool = Field(True)
    #: Registration asks "I agree to the guidelines" (event_guidelines) and keeps the agreement.
    guidelines_agreement: bool = Field(False)
    #: "Accept registrations paid outside MyOtherApp" (the Integrations API, app/api/partner).
    external_payments_allowed: bool = Field(False)
    #: The questions' version (event_form_revisions) and when it was saved;
    #: null until the questions are first changed (app/api/missing_answers).
    form_version: int | None = Field(None)
    form_changed_at: datetime | None = Field(None)


class EventListResponse(CustomBaseModel):
    id: int = Field(...)
    name: str = Field(...)
    slug: str = Field(...)
    poster: dict | None = Field(None)
    event_datetime: datetime = Field(...)
    duration: float = Field(...)
    location_name: str | None = Field(None)
    has_fee: bool = Field(...)
    has_prize: bool = Field(True)
    prize_amount: float | None = Field(None)
    is_online: bool | None = Field(False)
    reg_startdate: datetime = Field(...)
    reg_enddate: datetime | None = Field(None)
    club: EventClubDetail | None = Field(None)
    #: The clubs co-hosting it (app/api/cohosts); the host is `club`.
    cohosts: list[CohostRef] = Field(default_factory=list)
    category: EventCategoryDetail = Field(...)
    page_views: int = Field(0)
    #: "Confirm each registration" (docs/APPROVALS.md), and the club's
    #: "High demand" label: show the chip, never a number.
    requires_approval: bool = Field(False)
    high_demand: bool = Field(False)
    # User-specific fields (only populated when authenticated and registered)
    is_attended: bool | None = Field(None)
    # A paid event's registration still waiting for its payment is not a ticket yet.
    is_paid: bool | None = Field(None)
    ticket_id: str | None = Field(None)
    ticket_url: str | None = Field(None)
    # The organiser revoked this ticket: the door refuses it. Null when the
    # caller has no registration for the event.
    ticket_revoked: bool | None = Field(None)
    # Whether the caller holds a certificate for it, by the rule the PDF and
    # the image follow (events.certificates.availability): issued by the
    # organiser and not revoked. A speaker issued one without checking in
    # holds one; checking in alone never gives one, so this stays false
    # until the organiser issues -- forever, at an event that issues none.
    has_certificate: bool | None = Field(None)
    certificate_revoked: bool | None = Field(None)
    #: Batch 9: issued, and unlocked once the viewer sends the event's feedback.
    certificate_waits_for_feedback: bool | None = Field(None)
    #: The certificate's public page (myotherapp.in/certificates/{public id}),
    #: to open and share; and the number printed on it. Neither is made from
    #: the ticket id, which must never be built into either. Null unless
    #: has_certificate.
    certificate_url: str | None = Field(None)
    certificate_no: str | None = Field(None)
    #: The ticket type the caller's registration was bought as, as the ticket
    #: prints it (EventRegistrationsLink.ticket_label). Null when the caller
    #: has no registration for the event, or its ticket names no type.
    ticket_label: str | None = Field(None)
    #: Batch 9 (the app's Tickets tab): what the caller paid for this
    #: registration as stored (0 when unpaid; null when not registered), and
    #: its ticket type's name (the label printed on the ticket, else the
    #: type's own name).
    paid_amount: float | None = Field(None)
    paid_amount_paise: int | None = Field(None)
    ticket_type_name: str | None = Field(None)
    #: While the club asks the caller for answers they're missing:
    #: {"count", "url", "deadline"}; null otherwise (app/api/missing_answers).
    answers_needed: dict | None = Field(None)
    #: Batch 21 (app T5, past tickets): the signed-in caller's own star
    #: rating of the event, 1–5, or null when they have not rated it.
    user_rating: int | None = Field(None)

    @model_validator(mode="before")
    @classmethod
    def fill_high_demand(cls, data):
        return _high_demand_from_label(cls, data)


class EventListResponseSelf(CustomBaseModel):
    id: int = Field(...)
    name: str = Field(...)
    slug: str = Field(...)
    poster: dict | None = Field(None)
    event_datetime: datetime = Field(...)
    duration: float = Field(...)
    location_name: str | None = Field(None)
    has_fee: bool = Field(...)
    # The ticket price, for the list's "₹200 entry"; without it every paid
    # event read "Free" there.
    reg_fee: float | None = Field(None)
    has_prize: bool = Field(True)
    prize_amount: float | None = Field(None)
    is_online: bool | None = Field(False)
    reg_startdate: datetime = Field(...)
    reg_enddate: datetime | None = Field(None)
    category: EventCategoryDetail = Field(...)
    page_views: int = Field(0)
    registration_count: int = Field(0)
    attended_count: int = Field(0)
    #: Where the event is on its status clock: draft, published, live, closed, archived.
    status: str = Field("published")
    #: The status plus "ended" (end passed, closeout not done): batch 3. Null from older code paths.
    stage: Optional[str] = Field(None)
    #: What the organiser checks the row for.
    checked_in: int = Field(0)
    max_participants: Optional[int] = Field(None)
    collected: float = Field(0)
    outstanding: float = Field(0)
    door_open: bool = Field(False)
    registration_open: bool = Field(False)
    ends_at: Optional[datetime] = Field(None)
    # The row's one-line status on /v2/events (club O2): {kind, at, count, of,
    # missing}; null when there is nothing to say (app.api.clubs.events_list.row_hint).
    hint: Optional[dict] = Field(None)
    #: Confirm each registration, and its requests: waiting, and all of them
    #: (docs/APPROVALS.md). Filled on the club's own list.
    requires_approval: bool = Field(False)
    high_demand_label: bool = Field(False)
    requests_pending: int = Field(0)
    requests_total: int = Field(0)
    #: The event's club (the host), the clubs co-hosting it, and, on the
    #: club's own list, the club's place on it: "host" or "cohost"
    #: (app/api/cohosts, docs/COHOSTS.md).
    club: EventClubDetail | None = Field(None)
    cohosts: list[CohostRef] = Field(default_factory=list)
    viewer_role: Optional[str] = Field(None)
    #: On the club's own list: the questions' version and when it was saved
    #: (null until they first change; app/api/missing_answers).
    form_version: Optional[int] = Field(None)
    form_changed_at: Optional[datetime] = Field(None)


class EventAdminListResponse(CustomBaseModel):
    """Admin event listing — club is optional since Events.club_id is nullable."""

    id: int = Field(...)
    name: str = Field(...)
    poster: dict | None = Field(None)
    event_datetime: datetime = Field(...)
    duration: float | None = Field(None)
    location_name: str | None = Field(None)
    has_fee: bool = Field(...)
    reg_fee: float | None = Field(None)
    has_prize: bool = Field(False)
    prize_amount: float | None = Field(None)
    is_online: bool | None = Field(False)
    reg_startdate: datetime | None = Field(None)
    reg_enddate: datetime | None = Field(None)
    page_views: int = Field(0)
    is_deleted: bool = Field(False)
    category: EventCategoryDetail | None = Field(None)
    club: EventClubDetail | None = Field(None)
    interests: list[EventInterestDetail] | None = Field(None)
    topics: list[TopicRef] = Field(default_factory=list)

    #: How many people registered, and how many were marked present.
    #:
    #: Defaulted rather than required: an event that has finished with
    #: `attended_count` at zero and registrations above it is the one an admin
    #: is looking for -- certificates and winners are both blocked until the
    #: club marks attendance -- and a missing count must not be mistaken for
    #: a marked zero. The list fills both for every row it returns.
    registration_count: int = Field(0)
    attended_count: int = Field(0)
    #: Batch 3: capacity (null = no limit), places left, the stage (status plus
    #: "ended"), and whether an admin hid it from discovery.
    max_participants: Optional[int] = Field(None)
    places_left: Optional[int] = Field(None)
    stage: Optional[str] = Field(None)
    hidden_from_discovery: bool = Field(False)
    #: Confirm each registration, and its requests: waiting, and all of them
    #: (docs/APPROVALS.md). The list fills both counts for every row.
    requires_approval: bool = Field(False)
    high_demand_label: bool = Field(False)
    requests_pending: int = Field(0)
    requests_total: int = Field(0)
    #: The clubs co-hosting it (app/api/cohosts); the host is `club`.
    cohosts: list[CohostRef] = Field(default_factory=list)


class EventFileResponse(CustomBaseModel):
    """Response model for event files/downloads."""
    name: str
    url: str


from app.api.ticketing.schemas import PublicTicketing  # noqa: E402


class EventDetailResponse(CustomBaseModel):
    id: int = Field(...)
    name: str = Field(...)
    slug: str = Field(...)
    poster: dict | None = Field(None)
    event_datetime: datetime = Field(...)
    duration: float = Field(...)
    location_name: str | None = Field(None)
    location_link: str | None = Field(None)
    # Batch 5: the venue's address and getting-there note, and the city the club typed (null: from the venue).
    venue_address: str | None = Field(None)
    venue_notes: str | None = Field(None)
    city_name: str | None = Field(None)
    #: Batch 25: which way in, e.g. "Gate 2".
    entry_point: str | None = Field(None)
    # The city as the breadcrumb shows it: {slug, name, state, known} (app/core/cities.py).
    city: dict | None = Field(None)
    # Moved to a new date after publishing (batch 5): the first date it had, and when it moved.
    rescheduled_from: datetime | None = Field(None)
    rescheduled_at: datetime | None = Field(None)
    # The short address to share (O25): {PUBLIC_SITE_URL}/e/{slug}, 301 to the page (batch 8: the site host).
    short_url: str | None = Field(None)
    # Paid tickets may be given back for a refund by the guest (app/api/ticket_cancel),
    # until this time (null: until the event starts). The app's ticket sheet reads them.
    paid_self_cancel: bool = Field(False)
    paid_self_cancel_until: datetime | None = Field(None)
    # "Certificate after feedback" (batch 9): the app says "finishing unlocks your certificate".
    certificate_after_feedback: bool = Field(False)
    # Batch 10: when the survey closed and that lock lifted for everyone; null while it holds.
    certificate_unlocked_at: datetime | None = Field(None)
    # The admin's event page (E2, batch 9; admins only, null for everyone else):
    # confirmed and waiting counts, this event's refunds {count, amount,
    # amount_paise, this_week, by_club, by_platform}, whose Razorpay holds the
    # ticket money ("platform" | "club"), and the hosts [{club_id, name, role,
    # plan, verified, can_see_guests}].
    confirmed_count: int | None = Field(None)
    waitlist_count: int | None = Field(None)
    refunds: dict | None = Field(None)
    payments_to: str | None = Field(None)
    hosts: list[dict] | None = Field(None)
    # The venue's pin for the dashboard's map, and where it came from:
    # 'manual', 'link' or 'geocoded' (null when there is no point yet).
    lat: float | None = Field(None)
    lng: float | None = Field(None)
    geo_source: str | None = Field(None)
    has_fee: bool = Field(...)
    reg_fee: float | None = Field(None)
    has_prize: bool = Field(True)
    merch_enabled: bool = Field(False)
    swag_enabled: bool = Field(False)
    #: "Confirm each registration": register with `accepts_approval: true`,
    #: and the answer is a request the club decides (docs/APPROVALS.md).
    requires_approval: bool = Field(False)
    #: The club's "High demand" label is on: show the chip, never a number.
    high_demand: bool = Field(False)
    #: The setting itself, for the club's edit form (the same as `high_demand`).
    high_demand_label: bool = Field(False)
    #: Batch 15, the "Needs approval" card (app/api/events/register_card.py):
    #: when applicants hear back (the club's setting; null: none set), the
    #: most on a team (the enabled competition's; null: no teams), and how
    #: many questions an applicant sees at the start (conditional ones left out).
    decide_by: datetime | None = Field(None)
    team_max: int | None = Field(None)
    questions_count: int = Field(0)
    #: Batch 17: the online card's platform (app/api/events/online.py); null when not online or unknown.
    online_platform: str | None = Field(None)
    #: Guests may give a free ticket back by their emails' link (app/api/ticket_cancel).
    allow_self_cancel: bool = Field(True)
    #: Registration asks "I agree to the guidelines" (event_guidelines) and keeps the agreement.
    guidelines_agreement: bool = Field(False)
    #: "Accept registrations paid outside MyOtherApp" (the Integrations API, app/api/partner).
    external_payments_allowed: bool = Field(False)
    prize_amount: float | None = Field(None)
    is_online: bool | None = Field(False)
    reg_startdate: datetime = Field(...)
    reg_enddate: datetime | None = Field(None)
    club: EventInfoClub | None = Field(None)
    category: EventCategoryDetail = Field(...)
    interests: list[EventInterestDetail] | None = Field(None)
    # The distinct topics of its interests, in topic order.
    topics: list[TopicRef] = Field(default_factory=list)
    additional_details: list[EventAdditionalDetail] | None = Field(None)
    rating: float = Field(...)
    total_rating: int = Field(...)
    about: str | None = Field(None)
    contact_name: str | None = Field(None)
    contact_phone: str | None = Field(None)
    contact_email: str | None = Field(None)
    url: str | None = Field(None)
    event_guidelines: str | None = Field(None)
    #: The organiser's label ("Workshop", "Members only"), for the edit form.
    event_tag: str | None = Field(None)
    max_participants: int | None = Field(None)
    page_views: int = Field(0)
    #: The status clock, so the console can say "draft" or "closed" without a second call.
    status: str = Field("published")
    status_clock: bool = Field(True)
    #: When `status` is "cancelled": {"reason", "cancelled_at"} (app/api/club_ops). Null otherwise.
    cancellation: dict | None = Field(None)
    #: The link-preview picture: the poster made 1200 x 630 for social posting; null until it is made (app/api/social).
    share_image_url: str | None = Field(None)
    #: The event's quest: {"enabled", "can_take_part"} -- on, and whether the
    #: signed-in viewer holds a live ticket (feature-register/quests/CONTRACT.md §8.5).
    quest: dict | None = Field(None)
    retention_mode: str = Field("keep")
    created_at: datetime | None = Field(None)
    #: To an admin: the event's old slugs, which still answer and redirect, the most recent first (app/api/slugs). Null to anyone else.
    slug_aliases: list[str] | None = Field(None)
    #: Whether the club's plan leaves this event as it was when enforcement
    #: began (subscriptions.gates.grandfathered, its date window included):
    #: no event-scoped lock applies to it. False whenever nothing is enforced
    #: (the switch is off, or there is no Free plan).
    plan_grandfathered: bool = Field(False)
    #: Whose Razorpay account takes this event's ticket and merch payments:
    #: "club" when the club has connected its own and it is working,
    #: "platform" otherwise (app/api/payment_gateways).
    payments_to: str = Field("platform")
    #: The event's own sponsors and partners, each in its order
    #: (app/api/event_partners, docs/EVENT_PARTNERS.md).
    sponsors: list[EventPartnerOut] = Field(default_factory=list)
    partners: list[EventPartnerOut] = Field(default_factory=list)
    #: The clubs co-hosting it (accepted), in the order they accepted; the
    #: host stays `club` (app/api/cohosts, docs/COHOSTS.md).
    cohosts: list[CohostRef] = Field(default_factory=list)
    #: The signed-in club's place on it: "host", "cohost", or null (app
    #: users, visitors, admins).
    viewer_role: Optional[str] = Field(None)
    #: For the host, a co-host or an admin: the questions' version and when it
    #: was saved (null until they first change; app/api/missing_answers).
    #: Null for anyone else.
    form_version: Optional[int] = Field(None)
    form_changed_at: Optional[datetime] = Field(None)
    # User-specific fields (only populated when authenticated)
    is_registered: bool = Field(False)
    #: Null when the viewer is not registered. True for a free event, or a
    #: paid one that is paid; false while a paid event's ticket waits for
    #: payment -- the door refuses that ticket (FEE_UNPAID).
    is_paid: bool | None = Field(None)
    #: The viewer's own registration, for POST /payments/orders when it is
    #: not paid yet. Null when not registered.
    registration_id: str | None = Field(None)
    is_attended: bool = Field(False)
    ticket_id: str | None = Field(None)
    ticket_url: str | None = Field(None)
    #: Whether the viewer holds a certificate for it -- one the organiser
    #: issued, never a check-in on its own -- and whether theirs was revoked
    #: (events.certificates.availability). Null when not registered.
    has_certificate: bool | None = Field(None)
    certificate_revoked: bool | None = Field(None)
    #: Batch 9: issued, and unlocked once the viewer sends the event's feedback.
    certificate_waits_for_feedback: bool | None = Field(None)
    #: As EventListResponse's: the certificate's public page by its public
    #: id, and its number. Null unless has_certificate.
    certificate_url: str | None = Field(None)
    certificate_no: str | None = Field(None)
    #: The viewer's own link to the event's feedback survey, the one its
    #: email sends (`/feedback/{event}/{registration}?k=...`, the app's survey
    #: screen): set once they were checked in and the survey is open (sent,
    #: or its time after the end has come). Null otherwise, and when signed out.
    feedback_url: str | None = Field(None)
    user_rating: float | None = Field(None)
    #: Batch 8: when the event was first published (null for a draft).
    published_at: datetime | None = Field(None)
    #: Batch 8 (D11): the "What stood out?" chips to offer with a rating, once the event is over.
    rating_chips: list[str] | None = Field(None)
    #: Batch 8 (D9): for a guest of an event that is over -- when they were
    #: checked in, their team, how many showed up, and the winners.
    recap: dict | None = Field(None)
    user_position: int | None = Field(None)
    position_label: str | None = Field(None)
    #: Whether People Like You is on for this event (the club's plan has
    #: networking), for the event page's card: told only to someone
    #: registered, null otherwise. Its window is the event's start to an
    #: hour after its end; the list itself opens once they are checked in.
    networking: bool | None = Field(None)
    downloads: list[EventFileResponse] | None = Field(None)
    speakers: list[EventSpeakerPublic] | None = Field(None)
    #: Its ticket types on sale, what is left of each, and the waiting list
    #: (docs/TICKETING.md). Null only from a server without ticket types.
    ticketing: PublicTicketing | None = Field(None)

    @model_validator(mode="before")
    @classmethod
    def fill_high_demand(cls, data):
        return _high_demand_from_label(cls, data)


# REQUEST MODELS


class TicketEventResponse(EventListResponse):
    """A ticket's event: a list row, with where it is on its status clock."""

    #: draft, published, live, closed, archived, or cancelled.
    status: str = Field("published")
    #: When `status` is "cancelled": {"reason", "cancelled_at"} (app/api/club_ops), as the event page says it. Null otherwise.
    cancellation: dict | None = Field(None)


class TicketDetailsResponse(CustomBaseModel):
    ticket_id: str
    event: TicketEventResponse
    #: The ticket type it was bought as, and its name as the ticket prints it
    #: (app/api/ticketing). Null on a ticket that names no type.
    ticket_type_id: int | None = None
    ticket_label: str | None = None
    is_paid: bool
    actual_amount: float | None
    paid_amount: float | None
    payment_receipt: str | None
    is_attended: bool
    attended_on: datetime | None
    user: UserPublic
    created_at: datetime
    #: The certificate's own number, never made from the ticket id.
    certificate_no: str | None = None
    #: The certificate's public page by its public id, while it is issued and
    #: not revoked; null otherwise. Where an older /certificates/{ticket id}
    #: address sends the ticket's holder.
    certificate_url: str | None = None
    #: The organiser revoked this ticket: the door refuses it, and so do its
    #: image, its PDF and its Wallet pass (410, TICKET_REVOKED). Spelled as
    #: the event list already spells it (EventListResponse.ticket_revoked), so
    #: a client reads one name for it everywhere. False on a working ticket.
    ticket_revoked: bool = False
    #: While the club asks the holder for answers they're missing:
    #: {"count", "url", "deadline"}; null otherwise (app/api/missing_answers).
    answers_needed: dict | None = None
    #: The holder only (null for the club, co-hosts and admins): whether
    #: "Cancel my ticket" works now (POST /tickets/cancel/mine/{code}), the
    #: last moment it does, and the refusal code when it doesn't (paid,
    #: started, checked_in, already_cancelled, not_allowed, deadline;
    #: transferred_paid, batch 14: a transferred paid ticket only the club cancels).
    can_cancel: bool | None = None
    cancel_deadline: datetime | None = None
    cancel_refusal: str | None = None
    #: Batch 14, the holder only: {can_transfer, refusal, enabled, cutoff_at,
    #: pending {id, status, to_email, to_email_masked, to_name, created_at,
    #: expires_at} | null, transferred_at, received_by_transfer}.
    transfer: dict | None = None
    #: Batch 14 (website Q27): used at the door, and when.
    checked_in: bool = False
    checked_in_at: datetime | None = None
    #: Batch 17, the holder only, on an online event (app/api/events/online.py):
    #: {platform, opens_at, ends_at, status, join_url}; join_url only while
    #: status is "open" (15 minutes before the start to the end). Null otherwise.
    online_join: dict | None = None


# ─── Networking Discovery ─────────────────────────────────────────────

class NetworkingInterestItem(BaseModel):
    id: int
    name: str
    icon: str | None = None
    icon_type: str | None = None


class NetworkingAttendeeResponse(BaseModel):
    user_id: int
    #: Their profile's handle (GET /profiles/{handle}).
    handle: str | None = None
    #: The caller has saved them to their Network.
    saved: bool = False
    name: str
    profile_pic_url: str | None = None
    organization: str | None = None
    shared_interests: list[NetworkingInterestItem] = Field(default_factory=list)
    match_count: int = 0


class NetworkingAttendeesResponse(BaseModel):
    event_id: int
    event_name: str
    window_closes_at: datetime | None = None
    #: The caller's own "Show me in People Like You": whether the others
    #: see them, for the switch at the top of the page.
    visible: bool = True
    attendees: list[NetworkingAttendeeResponse] = Field(default_factory=list)
    total: int = 0
    #: How many of `attendees` share at least one interest with the caller.
    matches: int = 0
