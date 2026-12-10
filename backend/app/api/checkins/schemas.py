"""The door's words: what a scan answers, what a walk-up needs, what the
log and the team page show."""
from datetime import datetime, timezone
from typing import Literal, Optional
from uuid import UUID

from pydantic import BaseModel, EmailStr, Field, field_validator

DoorKindName = Literal["door", "desk", "kiosk"]
DoorModeName = Literal["open", "auto", "closed"]
ViaName = Literal["gate", "kiosk", "walkup", "offline_sync", "desk", "phone", "app"]
ScanOutcome = Literal["CHECKED_IN", "ALREADY_CHECKED_IN", "WRONG_EVENT", "REVOKED", "UNPAID", "INVALID", "EVENT_NOT_OPEN", "STATION_VISIT", "SWAG_DESK"]
#: What a door is for (app/api/quests): none for an entrance.
DoorPurposeName = Literal["station", "swag_desk"]

DOOR_KIND_META = {
    "door": {"label": "Door", "note": "Volunteers scan here. Walk-ups too, if switched on."},
    "desk": {"label": "Desk", "note": "Spot registrations are admitted here — no QR to scan."},
    "kiosk": {"label": "Kiosk station", "note": "Guests check themselves in. A paired kiosk stands here."},
}
VIA_LABEL = {
    "gate": "Scanned at a door",
    "kiosk": "Self check-in kiosk",
    "walkup": "Walk-up at the door",
    "offline_sync": "Scanned offline",
    "desk": "By hand at the desk",
    "phone": "From their phone",
    "app": "Volunteer app",
}


# --- doors ----------------------------------------------------------------------


class DoorLink(BaseModel):
    prefix: str
    can_walkup: bool
    expires_at: Optional[datetime]
    expired: bool


class DoorOut(BaseModel):
    id: UUID
    event_id: int
    name: str
    kind: DoorKindName
    purpose: Optional[DoorPurposeName] = None
    sort_order: int
    active: bool
    volunteers: list[dict] = Field(default_factory=list)
    check_ins: int = 0
    link: Optional[DoorLink] = None
    created_at: Optional[datetime] = None


class DoorCreate(BaseModel):
    name: str = Field(min_length=1, max_length=40)
    kind: DoorKindName = "door"
    # A station or a swag desk (app/api/quests); none is an entrance. Fixed once made.
    purpose: Optional[DoorPurposeName] = None


class DoorUpdate(BaseModel):
    name: Optional[str] = Field(default=None, max_length=40)
    kind: Optional[DoorKindName] = None
    active: Optional[bool] = None
    sort_order: Optional[int] = Field(default=None, ge=0)
    link_can_walkup: Optional[bool] = None


class LinkRequest(BaseModel):
    can_walkup: bool = False
    days: int = Field(default=30, ge=1, le=365)


class LinkOut(BaseModel):
    url: str
    key: str
    door_id: UUID
    expires_at: Optional[datetime]
    can_walkup: bool


# --- the team ----------------------------------------------------------------------


class TeamVolunteer(BaseModel):
    id: int
    email: str
    name: Optional[str]
    user_id: Optional[int]
    is_approved: bool
    #: When they confirmed they will be at the door (club O5); null: not yet.
    confirmed_at: Optional[datetime] = None
    #: Batch 12 (club F5.x "Invited 2 days ago"): when they were added to the team.
    invited_at: Optional[datetime] = None
    # Club-wide volunteers help at every event of the club.
    scope: Literal["event", "club"]
    can_check_in: bool
    can_walkup: bool
    can_merch: bool
    door_id: Optional[UUID]
    check_ins: int = 0
    # Their picture (reports.service.avatar): the photo they uploaded, else
    # the avatar they picked. An image's links by size, or null -- always
    # null for an invite nobody has accepted yet.
    avatar: Optional[dict] = None


class TeamOut(BaseModel):
    owner: dict
    volunteers: list[TeamVolunteer]
    doors: list[DoorOut]
    settings: "GateSettings"


class VolunteerUpdate(BaseModel):
    can_check_in: Optional[bool] = None
    can_walkup: Optional[bool] = None
    can_merch: Optional[bool] = None
    door_id: Optional[UUID] = None
    clear_door: bool = False


class GateSettings(BaseModel):
    door_mode: DoorModeName = "open"
    close_after_minutes: int = Field(default=30, ge=0, le=60 * 24 * 7)
    # How long before the start an `auto` door opens (batch 3): 30 for new
    # events, 1440 (a day) for events from before. 0 = at the start.
    open_before_minutes: int = Field(default=30, ge=0, le=60 * 24 * 7)
    spot_registration_checks_in: bool = True
    capture_contact_at_gate: bool = False
    require_contact_at_gate: bool = False


class GateSettingsUpdate(BaseModel):
    door_mode: Optional[DoorModeName] = None
    close_after_minutes: Optional[int] = Field(default=None, ge=0, le=60 * 24 * 7)
    open_before_minutes: Optional[int] = Field(default=None, ge=0, le=60 * 24 * 7)
    spot_registration_checks_in: Optional[bool] = None
    capture_contact_at_gate: Optional[bool] = None
    require_contact_at_gate: Optional[bool] = None


# --- the gate ----------------------------------------------------------------------


class AttendeeSummary(BaseModel):
    id: UUID
    name: str
    ticket_id: str
    role: str
    email: Optional[str] = None
    phone: Optional[str] = None
    has_contact: bool = False
    is_paid: bool = True
    checked_in_at: Optional[datetime] = None
    badge_printed_at: Optional[datetime] = None
    admission_no: Optional[str] = None
    #: The ticket type's name, when the event sells more than one.
    ticket_type: Optional[str] = None
    #: The required questions they haven't validly answered, [{"key",
    #: "label"}]; never a reason to refuse them (app/api/missing_answers).
    missing_answers: list[dict] = Field(default_factory=list)


class ScanBody(BaseModel):
    code: str = Field(min_length=4, max_length=128)
    door: Optional[str] = Field(default=None, max_length=40)
    scanned_at: Optional[datetime] = None
    # From the device, so a retried scan admits once.
    client_ref: str = Field(min_length=8, max_length=64)
    # Batch 14: the console is in test mode. The scan is answered as a real
    # one would be, admits nobody, and is left out of every figure.
    test_mode: bool = False
    # Batch 21: "Let in again": the guest is already in and an organiser
    # admits them once more (recorded as a re-entry). From anyone else: 403
    # ORGANISER_ONLY (in the offline batch, that scan's answer says so).
    again: bool = False

    @field_validator("scanned_at")
    @classmethod
    def _utc_without_an_offset(cls, value: Optional[datetime]) -> Optional[datetime]:
        """A time with no offset is UTC. Dart's DateTime.now().toIso8601String()
        sends one; compared as it was with the server's clock, it raised, and
        failed the scan."""
        if value is not None and value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value


class ScanResult(BaseModel):
    outcome: ScanOutcome
    attendee: Optional[AttendeeSummary]
    checked_in_at: Optional[datetime]
    checked_in_by: Optional[dict]
    other_event: Optional[dict]
    revoked_at: Optional[datetime]
    capture: dict
    replayed: bool = False
    # What the console should do about the ID card.
    badge: dict = Field(default_factory=dict)
    # "ADMISSION_NUMBER": the code was the admission number printed under the
    # QR, not a ticket. Nobody was admitted; `attendee` is who holds it, for
    # staff to confirm and check in by hand.
    hint: Optional[str] = None
    # Batch 14: a test-mode scan (nobody admitted), and {would_admit, door_open}.
    test_mode: bool = False
    test: Optional[dict] = None
    # Why a scan could not be taken; for a console from before quests at a
    # station or swag desk, what to do (app/api/quests/gate.py).
    error: Optional[str] = None
    # STATION_VISIT and SWAG_DESK only, for a console that sent
    # `X-Gate-Features: quests` (feature-register/quests/CONTRACT.md §7).
    station: Optional[dict] = None
    swag: Optional[dict] = None
    # Batch 21 (the club console's contract): `again` is true on a CHECKED_IN
    # that an organiser's "Let in again" made, false otherwise; `reentries`
    # is how often this guest has been let in again (a guest already in, or
    # just let in again); `may_let_in_again` whether this caller may.
    again: bool = False
    reentries: Optional[int] = None
    may_let_in_again: Optional[bool] = None


class ScanBatchBody(BaseModel):
    scans: list[ScanBody] = Field(min_length=1, max_length=200)


class ScanBatchResult(BaseModel):
    results: list[dict]


class ByHandBody(BaseModel):
    door: Optional[str] = Field(default=None, max_length=40)
    # Batch 14: as ScanBody.test_mode.
    test_mode: bool = False
    # Batch 21: as ScanBody.again; `client_ref` makes a retried "Let in
    # again" count once (one is made when it is left out).
    again: bool = False
    client_ref: Optional[str] = Field(default=None, min_length=8, max_length=64)


from app.api.store.schemas import StorePick  # noqa: E402


class WalkupBody(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    email: Optional[EmailStr] = None
    phone: Optional[str] = Field(default=None, max_length=15)
    role: Literal["attendee", "speaker", "staff"] = "attendee"
    custom_fields: Optional[dict] = None
    # Somebody of this name is on the list and no contact tells them apart:
    # the volunteer has checked, and this is a different person.
    confirm_new: bool = False
    door: Optional[str] = Field(default=None, max_length=40)
    client_ref: str = Field(min_length=8, max_length=64)
    # What they take from the shelf, paid at the desk with the ticket.
    store: Optional[list[StorePick]] = Field(default=None, max_length=20)
    # Batch 13 (club F8.4): one of the event's "Sell at the door" types
    # (context.door_ticket_types). Left out: the first of them, or, with none
    # switched on, the event's default as before.
    ticket_type_id: Optional[int] = None


class WalkupResult(BaseModel):
    outcome: Literal["REGISTERED", "DUPLICATE", "EVENT_NOT_OPEN"]
    attendee: Optional[AttendeeSummary]
    duplicate_of: Optional[dict]
    duplicate_by: Optional[Literal["CONTACT", "NAME"]]
    checked_in: bool = False
    ticket_sent: bool = False


class CaptureBody(BaseModel):
    phone: str = Field(min_length=6, max_length=15)


class CaptureResult(BaseModel):
    phone: str
    shared_with: list[str] = Field(default_factory=list)


class GateContext(BaseModel):
    event: dict
    permissions: dict
    counters: dict
    walkup_roles: list[str]
    doors: list[dict]
    expected_door_id: Optional[UUID]
    guest_fields: list[dict]
    me: dict
    # Whether there is anything to hand out; the console shows the merch tab only then.
    has_merch: bool = False
    has_store: bool = False
    # The quest at this door, for a console that sent `X-Gate-Features: quests`.
    quests: Optional[dict] = None
    # Print stations paired to the event and seen in the last 30 s: the console offers
    # "Send to the print station" only when one is online.
    printers: dict = {"online": 0}
    # Batch 13 (club F8.4): the ticket types sold at the door, [{id, name,
    # price}] in sort order; a walk-up gets the first unless the door picks one.
    door_ticket_types: list[dict] = []


class GateSearchRow(AttendeeSummary):
    pass
    admission_no: Optional[str] = None



# --- the log ----------------------------------------------------------------------


class CheckInRow(BaseModel):
    id: UUID
    registration_id: UUID
    name: str
    email: Optional[str]
    ticket_id: str
    role: str
    door: dict
    via: ViaName
    checked_in_at: datetime
    recorded_at: datetime
    by: dict
    # Batch 21: let in again after they were already in (an organiser's
    # override): `again` when at least once, how often, and the latest.
    again: bool = False
    re_entries: int = 0
    last_again_at: Optional[datetime] = None


class CheckInLog(BaseModel):
    items: list[CheckInRow]
    total: int
    page: int
    page_size: int
    facets: dict
