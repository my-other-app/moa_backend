from datetime import datetime
from typing import List, Optional
from fastapi import File, Form, UploadFile
from pydantic import BaseModel, EmailStr, Field, HttpUrl, field_validator
from app.core.storage.fields import S3Image
from app.api.interests.schemas import InterestPublic, TopicRef
from app.core.response.base_model import CustomBaseModel
from app.api.discover.geo import pin_from_form


class ClubBaseMin(CustomBaseModel):
    name: str = Field(..., min_length=3, max_length=20)
    logo: dict | None = Field(None)
    location_name: str | None = Field(None)


class ClubBase(ClubBaseMin):
    about: str | None = Field(None)


class ClubSocials(CustomBaseModel):
    instagram: HttpUrl | None = None
    linkedin: HttpUrl | None = None
    youtube: HttpUrl | None = None
    website: HttpUrl | None = None


class ClubSocialsCreate(CustomBaseModel):
    instagram: str | None = None
    linkedin: str | None = None
    youtube: str | None = None
    website: str | None = None


def _team_emails(raw: str | None) -> list[str]:
    """The team addresses of an application: trimmed, lower-cased, distinct,
    at most 10; 422 for one that is not an address."""
    from fastapi import HTTPException
    from pydantic import TypeAdapter, ValidationError

    out: list[str] = []
    for part in (raw or "").replace(";", ",").split(","):
        addr = part.strip().lower()
        if not addr or addr in out:
            continue
        try:
            TypeAdapter(EmailStr).validate_python(addr)
        except ValidationError:
            raise HTTPException(422, detail={"team_emails": f"{addr[:80]} is not an email address"})
        out.append(addr)
    if len(out) > 10:
        raise HTTPException(422, detail={"team_emails": "At most 10 addresses"})
    return out


class CreateClub:
    def __init__(
        self,
        email: EmailStr = Form(..., max_length=100),
        phone: str | None = Form(None, max_length=15),
        password: str = Form(..., min_length=6, max_length=100),
        name: str = Form(..., min_length=3, max_length=20),
        logo: UploadFile | None = File(None),
        about: str | None = Form(None),
        org_id: int | None = Form(None),
        location_name: str | None = Form(None),
        location_link: str | None = Form(None),
        contact_phone: str | None = Form(None, max_length=20),
        contact_email: str | None = Form(None, max_length=100),
        interest_ids: str | None = Form(None),
        # club_socials holds 255 a link.
        instagram: str | None = Form(None, max_length=255),
        linkedin: str | None = Form(None, max_length=255),
        youtube: str | None = Form(None, max_length=255),
        website: str | None = Form(None, max_length=255),
        # What the club picked on the pricing page; checked by the endpoint
        # and dropped when it names no public plan or cycle.
        requested_plan: str | None = Form(None),
        requested_cycle: str | None = Form(None),
        # D12 (batch 6): why they want a club (C1), and up to 10 team
        # addresses, comma separated (kept for the admin; no mail is sent).
        application_reason: str | None = Form(None, max_length=1000),
        team_emails: str | None = Form(None, max_length=1100),
    ):
        self.application_reason = " ".join((application_reason or "").split()) or None
        self.team_emails = _team_emails(team_emails)
        self.email = email
        self.phone = phone
        self.password = password
        self.name = name
        self.logo = logo
        self.about = about
        self.org_id = org_id
        self.location_name = location_name
        self.location_link = location_link
        self.interest_ids = (
            [int(i) for i in interest_ids.split(",")] if interest_ids else []
        )
        self.instagram = instagram
        self.linkedin = linkedin
        self.youtube = youtube
        self.website = website
        self.contact_phone = contact_phone
        self.contact_email = contact_email
        self.requested_plan = requested_plan
        self.requested_cycle = requested_cycle


class UpdateClub:
    def __init__(
        self,
        # Ignored on the club's own form: the name, like the handle, changes only through support.
        name: str | None = Form(None, min_length=3, max_length=20),
        logo: UploadFile | None = File(None),
        about: str | None = Form(None),
        org_id: int | None = Form(None),
        location_name: str | None = Form(None),
        location_link: str | None = Form(None),
        contact_phone: str | None = Form(None),
        contact_email: str | None = Form(None),
        interest_ids: str | None = Form(None),
        instagram: str | None = Form(None),
        linkedin: str | None = Form(None),
        youtube: str | None = Form(None),
        website: str | None = Form(None),
        brand_primary: str | None = Form(None),
        brand_secondary: str | None = Form(None),
        tagline: str | None = Form(None, max_length=120),
        # A pin from the dashboard's map: the club's point itself, above any
        # link's. It stays through later saves until new values replace it,
        # or clear_point drops it back to the link's or the words' point.
        lat: float | None = Form(None, ge=-90, le=90),
        lng: float | None = Form(None, ge=-180, le=180),
        clear_point: bool = Form(False),
    ):
        self.pin = pin_from_form(lat, lng)
        self.clear_point = clear_point
        self.name = name
        self.logo = logo
        self.tagline = tagline
        self.brand_primary = brand_primary
        self.brand_secondary = brand_secondary
        self.about = about
        self.org_id = org_id
        self.location_name = location_name
        self.location_link = location_link
        self.interest_ids = (
            [int(i) for i in interest_ids.split(",")] if interest_ids else []
        )
        self.contact_phone = contact_phone
        self.contact_email = contact_email
        self.instagram = instagram
        self.linkedin = linkedin
        self.youtube = youtube
        self.website = website


class CreateClubAdmin(CustomBaseModel):
    email: EmailStr = Field(...)
    name: str = Field(...)


class ClubPublic(ClubBase):
    id: int = Field(...)
    rating: float = Field(...)
    total_ratings: int = Field(...)

    class Config:
        from_attributes = True


class ClubPartnerOut(CustomBaseModel):
    id: int
    name: str
    role: str | None = None
    since: int | None = None
    sort_order: int = 0
    logo: dict | None = None


def _named(v):
    if v is None:
        return None
    v = v.strip()
    if not v:
        raise ValueError("Name the partner")
    return v


class ClubPartnerCreate(CustomBaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    role: str | None = Field(None, max_length=80)
    since: int | None = Field(None, ge=1900, le=2100)

    _name = field_validator("name")(_named)


class ClubPartnerPatch(CustomBaseModel):
    name: str | None = Field(None, min_length=1, max_length=100)
    role: str | None = Field(None, max_length=80)
    since: int | None = Field(None, ge=1900, le=2100)
    sort_order: int | None = Field(None, ge=0, le=10000)

    _name = field_validator("name")(_named)


SOCIALS = ("instagram", "linkedin", "x", "website")


def _link(v):
    """A handle or a link, as typed, trimmed; the pages make the URL."""
    if v is None:
        return None
    v = v.strip()
    return v or None


class ClubTeamMemberOut(CustomBaseModel):
    id: int
    name: str
    role: str | None = None
    instagram: str | None = None
    linkedin: str | None = None
    x: str | None = None
    website: str | None = None
    sort_order: int = 0
    photo: dict | None = None


class ClubTeamMemberCreate(CustomBaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    role: str | None = Field(None, max_length=80)
    instagram: str | None = Field(None, max_length=255)
    linkedin: str | None = Field(None, max_length=255)
    x: str | None = Field(None, max_length=255)
    website: str | None = Field(None, max_length=255)

    _name = field_validator("name")(_named)
    _links = field_validator(*SOCIALS)(_link)


class ClubTeamMemberPatch(CustomBaseModel):
    name: str | None = Field(None, min_length=1, max_length=100)
    role: str | None = Field(None, max_length=80)
    instagram: str | None = Field(None, max_length=255)
    linkedin: str | None = Field(None, max_length=255)
    x: str | None = Field(None, max_length=255)
    website: str | None = Field(None, max_length=255)
    sort_order: int | None = Field(None, ge=0, le=10000)

    _name = field_validator("name")(_named)
    _links = field_validator(*SOCIALS)(_link)


class ClubPublicMin(ClubBaseMin):
    id: int = Field(...)
    rating: float = Field(...)
    total_ratings: int = Field(...)

    class Config:
        from_attributes = True


class NotesBase(CustomBaseModel):
    title: str = Field(...)
    note: str = Field(...)


class NoteCreate(NotesBase):
    pass


class NotesPublic(NotesBase):
    id: int = Field(...)
    club: ClubPublicMin


# RESPONSE MODELS


class ClubCreateUpdateResponse(CustomBaseModel):
    id: int = Field(...)
    name: str = Field(...)
    slug: str = Field(...)
    logo: dict | None = Field(None)
    about: str | None = Field(None)
    org_id: int | None = Field(None)
    location_name: str | None = Field(None)
    location_link: str | None = Field(None)
    # The club's point after the save and where it came from: 'manual', 'link' or 'geocoded'.
    lat: float | None = Field(None)
    lng: float | None = Field(None)
    geo_source: str | None = Field(None)
    contact_phone: str | None = Field(None)
    contact_email: str | None = Field(None)
    created_at: datetime = Field(...)
    updated_at: datetime = Field(...)


class ClubInterestDetailMin(CustomBaseModel):
    id: int = Field(...)
    name: str = Field(..., min_length=2)
    icon: str | None = Field(None)
    icon_type: str | None = Field(None)
    # Its topic (GET /interests/list has the tree), and its address.
    category_id: int | None = Field(None)
    slug: str | None = Field(None)

    @field_validator("icon_type", mode="before")
    @classmethod
    def _icon_type_value(cls, value):
        return getattr(value, "value", value)


class ClubOrgDetail(CustomBaseModel):
    id: int = Field(...)
    name: str = Field(..., min_length=2)
    type: str = Field(..., min_length=2)
    address: str | None = Field(None)
    phone: str | None = Field(None)
    email: str | None = Field(None)


class ClubPublicDetailResponse(CustomBaseModel):
    id: int = Field(...)
    # The form's 3–20 rule is for typing a name, not for reading one back: the
    # column holds 100, and a longer name (an admin's, an import's) made this a 500.
    name: str = Field(...)
    slug: str = Field(...)
    logo: dict | None = Field(None)
    cover: dict | None = Field(None)
    tagline: str | None = Field(None)
    partners: list[ClubPartnerOut] = Field(default_factory=list)
    team: list[ClubTeamMemberOut] = Field(default_factory=list)
    location_name: str | None = Field(None)
    location_link: str | None = Field(None)
    # The club's pin for the dashboard's map, and where it came from:
    # 'manual', 'link' or 'geocoded' (null when it has no point of its own).
    lat: float | None = Field(None)
    lng: float | None = Field(None)
    geo_source: str | None = Field(None)
    about: str | None = Field(None)
    rating: float = Field(...)
    total_ratings: int = Field(...)
    total_events: int = Field(0)
    live_events: int = Field(0)
    past_events: int = Field(0)
    socials: ClubSocials | None = Field(None)
    interests: List[ClubInterestDetailMin] | None = Field(None)
    # The distinct topics of its interests, in topic order.
    topics: list[TopicRef] = Field(default_factory=list)
    followers_count: int = Field(...)
    contact_phone: str | None = Field(None)
    contact_email: str | None = Field(None)
    brand_primary: str | None = Field(None)
    brand_secondary: str | None = Field(None)
    #: Whether to offer "Get updates from <club> on WhatsApp": the club can
    #: broadcast from its own number (club_whatsapp.consent.offered). Signed
    #: in, `user_data.club_updates_whatsapp` is the person's own yes.
    whatsapp_updates: bool = Field(False)
    user_data: dict | None = Field(None)
    org: ClubOrgDetail | None = Field(None)


class ClubOwnerDetail(CustomBaseModel):
    id: int = Field(...)
    full_name: str | None = Field(None)
    username: str | None = Field(None)
    email: str | None = Field(None)


class ClubAdminStats(CustomBaseModel):
    """Totals across every event the club has run."""

    total_registrations: int = Field(0)
    total_attended: int = Field(0)
    total_revenue: float = Field(0)


class ClubAdminFullResponse(ClubPublicDetailResponse):
    """
    The public detail plus what only an admin should see: whether the club is
    verified at all, who owns the login, and the money across its events.
    """

    is_verified: bool = Field(False)
    is_deleted: bool = Field(False)
    created_at: datetime | None = Field(None)
    owner: ClubOwnerDetail | None = Field(None)
    #: The plan and cycle picked on the sign-up form, if any.
    requested_plan: str | None = Field(None)
    requested_cycle: str | None = Field(None)
    #: Batch 8: the trial (days) of the plan picked on the sign-up form; null without one.
    requested_plan_trial_days: int | None = Field(None)
    admin_stats: ClubAdminStats = Field(...)
    #: The club's old slugs, which still answer and redirect (its page, its
    #: website's old subdomain), the most recent first (app/api/slugs).
    slug_aliases: list[str] = Field(default_factory=list)


class ClubOrgMin(CustomBaseModel):
    id: int = Field(...)
    name: str = Field(...)


class ClubAdminDetailResponse(CustomBaseModel):
    #: Batch 3: the plan the club is on now {key, name, source (paid|trial|enterprise_trial|complimentary|free),
    #: status, paying, mrr_paise, trial_ends_at}; filled by the admin list.
    plan: dict | None = Field(None)
    #: Batch 21 (admin CLL1): its events still in draft; filled by the admin list.
    draft_events_count: int | None = Field(None)
    id: int = Field(...)
    name: str = Field(...)  # see ClubPublicDetailResponse.name
    slug: str = Field(...)
    logo: dict | None = Field(None)
    location_name: str | None = Field(None)
    location_link: str | None = Field(None)
    about: str | None = Field(None)
    contact_phone: str | None = Field(None)
    contact_email: str | None = Field(None)
    initial_password: str | None = Field(None)
    created_at: datetime = Field(...)
    is_verified: bool = Field(...)
    interests: List[ClubInterestDetailMin] | None = Field(None)
    topics: list[TopicRef] = Field(default_factory=list)

    # The four the admin list shows per row. All default, because the same
    # schema also serialises approve/reject, which return one club built
    # without them -- a required field there would turn an approval into a
    # 500 after the write had already committed.
    followers_count: int = Field(0)
    events_count: int = Field(0)
    org: ClubOrgMin | None = Field(None)
    #: The club's sign-in address, not the contact address on its page.
    owner_email: str | None = Field(None)
    #: Batch 8: the owner's name (Figma's clubs list).
    owner_name: str | None = Field(None)
    #: The plan and cycle picked on the sign-up form, if any, so the approval
    #: queue shows what each applicant expects to be on.
    requested_plan: str | None = Field(None)
    requested_cycle: str | None = Field(None)
    #: When it was deleted: set on the Trash's rows, null everywhere else.
    deleted_at: datetime | None = Field(None)
    #: Admin moderation (batch 3; listed here in batch 4 D): ok, warned or blocked.
    moderation_state: str = Field("ok")
    moderation_note: str | None = Field(None)
    moderation_at: datetime | None = Field(None)


class NoteCreateUpdateResponse(CustomBaseModel):
    id: int = Field(...)
    title: str = Field(...)
    note: str = Field(...)


class NoteListResponse(CustomBaseModel):
    id: int = Field(...)
    title: str = Field(...)
    note: str = Field(...)
    created_at: datetime = Field(...)
    updated_at: datetime = Field(...)


class FollowIn(CustomBaseModel):
    """What may come with a follow: "Get updates from <club> on WhatsApp",
    ticked (true) or unticked (false); left out, nothing changes
    (app/api/club_whatsapp/consent.py)."""

    club_updates_whatsapp: bool | None = Field(None)


class UserClubLinkDetailResponse(CustomBaseModel):
    is_following: bool
    is_pinned: bool
    is_hidden: bool
    created_at: datetime


class ClubUserAvatarDetail(CustomBaseModel):
    id: int = Field(...)
    name: str = Field(...)
    image: dict | None = Field(None)


class ClubUserProfileDetail(CustomBaseModel):
    id: int = Field(...)
    avatar: ClubUserAvatarDetail | None = Field(None)
    profile_pic: dict | None = Field(None)


class ClubFollowerDetailResponse(CustomBaseModel):
    id: int = Field(...)
    full_name: str = Field(...)
    username: str = Field(...)
    profile: ClubUserProfileDetail | None = Field(None)


class ClubFollowersListResponse(CustomBaseModel):
    user: ClubFollowerDetailResponse
    is_following: bool
    created_at: datetime


class ClubListResponse(CustomBaseModel):
    id: int = Field(...)
    name: str = Field(...)
    slug: str = Field(...)
    logo: dict | None = Field(None)
    location_name: str | None = Field(None)
    user_data: dict | None = Field(None)
    followers_count: int = Field(...)
    is_following: bool = Field(...)
    interests: List[ClubInterestDetailMin] | None = Field(None)
    # The distinct topics of its interests, in topic order.
    topics: list[TopicRef] = Field(default_factory=list)


class FollowerEventRow(CustomBaseModel):
    event_id: int
    name: str
    starts_at: str | None = None
    status: str
    attended: bool
    paid: bool
    paid_amount: float
    registered_at: str | None = None


class FollowerProfileResponse(CustomBaseModel):
    user: dict
    followed_at: str | None = None
    contact: dict
    events: list[FollowerEventRow]
    totals: dict


class ClubEventsFigures(BaseModel):
    """The season above the events list."""

    upcoming: int
    next_event: Optional[dict] = None
    registered: int
    #: Registration requests on the events to come (docs/APPROVALS.md).
    requires_approval: bool = False
    requests_pending: int = 0
    requests_total: int = 0
    capacity: Optional[int] = None
    collected: float
    outstanding: float
    #: Of the upcoming, how many the club co-hosts (app/api/cohosts); their
    #: money is the host's, so not in collected or outstanding.
    cohosted_upcoming: int = 0
    attention: dict
    past: int
    drafts: int
    generated_at: datetime


class FollowerUser(BaseModel):
    id: int
    full_name: str
    username: Optional[str] = None
    avatar: Optional[dict] = None


class FollowerRow(BaseModel):
    """A follower as the followers page lists them."""

    user: FollowerUser
    org: Optional[str] = None
    interests: list[str]
    followed_at: Optional[datetime] = None
    source: Optional[str] = None
    registrations: int
    attended: int
    last_registered_at: Optional[datetime] = None
    upcoming: int
    segments: list[str]


class FollowersPage(BaseModel):
    items: list[FollowerRow]
    total: int
    limit: int
    offset: int
    counts: dict
    # The cursor for the next page (newest/oldest sorts): send it back as `after`.
    next_after: Optional[str] = None


class FollowersInsights(BaseModel):
    """The audience above the list."""

    total: int
    new: int
    new_delta: Optional[int] = None
    came: int
    regulars: int
    registered_ahead: int
    quiet: int
    next_event: Optional[dict] = None
    growth: list[dict]
    by_org: list[dict]
    interests: list[dict]
    sources: list[dict]
    segments: dict
    generated_at: datetime
